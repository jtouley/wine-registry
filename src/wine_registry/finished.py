"""The finished tables, for whoever only asks: no raw file, no build and no text model is needed on this computer.

A question is answered from one commit of the owner's dataset. manifest.json there names each table with its SHA-256.
A table is fetched when a statement first names it, checked against that, and kept under its checksum, so a new commit
costs only the tables that changed:

    <lake>/.build/finished/state.json                    the commit last looked at, and its manifest
    <lake>/.build/finished/<table>-<sha256>.parquet      a table of it
    <lake>/.build/finished/queries-<sha256>/queries/     a query of it, that the app asks with
    <lake>/.build/finished/lines/raw/...                 its lines, for a question about their source

Two sets of tables can be read: the dataset's, and the build in use on this computer (builds.py), which a question holds.
A manifest names the lines its tables were made of, and that decides. This computer's own are read when they hold a line that
the others lack; whichever is read, the answer says what is missing from it.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import warnings
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass, replace
from functools import cache, partial
from pathlib import Path
from typing import Any, cast

import duckdb

from . import builds, contracts, settings, warehouse
from .builds import Build
from .enrichment import outside
from .lake import MANIFEST, OUTSIDE, PROFILE, SNAPSHOTS, Held, HubError, Lake, fingerprint_of
from .waiting import in_the_background
from .warehouse import WarehouseError

LOOK_AGAIN_AFTER = 300.0  # seconds until what another computer sent is looked for again
WAITS_FOR_AN_ANSWER = 6.0  # seconds, when the tables seen last can be read instead
WAITS_THE_FIRST_TIME = 30.0
UNUSED_FOR = 3600.0  # seconds until a table of an older commit goes; no question takes that long
LOCK_SECONDS = 60.0
BEHIND = "newer entries exist"  # in the note of tables that are older than the lines
OTHER_DEFINITIONS = "made with other settings, or with another version of wine-registry"
_WORK_OUT = "`wine-registry sync --pull`, `wine-registry build` and `wine-registry sync`"


class AnotherVersion(WarehouseError):
    """The tables of the dataset have other columns than this program asks for."""

    def __init__(self) -> None:
        super().__init__(
            "the tables in the dataset were made by another version of wine-registry. Update the older one; if it is the"
            " tables that are older, run `wine-registry sync --pull` and `wine-registry sync` here"
        )


@dataclass(frozen=True)
class Reading:
    """What a question is answered from."""

    con: duckdb.DuckDBPyConnection
    commit: str | None  # None for this computer's own tables
    manifest: Mapping[str, Any]
    notes: Sequence[str]  # what whoever asked should know
    lines: Callable[[Sequence[str]], Lake]  # a lake with the lines of these raw tables


@dataclass(frozen=True)
class _State:
    """The dataset as it was last seen."""

    held: Held
    manifest: Mapping[str, Any]
    looked_at: str
    note: str | None = None

    @property
    def outdated(self) -> bool:
        """Lines were sent that no table there holds."""
        return bool(self.manifest["raw_sha256"] != fingerprint_of(self.held.sources()))

    @property
    def made_of(self) -> set[str]:
        """The files its tables were made of. Manifests used not to name them: then all are taken to be in."""
        return {*self.manifest.get("raw_files", self.held.sources())}


@contextmanager
def tables(lake: Lake, *, build: bool = True) -> Iterator[Reading]:
    """The finished tables of the dataset, or this computer's own when they hold lines that the others lack.

    Without `build` none are worked out: the last ones are read, and a note says so when lines are newer (BEHIND).
    """
    state, notes = _seen(lake)
    if build:
        notes = [*notes, *_built(lake, state)]
    with builds.in_use(lake) as own:
        mine = _checked_or_none(own)
        if state is None and mine is None:
            raise WarehouseError("the tables have not been built yet: run `wine-registry build`")
        if mine is not None and (state is None or _is_better(lake, mine, state)):
            held, manifest, more = None, mine, _notes_on_this_computer(lake, mine, state)
        else:
            assert state is not None
            held, manifest, more = state.held, state.manifest, _notes_on_the_dataset(lake, state)
        _drop_the_unused(lake, state)
        with _Connection(_waiting(_Files(lake, manifest, held, own))) as con:
            # The rest of the program knows it as a connection; it asks for nothing but `execute` and `sql`.
            asked = cast(duckdb.DuckDBPyConnection, con)
            lines = partial(_lines, lake, held)
            yield Reading(asked, held.commit if held else None, manifest, [*notes, *more], lines)


def _built(lake: Lake, state: _State | None) -> list[str]:
    """Work this computer's own tables out when they would be the better ones. Trouble is a note if there are others."""
    if state is None or _would_be_better(lake, {*lake.sources()}, state):
        try:
            warehouse.ensure_fresh(lake)
        except WarehouseError as e:
            if state is None:
                raise
            return [f"the tables could not be worked out here: {e}"]
    return []


