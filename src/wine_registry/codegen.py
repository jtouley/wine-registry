"""Contracts to dbt: the base models, the column types dbt enforces, and a test of every quality rule.

    wine-registry codegen --write     after editing a contract
    wine-registry codegen             fails when a generated file is out of date, as `validate` does

covenant writes them, as covenant.yaml says: dbt/models/base/, dbt/models/marts/*.yml and dbt/macros/covenant/.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path

from covenant.contracts import Tables, load_tables
from covenant.generate import generate, raw_sql, sync
from covenant.project import Project

from .settings import ROOT


def project() -> Project:
    """What covenant.yaml says."""
    return Project.load(ROOT)


def tables() -> Tables:
    """Every contract as covenant reads it. Raises ValueError naming what is wrong with one."""
    return load_tables(project())


def kept_rows(staged: Mapping[str, Path]) -> Iterator[tuple[str, str]]:
    """For each raw table, the query of its base model over its staged file: the rows a build keeps."""
    known = tables()
    for name, path in staged.items():
        call = f"{{{{ staged('{name}') }}}}"
        sql = raw_sql(known[name])
        if sql.count(call) != 1:
            raise ValueError(f"the base model of {name} does not read {call} exactly once")
        literal = str(path).replace("'", "''")
        yield name, sql.replace(call, f"read_parquet('{literal}')")


def _sync(write: bool) -> list[str]:
    here = project()
    known = load_tables(here)
    return sync(here, known, generate(here, known), write)


def drift() -> list[str]:
    """Generated files that are missing, out of date or left over."""
    return _sync(write=False)


def write() -> int:
    """Write every generated file and remove the left-over ones; returns how many changed."""
    return len(_sync(write=True))


def left_by_the_old_generator(root: Path = ROOT) -> list[str]:
    """Files of the generator that covenant replaced. A branch from before then brings them in when it is merged, and dbt
    would ask every rule twice, once as it was."""
    old = [*root.glob("dbt/models/**/_contracts.yml"), *root.glob("dbt/tests/contracts/**/*.sql")]
    return sorted(path.relative_to(root).as_posix() for path in old)
