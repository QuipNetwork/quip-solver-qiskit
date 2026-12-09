"""Intake: OpenQASM loading and the V0 payload profile. Nothing here runs a circuit."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from qiskit import QuantumCircuit, qasm2

from quip_solver_qiskit.intake import RESERVED_REGISTER_NAMES, _is_standard, _walk, load
from quip_solver_qiskit.standard import (
    MAX_OPERATIONS,
    CircuitParams,
    ErrorCode,
    Format,
    SolveError,
)
from quip_solver_qiskit.tests.conftest import bell_program

H2 = 'OPENQASM 2.0;\ninclude "qelib1.inc";\n'
H3 = 'OPENQASM 3.0;\ninclude "stdgates.inc";\n'


def params(fmt: Format, program: str) -> CircuitParams:
    return CircuitParams(format=fmt, program=program, shots=100)


def v2(body: str) -> CircuitParams:
    return params(Format.OPENQASM2, H2 + body)


def v3(body: str) -> CircuitParams:
    return params(Format.OPENQASM3, H3 + body)


def refused(p: CircuitParams, code: ErrorCode = ErrorCode.UNSUPPORTED_PROGRAM) -> SolveError:
    with pytest.raises(SolveError) as info:
        load(p)
    assert info.value.code == code
    return info.value


@pytest.mark.parametrize("fmt", list(Format), ids=[f.value for f in Format])
def test_bell_fixtures_load(fmt: Format) -> None:
    circuit = load(params(fmt, bell_program(fmt)))
    assert circuit.num_qubits == 2
    assert circuit.num_clbits == 2


# Accepted features.


@pytest.mark.parametrize(
    "p",
    [
        v2("gate bell a, b { h a; cx a, b; }\nqreg q[2];\ncreg c[2];\nbell q[0], q[1];\nmeasure q -> c;\n"),
        v3("gate bell a, b { h a; cx a, b; }\nqubit[2] q;\nbit[2] c;\nbell q[0], q[1];\nc = measure q;\n"),
        v2("qreg q[1];\ncreg c[1];\nreset q[0];\nx q[0];\nmeasure q[0] -> c[0];\n"),
        v3("qubit[1] q;\nbit[1] c;\nreset q[0];\nx q[0];\nc[0] = measure q[0];\n"),
        v2("qreg q[2];\ncreg c[2];\nh q[0];\nbarrier q;\nmeasure q -> c;\n"),
        v3("qubit[2] q;\nbit[2] c;\nh q[0];\nbarrier q;\nc = measure q;\n"),
        v3("qubit[2] q;\nbit[2] c;\nh q[0];\nc[0] = measure q[0];\nh q[0];\ncx q[0], q[1];\nc = measure q;\n"),
        v2("qreg q[2];\ncreg c[1];\ncreg d[1];\nh q[0];\nmeasure q[0] -> c[0];\nif (c == 1) x q[1];\nmeasure q[1] -> d[0];\n"),
        v3("qubit[2] q;\nbit[2] c;\nh q[0];\nc[0] = measure q[0];\nif (c[0]) { x q[1]; } else { z q[1]; }\nc[1] = measure q[1];\n"),
    ],
    ids=[
        "v2-gate-definition",
        "v3-gate-definition",
        "v2-reset",
        "v3-reset",
        "v2-barrier",
        "v3-barrier",
        "v3-mid-circuit-measurement",
        "v2-if-creg-equals",
        "v3-if-else",
    ],
)
def test_accepted(p: CircuitParams) -> None:
    circuit = load(p)
    assert circuit.num_clbits >= 1


def test_v2_if_loads_as_if_else() -> None:
    circuit = load(v2("qreg q[1];\ncreg c[1];\nmeasure q[0] -> c[0];\nif (c == 1) x q[0];\nmeasure q[0] -> c[0];\n"))
    assert [i.operation.name for i in circuit.data] == ["measure", "if_else", "measure"]


# Refused features, one test each.


def test_unparseable_v2() -> None:
    err = refused(v2("this is not a program;\n"))
    assert "does not load" in err.message


def test_unparseable_v3() -> None:
    err = refused(v3("qubit[2 q\n"))
    assert "does not load" in err.message


def test_unbound_parameter() -> None:
    err = refused(v3("input float[64] theta;\nqubit[1] q;\nbit[1] c;\nrx(theta) q[0];\nc[0] = measure q[0];\n"))
    assert "unbound parameters" in err.message
    assert "theta" in err.message


def test_for_loop() -> None:
    err = refused(v3("qubit[1] q;\nbit[1] c;\nfor int i in [0:2] { x q[0]; }\nc[0] = measure q[0];\n"))
    assert "for_loop" in err.message


def test_while_loop() -> None:
    err = refused(v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\nwhile (c[0]) { x q[0]; c[0] = measure q[0]; }\n"))
    assert "while_loop" in err.message


def test_nested_if() -> None:
    err = refused(
        v3("qubit[2] q;\nbit[2] c;\nc[0] = measure q[0];\nif (c[0]) { if (c[0]) { x q[1]; } }\nc[1] = measure q[1];\n")
    )
    assert "nested control flow" in err.message


def test_else_if() -> None:
    err = refused(
        v3(
            "qubit[2] q;\nbit[2] c;\nc[0] = measure q[0];\n"
            "if (c[0]) { x q[1]; } else if (c[1]) { z q[1]; }\nc[1] = measure q[1];\n"
        )
    )
    assert "nested control flow" in err.message


def test_delay() -> None:
    err = refused(v3("qubit[1] q;\nbit[1] c;\ndelay[100ns] q[0];\nc[0] = measure q[0];\n"))
    assert "delay" in err.message


def test_box() -> None:
    err = refused(v3("qubit[1] q;\nbit[1] c;\nbox { x q[0]; }\nc[0] = measure q[0];\n"))
    assert "box" in err.message


def test_loop_inside_if_is_refused() -> None:
    err = refused(
        v3("qubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\nif (c[0]) { for int i in [0:2] { x q[0]; } }\n")
    )
    assert "for_loop" in err.message


def test_no_measurement() -> None:
    err = refused(v3("qubit[2] q;\nbit[2] c;\nh q[0];\ncx q[0], q[1];\n"))
    assert "measures nothing" in err.message


def test_no_measurement_v2() -> None:
    refused(v2("qreg q[1];\ncreg c[1];\nx q[0];\n"))


def test_measurement_only_inside_if_counts() -> None:
    # The program loads, but the local simulator (Aer) fails on it: a measure
    # only inside an if, with none before it. Whether to refuse it at intake
    # is undecided; this test only pins that it counts as measuring.
    circuit = load(
        v2("qreg q[1];\ncreg c[1];\nx q[0];\nif (c == 0) measure q[0] -> c[0];\n")
    )
    assert circuit.num_clbits == 1


def test_def_subroutine() -> None:
    refused(v3("qubit[1] q;\nbit[1] c;\ndef f(qubit a) { x a; }\nf(q[0]);\nc[0] = measure q[0];\n"))


def test_too_many_classical_bits() -> None:
    err = refused(v3("qubit[1] q;\nbit[257] c;\nc[0] = measure q[0];\n"), ErrorCode.TOO_LARGE)
    assert "257" in err.message


def test_max_classical_bits_accepted() -> None:
    circuit = load(v3("qubit[1] q;\nbit[256] c;\nc[0] = measure q[0];\n"))
    assert circuit.num_clbits == 256


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_include_of_a_host_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: bool) -> None:
    secret = tmp_path / "secret.inc"
    secret.write_text("HOSTSECRET42 leaked;\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    path = "secret.inc" if relative else str(secret)
    err = refused(v2(f'include "{path}";\nqreg q[1];\ncreg c[1];\nmeasure q[0] -> c[0];\n'))
    assert "HOSTSECRET42" not in err.message
    assert "leaked" not in err.message


def test_bare_bit_outside_a_register() -> None:
    err = refused(v3("qubit[1] q;\nbit c;\nc = measure q[0];\n"))
    assert "outside a register" in err.message


def test_delay_inside_a_gate_definition() -> None:
    err = refused(v3("gate g a { delay[100ns] a; }\nqubit[1] q;\nbit[1] c;\ng q[0];\nc[0] = measure q[0];\n"))
    assert "delay" in err.message


def nested_gates(depth: int, inner: str = "x a;", calls: int = 2) -> str:
    """Gate g{depth} expands to calls**depth copies of g0's body."""
    body = f"gate g0 a {{ {inner} }}\n"
    for i in range(1, depth + 1):
        body += f"gate g{i} a {{ " + f"g{i - 1} a; " * calls + "}\n"
    return body + f"qreg q[1];\ncreg c[1];\ng{depth} q[0];\nmeasure q[0] -> c[0];\n"