def exist(lake: Lake) -> bool:
    """Whether there are any tables to read, here or in the dataset."""
    return _seen(lake)[0] is not None or _mine(lake) is not None


def made_of(lake: Lake) -> set[str]:
    """The files that the tables worked out here are made of."""
    return {*(_mine(lake) or {}).get("raw_files", [])}


def is_behind(lake: Lake) -> bool:
    """Whether there are lines that no table of the dataset holds, and this computer can work the tables out.

    Lines of this computer alone have to be sent, whatever that takes. For those that another one sent it needs the
    outside data: a pull brings the lines, which are few and small.
    """
    state, _ = _seen(lake)
    here = {*lake.sources()}
    if state is None:
        mine = _mine(lake)
        current = mine and {*mine.get("raw_files", [])} == here and not _of_another_year(mine)
        return bool(here) and not current
    if here - {*state.held.files}:
        return True
    lost = {*state.held.sources()} - here
    if not here & state.made_of or any(name.startswith((f"{SNAPSHOTS}/", f"{OUTSIDE}/")) for name in lost):
        return False
    return state.outdated or _of_another_year(state.manifest)


def would_lose(lake: Lake) -> list[str]:
    """The outside sources in the tables there are, here or in the dataset, that this computer has no files of: tables
    worked out here would be without them."""
    state, _ = _seen(lake)
    there = [manifest for manifest in (state and state.manifest, _mine(lake)) if manifest]
    used = {name for manifest in there for name, rows in manifest.get("sources", {}).items() if rows}
    with warnings.catch_warnings():
        warnings.simplefilter(
            "ignore"
        )  # that only another version is here says the build, to whoever starts it
        return [name for name in outside.sources() if name in used and not outside.table(lake, name)]


def in_the_dataset(lake: Lake) -> list[str]:
    """Its files, as last seen. A line in any other file is on this computer alone."""
    state, _ = _seen(lake)
    return [*state.held.files] if state else []


def was_seen(lake: Lake) -> bool:
    """Whether the dataset answered here at any time. Asks nobody."""
    return _last(lake) is not None


def follow_other_rules(lake: Lake) -> bool:
    """Whether the dataset's tables were worked out by another version of the program, or with other settings."""
    state, _ = _seen(lake)
    return state is not None and state.manifest["definitions_sha256"] != warehouse.definitions(lake)


def _lines(lake: Lake, held: Held | None, tables: Sequence[str]) -> Lake:
    return lake if held is None else lake.lines_of(held, tables, _folder(lake) / "lines")


# --- whose tables ---------------------------------------------------------------------------------------------------


def _would_be_better(lake: Lake, sources: set[str], state: _State) -> bool:
    """Whether tables made now of these files would hold something that those of the dataset lack.

    Another ontology or other settings are no reason to build: `wine-registry build` is there for that.
    """
    lost = state.made_of - sources
    if not lost:
        return sources > state.made_of or _of_another_year(state.manifest)
    if not sources & state.made_of or any(name.startswith((f"{SNAPSHOTS}/", f"{OUTSIDE}/")) for name in lost):
        return False  # a line more, and the rest of the cellar or all the outside data less
    return bool(sources - state.made_of)


def _is_better(lake: Lake, mine: Mapping[str, Any], state: _State) -> bool:
    sources = {*mine.get("raw_files", [])}
    if not _of_another_year(mine) and _would_be_better(lake, sources, state):
        return True
    here = warehouse.definitions(lake)
    applied = mine["definitions_sha256"] == here != state.manifest["definitions_sha256"]
    return applied and sources >= state.made_of


def _of_another_year(manifest: Mapping[str, Any]) -> bool:
    """What to drink now is worked out for a year."""
    return str(manifest["as_of"])[:4] != str(settings.today().year)


