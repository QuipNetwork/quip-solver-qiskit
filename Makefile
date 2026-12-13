.PHONY: check lint types test demo

VENV := .venv/bin

check: lint types test

# scripts/ is linted once it exists.
lint:
	$(VENV)/ruff check quip_solver_qiskit $(wildcard scripts)

types:
	$(VENV)/pyright quip_solver_qiskit

test:
	$(VENV)/pytest quip_solver_qiskit/tests -q

# Set up .venv if needed, start the service on 127.0.0.1:8000 with no API
# key (QUIP_QISKIT_AUTH=off, loopback only) serving the demo page in demo/,
# and open it. Override QUIP_QISKIT_PORT, QUIP_QISKIT_HOST (a loopback
# address) or QUIP_QISKIT_BACKEND, on the command line or in the
# environment. Ctrl-C stops it.
demo:
	@sh scripts/demo-service.sh
