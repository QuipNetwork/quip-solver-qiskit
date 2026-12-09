"""Transpile: circuits into a backend's instruction set. Nothing here runs a circuit."""

from __future__ import annotations

import pytest

from quip_solver_qiskit.intake import load
from quip_solver_qiskit.providers.ibm import IbmProvider
from quip_solver_qiskit.standard import CircuitParams, ErrorCode, Format, SolveError
from quip_solver_qiskit.tests.conftest import bell_program
from quip_solver_qiskit.transpile import to_isa


@pytest.mark.parametrize("fmt", list(Format), ids=[f.value for f in Format])
def test_bell_uses_only_target_gates(fmt: Format) -> None:
    backend = IbmProvider({}).backend("fake_torino")
    circuit = load(CircuitParams(format=fmt, program=bell_program(fmt), shots=100))
    isa = to_isa(circuit, backend)
    ops = set(isa.count_ops())
    assert ops
    assert ops <= set(backend.operation_names)
    assert "h" not in ops
    assert "cx" not in ops


def test_circuit_wider_than_backend_is_unsupported() -> None:
    backend = IbmProvider({}).backend("fake_manila")  # 5 qubits
    program = 'OPENQASM 3.0;\ninclude "stdgates.inc";\nqubit[6] q;\nbit[6] c;\nh q[0];\nc = measure q;\n'
    circuit = load(CircuitParams(format=Format.OPENQASM3, program=program, shots=100))
    with pytest.raises(SolveError) as info:
        to_isa(circuit, backend)
    assert info.value.code == ErrorCode.UNSUPPORTED_PROGRAM
    assert "fake_manila" in info.value.message
