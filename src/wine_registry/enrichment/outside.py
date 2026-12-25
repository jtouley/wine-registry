"""Outside data, stored once: each file as its publisher sent it, in the lake and so in the owner's dataset.

catalog/<source>.yaml names the files of a source by their checksums and how they are read. Everything after that is
made from the stored files, so another way of reading them is a new build. A publisher is asked by `refresh` alone, for
a file that neither this computer nor the dataset has, and its answer is stored for good.

Of a file with a `cut` a smaller table is stored in its place, with the checksum of the file and the query. Only another
`cut` needs the file itself again.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import sys
import tempfile
import uuid
import warnings
import zipfile
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pyarrow.parquet as pq

from .. import contracts, settings
from ..lake import OUTSIDE, SNAPSHOTS, Lake
from . import LIMITED, EnrichmentError, SnapshotWarning

LINES = "raw_outside_files"
READ_CUT = "read_csv({file}, header=true, all_varchar=true)"


def sources() -> tuple[str, ...]:
    """Every source of the catalog, by id."""
    return tuple(sorted(path.stem for path in settings.CATALOG.glob("*.yaml")))


def entry(source: str) -> Mapping[str, Any]:
    if source not in sources():
        raise EnrichmentError(f"no source called {source!r}: {', '.join(sources())}")
    return settings.read_yaml(settings.CATALOG / f"{source}.yaml")


def problems(source: str) -> list[str]:
    """What is wrong with the entry of a source: its licence, or which of its files are read for which contract."""
    where, spec = f"catalog/{source}.yaml", entry(source)
    named = spec.get("contracts") or {}
    read, files = sorted(file for some in named.values() for file in some), sorted(spec["source"]["files"])
    said = [
        f"{where} names contracts/outside/{c}.odcs.yaml, which is not there"
        for c in named
        if not (settings.CONTRACTS / f"outside/{c}.odcs.yaml").exists()
    ]
    if source not in named:
        said.append(
            f"{where}: contracts names none of the source's own name, which says how many rows it has"
        )
    if read != files:
        said.append(f"{where}: contracts has to name each file once: {files}, not {read}")
    return [*_licence_problems(source), *said]


def _licence_problems(source: str) -> list[str]:
    licence = entry(source).get("licence")
    said = licence if isinstance(licence, Mapping) else {}
    return [
        f"catalog/{source}.yaml: licence.{key} is not stated, and without a stated licence nothing is stored"
        for key in ("id", "name", "stated_at")
        if str(said.get(key) or "unknown").strip().casefold() == "unknown"
    ]


def check(names: Iterable[str]) -> None:
    """Raises for a source that is not in the catalog, or whose licence is not stated. Nobody is asked."""
    if found := [problem for name in names for problem in _licence_problems(name)]:
        raise EnrichmentError("; ".join(found))


# --- what is stored -------------------------------------------------------------------------------------------------


def stored(lake: Lake, source: str) -> dict[str, dict[str, Any] | None]:
    """The files of a source by name, each with its latest line, or None when the lake does not have it."""
    lines = [line for line in lake.rows(LINES) if line["source"] == source]
    lines.sort(key=lambda line: line["recorded_at"])
    # By the publisher's file, and for a cut the query as well: another cut of the same file is another table.
    kept = {
        (line["cut_from_sha256"] or line["sha256"], line["cut_query"]): line
        for line in lines
        if lake.has_outside(line["sha256"])
    }
    files = entry(source)["source"]["files"].items()
    return {name: kept.get((file["sha256"], _cut_query(name, file))) for name, file in files}


def _cut_query(name: str, file: Mapping[str, Any], path: Path | None = None) -> str | None:
    """The whole query, so that whoever has the publisher's file can make the cut again. None for a file kept as sent."""
    if "cut" not in file:
        return None
    read = file["read"].replace("{file}", contracts.literal(str(path or file.get("member", "file"))))
    return f"WITH {name} AS (FROM {read}) {file['cut']}"


def fetch(lake: Lake) -> dict[str, bool]:
    """Bring the outside files of the owner's dataset, and ask nobody else; says of each source whether it is here."""
    _bring(lake)
    return {source: all(stored(lake, source).values()) for source in sources()}


def _bring(lake: Lake) -> None:
    """What the dataset has of the outside files. A damaged one here is told first: it would pass for a stored one."""
    lake.check_outside()
    if lake.remote:
        for note in lake.pull(OUTSIDE, lake.folder(LINES)).notes:
            print(note, file=sys.stderr)


def refresh(lake: Lake, source: str, folder: Path | None = None) -> dict[str, str]:
    """Store the files of a source that are not stored yet; returns what was done for each.

    The dataset is asked first. Then a file is taken from `folder`, when one is given, else from its publisher.
    """
    check([source])
    spec = entry(source)
    done = {}
    with _alone(lake):
        _bring(lake)
        for name, line in stored(lake, source).items():
            if line:
                done[name] = "was stored already"
                continue
            file = spec["source"]["files"][name]
            sent, when, where = _sent(lake, name, file, folder)
            _store(lake, spec, name, sent, when)
            _arrived(lake, file).unlink(missing_ok=True)
            done[name] = f"stored, from {where}"
    return done


