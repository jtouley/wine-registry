"""The build: stage the lake as Parquet, run dbt over it, export the marts.

    <lake>/.build/staged/*.parquet      what dbt reads
    <lake>/.build/registry.duckdb       where dbt builds and tests
    <lake>/.build/builds/<id>/          one build whose every contract holds (builds.py): the marts readers open, the
                                        queries that the app asks, and what they were built from, with rows and hashes

A model whose files, settings and models are what they were in the last good build is left out with its tests
(covenant.build.unchanged). A new bottle changes about half of them and a new day a few, and somebody waits for either.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import warnings
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any

import duckdb
from covenant.build import questions
from covenant.build.unchanged import Unchanged
from covenant.project import ServedRows

from . import builds, codegen, contracts, ontology, settings
from .enrichment import SnapshotWarning, corpora, embeddings, outside, shops, vivino
from .lake import MANIFEST, Lake, LakeError, fingerprint_of
from .waiting import in_the_background

LOCK_SECONDS = 300.0
DBT_SECONDS = 600.0
QUERIES = "build_queries"
EMBEDDINGS = "mart_wine_embeddings"  # a view of its staged file, which is exported as it is
# Files with some columns of every line of a raw table, for what the latest line of a thing can't say: when it was first
# written. They are files of their own because a model reads a raw table through its latest lines only.
LINES = {"bottle_event_lines": "raw_bottle_events", "tasting_note_lines": "raw_tasting_notes"}
# What a build reads of config/ and runs of this package. A test compares both with what the code really uses.
SETTINGS = ("corpora", "recommendations", "search", "shops", "vivino", "web_facts")
MODULES = (
    *("builds", "codegen", "contracts", "lake", "ontology", "settings", "waiting", "warehouse"),
    *(f"enrichment/{name}" for name in ("__init__", "corpora", "embeddings", "outside", "shops", "vivino")),
)
NO_VECTORS = "new tasting texts have no vector"


class WarehouseError(RuntimeError):
    """The tables could not be built, or are not there yet. The ones exported before are left as they were."""


@dataclass(frozen=True)
class BuildResult:
    as_of: date
    built_at: datetime
    rows: Mapping[str, int]
    sources: Mapping[str, int | None]  # rows each outside source gave, None for one that gave nothing
    warnings: Sequence[str]  # what is in the lake and was left out, and why
    sha256: str
    seconds: float

    def __str__(self) -> str:
        rows = ", ".join(f"{table} {count}" for table, count in self.rows.items())
        used = ", ".join(f"{name} {count}" for name, count in self.sources.items() if count is not None)
        absent = ", ".join(name for name, count in self.sources.items() if count is None)
        lines = [
            f"{len(self.rows)} tables as of {self.as_of} in {self.seconds:.1f} s ({rows})",
            f"outside sources used: {used or 'none'}; absent: {absent or 'none'}",
            *(f"warning: {warning}" for warning in self.warnings),
        ]
        return "\n".join(lines)


def build(lake: Lake, as_of: date | None = None) -> BuildResult:
    """Rebuild every table for `as_of` (today by default), and download the text model when it is needed and missing.

    Raises WarehouseError naming the rules that broke.
    """
    with _lock(lake) as lock:
        return _build(lake, as_of or settings.today(), lock, download=True)


def ensure_fresh(lake: Lake) -> None:
    """Rebuild when a raw file, a definition, the owner's profile or the day has changed since the last build.

    Downloads nothing: whoever asks a question or adds a bottle does not wait for the network.
    """
    as_of = settings.today()
    if _is_fresh(lake, as_of):
        return
    with _lock(lake) as lock:
        # Another process may have built it while this one waited.
        if not _is_fresh(lake, as_of):
            _build(lake, as_of, lock)


def go_back(lake: Lake) -> str:
    """Put the build before this one in use again; returns when it was made. It stays until something changes, and the
    next build goes on from today's lines.

    Raises WarehouseError when there is none that this version can read. Going back twice is where it was.
    """
    with _lock(lake):
        if (build := builds.the_one_before(lake)) is None:
            raise WarehouseError("there is no build before the one in use")
        with closing(duckdb.connect()) as con:
            _add_marts(con, build)
        builds.put_in_use(lake, build.folder, made_now=False)
    return str(build.manifest["built_at"])


def connect(lake: Lake) -> duckdb.DuckDBPyConnection:
    """An in-memory database with one view per mart of the build in use, typed as its contract says.

    Raises WarehouseError when the tables are missing or lack a column. After `ensure_fresh` they do neither.
    """
    con, held = duckdb.connect(), builds.hold(lake)
    try:
        if held is None:
            raise WarehouseError("the tables have not been built yet: run `wine-registry build`")
        build, handle = held
        weakref.finalize(con, os.close, handle)  # no build clears these tables while the connection is there
        _add_marts(con, build)
        add_queries(con, own_queries(lake, make=False))
    except WarehouseError:
        con.close()
        raise
    return con


def _add_marts(con: duckdb.DuckDBPyConnection, build: builds.Build) -> None:
    for name in contracts.names("mart"):
        if not (path := build.table(name)).exists() or not add_view(con, name, path):
            raise WarehouseError(
                "the tables were built by another version of wine-registry: run `wine-registry build` to rebuild them"
            )


def own_queries(lake: Lake, *, make: bool = True) -> dict[str, Path]:
    """The queries that the app asks with, each with the folder it is in.

    They are this code's own, kept apart from the tables: a build here writes them, and where none has, `make` does.
    """
    folder = _query_folder(lake, definitions(lake))
    files = _query_files(folder)
    if make and not all(file.is_file() for file in files.values()):
        with locked(_folder(lake) / "query.lock", LOCK_SECONDS, "the queries have been written"):
            if not all(file.is_file() for file in files.values()):
                _make_queries(lake, folder)
    return {name: folder for name, file in files.items() if file.is_file()}


def _make_queries(lake: Lake, folder: Path) -> None:
    """Build only the models of the queries, over no lines at all: their SQL is the same whatever the lines are."""
    asked = codegen.project().config.queries.values()
    models = {f"+{query.model}" for query in asked}  # and the tables that a query reads
    models |= {f"+{s.served}" for q in asked for s in q.inputs.values() if isinstance(s, ServedRows)}
    with tempfile.TemporaryDirectory(dir=_folder(lake), prefix="query-") as name:
        apart = Path(name)
        staged, database = apart / "staged", apart / "registry.duckdb"
        staged.mkdir()
        try:
            with (
                warnings.catch_warnings(),
                locked(apart / "lock", LOCK_SECONDS, "dbt has been running") as lock,
            ):
                warnings.simplefilter("ignore")  # that there is nothing to read
                stage_all(Lake(apart / "lake"), staged)
                flags = ["--select", *sorted(models), "--exclude-resource-type", "test"]
                _run_dbt(apart, database, _variables(lake, settings.today()), flags, lock)
            where = (codegen.project(), codegen.tables(), database, apart / "target")
            questions.write(*where, folder, folder.name)
        except (ValueError, OSError, LakeError, duckdb.Error) as e:
            raise WarehouseError(f"the queries could not be written: {e}") from e


def _query_folder(lake: Lake, defined: str) -> Path:
    return _folder(lake) / "query" / defined


def _query_files(folder: Path) -> dict[str, Path]:
    return {name: folder / builds.QUERIES / f"{name}.json" for name in codegen.project().config.queries}


def _keep_queries(new: Path, folder: Path) -> None:
    """A copy of its own of each, not a second name."""
    for name, file in _query_files(folder).items():
        file.parent.mkdir(parents=True, exist_ok=True)
        aside = file.with_suffix(".partial")
        shutil.copyfile(_query_files(new)[name], aside)
        aside.replace(file)


def add_queries(con: duckdb.DuckDBPyConnection, folders: Mapping[str, Path]) -> None:
    """A table that names the queries that the connection can be asked with, each with the folder it is in."""
    rows = ", ".join(f"({contracts.literal(name)}, {_literal(folder)})" for name, folder in folders.items())
    con.execute(
        f"CREATE VIEW {QUERIES} AS SELECT * FROM (VALUES {rows or '(NULL, NULL)'}) AS q (name, folder)"  # noqa: S608
        " WHERE name IS NOT NULL"
    )


def add_view(con: duckdb.DuckDBPyConnection, name: str, path: Path) -> bool:
    """A view of an exported mart, typed as its contract says. False when the file lacks a column of the contract."""
    # Parquet has no fixed-size arrays, so the vectors come back as lists.
    columns = ", ".join(f"CAST({c} AS {t}) AS {c}" for c, t in contracts.load(name).columns.items())
    try:
        con.execute(f"CREATE VIEW {name} AS SELECT {columns} FROM read_parquet({_literal(path)})")
    except duckdb.BinderException:
        return False
    return True


def stage_all(lake: Lake, staged: Path, download: bool = False) -> None:
    """Write every file dbt reads. The corpora read the staged Vivino wines, and the embeddings read all texts.

    Without the text model the tables of the cellar can still be built, so that only warns.
    """
    defined = definitions(lake)

    def unless_same(out: str, read: list[Path], stage: Callable[[Lake, Path], None]) -> None:
        """Run a slow step, unless its file was made from the same files by the same code."""
        key, note = _key(defined, read), staged / f"{out}.from"
        if (staged / f"{out}.parquet").exists() and note.exists() and note.read_text() == key:
            return
        note.unlink(missing_ok=True)
        stage(lake, staged)
        note.write_text(key)

    ontology.stage(lake, staged)
    vivino.stage(lake, staged)
    shops.stage(lake, staged)
    tables = [path for source in outside.sources() if (path := outside.table(lake, source))]
    unless_same("corpus", [*tables, staged / "vivino_wines.parquet"], corpora.stage)
    for table in contracts.names("raw"):
        lake.stage(table, staged / f"{table}.parquet")
    with duckdb.connect() as con:
        for name, table in LINES.items():
            columns = ", ".join(contracts.load(name).columns)
            con.execute(
                f"COPY (SELECT {columns} FROM read_parquet({_literal(staged / f'{table}.parquet')}))"
                f" TO {_literal(staged / f'{name}.parquet')} (FORMAT parquet)"
            )
    texts = [staged / f"{name}.parquet" for name in embeddings.TEXTS]
    try:
        unless_same("embeddings", texts, partial(embeddings.stage, download=download))
    except embeddings.ModelMissing as e:  # raised before the note is written, so the next build tries again
        warnings.warn(
            f"{NO_VECTORS}, so recommendations are missing or incomplete: {e}",
            embeddings.NoVectorWarning,
            stacklevel=2,
        )


# --- one build ------------------------------------------------------------------------------------------------------


def _build(lake: Lake, as_of: date, lock: int, download: bool = False) -> BuildResult:
    started = time.monotonic()
    folder = _folder(lake)
    # Taken first: a line that arrives during the build makes the result stale, not silently incomplete.
    read = lake.sources()
    inputs = {"raw_sha256": fingerprint_of(read), "definitions_sha256": definitions(lake)}
    staged, database, memory = folder / "staged", folder / "registry.duckdb", folder / "kept.json"
    staged.mkdir(exist_ok=True)
    try:
        variables = _variables(lake, as_of)
        with warnings.catch_warnings(record=True) as caught:
            for kind in (SnapshotWarning, vivino.LeftOutWarning, embeddings.NoVectorWarning):
                warnings.simplefilter("always", kind)
            stage_all(lake, staged, download)
        # Staging a corpus is skipped when nothing changed, so what it would warn about is asked for again.
        said = dict.fromkeys([*(str(w.message) for w in caught), *_left_out(lake)])
        sources, left_out = _sources(staged), list(said)
        all_vectors = not any(issubclass(w.category, embeddings.NoVectorWarning) for w in caught)
        came_from = {s: p for s in outside.sources() if (p := outside.provenance(lake, s))}
    except (ValueError, OSError, LakeError, duckdb.Error) as e:
        raise WarehouseError(f"the data could not be prepared: {e}") from e
    before = builds.made_last(lake)
    own = _query_folder(lake, inputs["definitions_sha256"])
    if before is None or not all(file.is_file() for file in _query_files(own).values()):
        memory.unlink(
            missing_ok=True
        )  # what is left out is taken from that build and its queries: run everything
    run = Unchanged(
        memory,
        database,
        settings.DBT,
        {f"{staged.name}/{path.name}": path for path in staged.glob("*.parquet")},
        variables,
        environment=_environment(database),
        also=inputs["definitions_sha256"],
        project=codegen.project(),
    )
    if not run.left_out:
        for leftover in (database, database.with_suffix(".duckdb.wal")):
            leftover.unlink(missing_ok=True)
    known = in_the_background(codegen.tables, "contracts")  # seconds of work, while dbt runs
    if not run.without_dbt(cwd=folder, timeout=DBT_SECONDS, pass_fds=(lock,)):
        _run_dbt(folder, database, variables, run.flags(), lock)
    built_at = settings.utcnow()
    new = builds.folder_of(lake) / f"{built_at:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
    new.mkdir()
    tables = _export(database, staged, new, _still_there(before, run.left_out))
    try:
        asked = questions.write(
            *(codegen.project(), known.result(), database, folder / "target", new, new.name),
            before=own,
        )
    except ValueError as e:  # a contract that doesn't hold together, or SQL that no app can ask
        raise WarehouseError(f"the queries of this build could not be written: {e}") from e
    _keep_queries(new, own)
    combined = _sha256("\n".join(f"{name}:{t['sha256']}" for name, t in tables.items()).encode())
    manifest = {
        "as_of": as_of.isoformat(),
        "time_zone": variables["time_zone"],
        "built_at": built_at.isoformat(timespec="seconds"),
        **inputs,
        "raw_files": [*read],
        "sha256": combined,
        "sources": sources,
        "code_date": _code_date(),
        "all_vectors": all_vectors,
        "columns": {name: [*contracts.load(name).columns] for name in tables},
        "outside": came_from,
        "warnings": left_out,
        "tables": tables,
        "outputs": {builds.QUERIES: asked},
    }
    (new / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    with builds.in_use(lake):  # tables from before the folders get one first, so that one can go back to them
        pass
    builds.put_in_use(lake, new, made_now=True)
    run.remember(folder / "target")
    rows = {name: t["rows"] for name, t in tables.items()}
    return BuildResult(as_of, built_at, rows, sources, left_out, combined, time.monotonic() - started)


def _sources(staged: Path) -> dict[str, int | None]:
    """How many rows each source gave, None for one that gave nothing.

    Counted in the files dbt reads: a source that is in the lake but was not read must not pass for one in use.
    """
    mapped = settings.config("corpora")["corpora"]
    with duckdb.connect() as con:

        def rows(file: str, where: str = "true") -> int | None:
            path = staged / f"{file}.parquet"
            row = con.execute(f"SELECT count(*) FROM read_parquet({_literal(path)}) WHERE {where}").fetchone()
            return row[0] or None if row else None

        # A register adds the nodes that are not written by hand.
        found = {
            name: rows("wine_shops")
            if name == settings.config("shops")["source"]
            else rows("ontology_appellations", "source <> 'ontology'")
            for name in outside.sources()
            if name not in mapped
        }
        for name, spec in mapped.items():
            found[name] = rows(spec["staged"]) if "staged" in spec else rows("corpus", f"corpus = '{name}'")
    return found


def _left_out(lake: Lake) -> list[str]:
    """What there is to say about sources the lake has, but not in the version catalog/ names."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for source in outside.sources():
            outside.table(lake, source)
    return [str(w.message) for w in caught]


