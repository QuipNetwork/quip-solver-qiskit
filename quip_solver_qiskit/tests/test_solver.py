"""solve() on fake_torino, and its refusals. No test contacts IBM."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from qiskit.providers.exceptions import QiskitBackendNotFoundError

from quip_solver_qiskit import solver
from quip_solver_qiskit.providers import ibm
from quip_solver_qiskit.solver import DEFAULT_BACKEND, configured_backend, solve
from quip_solver_qiskit.standard import (
    CircuitParams,
    CircuitResult,
    ErrorCode,
    Format,
    SolveError,
)

H3 = 'OPENQASM 3.0;\ninclude "stdgates.inc";\n'
TOKEN = "tok-not-a-real-key-7f3a"
INSTANCE = "crn:v1:not-a-real-instance"
CREDS = {"IBM_QUANTUM_TOKEN": TOKEN, "IBM_QUANTUM_INSTANCE": INSTANCE}


def v3(body: str, shots: int = 100, backend: str | None = "fake_torino") -> CircuitParams:
    return CircuitParams(format=Format.OPENQASM3, program=H3 + body, shots=shots, backend=backend)


def refused(p: CircuitParams, env: dict[str, str], code: ErrorCode) -> SolveError:
    with pytest.raises(SolveError) as info:
        solve(p, env)
    assert info.value.code == code
    return info.value


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail the test if anything constructs a QiskitRuntimeService.

    The provider turns any constructor exception into backend_unavailable,
    so raising alone could pass unnoticed: record each construction and
    assert none at teardown.
    """
    constructed: list[object] = []

    def forbidden(*args: object, **kwargs: object) -> None:
        constructed.append(kwargs)
        raise AssertionError("QiskitRuntimeService was constructed")

    monkeypatch.setattr(ibm, "QiskitRuntimeService", forbidden)
    yield
    assert not constructed, "QiskitRuntimeService was constructed"


