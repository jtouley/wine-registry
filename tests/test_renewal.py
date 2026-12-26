"""After a change the lines are sent at once and the tables follow, on two computers that share one dataset."""

import json
import shutil
import socket
import threading
import time

import pytest

from wine_registry import finished, renewal, warehouse
from wine_registry import lake as lake_module
from wine_registry.enrichment import outside
from wine_registry.ingest import cellar, undo
from wine_registry.lake import SNAPSHOTS, HubError, Lake
from wine_registry.renewal import Renewal, in_no_table, new_lines
from wine_registry.taste import remarks

OUTSIDE = f"{SNAPSHOTS}/wines.parquet"
TRY_AGAIN = Renewal._try_again  # `rebuilds` takes it out: it would go on when a test is over


@pytest.fixture
def another_computer(lake, hub, rebuilds, tmp_path):
    """Another computer of the owner, with a lake of its own on the same dataset. The first one is `lake`."""
    (lake.root / OUTSIDE).parent.mkdir(parents=True)
    (lake.root / OUTSIDE).write_bytes(b"outside data")
    lake.connect_remote("someone/cellar", create=True)
    add(lake, "Domaine Premier")
    Renewal(lake)._renew()
    rebuilds.clear()

    def another(name="second", pulled=True):
        there = Lake(tmp_path / name)
        there.root.mkdir()
        shutil.copy(lake.root / ".remote.json", there.root)
        if pulled:
            there.pull()
        return there

    return another


def add(lake, producer):
    return cellar.add_bottle(lake, producer=producer, vintage=2020)["bottle_id"]


def lacking(lake, manifest):
    """What the tables lack, as an answer from them names it."""
    return in_no_table(lake, new_lines(lake, manifest))


def seen(lake):
    """The bottles a reader gets, and whether the answer has to say that something is missing."""
    with finished.tables(lake, build=False) as reading:
        found = reading.con.execute("FROM mart_cellar_current SELECT bottle_id ORDER BY ALL").fetchall()
        return [bottle for (bottle,) in found], any(finished.BEHIND in note for note in reading.notes)


def test_several_changes_in_a_row_lead_to_one_build(lake, another_computer, rebuilds, hub, monkeypatch):
    monkeypatch.setattr(renewal, "SETTLES_AFTER", 3.0)
    renewing = Renewal(lake)
    for producer in ("Domaine Deux", "Domaine Trois", "Domaine Quatre"):
        add(lake, producer)
        lake.push("Bottle added")
        renewing.changed()
    renewing.wait(20)
    assert [len(bottles) for bottles in rebuilds] == [4]
    assert "manifest.json" in hub.commits[-1] and renewing.trouble() == []
    assert seen(lake) == (sorted(cellar.bottles(lake)), False)


def test_until_the_tables_are_there_an_answer_names_what_it_lacks(lake, another_computer, rebuilds):
    before, state = sorted(cellar.bottles(lake)), json.loads((lake.root / "manifest.json").read_text())
    assert lacking(lake, state) == []
    rebuilds.wait.clear()
    second = add(lake, "Domaine Deux")
    third = cellar.add_bottle(lake, producer="Domaine Trois", quantity=3)["bottle_ids"]
    cellar.log_tasting(lake, second, "consumed")
    cellar.update_bottle(lake, before[0], producer="Domaine Prime")
    cellar.log_drunk_elsewhere(lake, producer="Domaine Ailleurs")
    lake.push("Several changes")
    renewing = Renewal(lake)
    renewing.changed()
    renewing.wait(0.3)
    assert seen(lake) == (before, True), "the last tables, whole, while new ones are worked out"
    named = lacking(Lake(lake.root), state)
    assert named == [
        "2020 Domaine Deux (added)",
        "3 x Domaine Trois (added)",
        "2020 Domaine Deux (drunk)",
        "Domaine Ailleurs (tasted)",
        "2020 Domaine Prime (described)",
    ], "from the lines, so another program or this one after a restart says the same"
    crisp = {"aspect_kind": "word", "term": "crisp", "feeling": "liked", "quote": "crisp"}
    said = remarks.remember(lake, "I like it crisp", [crisp])["remark_id"]
    assert lacking(lake, state)[-1] == "“I like it crisp” (what they said)"
    other = remarks.remember(lake, "It has to be crisp", [crisp], replaces=said)["remark_id"]
    named = lacking(lake, state)[-2:]
    assert named == ["“I like it crisp” (replaced since)", "“It has to be crisp” (what they said)"]
    for remark_id in (other, said):
        remarks.take_back(lake, remark_id)
    assert all("(taken back)" in one for one in lacking(lake, state)[-2:]), "each remark once"
    cellar.log_tasting(lake, third[0], "opened")
    undo.take_back(lake, confirmed=True)
    rebuilds.wait.set()
    renewing.changed()
    renewing.wait(20)
    assert seen(lake) == (sorted(cellar.bottles(lake)), False)
    assert lacking(lake, json.loads((lake.root / "manifest.json").read_text())) == []


