"""The builds of the tables that are on this computer: a folder each, and which of them is in use.

    <lake>/.build/builds/<id>/                  the marts, the queries and the manifest of one build, never changed
    <lake>/.build/builds/in_use.json            the one in use, and the one before it
    <lake>/.build/builds/made_last              the one that dbt made last here
    <lake>/warehouse/, <lake>/manifest.json     the same files under a second name

A build is written beside the one in use, which changes with one small file. Whoever asks holds one folder until the
answer is there, so no question reads two builds; a folder that nobody holds goes, but for the three that
are named there.

The second names are what a sync sends, and what a program from before the folders reads and writes. Tables that such a
program made, or that came with a copy of the lake, are taken into a folder when they are first read.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import threading
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .lake import MANIFEST, Lake

QUERIES = "queries"  # the folder that covenant writes them into, and their part of `outputs` in the manifest
_TABLES = "warehouse"
_IN_USE = "in_use.json"
_MADE_LAST = "made_last"  # by itself, since only a build writes it, and a reader may point to tables it found
_AGAIN = 20  # times, a twentieth of a second apart, while another program puts its tables in place


@dataclass(frozen=True)
class Build:
    folder: Path
    manifest: Mapping[str, Any]

    def table(self, name: str) -> Path:
        return self.folder / f"{name}.parquet"

    @property
    def queries(self) -> Mapping[str, str]:
        """The queries that it can be asked with, each with its checksum."""
        return queries_of(self.manifest)


def queries_of(manifest: Mapping[str, Any]) -> Mapping[str, str]:
    """None in a manifest of a version from before them."""
    return dict((manifest.get("outputs") or {}).get(QUERIES) or {})


@contextmanager
def in_use(lake: Lake) -> Iterator[Build | None]:
    """The build to read now, which stays until it is let go of, whatever is built meanwhile. None when there is none."""
    held = hold(lake)
    try:
        yield held and held[0]
    finally:
        if held:
            os.close(held[1])


def hold(lake: Lake) -> tuple[Build, int] | None:
    """The build in use, and the open file that holds it. Closing that lets go of it."""
    for _ in range(_AGAIN):
        folder = _now(lake) or _of_another_version(lake)
        if folder is None:
            if not (lake.root / _TABLES).is_dir():
                return None
            time.sleep(0.05)
            continue
        with suppress(FileNotFoundError):
            handle = os.open(folder, os.O_RDONLY)
            fcntl.flock(handle, fcntl.LOCK_SH)
            if manifest := _read(folder / MANIFEST):  # else it was cleared away before it was held
                return Build(folder, manifest), handle
            os.close(handle)
    return None


def folder_of(lake: Lake) -> Path:
    folder = lake.root / ".build" / "builds"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)  # the tables are the cellar, so nobody else on this computer reads them
    return folder


def put_in_use(lake: Lake, folder: Path, *, made_now: bool) -> None:
    """Let every question from now on read this build, and clear away the ones that nobody holds or may go back to.

    When this is cut short, the build is in use and lacks its second names: `is_whole` says so.
    """
    named = _pointed_at(lake)
    before = named.get("in_use") if named.get("in_use") != folder.name else named.get("before")
    # Without a manifest a program from before the folders waits, and does not read tables of two builds.
    (lake.root / MANIFEST).unlink(missing_ok=True)
    _point(lake, folder.name, before, left=None if made_now else named.get("in_use"))
    if made_now:
        _put(folder_of(lake) / _MADE_LAST, folder.name)
    _name_again(lake, folder)
    _clear(lake)


def is_whole(lake: Lake) -> bool:
    """Whether the build in use has its second names."""
    manifest = _read(lake.root / MANIFEST)
    return manifest is not None and all((lake.root / name).exists() for name in _second_names(manifest))


def the_one_before(lake: Lake) -> Build | None:
    """The build that was in use before this one, if it is still here."""
    return _named(lake, _pointed_at(lake).get("before"))


def left(lake: Lake) -> Build | None:
    """The build that somebody went back from to the one in use. None when the one in use was put there by a build."""
    return _named(lake, _pointed_at(lake).get("left"))


def made_last(lake: Lake) -> Build | None:
    """The build that dbt made last here, which need not be the one in use."""
    return _named(lake, _made_last(lake))


def _made_last(lake: Lake) -> str | None:
    with suppress(FileNotFoundError):
        return (folder_of(lake) / _MADE_LAST).read_text(encoding="utf-8")
    return None


def _named(lake: Lake, name: str | None) -> Build | None:
    folder = folder_of(lake) / name if name else None
    manifest = _read(folder / MANIFEST) if folder else None
    return Build(folder, manifest) if folder and manifest else None


def link(there: Path, name: Path) -> None:
    """Give a file a second name, in place of what had it. It takes no room, and the file stays when either name goes."""
    aside = _aside(name)
    try:
        os.link(there, aside)
    except OSError:
        shutil.copyfile(there, aside)
    aside.replace(name)
    aside.unlink(missing_ok=True)  # when both were the same file already, nothing was moved


# --- which one ------------------------------------------------------------------------------------------------------


def _now(lake: Lake) -> Path | None:
    """The folder in use, unless the lake's own manifest is of other tables than these."""
    name = _pointed_at(lake).get("in_use")
    folder = folder_of(lake) / name if name else None
    if folder is None or not (folder / MANIFEST).is_file():
        return None
    try:
        own = (lake.root / MANIFEST).read_bytes()
    except FileNotFoundError:  # it is being replaced, unless somebody removed the tables with it
        return folder if (lake.root / _TABLES).is_dir() else None
    return folder if own == (folder / MANIFEST).read_bytes() else None