def _still_there(
    before: builds.Build | None, left_out: Iterable[str]
) -> dict[str, tuple[Path, dict[str, Any]]]:
    """The marts of the last build that these models would give again, by dbt's ids, each with its rows and hash."""
    if before is None:
        return {}
    said, models = before.manifest["tables"], {node.rpartition(".")[2] for node in left_out}
    found = {name: (before.table(name), table) for name, table in said.items() if name in models}
    return {n: (at, t) for n, (at, t) in found.items() if at.exists() and file_sha256(at) == t["sha256"]}


def _variables(lake: Lake, as_of: date) -> dict[str, Any]:
    """The dbt vars, described in dbt/dbt_project.yml."""
    return {
        # Seen from the folder dbt runs in. A view keeps the path, and a lake can be moved or copied.
        "staged": "staged",
        "as_of": as_of.isoformat(),
        "time_zone": _time_zone(),
        "name_steps": settings.ontology("name_normalisation")["steps"],
        "taste_steps": settings.ontology("tasting_taxonomy")["negation"]["steps"],
        "title_colours": settings.ontology("colour_words")["titles"],
        "review_colours": settings.ontology("colour_words")["reviews"],
        "same_wine_without": settings.config("search")["same_wine_without"],
        "after_peak": settings.ontology("serving")["after_peak"],
        "main_grape_from": settings.ontology("grapes")["main_grape_from"],
        "recommendations": settings.recommendations(lake.root),
        "web_facts": settings.config("web_facts"),
        "portrait": settings.config("search")["portrait"],
        "page_mentions": settings.ontology("tasting_taxonomy")["mentions"],
        "not_tastes": settings.ontology("tasting_taxonomy")["portrait"]["not_tastes"],
        "default_storage_temp_c": contracts.load("raw_bottle_events").custom("assumed", "storage_temp_c"),
    }