def test_a_long_list_of_what_is_lacking_ends(lake):
    for number in range(14):
        add(lake, f"Domaine {number}")
    named = lacking(lake, {"raw_files": []})
    assert len(named) == 11 and named[-1] == "and 4 more"


def test_a_program_that_is_asked_to_end_finishes_the_tables_first(lake, rebuilds):
    """Python waits for every thread that is not a daemon."""
    rebuilds.wait.clear()
    cellar.add_bottle(lake, producer="Domaine Deux")
    renewing = Renewal(lake)
    # Only the thread that this test starts: a neighbour may still have its own.
    before = set(threading.enumerate())
    renewing.changed()
    [working] = [t for t in threading.enumerate() if t.name == "tables" and t not in before]
    assert not working.daemon
    rebuilds.wait.set()
    assert renewing.wait(20) and len(rebuilds) == 1


def test_a_change_during_a_build_is_in_the_next_one(lake, another_computer, rebuilds):
    renewing = Renewal(lake)
    rebuilds.wait.clear()
    add(lake, "Domaine Deux")
    renewing.changed()
    time.sleep(0.5)
    add(lake, "Domaine Trois")
    renewing.changed()
    rebuilds.wait.set()
    renewing.wait(20)
    assert [len(bottles) for bottles in rebuilds] == [2, 3]
    assert seen(lake) == (sorted(cellar.bottles(lake)), False) and renewing.trouble() == []


@pytest.mark.parametrize("finisher", ["the same computer", "another computer"])
def test_a_job_that_was_cut_off_is_finished_by_whoever_asks_next(
    lake, another_computer, rebuilds, hub, finisher
):
    add(lake, "Domaine Deux")
    assert lake.push("Bottle added").commit_url
    # The app closes its server here: the lines are in the dataset, and its tables are older than they are.
    expected = sorted(cellar.bottles(lake))
    asks = lake if finisher == "the same computer" else another_computer()
    assert finished.is_behind(asks)
    renewing = Renewal(asks)
    renewing.start()
    renewing.wait(20)
    assert seen(asks) == (expected, False)
    assert not finished.is_behind(lake) and not finished.is_behind(asks), "nobody does it twice"
    assert rebuilds == [expected]


def test_a_computer_without_the_outside_data_builds_nothing_and_says_what_it_lacks(
    lake, another_computer, rebuilds
):
    reader = another_computer("reader", pulled=False)
    before = sorted(cellar.bottles(lake))
    assert seen(reader) == (before, False)
    add(lake, "Domaine Deux")
    lake.push("Bottle added")
    assert not finished.is_behind(reader)
    Renewal(reader).start()
    assert seen(reader) == (before, True) and rebuilds == []


@pytest.fixture
def with_reviews(lake, another_computer, rebuilds, monkeypatch):
    """The tables hold the wines of an outside source. Where its file lies."""
    build = warehouse.ensure_fresh

    def ensure_fresh(lake):
        build(lake)
        manifest = lake.root / "manifest.json"
        manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"sources": {"winemag": 3}}))

    monkeypatch.setattr(warehouse, "ensure_fresh", ensure_fresh)
    path = outside.snapshot_path(lake, "winemag")
    path.write_bytes(b"reviews")
    assert Renewal(lake)._renew() is None
    rebuilds.clear()
    return path.relative_to(lake.root).as_posix()


def test_outside_data_that_a_build_needs_comes_from_the_dataset(
    lake, another_computer, rebuilds, with_reviews
):
    reader = another_computer("reader", pulled=False)
    bottle = add(reader, "Domaine Deux")
    renewing = Renewal(reader)
    renewing.changed()
    assert renewing.wait(20) and renewing.trouble() == []
    assert (reader.root / with_reviews).read_bytes() == b"reviews"
    assert len(rebuilds) == 1 and bottle in seen(lake)[0]


@pytest.mark.parametrize("why", ["nor in the dataset", "the dataset could not be read"])
def test_tables_are_never_replaced_by_ones_without_their_outside_data(
    lake, another_computer, rebuilds, hub, monkeypatch, with_reviews, why
):
    reader = another_computer("reader", pulled=False)
    before, _ = seen(reader)
    reviews = hub.files.pop(with_reviews)
    hub.down = None if why == "nor in the dataset" else OSError("no route to the host")
    bottle = add(reader, "Domaine Deux")
    renewing = Renewal(reader)
    renewing.changed()
    assert renewing.wait(20)
    [trouble] = renewing.trouble()
    assert "Wine Reviews" in trouble and why in trouble
    assert rebuilds == [] and seen(reader)[0] == before
    with finished.tables(reader, build=False) as reading:
        assert lacking(reader, reading.manifest) == ["2020 Domaine Deux (added)"], "it is named instead"
    if not hub.down:
        assert {*reader.sources()} <= {*hub.files}, "the bottle is sent all the same"

    monkeypatch.setattr(renewal, "TRY_AGAIN_AFTER", 0.0)
    hub.down, hub.files[with_reviews] = None, reviews
    renewing.start()
    assert renewing.wait(20) and renewing.trouble() == []
    assert len(rebuilds) == 1 and bottle in seen(lake)[0]


