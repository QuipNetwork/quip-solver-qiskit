"""The HTTP job service, run against ``stub_solver.py``; never the real solver."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from quip_solver_qiskit.service.app import MAX_BODY_BYTES, create_app
from quip_solver_qiskit.service.config import ServiceConfig, load_config
from quip_solver_qiskit.service.store import STALE_MESSAGE, Store
from quip_solver_qiskit.service.worker import ENV_ALLOWLIST, REDACTED, child_env
from quip_solver_qiskit.standard import CircuitParams, Format

STUB = [sys.executable, str(Path(__file__).with_name("stub_solver.py"))]
KEY = "test-key"
AUTH = {"X-API-Key": KEY}
V3 = 'OPENQASM 3.0;\ninclude "stdgates.inc";\nqubit[2] q;\nbit[2] c;\nh q[0];\ncx q[0], q[1];\nc = measure q;\n'

MakeClient = Callable[..., TestClient]


def program(marker: str = "") -> str:
    return V3 + (f"// stub: {marker}\n" if marker else "")


def job(marker: str = "", **overrides: object) -> dict:
    body: dict = {"format": "openqasm3", "program": program(marker), "shots": 100, "backend": "fake_torino"}
    body.update(overrides)
    return body


@pytest.fixture
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "jobs.db")


@pytest.fixture
def make_client(db_path: str) -> Iterator[MakeClient]:
    """Start the app (lifespan and worker included) with the stub solver."""
    with ExitStack() as stack:

        def make(**overrides: object) -> TestClient:
            settings: dict = {"api_key": KEY, "db_path": db_path, "job_timeout_s": 30.0}
            settings.update(overrides)
            app = create_app(ServiceConfig(**settings), solver_cmd=STUB)
            return stack.enter_context(TestClient(app))

        yield make


def submit(client: TestClient, body: dict) -> str:
    response = client.post("/jobs", json=body, headers=AUTH)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def wait_settled(client: TestClient, job_id: str, timeout_s: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while True:
        response = client.get(f"/jobs/{job_id}", headers=AUTH)
        assert response.status_code == 200, response.text
        view = response.json()
        if view["state"] in ("done", "failed"):
            return view
        assert time.monotonic() < deadline, f"job still {view['state']}"
        time.sleep(0.05)


def job_count(db_path: str) -> int:
    with sqlite3.connect(db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


# --- auth ---------------------------------------------------------------


def test_healthz_needs_no_key(make_client: MakeClient) -> None:
    response = make_client().get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": ""}], ids=["none", "wrong", "empty"])
def test_routes_refuse_a_missing_or_wrong_key(make_client: MakeClient, headers: dict) -> None:
    client = make_client()
    for response in (client.post("/jobs", json=job(), headers=headers), client.get("/jobs/abc", headers=headers)):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize("key", [KEY, "", "anything"])
def test_unset_key_refuses_everything_but_healthz(make_client: MakeClient, db_path: str, key: str) -> None:
    client = make_client(api_key=None)
    headers = {"X-API-Key": key}
    assert client.post("/jobs", json=job(), headers=headers).status_code == 401
    assert client.get("/jobs/abc", headers=headers).status_code == 401
    assert client.get("/healthz").status_code == 200
    assert job_count(db_path) == 0


def test_key_is_checked_before_the_body(make_client: MakeClient) -> None:
    response = make_client().post("/jobs", content=b"not json", headers={"X-API-Key": "wrong"})
    assert response.status_code == 401


def test_load_config_treats_an_empty_key_as_unset() -> None:
    assert load_config({"QUIP_QISKIT_API_KEY": ""}).api_key is None


# --- submit -------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"1" * 5000,  # an integer literal too long to convert: ValueError, not JSONDecodeError
        json.dumps({"format": "openqasm3", "program": V3}).encode(),
        json.dumps(job(shots=True)).encode(),
        json.dumps(job(shots=0)).encode(),
        json.dumps(job(extra=1)).encode(),
        json.dumps(job(format="openqasm2")).encode(),
        json.dumps(job(backend="Bad-Name")).encode(),
        json.dumps(job(program="x" * 70_000)).encode(),
        b" " * (MAX_BODY_BYTES + 1),
    ],
    ids=[
        "not-json",
        "not-utf8",
        "not-object",
        "huge-int",
        "missing-shots",
        "bool-shots",
        "zero-shots",
        "unknown-key",
        "header-mismatch",
        "bad-backend",
        "program-too-long",
        "body-too-long",
    ],
)
def test_bad_submission_is_malformed_and_creates_no_job(make_client: MakeClient, db_path: str, body: bytes) -> None:
    client = make_client()
    response = client.post("/jobs", content=body, headers={**AUTH, "Content-Type": "application/json"})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "malformed"
    assert error["message"]
    assert job_count(db_path) == 0


def test_job_runs_to_done_with_the_solver_result(make_client: MakeClient) -> None:
    client = make_client()
    response = client.post("/jobs", json=job(), headers=AUTH)
    assert response.status_code == 202
    body = response.json()
    assert body["state"] == "queued"
    assert re.fullmatch(r"[0-9a-f]{32}", body["id"])

    first = client.get(f"/jobs/{body['id']}", headers=AUTH).json()
    assert first["state"] in ("queued", "running", "done")

    view = wait_settled(client, body["id"])
    assert view["state"] == "done", view
    assert view["error"] is None
    assert view["result"] == {
        "counts": {"00": 50, "11": 50},
        "shots": 100,
        "backend": "fake_torino",
        "job_ref": "stub-job",
    }
    assert set(view) == {"id", "state", "created_at", "updated_at", "format", "shots", "backend", "result", "error"}
    assert (view["format"], view["shots"], view["backend"]) == ("openqasm3", 100, "fake_torino")
    for stamp in (view["created_at"], view["updated_at"]):
        assert stamp.endswith("Z")
        assert datetime.fromisoformat(stamp).utcoffset() is not None
    assert view["updated_at"] >= view["created_at"]


def test_backend_is_null_when_the_request_names_none(make_client: MakeClient) -> None:
    client = make_client()
    body = job()
    del body["backend"]
    view = wait_settled(client, submit(client, body))
    assert view["backend"] is None
    assert view["result"]["backend"] == "fake_stub"


def test_unknown_job_is_not_found(make_client: MakeClient) -> None:
    response = make_client().get("/jobs/0123456789abcdef0123456789abcdef", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# --- solver outcomes ----------------------------------------------------


def test_solver_refusal_becomes_the_job_error(make_client: MakeClient) -> None:
    client = make_client()
    view = wait_settled(client, submit(client, job("refuse unsupported_program 64 for loops are refused")))
    assert view["state"] == "failed"
    assert view["result"] is None
    assert view["error"] == {"code": "unsupported_program", "message": "for loops are refused"}


@pytest.mark.parametrize(
    ("exit_code", "code"),
    [(64, "malformed"), (65, "too_large"), (69, "backend_unavailable"), (70, "internal"), (3, "internal")],
)
def test_garbage_stderr_maps_the_exit_code(make_client: MakeClient, exit_code: int, code: str) -> None:
    client = make_client()
    view = wait_settled(client, submit(client, job(f"garbage {exit_code}")))
    assert view["state"] == "failed"
    assert view["error"] == {"code": code, "message": "stub: something went wrong <<not json>>"}


@pytest.mark.parametrize("marker", ["bad-stdout", "flood"])
def test_unreadable_solver_output_is_internal(make_client: MakeClient, marker: str) -> None:
    client = make_client()
    view = wait_settled(client, submit(client, job(marker)))
    assert view["state"] == "failed"
    assert view["error"]["code"] == "internal"


def test_timeout_kills_the_solver_process_group(make_client: MakeClient, tmp_path: Path) -> None:
    pidfile = tmp_path / "pids.json"
    client = make_client(job_timeout_s=1.0)
    view = wait_settled(client, submit(client, job(f"sleep 30 {pidfile}")))
    assert view["state"] == "failed"
    assert view["error"]["code"] == "timeout"

    pids = json.loads(pidfile.read_text())
    assert pids["pgid"] != os.getpgid(0)
    deadline = time.monotonic() + 5
    while True:
        try:
            os.killpg(pids["pgid"], 0)
        except ProcessLookupError:
            break
        assert time.monotonic() < deadline, "the solver's process group outlived the timeout"
        time.sleep(0.05)


def test_child_sees_only_the_allowlisted_environment(
    make_client: MakeClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUIP_QISKIT_TEST_SECRET", "s3cret")
    monkeypatch.setenv("QUIP_QISKIT_API_KEY", KEY)
    monkeypatch.setenv("IBM_QUANTUM_TOKEN", "fake-token-for-the-env-test")
    # A non-C locale, so the stub's Python does not add LC_CTYPE (PEP 538).
    monkeypatch.setenv("LANG", "C.UTF-8")
    envfile = tmp_path / "env.json"
    client = make_client()
    view = wait_settled(client, submit(client, job(f"env {envfile}")))
    assert view["state"] == "done", view

    # macOS adds this one to every process, even one started with an empty
    # environment; the service does not pass it.
    names = set(json.loads(envfile.read_text())) - {"__CF_USER_TEXT_ENCODING"}
    assert names <= set(ENV_ALLOWLIST), names - set(ENV_ALLOWLIST)
    assert {"IBM_QUANTUM_TOKEN", "LANG"} <= names


def test_child_env_is_the_allowlist_only() -> None:
    parent = {name: f"value-{name}" for name in ENV_ALLOWLIST}
    parent.update({"QUIP_QISKIT_API_KEY": KEY, "PYTHONPATH": "/x", "QISKIT_IBM_TOKEN": "t"})
    assert child_env(parent) == {name: f"value-{name}" for name in ENV_ALLOWLIST}
    assert child_env({}) == {}


def test_credentials_never_reach_a_stored_error(
    make_client: MakeClient, db_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "fake-token-that-must-not-leak"
    monkeypatch.setenv("IBM_QUANTUM_TOKEN", token)
    client = make_client()
    view = wait_settled(client, submit(client, job("leak")))
    assert view["error"]["code"] == "backend_unavailable"
    assert token not in view["error"]["message"]
    assert REDACTED in view["error"]["message"]
    assert token not in Path(db_path).read_bytes().decode("utf-8", "replace")


# --- store and lifecycle ------------------------------------------------


def params() -> CircuitParams:
    return CircuitParams(format=Format.OPENQASM3, program=V3, shots=10)


def test_fail_stale_fails_running_jobs_at_startup(make_client: MakeClient, db_path: str) -> None:
    store = Store(db_path)
    job_id = store.create(params())
    assert store.mark_running(job_id)

    client = make_client()
    view = client.get(f"/jobs/{job_id}", headers=AUTH).json()
    assert view["state"] == "failed"
    assert view["error"] == {"code": "internal", "message": STALE_MESSAGE}


def test_next_queued_is_oldest_first(db_path: str) -> None:
    store = Store(db_path)
    first, second = store.create(params()), store.create(params())
    queued = store.next_queued()
    assert queued is not None and queued[0] == first
    assert queued[1] == params().to_json()
    assert store.mark_running(first)
    assert not store.mark_running(first)
    queued = store.next_queued()
    assert queued is not None and queued[0] == second


def test_shutdown_kills_a_running_job(db_path: str, tmp_path: Path) -> None:
    pidfile = tmp_path / "pids.json"
    config = ServiceConfig(api_key=KEY, db_path=db_path, job_timeout_s=60.0)
    with TestClient(create_app(config, solver_cmd=STUB)) as client:
        job_id = submit(client, job(f"sleep 30 {pidfile}"))
        deadline = time.monotonic() + 20
        while not pidfile.exists():
            assert time.monotonic() < deadline
            time.sleep(0.05)
    stored = Store(db_path).get(job_id)
    assert stored is not None
    assert stored["state"] == "failed"
    assert stored["error"]["code"] == "internal"
