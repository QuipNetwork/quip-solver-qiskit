"""Credentials stay out of the runtime library's own log lines and warnings."""

from __future__ import annotations

import logging
import sys
import warnings
from collections.abc import Iterator
from urllib.parse import quote

import pytest

from quip_solver_qiskit import cli
from quip_solver_qiskit.providers import RedactingFilter, ibm

TOKEN = "tok-not-a-real-key-7f3a"
INSTANCE = "crn:v1:bluemix:public:quantum-computing:us-east:a/not-a-real-account::"
QUOTED = quote(INSTANCE, safe="")
CREDS = {"IBM_QUANTUM_TOKEN": TOKEN, "IBM_QUANTUM_INSTANCE": INSTANCE}


def record(msg: str, *args: object, name: str = "qiskit_ibm_runtime.qiskit_runtime_service") -> logging.LogRecord:
    return logging.LogRecord(name, logging.WARNING, __file__, 1, msg, args, None)


@pytest.fixture
def runtime_filters() -> Iterator[logging.Logger]:
    """The runtime logger, with its filters and showwarning restored afterwards."""
    runtime = logging.getLogger(ibm.RUNTIME_LOGGER)
    targets = (runtime, *runtime.handlers)
    saved = [list(t.filters) for t in targets]
    shown = warnings.showwarning
    yield runtime
    for target, filters in zip(targets, saved, strict=True):
        target.filters[:] = filters
    warnings.showwarning = shown


def test_quoted_crn_differs_from_plain() -> None:
    assert QUOTED != INSTANCE


def test_filter_redacts_token_crn_and_quoted_crn() -> None:
    rec = record("Invalid instance %s; see https://quantum.cloud.ibm.com/instances/%s with %s", INSTANCE, QUOTED, TOKEN)
    assert RedactingFilter(ibm.runtime_secrets(CREDS)).filter(rec) is True
    message = rec.getMessage()
    assert TOKEN not in message
    assert INSTANCE not in message
    assert QUOTED not in message
    assert message == "Invalid instance ***; see https://quantum.cloud.ibm.com/instances/*** with ***"


def test_filter_leaves_clean_record_unchanged() -> None:
    rec = record("Loading instance: %s, plan: %s", "open-instance", "open")
    assert RedactingFilter(ibm.runtime_secrets(CREDS)).filter(rec) is True
    assert rec.msg == "Loading instance: %s, plan: %s"
    assert rec.args == ("open-instance", "open")


def test_filter_redacts_traceback_text() -> None:
    try:
        raise RuntimeError(f"401 for {INSTANCE}")
    except RuntimeError:
        rec = logging.LogRecord("qiskit_ibm_runtime", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    RedactingFilter(ibm.runtime_secrets(CREDS)).filter(rec)
    assert rec.exc_text
    assert INSTANCE not in rec.exc_text


def test_no_credentials_no_secrets() -> None:
    assert ibm.runtime_secrets({}) == []


def test_install_covers_the_runtime_logger_and_its_handlers(runtime_filters: logging.Logger) -> None:
    assert runtime_filters.handlers, "the runtime attaches its own handler on import"
    ibm.redact_runtime_output(CREDS)
    ibm.redact_runtime_output(CREDS)
    for target in (runtime_filters, *runtime_filters.handlers):
        redacting = [f for f in target.filters if isinstance(f, RedactingFilter)]
        assert len(redacting) == 1
        rec = record("Invalid instance %s", INSTANCE)
        target.filter(rec)
        assert rec.getMessage() == "Invalid instance ***"


def test_install_redacts_runtime_warnings(runtime_filters: logging.Logger) -> None:
    shown: list[str] = []
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.showwarning = lambda message, *args, **kwargs: shown.append(str(message))
        ibm.redact_runtime_output(CREDS)
        ibm.redact_runtime_output(CREDS)
        warnings.warn(f"Check https://quantum.cloud.ibm.com/instances/{QUOTED} for more details.", stacklevel=1)
        warnings.warn("nothing secret here", stacklevel=1)
    assert shown == ["Check https://quantum.cloud.ibm.com/instances/*** for more details.", "nothing secret here"]


@pytest.mark.parametrize("mode", ["--check", "--solve", "--backends"])
def test_cli_modes_install_redaction(
    mode: str, runtime_filters: logging.Logger, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed: list[object] = []
    monkeypatch.setattr(ibm, "redact_runtime_output", installed.append)
    monkeypatch.setattr(cli, "run_check", lambda: 0)
    monkeypatch.setattr(cli, "run_solve", lambda: 0)
    monkeypatch.setattr(cli, "run_backends", lambda: 0)
    assert cli.main([mode]) == 0
    assert len(installed) == 1