def test_lines_of_a_second_computer_that_arrive_meanwhile_are_not_lost(lake, another_computer, rebuilds, hub):
    second = another_computer()
    first_one, second_one = Renewal(lake), Renewal(second)
    rebuilds.wait.clear()
    add(lake, "Domaine Deux")
    lake.push("Bottle added")
    first_one.changed()
    time.sleep(0.5)  # its build has begun, without what the other one adds now
    add(second, "Domaine Trois")
    assert second.push("Bottle added").commit_url
    second_one.changed()
    rebuilds.wait.set()
    for one in (first_one, second_one, first_one):
        one.wait(20)
    reader = another_computer("reader", pulled=False)
    bottles, lacking = seen(reader)
    assert (len(bottles), lacking) == (3, False)
    assert first_one.trouble() == [] and second_one.trouble() == []


def test_a_send_that_breaks_off_leaves_the_reader_the_tables_before(lake, another_computer, rebuilds, hub):
    reader = another_computer("reader", pulled=False)
    before = sorted(cellar.bottles(lake))
    add(lake, "Domaine Deux")
    lake.push("Bottle added")
    hub.fails = OSError("the line went dead")
    renewing = Renewal(lake)
    renewing.changed()
    renewing.wait(20)
    assert seen(reader) == (before, True)
    assert "not in the dataset yet" in renewing.trouble()[0] and "the line went dead" in renewing.trouble()[0]
    hub.fails = None
    renewing.changed()
    renewing.wait(20)
    assert seen(reader) == (sorted(cellar.bottles(lake)), False) and renewing.trouble() == []


def test_a_build_that_fails_is_told_and_not_tried_for_every_question(lake, another_computer, rebuilds):
    rebuilds.fails = warehouse.WarehouseError("a line that breaks a rule")
    add(lake, "Domaine Deux")
    lake.push("Bottle added")
    renewing = Renewal(lake)
    renewing.changed()
    renewing.wait(20)
    assert renewing.trouble() == ["the tables could not be worked out again: a line that breaks a rule"]
    rebuilds.fails = None
    renewing.start()
    renewing.wait(20)
    assert rebuilds == [], "a few minutes later, not at the next question"


def test_what_could_not_be_sent_is_tried_again_also_when_nobody_asks(
    lake, another_computer, rebuilds, hub, monkeypatch
):
    monkeypatch.setattr(renewal, "TRY_AGAIN_AFTER", 0.2)
    monkeypatch.setattr(Renewal, "_try_again", TRY_AGAIN)
    hub.fails = OSError("the line went dead")
    add(lake, "Domaine Deux")
    renewing = Renewal(lake)
    renewing.changed()
    renewing.wait(20)
    assert renewing.trouble()
    hub.fails = None
    until = time.monotonic() + 20
    while renewing.trouble() and time.monotonic() < until:
        time.sleep(0.1)
    assert renewing.trouble() == [] and {*lake.look().sources()} == {*lake.sources()}


def test_a_change_is_found_here_also_while_the_dataset_cannot_be_reached(
    lake, another_computer, rebuilds, hub
):
    hub.down = OSError("no route to the host")
    add(lake, "Domaine Deux")
    renewing = Renewal(lake)
    renewing.changed()
    renewing.wait(20)
    assert seen(lake)[0] == sorted(cellar.bottles(lake)) and len(cellar.bottles(lake)) == 2
    [trouble] = renewing.trouble()
    assert "not in the dataset yet" in trouble and "no route to the host" in trouble


