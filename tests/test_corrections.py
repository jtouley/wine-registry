"""An event or a tasting that was logged wrongly: put right by a later line, never by changing one."""

from datetime import date, timedelta

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.ingest import cellar, corrections, mistakes, orders, wines

HILL = {"producer": "Weingut Erfunden", "cuvee": "Steinhang", "vintage": 2018}
VALE = {"producer": "Bodega Inexistente", "vintage": 2019}
EVENTS, NOTES = "raw_bottle_events", "raw_tasting_notes"
BOUGHT = settings.utcnow().date() - timedelta(days=30)


@pytest.fixture
def bought(lake):
    """Two bottles in the cellar, bought thirty days ago."""
    return [cellar.add_bottle(lake, **wine, purchase_date=BOUGHT)["bottle_id"] for wine in (HILL, VALE)]


def lines(lake):
    return {table: len(list(lake.rows(table))) for table in contracts.names("raw")}


def status(lake, bottle_id):
    return cellar.bottle_state(lake, bottle_id)["status"]


def notes(lake):
    """What counts, as fct_tasting_notes has it."""
    return [n for n in wines.latest(lake, NOTES).values() if not n["taken_back"]]


def days_ago(days):
    return settings.utcnow().date() - timedelta(days=days)


def test_it_was_another_bottle_that_was_opened(lake, bought):
    wrong, right = bought
    opened = cellar.log_tasting(lake, wrong, "opened", occurred_at=days_ago(3), notes="salty")
    ended = cellar.log_tasting(lake, wrong, "consumed", occurred_at=days_ago(1))
    before = lines(lake)
    moved = corrections.move_tasting(lake, wrong, right)
    assert (moved["from"]["status"], moved["to"]["status"]) == ("in_cellar", "consumed")
    assert set(moved["event_ids"]) == {opened["event_id"], ended["event_id"]}
    assert moved["from"]["opened_at"] is None and moved["to"]["opened_at"][:10] == str(days_ago(3))
    [note] = notes(lake)
    assert (note["bottle_id"], note["note_text"], note["opened_at"][:10]) == (
        right,
        "salty",
        str(days_ago(3)),
    )
    assert lines(lake) == before | {EVENTS: before[EVENTS] + 2, NOTES: before[NOTES] + 1}, (
        "added, not changed"
    )
    cellar.log_tasting(lake, wrong, "opened")


def test_a_tasting_is_only_moved_to_a_bottle_that_can_have_had_it(lake, bought):
    wrong, right = bought
    with pytest.raises(ValueError, match="was not opened"):
        corrections.move_tasting(lake, wrong, right)
    cellar.log_tasting(lake, wrong, "consumed", occurred_at=days_ago(10))
    later = cellar.add_bottle(lake, **VALE, purchase_date=days_ago(5))["bottle_id"]
    gone = cellar.add_bottle(lake, **VALE)["bottle_id"]
    cellar.log_tasting(lake, gone, "gifted")
    before = lines(lake)
    for to, problem in (
        (later, "opened or bought"),
        (gone, "already gone"),
        (wrong, "not opened"),
        ("x", "no bottle"),
    ):
        with pytest.raises(ValueError, match=problem):
            corrections.move_tasting(lake, wrong, to)
    assert lines(lake) == before


def test_the_day_and_the_outcome_of_an_event_are_put_right(lake, bought):
    bottle_id, _ = bought
    logged = cellar.log_tasting(lake, bottle_id, "consumed", notes="wet cardboard")
    right = corrections.correct_event(
        lake, logged["event_id"], occurred_at=days_ago(2), status="flawed_premox"
    )
    assert (right["state"]["status"], right["state"]["status_since"][:10]) == (
        "flawed_premox",
        str(days_ago(2)),
    )
    [note] = notes(lake)
    assert note["opened_at"][:10] == str(days_ago(2)), "the tasting was on that day too"
    before = lines(lake)
    with pytest.raises(ValueError, match="opened or bought"):
        corrections.correct_event(lake, logged["event_id"], occurred_at=days_ago(31))
    with pytest.raises(ValueError, match="still to come"):
        corrections.correct_event(lake, logged["event_id"], occurred_at=days_ago(-2))
    assert lines(lake) == before


