"""The HTTP job service: ``POST /jobs``, ``GET /jobs/{id}``, ``GET /info`` and
``GET /healthz``. When ``QUIP_QISKIT_PAGE_DIR`` names a directory, it also
serves that directory's ``index.html`` at ``GET /`` and its files under
``GET /static/``; the package itself holds no page."""

from __future__ import annotations

import json
import logging
import os
import secrets
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from quip_solver_qiskit.service.config import (
    ServiceConfig,
    backends,
    default_backend,
    load_config,
)
from quip_solver_qiskit.service.store import Store
from quip_solver_qiskit.service.worker import Worker, child_env
from quip_solver_qiskit.standard import (
    MAX_CLBITS,
    MAX_FAKE_QUBITS,
    MAX_OPERATIONS,
    MAX_PROGRAM_BYTES,
    MAX_SHOTS,
    STANDARD_VERSION,
    CircuitParams,
    ErrorCode,
    JobState,
    SolveError,
)

log = logging.getLogger(__name__)

API_KEY_HEADER = "X-API-Key"
# A submission is at most a 64 KiB program plus a few keys; JSON escapes can
# grow the program up to six times. Anything larger is refused unread.
MAX_BODY_BYTES = 1024 * 1024

# HTTP-only error codes, outside the job standard.
UNAUTHORIZED = "unauthorized"
NOT_FOUND = "not_found"

# A page directory, when configured, is served as is: the service knows
# nothing about what is in it.
STATIC_PREFIX = "/static/"
# A demo always shows the current file.
NO_STORE = {"Cache-Control": "no-store"}
_MEDIA_TYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _authorized(expected: str | None, given: str | None) -> bool:
    # An empty key is no key: fail closed.
    if not expected or given is None:
        return False
    # Starlette decodes header bytes as Latin-1; encoding back recovers the
    # bytes on the wire, so a UTF-8 key sent as UTF-8 matches.
    return secrets.compare_digest(given.encode("latin-1"), expected.encode("utf-8", "surrogateescape"))


async def _read_body(request: Request) -> bytes | None:
    """The request body, or None when it is larger than MAX_BODY_BYTES."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


def _is_public(path: str, serves_page: bool) -> bool:
    """The paths served without a key: health, and the page and its files
    when a page directory is configured."""
    if path == "/healthz":
        return True
    return serves_page and (path == "/" or path.startswith(STATIC_PREFIX))


def _static_file(root: Path, relative: str) -> Path | None:
    """The file under ``root`` that ``relative`` names, or None when it
    names no file or a path outside the directory."""
    try:
        target = (root / relative).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def _file(path: Path) -> FileResponse:
    media_type = _MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers=NO_STORE)


def _job_view(job: dict) -> dict:
    params = job["params"]
    return {
        "id": job["id"],
        "state": job["state"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "format": params["format"],
        "shots": params["shots"],
        "backend": params.get("backend"),
        "result": job["result"],
        "error": job["error"],
    }


def create_app(config: ServiceConfig | None = None, solver_cmd: Sequence[str] | None = None) -> FastAPI:
    """The service app. The lifespan opens the store, fails jobs a previous
    run left ``running``, and starts and stops the worker."""
    cfg = config if config is not None else load_config()
    # The service's environment; the worker hands the solver its allowlisted part.
    env = os.environ
    page_root = Path(cfg.page_dir).resolve() if cfg.page_dir else None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not cfg.require_key:
            log.warning("QUIP_QISKIT_AUTH=off: requests need no key; listening on loopback %s only", cfg.host)
        elif cfg.api_key is None:
            log.warning("QUIP_QISKIT_API_KEY is not set: every request but /healthz and the page is refused")
        if page_root is not None:
            log.info("serving the page in %s at /", page_root)
        store = Store(cfg.db_path)
        stale = store.fail_stale()
        if stale:
            log.warning("failed %d job(s) left running by a previous run", stale)
        worker = Worker(store, solver_cmd, env, cfg.job_timeout_s)
        app.state.store = store
        app.state.worker = worker
        worker.start()
        try:
            yield
        finally:
            worker.stop()

    app = FastAPI(
        title="quip-solver-qiskit service",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    # Runs before routing and before any body is read.
    @app.middleware("http")
    async def require_key(request: Request, call_next):
        if cfg.require_key and not _is_public(request.url.path, page_root is not None) and not _authorized(cfg.api_key, request.headers.get(API_KEY_HEADER)):
            return _error(401, UNAUTHORIZED, f"missing or wrong {API_KEY_HEADER} header")
        return await call_next(request)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    if page_root is not None:
        root = page_root

        def _page_file(relative: str) -> Response:
            target = _static_file(root, relative)
            if target is None:
                response = _error(404, NOT_FOUND, "no such file")
                response.headers.update(NO_STORE)
                return response
            return _file(target)

        @app.get("/")
        def page() -> Response:
            return _page_file("index.html")

        @app.get("/static/{relative:path}")
        def static(relative: str) -> Response:
            return _page_file(relative)

    @app.get("/info")
    def info() -> dict:
        default = default_backend(child_env(env))
        return {
            "standard": STANDARD_VERSION,
            "auth": "key" if cfg.require_key else "none",
            "default_backend": default,
            "backends": backends(default),
            "limits": {
                "max_program_bytes": MAX_PROGRAM_BYTES,
                "max_shots": MAX_SHOTS,
                "max_clbits": MAX_CLBITS,
                "max_fake_qubits": MAX_FAKE_QUBITS,
                "max_operations": MAX_OPERATIONS,
            },
        }

    @app.post("/jobs", status_code=202)
    async def submit(request: Request) -> JSONResponse:
        body = await _read_body(request)
        if body is None:
            return _error(400, ErrorCode.MALFORMED.value, f"request body exceeds {MAX_BODY_BYTES} bytes")
        try:
            obj = json.loads(body)
        except (ValueError, RecursionError):
            # Also covers bad UTF-8, integer literals too long to convert and
            # nesting too deep to decode.
            return _error(400, ErrorCode.MALFORMED.value, "request body is not JSON")
        try:
            params = CircuitParams.from_json(obj)
        except SolveError as exc:
            return _error(400, exc.code.value, exc.message)
        store: Store = request.app.state.store
        job_id = store.create(params)
        request.app.state.worker.wake()
        return JSONResponse(status_code=202, content={"id": job_id, "state": JobState.QUEUED.value})

    @app.get("/jobs/{job_id}")
    def status(job_id: str, request: Request) -> JSONResponse:
        store: Store = request.app.state.store
        job = store.get(job_id)
        if job is None:
            return _error(404, NOT_FOUND, "no job with this id")
        return JSONResponse(content=_job_view(job))

    return app


def main() -> None:
    """Run the service with uvicorn on the configured host and port."""
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = load_config()
    except ValueError as exc:
        # One line, no traceback: a setting is wrong, not the code.
        sys.exit(f"quip-qiskit-service: {exc}")
    uvicorn.run(create_app(config), host=config.host, port=config.port, workers=1)


if __name__ == "__main__":
    main()
