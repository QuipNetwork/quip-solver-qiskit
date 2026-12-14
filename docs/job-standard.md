# Circuit job standard

This document defines circuit jobs, version `circuit-v0`: the request a client sends, the result it gets back, the job states, the error codes, and the `--solve` circuit form of the solver binary. `quip_solver_qiskit/standard.py` is its Python surface.

It is written in the style of quip-solver-core's SPEC.md, as a proposal for that contract to adopt. Until it does, this repository is its only implementation.

## 1. What a circuit job is

A circuit job is one fully bound quantum circuit, sent as OpenQASM 2 or OpenQASM 3 text, with a number of shots. The solver transpiles the circuit for one backend, runs it, and returns how many times each measured bitstring occurred.

A Qiskit user produces the program with `qasm3.dumps(circuit)` or `qasm2.dumps(circuit)`.

Every field is encodable on chain: bounded strings, unsigned integers, small enums and one bounded map. JSON is the only encoding in `circuit-v0`. A reader refuses unknown keys everywhere.

## 2. The request: `CircuitParams`

The request is one JSON object.

| Key | Type | Required | Rules |
|---|---|---|---|
| `format` | string | yes | `"openqasm2"` or `"openqasm3"`. Must agree with the program's header. |
| `program` | string | yes | OpenQASM source, UTF-8, 1 to 65,536 bytes. |
| `shots` | integer | yes | 1 to 100,000. |
| `backend` | string or `null` | no | Absent or `null` means the solver's configured default. Otherwise 1 to 64 bytes matching `^[a-z][a-z0-9_]*$`, for example `fake_torino` or `ibm_torino`. |

The program's first statement, after spaces, tabs, carriage returns, line feeds, `//` line comments (ended by a carriage return or a line feed) and `/* */` block comments, is its header. Other Unicode whitespace before the header leaves the program without one:

| Header | `format` |
|---|---|
| `OPENQASM 2.0;` or `OPENQASM 2;` | `"openqasm2"` |
| `OPENQASM 3.0;` or `OPENQASM 3;` | `"openqasm3"` |

```json
{"format": "openqasm3", "program": "OPENQASM 3.0;\ninclude \"stdgates.inc\";\nqubit[2] q;\nbit[2] c;\nh q[0];\ncx q[0], q[1];\nc = measure q;\n", "shots": 1000, "backend": "fake_torino"}
```

The request is malformed when any of these holds:

- It is not JSON, or not an object.
- A required key is missing, or an unknown key is present.
- A value has the wrong type. A boolean is never an integer: `"shots": true` is malformed.
- `format` is not `"openqasm2"` or `"openqasm3"`.
- `program` is empty or longer than 65,536 bytes. This is checked before the program is parsed.
- `shots` is below 1 or above 100,000.
- `backend` is empty, longer than 64 bytes, or does not match `^[a-z][a-z0-9_]*$`.
- The program has no header, or its header names the other version than `format`.

## 3. The payload profile

Both versions accept the standard gate library of their include file (`qelib1.inc`, `stdgates.inc`), custom `gate` definitions, `measure`, `reset`, `barrier`, and measurement in the middle of a circuit. OpenQASM 2 also accepts `if (creg == n)`, and the gate names Qiskit's `qasm2.dumps` writes beyond the original `qelib1.inc` (`sx`, `swap`, `p`, `cp`, `rzz` and the rest of `qasm2.LEGACY_CUSTOM_INSTRUCTIONS`, without `delay` and `u0`, which is a delay under another name). Each of those gates counts as one operation. A program's own `gate` that reuses one of those names is replaced by Qiskit's gate when its signature matches and fails to load when it does not. OpenQASM 3 also accepts one level of `if` / `else`.

A program is refused as `unsupported_program` when it:

- does not parse;
- has unbound parameters (`input` declarations, which load as circuit parameters);
- uses a `for` or `while` loop, or `switch`;
- nests control flow, which includes `else if`;
- uses `delay`, `duration` or `stretch`;
- uses `defcal` or `cal`;
- defines a subroutine (`def`);
- measures nothing;
- has a classical bit outside a register (a bare `bit c;`);
- names a classical register `keys`, `values`, `items`, `shape`, `ndim` or `size`, names Qiskit's result container reserves;
- cannot be transpiled onto the backend.

A program is refused as `too_large` when it has more qubits than the backend has, more than 16 qubits on a `fake_*` backend, more than 256 classical bits, or more than 10,000 operations.

Operations are counted on the loaded circuit with every custom gate definition and control-flow block expanded. Every instruction counts as one: a gate of the standard library, a `measure`, a `reset`, a `barrier`, a call of a custom gate and a control-flow statement, plus everything inside the definition or block it opens. The count stops at the cap, and the check runs before transpiling.

## 4. The result: `CircuitResult`

The result is one JSON object.

| Key | Type | Rules |
|---|---|---|
| `counts` | object, bitstring to integer | Each key is `0`s and `1`s. All keys have the same length, equal to the circuit's classical bits (1 to 256). Each value is at least 1. The values sum to `shots`. Keys are written in ascending order. |
| `shots` | integer | The shots run, equal to the request's. |
| `backend` | string | The machine that ran the circuit, for example `ibm_torino` or `fake_torino`. 1 to 64 bytes. |
| `job_ref` | string | The provider's job id, 1 to 128 bytes. A local uuid on a fake backend. |
| `qpu_seconds` | integer, optional | The QPU time the provider charged for the job, in whole seconds rounded up, at least 0. Present only for a run on a real machine whose charged time the provider reported; absent, never `null`, on a fake backend, when the figure could not be read, or when the provider had not finalized it within about 10 seconds of the job finishing. |

Bit order is Qiskit's. Each key is one merged bitstring over every classical register. The rightmost character is bit 0 of the first classical register, and the last register is leftmost: registers `a[2]` then `b[1]` give keys of the form `b0 a1 a0`.

```json
{"counts": {"00": 489, "01": 7, "10": 6, "11": 498}, "shots": 1000, "backend": "fake_torino", "job_ref": "16ba1fa2-230a-4d2b-b960-aef3217ba4a0"}
```

The number of distinct outcomes is bounded by `shots`, so it has no cap of its own.

## 5. Job states

A service that queues circuit jobs moves each job through these states:

| State | Meaning |
|---|---|
| `queued` | Accepted and waiting to run. |
| `running` | The solver is running it. |
| `done` | Finished; the job carries a result. |
| `failed` | Finished; the job carries an error. |

`queued` moves to `running`, which moves to `done` or `failed`. A job is `failed` exactly when it carries an error. `circuit-v0` has no cancel.

## 6. Errors

An error is one JSON object:

```json
{"code": "unsupported_program", "message": "loops are not accepted (for_loop)"}
```

`message` is one line of at most 1,024 bytes. It never contains a credential.

| Code | Meaning | `--solve` exit |
|---|---|---|
| `malformed` | The request breaks a rule of section 2. | 64 |
| `unsupported_program` | The program does not parse, uses a refused feature, measures nothing, has a classical bit outside a register or a classical register with a reserved name, or cannot be transpiled for the backend (section 3). | 64 |
| `too_large` | More qubits than the backend allows (16 on `fake_*`), more than 256 classical bits, or more than 10,000 operations (section 3). | 65 |
| `backend_unknown` | The named backend does not exist for this provider or instance. | 64 |
| `backend_unavailable` | A real backend is named but credentials are missing or rejected, the provider is unreachable, or a solver setting is invalid. | 69 |
| `provider_failed` | The provider accepted the job, and it then failed or was cancelled on the provider's side. | 70 |
| `timeout` | The job ran past the service's time limit, and the service killed the solver. | none |
| `internal` | Anything else, including a solver output that breaks a rule of section 4. | 70 |

