"""All that this repository uses of the health-data-registry package. No other module imports it.

The package is pinned to one version, because some of what is used here is not its public interface.
tests/test_upstream.py names each such part, so a version that moves or changes one says so at once.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

import duckdb
import pyarrow.parquet as pq
from health_data_registry.isolation import FAILED_NEXT, PRELOAD, Isolation, IsolationRefused, Job, Source
from health_data_registry.sql_guard import SqlRefused, guard_sql
from health_data_registry.store import Manifest, snapshot_dir

from . import contracts, settings

_TOO_LONG = "The query took too long and was stopped. Narrow it with WHERE, group it, or ask for fewer rows."
# What the package says of these is about its own server and its own data.
_WORDS = {
    "busy": "An earlier query is still being stopped. Try again in a minute.",
    "timeout": _TOO_LONG,  # the database stopped by itself
    "too_slow": _TOO_LONG,  # its process was ended
    "too_much_memory": "The query needed more memory than it may use and was stopped. Ask for fewer columns or rows.",
    "engine_failed": "The query stopped before it had an answer. Try again; if that fails too, rebuild the tables.",
}


# --- a query somebody typed -----------------------------------------------------------------------------------------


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


# --- the models of the outside sources ------------------------------------------------------------------------------


def dbt_files(titles: Mapping[str, str]) -> dict[str, str]:
    """What the package's generator writes for contracts/outside, given the title of each contract's source: the typed
    staging of its raw records with a test for each rule, by path in dbt/."""
    # Only here: the generator brings dbt with it, which takes a second, and a question should not wait for that.
    from health_data_registry import registry, transform_gen

    datasets = {contract: _dataset(registry, contract, title) for contract, title in titles.items()}
    made = transform_gen.generate(registry.Registry(datasets=datasets, root=settings.ROOT))
    folders = {
        "transform/models/staging": "models/outside/generated",
        "transform/models/intermediate": "models/outside/generated",
        "transform/tests": "tests/outside",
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


def build_env(lake: Path) -> dict[str, str]:
    """For a dbt run over those records: where they are, and that a failed check of a source is said and stops nothing."""
    return {"HDR_LAKE": str(lake), "HDR_CHECKS_QUALIFY": "1"}
