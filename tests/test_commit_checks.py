"""scripts/commit_checks.py: a changed contract needs a new version, and nothing is committed on main."""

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
    assert checks.contract_versions() == code
    commit(tmp_path)
    assert checks.contract_versions() == code, "committed or not"


def test_what_main_changed_is_not_the_branchs_doing(checks: ModuleType, tmp_path: Path):
    (tmp_path / "mine").write_text("x")
    commit(tmp_path)
    git(tmp_path, "switch", "-q", "main")
    write(tmp_path, "0.9.0", "changed before there was this check")
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(tmp_path, "switch", "-q", "topic")
    assert checks.contract_versions() == 0
    git(tmp_path, "merge", "--no-commit", "--no-ff", "main")
    assert checks.contract_versions() == 0
    write(tmp_path, "0.9.0", "and changed again here")
    assert checks.contract_versions() == 1


def test_without_a_merge_base_a_pull_request_fails(
    checks: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    git(tmp_path, "update-ref", "-d", "refs/remotes/origin/main")
    assert checks.contract_versions() == 0
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    assert checks.contract_versions() == 1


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
