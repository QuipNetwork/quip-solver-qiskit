"""The provider seam: one adapter per provider resolves backends and runs circuits."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import NamedTuple, Protocol

from qiskit.circuit import QuantumCircuit
from qiskit.providers import BackendV2


class Execution(NamedTuple):
    """The outcome of one run: merged-register counts, the provider's job id
    and, on a real machine, the provider's charged QPU time in whole seconds."""

    counts: dict[str, int]
    job_ref: str
    qpu_seconds: int | None = None


class Provider(Protocol):
    def backend(self, name: str) -> BackendV2:
        """The named backend; ``SolveError(BACKEND_UNKNOWN | BACKEND_UNAVAILABLE)``."""
        ...

    def execute(self, backend: BackendV2, isa: QuantumCircuit, shots: int) -> Execution:
        """Run ``isa`` for ``shots`` and block for its counts; ``SolveError(PROVIDER_FAILED)``."""
        ...


def provider_for(backend_name: str, env: Mapping[str, str]) -> Provider:
    """The provider that serves ``backend_name``. V0 has one: IBM, fakes included."""
    from quip_solver_qiskit.providers.ibm import IbmProvider

    return IbmProvider(env)


def redact(text: str, secrets: Iterable[str | None]) -> str:
    """``text`` with every non-empty secret replaced by ``***``."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


class RedactingFilter(logging.Filter):
    """Rewrites each record's final message, and its traceback text, with
    every non-empty secret replaced by ``***``. It never drops a record."""

    def __init__(self, secrets: Iterable[str | None]) -> None:
        super().__init__()
        self.secrets = [secret for secret in secrets if secret]

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        clean = redact(message, self.secrets)
        if clean != message:
            record.msg = clean
            record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text, self.secrets)
        return True
