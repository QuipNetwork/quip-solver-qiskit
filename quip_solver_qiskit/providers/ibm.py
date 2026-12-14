"""The IBM provider: real IBM Quantum machines, and ``fake_*`` backends run locally.

Credentials and the operator's QPU limit come only from the ``env`` mapping
the provider is given. Credentials never reach a log or an error message.
"""

from __future__ import annotations

import logging
import math
import time
import warnings
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from qiskit.circuit import QuantumCircuit
from qiskit.providers import BackendV2
from qiskit.providers.exceptions import QiskitBackendNotFoundError
from qiskit_ibm_runtime import (
    Batch,
    QiskitRuntimeService,
    RuntimeJobMaxTimeoutError,
    SamplerV2,
)
from qiskit_ibm_runtime.fake_provider import FakeProviderForBackendV2

from quip_solver_qiskit.counts import to_counts
from quip_solver_qiskit.providers import Execution, RedactingFilter, redact
from quip_solver_qiskit.standard import ErrorCode, SolveError

CHANNEL = "ibm_quantum_platform"
TOKEN_VAR = "IBM_QUANTUM_TOKEN"
INSTANCE_VAR = "IBM_QUANTUM_INSTANCE"
MAX_QPU_SECONDS_VAR = "QUIP_QISKIT_MAX_QPU_SECONDS"
MAX_QPU_SECONDS_DIGITS = 9
# The most of a bad setting's value an error message repeats.
SHOWN_VALUE_CHARS = 32
FAKE_PREFIX = "fake_"
# Where a finished job's metrics carry its charged time, in order of preference.
USAGE_KEYS = ("qpu_charge_time_seconds", "quantum_seconds")
# IBM may finish a job before it finalizes the job's usage. Like the runtime's
# RuntimeJobV2.usage(), a usage status of "pending", or none, is not final:
# ask again USAGE_TRIES times in all, USAGE_PAUSE_S apart (about 10 s at most).
USAGE_PENDING = "pending"
USAGE_TRIES = 6
USAGE_PAUSE_S = 2.0

log = logging.getLogger(__name__)


def is_fake(name: str) -> bool:
    return name.startswith(FAKE_PREFIX)


def _is_real(backend: BackendV2) -> bool:
    return backend.name is not None and not is_fake(backend.name)


RUNTIME_LOGGER = "qiskit_ibm_runtime"


def runtime_secrets(env: Mapping[str, str]) -> list[str]:
    """The token, the instance CRN and the CRN as IBM quotes it in URLs."""
    token = env.get(TOKEN_VAR) or None
    instance = env.get(INSTANCE_VAR) or None
    secrets = [token, instance, quote(instance, safe="") if instance else None]
    return [secret for secret in secrets if secret]


def redact_runtime_output(env: Mapping[str, str]) -> None:
    """Keep the credentials in ``env`` out of the runtime library's own output.

    The library logs through handlers of its own on the ``qiskit_ibm_runtime``
    logger (``Invalid instance <CRN>``), and warns through ``warnings`` with
    the CRN quoted in a URL. A filter on that logger and each of its handlers
    covers the records of its child loggers too; a wrapper around
    ``warnings.showwarning`` covers the warnings. Calling it again replaces
    the earlier install.
    """
    secrets = runtime_secrets(env)
    runtime = logging.getLogger(RUNTIME_LOGGER)
    redacting = RedactingFilter(secrets)
    for target in (runtime, *runtime.handlers):
        for old in [f for f in target.filters if isinstance(f, RedactingFilter)]:
            target.removeFilter(old)
        target.addFilter(redacting)

    shown = getattr(warnings.showwarning, "_unredacted", warnings.showwarning)

    def showwarning(
        message: Warning | str,
        category: type[Warning],
        filename: str,
        lineno: int,
        file: Any = None,
        line: str | None = None,
    ) -> None:
        shown(redact(str(message), secrets), category, filename, lineno, file, line)

    showwarning._unredacted = shown  # type: ignore[attr-defined]
    warnings.showwarning = showwarning


