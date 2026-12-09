"""A stand-in for ``quip-solver-qiskit --solve`` in the service tests.

Run as a script. It reads the ``--solve`` request on stdin and acts on the
first ``// stub: <action> <args>`` line of its program:

- none: succeed with fixed counts (half ``00``, half ``11``)
- ``refuse <code> <exit> <message...>``: write an error object on stderr and exit
- ``garbage <exit>``: write a line that is not JSON on stderr and exit
- ``bad-stdout``: write a line that is not JSON on stdout and exit 0
- ``flood``: write more than 4 MiB on stdout and exit 0
- ``sleep <seconds> <pidfile>``: start a child in its own process group (the same one),
  write ``{"pgid", "child"}`` to pidfile, then sleep
- ``orphan <pidfile>``: start a child that holds stdout and stderr open for
  25 s, write ``{"pgid", "child"}`` to pidfile, then succeed and exit
- ``env <path>``: write its environment's names to path as JSON, then succeed
- ``leak``: refuse with a message holding ``IBM_QUANTUM_TOKEN``'s value
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time


def marker(program: str) -> list[str]:
    for line in program.splitlines():
        line = line.strip()
        if line.startswith("// stub:"):
            return line[len("// stub:") :].split()
    return []


def succeed(request: dict) -> int:
    shots = request["shots"]
    half = shots // 2
    counts = {"00": half, "11": shots - half} if half else {"11": shots}
    result = {
        "counts": counts,
        "shots": shots,
        "backend": request.get("backend") or "fake_stub",
        "job_ref": "stub-job",
        "timing": {"total_us": 1},
    }
    print(json.dumps(result))
    return 0


def refuse(code: str, exit_code: int, message: str) -> int:
    print("stub: refusing", file=sys.stderr)
    print(json.dumps({"code": code, "message": message}), file=sys.stderr)
    return exit_code


def main() -> int:
    if sys.argv[1:] != ["--solve"]:
        print("stub: expected --solve", file=sys.stderr)
        return 64
    request = json.loads(sys.stdin.read())
    if request.get("problem") != "circuit":
        return refuse("malformed", 64, "problem is not circuit")
    action, *args = marker(request["program"]) or ["succeed"]
    if action == "refuse":
        return refuse(args[0], int(args[1]), " ".join(args[2:]))
    if action == "garbage":
        print("stub: something went wrong <<not json>>", file=sys.stderr)
        return int(args[0])
    if action == "bad-stdout":
        print("this is not a result")
        return 0
    if action == "flood":
        sys.stdout.write("x" * (5 * 1024 * 1024))
        return 0
    if action == "sleep":
        child = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({float(args[0])})"])
        with open(args[1], "w", encoding="utf-8") as handle:
            json.dump({"pgid": os.getpgid(0), "child": child.pid}, handle)
        time.sleep(float(args[0]))
        return succeed(request)
    if action == "orphan":
        # The child inherits stdout and stderr and outlives this process.
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(25)"])
        with open(args[0], "w", encoding="utf-8") as handle:
            json.dump({"pgid": os.getpgid(0), "child": child.pid}, handle)
        return succeed(request)
    if action == "env":
        with open(args[0], "w", encoding="utf-8") as handle:
            json.dump(sorted(os.environ), handle)
        return succeed(request)
    if action == "leak":
        token = os.environ.get("IBM_QUANTUM_TOKEN", "")
        return refuse("backend_unavailable", 69, f"IBM refused token {token} for this instance")
    return succeed(request)


if __name__ == "__main__":
    sys.exit(main())
