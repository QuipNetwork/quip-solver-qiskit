"""The circuit job standard: request and result rules, headers, exit codes."""

from __future__ import annotations

import copy
import dataclasses
import pickle

import pytest
from quip_solver_core import session

from quip_solver_qiskit.standard import (
    EXIT_CODES,
    MAX_MESSAGE_BYTES,
    MAX_OPERATIONS,
    MAX_PROGRAM_BYTES,
    CircuitParams,
    CircuitResult,
    ErrorCode,
    Format,
    SolveError,
    header_format,
)

V2 = 'OPENQASM 2.0;\ninclude "qelib1.inc";\nqreg q[1];\ncreg c[1];\nmeasure q -> c;\n'
V3 = 'OPENQASM 3.0;\ninclude "stdgates.inc";\nqubit[1] q;\nbit[1] c;\nc = measure q;\n'


def request(**overrides: object) -> dict:
    base: dict = {"format": "openqasm3", "program": V3, "shots": 100, "backend": "fake_torino"}
    base.update(overrides)
    return base


def padded_v3(size: int) -> str:
    """A valid openqasm3 program of exactly `size` UTF-8 bytes."""
    head = V3 + "// "
    return head + "x" * (size - len(head.encode("utf-8")))


def result(**overrides: object) -> dict:
    base: dict = {
        "counts": {"00": 489, "01": 7, "10": 6, "11": 498},
        "shots": 1000,
        "backend": "fake_torino",
        "job_ref": "16ba1fa2-230a-4d2b-b960-aef3217ba4a0",
    }
    base.update(overrides)
    return base


def refused(code: ErrorCode, parse, obj: object) -> SolveError:
    with pytest.raises(SolveError) as info:
        parse(obj)
    assert info.value.code == code
    return info.value


# Request: round trip and the edges that are accepted.


@pytest.mark.parametrize("backend", ["fake_torino", None], ids=["backend", "no-backend"])
def test_params_round_trip(bell_params: CircuitParams, backend: str | None) -> None:
    params = dataclasses.replace(bell_params, backend=backend)
    encoded = params.to_json()
    assert ("backend" in encoded) == (backend is not None)
    assert CircuitParams.from_json(encoded) == params


def test_bell_params_fixture(bell_params: CircuitParams) -> None:
    assert bell_params.shots == 200
    assert bell_params.backend == "fake_torino"
    assert header_format(bell_params.program) == bell_params.format


@pytest.mark.parametrize("shots", [1, 100_000])
def test_params_accepts_shot_edges(shots: int) -> None:
    assert CircuitParams.from_json(request(shots=shots)).shots == shots


def test_params_accepts_largest_program() -> None:
    program = padded_v3(MAX_PROGRAM_BYTES)
    assert len(program.encode("utf-8")) == MAX_PROGRAM_BYTES
    assert CircuitParams.from_json(request(program=program)).program == program


def test_params_accepts_null_backend() -> None:
    params = CircuitParams.from_json(request(backend=None))
    assert params.backend is None
    assert "backend" not in params.to_json()


def test_params_accepts_v2() -> None:
    params = CircuitParams.from_json(request(format="openqasm2", program=V2))
    assert params.format is Format.OPENQASM2


# Request: every rule refused as malformed.


def _without(key: str) -> dict:
    obj = request()
    del obj[key]
    return obj


MALFORMED_REQUESTS = {
    "not-a-dict": [request()],
    "not-a-dict-string": "{}",
    "missing-format": _without("format"),
    "missing-program": _without("program"),
    "missing-shots": _without("shots"),
    "unknown-key": request(problem="circuit"),
    "format-not-in-enum": request(format="qasm3"),
    "format-not-string": request(format=3),
    "program-too-large": request(program=padded_v3(MAX_PROGRAM_BYTES + 1)),
    "program-too-many-bytes": request(program=V3 + "// " + "é" * 40_000),
    "program-surrogate": request(program=V3 + "// \ud800"),
    "program-not-string": request(program=["OPENQASM 3.0;"]),
    "shots-zero": request(shots=0),
    "shots-too-many": request(shots=100_001),
    "shots-float": request(shots=100.0),
    "shots-true": request(shots=True),
    "shots-string": request(shots="100"),
    "shots-over-4300-digits": request(shots=10**5000),
    "backend-65-bytes": request(backend="a" * 65),
    "backend-empty": request(backend=""),
    "backend-uppercase": request(backend="Fake_torino"),
    "backend-leading-digit": request(backend="1fake"),
    "backend-trailing-newline": request(backend="fake_torino\n"),
    "backend-not-string": request(backend=7),
    "backend-surrogate": request(backend="\ud800"),
    "header-missing": request(program='include "stdgates.inc";\nqubit[1] q;\n'),
    "header-not-first": request(program='include "stdgates.inc";\nOPENQASM 3.0;\n'),
    "header-other-version": request(program=V3.replace("3.0", "3.1")),
    "header-2-format-3": request(format="openqasm3", program=V2),
    "header-3-format-2": request(format="openqasm2", program=V3),
}


