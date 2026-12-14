"""The ``quip-solver-qiskit`` command line: ``--capabilities``, ``--check``, ``--solve``, ``--backends``.

It follows the quip-solver-core binary contract. ``--solve`` reads one JSON
request on stdin, the ``CircuitParams`` keys plus ``"problem": "circuit"``,
and writes one ``CircuitResult`` line, with ``timing``, on stdout. A refusal
writes nothing on stdout; its error object is the last line on stderr, and
the exit code is the error's. ``--backends`` writes one line on stdout: the
IBM instance's operational machines and its usage; it refuses as ``--check``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import sys
import time
from collections.abc import Sequence
from typing import NoReturn

from quip_solver_core.session import (
    EXIT_CLEAN,
    EXIT_CONFIG_INVALID,
    EXIT_ENV_INCOMPATIBLE,
    PROTOCOL_VERSION,
)

from quip_solver_qiskit.standard import CircuitParams, ErrorCode, SolveError

PROBLEM_KIND = "circuit"


def capabilities() -> dict:
    """The ``--capabilities`` object. ``exec`` and ``external`` stand in until
    solver-core has values for IBM backends and gate-model sampling."""
    return {
        "backend": "exec",
        "algorithm": "external",
        "supportedKinds": ["GATE_CIRCUIT"],
        "maxNodes": 0,
        "maxEdges": 0,
        "features": [],
        "protocolVersion": PROTOCOL_VERSION,
        "streamWidth": 1,
        "encodings": [],
        "generators": [],
    }


class _Parser(argparse.ArgumentParser):
    # A usage error is a configuration error: exit 64, not argparse's 2.
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_CONFIG_INVALID)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="quip-solver-qiskit",
        # Only the five exact mode flags; no prefix matching such as --sol.
        allow_abbrev=False,
        description="Run one OpenQASM circuit on an IBM Quantum or fake backend and return counts.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--capabilities", action="store_true", help="print the capabilities JSON and exit")
    mode.add_argument("--check", action="store_true", help="resolve the configured backend and exit 0 or 69")
    mode.add_argument("--solve", action="store_true", help="solve one circuit request read from stdin")
    mode.add_argument(
        "--backends",
        action="store_true",
        help="print the IBM instance's operational machines and its usage as JSON, or exit 69",
    )
    mode.add_argument(
        "--quip-coordinator",
        metavar="ADDRESS",
        help="session mode; not implemented (solver-core has no circuit kind yet)",
    )
    return parser


def _configure_logging() -> None:
    # Only this package logs at info; Qiskit's own loggers stay at warning.
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    package = logging.getLogger("quip_solver_qiskit")
    package.addHandler(handler)
    package.setLevel(logging.INFO)
    package.propagate = False


def _redact_runtime_output() -> None:
    # Before any mode that may open an IBM account. A broken install is
    # left for the mode's own import to report as an error line.
    try:
        from quip_solver_qiskit.providers.ibm import redact_runtime_output
    except Exception:  # noqa: BLE001
        return
    redact_runtime_output(os.environ)


def _refuse(err: SolveError) -> int:
    sys.stderr.flush()
    print(json.dumps(err.to_json()), file=sys.stderr, flush=True)
    return err.exit_code


def read_request(raw: bytes) -> CircuitParams:
    """Parse a ``--solve`` request; every refusal is ``SolveError(MALFORMED)``."""
    bad = ErrorCode.MALFORMED
    try:
        obj = json.loads(raw)
    # ValueError covers JSONDecodeError, invalid UTF-8 and over-long integer
    # literals; RecursionError covers absurdly deep nesting.
    except (ValueError, RecursionError):
        raise SolveError(bad, "request is not valid JSON") from None
    if not isinstance(obj, dict):
        raise SolveError(bad, "request is not a JSON object")
    if "problem" not in obj:
        raise SolveError(bad, "request is missing key 'problem'")
    problem = obj["problem"]
    if problem != PROBLEM_KIND:
        raise SolveError(bad, f"problem must be {PROBLEM_KIND!r}")
    return CircuitParams.from_json({k: v for k, v in obj.items() if k != "problem"})


def run_solve() -> int:
    # The import is inside the try, so a broken install is an error line too.
    try:
        from quip_solver_qiskit.solver import solve

        # total_us counts from here: reading and solving, not the import.
        started = time.monotonic_ns()
        params = read_request(sys.stdin.buffer.read())
        # Keep stdout for the one result line, whatever a library prints.
        with contextlib.redirect_stdout(sys.stderr):
            result = solve(params)
    except SolveError as err:
        return _refuse(err)
    except Exception as exc:  # noqa: BLE001
        return _refuse(SolveError(ErrorCode.INTERNAL, f"internal error ({type(exc).__name__})"))
    elapsed_us = (time.monotonic_ns() - started) // 1_000
    line = {**result.to_json(), "timing": {"total_us": elapsed_us}}
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()
    return EXIT_CLEAN


def run_check() -> int:
    # The imports are inside the try, so a broken install is an error line too.
    try:
        from quip_solver_qiskit.providers import provider_for
        from quip_solver_qiskit.solver import configured_backend

        name = configured_backend(os.environ)
        with contextlib.redirect_stdout(sys.stderr):
            provider_for(name, os.environ).backend(name)
    except SolveError as err:
        _refuse(err)
        return EXIT_ENV_INCOMPATIBLE
    except Exception as exc:  # noqa: BLE001
        _refuse(SolveError(ErrorCode.INTERNAL, f"internal error ({type(exc).__name__})"))
        return EXIT_ENV_INCOMPATIBLE
    print(f"ok: backend {name} resolves", file=sys.stderr)
    return EXIT_CLEAN


def run_backends() -> int:
    # The import is inside the try, so a broken install is an error line too.
    try:
        from quip_solver_qiskit.providers.ibm import IbmProvider

        with contextlib.redirect_stdout(sys.stderr):
            overview = IbmProvider(os.environ).overview()
    except SolveError as err:
        _refuse(err)
        return EXIT_ENV_INCOMPATIBLE
    except Exception as exc:  # noqa: BLE001
        _refuse(SolveError(ErrorCode.INTERNAL, f"internal error ({type(exc).__name__})"))
        return EXIT_ENV_INCOMPATIBLE
    sys.stdout.write(json.dumps(overview) + "\n")
    sys.stdout.flush()
    return EXIT_CLEAN


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_logging()
    if args.capabilities:
        print(json.dumps(capabilities()))
        return EXIT_CLEAN
    if args.quip_coordinator is not None:
        print(
            "session mode is not implemented: quip-solver-core has no circuit problem kind yet",
            file=sys.stderr,
        )
        return EXIT_CONFIG_INVALID
    _redact_runtime_output()
    if args.check:
        return run_check()
    if args.backends:
        return run_backends()
    return run_solve()
