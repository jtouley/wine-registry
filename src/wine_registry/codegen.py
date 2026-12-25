"""Contracts to dbt: the base models, the column types dbt enforces, and a test of every quality rule.

    wine-registry codegen --write     after editing a contract
    wine-registry codegen             fails when a generated file is out of date, as `validate` does

covenant writes them, as covenant.yaml says: dbt/models/base/, dbt/models/marts/*.yml and dbt/macros/covenant/.
"""

from __future__ import annotations

from covenant.contracts import Tables, load_tables
from covenant.generate import generate, sync
from covenant.project import Project

from .settings import ROOT


def tables() -> Tables:
    """Every contract as covenant reads it. Raises ValueError naming what is wrong with one."""
    return load_tables(Project.load(ROOT))


def _sync(write: bool) -> list[str]:
    project = Project.load(ROOT)
    known = load_tables(project)
    return sync(project, known, generate(project, known), write)


def drift() -> list[str]:
    """Generated files that are missing, out of date or left over."""
    return _sync(write=False)


def write() -> int:
    """Write every generated file and remove the left-over ones; returns how many changed."""
    return len(_sync(write=True))
