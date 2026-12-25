"""Shared fixtures. Every wine, price and note in the tests is invented."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import shutil
import socket
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import duckdb
import httpx2
import pyarrow as pa
import pyarrow.csv
import pyarrow.parquet as pq
import pytest
import yaml
from huggingface_hub.errors import RemoteEntryNotFoundError

from wine_registry import contracts, settings, warehouse
from wine_registry import lake as lake_module
from wine_registry.enrichment import embeddings, outside
from wine_registry.lake import Lake

Tables = Callable[..., duckdb.DuckDBPyConnection]


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test reaches another computer, not even through a proxy on this one. One that tries fails, also when the code
    under test makes nothing of the error."""
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    look_up, tried = socket.getaddrinfo, []

    def here_only(host: Any, *args: Any, **options: Any) -> Any:
        if host not in (None, "127.0.0.1", "::1", "localhost"):
            tried.append(host)
            raise OSError(f"a test tried to reach {host}")
        return look_up(host, *args, **options)

    monkeypatch.setattr(socket, "getaddrinfo", here_only)
    yield
    assert not tried, "a test tried to reach another computer"


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lake:
    """An empty lake in a temporary folder, with no remote."""
    root = tmp_path / "lake"
    root.mkdir()
    monkeypatch.setenv("WINE_REGISTRY_LAKE", str(root))
    monkeypatch.delenv("WINE_REGISTRY_AS_OF", raising=False)
    return Lake(root)


