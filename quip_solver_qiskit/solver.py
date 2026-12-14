"""One circuit job, from request to result."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

from quip_solver_qiskit import intake, transpile
from quip_solver_qiskit.providers import provider_for, redact
from quip_solver_qiskit.providers.ibm import INSTANCE_VAR, TOKEN_VAR, is_fake
from quip_solver_qiskit.standard import (
    MAX_FAKE_QUBITS,
    CircuitParams,
    CircuitResult,
    ErrorCode,
    SolveError,
)

DEFAULT_BACKEND = "fake_torino"
BACKEND_VAR = "QUIP_QISKIT_BACKEND"

log = logging.getLogger(__name__)


def configured_backend(env: Mapping[str, str] = os.environ) -> str:
    """The backend for a job that names none: ``QUIP_QISKIT_BACKEND``, else ``fake_torino``."""
    return env.get(BACKEND_VAR) or DEFAULT_BACKEND


def solve(params: CircuitParams, env: Mapping[str, str] = os.environ) -> CircuitResult:
    """Load, check, transpile and run one circuit; every failure is a ``SolveError``."""
    try:
        return _solve(params, env)
    except SolveError:
        raise
    except Exception as exc:  # noqa: BLE001
        text = str(exc).strip()
        detail = redact(text.splitlines()[0], [env.get(TOKEN_VAR), env.get(INSTANCE_VAR)]) if text else ""
        message = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
        raise SolveError(ErrorCode.INTERNAL, f"internal error ({message})") from None


def _solve(params: CircuitParams, env: Mapping[str, str]) -> CircuitResult:
    name = params.backend or configured_backend(env)
    circuit = intake.load(params)

    provider = provider_for(name, env)
    backend = provider.backend(name)

    # On a fake, the smaller of the noisy-simulation cap and the fake's own size.
    limit = min(MAX_FAKE_QUBITS, backend.num_qubits) if is_fake(name) else backend.num_qubits
    if circuit.num_qubits > limit:
        raise SolveError(
            ErrorCode.TOO_LARGE,
            f"{circuit.num_qubits} qubits, at most {limit} are accepted on {name}",
        )

    isa = transpile.to_isa(circuit, backend)
    log.info("backend %s: transpiled depth %d", backend.name, isa.depth())

    execution = provider.execute(backend, isa, params.shots)
    widths = {len(key) for key in execution.counts}
    if widths and widths != {circuit.num_clbits}:
        raise SolveError(ErrorCode.INTERNAL, "result counts width differs from the circuit's classical bits")

    result = CircuitResult(
        counts=execution.counts,
        shots=params.shots,
        backend=backend.name or name,
        job_ref=execution.job_ref,
        qpu_seconds=execution.qpu_seconds,
    )
    # Hold the result to the standard before it leaves the solver.
    return CircuitResult.from_json(result.to_json())