def _time_zone() -> str:
    """The zone settings.today goes by. Of this computer's clock Python knows the offset, DuckDB the name."""
    if zone := settings.time_zone():
        return zone.key
    with duckdb.connect() as con:
        [(name,)] = con.execute("SELECT current_setting('TimeZone')").fetchall()
    return name


def _environment(database: Path) -> dict[str, str]:
    """What dbt is started with."""
    return settings.without_keys() | {"WINE_REGISTRY_DB": str(database), "DO_NOT_TRACK": "1"}


def _run_dbt(
    folder: Path, database: Path, variables: Mapping[str, Any], flags: Sequence[str], lock: int
) -> None:
    """`dbt build` in a process of its own: an MCP server talks over stdout, where dbt would print.

    It holds the lock too. When this process is stopped dbt goes on, and the next build has to wait for it.
    """
    results = folder / "target" / "run_results.json"
    results.unlink(missing_ok=True)
    command = [
        sys.executable,
        "-P",
        "-m",
        "dbt.cli.main",
        "build",
        "--no-use-colors",
        "--log-level-file",
        "warn",
    ]
    command += ["--project-dir", str(settings.DBT), "--profiles-dir", str(settings.DBT)]
    command += ["--target-path", str(results.parent), "--log-path", str(folder / "logs")]
    command += ["--vars", json.dumps(variables)]
    command += flags
    try:
        done = subprocess.run(
            command,
            cwd=folder,
            env=_environment(database),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=DBT_SECONDS,
            pass_fds=(lock,),
        )
    except subprocess.TimeoutExpired as e:
        raise WarehouseError(f"dbt did not finish in {DBT_SECONDS:.0f} seconds") from e
    if done.returncode:
        reasons = _reasons(results, database, done.stdout)
        unknown = f"dbt ended with code {done.returncode} and gave no reason; its log is .build/logs/dbt.log in the lake"
        raise WarehouseError("\n".join(["the build failed:", *(reasons or [unknown])]))


