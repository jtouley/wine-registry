"""All that this repository uses of the health-data-registry package. No other module imports it.

The package is pinned to one version, because some of what is used here is not its public interface.
tests/test_upstream.py names each such part, so a version that moves or changes one says so at once.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import math
import multiprocessing
import os
import re
import resource
import threading
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from multiprocessing import forkserver
from multiprocessing.connection import Connection
from pathlib import Path
from types import ModuleType
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from health_data_registry import isolation
from health_data_registry.isolation import Isolation, IsolationRefused, Job, Source
from health_data_registry.sql_guard import (
    _DUCKDB_FUNCTIONS,
    DEFAULT_THREADS,
    SqlRefused,
    guard_sql,
    run_guarded,
)
from health_data_registry.store import Manifest, snapshot_dir

from . import contracts, settings

# What the package says of these is about its own server and its own data.
_WORDS = {
    "busy": "Other queries are still running. Try again in a moment.",
    "too_slow": "The query took too long and was stopped. Narrow it with WHERE, group it, or ask for fewer rows.",
    "too_much_memory": "The query needed more memory than it may use and was stopped. Ask for fewer columns or rows.",
    "engine_failed": "The query stopped before it had an answer. It may have needed too much memory: if it stops again, ask for less.",
}
# The guard has the same code for what it refuses, such as string_agg, and says there what to write instead.
_TOO_LARGE = (
    "The answer is too large to give back. Narrow it down: fewer columns, fewer rows, or a count by group."
)
_COULD_NOT_RUN = "The query could not run on these tables. Check what it computes; if a simple query fails too, rebuild the tables."
_INSIDE_A_LIST = (
    "To look inside a list, write list_contains(grapes, 'Gamay') or 'Gamay' IN grapes, once for each value, "
    "joined with OR or AND."
)
# Ways to ask about a list. ANY and ALL over a subquery are something else, and allowed.
_OF_LISTS = re.compile(
    r"\b(any|all)\s*\((?!\s*(?:select|with)\b)|\b(unnest|flatten|(?:list|array)_\w+)\s*\(|(&&)", re.IGNORECASE
)
_starting = threading.RLock()
# How a lack of memory shows when it is a thread that can't have any: Python's words, and the exit code of glibc.
_NO_THREAD = "can't start new thread"
_NO_MEMORY_FOR_A_THREAD = 127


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
    list, and two tables together only when `joins` names the pair. The check and the query share a process of their
    own, which has no keys, opens only the files the query reads, and is ended at the limits of config/sql.yaml. The
    answer is whole, or QueryRefused; `most` is a LIMIT on its rows.
    """
    limits = settings.config("sql")
    if len(sql) > limits["characters"]:
        raise QueryRefused("too_long", f"A query may have {limits['characters']:,} characters. Split it up.")
    pairs = frozenset(map(frozenset, joins))
    job = _Typed(
        tuple(Source("parquet", name, str(path.resolve())) for name, path in tables.items()),
        sql=sql,
        limit=most,
        timeout_s=limits["seconds"],
        memory_limit=f"{limits['memory_mb']}MB",
        columns={name: _columns(name, path) for name, path in tables.items()},
        joins=pairs,
        most_bytes=limits["answer_kb"] * 1024,
    )
    with _starting:
        processes, places = _processes(limits["process_mb"], limits["at_once"])
    if not places.acquire(timeout=limits["seconds"]):
        raise QueryRefused("busy", _WORDS["busy"])
    try:
        return processes.run(job, timeout_s=limits["seconds"])
    except IsolationRefused as e:
        raise QueryRefused(e.code, _in_our_words(e, sql, pairs)) from e
    finally:
        places.release()


def _columns(name: str, path: Path) -> frozenset[str]:
    try:
        return frozenset(pq.read_schema(path).names)
    except (OSError, pa.ArrowException) as e:
        raise QueryRefused("unreadable", f"The table {name} can't be read. Rebuild the tables.") from e


def _in_our_words(refused: IsolationRefused, sql: str, joins: Collection[frozenset[str]]) -> str:
    """The package names a function as it rewrote it, and speaks of contracts and a server that are its own."""
    if refused.code == "forbidden_function":
        for found in _OF_LISTS.finditer(sql):
            typed = found[1] or found[2] or found[3]
            if typed.casefold() not in _DUCKDB_FUNCTIONS:
                return f"{typed} is not allowed here. {_INSIDE_A_LIST}"
    if refused.code == "undeclared_join":
        together = "; ".join(sorted(" with ".join(sorted(pair)) for pair in joins)) or "none"
        which = refused.message.partition(":")[0]
        return f"{which} in one query. Ask for each in a query of its own. What may be combined: {together}."
    return _WORDS.get(refused.code, refused.message)


