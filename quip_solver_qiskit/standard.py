"""The circuit job standard, version ``circuit-v0``.

Request and result shapes, their bounds, job states and error codes. The
written form is ``docs/job-standard.md``; this module is its Python surface.
Every check here is pure: nothing parses OpenQASM beyond its header.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from quip_solver_core.session import (
    EXIT_CAPACITY,
    EXIT_CONFIG_INVALID,
    EXIT_ENV_INCOMPATIBLE,
    EXIT_INTERNAL_FATAL,
)

MAX_PROGRAM_BYTES = 65_536
MAX_SHOTS = 100_000
MAX_CLBITS = 256
MAX_FAKE_QUBITS = 16
MAX_OPERATIONS = 10_000
MAX_BACKEND_NAME_BYTES = 64
MAX_JOB_REF_BYTES = 128
MAX_MESSAGE_BYTES = 1_024
BACKEND_NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
STANDARD_VERSION = "circuit-v0"


class Format(StrEnum):
    OPENQASM2 = "openqasm2"
    OPENQASM3 = "openqasm3"


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class ErrorCode(StrEnum):
    MALFORMED = "malformed"
    UNSUPPORTED_PROGRAM = "unsupported_program"
    TOO_LARGE = "too_large"
    BACKEND_UNKNOWN = "backend_unknown"
    BACKEND_UNAVAILABLE = "backend_unavailable"
    PROVIDER_FAILED = "provider_failed"
    TIMEOUT = "timeout"
    INTERNAL = "internal"


# The `--solve` exit code of each error. `timeout` has none: only the service
# raises it, after killing the solver.
EXIT_CODES: dict[ErrorCode, int] = {
    ErrorCode.MALFORMED: EXIT_CONFIG_INVALID,
    ErrorCode.UNSUPPORTED_PROGRAM: EXIT_CONFIG_INVALID,
    ErrorCode.TOO_LARGE: EXIT_CAPACITY,
    ErrorCode.BACKEND_UNKNOWN: EXIT_CONFIG_INVALID,
    ErrorCode.BACKEND_UNAVAILABLE: EXIT_ENV_INCOMPATIBLE,
    ErrorCode.PROVIDER_FAILED: EXIT_INTERNAL_FATAL,
    ErrorCode.INTERNAL: EXIT_INTERNAL_FATAL,
}

_BACKEND_NAME = re.compile(BACKEND_NAME_PATTERN)


def _truncate_utf8(text: str, limit: int) -> str:
    # errors="replace": a lone surrogate (from a JSON "\ud800" escape)
    # cannot be encoded and must not escape as UnicodeEncodeError.
    raw = text.encode("utf-8", errors="replace")
    return raw[:limit].decode("utf-8", errors="ignore")


def _utf8_size(value: str, code: ErrorCode, what: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise SolveError(code, f"{what} is not valid UTF-8") from None


def _one_line(text: str) -> str:
    # str.split() breaks on every character str.splitlines() does.
    return " ".join(text.split())


class SolveError(Exception):
    """A refusal or failure carrying one of the standard's error codes."""

    code: ErrorCode
    message: str

    def __init__(self, code: ErrorCode, message: str) -> None:
        self.code = ErrorCode(code)
        self.message = _truncate_utf8(_one_line(message), MAX_MESSAGE_BYTES)
        super().__init__(self.message)

    def __reduce__(self):
        # Rebuild from both arguments, so pickle and copy work.
        return (type(self), (self.code, self.message))

    def to_json(self) -> dict:
        return {"code": self.code.value, "message": self.message}

    @property
    def exit_code(self) -> int:
        # `timeout` has no `--solve` exit code; a solver never raises it, so
        # it falls back to the internal failure code.
        return EXIT_CODES.get(self.code, EXIT_INTERNAL_FATAL)


# ASCII space, tab, CR and LF, `//` line comments (ended by CR or LF) and
# `/* */` block comments before the header. Not `\s`: the OpenQASM parsers
# refuse other Unicode whitespace.
_LEADING = re.compile(r"(?:[ \t\r\n]+|//[^\r\n]*|/\*.*?\*/)*", re.DOTALL)
_HEADER = re.compile(r"OPENQASM[ \t]+(2|2\.0|3|3\.0)[ \t]*;")
_HEADER_FORMATS = {
    "2": Format.OPENQASM2,
    "2.0": Format.OPENQASM2,
    "3": Format.OPENQASM3,
    "3.0": Format.OPENQASM3,
}


def header_format(program: str) -> Format | None:
    """The format named by the program's first statement, or None.

    The first statement after comments and whitespace must be one of
    `OPENQASM 2.0;`, `OPENQASM 2;`, `OPENQASM 3.0;` or `OPENQASM 3;`.
    """
    lead = _LEADING.match(program)
    start = lead.end() if lead else 0
    header = _HEADER.match(program, start)
    if header is None:
        return None
    return _HEADER_FORMATS[header.group(1)]


def _is_int(value: object) -> bool:
    # bool is not an integer anywhere in the standard.
    return isinstance(value, int) and not isinstance(value, bool)


def _check_keys(obj: object, required: set[str], optional: set[str], code: ErrorCode, what: str) -> dict:
    if not isinstance(obj, dict):
        raise SolveError(code, f"{what} is not a JSON object")
    keys = set(obj)
    missing = sorted(required - keys)
    if missing:
        raise SolveError(code, f"{what} is missing key {missing[0]!r}")
    unknown = sorted(str(k) for k in keys - required - optional)
    if unknown:
        raise SolveError(code, f"{what} has unknown key {unknown[0]!r}")
    return obj


