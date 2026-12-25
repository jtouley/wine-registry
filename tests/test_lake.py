import hashlib
import json
import logging
import os
import traceback
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar
from urllib.parse import unquote

import duckdb
import pytest
from conftest import export, git_sha
from huggingface_hub import HfApi, constants

from wine_registry import finished, settings
from wine_registry.lake import HubError, Lake, LakeError, Pull


class NetworkDown(Exception):
    """Like the errors of the Hub client's HTTP library: neither an OSError nor a ValueError."""


def note(lake: Lake, text: str) -> str:
    now = settings.utcnow()
    row = {"note_id": text, "bottle_id": "b", "opened_at": now, "recorded_at": now, "note_text": text}
    return lake.append("raw_tasting_notes", [row]).relative_to(lake.root).as_posix()


TABLES = {"warehouse/dim_wines.parquet", "manifest.json"}


def build(lake: Lake) -> None:
    """Tables as a build leaves them, with the number of notes for their content."""
    (lake.root / "warehouse").mkdir(exist_ok=True)
    (lake.root / "warehouse" / "dim_wines.parquet").write_bytes(b"%d" % len(lake.files("raw_tasting_notes")))
    (lake.root / "manifest.json").write_text(json.dumps({"raw_sha256": lake.fingerprint()}))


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
    hub.files = {".gitattributes": b""}
    assert lake.connect_remote("someone/cellar") == 0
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
    build(lake)
    (lake.root / ".build").mkdir()
    (lake.root / ".build" / "registry.duckdb").write_bytes(b"x")
    sync = lake.push("One")
    assert sync.commit_url.endswith("/commit/1") and sync.complete
    second = note(lake, "two")
    build(lake)
    assert lake.push("Two").complete
    assert set(hub.commits[0]) == {first, *TABLES}
    assert set(hub.commits[1]) == {second, *TABLES}


@pytest.fixture
def two_computers(tmp_path, hub):
    """Two lakes of one dataset: the first has sent a note, its tables and its settings, the second is new."""
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    first.connect_remote("someone/cellar")
    note(first, "one")
    build(first)
    (first.root / "profile.yaml").write_text("liking_threshold: 8.5")
    assert first.push("One").complete
    return first, second


def test_a_computer_that_lacks_files_adds_its_own_and_replaces_nothing(two_computers, hub):
    first, second = two_computers
    assert second.connect_remote("someone/cellar") == 2, "the note and the settings are not here"
    mine = note(second, "two")
    build(second)
    (second.root / "profile.yaml").write_text("liking_threshold: 7")
    sync = second.push("Two")
    assert hub.commits[1] == [mine] and hub.files["warehouse/dim_wines.parquet"] == b"1"
    assert not sync.complete and sync.commit_url and "sync --pull` first" in sync.detail
    (second.root / "profile.yaml").unlink()
    assert second.pull().new_raw_files == 1 and first.pull().new_raw_files == 1
    build(second)
    assert second.push("Both").complete and hub.files["warehouse/dim_wines.parquet"] == b"2"
    assert hub.files["profile.yaml"] == b"liking_threshold: 8.5"


def test_of_two_settings_neither_is_replaced_until_the_owner_says_so(two_computers, hub):
    first, _ = two_computers
    (first.root / "profile.yaml").write_text("liking_threshold: 7")
    new = note(first, "two")
    build(first)
    sync = first.push("Two")
    assert hub.commits[1] == [new] and not sync.complete and "--replace-settings" in sync.detail
    [said] = first.pull().notes
    assert "Yours was kept" in said and "--replace-settings" in said
    assert (first.root / "profile.yaml").read_text() == "liking_threshold: 7"
    assert first.push("Mine", replace_settings=True).complete
    assert hub.files["profile.yaml"] == b"liking_threshold: 7" and first.pull().notes == []


