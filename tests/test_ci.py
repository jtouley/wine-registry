"""CI: a docs-only pull request runs no tests. The steps tried here are the ones written in ci.yml."""

from __future__ import annotations

import contextlib
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from wine_registry import settings

JOBS = yaml.safe_load((settings.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
SCRIPT = (settings.ROOT / "scripts/docs_only.py").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["CLAUDE.md"], True),
        (["AGENTS.md", "CLAUDE.md", ".github/pull_request_template.md"], True),
        (["evals/taste/README.md"], False),
        (["evals/shops/README.md"], False),
        (["docs/DATA_SOURCES.md"], False),
        (["README.md"], False),
        (["space/README.md"], False),
        (["config/label_prompt.md"], False),
        (["docs/NEW.md"], False),
        (["CLAUDE.md", "src/wine_registry/cli.py"], False),
        (["CLAUDE.md\nsrc/wine_registry/cli.py"], False),
        (['"; echo true; ".md'], False),
        ([], False),
    ],
)
def test_docs_only_means_nothing_but_listed_docs(script, paths, expected):
    listed = "".join(f"{path}\0" for path in paths).encode()
    assert script("docs_only").docs_only(listed) is expected


def test_a_list_that_was_cut_short_counts_as_code(script):
    assert not script("docs_only").docs_only(b"CLAUDE.md\0docs/CLI.md")


def test_a_test_that_opens_a_listed_doc_fails(request, untested_guard):
    assert "docs_only_unread" in request.fixturenames  # every test has the guard
    guard = untested_guard()
    next(guard)
    # The open is seen whether the doc is there or not: a docs-only pull request may remove it, so no test may need it.
    with contextlib.suppress(FileNotFoundError):
        (settings.ROOT / "CLAUDE.md").read_bytes()
    with pytest.raises(AssertionError, match="a test reads .*CLAUDE.md"):
        next(guard)


def run(command: str, folder: Path, **variables: str) -> subprocess.CompletedProcess[str]:
    """As a step's shell does, with git reading no settings of this computer."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")} | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@example.org",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@example.org",
    }
    return subprocess.run(
        ["bash", "-ec", command], cwd=folder, env=env | variables, capture_output=True, text=True
    )


def said(folder: Path, change: str, base_script: str | None = SCRIPT, head: str | None = None) -> str:
    """What `scope` says of a pull request that makes `change`, in a repository of the merge commit CI checks out."""
    repo, temp, output = folder / "repo", folder / "temp", folder / "output"
    for path in ("CLAUDE.md", "docs/CLI.md", "evals/taste/README.md", "src/a.py"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(f"{path}\n" * 20)
    if base_script:
        (repo / "scripts").mkdir()
        (repo / "scripts/docs_only.py").write_text(base_script)
    temp.mkdir()
    made = run(
        f"""git init -qb main && git add -A && git commit -qm base && git checkout -qb change
        {change}
        git add -A && git commit -qm change && git checkout -q main && git merge -q --no-ff change -m merge
        git rev-parse change""",
        repo,
    )
    assert made.returncode == 0, made.stderr
    [step] = [step for step in JOBS["scope"]["steps"] if step.get("id") == "changed"]
    done = run(
        step["run"],
        repo,
        HEAD_SHA=head or made.stdout.strip(),
        RUNNER_TEMP=str(temp),
        GITHUB_OUTPUT=str(output),
    )
    assert done.returncode == 0, done.stderr
    return output.read_text().strip().removeprefix("docs_only=")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("echo more >> CLAUDE.md", "true"),
        ("rm docs/CLI.md", "true"),
        ("echo more >> evals/taste/README.md", "false"),
        ("echo more >> CLAUDE.md; echo more >> src/a.py", "false"),
        ("rm src/a.py", "false"),
        # Renamed: the old name counts too.
        ("git mv -f src/a.py docs/CLI.md", "false"),
        ("git mv evals/taste/README.md docs/ONLINE.md", "false"),
        ("git mv CLAUDE.md notes.py", "false"),
    ],
)
def test_the_step_judges_every_name_a_pull_request_touches(tmp_path, change, expected):
    assert said(tmp_path, change) == expected


def test_a_pull_request_is_judged_by_the_script_on_main(tmp_path):
    assert said(tmp_path, "echo 'print(\"true\")' > scripts/docs_only.py") == "false"


def test_without_the_script_on_main_everything_is_code(tmp_path):
    assert said(tmp_path, "echo more >> CLAUDE.md", base_script=None) == "false"


def test_a_checkout_that_is_not_the_merge_of_this_head_counts_as_code(tmp_path):
    assert said(tmp_path, "echo more >> CLAUDE.md", head="0" * 40) == "false"


@pytest.mark.parametrize(
    ("scope", "docs_only", "lint", "test", "passes"),
    [
        ("success", "false", "success", "success", True),
        ("success", "", "success", "success", True),  # a push to main
        ("success", "true", "success", "skipped", True),
        ("success", "false", "success", "skipped", False),
        ("success", "", "success", "skipped", False),
        ("failure", "true", "success", "skipped", False),
        ("cancelled", "true", "success", "skipped", False),
        ("skipped", "true", "success", "skipped", False),
        ("failure", "", "success", "success", False),
        ("success", "true", "failure", "skipped", False),
        ("success", "true", "cancelled", "skipped", False),
        ("success", "true", "skipped", "skipped", False),
        ("success", "false", "success", "failure", False),
        ("success", "true", "success", "failure", False),
        ("success", "true", "success", "cancelled", False),
    ],
)
def test_ci_result_passes_over_a_skipped_test_only_for_docs(tmp_path, scope, docs_only, lint, test, passes):
    [step] = JOBS["result"]["steps"]
    done = run(step["run"], tmp_path, SCOPE=scope, DOCS_ONLY=docs_only, LINT=lint, TEST=test)
    assert (done.returncode == 0) is passes


def test_the_jobs_are_wired_to_those_steps():
    assert set(JOBS) == {"scope", "lint", "test", "result"}
    assert not {"needs", "if"} & set(JOBS["lint"])
    assert JOBS["test"]["needs"] == "scope"
    assert JOBS["test"]["if"] == "${{ !cancelled() && needs.scope.outputs.docs_only != 'true' }}"
    assert JOBS["scope"]["outputs"] == {"docs_only": "${{ steps.changed.outputs.docs_only }}"}
    assert JOBS["result"]["needs"] == ["scope", "lint", "test"] and JOBS["result"]["if"] == "always()"


def test_each_step_is_told_what_it_is_named_for():
    """The tests above give the steps their variables themselves; these are the ones GitHub gives them."""
    [scope] = [step for step in JOBS["scope"]["steps"] if step.get("id") == "changed"]
    assert scope["if"] == "github.event_name == 'pull_request'"
    assert scope["env"] == {"HEAD_SHA": "${{ github.event.pull_request.head.sha }}"}
    [result] = JOBS["result"]["steps"]
    assert result["env"] == {
        "SCOPE": "${{ needs.scope.result }}",
        "DOCS_ONLY": "${{ needs.scope.outputs.docs_only }}",
        "LINT": "${{ needs.lint.result }}",
        "TEST": "${{ needs.test.result }}",
    }
