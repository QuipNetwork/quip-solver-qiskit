"""OpenQASM 2 and 3 to a ``QuantumCircuit``, under the V0 payload profile.

``load`` parses the program with the loader its format names, then walks the
circuit, the blocks of every control-flow op included, and refuses what the
profile excludes: unbound parameters, loops, ``switch``, ``delay``, ``box``,
nested control flow (which covers ``else if``), and a circuit that measures
nothing. Features the importers refuse themselves (``def``, ``duration``,
``stretch``, ``defcal``, ``cal``) arrive as loader errors.
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Callable

from qiskit import qasm2, qasm3
from qiskit.circuit import ControlFlowOp, QuantumCircuit

from quip_solver_qiskit.standard import (
    MAX_CLBITS,
    CircuitParams,
    ErrorCode,
    Format,
    SolveError,
)

_LOADERS: dict[Format, Callable[[str], QuantumCircuit]] = {
    Format.OPENQASM2: qasm2.loads,
    Format.OPENQASM3: qasm3.loads,
}

# Op name to the feature named in the refusal.
_REFUSED_OPS = {
    "for_loop": "loops are not accepted",
    "while_loop": "loops are not accepted",
    "switch_case": "switch is not accepted",
    "delay": "delay is not accepted",
    "box": "box is not accepted",
}


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _refuse(message: str) -> SolveError:
    return SolveError(ErrorCode.UNSUPPORTED_PROGRAM, message)


def _parse(params: CircuitParams) -> QuantumCircuit:
    loader = _LOADERS[params.format]
    # The OpenQASM 3 parser prints syntax errors to stderr and raises a bare
    # "parse failed"; capture the printed line to name the error instead.
    printed = io.StringIO()
    try:
        with contextlib.redirect_stderr(printed):
            return loader(params.program)
    # The loaders share no exception base (openqasm3's parse error derives from
    # Exception directly), and any of them is a program that does not load.
    except Exception as exc:  # noqa: BLE001
        detail = _first_line(str(exc)) or type(exc).__name__
        extra = _first_line(printed.getvalue())
        if extra:
            detail = f"{detail}: {extra}"
        raise _refuse(f"the program does not load ({detail})") from None


def _walk(circuit: QuantumCircuit, inside_if: bool) -> bool:
    """Refuse excluded ops in ``circuit``; return whether it measures anything."""
    measures = False
    for instruction in circuit.data:
        op = instruction.operation
        if op.name in _REFUSED_OPS:
            raise _refuse(f"{_REFUSED_OPS[op.name]} ({op.name})")
        if op.name == "measure":
            measures = True
        if isinstance(op, ControlFlowOp):
            is_if = op.name == "if_else"
            if is_if and inside_if:
                raise _refuse("nested control flow is not accepted (if_else inside if_else, including else if)")
            for block in op.blocks:
                if _walk(block, inside_if or is_if):
                    measures = True
    return measures


def load(params: CircuitParams) -> QuantumCircuit:
    """Parse ``params.program`` and apply the payload profile.

    Raises ``SolveError(UNSUPPORTED_PROGRAM)`` for a program that does not
    load or uses a refused feature, and ``SolveError(TOO_LARGE)`` for more
    than ``MAX_CLBITS`` classical bits.
    """
    circuit = _parse(params)
    if circuit.parameters:
        names = ", ".join(sorted(p.name for p in circuit.parameters))
        raise _refuse(f"unbound parameters are not accepted ({names})")
    if not _walk(circuit, inside_if=False):
        raise _refuse("the circuit measures nothing (no measure)")
    if circuit.num_clbits > MAX_CLBITS:
        raise SolveError(
            ErrorCode.TOO_LARGE,
            f"{circuit.num_clbits} classical bits, at most {MAX_CLBITS} are accepted",
        )
    return circuit