@pytest.mark.parametrize("inner", ["x a;", ""], ids=["x-body", "empty-body"])
def test_nested_gate_expansion_is_too_large_quickly(inner: str) -> None:
    # 2^18 = 262,144 expanded x gates, or as many calls of an empty body.
    started = time.monotonic()
    err = refused(v2(nested_gates(18, inner)), ErrorCode.TOO_LARGE)
    assert time.monotonic() - started < 1.0
    assert str(MAX_OPERATIONS) in err.message


def operations_program(count: int) -> CircuitParams:
    # count - 1 x gates and one measure, no custom gate or control flow.
    return v2("qreg q[1];\ncreg c[1];\n" + "x q[0];\n" * (count - 1) + "measure q[0] -> c[0];\n")


def test_operation_cap_accepts_exactly_the_cap() -> None:
    circuit = load(operations_program(MAX_OPERATIONS))
    assert len(circuit.data) == MAX_OPERATIONS


def test_operation_cap_refuses_one_over() -> None:
    err = refused(operations_program(MAX_OPERATIONS + 1), ErrorCode.TOO_LARGE)
    assert str(MAX_OPERATIONS) in err.message


def test_operations_inside_custom_gates_count_after_expansion() -> None:
    # 101 calls of a 100-gate body: 101 calls plus 10,100 gates inside them.
    gate = "gate h100 a { " + "x a; " * 100 + "}\n"
    body = gate + "qubit[1] q;\nbit[1] c;\n" + "h100 q[0];\n" * 101 + "c[0] = measure q[0];\n"
    refused(v3(body), ErrorCode.TOO_LARGE)


