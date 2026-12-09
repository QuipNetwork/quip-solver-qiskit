"""OpenQASM 2 and 3 to a ``QuantumCircuit``, under the V0 payload profile.

``load`` parses the program with the loader its format names, then walks the
circuit, the blocks of every control-flow op included, and refuses what the
profile excludes: unbound parameters, loops, ``switch``, ``delay``, ``box``,
nested control flow (which covers ``else if``), and a circuit that measures
nothing, a classical bit outside a register, and a classical register with a
name Qiskit's result container reserves. Custom gate definitions are expanded
too, so a ``delay`` inside a ``gate`` body is refused, and more than
``MAX_OPERATIONS`` operations after expansion is ``too_large``. Features the
importers refuse themselves (``def``, ``duration``, ``stretch``, ``defcal``,
``cal``) arrive as loader errors.
"""

from __future__ import annotations

import contextlib
import functools
import io
from collections.abc import Callable, Iterator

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
    MAX_OPERATIONS,
    CircuitParams,
    ErrorCode,
    Format,
    SolveError,
)

# The gates `qasm2.dumps` writes beyond the original `qelib1.inc` (sx, swap,
# p, cp, rzz and the rest), so a Qiskit export loads. Without `delay`, which
# the profile refuses and a program may use as its own gate name, and without
# `u0`, OpenQASM 2's delay, whose definition is n identity gates built before
# the walk can count them (`qasm2.dumps` never writes it).
_QASM2_LEGACY_GATES = tuple(
    instruction
    for instruction in qasm2.LEGACY_CUSTOM_INSTRUCTIONS
    if instruction.name not in {"delay", "u0"}
)

# The gate classes the legacy set constructs. Two of them (`c3x`, `c4x`) load
# as gates named `mcx`, which is not in the standard name table; each still
# counts as one operation. Matched by class, so an `mcx` built another way
# (an OpenQASM 3 `ctrl(3) @ x`) is not covered.
_QASM2_LEGACY_CLASSES = tuple(
    instruction.constructor for instruction in _QASM2_LEGACY_GATES if isinstance(instruction.constructor, type)
)

_LOADERS: dict[Format, Callable[[str], QuantumCircuit]] = {
    # No include path: `qelib1.inc` is built in, and any other include must
    # not open a file on the solver's host.
    Format.OPENQASM2: functools.partial(
        qasm2.loads, include_path=(), custom_instructions=_QASM2_LEGACY_GATES
    ),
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

# Names Qiskit's result container (DataBin) reserves; a classical register so
# named makes the Sampler fail before anything runs.
RESERVED_REGISTER_NAMES = frozenset({"keys", "values", "items", "shape", "ndim", "size"})


def _is_standard(op: Instruction) -> bool:
    """A gate the walk counts as one operation without opening its definition."""
    standard = _STANDARD_GATES.get(op.name)
    if standard is not None and type(op) is type(standard):
        return True
    return isinstance(op, _QASM2_LEGACY_CLASSES)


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


def _ops(circuit: QuantumCircuit) -> Iterator[Instruction]:
    return (instruction.operation for instruction in circuit.data)


def _too_many_operations() -> SolveError:
    return SolveError(
        ErrorCode.TOO_LARGE,
        f"more than {MAX_OPERATIONS} operations once custom gates and control flow are expanded",
    )


def _walk(circuit: QuantumCircuit) -> bool:
    """Refuse excluded ops and count operations; return whether it measures anything.

    Expands every control-flow block and every custom gate definition, each
    use on its own (a name is not an identity: ``inv @ g`` may share its name
    with a declared gate). Every instruction visited counts as one operation:
    a standard gate, a ``measure``, a ``reset``, a ``barrier``, a call of a
    custom gate and a control-flow op, plus everything inside the
    definitions and blocks it expands. More than ``MAX_OPERATIONS`` is
    ``too_large``, so the walk stops after that many visits whatever the
    program. It keeps its own stack, so deep nesting cannot overflow
    Python's.

    A gate built by an OpenQASM 3 modifier that Qiskit does not map to a
    standard gate (``negctrl @ x``, ``pow(2) @ x``) counts as a custom gate
    call plus its synthesized body; one that it maps (``ctrl @ x`` to ``cx``)
    counts as one.
    """
    operations = 0
    measures = False
    # Each frame: the instructions left in one circuit or block, and whether
    # that block sits inside an if_else.
    stack: list[tuple[Iterator[Instruction], bool]] = [(_ops(circuit), False)]
    while stack:
        ops, inside_if = stack[-1]
        op = next(ops, None)
        if op is None:
            stack.pop()
            continue
        operations += 1
        if operations > MAX_OPERATIONS:
            raise _too_many_operations()
        for refused_type, feature in _REFUSED_OPS:
            if isinstance(op, refused_type):
                raise _refuse(f"{feature} ({op.name})")
        if isinstance(op, ControlFlowOp):
            is_if = isinstance(op, IfElseOp)
            if is_if and inside_if:
                raise _refuse("nested control flow is not accepted (if_else inside if_else, including else if)")
            for block in reversed(op.blocks):
                stack.append((_ops(block), inside_if or is_if))
            continue
        definition = None if _is_standard(op) else op.definition
        if definition is not None:
            stack.append((_ops(definition), inside_if))
            continue
        if op.name == "measure":
            measures = True
    return measures


def load(params: CircuitParams) -> QuantumCircuit:
    """Parse ``params.program`` and apply the payload profile.

    Raises ``SolveError(UNSUPPORTED_PROGRAM)`` for a program that does not
    load or uses a refused feature, and ``SolveError(TOO_LARGE)`` for more
    than ``MAX_OPERATIONS`` operations or ``MAX_CLBITS`` classical bits.
    """
    circuit = _parse(params)
    if circuit.parameters:
        names = ", ".join(sorted(p.name for p in circuit.parameters))
        raise _refuse(f"unbound parameters are not accepted ({names})")
    if not _walk(circuit):
        raise _refuse("the circuit measures nothing (no measure)")
    for bit in circuit.clbits:
        if not circuit.find_bit(bit).registers:
            raise _refuse("classical bits outside a register are not accepted (declare bit[1] c)")
    for register in circuit.cregs:
        if register.name in RESERVED_REGISTER_NAMES:
            raise _refuse(
                f"a classical register named {register.name} is not accepted "
                "(Qiskit's result container reserves the name)"
            )
    if circuit.num_clbits > MAX_CLBITS:
        raise SolveError(
            ErrorCode.TOO_LARGE,
            f"{circuit.num_clbits} classical bits, at most {MAX_CLBITS} are accepted",
        )
    return circuit