def _check_backend_name(value: object, code: ErrorCode, what: str) -> str:
    if not isinstance(value, str):
        raise SolveError(code, f"{what} is not a string")
    size = _utf8_size(value, code, what)
    if size < 1 or size > MAX_BACKEND_NAME_BYTES:
        raise SolveError(code, f"{what} must be 1 to {MAX_BACKEND_NAME_BYTES} bytes")
    if _BACKEND_NAME.fullmatch(value) is None:
        raise SolveError(code, f"{what} must match {BACKEND_NAME_PATTERN}")
    return value


@dataclass(frozen=True)
class CircuitParams:
    """A circuit job request."""

    format: Format
    program: str
    shots: int
    backend: str | None = None

    @classmethod
    def from_json(cls, obj: object) -> CircuitParams:
        bad = ErrorCode.MALFORMED
        data = _check_keys(obj, {"format", "program", "shots"}, {"backend"}, bad, "request")

        fmt = data["format"]
        if not isinstance(fmt, str) or fmt not in {f.value for f in Format}:
            raise SolveError(bad, "format must be 'openqasm2' or 'openqasm3'")
        fmt = Format(fmt)

        program = data["program"]
        if not isinstance(program, str):
            raise SolveError(bad, "program is not a string")
        size = _utf8_size(program, bad, "program")
        if size < 1 or size > MAX_PROGRAM_BYTES:
            raise SolveError(bad, f"program must be 1 to {MAX_PROGRAM_BYTES} bytes")

        shots = data["shots"]
        if not _is_int(shots):
            raise SolveError(bad, "shots is not an integer")
        if shots < 1 or shots > MAX_SHOTS:
            raise SolveError(bad, f"shots must be 1 to {MAX_SHOTS}")

        backend = data.get("backend")
        if backend is not None:
            backend = _check_backend_name(backend, bad, "backend")

        header = header_format(program)
        if header is None:
            raise SolveError(bad, "program has no OPENQASM 2 or 3 header as its first statement")
        if header != fmt:
            raise SolveError(bad, f"program header is {header.value} but format is {fmt.value}")

        return cls(format=fmt, program=program, shots=shots, backend=backend)

    def to_json(self) -> dict:
        out: dict = {"format": self.format.value, "program": self.program, "shots": self.shots}
        if self.backend is not None:
            out["backend"] = self.backend
        return out


@dataclass(frozen=True)
class CircuitResult:
    """A circuit job result: counts per merged bitstring, in Qiskit bit order."""

    counts: dict[str, int]
    shots: int
    backend: str
    job_ref: str
    qpu_seconds: int | None = None

    @classmethod
    def from_json(cls, obj: object) -> CircuitResult:
        bad = ErrorCode.INTERNAL
        data = _check_keys(obj, {"counts", "shots", "backend", "job_ref"}, {"qpu_seconds"}, bad, "result")

        shots = data["shots"]
        if not _is_int(shots) or shots < 1 or shots > MAX_SHOTS:
            raise SolveError(bad, f"result shots must be an integer from 1 to {MAX_SHOTS}")

        counts = data["counts"]
        if not isinstance(counts, dict) or not counts:
            raise SolveError(bad, "result counts must be a non-empty object")
        width: int | None = None
        total = 0
        for key, value in counts.items():
            if not isinstance(key, str) or not key or set(key) - {"0", "1"}:
                raise SolveError(bad, f"result counts key {key!r} is not a bitstring")
            if len(key) > MAX_CLBITS:
                raise SolveError(bad, f"result counts keys exceed {MAX_CLBITS} bits")
            if width is None:
                width = len(key)
            elif len(key) != width:
                raise SolveError(bad, "result counts keys differ in length")
            if not _is_int(value) or value < 1:
                raise SolveError(bad, f"result count for {key!r} must be an integer of at least 1")
            total += value
        if total != shots:
            raise SolveError(bad, "result counts do not sum to shots")

        backend = data["backend"]
        if not isinstance(backend, str):
            raise SolveError(bad, "result backend is not a string")
        size = _utf8_size(backend, bad, "result backend")
        if size < 1 or size > MAX_BACKEND_NAME_BYTES:
            raise SolveError(bad, f"result backend must be 1 to {MAX_BACKEND_NAME_BYTES} bytes")

        job_ref = data["job_ref"]
        if not isinstance(job_ref, str):
            raise SolveError(bad, "result job_ref is not a string")
        size = _utf8_size(job_ref, bad, "result job_ref")
        if size < 1 or size > MAX_JOB_REF_BYTES:
            raise SolveError(bad, f"result job_ref must be 1 to {MAX_JOB_REF_BYTES} bytes")

        # Present only for a real machine's run; absent, never null, otherwise.
        qpu_seconds = None
        if "qpu_seconds" in data:
            qpu_seconds = data["qpu_seconds"]
            if not _is_int(qpu_seconds) or qpu_seconds < 0:
                raise SolveError(bad, "result qpu_seconds must be an integer of at least 0")

        return cls(counts=dict(counts), shots=shots, backend=backend, job_ref=job_ref, qpu_seconds=qpu_seconds)

    def to_json(self) -> dict:
        out: dict = {
            "counts": {key: self.counts[key] for key in sorted(self.counts)},
            "shots": self.shots,
            "backend": self.backend,
            "job_ref": self.job_ref,
        }
        if self.qpu_seconds is not None:
            out["qpu_seconds"] = self.qpu_seconds
        return out