def test_a_bottle_is_not_finished_before_it_was_opened(lake, bought):
    bottle_id, _ = bought
    opened = cellar.log_tasting(lake, bottle_id, "opened", occurred_at=days_ago(4))["event_id"]
    ended = cellar.log_tasting(lake, bottle_id, "consumed", occurred_at=days_ago(2))["event_id"]
    for event_id, day in ((opened, 1), (ended, 5)):
        with pytest.raises(ValueError, match="contradict each other|opened or bought"):
            corrections.correct_event(lake, event_id, occurred_at=days_ago(day))
    with pytest.raises(ValueError, match="contradict each other"):
        corrections.correct_event(lake, opened, status="gifted")
    assert corrections.correct_event(lake, ended, occurred_at=days_ago(3))["state"]["status"] == "consumed"


def test_the_day_a_bottle_was_bought_is_put_right(lake, bought):
    bottle_id, _ = bought
    [acquired] = [e for e in lake.rows(EVENTS) if e["bottle_id"] == bottle_id]
    state = corrections.correct_event(lake, acquired["event_id"], occurred_at=date(2021, 5, 1))["state"]
    assert (state["purchase_date"], state["acquired_at"][:10]) == ("2021-05-01", "2021-05-01")
    with pytest.raises(ValueError, match="before the vintage"):
        corrections.correct_event(lake, acquired["event_id"], occurred_at=date(2017, 5, 1))
    for said, problem in (
        ({"status": "opened"}, "not for a status"),
        ({"bottle_id": bought[1]}, "move_to_wine"),
        ({"never_happened": True}, "take_back_bottle"),
    ):
        with pytest.raises(ValueError, match=problem):
            corrections.correct_event(lake, acquired["event_id"], **said)


def test_an_opening_that_never_happened_takes_its_tasting_along(lake, bought):
    bottle_id, _ = bought
    logged = cellar.log_tasting(lake, bottle_id, "opened", notes="flat")
    done = corrections.correct_event(lake, logged["event_id"], never_happened=True)
    assert done["state"]["status"] == "in_cellar" and notes(lake) == []
    assert "taken back with it" in done["messages"][0]
    cellar.log_tasting(lake, bottle_id, "opened", notes="bright")
    assert [n["note_text"] for n in notes(lake)] == ["bright"], "the old one does not come back"


def test_only_the_end_of_a_bottle_never_happened(lake, bought):
    bottle_id, _ = bought
    cellar.log_tasting(lake, bottle_id, "opened", notes="salty")
    ended = cellar.log_tasting(lake, bottle_id, "consumed")["event_id"]
    assert corrections.correct_event(lake, ended, never_happened=True)["state"]["status"] == "opened"
    assert [n["note_text"] for n in notes(lake)] == ["salty"]


def test_a_step_of_an_order_is_for_the_order_to_take_back(lake, bought):
    [coming] = orders.add_order(lake, [VALE | {"bottles": 1}])["wines"][0]["bottle_ids"]
    cellar.log_tasting(lake, bought[0], "opened")
    with pytest.raises(ValueError, match="on order"):
        corrections.move_tasting(lake, bought[0], coming)
    orders.record_arrival(lake)
    steps = [e for e in lake.rows(EVENTS) if e["bottle_id"] == coming]
    assert {e["event_type"] for e in steps} == {"ordered", "acquired"}
    for step in steps:
        with pytest.raises(ValueError, match="a step of its order"):
            corrections.correct_event(lake, step["event_id"], occurred_at=days_ago(1))
    corrections.move_tasting(lake, bought[0], coming)
    assert (status(lake, bought[0]), status(lake, coming)) == ("in_cellar", "opened")


def test_a_move_that_never_happened(lake, bought):
    bottle_id, _ = bought
    cellar.update_bottle(lake, bottle_id, storage_unit="basement_fridge_1")
    cellar.update_bottle(lake, bottle_id, storage_unit="walk_in_cellar")
    moved = [e for e in lake.rows(EVENTS) if e["storage_unit"] == "walk_in_cellar"]
    state = corrections.correct_event(lake, moved[0]["event_id"], never_happened=True)["state"]
    assert state["storage_unit"] == "basement_fridge_1"