@contextmanager
def _alone(lake: Lake) -> Iterator[None]:
    """One refresh at a time for a lake: a second one waits, and then finds stored what the first one asked for."""
    with (_work(lake) / "outside.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)  # the system lets go of it when its holder ends, however that ends
        yield


def _arrived(lake: Lake, file: Mapping[str, Any]) -> Path:
    """Where a download waits until it is stored, so that a refresh that stops in between need not ask again."""
    return _work(lake) / "arrived" / str(file["sha256"])


def _sent(
    lake: Lake, name: str, file: Mapping[str, Any], folder: Path | None
) -> tuple[Path, datetime | None, str]:
    """A file as its publisher sent it, when that was, and where it was found. The publisher is asked last."""
    if "cut" not in file and lake.has_outside(file["sha256"]):
        return lake.outside(file["sha256"]), None, "the lake, where only its line was missing"
    if folder:
        return _on_disk(folder, file, name), None, str(folder)
    arrived = _arrived(lake, file)
    if arrived.exists() and _sha256(arrived) == file["sha256"]:
        return arrived, None, "an earlier download"
    with tempfile.TemporaryDirectory(dir=_work(lake)) as work:
        sent, when = download(file, Path(work)), settings.utcnow()
        arrived.parent.mkdir(exist_ok=True)
        return sent.replace(arrived), when, file["url"]


def _store(lake: Lake, spec: Mapping[str, Any], name: str, sent: Path, when: datetime | None) -> None:
    """The file first and its line after it: a line never names a file that is not there."""
    file = spec["source"]["files"][name]
    cut, query = {}, _cut_query(name, file)
    if query:
        with tempfile.TemporaryDirectory(dir=_work(lake)) as work, _in_shape(spec["id"]):
            made = Path(work) / "cut.csv"
            _copy(str(_cut_query(name, file, _unpacked(sent, file, Path(work)))), made, "FORMAT csv, HEADER")
            data = made.read_bytes()
        cut = {
            "cut_from_sha256": file["sha256"],
            "cut_from_size": sent.stat().st_size,
            "cut_query": query,
        }
    else:
        data = sent.read_bytes()
        if hashlib.sha256(data).hexdigest() != file["sha256"]:
            raise EnrichmentError(f"{name}: {sent} changed while it was read; nothing was stored")
    line = {
        "record_id": str(uuid.uuid4()),
        "source": spec["id"],
        "sha256": lake.put_outside(data),
        "size": len(data),
        "url": file["url"],
        "retrieved_at": when,
        "licence": spec["licence"]["id"],
        "version": spec["version"],
        "recorded_at": settings.utcnow(),
    }
    lake.append(LINES, [line | cut])


def _on_disk(folder: Path, file: Mapping[str, Any], name: str) -> Path:
    for path in sorted(p for p in folder.iterdir() if p.is_file()):
        if _sha256(path) == file["sha256"]:
            return path
    raise EnrichmentError(f"{name}: no file in {folder} has the checksum {file['sha256']}")


def download(file: Mapping[str, Any], folder: Path) -> Path:
    """Stream a file of a publisher into `folder` and check it against its checksum."""
    url, path, digest = file["url"], folder / file["sha256"], hashlib.sha256()
    try:
        with (
            httpx.stream(
                "GET", url, headers={"User-Agent": settings.USER_AGENT}, follow_redirects=True, timeout=60
            ) as response,
            path.open("wb") as out,
        ):
            response.raise_for_status()
            for chunk in response.iter_bytes(1 << 20):
                digest.update(chunk)
                out.write(chunk)
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        raise EnrichmentError(
            f"{url} answered {status}{f'. The site {LIMITED}' if status == 429 else ''}"
        ) from e
    except httpx.HTTPError as e:
        raise EnrichmentError(f"{url} could not be downloaded ({type(e).__name__}); try again") from e
    if digest.hexdigest() != file["sha256"]:
        raise EnrichmentError(
            f"{url}: the checksum is not the pinned one. The file changed, or a page was sent in its place."
            " Nothing was stored; check the source before changing the pin in catalog/."
        )
    return path


# --- what is read ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Records:
    """The raw records one contract of contracts/outside describes: every value as text, none changed."""

    path: Path  # Parquet
    pin: str  # changes with what the records hold; another address of the same file changes nothing
    files: tuple[str, ...]  # checksums of the stored files they were read from
    when: datetime  # the latest of them was sent, or stored when nobody noted that


def records(lake: Lake, source: str) -> dict[str, Records]:
    """The raw records of a source, for each of its contracts.

    Empty when the lake does not have all its files. That is quiet for a source that was never fetched; one the lake
    has in another version only is left out with a warning.
    """
    lines = {name: line for name, line in stored(lake, source).items() if line}
    spec = entry(source)
    if len(lines) == len(spec["source"]["files"]):
        return {
            contract: _made(lake, spec, contract, {name: lines[name] for name in files})
            for contract, files in spec["contracts"].items()
        }
    if others := _other_versions(lake, source):
        warnings.warn(
            f"{source} is left out: catalog/{source}.yaml names files the lake does not have; it has"
            f" {', '.join(others)}. Run `wine-registry refresh {source}`, then build again.",
            SnapshotWarning,
            stacklevel=2,
        )
    return {}


def _other_versions(lake: Lake, source: str) -> list[str]:
    old = [p.name for p in (lake.root / SNAPSHOTS).glob("*.parquet") if p.stem.partition("-")[0] == source]
    return sorted({*old, *(line["sha256"] for line in lake.rows(LINES) if line["source"] == source)})


def _made(
    lake: Lake, spec: Mapping[str, Any], contract: str, lines: Mapping[str, Mapping[str, Any]]
) -> Records:
    """Made once for the same files and the same way of reading them. The files are checked before they are read."""
    pin = _pin(spec, lines)
    path = _work(lake) / "outside" / f"{contract}-{pin}.parquet"
    if not path.exists():
        _read(lake, spec, lines, path)
        for older in path.parent.glob(f"{contract}-*.parquet"):
            if older != path:
                older.unlink(missing_ok=True)
    sent = (datetime.fromisoformat(line["retrieved_at"] or line["recorded_at"]) for line in lines.values())
    return Records(path, pin, tuple(line["sha256"] for line in lines.values()), max(sent))


def _read(lake: Lake, spec: Mapping[str, Any], lines: Mapping[str, Mapping[str, Any]], out: Path) -> None:
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=_work(lake)) as work, _in_shape(spec["id"]):
        parts = []
        for name, line in lines.items():
            path = lake.outside(line["sha256"])
            file = spec["source"]["files"][name]
            held = path if line["cut_query"] else _unpacked(path, file, Path(work))
            parts.append(f"(FROM {_way(line, file).replace('{file}', contracts.literal(str(held)))})")
        made = Path(work) / out.name
        together = " UNION ALL BY NAME ".join(parts)
        _copy(
            f"SELECT CAST(COLUMNS(*) AS VARCHAR) FROM ({together})", made, "FORMAT parquet, COMPRESSION zstd"
        )
        made.replace(out)


