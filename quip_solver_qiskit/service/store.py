"""The job store: one SQLite table of jobs, their state and JSON payloads."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from quip_solver_qiskit.standard import (
    CircuitParams,
    CircuitResult,
    ErrorCode,
    JobState,
    SolveError,
)

STALE_MESSAGE = "service restarted while the job was running"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    params TEXT NOT NULL,
    result TEXT,
    error TEXT
)
"""


def now() -> str:
    """The current time as RFC 3339 in UTC, with microseconds."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Store:
    """Jobs in one SQLite file, shared by the worker thread and the handlers.

    Every call opens its own connection under one lock, so callers on any
    thread see committed state.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self._path, timeout=30)
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    def create(self, params: CircuitParams) -> str:
        """Store a new queued job and return its id."""
        job_id = uuid.uuid4().hex
        stamp = now()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO jobs (id, state, created_at, updated_at, params) VALUES (?, ?, ?, ?, ?)",
                (job_id, JobState.QUEUED.value, stamp, stamp, json.dumps(params.to_json())),
            )
        return job_id

    def get(self, job_id: str) -> dict | None:
        """The job as a dict with its JSON columns decoded, or None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, state, created_at, updated_at, params, result, error FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "state": row[1],
            "created_at": row[2],
            "updated_at": row[3],
            "params": json.loads(row[4]),
            "result": json.loads(row[5]) if row[5] is not None else None,
            "error": json.loads(row[6]) if row[6] is not None else None,
        }

    def next_queued(self) -> tuple[str, dict] | None:
        """The oldest queued job as ``(id, params)``, or None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, params FROM jobs WHERE state = ? ORDER BY created_at, rowid LIMIT 1",
                (JobState.QUEUED.value,),
            ).fetchone()
        if row is None:
            return None
        return row[0], json.loads(row[1])

    def _move(self, job_id: str, source: JobState, target: JobState, **columns: str) -> bool:
        sets = ", ".join(["state = ?", "updated_at = ?", *(f"{name} = ?" for name in columns)])
        with self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE jobs SET {sets} WHERE id = ? AND state = ?",
                (target.value, now(), *columns.values(), job_id, source.value),
            )
        return cursor.rowcount == 1

    def mark_running(self, job_id: str) -> bool:
        """Move a queued job to running; False if it was not queued."""
        return self._move(job_id, JobState.QUEUED, JobState.RUNNING)

    def mark_done(self, job_id: str, result: CircuitResult) -> bool:
        """Move a running job to done with its result."""
        return self._move(job_id, JobState.RUNNING, JobState.DONE, result=json.dumps(result.to_json()))

    def mark_failed(self, job_id: str, error: SolveError) -> bool:
        """Move a running job to failed with its error."""
        return self._move(job_id, JobState.RUNNING, JobState.FAILED, error=json.dumps(error.to_json()))

    def fail_stale(self) -> int:
        """Fail every running job, as at startup no solver can still own one."""
        error = json.dumps(SolveError(ErrorCode.INTERNAL, STALE_MESSAGE).to_json())
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE jobs SET state = ?, updated_at = ?, error = ? WHERE state = ?",
                (JobState.FAILED.value, now(), error, JobState.RUNNING.value),
            )
        return cursor.rowcount