def _notes_on_this_computer(lake: Lake, mine: Mapping[str, Any], state: _State | None) -> Iterator[str]:
    here, in_it = {*lake.sources()}, {*mine.get("raw_files", lake.sources())}
    if state:
        if unsent := here - {*state.held.files}:
            yield f"{len(unsent)} files recorded here are not in the dataset yet: `wine-registry sync` sends them"
        if missing := {*state.held.sources()} - in_it:
            yield f"{len(missing)} files of the dataset are not in this answer: `wine-registry sync --pull` first"
    if here - in_it:
        yield f"this is the state of {settings.minute_of(mine['built_at'])}, and {BEHIND} here: `wine-registry build` adds them"


def _notes_on_the_dataset(lake: Lake, state: _State) -> Iterator[str]:
    if not state.held.private:
        yield f"{state.held.dataset} is public, and it holds what the owner drinks and paid: make it private"
    if state.outdated:
        yield f"this is the state of {settings.minute_of(state.manifest['built_at'])}, and {BEHIND}: {_WORK_OUT} add them"
    if unsent := {*lake.sources()} - {*state.held.files}:
        yield (
            f"{len(unsent)} files recorded here are neither in the dataset nor in this answer: `wine-registry sync"
            " --pull`, then `wine-registry sync`"
        )
    if PROFILE in state.held.files and not (lake.root / PROFILE).exists():
        yield f"the owner's settings ({PROFILE}) are not on this computer: `wine-registry sync --pull` fetches them"
    elif state.manifest["definitions_sha256"] != warehouse.definitions(lake):
        yield (
            f"these tables were {OTHER_DEFINITIONS}, than there are on this computer: {_WORK_OUT} apply those here"
        )
    if _of_another_year(state.manifest):
        yield f"what to drink now was worked out on {state.manifest['as_of']}: {_WORK_OUT} do so for this year"


# --- a connection that fetches --------------------------------------------------------------------------------------


type _Waiting = Mapping[str, Callable[[duckdb.DuckDBPyConnection], None]]


class _Connection:
    """A DuckDB connection that fetches a table when a statement first names it.

    The name is looked for in the text, so a table that is only mentioned is fetched too: harmless, and never too little.
    """

    def __init__(self, waiting: _Waiting):
        self._con, self._waiting = duckdb.connect(), dict(waiting)

    def execute(self, query: str, parameters: object = None) -> duckdb.DuckDBPyConnection:
        self._fetch(query)
        return self._con.execute(query, parameters)

    def sql(self, query: str, **options: Any) -> duckdb.DuckDBPyRelation:
        self._fetch(query)
        return self._con.sql(query, **options)

    def cursor(self) -> duckdb.DuckDBPyConnection:
        """For what reads no table, such as covenant's look at the values that a query is given."""
        return self._con.cursor()

    def _fetch(self, query: str) -> None:
        for name in [name for name in self._waiting if name in query.lower()]:
            self._waiting[name](self._con)
            del self._waiting[name]

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_: object) -> None:
        self._con.close()


def _waiting(files: _Files) -> _Waiting:
    def table(name: str, con: duckdb.DuckDBPyConnection) -> None:
        if not warehouse.add_view(con, name, files.table(name)):
            raise AnotherVersion

    def queries(con: duckdb.DuckDBPyConnection) -> None:
        warehouse.add_queries(con, files.queries())

    return {name: partial(table, name) for name in contracts.names("mart")} | {warehouse.QUERIES: queries}


# --- what the dataset holds -----------------------------------------------------------------------------------------