def _way(line: Mapping[str, Any], file: Mapping[str, Any]) -> str:
    return READ_CUT if line["cut_query"] else file["read"]


def _pin(spec: Mapping[str, Any], lines: Mapping[str, Mapping[str, Any]]) -> str:
    read = {name: [line["sha256"], _way(line, spec["source"]["files"][name])] for name, line in lines.items()}
    return hashlib.sha256(json.dumps(read, sort_keys=True).encode()).hexdigest()[:12]


def provenance(lake: Lake, source: str) -> dict[str, Any] | None:
    """What manifest.json says of a source that is read: where its files came from, when, and under which licence."""
    made = records(lake, source)
    if not made:
        return None
    spec = entry(source)
    lines = {name: line for name, line in stored(lake, source).items() if line}
    files = [
        {
            "role": "cut" if line["cut_query"] else "original",
            **{key: line[key] for key in ("sha256", "size", "url", "cut_from_sha256")},
            "retrieved_at": line["retrieved_at"] and f"{line['retrieved_at']}+00:00",
        }
        for line in lines.values()
    ]
    return {
        "title": spec["title"],
        "url": spec["source"]["landing_url"],
        "licence": spec["licence"]["name"],
        "attribution": spec["citation"],
        "pin": _pin(spec, lines),
        "retrieved_at": max((str(f["retrieved_at"]) for f in files if f["retrieved_at"]), default=None),
        "rows": pq.read_metadata(made[source].path).num_rows,
        "files": files,
    }


# --- files ----------------------------------------------------------------------------------------------------------


@contextmanager
def _in_shape(source: str) -> Iterator[None]:
    """One error for a file that has not the form its entry says: no zip, no such member, other columns."""
    try:
        yield
    except (duckdb.Error, zipfile.BadZipFile, KeyError) as e:
        raise EnrichmentError(
            f"{source}: the files are not in the shape catalog/{source}.yaml says: {e}"
        ) from e


def _unpacked(path: Path, file: Mapping[str, Any], work: Path) -> Path:
    """The file DuckDB reads: the one stored, or its member when the publisher sent a zip."""
    if "member" not in file:
        return path
    inner = work / f"{file['sha256']}-member{Path(file['member']).suffix}"
    with zipfile.ZipFile(path) as archive, archive.open(file["member"]) as packed, inner.open("wb") as out:
        shutil.copyfileobj(packed, out, 1 << 20)
    return inner


def _copy(query: str, out: Path, form: str) -> None:
    with duckdb.connect() as con:
        con.execute(f"COPY ({query}) TO {contracts.literal(str(out))} ({form})")


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _work(lake: Lake) -> Path:
    work = lake.root / ".build"
    work.mkdir(parents=True, exist_ok=True)
    return work
