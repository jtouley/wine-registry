"""scripts/commit_checks.py: a changed contract needs a new version, no floor goes down, and nothing is committed on main."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

CONTRACT = "version: {version}\nname: {name}\n"


def git(root: Path, *args: str) -> None:
    who = ["-c", "user.name=Nobody", "-c", "user.email=nobody@example.com"]
    subprocess.run(["git", *who, *args], cwd=root, check=True, capture_output=True)  # noqa: S603, S607 - git, in a repository of the test's own


def write(root: Path, version: str, name: str = "wines", of: str = "a") -> None:
    (root / "contracts" / f"{of}.odcs.yaml").write_text(CONTRACT.format(version=version, name=name))


def commit(root: Path) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-qm", "x")


@pytest.fixture
def checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: Callable[[str], ModuleType]
) -> ModuleType:
    """The script, in a repository with one contract on origin/main and a branch off it."""
    for name in ("COMPLEXITY_BASE", "GITHUB_BASE_REF", "GITHUB_EVENT_NAME", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    found = script("commit_checks")
    monkeypatch.setattr(found, "ROOT", tmp_path)
    (tmp_path / "contracts").mkdir()
    git(tmp_path, "init", "-qb", "main")
    write(tmp_path, "0.9.0")
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(tmp_path, "switch", "-qc", "topic")
    return found


@pytest.mark.parametrize(
    ("version", "name", "code"),
    [
        ("0.9.0", "wines  # the same", 0),
        ("0.9.0", "bottles", 1),
        ("0.8.0", "bottles", 1),
        ("new", "bottles", 1),
        ("0.10.0", "bottles", 0),
    ],
)
def test_a_contract_that_says_something_else_needs_a_higher_version(
    checks: ModuleType, tmp_path: Path, version: str, name: str, code: int
):
    write(tmp_path, version, name)
    write(tmp_path, "0.1.0", of="a_new_one")
    assert checks.against_base(checks.contract_versions) == code
    commit(tmp_path)
    assert checks.against_base(checks.contract_versions) == code, "committed or not"


def test_what_main_changed_is_not_the_branchs_doing(checks: ModuleType, tmp_path: Path):
    (tmp_path / "mine").write_text("x")
    commit(tmp_path)
    git(tmp_path, "switch", "-q", "main")
    write(tmp_path, "0.9.0", "changed before there was this check")
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(tmp_path, "switch", "-q", "topic")
    assert checks.against_base(checks.contract_versions) == 0
    git(tmp_path, "merge", "--no-commit", "--no-ff", "main")
    assert checks.against_base(checks.contract_versions) == 0
    write(tmp_path, "0.9.0", "and changed again here")
    assert checks.against_base(checks.contract_versions) == 1


def test_without_a_merge_base_a_pull_request_fails(
    checks: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    git(tmp_path, "update-ref", "-d", "refs/remotes/origin/main")
    assert checks.against_base(checks.contract_versions) == 0
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    assert checks.against_base(checks.contract_versions) == 1


def test_a_commit_on_main_is_refused(checks: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    write(tmp_path, "0.9.1")
    git(tmp_path, "add", "-A")
    assert checks.not_on_main() == 0
    git(tmp_path, "switch", "-q", "main")
    assert checks.not_on_main() == 1
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert checks.not_on_main() == 0
    monkeypatch.delenv("GITHUB_ACTIONS")
    git(tmp_path, "reset", "-q")
    assert checks.not_on_main() == 0, "nothing is being committed"


FLOORS = "at_least: {{found: {found}}}\nat_most: {{wrong: {wrong}}}\n"


def set_floors(root: Path, coverage: int, found: int, wrong: int) -> None:
    (root / "pyproject.toml").write_text(f"[tool.coverage.report]\nfail_under = {coverage}\n")
    (root / "evals" / "taste").mkdir(parents=True, exist_ok=True)
    (root / "evals" / "taste" / "floors.yaml").write_text(FLOORS.format(found=found, wrong=wrong))


def test_a_floor_only_gets_stricter(checks: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    set_floors(tmp_path, 95, 66, 6)
    assert checks.against_base(checks.floors) == 0, "main has none yet"
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    for coverage, found, wrong, loosened in [
        (95, 66, 6, ""),
        (96, 67, 5, ""),
        (94, 66, 6, "coverage"),
        (95, 65, 6, "found"),
        (95, 66, 7, "wrong"),
    ]:
        set_floors(tmp_path, coverage, found, wrong)
        assert checks.against_base(checks.floors) == bool(loosened)
        assert capsys.readouterr().err.partition(":")[0] == loosened
    (tmp_path / "evals" / "taste" / "floors.yaml").unlink()
    assert checks.against_base(checks.floors) == 1, "nor is one dropped"


def test_two_branches_with_the_same_new_version_are_told_the_next(
    checks: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    write(tmp_path, "0.10.0", "mine")
    commit(tmp_path)
    git(tmp_path, "switch", "-qC", "other", "origin/main")
    write(tmp_path, "0.10.0", "theirs")
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(tmp_path, "switch", "-q", "topic")
    git(tmp_path, "merge", "-q", "-X", "ours", "origin/main")
    assert checks.against_base(checks.contract_versions) == 1
    said = capsys.readouterr().err
    assert "contracts/a.odcs.yaml" in said and "0.10.1" in said and "0.11.0" in said
