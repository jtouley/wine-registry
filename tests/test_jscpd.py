"""scripts/jscpd.py installs the pinned jscpd once, says why when it cannot, and passes its verdict on."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from wine_registry import settings

TOOL = settings.ROOT / "tools" / "jscpd"


@pytest.fixture
def js(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Callable[[str], ModuleType]) -> ModuleType:
    """The script, with nothing installed yet and its files in tmp_path."""
    mod = script("jscpd")
    lock, modules = tmp_path / "package-lock.json", tmp_path / "node_modules"
    lock.write_text("{}", encoding="utf-8")
    for name, path in {
        "TOOL": tmp_path,
        "LOCK": lock,
        "STAMP": modules / "lock",
        "BIN": modules / "bin",
    }.items():
        monkeypatch.setattr(mod, name, path)
    monkeypatch.setattr(mod.shutil, "which", lambda name: name)
    return mod


@pytest.mark.parametrize("code", [0, 1])
def test_the_exit_code_of_jscpd_is_passed_on(
    js: ModuleType, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    monkeypatch.setattr(
        js, "command", lambda: [sys.executable, "-c", "import sys; sys.exit(int(sys.argv[1]))"]
    )
    assert js.main([str(code)]) == code


def test_it_is_installed_again_only_when_the_lock_file_changes(
    js: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[list[str]] = []

    def npm(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        runs.append(command)
        js.BIN.parent.mkdir(exist_ok=True)
        js.BIN.touch()
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(js.subprocess, "run", npm)
    assert js.command() == js.command() == [str(js.BIN)]
    assert len(runs) == 1 and runs[0][:2] == ["npm", "ci"]
    js.LOCK.write_text('{"changed": 1}', encoding="utf-8")
    js.command()
    assert len(runs) == 2


def test_without_npm_it_says_to_install_node(js: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(js.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="install Node"):
        js.command()


def test_a_failed_install_shows_what_npm_said(js: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    failed = subprocess.CompletedProcess(["npm"], 1, "", "EINTEGRITY: wrong checksum")
    monkeypatch.setattr(js.subprocess, "run", lambda *a, **k: failed)
    with pytest.raises(SystemExit, match="EINTEGRITY"):
        js.command()
    assert not js.STAMP.exists()


def test_the_committed_jscpd_is_pinned_by_version_and_integrity_hash() -> None:
    wanted = json.loads((TOOL / "package.json").read_text(encoding="utf-8"))["dependencies"]["jscpd"]
    lock = json.loads((TOOL / "package-lock.json").read_text(encoding="utf-8"))
    packages = {k: v for k, v in lock["packages"].items() if k}
    assert packages["node_modules/jscpd"]["version"] == wanted  # an exact version, not a range
    assert all(str(v.get("integrity", "")).startswith("sha512-") for v in packages.values()), packages
