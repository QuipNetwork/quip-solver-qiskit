# quip-solver-qiskit

A Qiskit circuit solver for quip.network. It takes one fully bound circuit as OpenQASM 2 or 3 text, transpiles it for an IBM backend and returns measurement counts. The same code runs on real IBM Quantum machines and on Qiskit's `fake_*` backends, which simulate a real device's noise locally. It ships two entry points: the `quip-solver-qiskit` binary, which follows the quip-solver-core binary contract (`--capabilities`, `--check`, `--solve`) and adds `--backends`, and `quip-qiskit-service`, a local HTTP job service that runs each job through `quip-solver-qiskit --solve` in a subprocess. The job standard is `docs/job-standard.md`; its Python surface is `quip_solver_qiskit/standard.py`.

## Commands

```sh
uv venv -p 3.12 && uv pip install -e ".[dev]"   # set up .venv
make check                                       # ruff, pyright, pytest, all through .venv/bin/
quip-solver-qiskit --capabilities                # the solver's capabilities as JSON
quip-solver-qiskit --backends                    # the IBM instance's machines and usage as JSON (needs credentials)
quip-qiskit-service                              # the HTTP service on 127.0.0.1:8000
```

The service answers `GET /healthz` without a key, and, only when `QUIP_QISKIT_PAGE_DIR` names a directory, the page at `GET /` and its files under `GET /static/`; every other request needs `QUIP_QISKIT_API_KEY` set, and clients send the same value in `X-API-Key`. `QUIP_QISKIT_AUTH=off` drops the key on every route, and the service refuses to start with it unless it binds a loopback address. `.env.example` lists every variable and its default.

## Tests never contact IBM

No test or check reaches IBM, and no test sets a real `IBM_QUANTUM_TOKEN`; two service tests set a placeholder for the stub solver. Tests run on `fake_torino` and keep circuits small, because noisy simulation slows sharply with qubit count. The one live test is skipped unless `QUIP_QISKIT_LIVE=1`, `IBM_QUANTUM_TOKEN` and `IBM_QUANTUM_INSTANCE` are all set, and `make check` never sets them.

## The backend switch

`QUIP_QISKIT_BACKEND` names the machine for every job that does not name its own `backend`. The default is `fake_torino`. A name starting `fake_` runs locally with no credentials (it needs `qiskit-aer`). Any other name, such as `ibm_torino`, is a real IBM machine and needs `IBM_QUANTUM_TOKEN` and `IBM_QUANTUM_INSTANCE`; without them the solver refuses with `backend_unavailable`. Credentials come from the environment only and never reach a log, an error message or the database.

`QUIP_QISKIT_MAX_QPU_SECONDS`, when set, is the most QPU seconds one job on a real machine may use: the solver passes it to IBM as `max_execution_time`, and IBM cancels a job that exceeds it (`provider_failed`). It applies to hardware jobs only; a value that is not a whole number from 1 (at most 9 digits) fails a hardware job as `backend_unavailable`. `fake_*` jobs, `--check` and `--backends` ignore it. The in-repo service does not pass it to the solver. A real-machine result carries `qpu_seconds`, IBM's charged time for the job.

## Relation to quip-solver-core

The `--solve` circuit form (`"problem": "circuit"`), the counts output and the error codes in `docs/job-standard.md` are a proposal for solver-core's SPEC.md, written in its style so it can be adopted there. solver-core has no circuit kind yet, so `--capabilities` reports `exec` and `external` as stand-ins and session mode (`--quip-coordinator`) exits 64.

## Conventions

- Commit only `AGENTS.md` for agent config; `CLAUDE.md` and `*.local.md` stay ignored.
- Dependencies are pinned exactly in `pyproject.toml`, with `uv.lock` committed. Move a pin deliberately.