A service refuses a `malformed` request at submit; every other code arrives on a `failed` job.

The exit codes are the solver contract's: 64 ConfigInvalid, 65 Capacity, 69 EnvIncompatible, 70 InternalFatal. `timeout` has no exit code because only a service raises it, never the solver.

## 7. The `--solve` circuit form

The binary is `quip-solver-qiskit`, also runnable as `python -m quip_solver_qiskit`. It supports the modes of the solver contract, plus `--backends`.

### `--capabilities`

This mode prints one JSON object and exits 0. It does not open a device.

```json
{"backend": "exec", "algorithm": "external", "supportedKinds": ["GATE_CIRCUIT"], "maxNodes": 0, "maxEdges": 0, "features": [], "protocolVersion": 2, "streamWidth": 1, "encodings": [], "generators": []}
```

`protocolVersion` is `quip_solver_core.session.PROTOCOL_VERSION`. `exec` and `external` stand in until the contract has values for IBM backends and gate-model sampling.

### `--check`

This mode resolves the configured default backend and exits. Exit 0 means it resolved; exit 69 means it did not. A `fake_*` default always resolves.

### `--backends`

This mode is not part of the solver contract. It needs IBM credentials, makes account queries only and spends no hardware time. It prints one JSON object on one line and exits 0: `backends`, the names of the real machines the instance can use that IBM reports operational, sorted; and `usage`, the instance's usage for the current period (`limit_seconds`, `used_seconds`, `remaining_seconds`, `period_start`, `period_end`). A figure IBM does not give is `null`, and `usage` is `null` when IBM does not report it at all. Without credentials, or when the account cannot be opened, it refuses as `--check` does: nothing on stdout, a `backend_unavailable` error object as stderr's last line, exit 69.

```json
{"backends": ["ibm_fez", "ibm_kingston", "ibm_marrakesh"], "usage": {"limit_seconds": 600, "used_seconds": 2, "remaining_seconds": 598, "period_start": "2026-11-15T09:11:38.256Z", "period_end": "2026-12-13T09:11:38.256Z"}}
```

### `--solve`

This mode reads one JSON object on stdin: the keys of `CircuitParams` plus `"problem": "circuit"`, which is required. A missing `problem`, or any other value, is malformed.

```json
{"problem": "circuit", "format": "openqasm3", "program": "OPENQASM 3.0;\ninclude \"stdgates.inc\";\nqubit[2] q;\nbit[2] c;\nh q[0];\ncx q[0], q[1];\nc = measure q;\n", "shots": 100}
```

On success it writes one line on stdout, then a newline, and exits 0. The line is the `CircuitResult` object with one more key:

| Key | Type | Meaning |
|---|---|---|
| `timing` | object | `total_us`, the whole solve in microseconds, as an integer. |

```json
{"counts": {"00": 49, "11": 51}, "shots": 100, "backend": "fake_torino", "job_ref": "16ba1fa2-230a-4d2b-b960-aef3217ba4a0", "timing": {"total_us": 1500000}}
```

On refusal it writes nothing on stdout. It writes the error object as one JSON line on stderr, as stderr's last line, and exits with the code in section 6.

### Session mode

Session mode is not implemented for circuits. The proto has no circuit payload or counts result yet. `--quip-coordinator` exits 64 with an error that names the missing circuit kind.

## 8. The backend switch

`QUIP_QISKIT_BACKEND` names the backend for every request without a `backend` key. Its default is `fake_torino`.

| Name | Runs on | Needs |
|---|---|---|
| starts with `fake_` | Qiskit's fake backend of that name, simulated locally with the device's noise model | nothing |
| anything else | the real IBM Quantum machine of that name | `IBM_QUANTUM_TOKEN` and `IBM_QUANTUM_INSTANCE` |

A request's own `backend` follows the same rule. The token and instance come from the environment only. Without them, a real backend is refused as `backend_unavailable` before any network call.