def test_calls_and_control_flow_count_as_operations() -> None:
    # 1,666 calls of a 5-gate body (1,666 + 8,330 = 9,996), one x, the
    # measure, and an if_else holding one x (2): 10,000 instructions in all.
    gate = "gate five a { x a; x a; x a; x a; x a; }\n"
    body = gate + "qreg q[1];\ncreg c[1];\n" + "five q[0];\n" * 1_666
    body += "x q[0];\nmeasure q[0] -> c[0];\nif (c == 1) x q[0];\n"
    load(v2(body))
    refused(v2(body + "x q[0];\n"), ErrorCode.TOO_LARGE)


def test_refused_op_before_the_budget_runs_out_is_unsupported() -> None:
    # A delay inside a custom gate, followed by 10,100 more operations.
    body = "gate slow a { " + "x a; " * 10 + "delay[100ns] a; }\n"
    body += "gate h100 a { " + "x a; " * 100 + "}\n"
    body += "qubit[1] q;\nbit[1] c;\nslow q[0];\n" + "h100 q[0];\n" * 101 + "c[0] = measure q[0];\n"
    err = refused(v3(body))
    assert "delay" in err.message


G_DG = "gate g_dg a { x a; }\ngate g a { delay[100ns] a; }\nqubit[1] q;\n"


@pytest.mark.parametrize(
    "calls",
    ["g_dg q[0];\ninv @ g q[0];\n", "inv @ g q[0];\ng_dg q[0];\n"],
    ids=["declared-first", "inverse-first"],
)
def test_delay_behind_a_name_collision(calls: str) -> None:
    err = refused(v3(G_DG + calls + "bit[1] c;\nc[0] = measure q[0];\n"))
    assert "delay" in err.message


def test_deep_gate_chain_loads() -> None:
    # 2,400 levels, each calling the one below once: 2,403 operations, under
    # the cap. The walk keeps its own stack, so the depth does not matter.
    circuit = load(v2(nested_gates(2_400, calls=1)))
    assert [i.operation.name for i in circuit.data] == ["g2400", "measure"]


def test_qasm2_dumps_export_loads() -> None:
    qc = QuantumCircuit(3, 3)
    qc.h(0)
    qc.sx(1)
    qc.swap(0, 1)
    qc.cp(0.3, 0, 2)
    qc.rzz(0.2, 1, 2)
    qc.p(0.1, 0)
    qc.measure(range(3), range(3))
    circuit = load(params(Format.OPENQASM2, qasm2.dumps(qc)))
    names = [i.operation.name for i in circuit.data]
    assert names == ["h", "sx", "swap", "cp", "rzz", "p", "measure", "measure", "measure"]
    # Each is a standard gate, so the walk counts it as one operation and
    # does not open its definition.
    assert all(_is_standard(i.operation) for i in circuit.data)
    assert _walk(circuit)


