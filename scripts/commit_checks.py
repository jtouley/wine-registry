"""Two pre-commit hooks:  uv run python scripts/commit_checks.py contract-versions | not-on-main

contract-versions: a contract that says something else than at the merge base has a higher version. Comments and layout
say nothing. not-on-main: a commit goes on a branch. After health-data-registry's scripts/commit_checks.py (Apache-2.0).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = "contracts"


def git(*args: str) -> str | None:
    """What git prints, None when it fails."""
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603, S607 - git, fixed commands
    return done.stdout.strip() if done.returncode == 0 else None


def base() -> str | None:
    """The commit to compare with, found as the complexipy hook finds it: the merge base with COMPLEXITY_BASE, else with
    the base branch. While main is being merged that is main itself, so its changes don't count as the branch's. With no
    such branch it is HEAD; a pull request's run, or one with COMPLEXITY_BASE, gets none then."""
    stated = os.environ.get("COMPLEXITY_BASE")
    ref = stated or f"origin/{os.environ.get('GITHUB_BASE_REF') or 'main'}"
    merging = ROOT / (git("rev-parse", "--git-path", "MERGE_HEAD") or "MERGE_HEAD")
    heads = ["HEAD", *(merging.read_text().split() if merging.exists() else [])]
    must = stated or os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    return git("merge-base", ref, *heads) or (None if must else "HEAD")


def version(contract: dict[str, Any]) -> tuple[int, ...]:
    """1.2.10 as (1, 2, 10); empty, so lower than any, when it is not three numbers."""
    parts = str(contract.get("version")).split(".")
    return tuple(map(int, parts)) if len(parts) == 3 and all(p.isdecimal() for p in parts) else ()


def contract_versions() -> int:
    before = base()
    if before is None:
        print(
            "contract versions: no merge base; run git fetch origin main (a shallow checkout?)",
            file=sys.stderr,
        )
        return 1
    wrong = 0
    for path in sorted((ROOT / CONTRACTS).glob("*.odcs.yaml")):
        name = f"{CONTRACTS}/{path.name}"
        text = git("show", f"{before}:{name}")
        if text is None:  # a new contract
            continue
        old, new = yaml.safe_load(text), yaml.safe_load(path.read_text(encoding="utf-8"))
        if new != old and version(new) <= version(old):
            wrong += 1
            print(
                f"{name}: changed since {before[:9]}, and its version went from {old.get('version')} to"
                f" {new.get('version')}: give it a higher one",
                file=sys.stderr,
            )
    return int(wrong > 0)


def not_on_main() -> int:
    """CI checks out main and commits nothing, and so does `make lint` there: only staged changes are refused."""
    on_main = git("symbolic-ref", "--quiet", "--short", "HEAD") == "main"
    if "GITHUB_ACTIONS" in os.environ or not on_main or git("diff", "--cached", "--quiet") is not None:
        return 0
    print("This commit is on main. Move it to a branch: git switch -c <type>/<topic>", file=sys.stderr)
    return 1


CHECKS = {"contract-versions": contract_versions, "not-on-main": not_on_main}

if __name__ == "__main__":
    sys.exit(CHECKS[sys.argv[1]]())