class _Watch:
    """The last state of one dataset. It is looked at anew by a thread of its own, so that a site which takes the call
    and says nothing holds up one question for a few seconds, and no other one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: _State | None = None
        self._looked = self._asked = float("-inf")
        self._answer: Future[_State] | None = None

    def look_again(self) -> None:
        with self._lock:
            self._looked = float("-inf")

    def now(self, lake: Lake) -> _State:
        """The state of the dataset, or the one seen last with a note that says why. Raises when there is neither."""
        with self._lock:
            last = self._state or _last(lake)
            if self._state and time.monotonic() - self._looked < LOOK_AGAIN_AFTER:
                return self._state
            waits = WAITS_FOR_AN_ANSWER if last else WAITS_THE_FIRST_TIME
            if self._answer is None or time.monotonic() - self._asked > LOOK_AGAIN_AFTER:
                look = partial(_look, lake, last)
                self._answer, self._asked = in_the_background(look, "dataset"), time.monotonic()
            answer = self._answer
            patience = self._asked + waits - time.monotonic()
        try:
            state = answer.result(max(patience, 0))
        except TimeoutError:
            if last is None:
                raise HubError(f"{lake.remote} did not answer within {waits:.0f} seconds") from None
            return _older(last, f"it did not answer within {waits:.0f} seconds")
        except (HubError, WarehouseError) as e:
            if last is None:
                raise
            state = _older(last, str(e))
        finally:
            if answer.done():
                with self._lock:
                    self._answer = None if self._answer is answer else self._answer
        with self._lock:
            self._state, self._looked = state, time.monotonic()
        return state


def _older(last: _State, why: str) -> _State:
    when = settings.minute_of(last.looked_at)
    return replace(last, note=f"the dataset as it was on {when}, since it could not be looked at now: {why}")


_watches: dict[tuple[Path, str | None], _Watch] = {}


def _watch(lake: Lake) -> _Watch:
    return _watches.setdefault((lake.root, lake.remote), _Watch())


def _seen(lake: Lake) -> tuple[_State | None, list[str]]:
    """The dataset, and what there is to say about how it was reached. None when there is none, or when it does not
    answer, was never seen, and this computer has a cellar of its own."""
    if not lake.remote:
        return None, []
    try:
        state = _watch(lake).now(lake)
    except (HubError, WarehouseError) as e:
        if not (lake.sources() or (lake.root / MANIFEST).exists()):
            raise
        return None, [f"from this computer's own lines alone, since the dataset could not be read: {e}"]
    return state, [state.note] if state.note else []


def look_again(lake: Lake) -> None:
    """Ask the dataset anew at the next question, as after a sync."""
    _watch(lake).look_again()


def _look(lake: Lake, last: _State | None) -> _State:
    held = lake.look(last.held if last else None)
    if last and last.held.commit == held.commit:
        manifest = last.manifest
    else:
        manifest = _manifest(lake, held)
        # What was read so far comes along before the commit is taken over. So when the connection goes, there is
        # always one whole state here.
        for name in last.manifest["tables"] if last else []:
            if last and name in manifest["tables"] and _kept(lake, last.manifest, name).exists():
                _Files(lake, manifest, held, None).table(name)
    state = _State(held, manifest, settings.utcnow().isoformat())
    files = {name: entry.size for name, entry in held.files.items()}
    kept = {
        "dataset": held.dataset, "commit": held.commit, "private": held.private, "files": files,
        "manifest": manifest, "looked_at": state.looked_at,
    }  # fmt: skip
    with _alone(lake):
        partial_file = _folder(lake) / "state.partial"
        partial_file.write_text(json.dumps(kept), encoding="utf-8")
        partial_file.replace(_folder(lake) / "state.json")
    return state


@dataclass(frozen=True)
class _File:
    size: int


def _last(lake: Lake) -> _State | None:
    try:
        kept = json.loads((_folder(lake) / "state.json").read_text(encoding="utf-8"))
        files = {name: _File(size) for name, size in kept["files"].items()}
        held = Held(kept["dataset"], kept["commit"], kept["private"], files)
        found = _State(held, _checked(kept["manifest"]), kept["looked_at"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return found if found.held.dataset == lake.remote else None


def _manifest(lake: Lake, held: Held) -> Mapping[str, Any]:
    with _alone(lake):
        try:
            manifest = _read(lake.fetch(MANIFEST, held, _folder(lake) / "arriving"))
        except HubError as e:
            if type(e.__cause__).__name__ != "RemoteEntryNotFoundError":
                raise
            manifest = None
    if manifest is None:
        raise WarehouseError(
            f"{held.dataset} holds no finished tables that can be read: run `wine-registry sync` where the lake is"
        )
    return manifest


def _read(path: Path) -> Mapping[str, Any] | None:
    try:
        return _checked(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _checked(manifest: dict[str, Any]) -> Mapping[str, Any]:
    """A manifest that names its day, what it was made of, and each table's checksum. Raises when it does not."""
    said = {name: str(manifest[name]) for name in ("as_of", "built_at", "raw_sha256", "definitions_sha256")}
    named = {name: {**table, "sha256": str(table["sha256"])} for name, table in manifest["tables"].items()}
    return {**manifest, **said, "tables": named}


# --- files ----------------------------------------------------------------------------------------------------------


def _mine(lake: Lake) -> Mapping[str, Any] | None:
    """The manifest of the build in use on this computer."""
    with builds.in_use(lake) as own:
        return _checked_or_none(own)


def _checked_or_none(own: Build | None) -> Mapping[str, Any] | None:
    try:
        return _checked(dict(own.manifest)) if own else None
    except (KeyError, TypeError, AttributeError):
        return None


