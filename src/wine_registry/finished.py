"""The finished tables, for whoever only asks: no raw file, no build and no text model is needed on this computer.

A question is answered from one commit of the owner's dataset. manifest.json there names each table with its SHA-256.
A table is fetched when a statement first names it, checked against that, and kept under its checksum, so a new commit
costs only the tables that changed:

    <lake>/.build/finished/state.json                    the commit last looked at, and its manifest
    <lake>/.build/finished/<table>-<sha256>.parquet      a table of it

Lines that this computer holds and the dataset does not come first: then its own tables are read, rebuilt if they are
older than the lines.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from functools import cache, partial
from pathlib import Path
from typing import Any, cast

import duckdb

from . import contracts, settings, warehouse
from .lake import PROFILE, Held, HubError, Lake
from .warehouse import WarehouseError

LOOK_AGAIN_AFTER = 300.0  # seconds until what another computer sent is looked for again
MANIFEST = "manifest.json"
_ANOTHER_VERSION = (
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


@dataclass(frozen=True)
class _State:
    held: Held
    manifest: Mapping[str, Any]
    looked_at: str
    note: str | None = None


_looked: dict[Path, tuple[float, _State]] = {}
_one_at_a_time = threading.RLock()


@contextmanager
def tables(lake: Lake) -> Iterator[Reading]:
    """The finished tables: those of the dataset, or this computer's own when it has lines the dataset lacks."""
    if not lake.remote:
        reading = _own(lake, [])
    else:
        state = _now(lake)
        reading = _unsent(lake, state) or _of_the_dataset(lake, state)
    with reading.con:
        yield reading


def look_again(lake: Lake) -> None:
    """Ask the dataset anew at the next question, as after a sync."""
    _looked.pop(lake.root, None)


def _own(lake: Lake, notes: Sequence[str]) -> Reading:
    warehouse.ensure_fresh(lake)
    manifest = json.loads((lake.root / MANIFEST).read_text(encoding="utf-8"))
    return Reading(warehouse.connect(lake), None, manifest, notes)


def _unsent(lake: Lake, state: _State) -> Reading | None:
    """This computer's own tables, when it recorded something that is not in the dataset yet."""
    unsent, missing = lake.apart(state.held.files)
    if not unsent:
        return None
    notes = [f"{len(unsent)} files recorded here are not in the dataset yet: `wine-registry sync` sends them"]
    if missing:
        notes.append(
            f"{len(missing)} files of the dataset are not in this answer: `wine-registry sync --pull` first"
        )
    return _own(lake, [*notes, *([state.note] if state.note else [])])


def _of_the_dataset(lake: Lake, state: _State) -> Reading:
    waiting = {name: partial(_table, lake, state, name) for name in contracts.names("mart")}
    # The rest of the program knows it as a connection; it asks for nothing but `execute` and `sql`.
    con = cast(duckdb.DuckDBPyConnection, _Connection(waiting))
    return Reading(con, state.held.commit, state.manifest, list(_notes(lake, state)))


def _notes(lake: Lake, state: _State) -> Iterator[str]:
    if state.note:
        yield state.note
    if not state.held.private:
        yield f"{state.held.dataset} is public, and it holds what the owner drinks and paid: make it private"
    if PROFILE in state.held.files and not (lake.root / PROFILE).exists():
        yield f"the owner's settings ({PROFILE}) are not on this computer: `wine-registry sync --pull` fetches them"
    worked_out_in = str(state.manifest["as_of"])[:4]
    if worked_out_in != str(settings.today().year):
        yield (
            f"what to drink now was worked out in {worked_out_in}: `wine-registry sync --pull`, then"
            " `wine-registry sync`, works it out for this year"
        )


class _Connection:
    """A DuckDB connection that fetches a table when a statement first names it.

    The name is looked for in the text, so a table that is only mentioned is fetched too: harmless, and never too little.
    """

    def __init__(self, waiting: Mapping[str, Callable[[], Path]]):
        self._con, self._waiting = duckdb.connect(), dict(waiting)

    def execute(self, query: str, parameters: object = None) -> duckdb.DuckDBPyConnection:
        self._fetch(query)
        return self._con.execute(query, parameters)

    def sql(self, query: str, **options: Any) -> duckdb.DuckDBPyRelation:
        self._fetch(query)
        return self._con.sql(query, **options)

    def _fetch(self, query: str) -> None:
        for name in [name for name in self._waiting if name in query.lower()]:
            if not warehouse.add_view(self._con, name, self._waiting[name]()):
                raise WarehouseError(_ANOTHER_VERSION)
            del self._waiting[name]

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_: object) -> None:
        self._con.close()


