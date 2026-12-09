"""Shared test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from quip_solver_qiskit.standard import CircuitParams, Format

FIXTURES = Path(__file__).parent / "fixtures"

BELL_FILES = {
    Format.OPENQASM2: FIXTURES / "bell_v2.qasm",
    Format.OPENQASM3: FIXTURES / "bell_v3.qasm",
}


def bell_program(fmt: Format) -> str:
    """The 2-qubit Bell circuit, measured into c[2], in the given format."""
    return BELL_FILES[fmt].read_text(encoding="utf-8")


@pytest.fixture(params=list(Format), ids=[f.value for f in Format])
def bell_params(request: pytest.FixtureRequest) -> CircuitParams:
    """A Bell circuit request at 200 shots on fake_torino, in each format."""
    fmt: Format = request.param
    return CircuitParams(format=fmt, program=bell_program(fmt), shots=200, backend="fake_torino")
