"""Transpile a circuit into the instruction set of one backend."""

from __future__ import annotations

from qiskit.circuit import QuantumCircuit
from qiskit.providers import BackendV2
from qiskit.transpiler import generate_preset_pass_manager

from quip_solver_qiskit.standard import ErrorCode, SolveError

# Level 2, not 1: level 1 keeps a trivial layout whenever it fits the coupling
# map, which on fake_torino puts a Bell pair on a qubit with a 17 % readout
# error. Level 2's noise-aware layout picks low-error qubits.
OPTIMIZATION_LEVEL = 2


def to_isa(circuit: QuantumCircuit, backend: BackendV2) -> QuantumCircuit:
    """The ISA circuit for ``backend``; a transpiler failure is ``unsupported_program``."""
    manager = generate_preset_pass_manager(backend=backend, optimization_level=OPTIMIZATION_LEVEL)
    try:
        return manager.run(circuit)
    # Any failure to map the circuit onto the backend is the program's.
    except Exception as exc:  # noqa: BLE001
        detail = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise SolveError(
            ErrorCode.UNSUPPORTED_PROGRAM,
            f"the circuit cannot be transpiled for {backend.name} ({detail})",
        ) from None