@pytest.mark.parametrize("obj", MALFORMED_REQUESTS.values(), ids=MALFORMED_REQUESTS.keys())
def test_params_refuses_malformed(obj: object) -> None:
    refused(ErrorCode.MALFORMED, CircuitParams.from_json, obj)


def test_params_refuses_empty_program_by_size() -> None:
    # An empty program also has no header; the size rule must be the one that refuses it.
    err = refused(ErrorCode.MALFORMED, CircuitParams.from_json, request(program=""))
    assert "1 to 65536 bytes" in err.message


# Headers.


@pytest.mark.parametrize(
    ("header", "fmt"),
    [
        ("OPENQASM 2.0;", Format.OPENQASM2),
        ("OPENQASM 2;", Format.OPENQASM2),
        ("OPENQASM 3.0;", Format.OPENQASM3),
        ("OPENQASM 3;", Format.OPENQASM3),
    ],
)
@pytest.mark.parametrize(
    "lead",
    [
        "",
        "// a line comment\n",
        "/* a block\n   comment */",
        "// c\r",
        "\n\n  \t\n",
        "// one\n\n/* two */\n  // three\n/**/",
    ],
    ids=["bare", "line-comment", "block-comment", "line-comment-cr", "blank-lines", "mixed"],
)
def test_header_format_reads_every_spelling(header: str, fmt: Format, lead: str) -> None:
    assert header_format(f"{lead}{header}\nqubit[1] q;\n") is fmt


@pytest.mark.parametrize(
    "program",
    [
        "",
        "qubit[1] q;",
        "OPENQASM 4.0;",
        "OPENQASM 3.0",
        "/* unterminated OPENQASM 3.0;",
        "// OPENQASM 3.0;",
        "openqasm 3.0;",
        "\xa0OPENQASM 3.0;",
        "\x1cOPENQASM 3.0;",
    ],
)
def test_header_format_refuses(program: str) -> None:
    assert header_format(program) is None


# Result: round trip and every rule refused as internal.


def test_result_round_trip_and_sorted_counts() -> None:
    parsed = CircuitResult.from_json(result(counts={"11": 498, "00": 489, "10": 6, "01": 7}))
    encoded = parsed.to_json()
    assert list(encoded["counts"]) == ["00", "01", "10", "11"]
    assert CircuitResult.from_json(encoded) == parsed


def test_result_qpu_seconds_round_trip() -> None:
    parsed = CircuitResult.from_json(result(backend="ibm_fez", qpu_seconds=2))
    assert parsed.qpu_seconds == 2
    assert parsed.to_json()["qpu_seconds"] == 2
    assert CircuitResult.from_json(parsed.to_json()) == parsed
    assert CircuitResult.from_json(result(qpu_seconds=0)).qpu_seconds == 0


def test_result_without_qpu_seconds_writes_none() -> None:
    parsed = CircuitResult.from_json(result())
    assert parsed.qpu_seconds is None
    assert "qpu_seconds" not in parsed.to_json()


def test_result_accepts_256_bit_keys() -> None:
    parsed = CircuitResult.from_json(result(counts={"0" * 256: 1000}))
    assert parsed.counts == {"0" * 256: 1000}


MALFORMED_RESULTS = {
    "not-a-dict": [result()],
    "unknown-key": result(timing={"total_us": 1}),
    "missing-job-ref": {k: v for k, v in result().items() if k != "job_ref"},
    "sum-not-shots": result(counts={"00": 500, "11": 499}),
    "unequal-key-lengths": result(counts={"00": 500, "1": 500}),
    "key-not-binary": result(counts={"00": 500, "12": 500}),
    "key-empty": result(counts={"": 1000}),
    "count-zero": result(counts={"00": 1000, "11": 0}),
    "count-true": result(shots=1, counts={"0": True}),
    "count-float": result(counts={"00": 1000.0}),
    "keys-257-bits": result(counts={"0" * 257: 1000}),
    "counts-empty": result(counts={}),
    "shots-true": result(shots=True, counts={"0": 1}),
    "job-ref-empty": result(job_ref=""),
    "job-ref-129-bytes": result(job_ref="j" * 129),
    "job-ref-129-bytes-in-65-chars": result(job_ref="é" * 64 + "j"),
    "job-ref-surrogate": result(job_ref="\ud800"),
    "backend-surrogate": result(backend="\ud800"),
    "count-over-4300-digits": result(counts={"00": 10**5000}),
    "backend-empty": result(backend=""),
    "backend-65-bytes": result(backend="a" * 65),
    "backend-not-string": result(backend=7),
    "job-ref-not-string": result(job_ref=7),
    "shots-too-many": result(shots=100_001, counts={"0": 100_001}),
    "qpu-seconds-null": result(qpu_seconds=None),
    "qpu-seconds-negative": result(qpu_seconds=-1),
    "qpu-seconds-true": result(qpu_seconds=True),
    "qpu-seconds-float": result(qpu_seconds=1.5),
    "qpu-seconds-string": result(qpu_seconds="2"),
}


