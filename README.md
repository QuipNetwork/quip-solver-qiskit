# quip-solver-qiskit

Qiskit circuit solver for quip.network. It takes one fully bound circuit as OpenQASM 2 or 3 text, transpiles it for an IBM backend and returns measurement counts. The same code runs on real IBM Quantum machines and on Qiskit's `fake_*` backends, which simulate a real device's noise locally.

It ships two entry points:

- `quip-solver-qiskit`, a solver binary that follows the quip-solver-core binary contract (`--capabilities`, `--check`, `--solve`), plus `--backends`, which lists the IBM instance's machines and its usage.
- `quip-qiskit-service`, a local HTTP job service that runs each job through `quip-solver-qiskit --solve` in a subprocess.

The job format, its bounds and its error codes are in [docs/job-standard.md](docs/job-standard.md). The circuit form of `--solve` is a proposal for quip-solver-core, which has no circuit kind yet.

## Install

Python 3.11 or later; the pins are tested on 3.12.

```sh
uv venv -p 3.12
uv pip install -e ".[dev]"
source .venv/bin/activate
```

Dependencies are pinned exactly in `pyproject.toml`, with `uv.lock` committed.

## Checks

```sh
make check    # ruff, pyright and pytest, all through .venv/bin/
```

No test contacts IBM. Tests run on `fake_torino` and keep circuits small, because noisy simulation slows sharply with qubit count. The one live test, `quip_solver_qiskit/tests/test_live_ibm.py`, is skipped unless `QUIP_QISKIT_LIVE=1`, `IBM_QUANTUM_TOKEN` and `IBM_QUANTUM_INSTANCE` are all set and `QUIP_QISKIT_BACKEND` names a real machine, not a `fake_*` one.

## Running the solver alone

```sh
quip-solver-qiskit --capabilities
```

prints the solver's capabilities as one JSON object. `--check` exits 0 when the configured backend resolves, 69 when it does not.

`--solve` reads one request on stdin: the job's keys plus `"problem": "circuit"`. A Bell pair at 1,000 shots on the default backend:

```sh
printf '%s\n' '{"problem":"circuit","format":"openqasm3","program":"OPENQASM 3.0;\ninclude \"stdgates.inc\";\nqubit[2] q;\nbit[2] c;\nh q[0];\ncx q[0], q[1];\nc = measure q;\n","shots":1000}' | quip-solver-qiskit --solve
```

On success it prints one line and exits 0:

```json
{"counts": {"00": 467, "01": 10, "10": 18, "11": 505}, "shots": 1000, "backend": "fake_torino", "job_ref": "efd133f8-ade4-4c4b-8853-101079db63ec", "timing": {"total_us": 1681544}}
```

On refusal it prints nothing on stdout, writes an error object such as `{"code": "unsupported_program", "message": "..."}` as the last line of stderr, and exits with the code the job standard gives for that error.

`--backends` asks the IBM account which machines it can use and how much of its QPU time it has spent. It needs `IBM_QUANTUM_TOKEN` and `IBM_QUANTUM_INSTANCE`, makes account queries only and spends no hardware time. It prints one line and exits 0:

```json
{"backends": ["ibm_fez", "ibm_kingston", "ibm_marrakesh"], "usage": {"limit_seconds": 600, "used_seconds": 2, "remaining_seconds": 598, "period_start": "2026-11-15T09:11:38.256Z", "period_end": "2026-12-13T09:11:38.256Z"}}
```

`backends` holds the real machines IBM reports operational, sorted. `usage` covers the current usage period; a figure IBM does not give is `null`, and `usage` is `null` if IBM would not report it at all. Without credentials, or when the account cannot be opened, it refuses as `--check` does: nothing on stdout, a `backend_unavailable` error object as the last line of stderr, exit 69.

## Running the service and the demo

The service refuses every request but `GET /healthz` (and the page, when `QUIP_QISKIT_PAGE_DIR` is set) until `QUIP_QISKIT_API_KEY` is set; clients send the same value in the `X-API-Key` header. The one exception is `QUIP_QISKIT_AUTH=off`, for a local demo: every route then answers without a key (a key sent anyway is ignored), and the service refuses to start unless `QUIP_QISKIT_HOST` is a loopback address.

```sh
QUIP_QISKIT_API_KEY=<any secret> quip-qiskit-service
```

It listens on `127.0.0.1:8000` and keeps jobs in `quip-qiskit.db` in the working directory. Routes:

| Route | Does |
|---|---|
| `GET /healthz` | `{"status": "ok"}`; needs no key. |
| `GET /` | Only with `QUIP_QISKIT_PAGE_DIR` set: that directory's `index.html`, with its files under `GET /static/`; needs no key. Unset, both are unknown paths behind the key. |
| `GET /info` | The job standard's version, `auth` (`"key"`, or `"none"` with `QUIP_QISKIT_AUTH=off`), the default backend, the backends a job may name (every `fake_*` one, plus the default when it is a real machine) and the limits a job must fit. |
| `POST /jobs` | Submits a job (`format`, `program`, `shots`, optional `backend`). Answers 202 with `{"id", "state": "queued"}`, or 400 with a `malformed` error. |
| `GET /jobs/{id}` | The job's `state` (`queued`, `running`, `done`, `failed`), its request fields, and its `result` or `error`. |

