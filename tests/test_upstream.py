"""The health-data-registry package, as far as this repository leans on it. The bottles are invented."""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq
import pytest
from health_data_registry import dbt_raw, isolation, product, registry, sql_guard, store, transform_gen

from wine_registry import settings, upstream

LINUX = pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="reads /proc")
# This takes minutes on the one long text, and the database can't be interrupted within one value.
SLOW = "SELECT regexp_matches(word, '[a-f].{900}[a-f].{900}[a-f].{900}[a-f].{900}g') FROM long"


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
        "long": "SELECT string_agg(md5(range::VARCHAR), '') AS word FROM range(200000)",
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
        (sql_guard.run_guarded, {"con", "q", "timeout_s"}),
        (sql_guard.GuardedResult, {"columns", "rows"}),
        (isolation.Isolation, {"memory_mb", "method"}),
        (isolation.Isolation.run, {"job", "timeout_s"}),
        (isolation.Isolation.context, {"self"}),
        (isolation.Isolation._start, {"job"}),
        (isolation.Isolation._why, {"code", "killed", "forced"}),
        (isolation.IsolationRefused, {"code", "message"}),
        (isolation.Job, {"sources", "sql", "limit", "guarded", "timeout_s", "memory_limit"}),
        (isolation.Source, {"kind", "dataset_id", "path"}),
        (isolation.build_connection, {"sources", "memory_limit"}),
        (isolation.encode, {"reply"}),
        (isolation.limit_child, {"memory_bytes"}),
        (isolation.limit_arenas, set()),
        (isolation.quiet_output, set()),
        (transform_gen.generate, {"registry"}),
        (registry.load_yaml, {"stream"}),
        (registry.parse_contract, {"doc", "expected_id"}),
        (registry.Registry, {"datasets", "root"}),
        (registry.Dataset, {"entry", "contract", "semantic", "contract_sha256", "root", "matching"}),
        (store.snapshot_dir, {"lake", "dataset_id", "snapshot_id"}),
        (dbt_raw.Plugin.load, {"source_config"}),
        (product.load_products, {"root"}),
        (product.Product, {"id", "inputs", "outputs"}),
        (product.TopicPort, {"contract_id", "version"}),
    ],
)
def test_the_parts_of_the_package_in_use_are_as_they_were(part, names):
    assert metadata.version("health-data-registry") == "0.1.6"
    assert names <= set(inspect.signature(part).parameters)


def test_the_values_of_the_package_in_use_are_as_they_were():
    assert (sql_guard.DEFAULT_THREADS, isolation.MIB) == (2, 1024 * 1024)
    assert (
        "list_contains" in sql_guard._DUCKDB_FUNCTIONS and "list_has_any" not in sql_guard._DUCKDB_FUNCTIONS
    )
    assert not [name for name in isolation.CHILD_ENV if "KEY" in name or "TOKEN" in name]


def test_a_catalog_entry_of_the_package_has_the_fields_that_are_filled_in_here():
    """They are put in without the checks of its own, which ask for much that a wine source does not have."""
    for model, fields in {
        registry.CatalogEntry: {"title", "contract", "hosting", "licence", "source", "conditions", "models"}
        | {"id", "geography", "private_store"},
        registry.Licence: {"redistribution"},
        registry.Source: {"type", "extensions"},
        registry.SemanticModel: {
            "dataset",
            "version",
            "dimensions",
            "measures",
            "metrics",
            "entities",
            "series",
        },
    }.items():
        assert fields <= set(model.model_fields), model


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
        # A value that is fine for the database and too large for a date in Python.
        ("SELECT to_years(5000000) FROM wines", "query_failed", "Check what it computes"),
        ("SELECT " + "1 + " * 1000 + "1", "too_long", "4,000 characters"),
        # Refused for what they could grow to, not for the size of an answer.
        (
            "WITH RECURSIVE n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n) SELECT i FROM n",
            "too_large",
            "Recursive",
        ),
        ("SELECT string_agg(name, ', ') FROM wines", "too_large", "Return the values as rows instead"),
    ],
)
def test_a_query_that_is_not_allowed_or_not_right_says_why(files, sql, code, said):
    with pytest.raises(upstream.QueryRefused, match=said) as refused:
        upstream.select(sql, files)
    assert refused.value.code == code


