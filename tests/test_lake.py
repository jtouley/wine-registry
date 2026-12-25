import hashlib
import json
import logging
import os
import traceback
from datetime import datetime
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

from wine_registry import contracts, finished, settings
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
    assert sync.tables_stay is None, "a caller can try again"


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


# --- two computers, or two versions, and one dataset -----------------------------------------------------------------


def later(lake: Lake, table: str, row: dict, **change) -> str:
    """A line written now, as each of two computers may write it: its table's time column is the only one filled in."""
    now = {contracts.load(table).custom("latestBy"): settings.utcnow()}
    return lake.append(table, [row | change | now]).relative_to(lake.root).as_posix()


def bought(lake: Lake, price: float, **change) -> str:
    """One bottle of a cellar file, whose ids follow from the file."""
    bottle = {
        "event_id": "from-the-file",
        "bottle_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12,
        "wine_id": "w",
    }
    bottle |= {"event_type": "acquired", "occurred_at": settings.utcnow(), "purchase_price_usd": price}
    return later(lake, "raw_bottle_events", bottle, **change)


GOOD = {
    "note_id": "n",
    "bottle_id": "b",
    "opened_at": "2026-01-01T00:00:00",
    "recorded_at": "2026-01-01T00:00:00",
}


@pytest.mark.parametrize(
    ("bad", "said"),
    [
        ('{"note_id": "n", ', "is not JSON"),
        ("[]", "is not JSON of one line of a table"),
        ("", "is not JSON"),
        (json.dumps(GOOD | {"acidity": "sour"}), "sour"),
        (json.dumps(GOOD | {"acidity": 99}), "acidity_limits"),
        (json.dumps(GOOD | {"bottle_id": None}), "a_bottle_or_a_wine"),
        (json.dumps(GOOD | {"photo_sha256": "0" * 64}), "photo_sha256_exists_in_raw_bottle_photos"),
        (json.dumps(GOOD | {"note_txt": "slip"}), "no column note_txt"),
    ],
)
def test_a_line_no_build_can_read_is_not_sent_and_the_others_go(lake: Lake, hub, bad, said):
    lake.connect_remote("someone/cellar")
    fine, spoilt = note(lake, "one"), note(lake, "two")
    whole = (lake.root / spoilt).read_bytes()
    (lake.root / spoilt).write_bytes(whole + bad.encode() + b"\n" + whole.replace(b'"two"', b'"three"'))
    here = {p: p.read_bytes() for p in lake.root.rglob("*.jsonl")}
    build(lake)
    sync = lake.push("Sync")
    assert hub.commits == [[fine]] and not sync.complete and sync.tables_stay
    assert f"{spoilt} line 2" in sync.detail and said in sync.detail and fine not in sync.detail
    assert "move the file out of the lake" in sync.detail
    assert here == {p: p.read_bytes() for p in lake.root.rglob("*.jsonl")}
    assert lake.push("Once more").commit_url is None and len(hub.commits) == 1
    (lake.root / spoilt).write_bytes(whole)
    build(lake)
    assert lake.push("Again").complete and set(hub.commits[1]) == {spoilt, *TABLES}


