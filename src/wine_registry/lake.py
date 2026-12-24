"""The lake: photos and append-only JSONL, on this computer and in a private Hugging Face dataset.

Every write adds a file; none is ever changed or removed. Lines are checked against their contract before they are
written. The tables are worked out from the lines by dbt (warehouse.py), so they can always be rebuilt.

    blobs/images/<sha256[:2]>/<sha256>.<ext>
    raw/<table folder>/dt=YYYY-MM-DD/<time>-<random>.jsonl
    raw/external_snapshots/<name>.parquet
    warehouse/<table>.parquet, manifest.json        rebuilt; replaced on each sync
    profile.yaml                                    the owner's own settings, if any; replaced on each sync
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from . import contracts, settings

REMOTE_FILE = ".remote.json"
UNSET_REMOTE = "<owner>/<dataset>"
PROFILE = "profile.yaml"
REPLACED = ("manifest.json", PROFILE)  # with warehouse/*.parquet, the only files a sync may replace


class LakeError(RuntimeError):
    """The lake or its remote cannot be used as asked."""


class HubError(LakeError):
    """Hugging Face could not be reached, or refused the request."""


@dataclass(frozen=True)
class Sync:
    """How a push ended: the commit's URL, or why there is none."""

    commit_url: str | None
    detail: str


def _encode(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"cannot write a {type(value).__name__} to the lake")


