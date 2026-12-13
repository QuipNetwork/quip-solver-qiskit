#!/bin/sh
# Start the job service in the foreground and open its page in the browser.
# Run through `make demo`. The demo needs no API key: it sets
# QUIP_QISKIT_AUTH=off, which the service accepts on a loopback host only.
# Settings come from the environment:
#   QUIP_QISKIT_HOST     default 127.0.0.1 (must stay a loopback address)
#   QUIP_QISKIT_PORT     default 8000
#   QUIP_QISKIT_BACKEND  default fake_torino
#   QUIP_QISKIT_FONTS_URL  where missing brand fonts are fetched from
# Ctrl-C stops the service and leaves nothing running.

set -eu

QUIP_QISKIT_AUTH=off
QUIP_QISKIT_HOST=${QUIP_QISKIT_HOST:-127.0.0.1}
QUIP_QISKIT_PORT=${QUIP_QISKIT_PORT:-8000}
QUIP_QISKIT_BACKEND=${QUIP_QISKIT_BACKEND:-fake_torino}
# The demo page lives in demo/, outside the package; the service serves it
# only because this setting names it.
QUIP_QISKIT_PAGE_DIR=$(pwd)/demo
export QUIP_QISKIT_AUTH QUIP_QISKIT_HOST QUIP_QISKIT_PORT QUIP_QISKIT_BACKEND QUIP_QISKIT_PAGE_DIR

VENV=.venv
PYTHON=$VENV/bin/python
SERVICE=$VENV/bin/quip-qiskit-service

# 1. The environment: create and install it once.
if [ ! -x "$SERVICE" ]; then
    if ! command -v uv >/dev/null 2>&1; then
        echo "make demo: uv is not installed; install it from https://docs.astral.sh/uv/ and run make demo again" >&2
        exit 1
    fi
    echo "make demo: setting up $VENV (first run only)"
    if [ ! -x "$PYTHON" ]; then
        uv venv -p 3.12 "$VENV"
    fi
    uv pip install --python "$PYTHON" -e .
fi

# The brand fonts are not committed: fetch any that are missing, best
# effort; without them the page uses system fonts.
"$PYTHON" scripts/fetch-fonts.py demo/fonts || true

# 2. Refuse a port something else holds; never stop it.
if ! "$PYTHON" -c '
import socket, sys
s = socket.socket()
try:
    s.bind((sys.argv[1], int(sys.argv[2])))
except OSError:
    sys.exit(1)
finally:
    s.close()
' "$QUIP_QISKIT_HOST" "$QUIP_QISKIT_PORT"; then
    echo "make demo: $QUIP_QISKIT_HOST:$QUIP_QISKIT_PORT is already in use; stop what holds it, or pick another port: make demo QUIP_QISKIT_PORT=8001" >&2
    exit 1
fi

ADDRESS="http://$QUIP_QISKIT_HOST:$QUIP_QISKIT_PORT/"

cat <<EOF

  Quip Network: Run a Quantum Circuit, local demo
  Page:     $ADDRESS
  Backend:  $QUIP_QISKIT_BACKEND
  Ctrl-C stops the service.

EOF

SERVICE_PID=
OPENER_PID=

stop() {
    trap - INT TERM HUP
    if [ -n "$OPENER_PID" ]; then kill "$OPENER_PID" 2>/dev/null || true; fi
    if [ -n "$SERVICE_PID" ]; then
        kill -TERM "$SERVICE_PID" 2>/dev/null || true
        wait "$SERVICE_PID" 2>/dev/null || true
    fi
    exit 0
}
trap stop INT TERM HUP

# 3. The service, with its log on this terminal.
"$SERVICE" &
SERVICE_PID=$!

# 4. Once /healthz answers, open the page.
(
    tries=0
    until "$PYTHON" -c '
import sys, urllib.request
urllib.request.urlopen(sys.argv[1] + "healthz", timeout=1).read()
' "$ADDRESS" >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -ge 60 ] || ! kill -0 "$SERVICE_PID" 2>/dev/null; then
            exit 0
        fi
        sleep 1
    done
    if [ "$(uname -s)" = Darwin ] && command -v open >/dev/null 2>&1; then
        open "$ADDRESS"
    elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$ADDRESS" >/dev/null 2>&1
    else
        echo "make demo: open $ADDRESS in a browser"
    fi
) &
OPENER_PID=$!

# The service exits on its own only on an error (or after Ctrl-C).
status=0
wait "$SERVICE_PID" || status=$?
kill "$OPENER_PID" 2>/dev/null || true
exit "$status"