def test_tables_older_than_the_lines_are_not_sent_and_it_says_so(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    build(lake)
    new = note(lake, "one")
    sync = lake.push("Sync")
    assert hub.commits == [[new]] and not sync.complete and "wine-registry build" in sync.detail


def test_a_sync_of_another_computer_in_between_is_not_overwritten(two_computers, hub, monkeypatch):
    first, second = two_computers
    second.connect_remote("someone/cellar")
    second.pull()
    note(second, "two")
    listed = hub.list_repo_tree

    def meanwhile(*args, **options):
        found = listed(*args, **options)
        monkeypatch.setattr(hub, "list_repo_tree", listed)
        note(first, "three")
        first.push("Three")
        return found

    monkeypatch.setattr(hub, "list_repo_tree", meanwhile)
    sync = second.push("Two")
    assert sync.commit_url is None and "next sync" in sync.detail and len(hub.commits) == 2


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
    status, sends, private = 200, 200, True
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
            body = json.dumps({"id": "someone/cellar", "private": self.private, "sha": "1" * 40}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", f'"{hashlib.sha1(body, usedforsecurity=False).hexdigest()}"')
        self.send_header("X-Repo-Commit", "1" * 40)
        if self.status == 404:
            self.send_header("X-Error-Code", "RepoNotFound")
        self.end_headers()
        return body

    def do_GET(self):
        self.wfile.write(self.do_HEAD())

    def do_POST(self):
        """What a sync asks: a new dataset, how to send each file, and to take them all."""
        self.keys.add(self.headers["Authorization"])
        asked = self.rfile.read(int(self.headers["Content-Length"]))
        answer = {
            "url": "https://huggingface.co/datasets/someone/cellar",
            "commitUrl": "https://huggingface.co/datasets/someone/cellar/commit/1",
            "commitOid": "1" * 40,
        }
        if "/preupload/" in self.path:
            files = json.loads(asked)["files"]
            answer = {"files": [f | {"uploadMode": "regular", "shouldIgnore": False} for f in files]}
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def entry(name, data):
        found = {"type": "file", "path": name, "size": len(data), "oid": git_sha(data)}
        if name.startswith("blobs/"):
            sha = hashlib.sha256(data).hexdigest()
            found["lfs"] = {"oid": sha, "size": len(data), "pointerSize": 130}
        return found


def at(monkeypatch, port: int) -> None:
    """Point the client that the lake makes at this computer, its downloads included."""
    monkeypatch.setattr("huggingface_hub.HfApi", partial(HfApi, endpoint=f"http://127.0.0.1:{port}"))


@pytest.fixture
def dataset(lake: Lake, signed_in, monkeypatch):
    """A dataset with one note, one photo, one snapshot and the owner's settings, set as the lake's remote."""
    files = {LINE: b"{}\n", BLOB: b"image", SNAPSHOT: b"1", "profile.yaml": b"{}", "manifest.json": b"{}"}
    handler = type("Handler", (Dataset,), {"files": files | {".gitattributes": b""}, "keys": set()})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    Thread(target=server.serve_forever, daemon=True).start()
    at(monkeypatch, server.server_port)
    (lake.root / ".remote.json").write_text('{"dataset": "someone/cellar"}')
    yield handler
    server.shutdown()
    server.server_close()


def held(lake: Lake) -> set[str]:
    found = (p.relative_to(lake.root) for p in lake.root.rglob("*") if p.is_file())
    return {p.as_posix() for p in found if not p.parts[0].startswith(".")}


def test_a_pull_brings_photos_raw_files_and_settings_once(lake: Lake, dataset, signed_in):
    dataset.files |= {"raw/stray.docx": b"1", "blobs/images/no.txt": b"1"}
    assert lake.pull() == Pull(2, [])
    assert held(lake) == {LINE, BLOB, SNAPSHOT, "profile.yaml"}
    assert (lake.root / BLOB).read_bytes() == b"image"
    assert dataset.keys == {f"Bearer {signed_in}"}, "the line end of the key is not sent"
    (lake.root / "profile.yaml").write_text("liking_threshold: 8")
    assert lake.pull().new_raw_files == 0
    assert (lake.root / "profile.yaml").read_text() == "liking_threshold: 8", "the owner's file is kept"


def test_a_new_dataset_and_a_sync_carry_the_key(lake: Lake, dataset, signed_in):
    lake.connect_remote("someone/cellar", create=True)
    note(lake, "one")
    assert lake.push("One").commit_url.endswith("/cellar/commit/1")
    assert dataset.keys == {f"Bearer {signed_in}"}


def test_one_file_is_fetched_without_touching_the_lake(lake: Lake, dataset, signed_in, tmp_path):
    before, state = held(lake), lake.look()
    assert (state.commit, state.private, set(state.files)) == (
        "1" * 40,
        True,
        {LINE, BLOB, SNAPSHOT, "profile.yaml"},
    )
    assert lake.fetch("manifest.json", state, tmp_path / "aside").read_bytes() == b"{}"
    assert held(lake) == before
    assert dataset.keys == {f"Bearer {signed_in}"}


def test_the_dataset_tells_what_a_build_from_it_would_read(lake: Lake, dataset):
    original = f"raw/outside/{hashlib.sha256(b'sent').hexdigest()}"
    dataset.files[original] = b"sent"
    state = lake.look()
    assert state.sources() == {LINE: 3, SNAPSHOT: 1, original: 4}
    lake.pull()
    assert lake.sources() == state.sources()
    before = lake.fingerprint()
    (lake.root / "raw/outside/.DS_Store").write_bytes(b"left by a file manager")
    assert lake.fingerprint() == before
    lake.put_outside(b"another")
    assert lake.fingerprint() != before, "the tables are to be built again"


def test_a_pull_says_that_the_dataset_became_public(lake: Lake, dataset):
    dataset.private = False
    pulled = lake.pull()
    assert pulled.new_raw_files == 2 and "someone/cellar is public" in pulled.notes[0]


def test_a_dataset_that_is_not_there_is_answered_with_what_to_do(lake: Lake, dataset):
    dataset.status = 404
    with pytest.raises(HubError, match="hf auth login.*--create"):
        lake.connect_remote("someone/cellar")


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


@pytest.mark.parametrize(("name", "only_lines"), [(LINE, False), (LINE, True), (BLOB, False)])
def test_a_pull_never_replaces_a_file_that_differs(lake: Lake, dataset, name, only_lines):
    mine = lake.root / name
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"[]\n")
    with pytest.raises(LakeError, match=name):
        lake.pull(only_lines=only_lines)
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


def test_without_a_key_nothing_is_asked_and_the_way_to_sign_in_is_named(lake: Lake, dataset, monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    Path(constants.HF_TOKEN_PATH).unlink(missing_ok=True)
    with pytest.raises(HubError, match="hf auth login"):
        lake.connect_remote("someone/cellar")
    assert dataset.keys == set()


def test_a_damaged_saved_login_is_never_in_an_answer(lake: Lake, dataset, monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    Path(constants.HF_TOKEN_PATH).write_text("hf_inv\0ented")
    with pytest.raises(HubError, match="Illegal header value b'Bearer <the key>$") as error:
        lake.connect_remote("someone/cellar")
    assert error.value.__cause__ is None, "a traceback would show it"


@pytest.mark.parametrize("why", ["expired", "of somebody else", "of somebody who may not", "missing"])
def test_a_reader_is_told_what_is_wrong_with_the_key_and_the_key_is_nowhere(
    lake: Lake, dataset, signed_in, tables, tmp_path, monkeypatch, caplog, why
):
    """The site answers as the real one does: it does not say that a private dataset is there."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", -1.0)
    elsewhere = Lake(tmp_path / "elsewhere")
    elsewhere.root.mkdir()
    export(elsewhere, tables)
    for path in (elsewhere.root / "manifest.json", *elsewhere.root.glob("warehouse/*")):
        dataset.files[path.relative_to(elsewhere.root).as_posix()] = path.read_bytes()

    def ask() -> str:
        with finished.tables(lake) as reading:
            assert reading.con.execute("SELECT count(*) FROM dim_wines").fetchall() == [(0,)]
            return " ".join(reading.notes)

    if why == "missing":
        monkeypatch.delenv("HF_TOKEN", raising=False)
        Path(constants.HF_TOKEN_PATH).unlink(missing_ok=True)
    dataset.status = {"expired": 401, "of somebody else": 404, "of somebody who may not": 403}.get(why, 200)
    with pytest.raises(HubError) as error:
        ask()
    monkeypatch.setenv("HF_TOKEN", signed_in)
    dataset.status = 200
    ask()
    dataset.status = 401
    note = ask()
    assert "could not be looked at now: someone/cellar: " in note
    told = [str(error.value), note, caplog.text, "".join(traceback.format_exception(error.value))]
    if why in ("of somebody else", "missing"):
        assert "hf auth login" in told[0]
    here = b"".join(p.read_bytes() for p in lake.root.rglob("*") if p.is_file())
    assert not any(signed_in in text for text in told) and signed_in.encode() not in here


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
    build(lake)
    (lake.root / "warehouse" / "prices.parquet").write_bytes(b"1")
    (lake.root / "raw" / "1.jsonl.ab.partial").write_text("{")
    sync = lake.push("Sync")
    assert set(hub.commits[0]) == {
        mine,
        photo.relative_to(lake.root).as_posix(),
        *TABLES,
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
    [(uri,)] = duckdb.sql(f"SELECT hf_blob_uri FROM '{tmp_path / 'photos.parquet'}'").fetchall()  # noqa: S608 - invented rows in the test's own database
    assert uri == f"hf://datasets/someone/cellar/{path.relative_to(lake.root).as_posix()}"
