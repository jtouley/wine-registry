import hashlib
import json
import os
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from typing import ClassVar
from urllib.parse import unquote

import duckdb
import pytest
from huggingface_hub import HfApi

from wine_registry import lake as lake_module
from wine_registry import settings
from wine_registry.lake import HubError, Lake, LakeError


class NetworkDown(Exception):
    """Like the errors of the Hub client's HTTP library: neither an OSError nor a ValueError."""


class FakeHub:
    """Stands in for HfApi: remembers what is in the dataset and what each commit added."""

    def __init__(self, *, private=True, files=(), fails=None):
        self.private, self.files, self.fails = private, set(files), fails
        self.commits, self.created, self.down = [], [], None

    def repo_info(self, dataset, repo_type):
        if self.down:
            raise self.down
        return SimpleNamespace(private=self.private)

    def create_repo(self, dataset, repo_type, private, exist_ok):
        self.created.append((dataset, private))

    def list_repo_files(self, dataset, repo_type):
        return sorted(self.files)

    def create_commit(self, dataset, operations, commit_message, repo_type):
        if self.fails:
            raise self.fails
        added = [o.path_in_repo for o in operations]
        self.commits.append(added)
        self.files |= set(added)
        return SimpleNamespace(commit_url=f"https://hub.test/{dataset}/commit/{len(self.commits)}")


@pytest.fixture
def hub(monkeypatch):
    hub = FakeHub()
    monkeypatch.setattr(lake_module, "_api", lambda: hub)
    return hub


def note(lake: Lake, text: str) -> str:
    now = settings.utcnow()
    row = {"note_id": text, "bottle_id": "b", "opened_at": now, "recorded_at": now, "note_text": text}
    return lake.append("raw_tasting_notes", [row]).relative_to(lake.root).as_posix()


def test_a_public_dataset_is_refused(lake: Lake, hub):
    hub.private = False
    with pytest.raises(LakeError, match="public"):
        lake.connect_remote("someone/cellar")
    assert lake.remote is None