def _number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if math.isfinite(value) else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def max_qpu_seconds(env: Mapping[str, str]) -> int | None:
    """The operator's per-job QPU limit in seconds, or None when unset or empty.

    Read only for a job about to run on a real machine. It is the operator's
    setting, not the request's, so a bad value is
    ``SolveError(BACKEND_UNAVAILABLE)``: a whole number of at least 1, at most
    ``MAX_QPU_SECONDS_DIGITS`` digits.
    """
    raw = env.get(MAX_QPU_SECONDS_VAR)
    if not raw:
        return None
    # The length check comes first, so int() never sees a huge string.
    ok = len(raw) <= MAX_QPU_SECONDS_DIGITS and raw.isascii() and raw.isdigit() and int(raw) >= 1
    if not ok:
        raise SolveError(
            ErrorCode.BACKEND_UNAVAILABLE,
            f"{MAX_QPU_SECONDS_VAR} must be a whole number of seconds from 1, "
            f"at most {MAX_QPU_SECONDS_DIGITS} digits, not {raw[:SHOWN_VALUE_CHARS]!r}",
        )
    return int(raw)


def sampler_options(limit: int | None) -> dict | None:
    """The sampler's options for a job under ``limit`` QPU seconds, if any."""
    return {"max_execution_time": limit} if limit is not None else None


