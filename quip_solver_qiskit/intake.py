"""OpenQASM 2 and 3 to a ``QuantumCircuit``, under the V0 payload profile.

``load`` parses the program with the loader its format names, then walks the
circuit, the blocks of every control-flow op included, and refuses what the
profile excludes: unbound parameters, loops, ``switch``, ``delay``, ``box``,
nested control flow (which covers ``else if``), and a circuit that measures
nothing, or a classical bit outside a register. Custom gate definitions are
walked too, so a ``delay`` inside a ``gate`` body is refused. Features the
importers refuse themselves (``def``, ``duration``,
``stretch``, ``defcal``, ``cal``) arrive as loader errors.
"""

from __future__ import annotations

import contextlib
import functools
import io
from collections.abc import Callable

from qiskit import qasm2, qasm3
from qiskit.circuit import (
    BoxOp,
    ControlFlowOp,
    Delay,
    ForLoopOp,
    IfElseOp,
    Instruction,
    QuantumCircuit,
    SwitchCaseOp,
    WhileLoopOp,
)
from qiskit.circuit.library import get_standard_gate_name_mapping

from quip_solver_qiskit.standard import (
    MAX_CLBITS,
    CircuitParams,
    ErrorCode,
    Format,
    SolveError,
)

_LOADERS: dict[Format, Callable[[str], QuantumCircuit]] = {
    # No include path: `qelib1.inc` is built in, and any other include must
    # not open a file on the solver's host.
    Format.OPENQASM2: functools.partial(qasm2.loads, include_path=()),
    Format.OPENQASM3: qasm3.loads,
}

# Op type to the feature named in the refusal. Matched by type, not name: an
# OpenQASM 2 program may name its own gate `box` or `delay`.
_REFUSED_OPS: tuple[tuple[type[Instruction], str], ...] = (
    (ForLoopOp, "loops are not accepted"),
    (WhileLoopOp, "loops are not accepted"),
    (SwitchCaseOp, "switch is not accepted"),
    (Delay, "delay is not accepted"),
    (BoxOp, "box is not accepted"),
)

_STANDARD_GATES = get_standard_gate_name_mapping()


def _is_standard(op: Instruction) -> bool:
    standard = _STANDARD_GATES.get(op.name)
    return standard is not None and type(op) is type(standard)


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


def _walk(circuit: QuantumCircuit, inside_if: bool, seen_gates: set[str]) -> bool:
    """Refuse excluded ops in ``circuit``; return whether it measures anything.

    Descends into control-flow blocks and into the definition of each custom
    gate, once per gate name (``seen_gates``), so nested definitions cost
    one walk each.
    """
    measures = False
    for instruction in circuit.data:
        op = instruction.operation
        for refused_type, feature in _REFUSED_OPS:
            if isinstance(op, refused_type):
                raise _refuse(f"{feature} ({op.name})")
        if op.name == "measure":
            measures = True
        if isinstance(op, ControlFlowOp):
            is_if = isinstance(op, IfElseOp)
            if is_if and inside_if:
                raise _refuse("nested control flow is not accepted (if_else inside if_else, including else if)")
            for block in op.blocks:
                if _walk(block, inside_if or is_if, seen_gates):
                    measures = True
        elif not _is_standard(op) and op.name not in seen_gates:
            seen_gates.add(op.name)
            definition = op.definition
            if definition is not None and _walk(definition, inside_if, seen_gates):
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
    if not _walk(circuit, inside_if=False, seen_gates=set()):
        raise _refuse("the circuit measures nothing (no measure)")
    for bit in circuit.clbits:
        if not circuit.find_bit(bit).registers:
            raise _refuse("classical bits outside a register are not accepted (declare bit[1] c)")
    if circuit.num_clbits > MAX_CLBITS:
        raise SolveError(
            ErrorCode.TOO_LARGE,
            f"{circuit.num_clbits} classical bits, at most {MAX_CLBITS} are accepted",
        )
    return circuit
