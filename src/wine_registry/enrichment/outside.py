"""Outside data, stored once: each file as its publisher sent it, in the lake and so in the owner's dataset.

catalog/<source>.yaml names the files of a source by their checksums and how they are read. Everything after that is
made from the stored files, so another way of reading them is a new build and never a download. A publisher is asked by
`refresh` alone, for a file that neither this computer nor the dataset has, and its answer is stored for good.

Of a file with a `cut` a smaller table is stored in its place, with the checksum of the file and the query.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import uuid
import warnings
import zipfile
from collections.abc import Mapping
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
    if lake.remote:
        lake.pull(OUTSIDE, lake.folder(LINES))
    return {source: bool(records(lake, source)) for source in sources()}


def refresh(lake: Lake, source: str, folder: Path | None = None) -> dict[str, str]:
    """Store the files of a source that are not stored yet; returns what was done for each.

    The dataset is asked first. Then a file is taken from `folder`, when one is given, else from its publisher.
    """
    spec = entry(source)
    if lake.remote:
        lake.pull(OUTSIDE, lake.folder(LINES))
    done = {}
    for name, line in stored(lake, source).items():
        if line:
            done[name] = "was stored already"
            continue
        file = spec["source"]["files"][name]
        with tempfile.TemporaryDirectory(dir=_work(lake)) as work:
            if folder:
                sent, when = _on_disk(folder, file, name), None
            else:
                sent, when = download(file, Path(work)), settings.utcnow()
            _store(lake, spec, name, sent, when, Path(work))
        done[name] = f"stored, from {folder or file['url']}"
    return done


def _store(
    lake: Lake,
    spec: Mapping[str, Any],
    name: str,
    sent: Path,
    when: datetime | None,
    work: Path,
) -> None:
    """The file first and its line after it: a line never names a file that is not there."""
    file = spec["source"]["files"][name]
    kept, cut, query = sent, {}, _cut_query(name, file)
    if query:
        kept = work / "cut.csv"
        _copy(str(_cut_query(name, file, _unpacked(sent, file, work))), kept, "FORMAT csv, HEADER")
        cut = {
            "cut_from_sha256": file["sha256"],
            "cut_from_size": sent.stat().st_size,
            "cut_query": query,
        }
    line = {
        "record_id": str(uuid.uuid4()),
        "source": spec["id"],
        "sha256": lake.put_outside(kept.read_bytes()),
        "size": kept.stat().st_size,
        "url": file["url"],
        "retrieved_at": when,
        "licence": spec["licence"]["id"],
        "version": spec["version"],
        "recorded_at": settings.utcnow(),
    }
    lake.append(LINES, [line | cut])


def _on_disk(folder: Path, file: Mapping[str, Any], name: str) -> Path:
    for path in sorted(p for p in folder.iterdir() if p.is_file()):
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() == file["sha256"]:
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
    """Made once for the same files and the same way of reading them. The files are checked when they are read."""
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=_work(lake)) as work:
        parts = []
        for name, line in lines.items():
            path = lake.outside(line["sha256"])
            file = spec["source"]["files"][name]
            held = path if line["cut_query"] else _unpacked(path, file, Path(work))
            parts.append(f"(FROM {_way(line, file).replace('{file}', contracts.literal(str(held)))})")
        made = Path(work) / out.name
        together = " UNION ALL BY NAME ".join(parts)
        try:
            _copy(
                f"SELECT CAST(COLUMNS(*) AS VARCHAR) FROM ({together})",
                made,
                "FORMAT parquet, COMPRESSION zstd",
            )
        except duckdb.Error as e:
            raise EnrichmentError(
                f"{spec['id']}: the files are not in the shape catalog/{spec['id']}.yaml says: {e}"
            ) from e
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
            **{key: line[key] for key in ("sha256", "size", "url", "retrieved_at", "cut_from_sha256")},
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


def _work(lake: Lake) -> Path:
    work = lake.root / ".build"
    work.mkdir(parents=True, exist_ok=True)
    return work
