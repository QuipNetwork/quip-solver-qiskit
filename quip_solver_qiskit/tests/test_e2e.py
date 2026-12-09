"""The service with the real solver on fake_torino, end to end."""

from __future__ import annotations

import importlib.util
import io
import json
import time
import urllib.request
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

from quip_solver_qiskit.service.app import create_app
from quip_solver_qiskit.service.config import ServiceConfig
from quip_solver_qiskit.standard import Format
from quip_solver_qiskit.tests.conftest import bell_program

KEY = "e2e-key"
AUTH = {"X-API-Key": KEY}
WAIT_S = 120.0

FOR_LOOP = (
    'OPENQASM 3.0;\ninclude "stdgates.inc";\nqubit[1] q;\nbit[1] c;\n'
    "for int i in [0:2] { x q[0]; }\nc[0] = measure q[0];\n"
)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    # solver_cmd None: the worker runs the real `python -m quip_solver_qiskit --solve`.
    config = ServiceConfig(api_key=KEY, db_path=str(tmp_path / "jobs.db"), job_timeout_s=WAIT_S)
    with TestClient(create_app(config)) as test_client:
        yield test_client


def run_job(client: TestClient, body: dict) -> dict:
    response = client.post("/jobs", json=body, headers=AUTH)
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    deadline = time.monotonic() + WAIT_S
    while True:
        view = client.get(f"/jobs/{job_id}", headers=AUTH).json()
        if view["state"] in ("done", "failed"):
            return view
        assert time.monotonic() < deadline, f"job still {view['state']} after {WAIT_S:g} s"
        time.sleep(0.25)


@pytest.mark.parametrize("fmt", list(Format), ids=[f.value for f in Format])
def test_bell_runs_on_fake_torino(client: TestClient, fmt: Format) -> None:
    body = {"format": fmt.value, "program": bell_program(fmt), "shots": 200, "backend": "fake_torino"}
    view = run_job(client, body)
    assert view["state"] == "done", view["error"]
    result = view["result"]
    assert sum(result["counts"].values()) == 200
    assert result["shots"] == 200
    assert result["backend"] == "fake_torino"
    assert result["job_ref"]


def test_for_loop_is_refused(client: TestClient) -> None:
    body = {"format": "openqasm3", "program": FOR_LOOP, "shots": 200, "backend": "fake_torino"}
    view = run_job(client, body)
    assert view["state"] == "failed"
    assert view["result"] is None
    assert view["error"]["code"] == "unsupported_program"


def load_demo() -> ModuleType:
    """scripts/demo.py, loaded by path: scripts/ is not a package."""
    path = Path(__file__).resolve().parents[2] / "scripts" / "demo.py"
    spec = importlib.util.spec_from_file_location("quip_demo", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("key", ["ascii-key", "clé-k", "k€y"])
def test_demo_sends_the_key_as_utf8_bytes(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    demo = load_demo()
    sent: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> nullcontext[io.BytesIO]:
        sent.append(request)
        return nullcontext(io.BytesIO(json.dumps({"id": "x", "state": "queued"}).encode()))

    monkeypatch.setattr(demo.urllib.request, "urlopen", urlopen)
    demo.call("GET", "http://127.0.0.1:1/jobs/x", key)
    value = sent[0].get_header("X-api-key")
    assert value is not None
    # http.client puts header values on the wire as Latin-1.
    assert value.encode("latin-1") == key.encode("utf-8")
