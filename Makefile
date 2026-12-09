.PHONY: check lint types test

VENV := .venv/bin

check: lint types test

# scripts/ is linted once it exists.
lint:
	$(VENV)/ruff check quip_solver_qiskit $(wildcard scripts)

types:
	$(VENV)/pyright quip_solver_qiskit

test:
	$(VENV)/pytest quip_solver_qiskit/tests -q
