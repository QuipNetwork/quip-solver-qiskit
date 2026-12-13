"""Fetch the demo page's brand fonts into demo/fonts/ when any are missing.

Run by `make demo` and `make fonts`. Best effort: a font that cannot be
fetched leaves the page on system fonts, and this script still exits 0.
The base URL comes from QUIP_QISKIT_FONTS_URL, default below.
"""

from __future__ import annotations

import http.client
import os
import sys
import urllib.request
from pathlib import Path

FONTS = (
    "ABCGaisyrVariable.woff2",
    "ABCGaisyrVariableItalic.woff2",
    "ABCFavoritVariable.woff2",
    "ABCFavoritMonoVariable.woff2",
)
DEFAULT_URL = "https://developers.quip.network/fonts/"
TIMEOUT_S = 10
MAX_BYTES = 2 * 1024 * 1024
MAGIC = b"wOF2"


def fetch(base: str, name: str, target: Path) -> None:
    """Download one font to ``target`` through a temporary file; raise on any problem."""
    with urllib.request.urlopen(base + name, timeout=TIMEOUT_S) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or not data.startswith(MAGIC):
        raise ValueError(f"{name} is not a WOFF2 file")
    partial = target.with_name(target.name + ".part")
    partial.write_bytes(data)
    partial.replace(target)


def main(argv: list[str]) -> int:
    folder = Path(argv[1]) if len(argv) > 1 else Path("demo/fonts")
    missing = [name for name in FONTS if not (folder / name).is_file()]
    if not missing:
        return 0
    base = os.environ.get("QUIP_QISKIT_FONTS_URL") or DEFAULT_URL
    if not base.endswith("/"):
        base += "/"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name in missing:
            fetch(base, name, folder / name)
    # URLError, HTTPError and timeouts are OSErrors; a cut-off body is an
    # HTTPException; a wrong file is a ValueError.
    except (OSError, http.client.HTTPException, ValueError):
        print("make demo: brand fonts not downloaded; the page uses system fonts", file=sys.stderr)
        return 0
    print(f"make demo: fetched {len(missing)} brand font file(s) into {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