class IbmProvider:
    """``Provider`` for IBM Quantum through ``qiskit-ibm-runtime``."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._token = env.get(TOKEN_VAR) or None
        self._instance = env.get(INSTANCE_VAR) or None
        self._env = env

    def _detail(self, exc: BaseException) -> str:
        text = str(exc).strip()
        first = text.splitlines()[0] if text else ""
        first = redact(first, [self._token, self._instance])
        return f"{type(exc).__name__}: {first}" if first else type(exc).__name__

    def backend(self, name: str) -> BackendV2:
        if is_fake(name):
            return self._fake_backend(name)
        service = self._open_account(f"{name} is a real IBM backend and needs")
        try:
            backend = service.backend(name)
            # num_qubits reads the target, which fetches the backend's
            # properties on first use: fetch them here, so a failure is
            # backend_unavailable and later reads are cached.
            backend.num_qubits  # noqa: B018
            return backend
        except QiskitBackendNotFoundError:
            raise SolveError(ErrorCode.BACKEND_UNKNOWN, f"no backend named {name} on this IBM instance") from None
        except Exception as exc:  # noqa: BLE001
            raise SolveError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"could not fetch {name} from IBM Quantum ({self._detail(exc)})",
            ) from None

    def _open_account(self, needs: str) -> QiskitRuntimeService:
        """The IBM account; ``SolveError(BACKEND_UNAVAILABLE)`` when the
        credentials are missing (the message starts with ``needs``) or IBM
        refuses them."""
        if not self._token or not self._instance:
            raise SolveError(ErrorCode.BACKEND_UNAVAILABLE, f"{needs} {TOKEN_VAR} and {INSTANCE_VAR} set")
        try:
            return QiskitRuntimeService(channel=CHANNEL, token=self._token, instance=self._instance)
        except Exception as exc:  # noqa: BLE001
            raise SolveError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"could not open the IBM Quantum account ({self._detail(exc)})",
            ) from None

    def overview(self) -> dict:
        """The instance's operational machines, sorted, and its usage for the
        current period, or ``None`` for the usage if IBM would not give it.

        Two account queries; no hardware time. ``SolveError(BACKEND_UNAVAILABLE)``
        when the account cannot be opened or its machines cannot be listed.
        """
        service = self._open_account("listing IBM machines needs")
        try:
            listed = service.backends(operational=True)
            names = sorted({b.name for b in listed if b.name and not is_fake(b.name)})
        except Exception as exc:  # noqa: BLE001
            raise SolveError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"could not list the IBM Quantum machines ({self._detail(exc)})",
            ) from None
        return {"backends": names, "usage": self._usage(service)}

    def _usage(self, service: QiskitRuntimeService) -> dict | None:
        # instance_id is the instance CRN, a secret here: only the named keys
        # are copied out. A key IBM leaves out is None; a paid plan may have
        # no limit.
        try:
            raw = service.usage()
        except Exception as exc:  # noqa: BLE001
            log.info("no usage: could not read the instance's usage (%s)", self._detail(exc))
            return None
        if not isinstance(raw, dict):
            log.info("no usage: IBM's answer is not an object")
            return None
        period = raw.get("usage_period")
        period = period if isinstance(period, dict) else {}
        # As the runtime does when it computes the remaining seconds, a plan
        # with no limit may report its allocation instead.
        limit = raw.get("usage_limit_seconds")
        if limit is None:
            limit = raw.get("usage_allocation_seconds")
        return {
            "limit_seconds": _number(limit),
            "used_seconds": _number(raw.get("usage_consumed_seconds")),
            "remaining_seconds": _number(raw.get("usage_remaining_seconds")),
            "period_start": _text(period.get("start_time")),
            "period_end": _text(period.get("end_time")),
        }

    def _fake_backend(self, name: str) -> BackendV2:
        # Some fakes warn on construction that their error values are not
        # typical; that is noise on the solver's stderr.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            provider = FakeProviderForBackendV2()
            try:
                return provider.backend(name)
            except QiskitBackendNotFoundError:
                raise SolveError(ErrorCode.BACKEND_UNKNOWN, f"no fake backend named {name}") from None

    def execute(self, backend: BackendV2, isa: QuantumCircuit, shots: int) -> Execution:
        real = _is_real(backend)
        # IBM counts QPU time against max_execution_time and cancels a job
        # that exceeds it. Fake backends ignore the setting, valid or not.
        limit = max_qpu_seconds(self._env) if real else None
        job = None
        try:
            with Batch(backend=backend) as batch:
                job = SamplerV2(mode=batch, options=sampler_options(limit)).run([isa], shots=shots)
                result = job.result()
            counts = to_counts(result[0])
            qpu_seconds = self._qpu_seconds(job) if real else None
            return Execution(counts, str(job.job_id()), qpu_seconds)
        except RuntimeJobMaxTimeoutError as exc:
            if limit is None:
                raise self._failed(backend, exc) from None
            # IBM may cap the time lower than the limit asked for, so the
            # message gives the configured value as the one requested.
            job_id = self._job_id(job)
            ref = f", IBM job {job_id}" if job_id else ""
            raise SolveError(
                ErrorCode.PROVIDER_FAILED,
                f"the job on {backend.name} exceeded its QPU time limit "
                f"({limit} seconds requested through {MAX_QPU_SECONDS_VAR}{ref})",
            ) from None
        # A failed submission, or a failed or cancelled job (raised from
        # result()): any failure here is the provider's.
        except Exception as exc:  # noqa: BLE001
            raise self._failed(backend, exc) from None

    def _failed(self, backend: BackendV2, exc: BaseException) -> SolveError:
        return SolveError(ErrorCode.PROVIDER_FAILED, f"the job on {backend.name} failed ({self._detail(exc)})")

    @staticmethod
    def _job_id(job: Any) -> str | None:
        if job is None:
            return None
        try:
            return str(job.job_id()) or None
        except Exception:  # noqa: BLE001
            return None

    def _qpu_seconds(self, job: Any) -> int | None:
        """IBM's final charged time for a finished job, rounded up; None if
        unreadable or not final in time.

        Requests made after the counts are in. A failure here never fails
        the job: the counts matter more than the figure.
        """
        usage: dict = {}
        for attempt in range(USAGE_TRIES):
            if attempt:
                time.sleep(USAGE_PAUSE_S)
            try:
                metrics = job.metrics()
            except Exception as exc:  # noqa: BLE001
                log.info("no qpu_seconds: could not read the job's usage (%s)", self._detail(exc))
                return None
            found = metrics.get("usage") if isinstance(metrics, dict) else None
            if not isinstance(found, dict):
                log.info("no qpu_seconds: the job's metrics have no usage")
                return None
            usage = found
            if usage.get("status", USAGE_PENDING) != USAGE_PENDING:
                break
        else:
            log.info("no qpu_seconds: IBM had not finalized the job's usage after %d tries", USAGE_TRIES)
            return None
        value = next((usage[key] for key in USAGE_KEYS if usage.get(key) is not None), None)
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
            log.info("no qpu_seconds: the job's usage has no charged time")
            return None
        return math.ceil(value)
