"""solve() on fake_torino, and its refusals. No test contacts IBM."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Self

import pytest
from qiskit.providers.exceptions import QiskitBackendNotFoundError
from qiskit_ibm_runtime import Batch, RuntimeJobMaxTimeoutError, SamplerV2
from qiskit_ibm_runtime.fake_provider import FakeTorino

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
    assert result.qpu_seconds is None
    assert "qpu_seconds" not in result.to_json()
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


# A real machine, stubbed: the account, the backend, the batch, the sampler
# and its job. Nothing reaches IBM.

BELL = "qubit[2] q;\nbit[2] c;\nh q[0];\ncx q[0], q[1];\nc = measure q;\n"
JOB_ID = "d1hwjob0000000000000"


class PubResult:
    def join_data(self) -> PubResult:
        return self

    def get_counts(self) -> dict[str, int]:
        return {"00": 52, "11": 48}


@dataclass
class Hardware:
    """What the stubbed hardware job does, and what the sampler was given."""

    metrics: object = field(default_factory=lambda: {"usage": {"status": "complete", "qpu_charge_time_seconds": 2}})
    # When set, each metrics() call answers the next one; the last repeats.
    metrics_sequence: list[object] = field(default_factory=list)
    metrics_calls: int = 0
    failure: BaseException | None = None
    refusal: BaseException | None = None
    sampler_kwargs: list[dict] = field(default_factory=list)


class HardwareJob:
    def __init__(self, hw: Hardware) -> None:
        self._hw = hw

    def result(self) -> list[PubResult]:
        if self._hw.failure is not None:
            raise self._hw.failure
        return [PubResult()]

    def job_id(self) -> str:
        return JOB_ID

    def metrics(self) -> object:
        self._hw.metrics_calls += 1
        if self._hw.metrics_sequence:
            seq = self._hw.metrics_sequence
            return seq[min(self._hw.metrics_calls, len(seq)) - 1]
        if isinstance(self._hw.metrics, BaseException):
            raise self._hw.metrics
        return self._hw.metrics


@pytest.fixture
def hardware(monkeypatch: pytest.MonkeyPatch) -> Hardware:
    hw = Hardware()

    class Backend:
        name = "ibm_fez"
        num_qubits = 156

    class Service:
        def __init__(self, **kwargs: object) -> None:
            assert kwargs == {"channel": "ibm_quantum_platform", "token": TOKEN, "instance": INSTANCE}

        def backend(self, name: str) -> Backend:
            return Backend()

    class Batch:
        def __init__(self, **kwargs: object) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class Sampler:
        def __init__(self, **kwargs: object) -> None:
            hw.sampler_kwargs.append(kwargs)

        def run(self, *args: object, **kwargs: object) -> HardwareJob:
            if hw.refusal is not None:
                raise hw.refusal
            return HardwareJob(hw)

    monkeypatch.setattr(ibm, "QiskitRuntimeService", Service)
    monkeypatch.setattr(ibm, "USAGE_PAUSE_S", 0)
    monkeypatch.setattr(ibm, "Batch", Batch)
    monkeypatch.setattr(ibm, "SamplerV2", Sampler)
    # The stub backend has no target: run the circuit as written.
    monkeypatch.setattr(solver.transpile, "to_isa", lambda circuit, backend: circuit)
    return hw


def test_hardware_job_reports_qpu_seconds(hardware: Hardware) -> None:
    result = solve(v3(BELL, backend="ibm_fez"), CREDS)
    assert result.counts == {"00": 52, "11": 48}
    assert result.backend == "ibm_fez"
    assert result.job_ref == JOB_ID
    assert result.qpu_seconds == 2
    assert result.to_json()["qpu_seconds"] == 2


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"qpu_charge_time_seconds": 0}, 0),
        ({"qpu_charge_time_seconds": 1.2}, 2),
        ({"quantum_seconds": 3}, 3),
        ({"qpu_charge_time_seconds": 4, "quantum_seconds": 9}, 4),
        ({"qpu_charge_time_seconds": None, "quantum_seconds": 5}, 5),
    ],
)
def test_qpu_seconds_keys_and_rounding(hardware: Hardware, usage: dict, expected: int) -> None:
    hardware.metrics = {"usage": {"status": "complete", **usage}}
    assert solve(v3(BELL, backend="ibm_fez"), CREDS).qpu_seconds == expected


@pytest.mark.parametrize(
    "metrics",
    [
        {},
        {"usage": None},
        {"usage": {"status": "complete"}},
        {"usage": {"status": "complete", "qpu_charge_time_seconds": "2"}},
        {"usage": {"status": "complete", "qpu_charge_time_seconds": True}},
        {"usage": {"status": "complete", "qpu_charge_time_seconds": -1}},
        {"usage": {"status": "complete", "qpu_charge_time_seconds": float("nan")}},
        [],
    ],
    ids=["no-usage", "usage-null", "usage-empty", "string", "bool", "negative", "nan", "not-a-dict"],
)
def test_unreadable_usage_leaves_qpu_seconds_out(hardware: Hardware, metrics: object) -> None:
    hardware.metrics = metrics
    result = solve(v3(BELL, backend="ibm_fez"), CREDS)
    assert result.counts == {"00": 52, "11": 48}
    assert result.qpu_seconds is None
    assert "qpu_seconds" not in result.to_json()


def test_pending_then_complete_usage_gives_the_figure(hardware: Hardware) -> None:
    pending = {"usage": {"status": "pending", "qpu_charge_time_seconds": 0}}
    hardware.metrics_sequence = [pending, pending, {"usage": {"status": "complete", "qpu_charge_time_seconds": 3}}]
    assert solve(v3(BELL, backend="ibm_fez"), CREDS).qpu_seconds == 3
    assert hardware.metrics_calls == 3


@pytest.mark.parametrize(
    "usage",
    [{"status": "pending", "qpu_charge_time_seconds": 0}, {"qpu_charge_time_seconds": 2}],
    ids=["pending", "no-status"],
)
def test_usage_never_final_leaves_qpu_seconds_out(
    hardware: Hardware, usage: dict, caplog: pytest.LogCaptureFixture
) -> None:
    hardware.metrics = {"usage": usage}
    with caplog.at_level(logging.INFO, logger="quip_solver_qiskit"):
        result = solve(v3(BELL, backend="ibm_fez"), CREDS)
    assert result.counts == {"00": 52, "11": 48}
    assert result.qpu_seconds is None
    assert "qpu_seconds" not in result.to_json()
    assert hardware.metrics_calls == ibm.USAGE_TRIES
    assert len([r for r in caplog.records if "qpu_seconds" in r.getMessage()]) == 1


def test_usage_wait_is_bounded() -> None:
    assert (ibm.USAGE_TRIES - 1) * ibm.USAGE_PAUSE_S <= 10


def test_failed_usage_read_keeps_counts_and_hides_credentials(
    hardware: Hardware, caplog: pytest.LogCaptureFixture
) -> None:
    hardware.metrics = ConnectionError(f"metadata fetch for {TOKEN} on {INSTANCE} dropped")
    with caplog.at_level(logging.INFO, logger="quip_solver_qiskit"):
        result = solve(v3(BELL, backend="ibm_fez"), CREDS)
    assert result.counts == {"00": 52, "11": 48}
    assert result.qpu_seconds is None
    lines = [r.getMessage() for r in caplog.records if "qpu_seconds" in r.getMessage()]
    assert len(lines) == 1
    assert TOKEN not in lines[0]
    assert INSTANCE not in lines[0]


# The operator's per-job QPU limit.

LIMIT = {"QUIP_QISKIT_MAX_QPU_SECONDS": "30"}


def test_limit_sets_max_execution_time_on_hardware(hardware: Hardware) -> None:
    result = solve(v3(BELL, backend="ibm_fez"), {**CREDS, **LIMIT})
    assert result.counts == {"00": 52, "11": 48}
    assert hardware.sampler_kwargs[0]["options"] == {"max_execution_time": 30}


@pytest.mark.parametrize("env", [{}, {"QUIP_QISKIT_MAX_QPU_SECONDS": ""}], ids=["unset", "empty"])
def test_no_limit_sets_no_options(hardware: Hardware, env: dict[str, str]) -> None:
    solve(v3(BELL, backend="ibm_fez"), {**CREDS, **env})
    assert hardware.sampler_kwargs[0]["options"] is None


def test_fake_backend_ignores_limit(monkeypatch: pytest.MonkeyPatch, no_network: None) -> None:
    real_sampler = ibm.SamplerV2
    seen: list[dict] = []

    def recording(**kwargs: object) -> object:
        seen.append(kwargs)
        return real_sampler(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ibm, "SamplerV2", recording)
    result = solve(v3(BELL), LIMIT)
    assert sum(result.counts.values()) == 100
    assert seen[0]["options"] is None


BAD_LIMITS = ["0", "-1", "1.5", " 5", "5s", "abc", "\u0663", "1234567890", "9" * 5000]


@pytest.mark.parametrize("value", ["0", "abc", "9" * 5000], ids=["zero", "word", "huge"])
def test_fake_backend_ignores_bad_limit(value: str, no_network: None) -> None:
    result = solve(v3(BELL), {"QUIP_QISKIT_MAX_QPU_SECONDS": value})
    assert sum(result.counts.values()) == 100


@pytest.mark.parametrize("value", BAD_LIMITS, ids=range(len(BAD_LIMITS)))
def test_bad_limit_fails_hardware_job_as_unavailable(hardware: Hardware, value: str) -> None:
    env = {**CREDS, "QUIP_QISKIT_MAX_QPU_SECONDS": value}
    err = refused(v3(BELL, backend="ibm_fez"), env, ErrorCode.BACKEND_UNAVAILABLE)
    assert "QUIP_QISKIT_MAX_QPU_SECONDS" in err.message
    if len(value) > 32:
        assert value[:33] not in err.message
    assert TOKEN not in err.message
    assert hardware.sampler_kwargs == []


def test_largest_limit_is_accepted(hardware: Hardware) -> None:
    solve(v3(BELL, backend="ibm_fez"), {**CREDS, "QUIP_QISKIT_MAX_QPU_SECONDS": "999999999"})
    assert hardware.sampler_kwargs[0]["options"] == {"max_execution_time": 999_999_999}


def test_runtime_sampler_accepts_the_limit_option() -> None:
    # The real SamplerV2, so a rename of the option in a later runtime fails here.
    with Batch(backend=FakeTorino()) as batch:
        sampler = SamplerV2(mode=batch, options=ibm.sampler_options(30))
    assert sampler.options.max_execution_time == 30


def test_job_over_limit_is_provider_failed(hardware: Hardware) -> None:
    hardware.failure = RuntimeJobMaxTimeoutError(f"Job {JOB_ID} exceeded max execution time for {TOKEN}")
    err = refused(v3(BELL, backend="ibm_fez"), {**CREDS, **LIMIT}, ErrorCode.PROVIDER_FAILED)
    assert "exceeded its QPU time limit" in err.message
    assert "30 seconds requested" in err.message
    assert JOB_ID in err.message
    assert TOKEN not in err.message


def test_max_timeout_without_limit_is_a_plain_failure(hardware: Hardware) -> None:
    hardware.failure = RuntimeJobMaxTimeoutError("timed out")
    err = refused(v3(BELL, backend="ibm_fez"), CREDS, ErrorCode.PROVIDER_FAILED)
    assert "limit" not in err.message
    assert "timed out" in err.message


@pytest.mark.parametrize("env", [{}, LIMIT], ids=["no-limit", "limit"])
def test_submission_failure_is_provider_failed(hardware: Hardware, env: dict[str, str]) -> None:
    hardware.refusal = ValueError(f"max_execution_time must be at least 300 ({INSTANCE})")
    err = refused(v3(BELL, backend="ibm_fez"), {**CREDS, **env}, ErrorCode.PROVIDER_FAILED)
    assert "at least 300" in err.message
    assert INSTANCE not in err.message


# The instance's machines and usage, for --backends.

USAGE = {
    "instance_id": INSTANCE,
    "plan_id": "plan-not-real",
    "usage_consumed_seconds": 2,
    "usage_consumed_ru": 0.033334,
    "usage_period": {"start_time": "2026-11-15T09:11:38.256Z", "end_time": "2026-12-13T09:11:38.256Z"},
    "usage_limit_seconds": 600,
    "usage_limit_ru": 10,
    "usage_limit_reached": False,
    "usage_remaining_seconds": 598,
    "usage_remaining_ru": 9.966666,
}


@dataclass
class Account:
    """What the stubbed account answers, and the filters it was asked with."""

    names: list[str] = field(default_factory=lambda: ["ibm_marrakesh", "ibm_fez", "ibm_kingston"])
    usage: object = field(default_factory=lambda: dict(USAGE))
    listing_failure: BaseException | None = None
    filters: list[dict] = field(default_factory=list)


@pytest.fixture
def account(monkeypatch: pytest.MonkeyPatch) -> Account:
    acct = Account()

    class Listed:
        def __init__(self, name: str) -> None:
            self.name = name

    class Service:
        def __init__(self, **kwargs: object) -> None:
            assert kwargs == {"channel": "ibm_quantum_platform", "token": TOKEN, "instance": INSTANCE}

        def backends(self, **kwargs: object) -> list[Listed]:
            acct.filters.append(kwargs)
            if acct.listing_failure is not None:
                raise acct.listing_failure
            return [Listed(name) for name in acct.names]

        def usage(self) -> object:
            if isinstance(acct.usage, BaseException):
                raise acct.usage
            return acct.usage

    monkeypatch.setattr(ibm, "QiskitRuntimeService", Service)
    return acct


def test_overview_lists_operational_machines_and_usage(account: Account) -> None:
    overview = ibm.IbmProvider(CREDS).overview()
    assert account.filters == [{"operational": True}]
    assert overview == {
        "backends": ["ibm_fez", "ibm_kingston", "ibm_marrakesh"],
        "usage": {
            "limit_seconds": 600,
            "used_seconds": 2,
            "remaining_seconds": 598,
            "period_start": "2026-11-15T09:11:38.256Z",
            "period_end": "2026-12-13T09:11:38.256Z",
        },
    }
    assert INSTANCE not in repr(overview)


def test_overview_ignores_bad_limit(account: Account) -> None:
    env = {**CREDS, "QUIP_QISKIT_MAX_QPU_SECONDS": "0"}
    assert ibm.IbmProvider(env).overview()["backends"] == ["ibm_fez", "ibm_kingston", "ibm_marrakesh"]


def test_overview_leaves_out_fake_machines(account: Account) -> None:
    account.names = ["ibm_fez", "fake_torino", "ibm_fez"]
    assert ibm.IbmProvider(CREDS).overview()["backends"] == ["ibm_fez"]


def test_overview_missing_usage_keys_are_null(account: Account) -> None:
    account.usage = {"usage_consumed_seconds": 7, "usage_period": None, "usage_limit_seconds": "lots"}
    assert ibm.IbmProvider(CREDS).overview()["usage"] == {
        "limit_seconds": None,
        "used_seconds": 7,
        "remaining_seconds": None,
        "period_start": None,
        "period_end": None,
    }


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"usage_allocation_seconds": 900}, 900),
        ({"usage_limit_seconds": 600, "usage_allocation_seconds": 900}, 600),
        ({"usage_limit_seconds": None, "usage_allocation_seconds": 900}, 900),
    ],
    ids=["allocation-only", "limit-wins", "limit-null"],
)
def test_overview_limit_falls_back_to_allocation(account: Account, usage: dict, expected: int) -> None:
    account.usage = usage
    usage_out = ibm.IbmProvider(CREDS).overview()["usage"]
    assert usage_out is not None
    assert usage_out["limit_seconds"] == expected


def test_overview_failed_usage_is_null(account: Account, caplog: pytest.LogCaptureFixture) -> None:
    account.usage = ConnectionError(f"usage for {INSTANCE} with {TOKEN} dropped")
    with caplog.at_level(logging.INFO, logger="quip_solver_qiskit"):
        overview = ibm.IbmProvider(CREDS).overview()
    assert overview["backends"] == ["ibm_fez", "ibm_kingston", "ibm_marrakesh"]
    assert overview["usage"] is None
    assert TOKEN not in caplog.text
    assert INSTANCE not in caplog.text


def test_overview_usage_not_an_object_is_null(account: Account) -> None:
    account.usage = ["not", "an", "object"]
    assert ibm.IbmProvider(CREDS).overview()["usage"] is None


def test_overview_listing_failure_is_unavailable(account: Account) -> None:
    account.listing_failure = ConnectionError(f"listing for {TOKEN} dropped")
    with pytest.raises(SolveError) as info:
        ibm.IbmProvider(CREDS).overview()
    assert info.value.code == ErrorCode.BACKEND_UNAVAILABLE
    assert TOKEN not in info.value.message


@pytest.mark.parametrize("env", [{}, {"IBM_QUANTUM_TOKEN": TOKEN}], ids=["none", "token-only"])
def test_overview_without_credentials_is_unavailable(env: dict[str, str], no_network: None) -> None:
    with pytest.raises(SolveError) as info:
        ibm.IbmProvider(env).overview()
    assert info.value.code == ErrorCode.BACKEND_UNAVAILABLE
    assert "IBM_QUANTUM_TOKEN" in info.value.message
    assert TOKEN not in info.value.message


def test_overview_rejected_account_hides_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    def rejected(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"401: token {TOKEN} for {INSTANCE} is not valid")

    monkeypatch.setattr(ibm, "QiskitRuntimeService", rejected)
    with pytest.raises(SolveError) as info:
        ibm.IbmProvider(CREDS).overview()
    assert info.value.code == ErrorCode.BACKEND_UNAVAILABLE
    assert TOKEN not in info.value.message
    assert INSTANCE not in info.value.message
