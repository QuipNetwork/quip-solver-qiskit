"""The job worker: one thread that runs each queued job through ``--solve``."""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from quip_solver_qiskit.service.store import Store
from quip_solver_qiskit.standard import CircuitResult, ErrorCode, SolveError

log = logging.getLogger(__name__)

DEFAULT_SOLVER_CMD: tuple[str, ...] = (sys.executable, "-m", "quip_solver_qiskit")

# The only variables a solver subprocess sees.
ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "LANG",
    "TMPDIR",
    "QUIP_QISKIT_BACKEND",
    "IBM_QUANTUM_TOKEN",
    "IBM_QUANTUM_INSTANCE",
)
# Values that never reach a stored error message.
SECRET_VARIABLES = ("IBM_QUANTUM_TOKEN", "IBM_QUANTUM_INSTANCE")
REDACTED = "[redacted]"

MAX_STDOUT_BYTES = 4 * 1024 * 1024
STDERR_TAIL_BYTES = 64 * 1024
KILL_GRACE_S = 5.0
POLL_INTERVAL_S = 1.0

# Exit codes of `--solve` mapped back to an error code when stderr carries no
# error object. 64 also covers unsupported_program and backend_unknown, but
# without the object they cannot be told apart.
_EXIT_CODE_ERRORS = {
    64: ErrorCode.MALFORMED,
    65: ErrorCode.TOO_LARGE,
    69: ErrorCode.BACKEND_UNAVAILABLE,
}


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """The allowlisted subset of ``env`` a solver subprocess runs with."""
    return {name: env[name] for name in ENV_ALLOWLIST if name in env}


@dataclass
class _Output:
    stdout: bytes
    stdout_overflow: bool
    stderr_tail: bytes
    returncode: int
    timed_out: bool
    stopped: bool


def _drain_stdout(stream, sink: list[bytes], overflow: list[bool]) -> None:
    # Keep the first MAX_STDOUT_BYTES; read on past it so the solver never
    # blocks on a full pipe.
    kept = 0
    while chunk := stream.read(65_536):
        room = MAX_STDOUT_BYTES - kept
        if len(chunk) > room:
            overflow[0] = True
        if room > 0:
            sink.append(chunk[:room])
            kept += min(len(chunk), room)


def _drain_stderr(stream, tail: bytearray) -> None:
    while chunk := stream.read(65_536):
        tail.extend(chunk)
        if len(tail) > STDERR_TAIL_BYTES:
            del tail[: len(tail) - STDERR_TAIL_BYTES]


