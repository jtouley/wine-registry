#!/usr/bin/env python3
"""Run jscpd from tools/jscpd, installed with `npm ci` from its package-lock.json (every package pinned by sha512).

The hook, `make sprawl` and CI all go through this, so jscpd is never fetched by version alone. The install is redone
only when package-lock.json changed since the last one (a copy of it is kept as node_modules/.installed-lock.json).
npm runs no install scripts (npm_config_ignore_scripts): jscpd and its per-platform binary need none.

Usage: jscpd.py [jscpd args...]
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "jscpd"
LOCK = TOOL / "package-lock.json"
STAMP = TOOL / "node_modules" / ".installed-lock.json"
BIN = TOOL / "node_modules" / ".bin" / ("jscpd.cmd" if os.name == "nt" else "jscpd")


def ensure_installed() -> Path:
    lock = LOCK.read_bytes()
    if not (BIN.exists() and STAMP.exists() and STAMP.read_bytes() == lock):
        npm = shutil.which("npm")
        if npm is None:
            sys.exit("the copy-paste check needs Node 18 or later, and there is no npm here: install Node")
        env = {**os.environ, "npm_config_ignore_scripts": "true"}
        ci = [npm, "ci", "--no-audit", "--no-fund", "--loglevel=error"]
        proc = subprocess.run(ci, cwd=TOOL, env=env, capture_output=True, text=True, check=False)  # noqa: S603 - fixed arguments
        if proc.returncode != 0:
            sys.exit(f"npm ci in {TOOL} failed ({proc.returncode}):\n{proc.stdout}{proc.stderr}")
        STAMP.write_bytes(lock)
    return BIN


def command() -> list[str]:
    return [str(ensure_installed())]


def main(argv: list[str]) -> int:
    return subprocess.run([*command(), *argv], check=False).returncode  # noqa: S603 - fixed command, the caller's own arguments


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