def _reasons(results: Path, database: Path, output: str) -> list[str]:
    """What broke: the contract rules by name with their row counts, and dbt's own words for anything else."""
    if not results.exists():
        return output.strip().splitlines()[-15:]
    bad = [
        r
        for r in json.loads(results.read_text(encoding="utf-8"))["results"]
        if r["status"] in ("fail", "error")
    ]
    nodes = json.loads((results.parent / "manifest.json").read_text(encoding="utf-8"))["nodes"] if bad else {}
    broken: dict[str, list[str]] = {}
    reasons = []
    for result in bad:
        said = f"{result['unique_id'].split('.')[2]}: {result['message']}"
        tested = nodes[result["unique_id"]].get("attached_node") if result["status"] == "fail" else None
        if tested:
            broken.setdefault(tested.split(".")[2], []).append(said)
        else:
            reasons.append(said)
    if broken:
        with duckdb.connect(str(database), read_only=True) as con:
            # Where the views find the staged files, as dbt did.
            con.execute("SET file_search_path = ?", [str(database.parent)])
            if newer := _unknown_values(con, broken):
                return [f"{contracts.NEWER} ({', '.join(newer)})"]
            for table, tests in sorted(broken.items()):
                # dbt names a test; the contracts name the rows. Where they find nothing, dbt's words must do.
                reasons += contracts.broken_rules(con, [table]) or tests
    return reasons