def test_a_dataset_made_public_later_gets_nothing(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    note(lake, "one")
    hub.private = False
    with pytest.raises(LakeError, match="public"):
        lake.push("Sync")
    assert hub.commits == []


def test_a_created_dataset_is_private(lake: Lake, hub):
    lake.connect_remote("someone/cellar", create=True)
    assert hub.created == [("someone/cellar", True)]


def test_an_empty_private_dataset_that_is_already_there_is_used_as_it_is(lake: Lake, hub):
    hub.files = {".gitattributes"}
    lake.connect_remote("someone/cellar")
    assert lake.remote == "someone/cellar" and hub.created == []
    path = note(lake, "one")
    assert lake.push("First").commit_url and hub.commits == [[path]]


def test_a_dataset_that_cannot_be_reached_is_not_set(lake: Lake, hub):
    hub.down = NetworkDown("no route\nmore")
    with pytest.raises(HubError, match="someone/cellar: NetworkDown: no route$"):
        lake.connect_remote("someone/cellar")
    assert lake.remote is None


@pytest.mark.parametrize("name", ["cellar", "a/b/c", "", "a b/c"])
def test_a_dataset_name_has_an_owner(lake: Lake, hub, name):
    with pytest.raises(LakeError, match="<owner>/<dataset>"):
        lake.connect_remote(name)


def test_a_push_adds_new_raw_files_and_replaces_only_rebuilt_ones(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    first = note(lake, "one")
    (lake.root / "warehouse").mkdir()
    (lake.root / "warehouse" / "dim_wines.parquet").write_bytes(b"1")
    (lake.root / "manifest.json").write_text("{}")
    (lake.root / ".build").mkdir()
    (lake.root / ".build" / "registry.duckdb").write_bytes(b"x")
    assert lake.push("One").commit_url.endswith("/commit/1")
    second = note(lake, "two")
    lake.push("Two")
    assert set(hub.commits[0]) == {first, "warehouse/dim_wines.parquet", "manifest.json"}
    assert set(hub.commits[1]) == {second, "warehouse/dim_wines.parquet", "manifest.json"}


@pytest.mark.parametrize("error", [ConnectionError("down"), ValueError("down"), NetworkDown("down")])
@pytest.mark.parametrize("step", ["down", "fails"])
def test_a_failed_push_keeps_the_line_for_the_next_one(lake: Lake, hub, step, error):
    lake.connect_remote("someone/cellar")
    path = note(lake, "one")
    setattr(hub, step, error)
    sync = lake.push("One")
    assert sync.commit_url is None and "next sync" in sync.detail and type(error).__name__ in sync.detail
    setattr(hub, step, None)
    lake.push("Again")
    assert path in hub.commits[0]


def test_without_a_dataset_nothing_is_sent_and_it_says_so(lake: Lake):
    assert "no dataset is set" in lake.push("Sync").detail
    with pytest.raises(LakeError, match="init --remote"):
        lake.pull()


# --- pull: the real client against a server on this computer -------------------------------------------------------

LINE = "raw/tasting_notes/dt=2026-01-01/010203000000-0123abcd.jsonl"
BLOB = f"blobs/images/{hashlib.sha256(b'image').hexdigest()[:2]}/{hashlib.sha256(b'image').hexdigest()}.jpg"
SNAPSHOT = "raw/external_snapshots/invented-1.0.parquet"


class Dataset(BaseHTTPRequestHandler):
    """The few answers of the Hub that a pull needs. `status` answers every request, `sends` only the files."""

    files: ClassVar[dict[str, bytes]] = {}
    status, sends = 200, 200
    keys: ClassVar[set[str | None]] = set()

    def log_message(self, *_):
        pass

    def do_HEAD(self):
        self.keys.add(self.headers["Authorization"])
        path, code = unquote(self.path.split("?")[0]), self.status
        if "/resolve/" in path:
            body, code = self.files[path.split("/resolve/")[1].partition("/")[2]], max(code, self.sends)
        elif "/tree/" in path:
            body = json.dumps([self.entry(name, data) for name, data in self.files.items()]).encode()
        else:
            body = json.dumps({"id": "someone/cellar", "private": True, "sha": "1" * 40}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", f'"{hashlib.sha1(body).hexdigest()}"')
        self.send_header("X-Repo-Commit", "1" * 40)
        self.end_headers()
        return body

    def do_GET(self):
        self.wfile.write(self.do_HEAD())

    @staticmethod
    def entry(name, data):
        git = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        found = {"type": "file", "path": name, "size": len(data), "oid": git}
        if name.startswith("blobs/"):
            sha = hashlib.sha256(data).hexdigest()
            found["lfs"] = {"oid": sha, "size": len(data), "pointerSize": 130}
        return found


def at(monkeypatch, port: int) -> None:
    """Point the client that the lake makes at this computer, its downloads included."""
    monkeypatch.setattr("huggingface_hub.HfApi", partial(HfApi, endpoint=f"http://127.0.0.1:{port}"))


@pytest.fixture
def dataset(lake: Lake, monkeypatch):
    """A dataset with one note, one photo, one snapshot and the owner's settings, set as the lake's remote."""
    files = {LINE: b"{}\n", BLOB: b"image", SNAPSHOT: b"1", "profile.yaml": b"{}", "manifest.json": b"{}"}
    handler = type("Handler", (Dataset,), {"files": files | {".gitattributes": b""}, "keys": set()})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    at(monkeypatch, server.server_port)
    monkeypatch.setenv("HF_TOKEN", "hf_invented\n")
    (lake.root / ".remote.json").write_text('{"dataset": "someone/cellar"}')
    yield handler
    server.shutdown()
    server.server_close()


def held(lake: Lake) -> set[str]:
    found = (p.relative_to(lake.root) for p in lake.root.rglob("*") if p.is_file())
    return {p.as_posix() for p in found if not p.parts[0].startswith(".")}


def test_a_pull_brings_photos_raw_files_and_settings_once(lake: Lake, dataset):
    dataset.files |= {"raw/stray.docx": b"1", "blobs/images/no.txt": b"1"}
    assert lake.pull() == 2
    assert held(lake) == {LINE, BLOB, SNAPSHOT, "profile.yaml"}
    assert (lake.root / BLOB).read_bytes() == b"image"
    assert dataset.keys == {"Bearer hf_invented"}, "the line end of the key is not sent"
    (lake.root / "profile.yaml").write_text("liking_threshold: 8")
    assert lake.pull() == 0
    assert (lake.root / "profile.yaml").read_text() == "liking_threshold: 8", "the owner's file is kept"


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_a_refused_pull_is_an_error_not_an_empty_one(lake: Lake, dataset, status):
    dataset.status = status
    with pytest.raises(HubError, match="someone/cellar"):
        lake.pull()


def test_a_pull_without_a_network_is_an_error(lake: Lake, dataset, monkeypatch):
    at(monkeypatch, 9)
    with pytest.raises(HubError, match="someone/cellar: ConnectError"):
        lake.pull()


def test_a_pull_whose_files_do_not_arrive_is_an_error(lake: Lake, dataset, monkeypatch):
    dataset.sends = 404
    with pytest.raises(HubError):
        lake.pull()
    # The client may also say nothing and give back the folder it has.
    monkeypatch.setattr(HfApi, "snapshot_download", lambda *a, **k: str(lake.root))
    with pytest.raises(HubError, match="did not arrive"):
        lake.pull()


@pytest.mark.parametrize("name", [LINE, BLOB])
def test_a_pull_never_replaces_a_file_that_differs(lake: Lake, dataset, name):
    mine = lake.root / name
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"[]\n")
    with pytest.raises(LakeError, match=name):
        lake.pull()
    assert mine.read_bytes() == b"[]\n" and held(lake) == {name}


# --- the key -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["hf_invented\n", " hf_invented ", "hf_invented\nhf_invented"])
def test_the_key_is_never_in_an_answer(lake: Lake, dataset, hub, monkeypatch, key):
    monkeypatch.setenv("HF_TOKEN", key)
    hub.down = NetworkDown(f"Illegal header value {f'Bearer {key}'.encode()!r}" + "x" * 300)
    with pytest.raises(HubError) as error:
        lake.connect_remote("someone/cellar")
    assert "Illegal header" in str(error.value) and "invented" not in str(error.value)
    assert error.value.__cause__ is None, "a traceback would show it"
    assert "invented" not in lake.push("Sync").detail


# --- files ---------------------------------------------------------------------------------------------------------


def test_only_files_of_the_lake_are_sent_and_the_others_are_named(lake: Lake, hub, tmp_path):
    lake.connect_remote("someone/cellar")
    sha, photo = lake.put_blob(b"image", "jpg")
    mine = note(lake, "one")
    outside = tmp_path / "private.txt"
    outside.write_text("private")
    strays = [
        "raw/private.docx",
        "raw/.hid/z.txt",
        "raw/tasting_notes/dt=2026-01-01/mine.jsonl",
        "blobs/a.jpg",
    ]
    for name in strays:
        (lake.root / name).parent.mkdir(parents=True, exist_ok=True)
        (lake.root / name).write_text("private")
    links = [LINE, "profile.yaml", "blobs/images/link"]
    for name in links:
        (lake.root / name).symlink_to(outside)
    (lake.root / "warehouse").mkdir()
    (lake.root / "warehouse" / "dim_wines.parquet").write_bytes(b"1")
    (lake.root / "warehouse" / "prices.parquet").write_bytes(b"1")
    (lake.root / "raw" / "1.jsonl.ab.partial").write_text("{")
    sync = lake.push("Sync")
    assert set(hub.commits[0]) == {
        mine,
        photo.relative_to(lake.root).as_posix(),
        "warehouse/dim_wines.parquet",
    }
    assert "2 new files; left out, not files of the lake: " in sync.detail and "and 2 more" in sync.detail
    assert set(lake._to_send()[2]) == {*strays, *links}


def test_a_damaged_remote_file_is_a_reason_not_a_crash(lake: Lake):
    (lake.root / ".remote.json").write_text('{"dataset": "some')
    assert "damaged" in lake.push("Sync").detail
    with pytest.raises(LakeError, match="init --remote"):
        lake.pull()


def test_a_line_that_cannot_be_encoded_leaves_nothing_behind(lake: Lake):
    with pytest.raises(ValueError):
        note(lake, "half a character \ud800")
    assert [p for p in lake.root.rglob("*") if p.is_file()] == []


def test_a_blob_is_stored_once_under_its_hash(lake: Lake):
    sha, path = lake.put_blob(b"image bytes", "jpg")
    assert sha == hashlib.sha256(b"image bytes").hexdigest()
    before = path.stat().st_mtime_ns
    assert lake.put_blob(b"image bytes", "jpg") == (sha, path) and path.stat().st_mtime_ns == before
    assert lake.blob_uri(path).endswith(f"/blobs/images/{sha[:2]}/{sha}.jpg")
    assert not list(lake.root.rglob("*.partial"))


@pytest.mark.parametrize("damaged", [b"", b"imagE bytes"])
def test_a_damaged_photo_is_repaired_when_it_is_stored_again(lake: Lake, damaged):
    sha, path = lake.put_blob(b"image bytes", "jpg")
    path.write_bytes(damaged)
    assert lake.put_blob(b"image bytes", "jpg") == (sha, path) and path.read_bytes() == b"image bytes"


def test_a_photo_under_another_extension_is_the_same_photo(lake: Lake):
    stored = lake.put_blob(b"image bytes", "jpg")
    assert lake.put_blob(b"image bytes", "jpeg") == stored


def test_a_file_is_on_the_disk_before_it_gets_its_name(lake: Lake, monkeypatch):
    synced = []
    real = os.fsync

    def fsync(file):
        synced.append((os.fstat(file).st_size, len(list(lake.root.rglob("*.jpg")))))
        real(file)

    monkeypatch.setattr(os, "fsync", fsync)
    lake.put_blob(b"image bytes", "jpg")
    assert synced[0] == (len(b"image bytes"), 0)


def test_photos_stored_before_a_dataset_was_set_get_its_address_in_the_tables(lake: Lake, hub, tmp_path):
    sha, path = lake.put_blob(b"image", "jpg")
    now = settings.utcnow()
    row = {"photo_sha256": sha, "hf_blob_uri": lake.blob_uri(path), "media_type": "image/jpeg"}
    row |= {"photo_role": "front_label", "extraction_status": "skipped", "captured_at_source": "ingest"}
    lake.append("raw_bottle_photos", [row | {"captured_at": now, "ingested_at": now}])
    lake.connect_remote("someone/cellar")
    lake.stage("raw_bottle_photos", tmp_path / "photos.parquet")
    [(uri,)] = duckdb.sql(f"SELECT hf_blob_uri FROM '{tmp_path / 'photos.parquet'}'").fetchall()
    assert uri == f"hf://datasets/someone/cellar/{path.relative_to(lake.root).as_posix()}"
