"""Is a pull request docs-only? CI runs no tests for one that is (.github/workflows/ci.yml).

Reads the changed paths on stdin, each ended by a NUL (`git diff --name-only -z --no-renames`), and prints `true` or
`false`. The names come from a pull request: they are only compared, never run or opened.
"""

import sys

# Documentation that no test, build or generator reads. Whole paths: any other file, a new doc too, counts as code.
# A test that opens one fails (tests/conftest.py).
DOCS = frozenset(
    {
        ".github/pull_request_template.md",
        "AGENTS.md",
        "CLAUDE.md",
        "SECURITY.md",
        "docs/ARCHITECTURE.md",
        "docs/CLI.md",
        "docs/ONLINE.md",
        "evals/windows/README.md",
    }
)


def docs_only(listed: bytes) -> bool:
    """Whether every changed path is in DOCS. An empty list, or one cut short, is not."""
    *paths, rest = listed.split(b"\0")
    return bool(paths) and not rest and all(path.decode(errors="replace") in DOCS for path in paths)


if __name__ == "__main__":
    print("true" if docs_only(sys.stdin.buffer.read()) else "false")