In a second shell, the demo builds a circuit in Qiskit, exports it with `qasm3.dumps`, submits it and prints the counts:

```sh
QUIP_QISKIT_API_KEY=<same secret> python scripts/demo.py --circuit bell
QUIP_QISKIT_API_KEY=<same secret> python scripts/demo.py --circuit ghz --qubits 4 --shots 500
```

Options: `--circuit bell|ghz`, `--qubits` (GHZ width, default 3), `--shots` (default 1,000), `--backend` (default: the service's switch), `--url` (default `http://127.0.0.1:8000`). A failed job prints its error object and exits 1.

Service settings, all optional except the key (unless `QUIP_QISKIT_AUTH=off`); `.env.example` lists them:

| Variable | Default | Meaning |
|---|---|---|
| `QUIP_QISKIT_API_KEY` | none | Shared key for `X-API-Key`. |
| `QUIP_QISKIT_AUTH` | key required | `off` drops the key on every route; refused unless `QUIP_QISKIT_HOST` is a loopback address. Any other value keeps the key. |
| `QUIP_QISKIT_HOST` | `127.0.0.1` | Bind address. |
| `QUIP_QISKIT_PORT` | `8000` | Port. |
| `QUIP_QISKIT_DB` | `quip-qiskit.db` | SQLite file. |
| `QUIP_QISKIT_JOB_TIMEOUT_S` | `3600` | Wall-clock limit per job; a job past it fails with `timeout`. |
| `QUIP_QISKIT_PAGE_DIR` | none | A directory to serve as a page: its `index.html` at `/` and its files under `/static/`, without a key. Unset, the service serves no page. |

## The backend switch

`QUIP_QISKIT_BACKEND` names the machine for every job that does not name its own `backend`:

```
QUIP_QISKIT_BACKEND=fake_torino   # default: local noisy simulation, no credentials, needs qiskit-aer
QUIP_QISKIT_BACKEND=ibm_torino    # a real IBM machine; needs IBM_QUANTUM_TOKEN and IBM_QUANTUM_INSTANCE
```

A name starting `fake_` runs locally through Qiskit Runtime's local testing mode. Any other name is a real IBM machine on the `ibm_quantum_platform` channel; without `IBM_QUANTUM_TOKEN` and `IBM_QUANTUM_INSTANCE` the solver refuses it with `backend_unavailable`. Credentials come from the environment only and never reach a log, an error message or the database. A job may name another backend in its `backend` field under the same rule.

`QUIP_QISKIT_MAX_QPU_SECONDS` is the operator's limit on one hardware job's QPU time, in whole seconds from 1, at most 9 digits. It applies to jobs on real machines only: the solver submits the job with it as IBM's `max_execution_time`, IBM counts QPU time against it, not wall-clock time, and cancels a job that goes past it, which then fails as `provider_failed`. Unset or empty means no limit. Any other value fails each hardware job as `backend_unavailable` with a message that names the setting. `fake_*` jobs, `--check` and `--backends` ignore the setting, valid or not. It is not part of the job request, so a client cannot set it. The job service in this repository does not pass it to the solver; a service that wants a limit sets it per job in the solver's environment.

## Running a live IBM job

1. In IBM Quantum Platform (quantum.cloud.ibm.com), create an API key and copy the instance CRN of the plan to bill.
2. Export them in the shell that will run the solver or service: `export IBM_QUANTUM_TOKEN=<api key>` and `export IBM_QUANTUM_INSTANCE=<crn>`.
3. See which machines the instance can use, and how much QPU time is left: `quip-solver-qiskit --backends`.
4. Check access without spending anything: `QUIP_QISKIT_BACKEND=<machine> quip-solver-qiskit --check; echo $?` prints 0.
5. Run one small job straight through the solver: `printf '%s\n' '{"problem":"circuit","format":"openqasm3","program":"OPENQASM 3.0;\ninclude \"stdgates.inc\";\nqubit[2] q;\nbit[2] c;\nh q[0];\ncx q[0], q[1];\nc = measure q;\n","shots":100}' | QUIP_QISKIT_BACKEND=<machine> quip-solver-qiskit --solve`. It blocks until IBM's queue reaches it, then prints counts.
6. Or through the service: start it with `QUIP_QISKIT_BACKEND=<machine> QUIP_QISKIT_API_KEY=<any secret> quip-qiskit-service`, then `QUIP_QISKIT_API_KEY=<same> python scripts/demo.py --shots 100`. Raise `QUIP_QISKIT_JOB_TIMEOUT_S` (default 3,600) if IBM's queue is long.

Keep live shots small: the plan bills QPU time.

To run the live test once the variables are exported: `QUIP_QISKIT_LIVE=1 QUIP_QISKIT_BACKEND=<machine> .venv/bin/pytest quip_solver_qiskit/tests/test_live_ibm.py`.

## License

AGPL-3.0-or-later; see `LICENSE`.
