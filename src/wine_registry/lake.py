"""The lake: photos and append-only JSONL, on this computer and in a private Hugging Face dataset.

Every write adds a file; none is ever changed or removed. Lines are checked with the rules of their contract, the ones
every build runs, before they are added. The tables are worked out from the lines by dbt (warehouse.py), so they can
always be rebuilt.

    blobs/images/<sha256[:2]>/<sha256>.<ext>
    raw/<table folder>/dt=YYYY-MM-DD/<time>-<random>.jsonl
    raw/external_snapshots/<name>.parquet
    warehouse/<table>.parquet, manifest.json        rebuilt; replaced on each sync
    profile.yaml                                    the owner's own settings, if any; replaced on each sync

A sync sends these and nothing else that lies in the folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Any

import duckdb

from . import contracts, settings

REMOTE_FILE = ".remote.json"
UNSET_REMOTE = "<owner>/<dataset>"
PROFILE = "profile.yaml"
SNAPSHOTS = "raw/external_snapshots"
_PARTIAL = ".partial"  # a file that is still being written
_LONGEST_LINE = 64 * 2**20  # bytes; what the reader of a build takes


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
        """Check the rows and add them as one new file. Returns None for no rows; raises before adding anything."""
        full = [contracts.complete_row(table, row) for row in rows]
        if not full:
            return None
        dumped = (json.dumps(r, ensure_ascii=False, default=_encode, allow_nan=False) for r in full)
        lines = [f"{line}\n".encode() for line in dumped]
        if (longest := max(map(len, lines))) > _LONGEST_LINE:
            raise contracts.ContractError(f"{table}: a line of {longest} bytes is too long to be read back")
        now = settings.utcnow()
        folder = self.root / self.folder(table) / f"dt={now:%Y-%m-%d}"
        path = folder / f"{now:%H%M%S%f}-{uuid.uuid4().hex[:8]}.jsonl"
        _add(path, b"".join(lines), lambda written: self._keeps_its_contract(table, written))
        return path

    def _keeps_its_contract(self, table: str, new: Path) -> None:
        """Read new lines back as a build does, and run on them the rules a build runs on their table.

        A line that breaks one would stop every later build: it cannot be taken out again.
        """
        contract = contracts.load(table)
        try:
            with duckdb.connect() as con:
                _load(con, table, contract.columns, [new])
                for other, key in contract.references.items():
                    _load(con, other, {key: contracts.load(other).columns[key]}, self.files(other))
                broken = contracts.broken_rules(con, [table])
        except duckdb.Error as e:
            raise contracts.ContractError(f"{table}: a line could not be read back: {str(e)[:200]}") from e
        if broken:
            raise contracts.ContractError("; ".join(broken))

    def put_blob(self, data: bytes, extension: str) -> tuple[str, Path]:
        """Store image bytes under their SHA-256; storing the same bytes again changes nothing."""
        sha = hashlib.sha256(data).hexdigest()
        path = self.blob_path(sha, extension)
        if not path.exists() or path.read_bytes() != data:  # a file that is not what its name says is damaged
            _add(path, data)
        return sha, path

    def blob_path(self, sha: str, extension: str) -> Path:
        """Where the image with this SHA-256 is stored, or would be."""
        return self.stored_blob(sha) or self.root / "blobs" / "images" / sha[:2] / f"{sha}.{extension}"

    def stored_blob(self, sha: str) -> Path | None:
        """The stored image with this SHA-256. What a writer that was cut off left behind is none."""
        found = sorted((self.root / "blobs" / "images" / sha[:2]).glob(f"{sha}.*"))
        return next((path for path in found if path.suffix != _PARTIAL), None)

    def blob_uri(self, path: Path) -> str:
        """The photo's address. Without a dataset it holds a stand-in, which `stage` replaces once there is one."""
        return f"hf://datasets/{self.remote or UNSET_REMOTE}/{path.relative_to(self.root).as_posix()}"

    # --- reading ---

    @staticmethod
    def folder(table: str) -> str:
        return contracts.load(table).custom("lakePath")

    def files(self, table: str) -> list[Path]:
        return sorted((self.root / self.folder(table)).glob("dt=*/*.jsonl"))

    def rows(self, table: str) -> Iterator[dict[str, Any]]:
        """Every line of a table, oldest file first, as written (timestamps are ISO strings). A column that is younger
        than the line is null, as it is in a build."""
        columns = dict.fromkeys(contracts.load(table).columns)
        for path in self.files(table):
            with path.open(encoding="utf-8") as lines:
                for line in lines:
                    yield columns | json.loads(line)

    def stage(self, table: str, out: Path) -> int:
        """Write every line of a table to one Parquet file with the contract's types; returns the line count."""
        columns = contracts.load(table).columns
        with duckdb.connect() as con:
            _load(con, table, columns, self.files(table))
            if "hf_blob_uri" in columns and self.remote:
                con.execute(
                    f"UPDATE {table} SET hf_blob_uri = replace(hf_blob_uri, ?, ?)",
                    [UNSET_REMOTE, self.remote],
                )
            con.execute(f"COPY {table} TO '{_quote(out)}' (FORMAT parquet)")
            count = con.execute(f"SELECT count(*) FROM {table}").fetchone()
            return count[0] if count else 0

    def fingerprint(self) -> str:
        """Changes whenever a file that a build reads is added: names are unique and files never change."""
        read = [p for table in contracts.names("raw") for p in self.files(table)]
        read += sorted((self.root / SNAPSHOTS).glob("*.parquet"))
        names = (f"{p.relative_to(self.root).as_posix()}:{p.stat().st_size}" for p in read)
        return hashlib.sha256("\n".join(names).encode()).hexdigest()

    # --- the private dataset ---

    @property
    def remote(self) -> str | None:
        path = self.root / REMOTE_FILE
        if not path.exists():
            return None
        try:
            return str(json.loads(path.read_text(encoding="utf-8"))["dataset"])
        except (ValueError, KeyError, TypeError):
            raise LakeError(
                f"{REMOTE_FILE} is damaged: run wine-registry init --remote {UNSET_REMOTE} again"
            ) from None

    def connect_remote(self, dataset: str, *, create: bool = False) -> None:
        """Use `dataset` as the remote. Refuses one that is not private; creates it, private, when asked."""
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", dataset):
            raise LakeError(f"{dataset!r} is not '<owner>/<dataset>'")
        with _hub(dataset):
            api = _api()
            if create:
                api.create_repo(dataset, repo_type="dataset", private=True, exist_ok=True)
            self._require_private(api, dataset)
        _add(self.root / REMOTE_FILE, (json.dumps({"dataset": dataset}) + "\n").encode())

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
        try:
            dataset = self.remote
        except LakeError as e:
            return Sync(None, f"not synced: {e}")
        if not dataset:
            return Sync(None, f"not synced: no dataset is set (wine-registry init --remote {UNSET_REMOTE})")
        try:
            return self._push(dataset, message)
        except HubError as e:
            return Sync(None, f"not synced ({e}); saved here, and the next sync will send it")

    def _push(self, dataset: str, message: str) -> Sync:
        from huggingface_hub import CommitOperationAdd

        added, replaced, left_out = self._to_send()
        said = f"; left out, not files of the lake: {_few(left_out)}" if left_out else ""
        with _hub(dataset):
            api = _api()
            self._require_private(api, dataset)
            there = set(api.list_repo_files(dataset, repo_type="dataset"))
            new = [name for name in added if name not in there]
            if not new and not replaced:
                return Sync(None, f"nothing to sync{said}")
            operations = [CommitOperationAdd(name, str(self.root / name)) for name in [*new, *replaced]]
            commit = api.create_commit(dataset, operations, commit_message=message, repo_type="dataset")
        return Sync(commit.commit_url, f"{len(new)} new files{said}")

    def _to_send(self) -> tuple[list[str], list[str], list[str]]:
        """What belongs in the dataset, by path: files it only ever gains, files a sync replaces; and what does not."""
        lying = [p for d in ("blobs", "raw") for p in (self.root / d).rglob("*") if _is_there(p)]
        found = {p.relative_to(self.root).as_posix(): p for p in sorted(lying)}
        added = [name for name, p in found.items() if _kinds().fullmatch(name) and _is_regular(p)]
        rebuilt = [
            *(f"warehouse/{mart}.parquet" for mart in contracts.names("mart")),
            "manifest.json",
            PROFILE,
        ]
        held = [name for name in rebuilt if _is_there(self.root / name)]
        replaced = [name for name in held if _is_regular(self.root / name)]
        return added, replaced, [name for name in (*found, *held) if name not in {*added, *replaced}]

    def pull(self) -> int:
        """Fetch the photos and raw files this computer does not have, and the owner's settings if it has none.

        Returns how many raw files were new. The tables are not fetched: they are rebuilt from the raw files. Raises,
        with nothing here changed, when a file here is not the one of that name in the dataset.
        """
        dataset = self.remote
        if not dataset:
            raise LakeError(f"no dataset is set: wine-registry init --remote {UNSET_REMOTE}")
        with _hub(dataset):
            api = _api()
            commit = api.repo_info(dataset, repo_type="dataset").sha
            listed = api.list_repo_tree(dataset, recursive=True, revision=commit, repo_type="dataset")
            there = {f.path: f for f in listed if _kinds().fullmatch(f.path) or f.path == PROFILE}
        missing = [name for name in there if not _is_there(self.root / name)]
        here = [name for name in there if name not in missing and name != PROFILE]
        if other := [name for name in here if not _is_copy(self.root / name, there[name])]:
            raise LakeError(
                f"not pulled: {_few(other)} here and in {dataset} differ, though no file of the lake is ever changed."
                " Find out which one is right, move the other away, and pull again."
            )
        if missing:
            with _hub(dataset):
                api.snapshot_download(
                    dataset, repo_type="dataset", revision=commit, local_dir=self.root, allow_patterns=missing
                )
        # The client gives an incomplete folder back, and only logs it, when the connection is lost on the way.
        if lost := [name for name in missing if not _is_copy(self.root / name, there[name])]:
            raise HubError(f"{dataset}: {_few(lost)} did not arrive; pull again")
        return sum(name.startswith("raw/") for name in missing)