def _unknown_values(con: duckdb.DuckDBPyConnection, tables: Iterable[str]) -> list[str]:
    """The columns in which a line of the lake has a value that this version does not know (contracts.unknown_values)."""
    checks = [c for t in tables if t in contracts.names("raw") for c in contracts.checks(t)]
    told = [c for c in checks if c.id.endswith("_allowed_values")]
    return [
        f"{c.table}: {c.id.removesuffix('_allowed_values')}"
        for c in told
        if con.execute(c.sql).fetchall() != [(0,)]
    ]


def _export(
    database: Path, staged: Path, new: Path, kept: Mapping[str, tuple[Path, dict[str, Any]]]
) -> dict[str, dict[str, Any]]:
    """Write the marts into the folder of this build; returns the rows and hash of each."""
    tables = {}
    with duckdb.connect(str(database), read_only=True) as con:
        for name in contracts.names("mart"):
            path = new / f"{name}.parquet"
            if name in kept:
                there, tables[name] = kept[name]
                builds.link(there, path)
                continue
            if name == EMBEDDINGS:
                shutil.copyfile(staged / "embeddings.parquet", path)
            else:
                order = ", ".join(contracts.load(name).primary_key)
                con.execute(
                    f"COPY (SELECT * FROM {name} ORDER BY {order}) TO {_literal(path)} (FORMAT parquet, COMPRESSION zstd)"
                )
            count = con.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchone()
            tables[name] = {"rows": count[0] if count else 0, "sha256": file_sha256(path)}
    return tables


