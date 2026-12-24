import hashlib
from types import SimpleNamespace

import pytest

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


@pytest.mark.parametrize("has_settings", [False, True])
def test_a_pull_brings_raw_files_and_settings_only_where_there_are_none(
    lake: Lake, hub, monkeypatch, has_settings
):
    asked = {}

    def download(dataset, repo_type, local_dir, allow_patterns):
        asked[dataset] = allow_patterns
        folder = local_dir / "raw" / "tasting_notes" / "dt=2026-01-01"
        folder.mkdir(parents=True)
        (folder / "one.jsonl").write_text("{}\n")

    monkeypatch.setattr("huggingface_hub.snapshot_download", download)
    lake.connect_remote("someone/cellar")
    if has_settings:
        (lake.root / "profile.yaml").write_text("{}")
    assert lake.pull() == 1
    assert asked == {"someone/cellar": ["blobs/*", "raw/*"] + ([] if has_settings else ["profile.yaml"])}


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
