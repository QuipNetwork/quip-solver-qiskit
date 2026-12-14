"""The command line, run as ``python -m quip_solver_qiskit``. No test contacts IBM."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest

from quip_solver_qiskit import cli
from quip_solver_qiskit.providers import ibm
from quip_solver_qiskit.standard import CircuitResult, ErrorCode, Format, SolveError
from quip_solver_qiskit.tests.conftest import bell_program

SCRUBBED = (
    "QUIP_QISKIT_BACKEND",
    "QUIP_QISKIT_MAX_QPU_SECONDS",
    "IBM_QUANTUM_TOKEN",
    "IBM_QUANTUM_INSTANCE",
    "QISKIT_IBM_TOKEN",
    "QISKIT_IBM_INSTANCE",
)


def run(*args: str, stdin: str = "", env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if k not in SCRUBBED}
    return subprocess.run(
        [sys.executable, "-m", "quip_solver_qiskit", *args],
        input=stdin,
        capture_output=True,
        text=True,
        env={**base, **(env or {})},
        timeout=300,
        check=False,
    )


def bell_request(**extra: object) -> dict:
    request: dict = {"problem": "circuit", "format": "openqasm3", "program": bell_program(Format.OPENQASM3), "shots": 100}
    request.update(extra)
    return request


def last_error(proc: subprocess.CompletedProcess[str]) -> dict:
    lines = proc.stderr.strip().splitlines()
    assert lines, "stderr is empty"
    return json.loads(lines[-1])


def test_capabilities() -> None:
    proc = run("--capabilities")
    assert proc.returncode == 0
    caps = json.loads(proc.stdout)
    assert caps["supportedKinds"] == ["GATE_CIRCUIT"]
    assert caps["backend"] == "exec"
    assert caps["algorithm"] == "external"
    assert isinstance(caps["protocolVersion"], int)


def test_solve_bell() -> None:
    proc = run("--solve", stdin=json.dumps(bell_request()))
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert len(lines) == 1
    assert proc.stdout.endswith("\n")
    line = json.loads(lines[0])
    timing = line.pop("timing")
    assert isinstance(timing["total_us"], int)
    result = CircuitResult.from_json(line)
    assert result.shots == 100
    assert result.backend == "fake_torino"


@pytest.mark.parametrize(
    "stdin",
    [
        json.dumps({k: v for k, v in bell_request().items() if k != "problem"}),
        json.dumps(bell_request(problem="ising")),
        json.dumps(bell_request(colour="blue")),
        "not json",
        "[1, 2]",
        "1" * 5000,
    ],
    ids=["no-problem", "problem-ising", "unknown-key", "not-json", "not-object", "huge-int"],
)
def test_solve_malformed(stdin: str) -> None:
    proc = run("--solve", stdin=stdin)
    assert proc.returncode == 64
    assert proc.stdout == ""
    assert last_error(proc)["code"] == "malformed"


def test_solve_unparseable_program() -> None:
    program = "OPENQASM 3.0;\nqubit[2 q\n"
    proc = run("--solve", stdin=json.dumps(bell_request(program=program)))
    assert proc.returncode == 64
    assert proc.stdout == ""
    assert last_error(proc)["code"] == "unsupported_program"


def test_solve_real_backend_without_credentials() -> None:
    proc = run("--solve", stdin=json.dumps(bell_request(backend="ibm_torino")))
    assert proc.returncode == 69
    assert proc.stdout == ""
    error = last_error(proc)
    assert error["code"] == "backend_unavailable"
    assert "IBM_QUANTUM_TOKEN" in error["message"]


def test_solve_on_fake_ignores_bad_qpu_limit() -> None:
    proc = run("--solve", stdin=json.dumps(bell_request()), env={"QUIP_QISKIT_MAX_QPU_SECONDS": "0"})
    assert proc.returncode == 0
    assert CircuitResult.from_json({k: v for k, v in json.loads(proc.stdout).items() if k != "timing"}).shots == 100


def test_check_ignores_bad_qpu_limit() -> None:
    assert run("--check", env={"QUIP_QISKIT_MAX_QPU_SECONDS": "not a number"}).returncode == 0


def test_check_default_backend() -> None:
    assert run("--check").returncode == 0


def test_check_real_backend_without_credentials() -> None:
    proc = run("--check", env={"QUIP_QISKIT_BACKEND": "ibm_torino"})
    assert proc.returncode == 69
    assert last_error(proc)["code"] == "backend_unavailable"


def test_backends_without_credentials() -> None:
    proc = run("--backends")
    assert proc.returncode == 69
    assert proc.stdout == ""
    error = last_error(proc)
    assert error["code"] == "backend_unavailable"
    assert "IBM_QUANTUM_TOKEN" in error["message"]


def test_backends_prints_one_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    overview = {"backends": ["ibm_fez"], "usage": None}

    def stub(self: object) -> dict:
        print("library chatter")
        return overview

    monkeypatch.setattr(ibm.IbmProvider, "overview", stub)
    assert cli.main(["--backends"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == [json.dumps(overview)]
    assert "library chatter" in err


def test_backends_refusal_is_an_error_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(self: object) -> dict:
        raise SolveError(ErrorCode.BACKEND_UNAVAILABLE, "could not open the IBM Quantum account (RuntimeError)")

    monkeypatch.setattr(ibm.IbmProvider, "overview", refused)
    assert cli.main(["--backends"]) == 69
    out, err = capsys.readouterr()
    assert out == ""
    assert json.loads(err.strip().splitlines()[-1])["code"] == "backend_unavailable"


def test_backends_and_check_together_exit_64() -> None:
    assert run("--backends", "--check").returncode == 64


def test_quip_coordinator_exits_64() -> None:
    proc = run("--quip-coordinator", "unix:///x")
    assert proc.returncode == 64
    assert proc.stdout == ""


def test_no_mode_exits_64() -> None:
    assert run().returncode == 64


def test_abbreviated_mode_exits_64() -> None:
    proc = run("--sol", stdin=json.dumps(bell_request()))
    assert proc.returncode == 64
    assert proc.stdout == ""


@pytest.mark.parametrize(("mode", "code"), [("--solve", 70), ("--check", 69)])
def test_solver_import_failure_is_an_error_line(
    mode: str, code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "quip_solver_qiskit.solver", None)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(bell_request()).encode())))
    assert cli.main([mode]) == code
    out, err = capsys.readouterr()
    assert out == ""
    error = json.loads(err.strip().splitlines()[-1])
    assert error["code"] == "internal"
    assert "ModuleNotFoundError" in error["message"]