# --- what a build rests on ------------------------------------------------------------------------------------------


def definitions(lake: Lake) -> str:
    """One hash of everything besides the raw files that shapes the tables: the models, contracts and ontology, the
    settings the build reads, and its own code. What only asks or records is left out, so changing that makes no table
    look outdated."""
    files = [lake.root / "profile.yaml", settings.ROOT / "covenant.yaml"]  # which says what the app asks with
    files += [settings.CONFIG / f"{name}.yaml" for name in SETTINGS]
    for folder in (settings.CATALOG, settings.CONTRACTS, settings.ONTOLOGY, settings.DBT):
        files += [p for p in sorted(folder.rglob("*")) if p.suffix in (".yaml", ".yml", ".sql")]
    files += [Path(__file__).parent / f"{name}.py" for name in MODULES]
    return _key("", [p for p in files if p.exists()])


def _code_date() -> str | None:
    """When the commit of this code was made, in UTC: of two versions the later is the newer one.

    A copy without git, such as an image, can bring it along in the file CODE_DATE, as `git log -1 --format=%cI` says it.
    """
    git = ["git", "-C", str(settings.ROOT)]
    try:
        # A copy of the code can lie in the folder of another project, whose commits say nothing about it.
        top = subprocess.run(
            [*git, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10
        )
        ours = top.returncode == 0 and Path(top.stdout.strip()).resolve() == settings.ROOT
        log = [*git, "log", "-1", "--format=%cI"]
        said = subprocess.run(log, capture_output=True, text=True, timeout=10).stdout if ours else ""
    except (OSError, subprocess.TimeoutExpired):
        said = ""
    try:
        said = said or (settings.ROOT / "CODE_DATE").read_text(encoding="utf-8")
        return datetime.fromisoformat(said.strip()).astimezone(UTC).isoformat(timespec="seconds")
    except (OSError, ValueError):
        return None


def _key(start: str, files: Iterable[Path]) -> str:
    return _sha256("\n".join([start, *(f"{p.name}:{file_sha256(p)}" for p in files)]).encode())


def _is_fresh(lake: Lake, as_of: date) -> bool:
    """Whether the tables are of now, or somebody went back from tables that are: then the older ones stay."""
    with builds.in_use(lake) as build:
        manifests = [dict(build.manifest)] if build else []
    if left := builds.left(lake):
        manifests.append(dict(left.manifest))
    wanted = {
        "as_of": as_of.isoformat(),
        "time_zone": _time_zone(),  # the tables say of some days which they were
        "raw_sha256": lake.fingerprint(),
        "definitions_sha256": definitions(lake),
    }
    marts = {*contracts.names("mart")}
    same = any(all(m.get(k) == v for k, v in wanted.items()) and {*m["tables"]} == marts for m in manifests)
    return same and builds.is_whole(lake)


def _lock(lake: Lake) -> AbstractContextManager[int]:
    """One build at a time per lake, across processes."""
    return locked(_folder(lake) / "lock", LOCK_SECONDS, "another build has been running")


@contextmanager
def locked(path: Path, seconds: float, busy: str) -> Iterator[int]:
    """Hold this file for one process, and one thread of it. The system lets go of it when every process that has it
    open has ended."""
    with path.open("w") as handle:
        deadline = time.monotonic() + seconds
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise WarehouseError(f"{busy} for more than {seconds:.0f} seconds") from None
                time.sleep(0.1)
        yield handle.fileno()


def _folder(lake: Lake) -> Path:
    folder = lake.root / ".build"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _literal(path: Path) -> str:
    return contracts.literal(str(path))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()
