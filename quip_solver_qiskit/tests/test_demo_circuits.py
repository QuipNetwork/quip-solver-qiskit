"""The demo page's preset circuits and the files in demo/circuits/ stay equal."""

from __future__ import annotations

import json
import re
from pathlib import Path

DEMO = Path(__file__).resolve().parents[2] / "demo"

# A preset's program, written as a double-quoted JavaScript string, which reads as JSON.
PROGRAM = re.compile(r'^    program: ("(?:[^"\\]|\\.)*"),$', re.MULTILINE)


def preset_programs() -> list[str]:
    page = (DEMO / "index.html").read_text(encoding="utf-8")
    start = page.index("const EXAMPLES = {")
    block = page[start : page.index("\n};", start)]
    return [json.loads(literal) for literal in PROGRAM.findall(block)]


def test_every_preset_has_a_circuit_file_and_every_file_a_preset() -> None:
    programs = preset_programs()
    files = sorted((DEMO / "circuits").glob("*.qasm"))
    assert programs, "no preset programs found in demo/index.html"
    assert sorted(programs) == sorted(path.read_text(encoding="utf-8") for path in files)


def test_circuit_files_end_in_one_newline() -> None:
    for path in (DEMO / "circuits").glob("*.qasm"):
        text = path.read_text(encoding="utf-8")
        assert text.endswith("\n") and not text.endswith("\n\n"), path.name