# --- files ----------------------------------------------------------------------------------------------------------


def _add(path: Path, data: bytes, check: Callable[[Path], None] | None = None) -> None:
    """Write a file whole or not at all: aside, onto the disk, checked, and only then under its name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}{_PARTIAL}")
    try:
        with partial.open("wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if check:
            check(partial)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    with suppress(OSError):  # the new name as well, where a folder can be synced
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _load(
    con: duckdb.DuckDBPyConnection, table: str, columns: Mapping[str, str], files: Sequence[Path]
) -> None:
    """The lines of JSONL files as a table with these columns."""
    con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    if files:
        con.execute(
            f"INSERT INTO {table} BY NAME SELECT * FROM read_json(?, format='newline_delimited',"
            f" columns={dict(columns)!r}, maximum_object_size={_LONGEST_LINE}, hive_partitioning=false)",
            [[str(f) for f in files]],
        )


@cache
def _kinds() -> re.Pattern[str]:
    """The paths of photos and raw files. Only these are sent or fetched: the dataset's history keeps every mistake."""
    tables = "|".join(re.escape(Lake.folder(table)) for table in contracts.names("raw"))
    return re.compile(
        r"blobs/images/([0-9a-f]{2})/\1[0-9a-f]{62}\.[a-z]+"
        rf"|(?:{tables})/dt=[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}/[0-9]{{12}}-[0-9a-f]{{8}}\.jsonl"
        rf"|{SNAPSHOTS}/[A-Za-z0-9][A-Za-z0-9._-]*\.parquet"
    )


