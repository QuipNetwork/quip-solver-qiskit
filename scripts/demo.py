"""Submit a circuit built in Qiskit to the job service and print its counts.

    QUIP_QISKIT_API_KEY=<key> python scripts/demo.py --circuit bell
    QUIP_QISKIT_API_KEY=<key> python scripts/demo.py --circuit ghz --qubits 4 --shots 500

The circuit is exported with ``qasm3.dumps`` and posted to ``POST /jobs``;
the script polls ``GET /jobs/{id}`` every 2 s until the job settles. A failed
job prints its error object on stderr and exits 1.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

from qiskit import QuantumCircuit, qasm3

POLL_S = 2.0
BAR_WIDTH = 40


def build(kind: str, qubits: int) -> QuantumCircuit:
    """A Bell pair, or a GHZ state on ``qubits`` qubits, measured into c."""
    n = 2 if kind == "bell" else qubits
    circuit = QuantumCircuit(n, n)
    circuit.h(0)
    for target in range(1, n):
        circuit.cx(target - 1, target)
    circuit.measure(range(n), range(n))
    return circuit


def call(method: str, url: str, key: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    # The service compares the header's bytes with the key's UTF-8 bytes;
    # http.client encodes header values as Latin-1, so hand it the UTF-8
    # bytes spelled as Latin-1 characters.
    request.add_header("X-API-Key", key.encode("utf-8").decode("latin-1"))
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        sys.exit(f"{method} {url}: HTTP {exc.code} {detail}")
    except urllib.error.URLError as exc:
        sys.exit(f"{method} {url}: {exc.reason}")


def print_counts(result: dict) -> None:
    counts: dict[str, int] = result["counts"]
    top = max(counts.values())
    width = max(len("outcome"), max(len(key) for key in counts))
    print(f"backend  {result['backend']}")
    print(f"job_ref  {result['job_ref']}")
    print(f"shots    {result['shots']}")
    print()
    print(f"{'outcome':<{width}}  {'count':>7}")
    for key in sorted(counts):
        bar = "#" * max(1, round(counts[key] / top * BAR_WIDTH))
        print(f"{key:<{width}}  {counts[key]:>7}  {bar}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Submit a Qiskit circuit to the job service and print its counts.")
    parser.add_argument("--circuit", choices=["bell", "ghz"], default="bell")
    parser.add_argument("--qubits", type=int, default=3, help="GHZ width (default 3)")
    parser.add_argument("--shots", type=int, default=1000)
    parser.add_argument("--backend", default=None, help="default: the service's QUIP_QISKIT_BACKEND")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args(argv)

    key = os.environ.get("QUIP_QISKIT_API_KEY")
    if not key:
        parser.error("set QUIP_QISKIT_API_KEY to the service's key")
    if args.circuit == "ghz" and args.qubits < 2:
        parser.error("--qubits must be at least 2")

    body: dict = {
        "format": "openqasm3",
        "program": qasm3.dumps(build(args.circuit, args.qubits)),
        "shots": args.shots,
    }
    if args.backend:
        body["backend"] = args.backend

    base = args.url.rstrip("/")
    job_id = call("POST", f"{base}/jobs", key, body)["id"]
    print(f"job {job_id} submitted", file=sys.stderr)

    state = None
    while True:
        view = call("GET", f"{base}/jobs/{job_id}", key)
        if view["state"] != state:
            state = view["state"]
            print(f"job {job_id} {state}", file=sys.stderr)
        if state == "done":
            print_counts(view["result"])
            return 0
        if state == "failed":
            print(json.dumps(view["error"]), file=sys.stderr)
            return 1
        time.sleep(POLL_S)


if __name__ == "__main__":
    sys.exit(main())
