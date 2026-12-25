"""After a change the lines are sent at once and the tables follow, on two computers that share one dataset."""

import shutil
import time

import pytest

from wine_registry import finished, renewal, warehouse
from wine_registry.ingest import cellar
from wine_registry.lake import SNAPSHOTS, Lake
from wine_registry.renewal import Renewal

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
        renewing.changed(producer)
    renewing.wait(20)
    assert [len(bottles) for bottles in rebuilds] == [4]
    assert "manifest.json" in hub.commits[-1] and renewing.notes() == []
    assert seen(lake) == (sorted(cellar.bottles(lake)), False)


def test_until_the_tables_are_there_an_answer_waits_a_moment_and_then_says_what_it_lacks(
    lake, another_computer, rebuilds
):
    renewing = Renewal(lake)
    before = sorted(cellar.bottles(lake))
    rebuilds.wait.clear()
    add(lake, "Domaine Deux")
    lake.push("Bottle added")
    renewing.changed("Bottle added: Domaine Deux")
    began = time.monotonic()
    renewing.wait(0.5)
    assert 0.4 < time.monotonic() - began < 5
    assert renewing.notes() == ["your last change isn't in here yet: Bottle added: Domaine Deux"]
    assert seen(lake) == (before, True), "the last tables, whole, while new ones are worked out"
    renewing.wait_once(0.2)
    began = time.monotonic()
    renewing.wait_once(5)
    assert time.monotonic() - began < 1, "one question waited in vain, the next ones don't"
    rebuilds.wait.set()
    renewing.wait(20)
    assert renewing.notes() == [] and seen(lake) == (sorted(cellar.bottles(lake)), False)


def test_a_change_during_a_build_is_in_the_next_one(lake, another_computer, rebuilds):
    renewing = Renewal(lake)
    rebuilds.wait.clear()
    add(lake, "Domaine Deux")
    renewing.changed("two")
    time.sleep(0.5)
    add(lake, "Domaine Trois")
    renewing.changed("three")
    rebuilds.wait.set()
    renewing.wait(20)
    assert [len(bottles) for bottles in rebuilds] == [2, 3]
    assert seen(lake) == (sorted(cellar.bottles(lake)), False) and renewing.notes() == []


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
    first_one.changed("two")
    time.sleep(0.5)  # its build has begun, without what the other one adds now
    add(second, "Domaine Trois")
    assert second.push("Bottle added").commit_url
    second_one.changed("three")
    rebuilds.wait.set()
    for one in (first_one, second_one, first_one):
        one.wait(20)
    reader = another_computer("reader", pulled=False)
    bottles, lacking = seen(reader)
    assert (len(bottles), lacking) == (3, False)
    assert first_one.notes() == [] and second_one.notes() == []


def test_a_send_that_breaks_off_leaves_the_reader_the_tables_before(lake, another_computer, rebuilds, hub):
    reader = another_computer("reader", pulled=False)
    before = sorted(cellar.bottles(lake))
    add(lake, "Domaine Deux")
    lake.push("Bottle added")
    hub.fails = OSError("the line went dead")
    renewing = Renewal(lake)
    renewing.changed("two")
    renewing.wait(20)
    assert seen(reader) == (before, True)
    assert "not in the dataset yet" in renewing.notes()[0] and "the line went dead" in renewing.notes()[0]
    hub.fails = None
    renewing.changed("again")
    renewing.wait(20)
    assert seen(reader) == (sorted(cellar.bottles(lake)), False) and renewing.notes() == []


def test_a_build_that_fails_is_told_and_not_tried_for_every_question(lake, another_computer, rebuilds):
    rebuilds.fails = warehouse.WarehouseError("a line that breaks a rule")
    add(lake, "Domaine Deux")
    lake.push("Bottle added")
    renewing = Renewal(lake)
    renewing.changed("two")
    renewing.wait(20)
    assert renewing.notes() == [
        "your last change isn't in here yet: two",
        "the tables could not be worked out again: a line that breaks a rule",
    ]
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
    renewing.changed("two")
    renewing.wait(20)
    assert renewing.notes()
    hub.fails = None
    until = time.monotonic() + 20
    while renewing.notes() and time.monotonic() < until:
        time.sleep(0.1)
    assert renewing.notes() == [] and {*lake.look().sources()} == {*lake.sources()}