def _of_another_version(lake: Lake) -> Path | None:
    """Take the tables under the second names into a folder. None while they are not all there."""
    try:
        text = (lake.root / MANIFEST).read_bytes()
        names = _second_names(json.loads(text))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    folder = folder_of(lake) / f"taken-{hashlib.sha256(text).hexdigest()[:12]}"
    if not (folder / MANIFEST).is_file():
        aside = _aside(folder)
        aside.mkdir()
        with _held(aside):
            try:
                for name in names:
                    _linked(lake.root / name, aside / Path(name).relative_to(_TABLES))
                if (lake.root / MANIFEST).read_bytes() != text:  # a build replaced them on the way
                    raise FileNotFoundError
                (aside / MANIFEST).write_bytes(text)
                aside.rename(folder)
            except OSError:
                shutil.rmtree(aside, ignore_errors=True)
                if not (folder / MANIFEST).is_file():  # nor did another program do it meanwhile
                    return None
    if now := _now(lake):  # a build went live meanwhile, and says itself which one was before it
        return now
    _point(lake, folder.name, _pointed_at(lake).get("in_use"))
    return folder


def _second_names(manifest: Mapping[str, Any]) -> list[str]:
    return [
        *(f"{_TABLES}/{name}.parquet" for name in manifest["tables"]),
        *(f"{_TABLES}/{QUERIES}/{name}.json" for name in queries_of(manifest)),
    ]


def _name_again(lake: Lake, folder: Path) -> None:
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    names = _second_names(manifest)
    for name in names:
        _linked(folder / Path(name).relative_to(_TABLES), lake.root / name)
    for path in (lake.root / _TABLES).rglob("*"):
        if path.is_file() and path.relative_to(lake.root).as_posix() not in names:
            path.unlink()
    link(folder / MANIFEST, lake.root / MANIFEST)


def _linked(there: Path, name: Path) -> None:
    name.parent.mkdir(parents=True, exist_ok=True)
    link(there, name)


def _pointed_at(lake: Lake) -> Mapping[str, str | None]:
    return _read(folder_of(lake) / _IN_USE) or {}


def _point(lake: Lake, name: str, before: str | None, left: str | None = None) -> None:
    _put(folder_of(lake) / _IN_USE, json.dumps({"in_use": name, "before": before, "left": left}))


def _put(path: Path, text: str) -> None:
    aside = _aside(path)
    aside.write_text(text, encoding="utf-8")
    aside.replace(path)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def _aside(path: Path) -> Path:
    return path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}")


# --- what goes ------------------------------------------------------------------------------------------------------


@contextmanager
def _held(folder: Path) -> Iterator[None]:
    handle = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_SH)
        yield
    finally:
        os.close(handle)


def _clear(lake: Lake) -> None:
    """Remove the builds that nobody reads, but for the ones that are named."""
    stay: Collection[str | None] = {*_pointed_at(lake).values(), _made_last(lake)}
    folders: Sequence[Path] = [p for p in folder_of(lake).iterdir() if p.is_dir() and p.name not in stay]
    for folder in folders:
        with suppress(FileNotFoundError):
            handle = os.open(folder, os.O_RDONLY)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                (folder / MANIFEST).unlink(missing_ok=True)  # first: what is cut short here is no build
                shutil.rmtree(folder)
            except BlockingIOError:  # somebody reads it; the next build clears it
                continue
            finally:
                os.close(handle)
