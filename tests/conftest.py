"""Shared fixtures. Every wine, price and note in the tests is invented."""

from __future__ import annotations

import hashlib
import importlib.util
import socket
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import duckdb
import pytest

from wine_registry import contracts, settings
from wine_registry import lake as lake_module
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


class FakeHub:
    """Stands in for HfApi: holds the files of a dataset, and remembers what each commit sent."""

    def __init__(self):
        self.private, self.files, self.fails = True, {}, None
        self.commits, self.created, self.down = [], [], None

    @property
    def sha(self):
        return f"{len(self.commits):040}"

    def repo_info(self, dataset, repo_type):
        if self.down:
            raise self.down
        return SimpleNamespace(private=self.private, sha=self.sha)

    def create_repo(self, dataset, repo_type, private, exist_ok):
        self.created.append((dataset, private))

    def list_repo_tree(self, dataset, recursive, revision, repo_type):
        assert recursive and revision == self.sha
        return [
            SimpleNamespace(path=name, size=len(data), blob_id=git_sha(data), lfs=None)
            for name, data in self.files.items()
        ]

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
        return SimpleNamespace(commit_url=f"https://hub.test/{dataset}/commit/{len(self.commits)}")


def git_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> FakeHub:
    """The dataset of every lake that names one, held in memory."""
    hub = FakeHub()
    monkeypatch.setattr(lake_module, "_api", lambda: hub)
    return hub