def test_events_that_contradict_each_other_are_settled(lake, bought):
    """Two computers can each log an end that is sound by itself."""
    wrong, right = bought
    first, second = (
        {
            "event_id": name,
            "bottle_id": wrong,
            "event_type": "consumed",
            "occurred_at": settings.utcnow() - timedelta(days=day),
            "recorded_at": settings.utcnow(),
        }
        for name, day in (("first", 3), ("second", 2))
    )
    lake.append(EVENTS, [first])
    lake.append(EVENTS, [second])
    with pytest.raises(ValueError, match="contradict each other"):
        corrections.correct_event(lake, "second", occurred_at=days_ago(1))
    assert corrections.correct_event(lake, "second", bottle_id=right)["state"]["status"] == "consumed"
    assert status(lake, wrong) == "consumed"
    lost = first | {"event_id": "lost", "bottle_id": "00000000-0000-4000-8000-000000000000"}
    lake.append(EVENTS, [lost])
    done = corrections.correct_event(lake, "lost", never_happened=True)
    assert done["state"] is None and "was never acquired" in done["messages"][0]
    with pytest.raises(ValueError, match="entered by mistake"):
        corrections.correct_event(lake, "lost", never_happened=True)


def test_a_correction_says_what_is_right(lake, bought):
    event_id = cellar.log_tasting(lake, bought[0], "opened")["event_id"]
    for said, problem in (
        ({}, "Say what is right"),
        ({"never_happened": True, "status": "consumed"}, "Say what is right"),
        ({"status": "acquired"}, "status must be one of"),
        ({"bottle_id": "x"}, "no bottle"),
    ):
        with pytest.raises(ValueError, match=problem):
            corrections.correct_event(lake, event_id, **said)
    with pytest.raises(ValueError, match="no event"):
        corrections.correct_event(lake, "x", never_happened=True)
    mistakes.take_back_bottle(lake, bought[0], confirmed=True)
    with pytest.raises(ValueError, match="bring_back_bottle"):
        corrections.correct_event(lake, event_id, status="consumed")


@pytest.fixture
def drunk(lake, tmp_path):
    """Two bottles of one wine and one of another. A photo of the first came with "I'm drinking this"."""
    first, second, other = (cellar.add_bottle(lake, **wine)["bottle_id"] for wine in (HILL, HILL, VALE))
    Image.new("RGB", (30, 40), "teal").save(tmp_path / "photo.png")

    def send(purpose=None, **said):
        return cellar.ingest_photo(lake, tmp_path / "photo.png", "front_label", purpose=purpose, **said)

    reading = {"labels": [HILL | {"legibility": "clear"}], "unread_bottles": 0}
    send("drinking", bottle_id=first, reading=reading, tasting={"score": 8})
    [opened] = [e for e in lake.rows(EVENTS) if e["event_type"] == "opened"]
    return send, opened["event_id"], first, second, other


def test_the_photo_of_a_drink_that_never_happened_opens_nothing_again(lake, drunk):
    send, opened, first, *_ = drunk
    corrections.correct_event(lake, opened, never_happened=True)
    before = lines(lake)
    [label] = send()["labels"]
    assert (label["result"], label["bottle_id"]) == ("bottle_here", first)
    [asked] = send("drinking")["open_labels"]
    assert asked["on_record"] == [{"bottle_id": first, "status": "in_cellar"}]
    assert lines(lake) == before and status(lake, first) == "in_cellar"


@pytest.mark.parametrize("by_event", [True, False])
def test_the_photo_of_a_drink_goes_to_the_bottle_that_it_was(lake, drunk, by_event):
    send, opened, first, second, _ = drunk
    if by_event:
        corrections.correct_event(lake, opened, bottle_id=second)
    else:
        corrections.move_tasting(lake, first, second)
    assert cellar.bottle_state(lake, first)["photo_sha256"] is None
    before = lines(lake)
    [label] = send("drinking")["labels"]
    assert (label["result"], label["bottle_id"]) == ("opened", second)
    assert lines(lake) == before and status(lake, first) == "in_cellar"


def test_the_photo_of_a_drink_stays_with_the_wine_that_it_shows(lake, drunk):
    send, _, first, _, other = drunk
    corrections.move_tasting(lake, first, other)
    assert cellar.bottle_state(lake, first)["photo_sha256"] and status(lake, other) == "opened"
    assert cellar.bottle_state(lake, other)["photo_sha256"] is None
    before = lines(lake)
    assert [send(word)["labels"][0]["result"] for word in (None, "drinking")] == ["bottle_here", "question"]
    assert lines(lake) == before
