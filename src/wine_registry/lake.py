"""The lake: photos and append-only JSONL, on this computer and in a private Hugging Face dataset.

Every write adds a file; none is ever changed or removed. Lines are checked with the rules of their contract, the ones
every build runs, before they are added. The tables are worked out from the lines by dbt (warehouse.py), so they can
always be rebuilt.

    blobs/images/<sha256[:2]>/<sha256>.<ext>
    raw/<table folder>/dt=YYYY-MM-DD/<time>-<random>.jsonl
    raw/outside/<sha256>                            a file of an outside source as sent, or a table cut from one
    raw/external_snapshots/<name>.parquet           tables made of such files, from before those were stored
    warehouse/<table>.parquet, manifest.json        rebuilt; replaced by a sync
    profile.yaml                                    the owner's own settings, if any

A sync sends these and nothing else that lies in the folder. Tables and settings can replace what is in the dataset, so
only a lake that has every photo and raw file of the dataset sends them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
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
OUTSIDE = "raw/outside"
SNAPSHOTS = "raw/external_snapshots"
_PARTIAL = ".partial"  # a file that is still being written
_WHY_PRIVATE = "the cellar holds prices, places and photos. Make it private."
_WHICH = (
    f"to keep this one, run `wine-registry sync --replace-settings`; to take the dataset's, move {PROFILE} out of the"
    " lake and run `wine-registry sync --pull`"
)
GIVES_UP_AFTER = 60.0  # seconds in which Hugging Face says nothing at all
_LONGEST_LINE = 64 * 2**20  # bytes; what the reader of a build takes


class LakeError(RuntimeError):
    """The lake or its remote cannot be used as asked."""


class HubError(LakeError):
    """Hugging Face could not be reached, or refused the request."""


@dataclass(frozen=True)
class Sync:
    """How a push ended: the commit's URL, if there was one, and whether all that belongs in the dataset is there.

    `arrived`: every raw file is, also when another push had sent them already. The tables may be missing.
    """

    commit_url: str | None
    detail: str
    complete: bool = False
    arrived: bool = False


@dataclass(frozen=True)
class Pull:
    """What a pull brought, and what the owner should know."""

    new_raw_files: int
    notes: Sequence[str] = ()


@dataclass(frozen=True)
class Held:
    """The dataset as it was when it was looked at: one commit of it, and its photos, raw files and settings."""

    dataset: str
    commit: str
    private: bool
    files: Mapping[str, Any]

    def sources(self) -> dict[str, int]:
        """The files a build reads, with their sizes: Lake.sources of a computer that has them all."""
        return _sources({name: entry.size for name, entry in self.files.items()})


def _sources(files: Mapping[str, int]) -> dict[str, int]:
    """The files a build reads, among these: table by table, then the outside data."""
    folders = [(f"{Lake.folder(table)}/dt=", ".jsonl") for table in contracts.names("raw")]
    folders += [(f"{SNAPSHOTS}/", ".parquet"), (f"{OUTSIDE}/", "")]
    return {
        name: files[name]
        for start, end in folders
        for name in sorted(files)
        if name.startswith(start) and name.endswith(end)
    }


def fingerprint_of(sources: Mapping[str, int]) -> str:
    return hashlib.sha256("\n".join(f"{name}:{size}" for name, size in sources.items()).encode()).hexdigest()


def _encode(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"cannot write a {type(value).__name__} to the lake")


class Lake:
    def __init__(self, root: Path | None = None):
        self.root = (root or settings.lake_dir()).resolve()
        self.last_change: str | None = None  # the id of the one written through this object (ingest/undo.py)

    # --- writing ---

    def append(self, table: str, rows: Iterable[Mapping[str, Any]]) -> Path | None:
        """Check the rows and add them as one new file. Returns None for no rows; raises before adding anything."""
        return self.append_together({table: rows}).get(table)

    def append_together(self, lines: Mapping[str, Iterable[Mapping[str, Any]]]) -> dict[str, Path]:
        """Check the rows of several tables, and when all are right add them, one new file for each table.

        A row may point to one that comes with it. The files are put in place one after the other, so give the table that
        is pointed to first: were the computer to stop in between, no line would point to one that is not there.
        """
        data = {table: found for table, rows in lines.items() if (found := _as_lines(table, rows))}
        now = settings.utcnow()
        paths = {
            table: self.root
            / self.folder(table)
            / f"dt={now:%Y-%m-%d}"
            / f"{now:%H%M%S%f}-{uuid.uuid4().hex[:8]}.jsonl"
            for table in data
        }
        with _aside({paths[table]: text for table, text in data.items()}) as written:
            new = {table: written[path] for table, path in paths.items()}
            for table in new:
                self._keeps_its_contract(table, new)
        return paths

    def _keeps_its_contract(self, table: str, new: Mapping[str, Path]) -> None:
        """Read new lines back as a build does, and run on them the rules a build runs on their table.

        A line that breaks one would stop every later build: it cannot be taken out again.
        """
        columns = contracts.load(table).columns
        try:
            with duckdb.connect() as con:
                _load(con, table, columns, [new[table]])
                for other, needed in contracts.read_by_rules(table).items():
                    if other == table:
                        self._load_earlier(con, table)
                    else:
                        _load(
                            con, other, needed, [*self.files(other), *([new[other]] if other in new else [])]
                        )
                broken = contracts.broken_rules(con, [table])
        except duckdb.Error as e:
            raise contracts.ContractError(f"{table}: a line could not be read back: {str(e)[:200]}") from e
        if broken:
            raise contracts.ContractError("; ".join(broken))

    def _load_earlier(self, con: duckdb.DuckDBPyConnection, table: str) -> None:
        """Add to the new rows those on record that they don't take the place of: a new one may point to them."""
        contract = contracts.load(table)
        key, latest = ", ".join(contract.primary_key), contract.custom("latestBy")
        _load(con, "earlier", contract.columns, self.files(table))
        con.execute(
            f"INSERT INTO {table} SELECT * FROM earlier WHERE ({key}) NOT IN (SELECT ({key}) FROM {table})"
            f" QUALIFY row_number() OVER (PARTITION BY {key} ORDER BY {latest} DESC) = 1"
        )

    def put_blob(self, data: bytes, extension: str) -> tuple[str, Path]:
        """Store image bytes under their SHA-256; storing the same bytes again changes nothing."""
        sha = hashlib.sha256(data).hexdigest()
        path = self.blob_path(sha, extension)
        if not path.exists() or path.read_bytes() != data:  # a file that is not what its name says is damaged
            _add(path, data)
        return sha, path

    def put_outside(self, data: bytes) -> str:
        """Store a file of an outside source under its SHA-256, which is returned; a second time changes nothing."""
        sha = hashlib.sha256(data).hexdigest()
        path = self.root / OUTSIDE / sha
        if not path.exists() or path.read_bytes() != data:
            _add(path, data)
        return sha

    def has_outside(self, sha: str) -> bool:
        return (self.root / OUTSIDE / sha).is_file()

    def outside(self, sha: str) -> Path:
        """The stored file with this SHA-256. Raises when it is not what its name says: nothing is made from it."""
        path = self.root / OUTSIDE / sha
        if not _is_whole(path):
            raise LakeError(self._damaged([f"{OUTSIDE}/{sha}"]))
        return path

    def check_outside(self) -> None:
        """Raises when a stored file of an outside source is not what its name says."""
        if damaged := [path for path in self._outside_files() if not _is_whole(path)]:
            raise LakeError(self._damaged([f"{OUTSIDE}/{path.name}" for path in damaged]))

    def _outside_files(self) -> list[Path]:
        return sorted(p for p in (self.root / OUTSIDE).glob("*") if re.fullmatch("[0-9a-f]{64}", p.name))

    def _damaged(self, names: Sequence[str]) -> str:
        """What to do about them. A refresh looks in the dataset before it asks a publisher."""
        whose = {line["sha256"]: line["source"] for line in self.rows("raw_outside_files")}
        sources = sorted({whose.get(name.rpartition("/")[2], "<its source>") for name in names})
        return f"damaged: {_few(names)}. Delete that, then run `wine-registry refresh {' '.join(sources)}`"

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

    def sources(self) -> dict[str, int]:
        """The files a build reads, with their sizes."""
        read = [p for table in contracts.names("raw") for p in self.files(table)]
        read += (self.root / SNAPSHOTS).glob("*.parquet")
        read += self._outside_files()
        return _sources({p.relative_to(self.root).as_posix(): p.stat().st_size for p in read})

    def fingerprint(self) -> str:
        """Changes whenever a file that a build reads is added: names are unique and files never change."""
        return fingerprint_of(self.sources())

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

    def connect_remote(self, dataset: str, *, create: bool = False) -> int:
        """Use `dataset` as the remote. Refuses one that is not private; creates it, private, when asked.

        Returns how many of its files this computer does not have: they are to be pulled before anything is added.
        """
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", dataset):
            raise LakeError(f"{dataset!r} is not '<owner>/<dataset>'")
        with _hub(dataset):
            api = _api()
            if create:
                api.create_repo(dataset, repo_type="dataset", private=True, exist_ok=True)
            missing = self._missing(_listed(api, dataset, _private(api, dataset)))
        _add(self.root / REMOTE_FILE, (json.dumps({"dataset": dataset}) + "\n").encode())
        return len(missing)

    def _missing(self, there: Iterable[str]) -> list[str]:
        return [name for name in there if not _is_there(self.root / name)]

    def push(self, message: str, *, replace_settings: bool = False, tables: bool = True) -> Sync:
        """Add the new raw files and replace the tables, in one commit. Never replaces a raw file.

        Tables and settings stay here when they would replace better ones, and the answer says what to do about it.
        `replace_settings` sends profile.yaml although the dataset holds another. Without `tables` only raw files go.
        Without a connection this returns the reason instead of raising: what was written is safe on this computer.
        """
        try:
            dataset = self.remote
        except LakeError as e:
            return Sync(None, f"not synced: {e}")
        if not dataset:
            return Sync(None, f"not synced: no dataset is set (wine-registry init --remote {UNSET_REMOTE})")
        try:
            return self._push(dataset, message, replace_settings, tables)
        except HubError as e:
            return Sync(None, f"not synced ({e}); saved here, and the next sync will send it")

    def _push(self, dataset: str, message: str, replace_settings: bool, tables: bool) -> Sync:
        from huggingface_hub import CommitOperationAdd

        added, replaced, strays = self._to_send()
        with _hub(dataset):
            api = _api()
            state = _private(api, dataset)
            there = _listed(api, dataset, state)
            new = [name for name in added if name not in there]
            damaged = [n for n in new if n.startswith(f"{OUTSIDE}/") and not _is_whole(self.root / n)]
            new = [name for name in new if name not in damaged]
            kept, why = self._kept_here(there, replaced, replace_settings) if tables else (replaced, [])
            if damaged:  # nor the tables: they would be made of a file the dataset does not have
                kept, why = replaced, [f"not sent, nor the tables: {self._damaged(damaged)}"]
            sent = [*new, *(name for name in replaced if name not in kept)]
            said = [*why, *([f"left out, not files of the lake: {_few(strays)}"] if strays else [])]
            if not sent:
                return Sync(
                    None,
                    "; ".join([*([] if why else ["nothing to sync"]), *said]),
                    complete=not why,
                    arrived=True,
                )
            # On the state just looked at: if another computer syncs in between, this one is refused.
            commit = api.create_commit(
                dataset,
                [CommitOperationAdd(name, str(self.root / name)) for name in sent],
                commit_message=message,
                repo_type="dataset",
                parent_commit=state,
            )
        detail = "; ".join([f"{len(new)} new files", *said])
        return Sync(commit.commit_url, detail, complete=not why, arrived=True)

    def _kept_here(
        self, there: Mapping[str, Any], replaceable: Sequence[str], replace_settings: bool
    ) -> tuple[Sequence[str], list[str]]:
        """Which tables and settings must not replace those in the dataset, and what the owner can do about it.

        So the tables there are always made from every file there: one computer never replaces them with fewer.
        """
        if missing := self._missing(there):
            return replaceable, [
                f"{len(missing)} files of the dataset are not on this computer, so its tables and settings were left"
                " as they are: run `wine-registry sync --pull` first, then sync again"
            ]
        if not replace_settings and self._other_settings(there):
            return replaceable, [
                f"{PROFILE} here is not the one in the dataset, so neither it nor the tables were replaced: {_WHICH}"
            ]
        tables = [name for name in replaceable if name != PROFILE]
        why = self._why_tables_stay() if tables else None
        return (tables, [why]) if why else ([], [])

    def _other_settings(self, there: Mapping[str, Any]) -> bool:
        mine = self.root / PROFILE
        return PROFILE in there and _is_there(mine) and not _is_copy(mine, there[PROFILE])

    def _why_tables_stay(self) -> str | None:
        """What keeps the tables here from replacing those of the dataset."""
        manifest: Mapping[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8")) or {}
        if manifest.get("raw_sha256") != self.fingerprint():
            return (
                "the tables here are older than the files they are made from and were not sent: run"
                " `wine-registry build`, then sync again"
            )
        if not manifest.get("all_vectors", True):
            return (
                "the tables here were made without the text model and were not sent, since they lack vectors: run"
                " `wine-registry fetch model` and `wine-registry build`, then sync again"
            )
        return None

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

    def look(self, known: Held | None = None) -> Held:
        """What the dataset holds now. Raises when none is set, and HubError when it cannot be reached.

        `known` is what was seen before: while the commit is the same its files are not listed again.
        """
        dataset = self.remote
        if not dataset:
            raise LakeError(f"no dataset is set: wine-registry init --remote {UNSET_REMOTE}")
        with _hub(dataset):
            api = _api()
            info = api.repo_info(dataset, repo_type="dataset")
            same = known and (known.dataset, known.commit) == (dataset, info.sha)
            files = known.files if known and same else _listed(api, dataset, info.sha)
            return Held(dataset, info.sha, info.private, files)

    def fetch(self, name: str, held: Held, folder: Path) -> Path:
        """One file of the dataset at that commit, downloaded into the folder. The lake itself is not touched."""
        with _hub(held.dataset):
            return Path(
                _api().hf_hub_download(
                    held.dataset, name, repo_type="dataset", revision=held.commit, local_dir=folder
                )
            )

    def lines_of(self, held: Held, tables: Iterable[str], folder: Path) -> Lake:
        """A lake in that folder with the lines the dataset has of these tables. Files fetched before are kept."""
        here = Lake(folder)
        starts = tuple(f"{self.folder(table)}/dt=" for table in tables)
        lines = [name for name in held.sources() if name.startswith(starts)]
        if missing := here._missing(lines):
            with _hub(held.dataset):
                _api().snapshot_download(
                    held.dataset,
                    repo_type="dataset",
                    revision=held.commit,
                    local_dir=folder,
                    allow_patterns=missing,
                )
        if lost := here._missing(lines):
            raise HubError(f"{held.dataset}: {_few(lost)} did not arrive; ask again")
        return here

    def pull(self, *folders: str, only_lines: bool = False) -> Pull:
        """Fetch the photos and raw files this computer does not have, and the owner's settings if it has none.
        With `folders`, only what lies in them.

        `only_lines` leaves out photos and outside data: what somebody recorded is small, and enough to add to it.

        The tables are not fetched: they are rebuilt from the raw files. Raises, with nothing here changed, when a file
        here is not the one of that name in the dataset.
        """
        held = self.look()
        dataset, there = held.dataset, held.files
        if folders:
            there = {name: f for name, f in there.items() if name.startswith(tuple(f"{d}/" for d in folders))}
        if only_lines:
            there = {name: entry for name, entry in there.items() if name.endswith((".jsonl", PROFILE))}
        missing = self._missing(there)
        here = [name for name in there if name not in missing and name != PROFILE]
        if other := [name for name in here if not _is_copy(self.root / name, there[name])]:
            raise LakeError(
                f"not pulled: {_few(other)} here and in {dataset} differ, though no file of the lake is ever changed."
                " Find out which one is right, move the other away, and pull again."
            )
        notes = [] if held.private else [f"{dataset} is public: {_WHY_PRIVATE}"]
        if self._other_settings(there):
            notes.append(f"{PROFILE} here is not the one in the dataset. Yours was kept: {_WHICH}")
        if missing:
            with _hub(dataset):
                _api().snapshot_download(
                    dataset,
                    repo_type="dataset",
                    revision=held.commit,
                    local_dir=self.root,
                    allow_patterns=missing,
                )
        # The client gives an incomplete folder back, and only logs it, when the connection is lost on the way.
        if lost := [name for name in missing if not _is_copy(self.root / name, there[name])]:
            raise HubError(f"{dataset}: {_few(lost)} did not arrive; pull again")
        return Pull(sum(name.startswith("raw/") for name in missing), notes)


# --- files ----------------------------------------------------------------------------------------------------------


def _as_lines(table: str, rows: Iterable[Mapping[str, Any]]) -> bytes:
    """The rows as JSONL. Raises for one that breaks its contract, or that a build could not read back."""
    full = [contracts.complete_row(table, row) for row in rows]
    dumped = (json.dumps(r, ensure_ascii=False, default=_encode, allow_nan=False) for r in full)
    lines = [f"{line}\n".encode() for line in dumped]
    if (longest := max(map(len, lines), default=0)) > _LONGEST_LINE:
        raise contracts.ContractError(f"{table}: a line of {longest} bytes is too long to be read back")
    return b"".join(lines)


def _add(path: Path, data: bytes) -> None:
    """Write a file whole or not at all."""
    with _aside({path: data}):
        pass


@contextmanager
def _aside(files: Mapping[Path, bytes]) -> Iterator[dict[Path, Path]]:
    """Files written aside and onto the disk, for a last look at them. They get their names, in this order, when the block
    ends, and are gone when it raises."""
    written = {path: path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}{_PARTIAL}") for path in files}
    try:
        for path, partial in written.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with partial.open("wb") as file:
                file.write(files[path])
                file.flush()
                os.fsync(file.fileno())
        yield written
        for path, partial in written.items():
            partial.replace(path)
            _keep_the_name(path.parent)
    finally:
        for partial in written.values():
            partial.unlink(missing_ok=True)


def _keep_the_name(folder: Path) -> None:
    """Put a new name in a folder onto the disk as well, where a folder can be synced."""
    with suppress(OSError):
        opened = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(opened)
        finally:
            os.close(opened)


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
        rf"|{OUTSIDE}/[0-9a-f]{{64}}"
        rf"|{SNAPSHOTS}/[A-Za-z0-9][A-Za-z0-9._-]*\.parquet"
    )