# --- what the dataset holds -----------------------------------------------------------------------------------------


def _now(lake: Lake) -> _State:
    """The state of the dataset, looked at again when it is older than LOOK_AGAIN_AFTER. Without a connection, the one
    seen last, and it says so."""
    with _one_at_a_time:
        at, state = _looked.get(lake.root, (0.0, None))
        if state and time.monotonic() - at < LOOK_AGAIN_AFTER:
            return state
        last = _last(lake)
        try:
            state = _look(lake, last)
        except HubError as e:
            if not last:
                raise
            state = replace(
                last, note=f"as it was on {last.looked_at[:16]} UTC, since the dataset did not answer: {e}"
            )
        _looked[lake.root] = (time.monotonic(), state)
        return state


def _look(lake: Lake, last: _State | None) -> _State:
    held = lake.look()
    if last and (last.held.dataset, last.held.commit) == (held.dataset, held.commit):
        manifest = last.manifest
    else:
        manifest = _manifest(lake, held)
    state = _State(held, manifest, settings.utcnow().isoformat())
    kept = {
        "dataset": held.dataset, "commit": held.commit, "private": held.private, "files": sorted(held.files),
        "manifest": manifest, "looked_at": state.looked_at,
    }  # fmt: skip
    partial_file = _folder(lake) / "state.partial"
    partial_file.write_text(json.dumps(kept), encoding="utf-8")
    partial_file.replace(_folder(lake) / "state.json")
    return state


def _last(lake: Lake) -> _State | None:
    try:
        kept = json.loads((_folder(lake) / "state.json").read_text(encoding="utf-8"))
        held = Held(kept["dataset"], kept["commit"], kept["private"], dict.fromkeys(kept["files"]))
        found = _State(held, kept["manifest"], kept["looked_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return found if held.dataset == lake.remote else None


def _manifest(lake: Lake, held: Held) -> Mapping[str, Any]:
    file = lake.fetch(MANIFEST, held, _folder(lake) / "arriving")
    try:
        manifest = json.loads(file.read_text(encoding="utf-8"))
        manifest = {
            **manifest,
            "as_of": str(manifest["as_of"]),
            "tables": {
                name: {**table, "sha256": str(table["sha256"])} for name, table in manifest["tables"].items()
            },
        }
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise WarehouseError(
            f"{held.dataset} holds no finished tables that can be read: run `wine-registry sync` where the lake is"
        ) from e
    return manifest


def _table(lake: Lake, state: _State, name: str) -> Path:
    """The file of a table: the one here that has the checksum in the manifest, or else the dataset's, checked."""
    if name not in state.manifest["tables"]:
        raise WarehouseError(_ANOTHER_VERSION)
    sha256 = state.manifest["tables"][name]["sha256"]
    kept = _folder(lake) / f"{name}-{sha256[:16]}.parquet"
    with _one_at_a_time:
        for path in (kept, lake.root / "warehouse" / f"{name}.parquet"):
            if path.is_file() and _checksum(path, path.stat().st_mtime_ns) == sha256:
                return path
        file = lake.fetch(f"warehouse/{name}.parquet", state.held, _folder(lake) / "arriving")
        if warehouse.file_sha256(file) != sha256:
            file.unlink(missing_ok=True)
            raise HubError(
                f"{name} did not arrive as the dataset's {MANIFEST} describes it, so it was not used: ask again"
            )
        file.replace(kept)
        for older in _folder(lake).glob(f"{name}-*.parquet"):
            if older != kept:
                with suppress(OSError):  # in use by another program
                    older.unlink()
        return kept


@cache
def _checksum(path: Path, _changed: int) -> str:
    """Of a file that is read again and again, worked out once for as long as it does not change."""
    return warehouse.file_sha256(path)


def _folder(lake: Lake) -> Path:
    folder = lake.root / ".build" / "finished"
    folder.mkdir(parents=True, exist_ok=True)
    return folder
