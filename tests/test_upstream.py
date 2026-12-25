"""The health-data-registry package, as far as this repository leans on it. The bottles are invented."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq
import pytest
from health_data_registry import isolation, sql_guard

from wine_registry import settings, upstream


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    """Two bottles, a wine of theirs, and a table that is not joined to either."""
    made = {
        "bottles": """SELECT * FROM (VALUES
            ('b1', 'w1', 2020, DATE '2026-05-01', 12.5, ['Gamay']),
            ('b2', 'w2', NULL, NULL, NULL, ['Merlot', 'Malbec'])
            ) AS t(bottle_id, wine_id, vintage, acquired_on, price, grapes)""",
        "wines": "SELECT 'w1' AS wine_id, 'Clos Invented' AS name",
        "secrets": "SELECT 'w1' AS wine_id",
        "numbers": "SELECT range AS n, md5(range::VARCHAR) AS word FROM range(4000)",
    }
    for name, sql in made.items():
        duckdb.execute(f"COPY ({sql}) TO '{tmp_path / name}.parquet' (FORMAT parquet)")
    return {name: tmp_path / f"{name}.parquet" for name in made}


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Other limits than those of config/sql.yaml, for this test."""

    def set_to(**changed: Any) -> None:
        with_these = {**settings.config("sql"), **changed}
        monkeypatch.setattr(upstream.settings, "config", lambda name: with_these)

    return set_to


@pytest.mark.parametrize(
    ("part", "names"),
    [
        (sql_guard.guard_sql, {"sql", "allowed_tables", "declared_joins", "max_rows"}),
        (sql_guard.GuardedQuery, {"tables"}),
        (sql_guard.SqlRefused, {"code", "message"}),
        (isolation.Isolation, {"memory_mb"}),
        (isolation.Isolation.run, {"job"}),
        (isolation.Isolation.measure, {"self"}),
        (isolation.Isolation.context, {"self"}),
        (isolation.IsolationRefused, {"code", "message"}),
        (isolation.Job, {"sources", "guarded", "timeout_s", "memory_limit"}),
        (isolation.Source, {"kind", "dataset_id", "path"}),
    ],
)
def test_the_parts_of_the_package_in_use_are_as_they_were(part, names):
    assert metadata.version("health-data-registry") == "0.1.6"
    assert names <= set(inspect.signature(part).parameters)


def test_the_process_of_a_query_gets_no_key():
    """`CHILD_ENV` is all that it keeps of the environment."""
    assert not [name for name in isolation.CHILD_ENV if "KEY" in name or "TOKEN" in name]


def test_a_query_gives_its_columns_and_rows_as_they_are_typed(files):
    columns, rows = upstream.select(
        "SELECT name, vintage, acquired_on, price, grapes FROM bottles LEFT JOIN wines USING (wine_id) ORDER BY bottle_id",
        files,
        joins=[("wines", "bottles")],
    )
    assert columns == ["name", "vintage", "acquired_on", "price", "grapes"]
    assert [str(value) for value in rows[0]] == ["Clos Invented", "2020", "2026-05-01", "12.5", "['Gamay']"]
    assert rows[1] == [None, None, None, None, ["Merlot", "Malbec"]]
    assert len(upstream.select("SELECT * FROM bottles", files, most=1)[1]) == 1


@pytest.mark.parametrize(
    ("sql", "code", "said"),
    [
        ("DROP TABLE bottles", "not_select", "SELECT"),
        ("SELECT 1; SELECT 2", "multiple_statements", "one SELECT"),
        ("SELECT * FROM cellars", "unknown_table", "cellars"),
        ("SELECT bottle FROM bottles", "unknown_column", "bottle_id"),
        ("SELECT * FROM read_text('/etc/passwd')", "table_function", "file"),
        ("SELECT getenv('HF_TOKEN') FROM bottles", "forbidden_function", "getenv"),
        ("SELECT s.wine_id FROM secrets s JOIN bottles b USING (wine_id)", "undeclared_join", "secrets"),
        ("SELECT CAST(name AS INTEGER) FROM wines", "query_failed", "converted"),
    ],
)
def test_a_query_that_is_not_allowed_or_not_right_says_why(files, sql, code, said):
    with pytest.raises(upstream.QueryRefused, match=said) as refused:
        upstream.select(sql, files)
    assert refused.value.code == code


@pytest.mark.parametrize(
    ("sql", "changed", "code", "said"),
    [
        (
            "SELECT sum((a.n * b.n * c.n) % 7) FROM numbers a, numbers b, numbers c",
            {"seconds": 1},
            "timeout",
            "too long",
        ),
        (
            "SELECT count(DISTINCT a.word || b.word) FROM numbers a, numbers b",
            {"seconds": 60, "memory_mb": 64},
            "too_much_memory",
            "memory",
        ),
    ],
)
def test_a_query_beyond_its_limits_is_stopped(files, limits, sql, changed, code, said):
    limits(**changed)
    with pytest.raises(upstream.QueryRefused, match=said) as refused:
        upstream.select(sql, files)
    assert refused.value.code == code


def test_a_table_that_went_away_is_told_in_the_words_of_this_repository(files, monkeypatch):
    header = pq.read_schema(files["wines"])
    monkeypatch.setattr(upstream.pq, "read_schema", lambda path: header)
    files["wines"].unlink()
    with pytest.raises(upstream.QueryRefused, match="rebuild the tables") as refused:
        upstream.select("SELECT name FROM wines", {"wines": files["wines"]})
    assert refused.value.code == "engine_failed"