def test_qasm2_c3x_and_c4x_count_as_one_operation_each() -> None:
    # qasm2.dumps writes these as custom mcx gates, so a hand-written program
    # pins them: c3x, c4x, 9,997 x gates and a measure are 10,000 operations.
    head = "qreg q[5];\ncreg c[1];\nc3x q[0],q[1],q[2],q[3];\nc4x q[0],q[1],q[2],q[3],q[4];\n"
    tail = "x q[0];\n" * (MAX_OPERATIONS - 3) + "measure q[0] -> c[0];\n"
    circuit = load(v2(head + tail))
    assert all(_is_standard(i.operation) for i in circuit.data[:2])
    refused(v2(head + "x q[0];\n" + tail), ErrorCode.TOO_LARGE)


def test_qasm2_delay_is_still_refused() -> None:
    refused(v2("qreg q[1];\ncreg c[1];\ndelay(100) q[0];\nmeasure q[0] -> c[0];\n"))


@pytest.mark.parametrize(
    "body",
    [
        "qreg q[1];\ncreg c[1];\nu0(3) q[0];\nmeasure q[0] -> c[0];\n",
        "qreg q[1];\ncreg c[1];\nu0(1e300) q[0];\nmeasure q[0] -> c[0];\n",
        "gate w(t) a { u0(t) a; }\nqreg q[1];\ncreg c[1];\nw(0.5) q[0];\nmeasure q[0] -> c[0];\n",
    ],
    ids=["u0", "u0-huge", "u0-in-gate"],
)
def test_qasm2_u0_is_refused(body: str) -> None:
    refused(v2(body))


def test_own_gate_with_a_legacy_name_and_signature_becomes_qiskits() -> None:
    circuit = load(v2("gate sx a { x a; }\nqreg q[1];\ncreg c[1];\nsx q[0];\nmeasure q[0] -> c[0];\n"))
    op = circuit.data[0].operation
    assert op.name == "sx"
    assert _is_standard(op)


def test_own_gate_with_a_legacy_name_and_other_signature_is_refused() -> None:
    err = refused(v2("gate sx a, b { cx a, b; }\nqreg q[2];\ncreg c[1];\nsx q[0], q[1];\nmeasure q[0] -> c[0];\n"))
    assert "sx" in err.message


@pytest.mark.parametrize("name", sorted(RESERVED_REGISTER_NAMES))
@pytest.mark.parametrize("fmt", list(Format), ids=[f.value for f in Format])
def test_reserved_register_name(fmt: Format, name: str) -> None:
    if fmt is Format.OPENQASM2:
        p = v2(f"qreg q[1];\ncreg {name}[1];\nmeasure q[0] -> {name}[0];\n")
    else:
        p = v3(f"qubit[1] q;\nbit[1] {name};\n{name}[0] = measure q[0];\n")
    err = refused(p)
    assert f"named {name}" in err.message


def test_walk_refuses_a_switch_case_op() -> None:
    # The pinned OpenQASM 3 importer never builds a SwitchCaseOp; the walk
    # still refuses one should a later importer do so.
    circuit = QuantumCircuit(1, 1)
    circuit.measure(0, 0)
    with circuit.switch(circuit.clbits[0]) as case, case(0):
        circuit.x(0)
    with pytest.raises(SolveError) as info:
        _walk(circuit)
    assert info.value.code == ErrorCode.UNSUPPORTED_PROGRAM
    assert "switch_case" in info.value.message


@pytest.mark.parametrize("name", ["box", "delay", "for_loop"])
def test_v2_gate_named_like_a_refused_op_loads(name: str) -> None:
    circuit = load(v2(f"gate {name} a {{ x a; }}\nqreg q[1];\ncreg c[1];\n{name} q[0];\nmeasure q[0] -> c[0];\n"))
    assert [i.operation.name for i in circuit.data] == [name, "measure"]


@pytest.mark.parametrize(
    ("body", "feature"),
    [
        (
            "qubit[1] q;\nbit[2] c;\nc[0] = measure q[0];\nswitch (c) { case 0 { x q[0]; } default { z q[0]; } }\n",
            "SwitchStatement",
        ),
        ("qubit[1] q;\nbit[1] c;\nduration d = 100ns;\nc[0] = measure q[0];\n", "duration"),
        ("qubit[1] q;\nbit[1] c;\nstretch s;\nc[0] = measure q[0];\n", "stretch"),
        ("defcal x $0 { }\nqubit[1] q;\nbit[1] c;\nc[0] = measure q[0];\n", "CalibrationDefinition"),
        ("qubit[1] q;\nbit[1] c;\ncal { }\nc[0] = measure q[0];\n", "CalibrationStatement"),
    ],
    ids=["switch", "duration", "stretch", "defcal", "cal"],
)
def test_other_refused_features(body: str, feature: str) -> None:
    err = refused(v3(body))
    assert feature in err.message
