"""One change taken back as a whole, with what stood there before it."""

from datetime import timedelta

import pytest

from wine_registry import settings
from wine_registry.ingest import cellar, orders, undo, wines
from wine_registry.lake import Lake

WINE = {"producer": "Domaine Imaginaire", "cuvee": "Les Tests", "appellation_label": "Chablis"}


def on_record(lake):
    bottles = cellar.bottles(lake)
    known = wines.on_record(lake)
    of = {bottle["wine_id"] for bottle in bottles.values()}
    states = {b: {k: v for k, v in s.items() if "recorded" not in k} for b, s in bottles.items()}
    notes = [n for n in wines.latest(lake, "raw_tasting_notes").values() if not n["taken_back"]]
    return states, {w: known[w] for w in of}, sorted(n["note_text"] for n in notes)


def written(lake):
    return {table: [*lake.rows(table)] for table in undo.TABLES}


@pytest.fixture
def two(lake):
    """Two bottles of a wine that nothing more is known of."""
    first = cellar.add_bottle(lake, **WINE, vintage=2021)["bottle_id"]
    return first, cellar.add_bottle(lake, **WINE, vintage=2021)["bottle_id"]


CHANGES = {
    "one more bottle": lambda lake, b: cellar.add_bottle(lake, **WINE, vintage=2021),
    "a bottle of a new wine": lambda lake, b: cellar.add_bottle(lake, producer="Weingut Erfunden"),
    "three bottles": lambda lake, b: cellar.add_bottle(lake, producer="Weingut Erfunden", quantity=3),
    "a first place": lambda lake, b: cellar.update_bottle(lake, b, storage_unit="basement_fridge_1"),
    "a first price, shop and day": lambda lake, b: cellar.update_bottle(
        lake, b, price=20, merchant="The Example Shop", purchase_date=settings.today()
    ),
    "another year for one of them": lambda lake, b: cellar.update_bottle(lake, b, vintage=2020),
    "a corrected name, for both": lambda lake, b: cellar.update_bottle(lake, b, producer="Domaine Imaginé"),
    "a detail nobody had stated": lambda lake, b: cellar.update_bottle(lake, b, abv=12.5),
    "peak years": lambda lake, b: cellar.update_bottle(lake, b, peak_start=2027, peak_end=2030),
    "opened": lambda lake, b: cellar.log_tasting(lake, b, "opened"),
    "drunk, with what was said of it": lambda lake, b: cellar.log_tasting(
        lake, b, "consumed", notes="Chalk and lemon.", occurred_at=settings.today()
    ),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_taken_back_leaves_what_was_before_and_taken_back_again_returns(lake, two, change):
    before = on_record(lake)
    CHANGES[change](lake, two[0])
    made, after, lines = lake.last_change, on_record(lake), written(lake)
    assert after != before
    asked = undo.take_back(lake, made)
    assert asked.change_id == made and written(lake) == lines, "until it is confirmed nothing is written"
    undo.take_back(lake, made, confirmed=True)
    assert on_record(lake) == before
    assert all(line in written(lake)[table] for table in lines for line in lines[table]), "nothing is deleted"
    undo.take_back(lake, confirmed=True)
    assert on_record(lake) == after, "the last change was the taking back"


def test_a_place_that_stood_there_before_is_there_again(lake, two):
    cellar.update_bottle(lake, two[0], storage_unit="basement_fridge_1", rack_slot="top", price=20)
    before = on_record(lake)
    cellar.update_bottle(lake, two[0], storage_unit="basement_fridge_2", price=30)
    undo.take_back(lake, confirmed=True)
    assert on_record(lake) == before


def test_no_wait_that_was_the_other_one(lake, two):
    first, second = two
    cellar.log_tasting(lake, first, "consumed", occurred_at=settings.today())
    undo.take_back(lake, confirmed=True)
    cellar.log_tasting(lake, second, "consumed", occurred_at=settings.today())
    status = {b: about["status"] for b, about in cellar.bottles(lake).items()}
    assert status == {first: "in_cellar", second: "consumed"}


def test_a_wine_that_a_bottle_was_not_for_long_leaves_nothing_behind(lake, two):
    """It was put right once more since. What was said of that wine is then of none."""
    states = [on_record(lake)[0]]
    cellar.move_to_wine(lake, two[0], producer="Weingut Erfunden", appellation_label="Mosel")
    wrong = lake.last_change
    cellar.move_to_wine(lake, two[0], producer="Bodega Ejemplo", appellation_label="Rioja")
    states.append(on_record(lake)[0])
    undo.take_back(lake, wrong, confirmed=True)
    assert on_record(lake)[0] == states[1] != states[0]
    named = {e["wine_id"] for e in wines.latest(lake, "raw_bottle_events").values()}
    assert {r["wine_id"] for r in wines.latest(lake, "raw_wine_records").values()} <= named


def test_added_then_moved_then_drunk_is_taken_back_one_after_the_other(lake):
    states = [on_record(lake)]
    bottle = cellar.add_bottle(lake, **WINE)["bottle_id"]
    changes = [lake.last_change]
    for change in (
        lambda: cellar.update_bottle(lake, bottle, storage_unit="basement_fridge_1"),
        lambda: cellar.log_tasting(lake, bottle, "consumed"),
    ):
        states.append(on_record(lake))
        change()
        changes.append(lake.last_change)
    for before, made in reversed([*zip(states, changes, strict=True)]):
        undo.take_back(lake, made, confirmed=True)
        assert on_record(lake) == before


def test_a_bottle_that_was_drunk_since_is_not_taken_back_as_never_added(lake):
    bottle = cellar.add_bottle(lake, **WINE)["bottle_id"]
    added = lake.last_change
    cellar.log_tasting(lake, bottle, "consumed", notes="Chalk and lemon.")
    taken_back = undo.take_back(lake, added)
    assert taken_back.bottles[bottle][0]["status"] == "consumed", "the question can say that it was drunk"


def test_twice_does_nothing_more(lake, two):
    cellar.log_tasting(lake, two[0], "consumed")
    made = lake.last_change
    undo.take_back(lake, made, confirmed=True)
    lines = written(lake)
    with pytest.raises(undo.ChangedSince) as again:
        undo.take_back(lake, made, confirmed=True)
    assert again.value.bottle_ids == [two[0]] and written(lake) == lines


def test_a_bottle_taken_back_can_be_added_again(lake):
    first = cellar.add_bottle(lake, **WINE, colour="white")["bottle_id"]
    undo.take_back(lake, confirmed=True)
    assert cellar.bottles(lake) == {}
    second = cellar.add_bottle(lake, **WINE, colour="white")["bottle_id"]
    assert [*cellar.bottles(lake)] == [second] != [first]


def test_a_change_of_another_computer_is_taken_back_by_its_id(lake, two, tmp_path):
    here = Lake(lake.root)  # the same lines, read by a program that did not write them
    cellar.log_tasting(lake, two[0], "consumed")
    undo.take_back(here, lake.last_change, confirmed=True)
    assert cellar.bottles(lake)[two[0]]["status"] == "in_cellar"
    assert here.last_change != lake.last_change


@pytest.mark.parametrize("wrong", ["nonsense", "2020-01-01T00:00:00", "2020-01-01T00:00:00+00:00", ""])
def test_a_change_that_is_not_on_record_is_not_taken_for_another(lake, two, wrong):
    lines = written(lake)
    with pytest.raises(ValueError, match="no such change|is not the change_id"):
        undo.take_back(lake, wrong, confirmed=True)
    assert written(lake) == lines


def test_nothing_on_record_is_nothing_to_take_back(lake):
    with pytest.raises(ValueError, match="Nothing is on record yet"):
        undo.take_back(lake)


def test_a_corrected_order_is_again_what_it_was(lake):
    """Its day stands in two lines for each bottle, and one of them is the first of that bottle."""
    ordered = [{"producer": "Domaine Imaginaire", "bottles": 2}]
    order = orders.add_order(lake, ordered, ordered_on="2026-12-01", merchant="Example Wine Shop", duties=3)
    said = ("order_id", "purchase_date", "status_since", "merchant", "duties_usd", "expected_arrival")
    before = {b: [bottle[k] for k in said] for b, bottle in cellar.bottles(lake).items()}
    about = {"ordered_on": "2026-11-30", "merchant": "Another Shop", "duties": 9, "expected_arrival": "2027"}
    for name in about:
        orders.correct_order(lake, order["order_id"], **{name: about[name]})
        undo.take_back(lake, confirmed=True)
        assert {b: [bottle[k] for k in said] for b, bottle in cellar.bottles(lake).items()} == before, name


def test_a_step_of_an_order_taken_back_leaves_the_order(lake):
    """What arrived by mistake is on order again; what was never ordered was never there."""
    states, changes = [on_record(lake)], []
    order = {}
    for step in (
        lambda: order.update(orders.add_order(lake, [{"producer": "Domaine Imaginaire", "bottles": 2}])),
        lambda: orders.record_arrival(lake, order_id=order["order_id"], storage_unit="basement_fridge_1"),
    ):
        step()
        states.append(on_record(lake))
        changes.append(lake.last_change)
    assert {b["status"] for b in cellar.bottles(lake).values()} == {"in_cellar"}
    undo.take_back(lake, changes[1], confirmed=True)
    assert on_record(lake) == states[1]
    assert {b["status"] for b in cellar.bottles(lake).values()} == {"on_order"}
    undo.take_back(lake, changes[0], confirmed=True)
    assert on_record(lake) == states[0] and cellar.bottles(lake) == {}


# --- the day it was drunk ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("days", [0, 1, 30, 400])
def test_a_bottle_recorded_today_may_have_been_drunk_before(lake, days):
    """Nobody said when it came: that it was recorded today does not say that it came today."""
    bottle = cellar.add_bottle(lake, **WINE)["bottle_id"]
    day = settings.today() - timedelta(days=days)
    cellar.log_tasting(lake, bottle, "consumed", occurred_at=day)
    state = cellar.bottles(lake)[bottle]
    assert state["status"] == "consumed" and settings.day_of(state["status_since"]) == day


def test_a_bottle_is_not_drunk_before_the_day_it_was_bought(lake):
    bought = settings.today() - timedelta(days=10)
    bottle = cellar.add_bottle(lake, **WINE, purchase_date=bought)["bottle_id"]
    lines = written(lake)
    for check in (True, False):  # the question comes from the first: it is refused before anyone is asked
        with pytest.raises(ValueError, match=str(bought)):
            cellar.log_tasting(lake, bottle, "consumed", occurred_at=bought - timedelta(days=5), check=check)
    assert written(lake) == lines
    cellar.update_bottle(lake, bottle, purchase_date=bought - timedelta(days=6))
    cellar.log_tasting(lake, bottle, "consumed", occurred_at=bought - timedelta(days=5))
    assert cellar.bottles(lake)[bottle]["status"] == "consumed", "an earlier day of purchase helps"


def test_a_day_that_is_still_to_come_is_refused_and_one_that_began_somewhere_is_not(lake, monkeypatch):
    bottle = cellar.add_bottle(lake, **WINE)["bottle_id"]
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", "UTC")
    with pytest.raises(ValueError, match="is still to come"):
        cellar.log_tasting(lake, bottle, "opened", occurred_at=settings.today() + timedelta(days=1))
    monkeypatch.delenv("WINE_REGISTRY_TIME_ZONE")
    with pytest.raises(ValueError, match="is still to come"):
        cellar.log_tasting(lake, bottle, "opened", occurred_at=settings.today() + timedelta(days=2))
    assert cellar.bottles(lake)[bottle]["status"] == "in_cellar"
