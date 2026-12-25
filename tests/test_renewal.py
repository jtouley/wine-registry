"""After a change the lines are sent at once and the tables follow, on two computers that share one dataset."""

import json
import shutil
import socket
import threading
import time

import pytest

from wine_registry import finished, renewal, warehouse
from wine_registry import lake as lake_module
from wine_registry.ingest import cellar, undo
from wine_registry.lake import SNAPSHOTS, HubError, Lake
from wine_registry.renewal import Renewal, in_no_table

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
    assert in_no_table(lake, state) == []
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
    named = in_no_table(Lake(lake.root), state)
    assert named == [
        "2020 Domaine Deux (added)",
        "3 x Domaine Trois (added)",
        "2020 Domaine Deux (drunk)",
        "Domaine Ailleurs (tasted)",
        "2020 Domaine Prime (described)",
    ], "from the lines, so another program or this one after a restart says the same"
    cellar.log_tasting(lake, third[0], "opened")
    undo.take_back(lake, confirmed=True)
    rebuilds.wait.set()
    renewing.changed()
    renewing.wait(20)
    assert seen(lake) == (sorted(cellar.bottles(lake)), False)
    assert in_no_table(lake, json.loads((lake.root / "manifest.json").read_text())) == []


def test_a_long_list_of_what_is_lacking_ends(lake):
    for number in range(14):
        add(lake, f"Domaine {number}")
    named = in_no_table(lake, {"raw_files": []})
    assert len(named) == 11 and named[-1] == "and 4 more"


def test_a_program_that_is_asked_to_end_finishes_the_tables_first(lake, rebuilds):
    """Python waits for every thread that is not a daemon."""
    rebuilds.wait.clear()
    cellar.add_bottle(lake, producer="Domaine Deux")
    renewing = Renewal(lake)
    renewing.changed()
    [working] = [thread for thread in threading.enumerate() if thread.name == "tables"]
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