# --- the process of a query -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Typed(Job):
    """A query as it was typed, with what is needed to check it in the process that runs it."""

    columns: Mapping[str, frozenset[str]] = field(default_factory=dict)
    joins: frozenset[frozenset[str]] = frozenset()
    most_bytes: int = 0


@cache
def _processes(memory_mb: int, at_once: int) -> tuple[_Processes, threading.BoundedSemaphore]:
    """What starts a process for each query, and the places for them."""
    processes = _Processes(memory_mb=memory_mb, method="forkserver")
    # The first start takes seconds, so it comes before anybody waits for a place.
    with contextlib.suppress(IsolationRefused):
        processes.run(_Typed((), sql="SELECT 1", most_bytes=1024))
    return processes, threading.BoundedSemaphore(at_once)


class _Processes(Isolation):
    """The package's processes, which it ends at their limits. What runs in one is `_answer`: the package itself
    checks a query before that, in the server, where a query made to be slow to check would hold up everything."""

    def context(self) -> Any:
        context = multiprocessing.get_context("forkserver")
        # A process imports the main script of this one, and for the server that takes seconds: done once, for all.
        # No module may open a DuckDB when it is imported: that takes most of the memory each of them may reserve.
        context.set_forkserver_preload([__name__, "__main__"])
        return context

    def _start(self, job: Job) -> tuple[Any, Any, Any]:
        reader, writer = self.context().Pipe(duplex=False)
        process = self.context().Process(
            target=_answer, args=(job, writer, self.memory_mb * isolation.MIB), daemon=True, name="query"
        )
        try:
            with _starting:
                _start_without_keys()
            process.start()
        except Exception as e:
            reader.close()
            raise IsolationRefused("engine_failed", "") from e
        finally:
            writer.close()  # only the process writes: once it is gone, the reader sees the end
        return reader, writer, process

    @staticmethod
    def _why(code: int | None, killed: bool, forced: bool = False) -> tuple[str, str]:
        if code == _NO_MEMORY_FOR_A_THREAD and not killed:
            return "too_much_memory", ""
        return Isolation._why(code, killed, forced)


def _start_without_keys() -> None:
    """Start the process that starts the others, unless it runs, in an environment that never held a key.

    It takes over the environment of this process, so the rest is hidden for that moment. That is done below
    os.environ: another thread still reads its keys there.
    """
    pid = forkserver._forkserver._forkserver_pid  # type: ignore[attr-defined]
    if pid is not None and not os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
        return
    hidden = {name: value for name, value in os.environ.items() if name not in isolation.CHILD_ENV}
    try:
        for name in hidden:
            os.unsetenv(name)
        forkserver.ensure_running()
    finally:
        for name, value in hidden.items():
            os.putenv(name, value)


def _answer(job: _Typed, reply: Connection, memory_bytes: int) -> None:
    """The whole life of a query's process: its limits, the check, the query, one reply."""
    isolation.quiet_output()
    isolation.limit_arenas()
    isolation.limit_child(memory_bytes)
    # The server ends this process in time. If the server itself is ended first, this does it.
    cpu = math.ceil(job.timeout_s) * DEFAULT_THREADS + 2
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    try:
        answer = isolation.encode(_checked_and_run(job))
    except Exception as e:
        answer = isolation.encode(("refused", *_why_not(e)))
    if len(answer) > job.most_bytes:
        answer = isolation.encode(("refused", "too_large", _TOO_LARGE))
    reply.send_bytes(answer)


def _checked_and_run(job: _Typed) -> tuple[str, Any, Any]:
    guarded = guard_sql(job.sql, allowed_tables=job.columns, declared_joins=job.joins, max_rows=job.limit)
    read = [source for source in job.sources if source.dataset_id.casefold() in guarded.tables]
    # The package's `execute` does the same, and gives every error it does not know one code and no name.
    with contextlib.closing(isolation.build_connection(read, job.memory_limit)) as con:
        answer = run_guarded(con, guarded, timeout_s=job.timeout_s)
    return "ok", answer.columns, [list(row) for row in answer.rows]


