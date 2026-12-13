"""scripts/fetch-fonts.py, run against a file:// folder: no network."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fetch-fonts.py"
NAMES = (
    "ABCGaisyrVariable.woff2",
    "ABCGaisyrVariableItalic.woff2",
    "ABCFavoritVariable.woff2",
    "ABCFavoritMonoVariable.woff2",
)
FAILED = "make demo: brand fonts not downloaded; the page uses system fonts"


def run(target: Path, source: Path) -> subprocess.CompletedProcess[str]:
    env = {"QUIP_QISKIT_FONTS_URL": source.as_uri(), "PATH": "/usr/bin:/bin"}
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(target)],
        check=False, env=env, capture_output=True, text=True, timeout=60,
    )


def serve(folder: Path, content: bytes = b"wOF2 font bytes") -> Path:
    folder.mkdir()
    for name in NAMES:
        (folder / name).write_bytes(content)
    return folder


def test_fetches_every_missing_font(tmp_path: Path) -> None:
    source = serve(tmp_path / "src")
    target = tmp_path / "fonts"
    result = run(target, source)
    assert result.returncode == 0
    assert sorted(p.name for p in target.iterdir()) == sorted(NAMES)
    assert (target / NAMES[0]).read_bytes() == b"wOF2 font bytes"


def test_skips_when_all_are_present(tmp_path: Path) -> None:
    target = serve(tmp_path / "fonts", b"wOF2 already here")
    result = run(target, tmp_path / "nowhere")
    assert result.returncode == 0
    assert result.stdout == result.stderr == ""
    assert (target / NAMES[0]).read_bytes() == b"wOF2 already here"


@pytest.mark.parametrize("broken", ["missing", "not-woff2"])
def test_failure_is_one_line_and_never_fails(tmp_path: Path, broken: str) -> None:
    source = tmp_path / "nowhere" if broken == "missing" else serve(tmp_path / "src", b"<html>not a font")
    target = tmp_path / "fonts"
    result = run(target, source)
    assert result.returncode == 0
    assert result.stderr.strip().splitlines() == [FAILED]
    assert not any(p.suffix == ".woff2" for p in target.iterdir())