def _is_there(path: Path) -> bool:
    """A finished file, or a link to anything."""
    return path.suffix != _PARTIAL and (path.is_symlink() or path.is_file())


def _is_regular(path: Path) -> bool:
    """A file of its own, not one reached through a link: that could be anything on this computer."""
    return path.is_file() and path.resolve() == path


def _is_whole(path: Path) -> bool:
    """Whether a file that has its SHA-256 as its name still holds what it was given."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == path.name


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


def _private(api: Any, dataset: str) -> str | None:
    """The commit the dataset is at. Raises when it is not private."""
    info = api.repo_info(dataset, repo_type="dataset")
    if not info.private:
        raise LakeError(f"{dataset} is public: {_WHY_PRIVATE}")
    return info.sha


def _listed(api: Any, dataset: str, revision: str | None) -> dict[str, Any]:
    """The photos, raw files and settings in the dataset, by path."""
    listed = api.list_repo_tree(dataset, recursive=True, revision=revision, repo_type="dataset")
    return {f.path: f for f in listed if _kinds().fullmatch(f.path) or f.path == PROFILE}


@contextmanager
def _hub(dataset: str) -> Iterator[None]:
    """One error for whatever goes wrong with the Hub: its client also lets the errors of its HTTP library through."""
    try:
        yield
    except LakeError:
        raise
    except Exception as e:
        said = str(e)
        # An HTTP library quotes the header it refuses, and with it the key, be it HF_TOKEN or the saved login.
        shown = re.sub("Bearer .*", "Bearer <the key>", said, flags=re.DOTALL)
        for word in _key().split():
            shown = shown.replace(word, "<HF_TOKEN>")
        reason = (shown.strip().splitlines() or ["no reason given"])[0][:200]
        if type(e).__name__ == "RepositoryNotFoundError":
            reason += " Sign in (uv run hf auth login), or make the dataset with init --remote <it> --create."
        raise HubError(f"{dataset}: {type(e).__name__}: {reason}") from (e if shown == said else None)


def _key() -> str:
    """HF_TOKEN, without the space or line end that a copied key often brings along."""
    return os.environ.get("HF_TOKEN", "").strip()


def lacks_key() -> str | None:
    """What a server that has no saved login lacks to open the dataset, in words. The key itself is for this file alone."""
    return None if _key().startswith("hf_") else "HF_TOKEN (the key of the one private dataset)"


def _api() -> Any:
    from huggingface_hub import HfApi, get_session

    client = get_session()
    if _give_up_on_silence not in (hooks := client.event_hooks)["request"]:
        client.event_hooks = {**hooks, "request": [*hooks["request"], _give_up_on_silence]}
    # True asks for the saved login by name: settings.py keeps the client from using it by itself.
    return HfApi(library_name="wine-registry", token=_key() or True)


def _give_up_on_silence(request: Any) -> None:
    """Hugging Face's client waits for ever wherever it was not told how long, which is in nearly every request."""
    waits = request.extensions.get("timeout", {})
    request.extensions["timeout"] = {k: GIVES_UP_AFTER if v is None else v for k, v in waits.items()}