@pytest.mark.parametrize("obj", MALFORMED_RESULTS.values(), ids=MALFORMED_RESULTS.keys())
def test_result_refuses(obj: object) -> None:
    refused(ErrorCode.INTERNAL, CircuitResult.from_json, obj)


def test_result_accepts_128_byte_job_ref() -> None:
    assert CircuitResult.from_json(result(job_ref="j" * 128)).job_ref == "j" * 128


# Errors and exit codes.


def test_max_operations() -> None:
    assert MAX_OPERATIONS == 10_000


def test_exit_codes_match_table() -> None:
    assert EXIT_CODES == {
        ErrorCode.MALFORMED: 64,
        ErrorCode.UNSUPPORTED_PROGRAM: 64,
        ErrorCode.TOO_LARGE: 65,
        ErrorCode.BACKEND_UNKNOWN: 64,
        ErrorCode.BACKEND_UNAVAILABLE: 69,
        ErrorCode.PROVIDER_FAILED: 70,
        ErrorCode.INTERNAL: 70,
    }
    assert ErrorCode.TIMEOUT not in EXIT_CODES


def test_exit_codes_equal_solver_core_constants() -> None:
    assert EXIT_CODES[ErrorCode.MALFORMED] == session.EXIT_CONFIG_INVALID
    assert EXIT_CODES[ErrorCode.UNSUPPORTED_PROGRAM] == session.EXIT_CONFIG_INVALID
    assert EXIT_CODES[ErrorCode.BACKEND_UNKNOWN] == session.EXIT_CONFIG_INVALID
    assert EXIT_CODES[ErrorCode.TOO_LARGE] == session.EXIT_CAPACITY
    assert EXIT_CODES[ErrorCode.BACKEND_UNAVAILABLE] == session.EXIT_ENV_INCOMPATIBLE
    assert EXIT_CODES[ErrorCode.PROVIDER_FAILED] == session.EXIT_INTERNAL_FATAL
    assert EXIT_CODES[ErrorCode.INTERNAL] == session.EXIT_INTERNAL_FATAL


def test_solve_error_shape() -> None:
    err = SolveError(ErrorCode.TOO_LARGE, "too many\nqubits\r\n  here")
    assert err.to_json() == {"code": "too_large", "message": "too many qubits here"}
    assert err.exit_code == 65
    assert str(err) == err.message


def test_solve_error_message_is_one_line() -> None:
    err = SolveError(ErrorCode.INTERNAL, "a\vb\fc\x85d\u2028e\u2029f\r\ng")
    assert err.message.splitlines() == [err.message]
    assert err.message == "a b c d e f g"


def test_solve_error_message_with_surrogate() -> None:
    err = SolveError(ErrorCode.INTERNAL, "x\ud800y")
    err.message.encode("utf-8")
    assert err.message.startswith("x") and err.message.endswith("y")


def test_solve_error_truncates_message() -> None:
    err = SolveError(ErrorCode.INTERNAL, "é" * MAX_MESSAGE_BYTES)
    assert len(err.message.encode("utf-8")) <= MAX_MESSAGE_BYTES
    assert err.message == "é" * (MAX_MESSAGE_BYTES // 2)


@pytest.mark.parametrize("program", ["\xa0" + V3, "\x1c" + V3], ids=["nbsp", "x1c"])
def test_params_refuses_non_ascii_leading_whitespace(program: str) -> None:
    refused(ErrorCode.MALFORMED, CircuitParams.from_json, request(program=program))


@pytest.mark.parametrize("clone", [lambda e: pickle.loads(pickle.dumps(e)), copy.copy], ids=["pickle", "copy"])
def test_solve_error_pickles_and_copies(clone) -> None:
    err = SolveError(ErrorCode.TOO_LARGE, "too many qubits")
    again = clone(err)
    assert type(again) is SolveError
    assert again.code is ErrorCode.TOO_LARGE
    assert again.message == "too many qubits"
    assert again.exit_code == 65
