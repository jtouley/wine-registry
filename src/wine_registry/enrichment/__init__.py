"""Outside sources: pinned downloads kept in the lake, and Vivino through a paid catalogue.

A pinned source is described in config/corpora.yaml: its files with their SHA-256, how DuckDB reads them, and the query
that makes the snapshot. A file whose checksum differs is never stored.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import warnings
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import duckdb
import httpx

from .. import contracts, settings
from ..lake import Lake

HUGGING_FACE = "https://huggingface.co/"


class EnrichmentError(ValueError):
    """An outside source that cannot be used as asked; the message says what to do."""


class SnapshotWarning(UserWarning):
    """A source is left out because the lake has it in another version only."""


def snapshot_path(lake: Lake, name: str) -> Path:
    """Where the version that config/corpora.yaml names belongs. A new pin is a new file: raw/ only gains files."""
    return lake.root / "raw" / "external_snapshots" / f"{name}-{_pin(_spec(name))[:12]}.parquet"


def stored_snapshot(lake: Lake, name: str) -> Path | None:
    """The snapshot to read, or None when the lake does not have the version that config/corpora.yaml names.

    Quiet when the source was never fetched. Another version is never read in its place, but it is warned about.
    """
    path = snapshot_path(lake, name)
    if path.exists():
        return path
    others = sorted(p.name for p in path.parent.glob("*.parquet") if p.stem.partition("-")[0] == name)
    if others:
        warnings.warn(
            f"{name} is left out: config/corpora.yaml names {path.name}, and the lake has only {', '.join(others)}."
            " Run `wine-registry fetch`, then build again.",
            SnapshotWarning,
            stacklevel=2,
        )
    return None


def fetch_snapshot(lake: Lake, name: str) -> int:
    """Download the pinned files of a source and store them as one Parquet file, once; returns its row count."""
    out, spec = snapshot_path(lake, name), _spec(name)
    if out.exists():
        return _count(out)
    work = lake.root / ".build"
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as folder, duckdb.connect() as con:
        for table, source in spec["tables"].items():
            files = [str(download(file, Path(folder))) for file in source["files"]]
            listed = "[" + ", ".join(contracts.literal(f) for f in files) + "]"
            con.execute(f"CREATE VIEW {table} AS SELECT * FROM {source['read'].replace('{files}', listed)}")
        made = Path(folder) / out.name
        try:
            con.execute(
                f"COPY ({spec['snapshot']}) TO {contracts.literal(str(made))} (FORMAT parquet, COMPRESSION zstd)"
            )
        except duckdb.Error as e:
            raise EnrichmentError(
                f"{name}: the files are not in the shape config/corpora.yaml says: {e}"
            ) from e
        out.parent.mkdir(parents=True, exist_ok=True)
        made.rename(out)
    return _count(out)


def download(file: Mapping[str, Any], folder: Path) -> Path:
    """Stream one file into `folder`, check it against its SHA-256, and unpack it when a zip member is named."""
    url, want = file["url"], file["sha256"]
    path = folder / want
    digest = hashlib.sha256()
    try:
        with (
            httpx.stream("GET", url, headers=_headers(url), follow_redirects=True, timeout=60) as response,
            path.open("wb") as out,
        ):
            response.raise_for_status()
            for chunk in response.iter_bytes(1 << 20):
                digest.update(chunk)
                out.write(chunk)
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        hint = (
            "; it limits how often it answers, so wait, or set HF_TOKEN for Hugging Face"
            if status == 429
            else ""
        )
        raise EnrichmentError(f"{url} answered {status}{hint}") from e
    except httpx.HTTPError as e:
        raise EnrichmentError(f"{url} could not be downloaded ({type(e).__name__}); try again") from e
    if digest.hexdigest() != want:
        raise EnrichmentError(
            f"{url}: the checksum is not the pinned one. The file changed, or a page was sent in its place."
            " Nothing was stored; check the source before changing the pin in config/corpora.yaml."
        )
    if "member" not in file:
        return path
    unpacked = folder / f"{want}.member"
    with zipfile.ZipFile(path) as archive, archive.open(file["member"]) as inner, unpacked.open("wb") as out:
        shutil.copyfileobj(inner, out, 1 << 20)
    path.unlink()
    return unpacked


def _headers(url: str) -> dict[str, str]:
    if not url.startswith(HUGGING_FACE):
        return {"User-Agent": settings.USER_AGENT}
    from huggingface_hub.utils import build_hf_headers

    # The owner's token, when there is one, raises the rate limit. httpx drops it on the redirect to the file store.
    return build_hf_headers(user_agent=settings.USER_AGENT)


def _spec(name: str) -> Mapping[str, Any]:
    config = settings.config("corpora")
    return {**config["registers"], **config["corpora"]}[name]


def _pin(spec: Mapping[str, Any]) -> str:
    """Changes with what the snapshot holds: the files, how they are read, the query. A new address changes nothing."""
    files = {t: [[f["sha256"], f.get("member")] for f in s["files"]] for t, s in spec["tables"].items()}
    read = {t: s["read"] for t, s in spec["tables"].items()}
    return hashlib.sha256(json.dumps([files, read, spec["snapshot"]], sort_keys=True).encode()).hexdigest()


def _count(path: Path) -> int:
    with duckdb.connect() as con:
        row = con.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchone()
    return row[0] if row else 0
