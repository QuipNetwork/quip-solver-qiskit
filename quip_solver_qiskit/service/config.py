"""Service settings, read from the environment in one place."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_DB = "quip-qiskit.db"
DEFAULT_JOB_TIMEOUT_S = 3600.0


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