@pytest.fixture
def no_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if anything transpiles or runs a circuit."""

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the circuit was transpiled or run")

    monkeypatch.setattr(solver.transpile, "to_isa", forbidden)
    monkeypatch.setattr(ibm.IbmProvider, "execute", forbidden)


def test_bell_on_fake_torino(bell_params: CircuitParams, no_network: None) -> None:
    result = solve(bell_params, {})
    assert sum(result.counts.values()) == 200
    assert result.shots == 200
    assert all(len(key) == 2 for key in result.counts)
    correlated = result.counts.get("00", 0) + result.counts.get("11", 0)
    assert correlated >= 0.8 * 200, result.counts
    assert result.backend == "fake_torino"
    assert result.job_ref
    CircuitResult.from_json(result.to_json())


def test_bit_order_last_register_leftmost(no_network: None) -> None:
    # a[0] = 1, b = 10 (b[1] = 1, b[0] = 0), d[0] = 0: expect "d b1 b0 a0" = "0101".
    program = (
        "qubit[4] q;\nbit[1] a;\nbit[2] b;\nbit[1] d;\n"
        "x q[0];\nx q[2];\n"
        "a[0] = measure q[0];\nb[0] = measure q[1];\nb[1] = measure q[2];\nd[0] = measure q[3];\n"
    )
    result = solve(v3(program, shots=200), {})
    assert all(len(key) == 4 for key in result.counts)
    assert max(result.counts, key=lambda k: result.counts[k]) == "0101", result.counts


def test_seventeen_qubit_ghz_is_too_large(no_network: None, no_run: None) -> None:
    body = "qubit[17] q;\nbit[17] c;\nh q[0];\n"
    body += "".join(f"cx q[{i}], q[{i + 1}];\n" for i in range(16))
    body += "c = measure q;\n"
    err = refused(v3(body), {}, ErrorCode.TOO_LARGE)
    assert "17" in err.message


def test_wider_than_small_fake_is_too_large(no_network: None, no_run: None) -> None:
    # fake_manila has 5 qubits, fewer than the 16 allowed on any fake.
    body = "qubit[6] q;\nbit[6] c;\nh q[0];\nc = measure q;\n"
    err = refused(v3(body, backend="fake_manila"), {}, ErrorCode.TOO_LARGE)
    assert "at most 5" in err.message


def test_unknown_fake_backend(no_network: None, no_run: None) -> None:
    refused(v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", backend="fake_nowhere"), {}, ErrorCode.BACKEND_UNKNOWN)


def test_real_backend_without_credentials(no_network: None, no_run: None) -> None:
    err = refused(
        v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", backend="ibm_torino"),
        {},
        ErrorCode.BACKEND_UNAVAILABLE,
    )
    assert "IBM_QUANTUM_TOKEN" in err.message


def test_real_backend_with_only_a_token(no_network: None, no_run: None) -> None:
    err = refused(
        v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", backend="ibm_torino"),
        {"IBM_QUANTUM_TOKEN": TOKEN},
        ErrorCode.BACKEND_UNAVAILABLE,
    )
    assert TOKEN not in err.message


def test_rejected_account_hides_credentials(monkeypatch: pytest.MonkeyPatch, no_run: None) -> None:
    def rejected(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"401: token {TOKEN} for {INSTANCE} is not valid")

    monkeypatch.setattr(ibm, "QiskitRuntimeService", rejected)
    err = refused(
        v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", backend="ibm_torino"),
        CREDS,
        ErrorCode.BACKEND_UNAVAILABLE,
    )
    assert TOKEN not in err.message
    assert INSTANCE not in err.message


def test_unknown_real_backend(monkeypatch: pytest.MonkeyPatch, no_run: None) -> None:
    class Service:
        def __init__(self, **kwargs: object) -> None:
            assert kwargs == {"channel": "ibm_quantum_platform", "token": TOKEN, "instance": INSTANCE}

        def backend(self, name: str) -> None:
            raise QiskitBackendNotFoundError("No backend matches the criteria.")

    monkeypatch.setattr(ibm, "QiskitRuntimeService", Service)
    refused(
        v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", backend="ibm_nowhere"),
        CREDS,
        ErrorCode.BACKEND_UNKNOWN,
    )


def test_backend_properties_failure_is_unavailable(monkeypatch: pytest.MonkeyPatch, no_run: None) -> None:
    class Backend:
        name = "ibm_torino"

        @property
        def num_qubits(self) -> int:
            raise ConnectionError(f"properties fetch dropped for {TOKEN}")

    class Service:
        def __init__(self, **kwargs: object) -> None:
            pass

        def backend(self, name: str) -> Backend:
            return Backend()

    monkeypatch.setattr(ibm, "QiskitRuntimeService", Service)
    err = refused(
        v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", backend="ibm_torino"),
        CREDS,
        ErrorCode.BACKEND_UNAVAILABLE,
    )
    assert TOKEN not in err.message


def test_failed_job_is_provider_failed(monkeypatch: pytest.MonkeyPatch, no_network: None) -> None:
    class Sampler:
        def __init__(self, **kwargs: object) -> None:
            pass

        def run(self, *args: object, **kwargs: object) -> None:
            raise RuntimeError("job cancelled")

    monkeypatch.setattr(ibm, "SamplerV2", Sampler)
    err = refused(v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n"), {}, ErrorCode.PROVIDER_FAILED)
    assert "cancelled" in err.message


def test_unexpected_exception_is_internal(monkeypatch: pytest.MonkeyPatch, no_network: None) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise KeyError("boom")

    monkeypatch.setattr(solver.transpile, "to_isa", broken)
    refused(v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n"), {}, ErrorCode.INTERNAL)


def test_unsupported_program_before_backend(no_network: None, no_run: None) -> None:
    refused(v3("qubit[1] q;\nbit[1] c;\nx q[0];\n", backend="ibm_torino"), {}, ErrorCode.UNSUPPORTED_PROGRAM)


def test_configured_backend() -> None:
    assert configured_backend({}) == DEFAULT_BACKEND == "fake_torino"
    assert configured_backend({"QUIP_QISKIT_BACKEND": ""}) == "fake_torino"
    assert configured_backend({"QUIP_QISKIT_BACKEND": "ibm_torino"}) == "ibm_torino"


def test_request_without_backend_uses_configured(no_network: None, no_run: None) -> None:
    err = refused(
        v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", backend=None),
        {"QUIP_QISKIT_BACKEND": "fake_nowhere"},
        ErrorCode.BACKEND_UNKNOWN,
    )
    assert "fake_nowhere" in err.message
