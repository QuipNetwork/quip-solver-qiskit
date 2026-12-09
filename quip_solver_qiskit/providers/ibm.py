"""The IBM provider: real IBM Quantum machines, and ``fake_*`` backends run locally.

Credentials come only from the ``env`` mapping the provider is given. They
never reach a log or an error message.
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping

from qiskit.circuit import QuantumCircuit
from qiskit.providers import BackendV2
from qiskit.providers.exceptions import QiskitBackendNotFoundError
from qiskit_ibm_runtime import Batch, QiskitRuntimeService, SamplerV2
from qiskit_ibm_runtime.fake_provider import FakeProviderForBackendV2

from quip_solver_qiskit.counts import to_counts
from quip_solver_qiskit.providers import Execution, redact
from quip_solver_qiskit.standard import ErrorCode, SolveError

CHANNEL = "ibm_quantum_platform"
TOKEN_VAR = "IBM_QUANTUM_TOKEN"
INSTANCE_VAR = "IBM_QUANTUM_INSTANCE"
FAKE_PREFIX = "fake_"


def is_fake(name: str) -> bool:
    return name.startswith(FAKE_PREFIX)


class IbmProvider:
    """``Provider`` for IBM Quantum through ``qiskit-ibm-runtime``."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._token = env.get(TOKEN_VAR) or None
        self._instance = env.get(INSTANCE_VAR) or None

    def _detail(self, exc: BaseException) -> str:
        text = str(exc).strip()
        first = text.splitlines()[0] if text else ""
        first = redact(first, [self._token, self._instance])
        return f"{type(exc).__name__}: {first}" if first else type(exc).__name__

    def backend(self, name: str) -> BackendV2:
        if is_fake(name):
            return self._fake_backend(name)
        if not self._token or not self._instance:
            raise SolveError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"{name} is a real IBM backend and needs {TOKEN_VAR} and {INSTANCE_VAR} set",
            )
        try:
            service = QiskitRuntimeService(channel=CHANNEL, token=self._token, instance=self._instance)
        except Exception as exc:  # noqa: BLE001
            raise SolveError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"could not open the IBM Quantum account ({self._detail(exc)})",
            ) from None
        try:
            backend = service.backend(name)
            # num_qubits reads the target, which fetches the backend's
            # properties on first use: fetch them here, so a failure is
            # backend_unavailable and later reads are cached.
            backend.num_qubits  # noqa: B018
            return backend
        except QiskitBackendNotFoundError:
            raise SolveError(ErrorCode.BACKEND_UNKNOWN, f"no backend named {name} on this IBM instance") from None
        except Exception as exc:  # noqa: BLE001
            raise SolveError(
                ErrorCode.BACKEND_UNAVAILABLE,
                f"could not fetch {name} from IBM Quantum ({self._detail(exc)})",
            ) from None

    def _fake_backend(self, name: str) -> BackendV2:
        # Some fakes warn on construction that their error values are not
        # typical; that is noise on the solver's stderr.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            provider = FakeProviderForBackendV2()
            try:
                return provider.backend(name)
            except QiskitBackendNotFoundError:
                raise SolveError(ErrorCode.BACKEND_UNKNOWN, f"no fake backend named {name}") from None

    def execute(self, backend: BackendV2, isa: QuantumCircuit, shots: int) -> Execution:
        try:
            with Batch(backend=backend) as batch:
                job = SamplerV2(mode=batch).run([isa], shots=shots)
                result = job.result()
            return Execution(to_counts(result[0]), str(job.job_id()))
        # A failed or cancelled job raises from result(); any failure here is
        # the provider's.
        except Exception as exc:  # noqa: BLE001
            raise SolveError(
                ErrorCode.PROVIDER_FAILED,
                f"the job on {backend.name} failed ({self._detail(exc)})",
            ) from None