def test_an_id_that_stands_twice_in_one_file_is_refused_with_the_file_and_the_id(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    path = note(lake, "one")
    (lake.root / path).write_bytes((lake.root / path).read_bytes() * 2)
    sync = lake.push("Sync")
    assert hub.commits == [] and path in sync.detail and "note_id 'one'" in sync.detail


def test_a_line_in_the_dataset_that_cannot_be_read_holds_up_no_other_line(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    photos = LINE.replace("tasting_notes", "extractions")
    hub.files[photos] = b"{\n"
    mine = note(lake, "one")
    lake.pull()
    assert lake.push("Sync").commit_url and hub.commits == [[mine]]


def test_a_file_that_differs_from_the_one_in_the_dataset_is_named_and_new_lines_go(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    path = note(lake, "one")
    lake.push("One")
    whole = (lake.root / path).read_bytes()
    (lake.root / path).write_bytes(b"{" + b" " * 9)
    new = note(lake, "two")
    build(lake)
    sync = lake.push("Sync")
    assert hub.commits[1:] == [[new]] and hub.files[path] == whole and not sync.complete
    assert path in sync.detail and "differ" in sync.detail and "sync --pull" in sync.detail
    (lake.root / path).unlink()
    lake.pull()
    build(lake)
    assert (lake.root / path).read_bytes() == whole and lake.push("Again").complete


def test_an_empty_file_is_not_sent(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    path = note(lake, "one")
    whole = (lake.root / path).read_bytes()
    (lake.root / path).write_bytes(b"")
    assert f"{path} is empty" in lake.push("Sync").detail and hub.commits == []
    (lake.root / path).write_bytes(whole)
    assert lake.push("Again").commit_url


def test_the_name_of_an_unknown_column_is_cut(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    path = note(lake, "one")
    (lake.root / path).write_text(json.dumps(GOOD | {"x" * 200: 1}))
    detail = lake.push("Sync").detail
    assert "x" * 40 in detail and "x" * 41 not in detail


def remark(lake: Lake, remark_id: str, **said) -> str:
    row = {"remark_id": remark_id, "kind": contracts.enum("raw_taste_remarks", "kind")[0], "words": "crisp"}
    row |= {"meant_for": "themselves", "taken_back": False} | said
    return later(lake, "raw_taste_remarks", row)


@pytest.mark.parametrize(
    "wrong", [{"kind": "of_a_newer_version"}, {"about_kind": "bottle", "about": ["elsewhere"]}]
)
def test_a_line_of_the_dataset_that_breaks_a_rule_is_not_held_against_a_new_one(lake: Lake, hub, wrong):
    lake.connect_remote("someone/cellar")
    first = remark(lake, "first")
    line = json.loads((lake.root / first).read_text()) | {"remark_id": "theirs"} | wrong
    hub.files[LINE.replace("tasting_notes", "taste_remarks")] = (json.dumps(line) + "\n").encode()
    lake.pull()
    second = remark(lake, "second", replaces="first")  # append is held up by it as little
    sync = lake.push("Sync")
    assert hub.commits == [[first, second]] and "not sent" not in sync.detail


def test_of_several_new_lines_only_the_wrong_one_is_named(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    fine, wrong = remark(lake, "fine"), remark(lake, "wrong")
    line = (lake.root / wrong).read_text()
    (lake.root / wrong).write_text(line.replace('"wrong"', '"right"') + line.replace('"crisp"', '" "'))
    sync = lake.push("Sync")
    assert hub.commits == [[fine]] and f"{wrong} line 2: " in sync.detail and fine not in sync.detail


def test_a_line_without_its_id_is_refused(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    path = remark(lake, "one")
    (lake.root / path).write_text((lake.root / path).read_text().replace('"one"', "null"))
    assert "remark_id_required" in lake.push("Sync").detail and hub.commits == []


def test_a_line_that_needs_one_that_is_not_sent_waits_for_it(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    fine = remark(lake, "fine")
    first, second = remark(lake, "first"), remark(lake, "second", replaces="first")
    third = remark(lake, "third", replaces="second")
    whole = (lake.root / first).read_bytes()
    (lake.root / first).write_bytes(b"{")
    sync = lake.push("Sync")
    assert hub.commits == [[fine]] and all(name in sync.detail for name in (first, second, third))
    (lake.root / first).write_bytes(whole)
    lake.push("Again")
    assert hub.commits[1] == [first, second, third]


def test_a_damaged_older_file_does_not_hide_a_new_line_that_breaks_a_rule(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    old = remark(lake, "old")
    lake.push("Old")
    fine, wrong = remark(lake, "fine"), remark(lake, "wrong")
    (lake.root / wrong).write_text((lake.root / wrong).read_text().replace('"crisp"', '" "'))
    (lake.root / old).write_bytes(b"{")
    sync = lake.push("Sync")
    assert hub.commits[1:] == [[fine]] and wrong in sync.detail and old in sync.detail


def test_new_files_are_checked_together_and_not_one_by_one(lake: Lake, hub, monkeypatch):
    lake.connect_remote("someone/cellar")
    for text in "abcdef":
        note(lake, text)
        remark(lake, text)
    checked, real = [], Lake._keeps_its_contract
    monkeypatch.setattr(Lake, "_keeps_its_contract", lambda *a, **k: checked.append(a[1]) or real(*a, **k))
    assert lake.push("Sync").commit_url and sorted(checked) == ["raw_taste_remarks", "raw_tasting_notes"]


def test_two_lines_that_say_something_else_under_one_id_are_named(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    for computer in (first, second):
        computer.connect_remote("someone/cellar")
    one = bought(first, 20.0)
    first.push("One")
    two = bought(second, 30.0)
    assert second.push("Two").commit_url
    unaware = "two computers said something different"
    for computer, how in (
        (first, "If you did not"),
        (second, unaware),
        (Lake(tmp_path / "third"), "If you did not"),
    ):
        computer.connect_remote("someone/cellar")
        [said] = computer.pull().notes
        assert "event_id 'from-the-file' (purchase_price_usd)" in said and how in said
        assert said.index(one) < said.index(two) and "last" in said
        assert computer.pull().notes == [], "it is said when the line arrives"
        assert {one, two} <= held(computer)
    bought(second, 25.0, event_id="another")
    second.push("Another")
    assert first.pull() == Pull(1, []), "nor is it said again when another line of that table arrives"


def test_a_line_that_was_not_sent_yet_is_no_correction(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    first.connect_remote("someone/cellar")
    second.connect_remote("someone/cellar")
    bought(second, 30.0)
    bought(first, 20.0)
    first.push("One")
    [said] = second.pull().notes
    assert "two computers said something different" in said


PHOTO = {
    "photo_sha256": "0" * 64,
    "hf_blob_uri": f"hf://datasets/someone/cellar/blobs/images/00/{'0' * 64}.jpg",
    "media_type": "image/jpeg",
    "photo_role": "front_label",
    "extraction_status": "skipped",
    "captured_at": datetime(2026, 1, 1),
    "captured_at_source": "ingest",
}


def test_a_photo_read_on_two_computers_is_named_though_it_may_be_read_again(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    first.connect_remote("someone/cellar")
    second.connect_remote("someone/cellar")
    later(first, "raw_bottle_photos", PHOTO)
    first.push("One")
    later(second, "raw_bottle_photos", PHOTO, extraction_status="refused")
    [said] = second.pull().notes
    assert "two computers" in said and "(extraction_status)" in said


def test_a_key_of_two_columns_is_compared_as_a_whole(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    first.connect_remote("someone/cellar")
    later(first, "raw_bottle_photos", PHOTO)
    for label, purpose in ((1, "cellar"), (2, "past"), (2, "drinking")):
        later(
            first, "raw_label_purposes", {"photo_sha256": "0" * 64, "photo_label": label, "purpose": purpose}
        )
    first.push("One")
    second.connect_remote("someone/cellar")
    [said] = second.pull().notes
    assert "photo_label 2 (purpose)" in said and "photo_label 1" not in said


def test_the_lines_under_one_id_are_named_in_the_order_of_their_times(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    first.connect_remote("someone/cellar")
    paths = [bought(first, 20.0), bought(first, 30.0)]
    rows = [json.loads((first.root / path).read_text()) for path in paths]
    for path, row, day in zip(paths, rows, (2, 1), strict=True):
        (first.root / path).write_text(json.dumps(row | {"recorded_at": f"2026-01-0{day}T00:00:00"}) + "\n")
    first.push("Both")
    second.connect_remote("someone/cellar")
    [said] = second.pull().notes
    assert said.index(paths[1]) < said.index(paths[0]), "the last one counts"


def test_a_long_list_of_corrections_is_cut_and_that_of_tastings_is_not_told(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    first.connect_remote("someone/cellar")
    for n in range(8):
        for price in (20.0, 30.0):
            bought(first, price, event_id=f"event-{n}")
        note(first, f"note-{n}")
        later(first, "raw_tasting_notes", {"note_id": f"note-{n}", "bottle_id": "b", "note_text": "more"})
    first.push("All")
    second.connect_remote("someone/cellar")
    [said] = second.pull().notes
    assert "raw_bottle_events" in said and said.endswith("and 3 more")


def test_the_same_file_loaded_on_two_computers_is_no_contradiction(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    for computer in (first, second):
        computer.connect_remote("someone/cellar")
        bought(computer, 20.0)
        assert computer.push("Load").commit_url
    assert first.pull() == second.pull() == Pull(1, [])


def test_what_was_said_of_when_it_happened_is_compared_too(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    for computer, day in ((first, 1), (second, 2)):
        computer.connect_remote("someone/cellar")
        bought(computer, 20.0, occurred_at=datetime(2026, 1, day))
        computer.push("Load")
    [said] = first.pull().notes
    assert "(occurred_at)" in said


def test_a_statement_that_was_taken_back_elsewhere_is_no_contradiction(tmp_path, hub):
    first, second = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    said = {"origin_id": "o", "about_kind": "winery", "about": "Invented", "came_by": "gift"}
    said |= {"words": "a gift", "taken_back": False}
    first.connect_remote("someone/cellar")
    later(first, "raw_bottle_origins", said)
    first.push("Said")
    second.connect_remote("someone/cellar")
    second.pull()
    later(second, "raw_bottle_origins", said, words=None, taken_back=True)
    second.push("Taken back")
    assert first.pull() == Pull(1, [])


def loaded_on(first: Lake, second: Lake) -> str:
    """Two computers load one file at two prices, and neither knows of the other. Returns the later line."""
    for computer, price in ((first, 20.0), (second, 30.0)):
        computer.connect_remote("someone/cellar")
        path = bought(computer, price)
        computer.push("Load")
    return path


def test_a_contradiction_is_named_also_when_the_rest_did_not_arrive(lake: Lake, hub, tmp_path, monkeypatch):
    loaded_on(lake, other := Lake(tmp_path / "other"))
    photo = other.put_blob(b"image", "jpg")[1].relative_to(other.root).as_posix()
    other.push("Photo")
    whole = hub.snapshot_download

    def cut_off(*args, allow_patterns, **options):
        whole(*args, allow_patterns=[name for name in allow_patterns if name != photo], **options)
        raise NetworkDown("gone")

    monkeypatch.setattr(hub, "snapshot_download", cut_off)
    with pytest.raises(HubError, match="gone.*purchase_price_usd"):
        lake.pull()


def test_what_did_not_arrive_whole_is_not_compared(lake: Lake, hub, tmp_path, monkeypatch):
    path = loaded_on(lake, Lake(tmp_path / "other"))

    def cut_off(dataset, local_dir, allow_patterns, **_):
        assert allow_patterns == [path]
        (local_dir / path).parent.mkdir(parents=True, exist_ok=True)
        (local_dir / path).write_bytes(hub.files[path].rstrip())

    monkeypatch.setattr(hub, "snapshot_download", cut_off)
    with pytest.raises(HubError, match="did not arrive") as error:
        lake.pull()
    assert "purchase_price_usd" not in str(error.value)


def test_an_older_version_leaves_the_tables_and_says_to_update(two_computers, hub):
    first, _ = two_computers
    newer = "raw/of_a_newer_version/dt=2026-01-01/010203000000-0123abcd.jsonl"
    hub.files[newer] = b"{}\n"
    mine = note(first, "two")
    build(first)
    sync = first.push("Two")
    assert hub.commits[1] == [mine], "the line goes all the same"
    assert hub.files["warehouse/dim_wines.parquet"] == b"1" and hub.files[newer] == b"{}\n"
    assert not sync.complete and newer in sync.detail and "git pull" in sync.detail


def test_a_line_with_a_column_of_a_newer_version_keeps_the_tables_too(two_computers, hub):
    first, _ = two_computers
    hub.files[LINE] = json.dumps(GOOD | {"of_a_newer_version": 1}).encode()
    first.pull()
    mine = note(first, "two")
    build(first)
    sync = first.push("Two")
    assert hub.commits[1] == [mine] and hub.files["warehouse/dim_wines.parquet"] == b"1"
    assert not sync.complete and LINE in sync.detail and "git pull" in sync.detail


def built_with(lake: Lake, **made) -> None:
    build(lake)
    full = {"tables": {"dim_wines": {}, "dim_other": {}}, "sources": {"register": 5}, "all_vectors": True}
    full |= {"columns": {"dim_wines": ["wine_id", "colour"]}, "raw_sha256": lake.fingerprint()}
    (lake.root / "manifest.json").write_text(json.dumps(full | made))


@pytest.mark.parametrize(
    ("less", "said"),
    [
        ({"all_vectors": False}, "the vectors of some texts"),
        ({"sources": {"register": None}}, "the data of register"),
        ({"sources": {}}, "the data of register"),
        ({"tables": {"dim_wines": {}}}, "the table dim_other"),
        ({"columns": {"dim_wines": ["wine_id"]}}, "dim_wines.colour"),
    ],
)
def test_tables_made_with_less_never_replace_better_ones(lake: Lake, hub, less, said):
    lake.connect_remote("someone/cellar")
    note(lake, "one")
    built_with(lake)
    assert lake.push("Whole").complete
    mine = note(lake, "two")
    built_with(lake, **less)
    sync = lake.push("Less")
    assert hub.commits[1] == [mine] and hub.files["warehouse/dim_wines.parquet"] == b"1"
    assert not sync.complete and f"They lack {said}." in sync.detail
    assert lake.push("On purpose", replace_tables=True).complete
    assert hub.files["warehouse/dim_wines.parquet"] == b"2"
    built_with(lake, **less)
    assert lake.push("As little as before").complete
    built_with(lake)
    assert lake.push("More").complete


OLD, NEW = "2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"


@pytest.mark.parametrize(
    ("theirs", "mine", "said"),
    [
        ({"code_date": NEW}, {"code_date": OLD}, "newer version of wine-registry, of 2026-02-01"),
        ({"code_date": NEW}, {"code_date": OLD, "definitions_sha256": "theirs"}, None),
        ({"code_date": OLD}, {"code_date": NEW, "tables": {"dim_wines": {}}, "columns": {}}, None),
        ({"code_date": OLD}, {"code_date": NEW, "all_vectors": False}, "the vectors of some texts"),
        ({"code_date": OLD}, {"code_date": None, "columns": {}}, "dim_wines.colour"),
        ({"code_date": None}, {"code_date": NEW, "columns": {}}, "dim_wines.colour"),
        ({"code_date": OLD}, {"code_date": OLD, "columns": {}}, "dim_wines.colour"),
    ],
)
def test_the_date_of_the_code_tells_the_older_version(lake: Lake, hub, theirs, mine, said):
    lake.connect_remote("someone/cellar")
    note(lake, "one")
    built_with(lake, **{"definitions_sha256": "theirs"} | theirs)
    lake.push("Theirs")
    new = note(lake, "two")
    built_with(lake, **{"definitions_sha256": "mine"} | mine)
    sync = lake.push("Mine")
    assert new in hub.commits[1] and sync.complete is (said is None)
    assert said in sync.tables_stay if said else sync.tables_stay is None


def test_tables_of_a_newer_version_are_replaced_only_on_purpose_and_no_line_is_lost(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    note(lake, "one")
    built_with(lake, code_date=NEW, definitions_sha256="theirs")
    lake.push("Newer")
    newer = "raw/of_a_newer_version/dt=2026-01-01/010203000000-0123abcd.jsonl"
    for unknown, although in ((None, "newer version of wine-registry, of 2026-02-01"), (newer, newer)):
        if unknown:
            hub.files[unknown] = b"{}\n"
        there = {name: data for name, data in hub.files.items() if name.startswith("raw/")}
        note(lake, f"more, {unknown}")
        built_with(lake, code_date=OLD, definitions_sha256="mine")
        kept = lake.push("As usual")
        assert although in kept.tables_stay and kept.overruled is None
        sync = lake.push("On purpose", replace_tables=True)
        assert sync.complete and although in sync.overruled and "replaced on purpose" in sync.detail
        assert hub.files["warehouse/dim_wines.parquet"] == b"%d" % len(lake.files("raw_tasting_notes"))
        assert there.items() <= hub.files.items()
        built_with(lake, code_date=NEW, definitions_sha256="theirs")
        lake.push("Newer again", replace_tables=True)


def test_tables_that_lack_lines_are_not_sent_even_on_purpose(two_computers, hub):
    _, second = two_computers
    second.connect_remote("someone/cellar")
    note(second, "two")
    built_with(second)
    sync = second.push("On purpose", replace_tables=True)
    assert not sync.complete and hub.files["warehouse/dim_wines.parquet"] == b"1"


def test_without_the_manifest_of_the_dataset_the_lines_go_and_the_tables_stay(lake: Lake, hub, monkeypatch):
    lake.connect_remote("someone/cellar")
    note(lake, "one")
    built_with(lake)
    lake.push("One")
    new = note(lake, "two")
    built_with(lake)
    with monkeypatch.context() as broken:
        broken.setattr(hub, "hf_hub_download", lambda *a, **k: (_ for _ in ()).throw(NetworkDown("gone")))
        sync = lake.push("Two")
    assert hub.commits[1] == [new] and not sync.complete and "could not be read" in sync.detail
    assert sync.tables_stay is None, "the next push can send them"
    assert lake.push("Again").complete


def test_tables_of_a_manifest_that_names_less_are_taken_to_have_all_vectors(lake: Lake, hub):
    lake.connect_remote("someone/cellar")
    hub.files["manifest.json"] = b'{"tables": {"dim_wines": {}}}'
    note(lake, "one")
    built_with(lake, all_vectors=False)
    assert "the vectors of some texts" in lake.push("Less").detail
    hub.at(hub.sha)["manifest.json"] = b"{"
    assert lake.push("In place of a damaged one").complete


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
        self.send_header("ETag", f'"{hashlib.sha1(body).hexdigest()}"')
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
    [(uri,)] = duckdb.sql(f"SELECT hf_blob_uri FROM '{tmp_path / 'photos.parquet'}'").fetchall()
    assert uri == f"hf://datasets/someone/cellar/{path.relative_to(lake.root).as_posix()}"
