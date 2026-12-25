"""All that this repository uses of the health-data-registry package. No other module imports it.

The package is pinned to one version, because some of what is used here is not its public interface.
tests/test_upstream.py names each such part, so a version that moves or changes one says so at once.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from health_data_registry.isolation import FAILED_NEXT, PRELOAD, Isolation, IsolationRefused, Job, Source
from health_data_registry.sql_guard import SqlRefused, guard_sql

from . import settings

_TOO_LONG = "The query took too long and was stopped. Narrow it with WHERE, group it, or ask for fewer rows."
# What the package says of these is about its own server and its own data.
_WORDS = {
    "busy": "An earlier query is still being stopped. Try again in a minute.",
    "timeout": _TOO_LONG,  # the database stopped by itself
    "too_slow": _TOO_LONG,  # its process was ended
    "too_much_memory": "The query needed more memory than it may use and was stopped. Ask for fewer columns or rows.",
    "engine_failed": "The query stopped before it had an answer. Try again; if that fails too, rebuild the tables.",
}


class QueryRefused(ValueError):
    """A query that gave no answer. `code` says why to a program, the message to whoever asked."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def select(
    sql: str, tables: Mapping[str, Path], *, joins: Iterable[tuple[str, str]] = (), most: int | None = None
) -> tuple[list[str], list[list[Any]]]:
    """The columns and rows of one SELECT that someone typed, over these Parquet files and nothing else.

    What runs is written anew from the checked query: one SELECT, these tables and their columns, functions from a
    list, and two tables together only when `joins` names the pair. It runs in a process of its own, which has no keys,
    opens only the files the query reads, and is ended at the limits of config/sql.yaml. The answer is whole, or
    QueryRefused; `most` is a LIMIT on its rows.
    """
    columns = {name: frozenset(pq.read_schema(path).names) for name, path in tables.items()}
    limits = settings.config("sql")
    try:
        guarded = guard_sql(
            sql, allowed_tables=columns, declared_joins=frozenset(map(frozenset, joins)), max_rows=most
        )
    except SqlRefused as e:
        raise QueryRefused(e.code, e.message) from e
    read = [
        Source("parquet", name, str(path.resolve()))
        for name, path in tables.items()
        if name in guarded.tables
    ]
    job = Job(
        tuple(read), guarded=guarded, timeout_s=limits["seconds"], memory_limit=f"{limits['memory_mb']}MB"
    )
    try:
        return _processes().run(job)
    except IsolationRefused as e:
        code = "engine_failed" if e.message.endswith(FAILED_NEXT) else e.code
        raise QueryRefused(code, _WORDS.get(code, e.message)) from e


@cache
def _processes() -> Isolation:
    """What starts a process for each query. The first start is slow, so it happens before a query's time counts."""
    isolation = Isolation(memory_mb=settings.config("sql")["process_mb"])
    # A process imports the main script of this one, and for the server that takes seconds: done once, for all.
    isolation.context().set_forkserver_preload([*PRELOAD, "__main__"])
    isolation.measure()
    return isolation