class Lake:
    def __init__(self, root: Path | None = None):
        self.root = (root or settings.lake_dir()).resolve()

    # --- writing ---

    def append(self, table: str, rows: Iterable[Mapping[str, Any]]) -> Path | None:
        """Check the rows and add them as one new file. Returns None for no rows; raises before writing anything."""
        full = [contracts.complete_row(table, row) for row in rows]
        if not full:
            return None
        lines = (json.dumps(r, ensure_ascii=False, default=_encode, allow_nan=False) + "\n" for r in full)
        data = "".join(lines).encode()
        now = settings.utcnow()
        folder = self.root / self.folder(table) / f"dt={now:%Y-%m-%d}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{now:%H%M%S%f}-{uuid.uuid4().hex[:8]}.jsonl"
        # Written aside and renamed, so a reader never sees half a file.
        partial = path.with_suffix(".partial")
        partial.write_bytes(data)
        partial.rename(path)
        return path

    def put_blob(self, data: bytes, extension: str) -> tuple[str, Path]:
        """Store image bytes under their SHA-256; storing the same bytes again changes nothing."""
        sha = hashlib.sha256(data).hexdigest()
        path = self.root / "blobs" / "images" / sha[:2] / f"{sha}.{extension}"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(f".{uuid.uuid4().hex[:8]}.partial")
            partial.write_bytes(data)
            partial.rename(path)
        return sha, path

    def blob_uri(self, path: Path) -> str:
        return f"hf://datasets/{self.remote or UNSET_REMOTE}/{path.relative_to(self.root).as_posix()}"

    # --- reading ---

    @staticmethod
    def folder(table: str) -> str:
        return contracts.load(table).custom("lakePath")

    def files(self, table: str) -> list[Path]:
        return sorted((self.root / self.folder(table)).glob("dt=*/*.jsonl"))

    def rows(self, table: str) -> Iterator[dict[str, Any]]:
        """Every line of a table, oldest file first, as written (timestamps are ISO strings)."""
        for path in self.files(table):
            with path.open(encoding="utf-8") as lines:
                for line in lines:
                    yield json.loads(line)

    def stage(self, table: str, out: Path) -> int:
        """Write every line of a table to one Parquet file with the contract's types; returns the line count."""
        columns = contracts.load(table).columns
        con = duckdb.connect()
        try:
            con.execute(f"CREATE TABLE t ({', '.join(f'{c} {t}' for c, t in columns.items())})")
            if files := self.files(table):
                con.execute(
                    f"INSERT INTO t BY NAME SELECT * FROM read_json(?, format='newline_delimited', columns={columns!r},"
                    " maximum_object_size=67108864, hive_partitioning=false)",
                    [[str(f) for f in files]],
                )
            con.execute(f"COPY t TO '{_quote(out)}' (FORMAT parquet)")
            count = con.execute("SELECT count(*) FROM t").fetchone()
            return count[0] if count else 0
        finally:
            con.close()

    def fingerprint(self) -> str:
        """Changes whenever a raw file is added: names are unique and files never change."""
        names = [
            f"{p.relative_to(self.root)}:{p.stat().st_size}" for p in sorted((self.root / "raw").rglob("*.*"))
        ]
        return hashlib.sha256("\n".join(n for n in names if not n.endswith(".partial")).encode()).hexdigest()

    # --- the private dataset ---

    @property
    def remote(self) -> str | None:
        path = self.root / REMOTE_FILE
        return json.loads(path.read_text(encoding="utf-8"))["dataset"] if path.exists() else None

    def connect_remote(self, dataset: str, *, create: bool = False) -> None:
        """Use `dataset` as the remote. Refuses one that is not private; creates it, private, when asked."""
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", dataset):
            raise LakeError(f"{dataset!r} is not '<owner>/<dataset>'")
        with _hub(dataset):
            api = _api()
            if create:
                api.create_repo(dataset, repo_type="dataset", private=True, exist_ok=True)
            self._require_private(api, dataset)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / REMOTE_FILE).write_text(json.dumps({"dataset": dataset}) + "\n", encoding="utf-8")

    @staticmethod
    def _require_private(api: Any, dataset: str) -> None:
        if not api.repo_info(dataset, repo_type="dataset").private:
            raise LakeError(
                f"{dataset} is public. The cellar holds prices, places and photos: make it private first."
            )

    def push(self, message: str) -> Sync:
        """Add the new raw files and replace the rebuilt tables, in one commit. Never replaces a raw file.

        Without a connection this returns the reason instead of raising: what was written is safe on this computer.
        """
        dataset = self.remote
        if not dataset:
            return Sync(None, "not synced: no dataset is set (wine-registry init --remote <owner>/<dataset>)")
        from huggingface_hub import CommitOperationAdd

        try:
            with _hub(dataset):
                api = _api()
                self._require_private(api, dataset)
                there = set(api.list_repo_files(dataset, repo_type="dataset"))
                local = [p for d in ("blobs", "raw") for p in (self.root / d).rglob("*") if _is_data(p)]
                new = [p for p in sorted(local) if p.relative_to(self.root).as_posix() not in there]
                derived = sorted((self.root / "warehouse").glob("*.parquet"))
                derived += [p for n in REPLACED if (p := self.root / n).exists()]
                if not new and not derived:
                    return Sync(None, "nothing to sync")
                operations = [
                    CommitOperationAdd(p.relative_to(self.root).as_posix(), str(p)) for p in [*new, *derived]
                ]
                commit = api.create_commit(dataset, operations, commit_message=message, repo_type="dataset")
        except HubError as e:
            return Sync(None, f"not synced ({e}); saved here, and the next sync will send it")
        return Sync(commit.commit_url, f"{len(new)} new files")

    def pull(self) -> int:
        """Fetch the photos and raw files this computer does not have, and the owner's settings if it has none.

        Returns how many raw files were new. The tables are not fetched: they are rebuilt from the raw files.
        """
        dataset = self.remote
        if not dataset:
            raise LakeError("no dataset is set: wine-registry init --remote <owner>/<dataset>")
        from huggingface_hub import snapshot_download

        wanted = ["blobs/*", "raw/*"]
        if not (self.root / PROFILE).exists():
            wanted.append(PROFILE)
        before = sum(1 for p in (self.root / "raw").rglob("*") if _is_data(p))
        with _hub(dataset):
            snapshot_download(dataset, repo_type="dataset", local_dir=self.root, allow_patterns=wanted)
        return sum(1 for p in (self.root / "raw").rglob("*") if _is_data(p)) - before


def _is_data(path: Path) -> bool:
    return path.is_file() and path.suffix != ".partial" and not path.name.startswith(".")


def _quote(path: Path) -> str:
    return str(path).replace("'", "''")


@contextmanager
def _hub(dataset: str) -> Iterator[None]:
    """One error for whatever goes wrong with the Hub: its client also lets the errors of its HTTP library through."""
    try:
        yield
    except LakeError:
        raise
    except Exception as e:
        reason = (str(e).strip().splitlines() or ["no reason given"])[0][:200]
        raise HubError(f"{dataset}: {type(e).__name__}: {reason}") from e


def _api() -> Any:
    from huggingface_hub import HfApi

    return HfApi(library_name="wine-registry", token=os.environ.get("HF_TOKEN") or None)
