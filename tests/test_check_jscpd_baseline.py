"""scripts/check_jscpd_baseline.py fails when .jscpd-baseline.json lists a clone the tree no longer has."""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

# A stand-in for `jscpd --update-baseline`: it writes the fingerprints in FOUND to the --baseline file it is given.
STUB = """\
import json, os, sys
args = sys.argv[1:]
if os.environ.get("STUB_FAIL"):
    sys.exit(2)
path = args[args.index("--baseline") + 1]
json.dump({"version": 2, "fingerprints": json.loads(os.environ["FOUND"])}, open(path, "w"))
"""


@pytest.fixture
def cjb(script: Callable[[str], ModuleType]) -> ModuleType:
    return script("check_jscpd_baseline")


@pytest.fixture
def stub(tmp_path: Path) -> str:
    script = tmp_path / "jscpd_stub.py"
    script.write_text(STUB, encoding="utf-8")
    return shlex.join([sys.executable, str(script)])


def run(
    cjb: ModuleType,
    tmp_path: Path,
    stub: str,
    monkeypatch: pytest.MonkeyPatch,
    known: dict[str, int],
    found: dict[str, int],
) -> int:
    baseline = tmp_path / "jscpd-baseline.json"
    baseline.write_text(json.dumps({"version": 2, "fingerprints": known}), encoding="utf-8")
    monkeypatch.setenv("FOUND", json.dumps(found))
    args = ["--baseline", str(baseline), "--config", str(tmp_path / "c.json"), "--jscpd", stub]
    return int(cjb.main(args))


def test_the_same_fingerprints_pass(
    cjb: ModuleType, tmp_path: Path, stub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(cjb, tmp_path, stub, monkeypatch, {"a": 1, "b": 2}, {"a": 1, "b": 2}) == 0


def test_a_fingerprint_that_is_gone_fails(
    cjb: ModuleType,
    tmp_path: Path,
    stub: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(cjb, tmp_path, stub, monkeypatch, {"a": 1, "b": 1}, {"a": 1}) == 1
    assert "  - b" in capsys.readouterr().out


def test_a_count_that_went_down_fails(
    cjb: ModuleType, tmp_path: Path, stub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(cjb, tmp_path, stub, monkeypatch, {"a": 3}, {"a": 2}) == 1


def test_new_clones_are_left_to_jscpds_own_fail_on_new_clones(
    cjb: ModuleType, tmp_path: Path, stub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(cjb, tmp_path, stub, monkeypatch, {"a": 1}, {"a": 2, "c": 1}) == 0


def test_a_jscpd_failure_fails_closed(
    cjb: ModuleType, tmp_path: Path, stub: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_FAIL", "1")
    with pytest.raises(SystemExit, match="jscpd failed"):
        run(cjb, tmp_path, stub, monkeypatch, {"a": 1}, {"a": 1})