@pytest.mark.parametrize(
    ("condition", "typed"),
    [
        ("list_has_any(grapes, ['Gamay'])", "list_has_any"),
        ("list_contains(grapes, 'Gamay') OR ARRAY_HAS_ALL(grapes, ['Merlot'])", "ARRAY_HAS_ALL"),
        ("'Gamay' = ANY(grapes)", "ANY"),
        ("grapes && ['Gamay']", "&&"),
    ],
)
def test_a_refused_way_to_look_inside_a_list_is_named_as_typed_with_one_that_works(files, condition, typed):
    with pytest.raises(upstream.QueryRefused) as refused:
        upstream.select(f"SELECT bottle_id FROM bottles WHERE {condition}", files)
    assert str(refused.value).startswith(
        f"{typed} is not allowed here. To look inside a list, write list_contains"
    )
    for works in ("list_contains(grapes, 'Gamay')", "'Gamay' IN grapes"):
        assert works in str(refused.value)
        assert upstream.select(f"SELECT bottle_id FROM bottles WHERE {works}", files)[1] == [["b1"]]


def test_tables_that_do_not_go_together_are_told_with_those_that_do(files):
    with pytest.raises(upstream.QueryRefused) as refused:
        upstream.select(
            "SELECT name FROM wines, secrets", files, joins=[("wines", "bottles"), ("numbers", "long")]
        )
    assert str(refused.value) == (
        "The tables secrets and wines can't be combined in one query. Ask for each in a query of its own. "
        "What may be combined: bottles with wines; long with numbers."
    )


def test_a_table_is_found_whatever_the_case_of_its_name(files):
    assert upstream.select("SELECT name FROM WINES", {"Wines": files["wines"]})[1] == [["Clos Invented"]]


@pytest.mark.parametrize("damage", [Path.unlink, lambda path: path.write_bytes(b"no table")])
def test_a_missing_or_damaged_table_is_told_without_its_path(files, damage):
    damage(files["wines"])
    with pytest.raises(upstream.QueryRefused) as refused:
        upstream.select("SELECT 1", files)
    assert refused.value.code == "unreadable"
    assert str(refused.value) == "The table wines can't be read. Rebuild the tables."


def test_only_the_files_a_query_reads_are_opened(files, monkeypatch):
    """A table that goes away after its columns were read stops the queries that read it, and no other."""
    headers = {path: pq.read_schema(path) for path in files.values()}
    monkeypatch.setattr(upstream.pq, "read_schema", headers.__getitem__)
    files["wines"].unlink()
    assert upstream.select("SELECT count(*) FROM bottles", files)[1] == [[2]]
    with pytest.raises(upstream.QueryRefused, match="rebuild the tables") as refused:
        upstream.select("SELECT name FROM wines", files)
    assert str(files["wines"]) not in str(refused.value)


def test_nothing_that_was_typed_is_checked_or_run_in_this_process(files, monkeypatch):
    """What is replaced here is only replaced here."""

    def fail(*args: Any, **more: Any) -> None:
        raise AssertionError("not in the server")

    for owner, name in ((upstream, "guard_sql"), (isolation, "build_connection"), (upstream, "run_guarded")):
        monkeypatch.setattr(owner, name, fail)
    assert upstream.select("SELECT count(*) FROM bottles", files)[1] == [[2]]


def _chained() -> str:
    """Each part reads the one before it twice, so the check takes twice as long with each."""
    parts = [f"p{n} AS (SELECT a.n FROM p{n - 1} a JOIN p{n - 1} b USING (n))" for n in range(1, 22)]
    return f"WITH p0 AS (SELECT n FROM numbers), {', '.join(parts)} SELECT count(*) FROM p21"