@dataclass(frozen=True)
class _Files:
    """The files that one manifest names, each here already or fetched from the dataset, and checked either way."""

    lake: Lake
    manifest: Mapping[str, Any]
    held: Held | None  # None for the build in use here
    own: Build | None

    def table(self, name: str) -> Path:
        if name not in self.manifest["tables"]:
            raise AnotherVersion
        return self._file(name, f"{name}.parquet", _kept(self.lake, self.manifest, name), self._sha256(name))

    def queries(self) -> dict[str, Path]:
        """The folder of each query."""
        found = {}
        for name, sha256 in builds.queries_of(self.manifest).items():
            file = f"{builds.QUERIES}/{name}.json"
            folder = _folder(self.lake) / _query_folder(sha256)
            self._file(name, file, folder / file, sha256)
            found[name] = folder if self.held or not self.own else self.own.folder
        return found

    def _sha256(self, name: str) -> str:
        return str(self.manifest["tables"][name]["sha256"])

    def _file(self, name: str, file: str, kept: Path, sha256: str) -> Path:
        """`file` is its path in the folder of a build, `kept` where one of the dataset stays here."""
        if self.held is None:
            if self.own and _is(self.own.folder / file, sha256):
                return self.own.folder / file
            raise WarehouseError(f"{name} is damaged on this computer: run `wine-registry build`")
        if self._is_kept(file, kept, sha256):
            return kept
        try:
            return self._fetched(file, kept, sha256, self.held)
        except HubError as e:
            look_again(self.lake)
            raise HubError(f"this question needs {name}, which is not on this computer yet, and {e}") from e

    def _fetched(self, file: str, kept: Path, sha256: str, held: Held) -> Path:
        with _alone(self.lake):
            if self._is_kept(file, kept, sha256):  # another program was faster
                return kept
            arrived = self.lake.fetch(f"warehouse/{file}", held, _folder(self.lake) / "arriving")
            if warehouse.file_sha256(arrived) != sha256:
                arrived.unlink(missing_ok=True)
                raise HubError(f"it did not arrive as the dataset's {MANIFEST} describes it: ask again")
            kept.parent.mkdir(parents=True, exist_ok=True)
            return arrived.replace(kept)

    def _is_kept(self, file: str, kept: Path, sha256: str) -> bool:
        """Whether it is here. One that the build in use has too need not be fetched."""
        if not _is(kept, sha256):
            if self.own is None or not _is(self.own.folder / file, sha256):
                return False
            kept.parent.mkdir(parents=True, exist_ok=True)
            builds.link(self.own.folder / file, kept)
        with suppress(OSError):  # gone since: another program tidied up
            os.utime(kept, ns=(time.time_ns(), kept.stat().st_mtime_ns))
            return True
        return False


def _is(path: Path, sha256: str) -> bool:
    with suppress(OSError):
        return path.is_file() and _checksum(path, path.stat().st_mtime_ns) == sha256
    return False


def _kept(lake: Lake, manifest: Mapping[str, Any], name: str) -> Path:
    return _folder(lake) / f"{name}-{manifest['tables'][name]['sha256'][:16]}.parquet"


def _query_folder(sha256: str) -> str:
    return f"{builds.QUERIES}-{sha256[:12]}"


def _drop_the_unused(lake: Lake, state: _State | None) -> None:
    """Remove the tables and queries of older commits, but none that a question may still be reading."""
    manifest = state.manifest if state else {"tables": {}}
    named = {_kept(lake, manifest, name) for name in manifest["tables"]}
    for path in {*_folder(lake).glob("*.parquet")} - named:
        with suppress(OSError):
            if time.time() - path.stat().st_atime > UNUSED_FOR:
                path.unlink()
    asked = {_query_folder(sha256) for sha256 in builds.queries_of(manifest).values()}
    for folder in _folder(lake).glob(f"{builds.QUERIES}-*"):
        if folder.name not in asked:
            with suppress(OSError):
                if time.time() - max(p.stat().st_atime for p in (folder, *folder.rglob("*"))) > UNUSED_FOR:
                    shutil.rmtree(folder)


def _alone(lake: Lake) -> AbstractContextManager[int]:
    """One program at a time fetches or changes the state here."""
    return warehouse.locked(_folder(lake) / "lock", LOCK_SECONDS, "another program has been fetching tables")


@cache
def _checksum(path: Path, _changed: int) -> str:
    """Of a file that is read again and again, worked out once for as long as it does not change."""
    return warehouse.file_sha256(path)


def _folder(lake: Lake) -> Path:
    """The tables are the cellar, so nobody else on this computer reads them."""
    folder = lake.root / ".build" / "finished"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder
