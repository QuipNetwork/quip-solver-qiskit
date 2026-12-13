"""Service settings, read from the environment in one place."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_DB = "quip-qiskit.db"
DEFAULT_JOB_TIMEOUT_S = 3600.0

# A copy of quip_solver_qiskit.solver's constants: importing the solver loads
# Qiskit, which the service process never does. A test keeps them equal.
BACKEND_VAR = "QUIP_QISKIT_BACKEND"
DEFAULT_BACKEND = "fake_torino"

# The fake backends FakeProviderForBackendV2 offers in the pinned
# qiskit-ibm-runtime, copied for the same reason. A test keeps them equal.
FAKE_BACKENDS: tuple[str, ...] = (
    "fake_aachen",
    "fake_algiers",
    "fake_almaden",
    "fake_armonk",
    "fake_athens",
    "fake_auckland",
    "fake_belem",
    "fake_berlin",
    "fake_boeblingen",
    "fake_bogota",
    "fake_boston",
    "fake_brisbane",
    "fake_brooklyn",
    "fake_brussels",
    "fake_burlington",
    "fake_cairo",
    "fake_cambridge",
    "fake_casablanca",
    "fake_cusco",
    "fake_essex",
    "fake_fez",
    "fake_fractional",
    "fake_geneva",
    "fake_guadalupe",
    "fake_hanoi",
    "fake_jakarta",
    "fake_johannesburg",
    "fake_kawasaki",
    "fake_kingston",
    "fake_kolkata",
    "fake_kyiv",
    "fake_kyoto",
    "fake_lagos",
    "fake_lima",
    "fake_london",
    "fake_manhattan",
    "fake_manila",
    "fake_marrakesh",
    "fake_melbourne",
    "fake_miami",
    "fake_montreal",
    "fake_mumbai",
    "fake_nairobi",
    "fake_nighthawk",
    "fake_osaka",
    "fake_oslo",
    "fake_ourense",
    "fake_paris",
    "fake_peekskill",
    "fake_perth",
    "fake_pittsburgh",
    "fake_poughkeepsie",
    "fake_prague",
    "fake_quebec",
    "fake_quito",
    "fake_rochester",
    "fake_rome",
    "fake_santiago",
    "fake_sherbrooke",
    "fake_singapore",
    "fake_strasbourg",
    "fake_sydney",
    "fake_torino",
    "fake_toronto",
    "fake_valencia",
    "fake_vigo",
    "fake_washington",
    "fake_yorktown",
)


@dataclass(frozen=True)
class ServiceConfig:
    """Settings of the HTTP job service.

    ``api_key`` None means no key is configured: every route but
    ``/healthz`` refuses.
    """

    api_key: str | None = None
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    db_path: str = DEFAULT_DB
    job_timeout_s: float = DEFAULT_JOB_TIMEOUT_S


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise ValueError(f"QUIP_QISKIT_PORT must be an integer, got {value!r}") from None
    if not 1 <= port <= 65_535:
        raise ValueError(f"QUIP_QISKIT_PORT must be 1 to 65535, got {port}")
    return port


def _timeout(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise ValueError(f"QUIP_QISKIT_JOB_TIMEOUT_S must be a number, got {value!r}") from None
    if not seconds > 0 or seconds == float("inf"):
        raise ValueError(f"QUIP_QISKIT_JOB_TIMEOUT_S must be a positive finite number, got {value!r}")
    return seconds


def load_config(env: Mapping[str, str] = os.environ) -> ServiceConfig:
    """Read the service variables; an empty value counts as unset."""

    def get(name: str) -> str | None:
        value = env.get(name, "").strip()
        return value or None

    host = get("QUIP_QISKIT_HOST")
    port = get("QUIP_QISKIT_PORT")
    db_path = get("QUIP_QISKIT_DB")
    timeout = get("QUIP_QISKIT_JOB_TIMEOUT_S")
    return ServiceConfig(
        # The key is compared byte for byte, so it is not stripped.
        api_key=env.get("QUIP_QISKIT_API_KEY") or None,
        host=host or DEFAULT_HOST,
        port=_port(port) if port else DEFAULT_PORT,
        db_path=db_path or DEFAULT_DB,
        job_timeout_s=_timeout(timeout) if timeout else DEFAULT_JOB_TIMEOUT_S,
    )


def default_backend(solver_env: Mapping[str, str]) -> str:
    """The backend a job with no ``backend`` runs on, given the environment
    the worker hands the solver: the solver's own rule, read without Qiskit."""
    return solver_env.get(BACKEND_VAR) or DEFAULT_BACKEND


def backends(default: str) -> list[str]:
    """The names a job's ``backend`` may take: every fake backend, plus the
    default, which is the only real machine listed. Sorted."""
    return sorted({*FAKE_BACKENDS, default})
