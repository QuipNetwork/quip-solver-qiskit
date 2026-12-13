.PHONY: check lint types test fonts demo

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

# The page's brand fonts are not committed. `make fonts` fetches any missing
# ones from QUIP_QISKIT_FONTS_URL (default https://developers.quip.network/fonts/),
# best effort; `make demo` does the same. Offline, copy them in from a folder
# that holds them: make fonts FONTS_SRC=/path/to/fonts
FONTS := ABCGaisyrVariable.woff2 ABCGaisyrVariableItalic.woff2 ABCFavoritVariable.woff2 ABCFavoritMonoVariable.woff2
FONTS_DIR := demo/fonts

fonts:
	@if [ -z "$(FONTS_SRC)" ]; then \
		py=$(VENV)/python; [ -x "$$py" ] || py=python3; \
		"$$py" scripts/fetch-fonts.py $(FONTS_DIR); \
	else \
		mkdir -p $(FONTS_DIR) && cp $(addprefix $(FONTS_SRC)/,$(FONTS)) $(FONTS_DIR)/; \
	fi
