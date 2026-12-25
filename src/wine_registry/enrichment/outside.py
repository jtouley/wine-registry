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
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
import httpx

from .. import contracts, settings
from ..lake import OUTSIDE, SNAPSHOTS, Lake
from . import LIMITED, EnrichmentError, SnapshotWarning

LINES = "raw_outside_files"
READ_CUT = "read_csv({file}, header=true)"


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
        lake.pull(OUTSIDE, lake.folder(LINES), SNAPSHOTS)
    return {source: _table(lake, source) is not None for source in sources()}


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


def table(lake: Lake, source: str) -> Path | None:
    """The source as one Parquet file, made from its stored files; None when the lake does not have them all.

    A snapshot from before the files were stored is read in their place while they are missing. Quiet when the source
    was never fetched; a source the lake has in another version only is left out with a warning.
    """
    found = _table(lake, source)
    if found is None and (others := _other_versions(lake, source)):
        warnings.warn(
            f"{source} is left out: catalog/{source}.yaml names files the lake does not have; it has"
            f" {', '.join(others)}. Run `wine-registry refresh {source}`, then build again.",
            SnapshotWarning,
            stacklevel=2,
        )
    return found


def _table(lake: Lake, source: str) -> Path | None:
    files = {name: line for name, line in stored(lake, source).items() if line}
    if len(files) == len(entry(source)["source"]["files"]):
        return _made(lake, source, files)
    older = snapshot_path(lake, source)
    return older if older and older.exists() else None


def snapshot_path(lake: Lake, source: str) -> Path | None:
    """The table of a source from before its files were stored, for one that is that old."""
    name = entry(source).get("snapshot")
    return lake.root / SNAPSHOTS / name if name else None


def _other_versions(lake: Lake, source: str) -> list[str]:
    old = [p.name for p in (lake.root / SNAPSHOTS).glob("*.parquet") if p.stem.partition("-")[0] == source]
    return sorted({*old, *(line["sha256"] for line in lake.rows(LINES) if line["source"] == source)})


def _made(lake: Lake, source: str, lines: Mapping[str, Mapping[str, Any]]) -> Path:
    """Made once for the same files and the same way of reading them. The files are checked when they are read."""
    spec = entry(source)
    out = _work(lake) / "outside" / f"{source}-{_pin(spec, lines)[:12]}.parquet"
    if out.exists():
        return out
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=_work(lake)) as work:
        parts = []
        for name, line in lines.items():
            path = lake.outside(line["sha256"])
            file = spec["source"]["files"][name]
            read = READ_CUT if line["cut_query"] else file["read"]
            held = path if line["cut_query"] else _unpacked(path, file, Path(work))
            parts.append(f"{name} AS (FROM {read.replace('{file}', contracts.literal(str(held)))})")
        made = Path(work) / out.name
        try:
            _copy(f"WITH {', '.join(parts)} {spec['table']}", made, "FORMAT parquet, COMPRESSION zstd")
        except duckdb.Error as e:
            raise EnrichmentError(
                f"{source}: the files are not in the shape catalog/{source}.yaml says: {e}"
            ) from e
        made.replace(out)
        for older in out.parent.glob(f"{source}-*.parquet"):
            if older != out:
                older.unlink(missing_ok=True)
    return out


def _pin(spec: Mapping[str, Any], lines: Mapping[str, Mapping[str, Any]]) -> str:
    """Changes with what the table holds. Another address of the same file changes nothing."""
    files = spec["source"]["files"]
    read = {name: [line["sha256"], files[name]["read"]] for name, line in lines.items()}
    return hashlib.sha256(json.dumps([read, spec["table"]], sort_keys=True).encode()).hexdigest()


def provenance(lake: Lake, source: str) -> dict[str, Any] | None:
    """What manifest.json says of a source that is read: where its files came from, when, and under which licence."""
    path = _table(lake, source)
    if path is None:
        return None
    spec = entry(source)
    lines = [line for line in stored(lake, source).values() if line]
    files = [
        {
            "role": "cut" if line["cut_query"] else "original",
            **{key: line[key] for key in ("sha256", "size", "url", "retrieved_at", "cut_from_sha256")},
        }
        for line in lines
    ]
    if path.parent.name != "outside":
        files = [{"role": "snapshot", "name": path.name, "size": path.stat().st_size}]
    with duckdb.connect() as con:
        [(rows,)] = con.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchall()
    return {
        "title": spec["title"],
        "url": spec["source"]["landing_url"],
        "licence": spec["licence"]["name"],
        "attribution": spec["citation"],
        "pin": path.stem.rpartition("-")[2],
        "retrieved_at": max((str(f["retrieved_at"]) for f in files if f.get("retrieved_at")), default=None),
        "rows": rows,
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
