"""The build: stage the lake as Parquet, run dbt over it, export the marts.

    <lake>/.build/staged/*.parquet      what dbt reads
    <lake>/.build/registry.duckdb       where dbt builds and tests
    <lake>/warehouse/*.parquet          the marts readers open, replaced only when every contract holds
    <lake>/manifest.json                what they were built from, their row counts and hashes

The outside wines and their vectors are most of the work and seldom change. They are kept from the last good build
while the files they are made from are the same, byte for byte; everything else is rebuilt and tested every time.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import subprocess
import sys
import time
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any

import duckdb

from . import contracts, ontology, settings
from .enrichment import SnapshotWarning, corpora, embeddings, outside, shops, vivino
from .lake import Lake, LakeError, fingerprint_of

LOCK_SECONDS = 300.0
DBT_SECONDS = 600.0
EMBEDDINGS = "mart_wine_embeddings"  # a view of its staged file, which is exported as it is
# The marts that are kept, with the models that make them and the staged files those read.
_OUTSIDE_WINES = (
    (
        "int_varieties",
        "int_named_grapes",
        "int_variety_grapes",
        "int_review_colours",
        "int_outside_wines",
        "int_listed_words",
        "int_word_lists",
        "int_review_texts",
        "int_reference_terms",
        "int_tasting_terms",
        "int_reference_moves",
        "int_reference_words",
        "int_outside_structures",
        "dim_reference_wines",
        "int_outside_labels",
        "int_appellation_bases",
        "int_named_places",
        "int_outside_titles",
        "int_outside_names",
        "mart_wine_names",
        "int_outside_name_words",
        "mart_wine_words",
        "int_review_terms",
        "int_review_term_codes",
        "int_review_sayings",
        "int_review_codes",
        "int_review_words",
        "mart_review_words",
    ),
    (
        "corpus",
        "ontology_appellations",
        "ontology_grape_names",
        "ontology_grapes",
        "ontology_label_words",
        "ontology_names",
        "ontology_styles",
        "taxonomy_negation",
        "taxonomy_terms",
        "taxonomy_words",
    ),
)
KEPT = {
    "dim_reference_wines": _OUTSIDE_WINES,
    "mart_wine_names": _OUTSIDE_WINES,
    "mart_wine_words": _OUTSIDE_WINES,
    "mart_review_words": _OUTSIDE_WINES,
    EMBEDDINGS: ((EMBEDDINGS,), ("embeddings",)),
}
# What a build reads of config/ and runs of this package. A test compares both with what the code really uses.
SETTINGS = ("corpora", "recommendations", "search", "shops", "vivino", "web_facts")
MODULES = (
    *("codegen", "contracts", "lake", "ontology", "settings", "warehouse"),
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


def connect(lake: Lake) -> duckdb.DuckDBPyConnection:
    """An in-memory database with one view per exported mart, typed as its contract says.

    Raises WarehouseError when the tables are missing or lack a column. After `ensure_fresh` they do neither.
    """
    con = duckdb.connect()
    try:
        for name in contracts.names("mart"):
            path = _exported(lake, name)
            if not path.exists():
                raise WarehouseError(
                    "the tables have not been built yet, or another version of wine-registry built them: run `wine-registry build`"
                )
            if not add_view(con, name, path):
                raise WarehouseError(
                    "the tables were built by another version of wine-registry: run `wine-registry build` to rebuild them"
                )
    except WarehouseError:
        con.close()
        raise
    return con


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
    keys = {
        mart: _key(inputs["definitions_sha256"], [staged / f"{name}.parquet" for name in files])
        for mart, (_, files) in KEPT.items()
    }
    kept = _still_good(lake, memory, keys) if database.exists() else {}
    # Until this build has passed, the database is not one to keep anything from.
    memory.unlink(missing_ok=True)
    if not kept:
        for leftover in (database, database.with_suffix(".duckdb.wal")):
            leftover.unlink(missing_ok=True)
    skip = dict.fromkeys(model for mart in kept for model in KEPT[mart][0])
    _run_dbt(folder, database, variables, list(skip), lock)
    tables = _export(lake, database, staged, folder / "export", kept)
    built_at = settings.utcnow()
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
    }
    _write_json(folder / "manifest.json", manifest).replace(_manifest(lake))
    remembered = {mart: {"key": key, "table": tables[mart]} for mart, key in keys.items()}
    _write_json(folder / "kept.new", remembered).replace(memory)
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


def _still_good(lake: Lake, memory: Path, keys: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """The marts of the last good build whose files have not changed since, with their rows and hash."""
    try:
        last = json.loads(memory.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):  # none yet, or one that was cut off
        return {}
    return {
        mart: last[mart]["table"]
        for mart, key in keys.items()
        if mart in last and last[mart]["key"] == key and _exported(lake, mart).exists()
    }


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


def _run_dbt(
    folder: Path, database: Path, variables: Mapping[str, Any], skip: Sequence[str], lock: int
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
    if skip:
        # Cautious: a test is only left out when everything it reads is.
        command += ["--exclude", *skip, "--indirect-selection", "cautious"]
    try:
        done = subprocess.run(
            command,
            cwd=folder,
            env=settings.without_keys() | {"WINE_REGISTRY_DB": str(database), "DO_NOT_TRACK": "1"},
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
    lake: Lake, database: Path, staged: Path, aside: Path, kept: Mapping[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Write the marts aside, then move them into place; returns the rows and hash of each."""
    shutil.rmtree(aside, ignore_errors=True)
    aside.mkdir()
    tables = {}
    with duckdb.connect(str(database), read_only=True) as con:
        for name in contracts.names("mart"):
            if name in kept:
                tables[name] = kept[name]
                continue
            path = aside / f"{name}.parquet"
            if name == EMBEDDINGS:
                shutil.copyfile(staged / "embeddings.parquet", path)
            else:
                order = ", ".join(contracts.load(name).primary_key)
                con.execute(
                    f"COPY (SELECT * FROM {name} ORDER BY {order}) TO {_literal(path)} (FORMAT parquet, COMPRESSION zstd)"
                )
            count = con.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchone()
            tables[name] = {"rows": count[0] if count else 0, "sha256": file_sha256(path)}
    # Without a manifest a reader rebuilds, so a move that is cut short is not taken for a finished one.
    _manifest(lake).unlink(missing_ok=True)
    warehouse = lake.root / "warehouse"
    warehouse.mkdir(exist_ok=True)
    for path in aside.glob("*.parquet"):
        path.replace(_exported(lake, path.stem))
    for path in warehouse.glob("*.parquet"):
        if path.stem not in tables:
            path.unlink()
    return tables


# --- what a build rests on ------------------------------------------------------------------------------------------


def definitions(lake: Lake) -> str:
    """One hash of everything besides the raw files that shapes the tables: the models, contracts and ontology, the
    settings the build reads, and its own code. What only asks or records is left out, so changing that makes no table
    look outdated."""
    files = [lake.root / "profile.yaml", *(settings.CONFIG / f"{name}.yaml" for name in SETTINGS)]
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
    try:
        manifest = json.loads(_manifest(lake).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    wanted = {
        "as_of": as_of.isoformat(),
        "time_zone": _time_zone(),  # the tables say of some days which they were
        "raw_sha256": lake.fingerprint(),
        "definitions_sha256": definitions(lake),
    }
    return all(manifest.get(k) == v for k, v in wanted.items()) and all(
        _exported(lake, name).exists() for name in contracts.names("mart")
    )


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


def _exported(lake: Lake, name: str) -> Path:
    return lake.root / "warehouse" / f"{name}.parquet"


def _manifest(lake: Lake) -> Path:
    return lake.root / "manifest.json"


def _write_json(path: Path, value: Any) -> Path:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    return path


def _literal(path: Path) -> str:
    return contracts.literal(str(path))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()