@pytest.mark.parametrize(
    "sql", [_chained(), "SELECT " + "(" * 3900, SLOW], ids=["chained", "brackets", "slow"]
)
def test_a_query_that_is_slow_to_check_or_to_run_is_stopped_and_costs_the_server_nothing(files, limits, sql):
    upstream.select("SELECT 1", files)  # the first start is not what is measured
    limits(seconds=1)
    tracemalloc.start()
    began, worked = time.monotonic(), time.process_time()
    try:
        with pytest.raises(upstream.QueryRefused, match="too long") as refused:
            upstream.select(sql, files)
        took, work, memory = (
            time.monotonic() - began,
            time.process_time() - worked,
            tracemalloc.get_traced_memory()[1],
        )
    finally:
        tracemalloc.stop()
    assert refused.value.code == "too_slow"
    assert 0.9 < took < 4
    assert work < 0.5
    assert memory < 5_000_000


@pytest.mark.parametrize(
    ("rows", "changed"),
    [
        (500, {"memory_mb": 64}),  # more than the database may hold, and far less than the process
        # The other way round. How much is taken before the query runs differs between computers, so the memory ends
        # in the check, in opening the database, at the start of a thread, or in the query.
        *(
            pytest.param(1200, {"memory_mb": 16_000, "process_mb": mb}, marks=LINUX)
            for mb in (600, 700, 800, 900, 1000, 1200)
        ),
    ],
    ids=["database", *(f"process-{mb}" for mb in (600, 700, 800, 900, 1000, 1200))],
)
def test_a_query_that_needs_too_much_memory_is_stopped(files, limits, rows, changed):
    limits(**{"seconds": 60, **changed})
    with pytest.raises(upstream.QueryRefused, match="more memory") as refused:
        upstream.select(
            f"SELECT count(DISTINCT a.word || b.word) FROM numbers a, numbers b WHERE b.n < {rows}", files
        )
    assert refused.value.code == "too_much_memory"


@pytest.mark.parametrize(
    ("error", "behind", "code"),
    [
        (MemoryError(), None, "too_much_memory"),
        (duckdb.OutOfMemoryException("could not allocate"), None, "too_much_memory"),
        (RuntimeError("can't start new thread"), None, "too_much_memory"),
        # The check takes whatever goes wrong in it for a query it can't read.
        (
            sql_guard.SqlRefused("parse_error", "not SQL"),
            duckdb.OutOfMemoryException("full"),
            "too_much_memory",
        ),
        (sql_guard.SqlRefused("parse_error", "not SQL"), duckdb.ParserException("near x"), "parse_error"),
        (RuntimeError("another reason"), None, "query_failed"),
    ],
)
def test_a_lack_of_memory_is_told_as_that_wherever_it_shows(error, behind, code):
    error.__cause__ = behind
    assert upstream._why_not(error)[0] == code


def test_a_process_that_ended_without_a_word_is_told_as_what_ended_it():
    """glibc ends a program with 127 when a new thread can't have its memory. A crash can have the same cause or another."""
    why = upstream._Processes._why
    assert [why(code, killed=False)[0] for code in (127, -6, -11, 1)] == [
        "too_much_memory",
        "too_much_memory",
        "engine_failed",
        "engine_failed",
    ]
    assert why(127, killed=True)[0] == "too_slow"
    assert "memory" in upstream._WORDS["engine_failed"]


def test_an_answer_that_is_too_large_is_refused_and_not_cut(files, limits):
    limits(answer_kb=8)
    assert len(upstream.select("SELECT word FROM numbers", files, most=100)[1]) == 100
    with pytest.raises(upstream.QueryRefused, match="Narrow it down") as refused:
        upstream.select("SELECT word FROM numbers", files, most=300)
    assert refused.value.code == "too_large"