def _feed_stdin(stream, data: bytes) -> None:
    try:
        stream.write(data)
    except (BrokenPipeError, OSError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGTERM the solver's process group, then SIGKILL after a grace period."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        pass
    # The leader may be gone while children in its group live on.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


class Worker:
    """Runs queued jobs one at a time on a daemon thread.

    ``env`` is the service's own environment; a solver sees only the
    allowlisted part of it (``ENV_ALLOWLIST``).
    """

    def __init__(
        self,
        store: Store,
        solver_cmd: Sequence[str] | None = None,
        env: Mapping[str, str] = os.environ,
        timeout_s: float = 3600.0,
    ) -> None:
        self._store = store
        self._cmd = list(solver_cmd or DEFAULT_SOLVER_CMD)
        self._env = env
        self._timeout_s = timeout_s
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="quip-qiskit-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the thread; a running solver is killed and its job failed."""
        self._stop.set()
        self._wake.set()
        with self._proc_lock:
            proc = self._proc
        if proc is not None:
            _kill_group(proc)
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def wake(self) -> None:
        """Look for a queued job now rather than at the next poll."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._store.next_queued()
            except Exception:
                log.exception("reading the job queue failed")
                job = None
            if job is None:
                self._wake.wait(POLL_INTERVAL_S)
                self._wake.clear()
                continue
            job_id, params = job
            # A stop that lands now leaves the job queued for the next start.
            if self._stop.is_set():
                break
            try:
                if not self._store.mark_running(job_id):
                    continue
                self._run_job(job_id, params)
            except Exception:
                log.exception("job %s: the worker failed", job_id)
                try:
                    self._store.mark_failed(job_id, SolveError(ErrorCode.INTERNAL, "the service worker failed"))
                except Exception:
                    log.exception("job %s: marking it failed failed", job_id)

    def _run_job(self, job_id: str, params: dict) -> None:
        log.info("job %s: running", job_id)
        outcome = self.run_solver(params)
        if isinstance(outcome, CircuitResult):
            self._store.mark_done(job_id, outcome)
            log.info("job %s: done", job_id)
        else:
            self._store.mark_failed(job_id, outcome)
            log.info("job %s: failed with %s", job_id, outcome.code.value)

    def run_solver(self, params: dict) -> CircuitResult | SolveError:
        """Run one job through ``--solve`` and read its result or error."""
        stdin = json.dumps({"problem": "circuit", **params}).encode("utf-8")
        try:
            output = self._spawn(stdin)
        except OSError as exc:
            return self._error(ErrorCode.INTERNAL, f"could not start the solver: {exc.strerror or exc}")
        if output is None:
            return self._error(ErrorCode.INTERNAL, "service stopped while the job was running")
        return self._interpret(output)

    def _spawn(self, stdin: bytes) -> _Output | None:
        with self._proc_lock:
            if self._stop.is_set():
                return None
            proc = subprocess.Popen(
                [*self._cmd, "--solve"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=child_env(self._env),
                start_new_session=True,
                close_fds=True,
            )
            self._proc = proc
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        stdout: list[bytes] = []
        overflow = [False]
        tail = bytearray()
        threads = [
            threading.Thread(target=_feed_stdin, args=(proc.stdin, stdin), daemon=True),
            threading.Thread(target=_drain_stdout, args=(proc.stdout, stdout, overflow), daemon=True),
            threading.Thread(target=_drain_stderr, args=(proc.stderr, tail), daemon=True),
        ]
        for thread in threads:
            thread.start()
        timed_out = False
        try:
            proc.wait(timeout=self._timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
        finally:
            with self._proc_lock:
                self._proc = None
        # The solver is done; nothing in its group may outlive it or keep a
        # pipe open, or a drain thread would block forever. The leader is
        # already reaped, so its id could in principle be reused by a new
        # group leader before this kill; V0 accepts that window (it needs the
        # pid counter to wrap within microseconds). stop() has the same shape.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        for thread in threads:
            thread.join(timeout=KILL_GRACE_S)
        # Closing a stream a drain thread still reads would block on its lock.
        for stream, drain in ((proc.stdout, threads[1]), (proc.stderr, threads[2])):
            if not drain.is_alive():
                stream.close()
        return _Output(
            stdout=b"".join(stdout),
            stdout_overflow=overflow[0],
            stderr_tail=bytes(tail),
            returncode=proc.returncode,
            timed_out=timed_out,
            stopped=self._stop.is_set() and not timed_out,
        )

    def _interpret(self, out: _Output) -> CircuitResult | SolveError:
        if out.timed_out:
            return self._error(ErrorCode.TIMEOUT, f"the job ran past {self._timeout_s:g} s and was killed")
        # A solver that exited 0 finished its job, even if the service is
        # stopping: keep the result.
        if out.returncode == 0:
            return self._read_result(out)
        if out.stopped:
            return self._error(ErrorCode.INTERNAL, "service stopped while the job was running")
        return self._read_error(out)

    def _read_result(self, out: _Output) -> CircuitResult | SolveError:
        if out.stdout_overflow:
            return self._error(ErrorCode.INTERNAL, f"solver output exceeds {MAX_STDOUT_BYTES} bytes")
        try:
            data = json.loads(out.stdout)
        except ValueError:
            return self._error(ErrorCode.INTERNAL, "solver output is not JSON")
        if isinstance(data, dict):
            data.pop("timing", None)
        try:
            return CircuitResult.from_json(data)
        except SolveError as exc:
            return self._error(ErrorCode.INTERNAL, f"solver output is not a valid result: {exc.message}")

    def _read_error(self, out: _Output) -> SolveError:
        lines = out.stderr_tail.decode("utf-8", errors="replace").splitlines()
        last = next((line for line in reversed(lines) if line.strip()), "")
        parsed = _error_object(last)
        if parsed is not None:
            code, message = parsed
            return self._error(code, message)
        if out.returncode < 0:
            return self._error(ErrorCode.INTERNAL, f"solver was killed by signal {-out.returncode}")
        code = _EXIT_CODE_ERRORS.get(out.returncode, ErrorCode.INTERNAL)
        message = last.strip() or f"solver exited with code {out.returncode}"
        return self._error(code, message)

    def _error(self, code: ErrorCode, message: str) -> SolveError:
        # Redact before SolveError truncates, so no prefix of a secret survives.
        for name in SECRET_VARIABLES:
            secret = self._env.get(name, "")
            if secret:
                message = message.replace(secret, REDACTED)
        return SolveError(code, message)


def _error_object(line: str) -> tuple[ErrorCode, str] | None:
    """The code and message of a ``--solve`` error line, or None."""
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"code", "message"}:
        return None
    code, message = data["code"], data["message"]
    if not isinstance(code, str) or not isinstance(message, str):
        return None
    try:
        error_code = ErrorCode(code)
    except ValueError:
        return None
    return error_code, message
