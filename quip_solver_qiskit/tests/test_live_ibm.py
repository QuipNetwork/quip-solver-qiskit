"""One Bell job on a real IBM machine. Opt-in only: it bills QPU time.

Runs only when ``QUIP_QISKIT_LIVE=1`` and ``IBM_QUANTUM_TOKEN`` and
``IBM_QUANTUM_INSTANCE`` are set and ``QUIP_QISKIT_BACKEND`` names a real
machine, not a ``fake_*`` one.
"""

from __future__ import annotations

import os

import pytest

from quip_solver_qiskit.solver import configured_backend, solve
from quip_solver_qiskit.standard import CircuitParams, Format
from quip_solver_qiskit.tests.conftest import bell_program

LIVE = (
    os.environ.get("QUIP_QISKIT_LIVE") == "1"
    and bool(os.environ.get("IBM_QUANTUM_TOKEN"))
    and bool(os.environ.get("IBM_QUANTUM_INSTANCE"))
    # A real machine only: the fake_torino fallback would pass without IBM.
    and bool(os.environ.get("QUIP_QISKIT_BACKEND"))
    and not os.environ.get("QUIP_QISKIT_BACKEND", "").startswith("fake_")
)


@pytest.mark.skipif(
    not LIVE,
    reason="live IBM run: set QUIP_QISKIT_LIVE=1, IBM_QUANTUM_TOKEN, IBM_QUANTUM_INSTANCE"
    " and QUIP_QISKIT_BACKEND to a real (not fake_*) machine",
)
def test_bell_on_ibm() -> None:
    params = CircuitParams(format=Format.OPENQASM3, program=bell_program(Format.OPENQASM3), shots=100)
    result = solve(params)
    assert sum(result.counts.values()) == 100
    assert {len(key) for key in result.counts} == {2}
    assert result.backend == configured_backend()
    assert result.job_ref