def test_a_query_waits_for_its_place_and_not_for_ever(files, limits):
    limits(at_once=2, seconds=0.5)
    places = upstream._processes(settings.config("sql")["process_mb"], 2)[1]
    with places:
        for _ in range(3):  # each gives its place back
            with pytest.raises(upstream.QueryRefused, match="SELECT"):
                upstream.select("DROP TABLE bottles", files)
        with places, pytest.raises(upstream.QueryRefused, match="Other queries are still running") as refused:
            upstream.select("SELECT 1", files)
    assert refused.value.code == "busy"


START = """
import importlib, pkgutil
import wine_registry

for module in pkgutil.walk_packages(wine_registry.__path__, "wine_registry."):
    importlib.import_module(module.name)

if __name__ == "__main__":
    from wine_registry import settings, upstream

    limits = {**settings.config("sql"), "seconds": 60}
    settings.config = lambda name: limits
    print(upstream.select("SELECT 1", {})[1])
"""


def test_whatever_program_of_ours_asks_nothing_it_imports_takes_the_memory_of_a_query(tmp_path):
    """Each process that runs a query starts with what the main script imported. A DuckDB opened there leaves too little."""
    (tmp_path / "start.py").write_text(START)
    ran = subprocess.run([sys.executable, "start.py"], cwd=tmp_path, capture_output=True, text=True)
    assert ran.stdout == "[[1]]\n", ran.stderr


SERVER = """
import os, signal, sys
from multiprocessing import forkserver
from pathlib import Path

with open("read.log", "a") as log:
    log.write("once ")

from wine_registry import settings, upstream

if __name__ == "__main__":
    limits = {**settings.config("sql"), "seconds": 1}
    upstream.settings.config = lambda name: limits
    upstream.select("SELECT 1", {})
    starter = forkserver._forkserver._forkserver_pid
    os.kill(starter, signal.SIGKILL)
    os.waitid(os.P_PID, starter, os.WEXITED | os.WNOWAIT)
    for _ in range(3):
        upstream.select("SELECT 1", {})
    print(os.environ["HF_TOKEN"], os.popen("echo $HF_TOKEN").read(), end="", flush=True)
    upstream.select(sys.argv[1], {"long": Path("long.parquet")})
"""


@LINUX
def test_the_processes_of_a_server_have_no_key_and_end_without_it(files, tmp_path):
    (tmp_path / "server.py").write_text(SERVER)
    key = "an-invented-key"
    with subprocess.Popen(
        [sys.executable, "server.py", SLOW],
        cwd=tmp_path,
        env={**os.environ, "HF_TOKEN": key},
        stdout=subprocess.PIPE,
        text=True,
    ) as server:
        try:
            assert server.stdout is not None
            assert server.stdout.readline().split() == [key, key], "the server keeps its own"
            until = time.monotonic() + 10
            while not (queries := [q for helper in _children(server.pid) for q in _children(helper)]):
                assert time.monotonic() < until, "the query has no process of its own"
                time.sleep(0.01)
            for pid in (*_children(server.pid), *queries):
                assert key.encode() not in Path(f"/proc/{pid}/environ").read_bytes()
        finally:
            server.kill()
    # The server's script was read by the server and by what starts the processes, of which there were two.
    assert (tmp_path / "read.log").read_text().split() == ["once"] * 3
    (query,) = queries
    assert _runs(query), "nobody is left to end it"
    until = time.monotonic() + 25
    while _runs(query) and time.monotonic() < until:
        time.sleep(0.1)
    assert not _runs(query)


def _children(pid: int) -> list[int]:
    every = (int(folder.name) for folder in Path("/proc").glob("[0-9]*"))
    return [one for one in every if (now := _now(one)) and now[1] == str(pid) and now[0] != "Z"]


def _runs(pid: int) -> bool:
    now = _now(pid)
    return bool(now) and now[0] != "Z"


def _now(pid: int) -> list[str]:
    """What the system says of a process: its state (Z: ended), what started it, and more. Nothing if it is gone."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except OSError:
        return []