def _is_there(path: Path) -> bool:
    """A finished file, or a link to anything."""
    return path.suffix != _PARTIAL and (path.is_symlink() or path.is_file())


def _is_regular(path: Path) -> bool:
    """A file of its own, not one reached through a link: that could be anything on this computer."""
    return path.is_file() and path.resolve() == path


def _is_copy(path: Path, entry: Any) -> bool:
    """Whether a file is the one the dataset lists: large files are listed by SHA-256, others by git's SHA-1."""
    if not path.is_file() or path.stat().st_size != entry.size:
        return False
    data = path.read_bytes()
    if entry.lfs:
        return hashlib.sha256(data).hexdigest() == entry.lfs.sha256
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == entry.blob_id


def _few(names: Sequence[str]) -> str:
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return ", ".join(names[:5]) + more


def _quote(path: Path) -> str:
    return str(path).replace("'", "''")


# --- Hugging Face ---------------------------------------------------------------------------------------------------


@contextmanager
def _hub(dataset: str) -> Iterator[None]:
    """One error for whatever goes wrong with the Hub: its client also lets the errors of its HTTP library through."""
    try:
        yield
    except LakeError:
        raise
    except Exception as e:
        said = str(e)
        shown = said
        for word in _key().split():  # an HTTP library quotes the header it refuses, and the key with it
            shown = shown.replace(word, "<HF_TOKEN>")
        reason = (shown.strip().splitlines() or ["no reason given"])[0][:200]
        raise HubError(f"{dataset}: {type(e).__name__}: {reason}") from (e if shown == said else None)


def _key() -> str:
    """HF_TOKEN, without the space or line end that a copied key often brings along."""
    return os.environ.get("HF_TOKEN", "").strip()


def _api() -> Any:
    from huggingface_hub import HfApi

    return HfApi(library_name="wine-registry", token=_key() or None)