@pytest.fixture(params=["HF_TOKEN", "a saved login"])
def signed_in(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The owner's Hugging Face key, in either of the places where its client looks, with a line end after it."""
    key, login = "hf_invented", tmp_path / "token"
    monkeypatch.setattr("huggingface_hub.constants.HF_TOKEN_PATH", str(login))
    monkeypatch.setattr("huggingface_hub.constants.HF_STORED_TOKENS_PATH", str(tmp_path / "stored_tokens"))
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    if request.param == "HF_TOKEN":
        monkeypatch.setenv("HF_TOKEN", f"{key}\n")
    else:
        login.write_text(f"{key}\n")
    return key


@pytest.fixture
def no_text_model(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A computer without the text model, whatever is in the cache of this one: a build would go and get it."""

    def missing(offline: bool) -> None:
        raise FileNotFoundError("no model")

    monkeypatch.setattr(embeddings, "_snapshot", missing)
    embeddings._model.cache_clear()
    yield
    embeddings._model.cache_clear()


@pytest.fixture
def script() -> Callable[[str], ModuleType]:
    """Load a file of scripts/ by its name: that folder is not a package."""

    def load(name: str) -> ModuleType:
        spec = importlib.util.spec_from_file_location(name, settings.ROOT / "scripts" / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return load


@pytest.fixture
def tables() -> Tables:
    """Build an in-memory database holding every mart, empty but for the rows given.

    `tables(dim_wines=[{...}])`: a column left out is null, whatever its contract says, so a test states only what
    it is about.
    """

    def build(**rows: list[Mapping[str, Any]]) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        for name in contracts.names("mart"):
            columns = contracts.load(name).columns
            con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
            for row in rows.pop(name, []):
                marks = ", ".join(f"CAST(? AS {columns[c]})" for c in row)
                con.execute(f"INSERT INTO {name} ({', '.join(row)}) VALUES ({marks})", list(row.values()))
        assert not rows, f"not marts: {list(rows)}"
        return con

    return build


def zipped(member: str, data: bytes) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr(member, data)
    return packed.getvalue()


def in_table(rows: Sequence[Mapping[str, Any]], contract: str) -> pa.Table:
    """Rows with every column of the publisher's that the contract names. One that a row leaves out is empty."""
    columns = settings.read_yaml(settings.CONTRACTS / f"outside/{contract}.odcs.yaml")["schema"][0][
        "properties"
    ]
    names = [q["value"] for c in columns for q in c["customProperties"] if q["property"] == "sourceField"]
    assert not {c for row in rows for c in row} - {*names}, "a column no contract names"
    return pa.table({c: [row.get(c) for row in rows] for c in names})


def publish(lake: Lake, patch: pytest.MonkeyPatch, source: str, **files: Sequence[Mapping[str, Any]]) -> None:
    """Store invented files of a source of the real catalog: `publish(lake, patch, "winemag", train=[{"title": ...}])`.

    Each goes the way of the real one, in the form its publisher sends; only the checksum in the catalog is another.
    """
    catalog, folder = lake.root.parent / "catalog", lake.root.parent / f"sent-by-{source}"
    if not catalog.exists():
        shutil.copytree(settings.CATALOG, catalog)
    folder.mkdir()
    entry = settings.read_yaml(catalog / f"{source}.yaml")
    for contract, names in entry["contracts"].items():
        for name in names:
            spec, rows = entry["source"]["files"][name], files.pop(name, [])
            table = pa.Table.from_pylist(list(rows)) if "cut" in spec else in_table(rows, contract)
            (folder / name).write_bytes(_as_sent(spec, table))
            spec["sha256"] = warehouse.file_sha256(folder / name)
    assert not files, f"not files of {source}: {list(files)}"
    (catalog / f"{source}.yaml").write_text(yaml.safe_dump(entry, sort_keys=False))
    patch.setattr(settings, "CATALOG", catalog)
    outside.refresh(lake, source, folder)


def _as_sent(file: Mapping[str, Any], table: pa.Table) -> bytes:
    out = io.BytesIO()
    if "read_parquet" in file["read"]:
        pq.write_table(table, out)
    else:
        form = pa.csv.WriteOptions(delimiter=";" if "delim=';'" in file["read"] else ",")
        pa.csv.write_csv(table, out, form)
    return zipped(file["member"], out.getvalue()) if "member" in file else out.getvalue()


def export(lake: Lake, tables: Tables, *bottles: str, **manifest: Any) -> None:
    """What a build leaves behind: tables with these bottles in the cellar, made of the lines that are there now."""
    con = tables(mart_cellar_current=[{"bottle_id": b, "display_name": b} for b in bottles])
    (lake.root / "manifest.json").unlink(missing_ok=True)
    (lake.root / "warehouse").mkdir(exist_ok=True)
    known = {}
    for name in contracts.names("mart"):
        path = lake.root / "warehouse" / f"{name}.parquet"
        con.sql(f"SELECT * FROM {name}").write_parquet(f"{path}.new")
        Path(f"{path}.new").replace(path)
        known[name] = {"rows": 1, "sha256": warehouse.file_sha256(path)}
    about = {
        "as_of": settings.today().isoformat(),
        "built_at": settings.utcnow().isoformat(),
        "raw_sha256": lake.fingerprint(),
        "raw_files": [*lake.sources()],
        "definitions_sha256": warehouse.definitions(lake),
        "tables": known,
    }
    (lake.root / "manifest.json").write_text(json.dumps(about | manifest))


class FakeHub:
    """Stands in for HfApi: holds the files of a dataset, and remembers what each commit sent."""

    def __init__(self):
        self.private, self.files, self.fails = True, {}, None
        self.commits, self.created, self.down = [], [], None
        self.asked, self._as_of = [], {}

    @property
    def sha(self):
        return f"{len(self.commits):040}"

    def repo_info(self, dataset, repo_type):
        self.asked.append("the commit")
        if self.down:
            raise self.down
        return SimpleNamespace(private=self.private, sha=self.sha)

    def create_repo(self, dataset, repo_type, private, exist_ok):
        self.created.append((dataset, private))

    def list_repo_tree(self, dataset, recursive, revision, repo_type):
        assert recursive and revision == self.sha
        self.asked.append("the files")
        return [
            SimpleNamespace(path=name, size=len(data), blob_id=git_sha(data), lfs=None)
            for name, data in self.files.items()
        ]

    def hf_hub_download(self, dataset, name, repo_type, revision, local_dir):
        self.asked.append(name)
        if self.down:
            raise self.down
        path = local_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name not in self.at(revision):
            asked = httpx2.Request("GET", f"https://hub.test/{name}")
            raise RemoteEntryNotFoundError("404", response=httpx2.Response(404, request=asked))
        path.write_bytes(self.at(revision)[name])
        return str(path)

    def at(self, revision):
        """The files of a commit, to read them or to spoil them."""
        return self._as_of.setdefault(revision, dict(self.files))

    def snapshot_download(self, dataset, repo_type, revision, local_dir, allow_patterns):
        for name in allow_patterns:
            (local_dir / name).parent.mkdir(parents=True, exist_ok=True)
            (local_dir / name).write_bytes(self.files[name])

    def create_commit(self, dataset, operations, commit_message, repo_type, parent_commit):
        if self.fails:
            raise self.fails
        if parent_commit != self.sha:
            raise ValueError("412: the dataset has changed since")
        self.commits.append([o.path_in_repo for o in operations])
        self.files |= {o.path_in_repo: Path(o.path_or_fileobj).read_bytes() for o in operations}
        self._as_of[self.sha] = dict(self.files)
        return SimpleNamespace(commit_url=f"https://hub.test/{dataset}/commit/{len(self.commits)}")


def git_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> FakeHub:
    """The dataset of every lake that names one, held in memory."""
    hub = FakeHub()
    monkeypatch.setattr(lake_module, "_api", lambda: hub)
    return hub