def _why_not(error: Exception) -> tuple[str, str]:
    """A code and words for what stopped a query. Never the database's own text, which can quote a value.

    A process that is out of memory fails wherever it happens to ask for more: in the check, which takes that for a
    query it can't read, or at the start of a thread. So what lies behind an error is looked at first.
    """
    behind: BaseException | None = error
    while behind:
        if isinstance(behind, MemoryError | duckdb.OutOfMemoryException) or str(behind) == _NO_THREAD:
            return "too_much_memory", ""
        behind = behind.__cause__ or behind.__context__
    if isinstance(error, SqlRefused):
        return error.code, error.message
    return "query_failed", _COULD_NOT_RUN


# --- the models of the outside sources ------------------------------------------------------------------------------


def dbt_files(titles: Mapping[str, str]) -> dict[str, str]:
    """What the package's generator writes for contracts/outside, given the title of each contract's source: the typed
    staging of its raw records with a test for each rule, by path in dbt/."""
    # Only here: the generator brings dbt with it, which takes a second, and a question should not wait for that.
    from health_data_registry import registry, transform_gen

    datasets = {contract: _dataset(registry, contract, title) for contract, title in titles.items()}
    # In a folder with nothing else in it: in ours the generator would take the products and tables for some of its own.
    made = transform_gen.generate(registry.Registry(datasets=datasets, root=settings.CONTRACTS / "outside"))
    folders = {
        "transform/models/staging": "models/base/outside",
        "transform/models/intermediate": "models/base/outside",
        "transform/tests": "tests/contracts/outside",
    }
    return {
        f"{folders[path.parent.as_posix()]}/{path.name}": text.replace("`make contracts`", "`make codegen`")
        for path, text in made.items()
        if path.parent.as_posix() in folders
    }


def _dataset(registry: ModuleType, contract: str, title: str) -> Any:
    """A contract as the generator takes it. The package's own catalog says much more of a source, most of it about
    diseases and places; catalog/ here holds what a wine source has, so the rest is filled in as "none"."""
    path = f"contracts/outside/{contract}.odcs.yaml"
    parsed = registry.parse_contract(
        registry.load_yaml((settings.ROOT / path).read_text(encoding="utf-8")), expected_id=contract
    )
    entry = registry.CatalogEntry.model_construct(
        id=contract,
        title=title,
        contract=path,
        hosting="private",
        # "It may be stored", which decides whether a source gets models. Nothing is ever passed on from here.
        licence=registry.Licence.model_construct(redistribution=True),
        source=registry.Source.model_construct(type="https_file", extensions=[]),
        conditions=registry.Conditions(),
        geography=[],
        models=None,
        private_store=None,
    )
    none = registry.SemanticModel.model_construct(
        dataset=contract,
        version=parsed.version,
        dimensions=[],
        measures=[],
        metrics=[],
        entities=[],
        series=[],
    )
    return registry.Dataset(
        entry=entry, contract=parsed, semantic=none, contract_sha256="", root=settings.ROOT, matching=None
    )


def keep_records(
    lake: Path, contract: str, records: Path, *, files: Sequence[str], pin: str, when: datetime
) -> None:
    """Put raw records where the package's dbt plugin reads them: `lake` is a folder of a build, not the owner's lake."""
    snapshot = f"{when:%Y%m%dT%H%M%SZ}-{pin}"
    kept = lake / "raw_records" / contract / f"{snapshot}.ndjson"
    kept.parent.mkdir(parents=True)
    with duckdb.connect() as con:
        read, to = (contracts.literal(str(path)) for path in (records, kept))
        con.execute(f"COPY (FROM read_parquet({read})) TO {to} (FORMAT json)")
    manifest = Manifest(
        dataset=contract,
        snapshot_id=snapshot,
        contract_version="",
        semantic_version="",
        catalog_status="",
        retrieved_at=when.isoformat(),
        source_urls=[],
        raw_sha256=list(files),
        row_count=pq.read_metadata(records).num_rows,
        licence="",
        redistribution=False,
        partial=False,
    )
    folder = snapshot_dir(lake, contract, snapshot)
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(dataclasses.asdict(manifest)), encoding="utf-8")
    (lake / "datasets" / contract / "LATEST").write_text(snapshot, encoding="utf-8")


def products() -> list[Any]:
    """The data products in contracts/products: each with its id, its inputs and its outputs."""
    from health_data_registry import product

    return [*product.load_products(settings.ROOT).values()]


def build_env(lake: Path) -> dict[str, str]:
    """For a dbt run over those records: where they are, and that a failed check of a source is said and stops nothing."""
    return {"HDR_LAKE": str(lake), "HDR_CHECKS_QUALIFY": "1"}
