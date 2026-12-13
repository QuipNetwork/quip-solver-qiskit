"""The HTTP job service, run against ``stub_solver.py``; never the real solver."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from quip_solver_qiskit import solver
from quip_solver_qiskit.service import config as service_config
from quip_solver_qiskit.service.app import MAX_BODY_BYTES, create_app
from quip_solver_qiskit.service.config import ServiceConfig, load_config
from quip_solver_qiskit.service.store import STALE_MESSAGE, Store
from quip_solver_qiskit.service.worker import (
    ENV_ALLOWLIST,
    MAX_STDOUT_BYTES,
    REDACTED,
    Worker,
    _Output,
    child_env,
)
from quip_solver_qiskit.standard import (
    CircuitParams,
    CircuitResult,
    ErrorCode,
    Format,
    SolveError,
)

# The demo page at the top of the repository; the service serves it only
# when QUIP_QISKIT_PAGE_DIR names it.
DEMO_DIR = str(Path(__file__).resolve().parents[2] / "demo")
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
            settings: dict = {"api_key": KEY, "db_path": db_path, "job_timeout_s": 30.0, "page_dir": DEMO_DIR}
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


@pytest.mark.parametrize("api_key", [None, ""], ids=["none", "empty"])
@pytest.mark.parametrize("key", [KEY, "", "anything"])
def test_unset_key_refuses_everything_but_healthz(
    make_client: MakeClient, db_path: str, key: str, api_key: str | None
) -> None:
    client = make_client(api_key=api_key)
    headers = {"X-API-Key": key}
    assert client.post("/jobs", json=job(), headers=headers).status_code == 401
    assert client.get("/jobs/abc", headers=headers).status_code == 401
    assert client.get("/info", headers=headers).status_code == 401
    assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 200
    assert job_count(db_path) == 0


def test_key_is_checked_before_the_body(make_client: MakeClient) -> None:
    response = make_client().post("/jobs", content=b"not json", headers={"X-API-Key": "wrong"})
    assert response.status_code == 401


def test_non_ascii_key_matches_its_utf8_bytes(make_client: MakeClient) -> None:
    key = "clé-k"
    client = make_client(api_key=key)

    # TestClient re-encodes header values as UTF-8, so send raw bytes through
    # httpx's ASGI transport to the same running app.
    async def status(raw: bytes) -> int:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
            response = await async_client.get("/jobs/abc", headers=[(b"X-API-Key", raw)])
            return response.status_code

    assert asyncio.run(status(key.encode("utf-8"))) == 404
    for wrong in (key.encode("latin-1"), "clé-x".encode(), b"cle-k"):
        assert asyncio.run(status(wrong)) == 401, wrong


# --- auth off (QUIP_QISKIT_AUTH=off) --------------------------------------


@pytest.mark.parametrize("value", [None, "", "on", "OFF", "false", "0", "key"])
def test_auth_stays_on_unless_exactly_off(value: str | None) -> None:
    env = {} if value is None else {"QUIP_QISKIT_AUTH": value}
    assert load_config(env).require_key is True


def test_load_config_reads_auth_off() -> None:
    assert load_config({"QUIP_QISKIT_AUTH": "off"}).require_key is False
    assert load_config({"QUIP_QISKIT_AUTH": " off "}).require_key is False


@pytest.mark.parametrize("headers", [{}, AUTH, {"X-API-Key": "wrong"}], ids=["none", "right", "wrong"])
@pytest.mark.parametrize("api_key", [KEY, None], ids=["key-set", "key-unset"])
def test_auth_off_answers_with_or_without_a_key(
    make_client: MakeClient, headers: dict, api_key: str | None
) -> None:
    client = make_client(require_key=False, api_key=api_key)
    response = client.post("/jobs", json=job(), headers=headers)
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    assert client.get(f"/jobs/{job_id}", headers=headers).status_code == 200
    info = client.get("/info", headers=headers)
    assert info.status_code == 200
    assert info.json()["auth"] == "none"


def test_auth_off_job_runs_to_done(make_client: MakeClient) -> None:
    client = make_client(require_key=False)
    response = client.post("/jobs", json=job())
    assert response.status_code == 202
    assert wait_settled(client, response.json()["id"])["state"] == "done"


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost"])
def test_auth_off_is_allowed_on_loopback(host: str) -> None:
    assert load_config({"QUIP_QISKIT_AUTH": "off", "QUIP_QISKIT_HOST": host}).require_key is False


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "example.com", "10.0.0.1"])
def test_auth_off_is_refused_off_loopback(host: str) -> None:
    with pytest.raises(ValueError, match="QUIP_QISKIT_AUTH=off needs a loopback"):
        load_config({"QUIP_QISKIT_AUTH": "off", "QUIP_QISKIT_HOST": host})
    with pytest.raises(ValueError, match="QUIP_QISKIT_AUTH=off needs a loopback"):
        ServiceConfig(require_key=False, host=host)


def test_service_refuses_to_start_off_loopback_with_one_line() -> None:
    env = {**os.environ, "QUIP_QISKIT_AUTH": "off", "QUIP_QISKIT_HOST": "0.0.0.0", "QUIP_QISKIT_PORT": "1"}
    run = subprocess.run(
        [sys.executable, "-c", "from quip_solver_qiskit.service.app import main; main()"],
        check=False, env=env, capture_output=True, text=True, timeout=60,
    )
    assert run.returncode == 1
    assert run.stderr.strip().splitlines() == [
        "quip-qiskit-service: QUIP_QISKIT_AUTH=off needs a loopback QUIP_QISKIT_HOST such as 127.0.0.1, got '0.0.0.0'"
    ]


def test_load_config_treats_an_empty_key_as_unset() -> None:
    assert load_config({"QUIP_QISKIT_API_KEY": ""}).api_key is None


# --- the page, its files and /info --------------------------------------


@pytest.mark.parametrize("api_key", [KEY, None], ids=["key-set", "key-unset"])
def test_page_needs_no_key(make_client: MakeClient, api_key: str | None) -> None:
    response = make_client(api_key=api_key).get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert "<title>Run a Quantum Circuit" in response.text
    assert 'id="submit-job"' in response.text


def test_page_holds_the_documentation_panel(make_client: MakeClient) -> None:
    page = make_client().get("/").text
    assert 'role="tablist"' in page
    for tab, view in (("submit", "submit"), ("documentation", "docs"), ("roadmap", "roadmap")):
        assert f'href="#{tab}"' in page
        assert f'id="view-{view}"' in page
    assert 'id="docs"' in page
    for anchor in ("what", "run", "request", "result", "circuit", "limits", "backends", "errors"):
        assert f'<h3 id="doc-{anchor}">' in page


@pytest.mark.parametrize("path", ["/", "/static/index.html", "/static/fonts/none.woff2"])
def test_without_a_page_dir_there_is_no_page(make_client: MakeClient, path: str) -> None:
    client = make_client(page_dir=None)
    assert client.get(path).status_code == 401
    assert client.get(path, headers=AUTH).status_code == 404


def test_load_config_reads_the_page_dir() -> None:
    assert load_config({}).page_dir is None
    assert load_config({"QUIP_QISKIT_PAGE_DIR": ""}).page_dir is None
    assert load_config({"QUIP_QISKIT_PAGE_DIR": "demo"}).page_dir == "demo"


def test_missing_static_file_is_not_found_without_a_key(make_client: MakeClient) -> None:
    response = make_client().get("/static/fonts/none.woff2")
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"


def test_static_serves_files_under_its_directory(make_client: MakeClient) -> None:
    response = make_client().get("/static/index.html")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"


def raw_get(client: TestClient, raw_path: str, headers: dict) -> tuple[int, str]:
    """GET ``raw_path`` exactly as written: HTTP clients drop ``..`` segments
    before sending, so call the running app over ASGI instead."""
    status: list[int] = []
    body = bytearray()

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            status.append(message["status"])
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": unquote(raw_path),
        "raw_path": raw_path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }
    asyncio.run(client.app(scope, receive, send))  # type: ignore[arg-type]
    return status[0], body.decode("utf-8", "replace")


@pytest.mark.parametrize(
    "path",
    [
        "/static/../jobs/{id}",
        "/static/%2e%2e/jobs/{id}",
        "/static/%2E%2E/%2E%2E/quip_solver_qiskit/service/app.py",
        "/static/..%2fapp.py",
        "/static/%2fetc%2fpasswd",
    ],
)
@pytest.mark.parametrize("headers", [{}, AUTH], ids=["no-key", "key"])
def test_static_paths_never_escape_the_directory(make_client: MakeClient, path: str, headers: dict) -> None:
    client = make_client()
    job_id = submit(client, job())
    status, text = raw_get(client, path.format(id=job_id), headers)
    assert status != 200
    assert job_id not in text
    assert "import" not in text
    assert "root:" not in text


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}], ids=["none", "wrong"])
def test_info_refuses_a_missing_or_wrong_key(make_client: MakeClient, headers: dict) -> None:
    response = make_client().get("/info", headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    ("env_backend", "expected"),
    [("ibm_torino", "ibm_torino"), ("", "fake_torino"), (None, "fake_torino")],
    ids=["set", "empty", "unset"],
)
def test_info_reports_the_standard_the_default_backend_and_limits(
    make_client: MakeClient, monkeypatch: pytest.MonkeyPatch, env_backend: str | None, expected: str
) -> None:
    if env_backend is None:
        monkeypatch.delenv("QUIP_QISKIT_BACKEND", raising=False)
    else:
        monkeypatch.setenv("QUIP_QISKIT_BACKEND", env_backend)
    response = make_client().get("/info", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    backends = body.pop("backends")
    assert backends == sorted(set(backends))
    assert expected in backends
    assert body == {
        "standard": "circuit-v0",
        "auth": "key",
        "default_backend": expected,
        "limits": {
            "max_program_bytes": 65536,
            "max_shots": 100000,
            "max_clbits": 256,
            "max_fake_qubits": 16,
            "max_operations": 10000,
        },
    }


@pytest.mark.parametrize(
    "env_backend", ["ibm_torino", "fake_kyiv", "fake_not_a_device", None], ids=["real", "fake", "unknown-fake", "unset"]
)
def test_info_backends_are_the_fakes_plus_the_default(
    make_client: MakeClient, monkeypatch: pytest.MonkeyPatch, env_backend: str | None
) -> None:
    if env_backend is None:
        monkeypatch.delenv("QUIP_QISKIT_BACKEND", raising=False)
    else:
        monkeypatch.setenv("QUIP_QISKIT_BACKEND", env_backend)
    body = make_client().get("/info", headers=AUTH).json()
    backends = body["backends"]
    assert backends == sorted(backends)
    assert body["default_backend"] in backends
    assert set(backends) == {*service_config.FAKE_BACKENDS, body["default_backend"]}
    real = [name for name in backends if not name.startswith("fake_")]
    assert real == (["ibm_torino"] if env_backend == "ibm_torino" else [])


def test_service_fake_backends_match_the_provider() -> None:
    from qiskit_ibm_runtime.fake_provider import FakeProviderForBackendV2

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        offered = sorted(str(backend.name) for backend in FakeProviderForBackendV2().backends())
    assert list(service_config.FAKE_BACKENDS) == offered


def test_service_default_backend_matches_the_solver() -> None:
    assert service_config.DEFAULT_BACKEND == solver.DEFAULT_BACKEND
    assert service_config.BACKEND_VAR == solver.BACKEND_VAR
    for env in ({}, {"QUIP_QISKIT_BACKEND": ""}, {"QUIP_QISKIT_BACKEND": "fake_kyiv"}):
        assert service_config.default_backend(env) == solver.configured_backend(env)


def test_service_app_does_not_import_qiskit() -> None:
    code = "import sys, quip_solver_qiskit.service.app; print('qiskit' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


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
        b"[" * 100_000 + b"]" * 100_000,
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
        "deep-nesting",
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
    if marker == "flood":
        # The cap, not the output's shape, fails the job.
        assert str(MAX_STDOUT_BYTES) in view["error"]["message"]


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


def wait_gone(pgid: int, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        assert time.monotonic() < deadline, f"process group {pgid} is still alive"
        time.sleep(0.05)


def test_a_child_left_holding_stdout_does_not_stall_the_queue(make_client: MakeClient, tmp_path: Path) -> None:
    pidfile = tmp_path / "pids.json"
    client = make_client()
    orphaned = submit(client, job(f"orphan {pidfile}"))
    following = submit(client, job())
    # Well under the child's 25 s: the worker must not wait for it.
    view = wait_settled(client, orphaned, timeout_s=10.0)
    assert view["state"] == "done", view
    assert view["result"]["counts"] == {"00": 50, "11": 50}
    assert wait_settled(client, following, timeout_s=10.0)["state"] == "done"
    wait_gone(json.loads(pidfile.read_text())["pgid"])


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


def output(**overrides: object) -> _Output:
    fields: dict = {
        "stdout": json.dumps({"counts": {"00": 10}, "shots": 10, "backend": "fake_torino", "job_ref": "j"}).encode(),
        "stdout_overflow": False,
        "stderr_tail": b"",
        "returncode": 0,
        "timed_out": False,
        "stopped": False,
    }
    fields.update(overrides)
    return _Output(**fields)


def test_interpretation_order(db_path: str) -> None:
    worker = Worker(Store(db_path), STUB, {}, timeout_s=1.0)
    # A solver that exited 0 as the service stopped keeps its result.
    assert isinstance(worker._interpret(output(stopped=True)), CircuitResult)
    # A solver killed by the stop is failed as stopped, not by its stderr.
    stopped = worker._interpret(output(stopped=True, returncode=-15, stderr_tail=b"garbage\n"))
    assert isinstance(stopped, SolveError)
    assert (stopped.code, stopped.message) == (ErrorCode.INTERNAL, "service stopped while the job was running")
    # A timeout wins over everything else.
    timed_out = worker._interpret(output(timed_out=True, returncode=-15))
    assert isinstance(timed_out, SolveError) and timed_out.code == ErrorCode.TIMEOUT
    # Otherwise a non-zero exit reads the error.
    refused = worker._interpret(output(returncode=65, stderr_tail=b"garbage\n"))
    assert isinstance(refused, SolveError) and refused.code == ErrorCode.TOO_LARGE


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