@pytest.mark.parametrize("why", ["they lack vectors", "another file of settings"])
def test_tables_that_must_stay_here_are_not_sent_again_and_again(
    lake, another_computer, rebuilds, hub, monkeypatch, why
):
    if why == "they lack vectors":
        build = warehouse.ensure_fresh

        def without_the_text_model(lake):
            build(lake)
            manifest = lake.root / "manifest.json"
            manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"all_vectors": False}))

        monkeypatch.setattr(warehouse, "ensure_fresh", without_the_text_model)
    else:
        hub.files["profile.yaml"] = b"the settings of another computer"
        (lake.root / "profile.yaml").write_text("the settings of this one")
    sent, push = [], Lake.push
    monkeypatch.setattr(Lake, "push", lambda self, *a, **k: sent.append(push(self, *a, **k)) or sent[-1])
    monkeypatch.setattr(renewal, "TRY_AGAIN_AFTER", 0.0)
    add(lake, "Domaine Deux")
    renewing = Renewal(lake)
    renewing.changed()
    renewing.wait(20)
    tries = len(sent)
    assert tries == 1 and renewing.trouble() == [], "nobody is told of it in every answer"
    assert {*lake.sources()} <= {*hub.files} and seen(lake)[0] == sorted(cellar.bottles(lake))
    for _ in range(3):
        renewing.start()
        renewing.wait(20)
    assert len(sent) == tries
    add(lake, "Domaine Trois")
    renewing.changed()
    renewing.wait(20)
    assert len(sent) > tries and {*lake.sources()} <= {*hub.files}, "a new line is sent as ever"


@pytest.fixture
def runs(monkeypatch, rebuilds):
    """Pretend that the program is the version of a day: it builds by its own rules, and its manifests say the day."""
    build = warehouse.ensure_fresh

    def version(day):
        def ensure_fresh(lake):
            build(lake)
            manifest = lake.root / "manifest.json"
            dated = json.loads(manifest.read_text()) | {"code_date": f"2026-01-{day}T00:00:00+00:00"}
            manifest.write_text(json.dumps(dated))

        monkeypatch.setattr(warehouse, "definitions", lambda lake: f"the rules of day {day}")
        monkeypatch.setattr(warehouse, "ensure_fresh", ensure_fresh)

    return version


def start_of_a_server(lake):
    renewing = Renewal(lake)
    renewing.start(by_the_rules_here=True)
    renewing.wait(20)
    return renewing


def day_of_the_tables(hub):
    return json.loads(hub.files["manifest.json"])["code_date"][8:10]


def test_an_older_server_takes_the_tables_back_only_when_they_are_its_own(
    lake, another_computer, runs, hub, monkeypatch, caplog
):
    runs("20")
    newer = another_computer("newer")
    start_of_a_server(newer)
    add(newer, "Domaine Deux")
    newer.push("Bottle added")
    start_of_a_server(newer)
    lines = {name: data for name, data in hub.files.items() if name.startswith("raw/")}
    assert day_of_the_tables(hub) == "20"

    runs("10")
    older = another_computer("older")
    assert start_of_a_server(older).trouble() == [] and day_of_the_tables(hub) == "20", "off by default"

    monkeypatch.setenv("WINE_REGISTRY_OWNS_TABLES", "yes")
    older = another_computer("older, on purpose")
    renewing = start_of_a_server(older)
    assert day_of_the_tables(hub) == "10" and renewing.trouble() == []
    assert "were replaced, although" in caplog.text and "newer version of wine-registry" in caplog.text
    add(older, "Domaine Trois")
    renewing.changed()
    renewing.wait(20)
    assert len(seen(older)[0]) == 3 and day_of_the_tables(hub) == "10"
    assert lines.items() <= hub.files.items(), "no line is lost"

    runs("20")
    assert start_of_a_server(another_computer("newer again")).trouble() == []
    assert day_of_the_tables(hub) == "20"


def test_what_somebody_has_to_repair_is_tried_once_and_told(
    lake, another_computer, rebuilds, hub, monkeypatch
):
    damaged = lake.root / "raw" / "outside" / ("0" * 64)
    damaged.parent.mkdir(parents=True)
    damaged.write_text("not what its name says")
    sent, push = [], Lake.push
    monkeypatch.setattr(Lake, "push", lambda self, *a, **k: sent.append(push(self, *a, **k)) or sent[-1])
    add(lake, "Domaine Deux")
    renewing = Renewal(lake)
    renewing.changed()
    renewing.wait(20)
    [only] = sent
    assert only.tables_stay and not only.arrived and only.commit_url, "the new line went"
    [trouble] = renewing.trouble()
    assert "damaged: raw/outside/000" in trouble


def test_a_dataset_that_says_nothing_is_given_up_on(lake, monkeypatch):
    """The Hub's own client, on a port that takes the call and never answers."""
    monkeypatch.setattr(lake_module, "GIVES_UP_AFTER", 0.5)
    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_OFFLINE", False)
    monkeypatch.setenv("HF_TOKEN", "hf_invented")
    with socket.create_server(("127.0.0.1", 0)) as silent:
        address = f"http://127.0.0.1:{silent.getsockname()[1]}"
        monkeypatch.setattr("huggingface_hub.constants.ENDPOINT", address)
        (lake.root / ".remote.json").write_text('{"dataset": "someone/cellar"}')
        began = time.monotonic()
        with pytest.raises(HubError, match="someone/cellar: ReadTimeout"):
            lake.look()
        assert time.monotonic() - began < 15
