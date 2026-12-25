"""Wine that was ordered and is not here yet. Every wine, shop and price is invented."""

import json
import re
import shutil
import uuid
from datetime import date, datetime, timedelta
from itertools import product

import duckdb
import pytest
from PIL import Image

from wine_registry import contracts, provenance, settings
from wine_registry.ingest import cellar, change, mistakes, orders, wines
from wine_registry.lake import LakeError
from wine_registry.taste import remarks

RIDGE = {"producer": "Domaine Imaginaire", "appellation_label": "Chablis", "vintage": 2023}
SHORE = {"producer": "Cantina Inesistente", "cuvee": "Riva Falsa"}
SHOP = "Example Wine Shop"
TODAY = settings.today()
DAY = TODAY - timedelta(days=30)


def count(lake):
    return {table: len(list(lake.rows(table))) for table in contracts.names("raw")}


def order(lake, *stated, **said):
    """Two six-packs of one wine, unless something else is said."""
    said = {"merchant": SHOP, "ordered_on": DAY} | said
    return orders.add_order(lake, stated or [RIDGE | {"bottles": 12, "price": 20}], **said)


def ids(answer):
    return [bottle_id for wine in answer["wines"] for bottle_id in wine["bottle_ids"]]


def statuses(lake, bottle_ids):
    found = cellar.bottles(lake)
    return [found[bottle_id]["status"] for bottle_id in bottle_ids]


def merge(lake, other):
    """What two computers wrote, put together as a sync does: files are only added."""
    shutil.copytree(other.root / "raw", lake.root / "raw", dirs_exist_ok=True)


def twin(lake, tmp_path):
    """The same lake on another computer."""
    shutil.copytree(lake.root, tmp_path / "other")
    return type(lake)(tmp_path / "other")


@pytest.fixture
def mixed(lake):
    """A bottle that arrived, one of the same order that did not yet, and one that was never ordered."""
    both = ids(order(lake, RIDGE | {"bottles": 2}))
    own = cellar.add_bottle(lake, **SHORE)["bottle_id"]
    [first] = orders.record_arrival(lake, bottles=1)["bottles"]
    [second] = {*both} - {first}
    return first, second, own


# --- an order --------------------------------------------------------------------------------------------------------


def test_what_was_ordered_is_on_record_bottle_by_bottle_and_not_here(lake):
    done = order(lake, shipping=25, duties=10, expected_arrival="2099-03")
    assert done["recorded"] and done["wines"][0]["name"] == "2023 Domaine Imaginaire Chablis"
    assert len(set(ids(done))) == 12 and statuses(lake, ids(done)) == ["on_order"] * 12
    lines = list(lake.rows("raw_bottle_events"))
    assert {(e["event_type"], e["order_id"], e["merchant"]) for e in lines} == {
        ("ordered", done["order_id"], SHOP)
    }
    bottle = cellar.bottles(lake)[ids(done)[0]]
    assert bottle["purchase_date"] == DAY.isoformat() and bottle["purchase_price_usd"] == 20
    assert (bottle["shipping_usd"], bottle["duties_usd"], bottle["expected_arrival"]) == (
        2.09,
        0.84,
        "2099-03",
    )
    assert [bottle[k] for k in ("storage_unit", "rack_slot", "storage_temp_c", "acquired_at")] == [None] * 4

    told = orders.on_order(lake)
    assert told["messages"] == [f"12 bottles of 2023 Domaine Imaginaire Chablis on order since {DAY}."]
    [listed] = told["orders"]
    assert (listed["ordered_on"], listed["merchant"], listed["expected_arrival"]) == (
        DAY.isoformat(),
        SHOP,
        "2099-03",
    )
    assert [(w["name"], w["bottles"]) for w in listed["wines"]] == [("2023 Domaine Imaginaire Chablis", 12)]
    assert sorted(listed["wines"][0]["bottle_ids"]) == sorted(ids(done))


def test_what_the_order_does_not_say_stays_unknown_and_is_said(lake):
    done = order(lake, SHORE | {"bottles": 1}, merchant=None, ordered_on=None)
    [bottle] = cellar.bottles(lake).values()
    unknown = (
        "status_since",
        "purchase_date",
        "expected_arrival",
        "merchant",
        "purchase_price_usd",
        "shipping_usd",
    )
    assert [bottle[k] for k in unknown] == [None] * len(unknown)
    said = " ".join(done["messages"])
    assert "names no vintage" in said and "Nobody said when it was ordered" in said
    told = orders.on_order(lake)
    assert told["orders"][0]["ordered_on"] is None
    assert told["messages"] == [
        "1 bottle of Cantina Inesistente Riva Falsa on order since a day nobody named."
    ]


@pytest.mark.parametrize(
    ("total", "bottles"), [*product((0, 0.01, 0.11, 19.99, 25, 100.1, 1234567.89), (1, 2, 3, 7, 12, 144))]
)
def test_a_cost_is_shared_out_to_the_cent(total, bottles):
    shares = orders._shares("shipping_usd", total, bottles)
    assert len(shares) == bottles and sum(round(share * 100) for share in shares) == round(total * 100)
    assert max(shares) - min(shares) < 0.011 and shares == sorted(shares, reverse=True)


def test_the_costs_of_an_order_are_shared_over_all_its_wines_and_a_case_price_over_its_bottles(lake):
    done = order(
        lake,
        RIDGE | {"bottles": 6, "price_for_all": 100},
        SHORE | {"bottles": 5, "price": 31.5},
        shipping=19.99,
        duties=0.07,
    )
    found = cellar.bottles(lake)
    ridge, shore = ([found[b] for b in wine["bottle_ids"]] for wine in done["wines"])
    assert sorted(b["purchase_price_usd"] for b in ridge) == [16.66, 16.66, 16.67, 16.67, 16.67, 16.67]
    assert {b["purchase_price_usd"] for b in shore} == {31.5}
    for column, total in (("shipping_usd", 1999), ("duties_usd", 7)):
        assert sum(round(b[column] * 100) for b in found.values()) == total


@pytest.mark.parametrize(
    ("stated", "said", "problem"),
    [
        ([], {}, "which wines"),
        ([RIDGE], {}, "how many"),
        ([RIDGE | {"bottles": 0}], {}, "how many"),
        ([RIDGE | {"bottles": True}], {}, "how many"),
        ([RIDGE | {"bottles": 1.0}], {}, "how many"),
        ([{"cuvee": "Nobody's", "bottles": 1}], {}, "at least a producer"),
        ([RIDGE | {"bottles": 2, "price": 5, "price_for_all": 10}], {}, "not both"),
        ([RIDGE | {"bottles": 2, "price": -5}], {}, "at least 0"),
        ([RIDGE | {"bottles": 2, "price": 20.005}], {}, "whole cents"),
        ([RIDGE | {"bottles": 2, "price_for_all": 10.005}], {}, "whole cents"),
        ([RIDGE | {"bottles": 2}], {"shipping": -1}, "shipping must be an amount"),
        ([RIDGE | {"bottles": 2}], {"duties": float("nan")}, "duties must be an amount"),
        ([RIDGE | {"bottles": 2}], {"duties": "ten"}, "duties must be an amount"),
        ([RIDGE | {"bottles": 2}], {"ordered_on": TODAY + timedelta(days=2)}, "in the future"),
        ([RIDGE | {"bottles": 2}], {"ordered_on": date(2020, 1, 1)}, "before the vintage"),
        ([RIDGE | {"bottles": 2}], {"expected_arrival": "soon"}, "a year, a month or a day"),
        ([RIDGE | {"bottles": 2}], {"expected_arrival": "2099-02-30"}, "a year, a month or a day"),
        ([RIDGE | {"bottles": 2}], {"expected_arrival": "2099-02-03T10:00"}, "expected_arrival must match"),
        ([RIDGE | {"bottles": 2}], {"expected_arrival": str(DAY.year - 1)}, "before the order"),
        ([RIDGE | {"bottles": 2}], {"expected_arrival": DAY.year - 1}, "before the order"),
        ([RIDGE | {"bottles": 2}], {"expected_arrival": True}, "a year, a month or a day"),
        ([RIDGE | {"bottles": 2}], {"ordered_on": "in May"}, "ordered_on is a day: YYYY-MM-DD"),
        ([RIDGE | {"bottles": 2, "storage_unit": "walk_in_cellar"}], {}, "unknown: storage_unit"),
        ([RIDGE | {"bottles": 2, "note": "leave it at the door"}], {}, "unknown: note"),
    ],
)  # fmt: skip
def test_what_cannot_be_an_order_is_refused_and_nothing_is_written(lake, stated, said, problem):
    before = count(lake)
    with pytest.raises(ValueError, match=problem):
        orders.add_order(lake, stated, **{"merchant": SHOP, "ordered_on": DAY} | said)
    assert count(lake) == before


def test_there_is_no_field_for_what_an_order_says_of_the_person(lake):
    secret = {"order_number": "A-4711-X", "address": "1 Invented Street", "card": "0000"}
    for name, value in secret.items():
        with pytest.raises(ValueError, match=f"unknown: {name}.*are not kept") as error:
            order(lake, RIDGE | {"bottles": 2, name: value})
        assert value not in str(error.value)
        with pytest.raises(ValueError, match=f"unknown: {name}.*are not kept"):
            order(lake, **{name: value})
    with pytest.raises(contracts.ContractError, match="order_id must match"):
        line = {"event_id": "e", "bottle_id": str(uuid.uuid4()), "wine_id": "w", "event_type": "ordered"}
        lake.append("raw_bottle_events", [line | {"recorded_at": settings.utcnow(), "order_id": "A-4711-X"}])
    of_a_shop = ("dim_wine_shops", "address")  # from an open listing of shops, not of a person or an order
    everywhere = {(table, c) for table in contracts.names() for c in contracts.load(table).columns}
    columns = {c for _, c in everywhere - {of_a_shop}}
    assert not {c for c in columns if re.search("address|card|payment|tracking|order_n|customer|email", c)}
    assert sum(count(lake).values()) == 0


def test_a_dry_run_says_the_same_and_writes_nothing(lake):
    told = order(lake, dry_run=True)
    assert not told["recorded"] and sum(count(lake).values()) == 0
    done = order(lake)
    assert (told["order_id"], ids(told)) == (done["order_id"], ids(done))


def test_the_same_order_twice_is_asked_about_and_one_more_is_added_when_they_say_so(lake):
    done = order(lake)
    before = count(lake)
    for stated in (RIDGE | {"bottles": 12, "price": 20}, RIDGE | {"bottles": 6}):
        asked = order(lake, stated)
        assert "12 bottles from Example Wine Shop" in asked["question"] and not asked["recorded"]
        assert [o["order_id"] for o in asked["orders"]] == [done["order_id"]]
    assert count(lake) == before
    assert asked["on_record"] == 1 and "besides=1" in asked["messages"][0]
    assert order(lake, besides=True)["question"], (
        "a yes is no number, and would add again each time it is sent"
    )
    more = order(lake, besides=1)
    assert more["order_id"] != done["order_id"] and not {*ids(more)} & {*ids(done)}
    assert more["wines"][0]["on_record_before"] and len(orders.on_order(lake)["orders"]) == 2
    assert orders.on_order(lake)["messages"] == [
        f"24 bottles of 2023 Domaine Imaginaire Chablis on order since {DAY}."
    ]
    before = count(lake)
    for besides in (1, True, None):
        again = order(lake, besides=besides)
        assert again["on_record"] == 2 and not again["recorded"] and count(lake) == before


def test_an_order_of_another_day_or_wine_is_not_the_same(lake):
    order(lake)
    assert order(lake, ordered_on=DAY - timedelta(days=1))["recorded"]
    assert order(lake, SHORE | {"bottles": 1})["recorded"]
    assert order(lake, ordered_on=None)["question"], "it may be any of them"


def test_an_order_that_two_computers_recorded_is_one(lake, tmp_path):
    other = twin(lake, tmp_path)
    here, there = order(lake, shipping=9.5), order(other, shipping=9.5)
    merge(lake, other)
    assert here["order_id"] == there["order_id"] and len(cellar.bottles(lake)) == 12


def test_an_order_adds_to_a_wine_on_record_what_nobody_stated_and_changes_nothing(lake):
    own = cellar.add_bottle(lake, **RIDGE, abv=12.5)
    done = order(lake, RIDGE | {"producer": "Imaginaire", "colour": "white", "abv": 13, "bottles": 1})
    [wine_id] = {own["wines"][0]["wine_id"], done["wines"][0]["wine_id"]}
    wine = wines.on_record(lake)[wine_id]
    assert (wine["producer"], wine["abv"], wine["colour"]) == ("Domaine Imaginaire", 12.5, "white")
    said = " ".join(done["messages"])
    assert "abv 13, otherwise than the record" in said
    assert f"1 in the cellar may be of 2023 Imaginaire Chablis too ({own['bottle_id']})" in said
    assert "take_back_bottle" in said


# --- it arrives ------------------------------------------------------------------------------------------------------


def test_six_of_them_came_and_the_rest_stays_on_order(lake):
    bottle_ids = ids(order(lake))
    came = orders.record_arrival(
        lake, bottles=6, arrived_on=DAY + timedelta(days=9), storage_unit="walk_in_cellar"
    )
    assert (came["question"], came["recorded"]) == (None, True) and len(came["bottles"]) == 6
    assert set(came["bottles"].values()) == {"in_cellar"} and "6 more of the order" in came["messages"][-1]
    assert sorted(statuses(lake, bottle_ids)) == ["in_cellar"] * 6 + ["on_order"] * 6
    bottle = cellar.bottles(lake)[next(iter(came["bottles"]))]
    assert bottle["acquired_at"] == change.as_kept(settings.start_of(DAY + timedelta(days=9)))
    assert (bottle["purchase_date"], bottle["purchase_price_usd"]) == (DAY.isoformat(), 20)
    assert (bottle["storage_unit"], bottle["storage_temp_c"]) == ("walk_in_cellar", 11.0)

    rest = orders.record_arrival(lake, besides=6)
    assert "Nobody said when it arrived" in rest["messages"][0] and len(rest["messages"]) == 1
    bottle = cellar.bottles(lake)[next(iter(rest["bottles"]))]
    assert (bottle["status"], bottle["acquired_at"], bottle["storage_unit"]) == ("in_cellar", None, None)
    assert orders.on_order(lake)["messages"] == ["Nothing is on order."] and not {*rest["bottles"]} & {
        *came["bottles"]
    }


def test_where_they_were_put_is_asked_and_can_be_said_for_all_of_them(lake):
    order(lake)
    came = orders.record_arrival(lake, arrived_on=TODAY)
    assert (
        came["recorded"]
        and "Where were the bottles put?" in came["question"]
        and "walk_in_cellar" in came["question"]
    )
    put = orders.place_bottles(lake, came["bottles"], storage_unit="walk_in_cellar", storage_temp_c="54.5 °F")
    assert put["recorded"] and len(put["bottles"]) == 12
    held = cellar.bottles(lake).values()
    assert {(b["storage_unit"], b["storage_temp_c"]) for b in held} == {("walk_in_cellar", 12.5)}
    before = count(lake)
    assert not orders.place_bottles(lake, came["bottles"], storage_unit="walk_in_cellar")["recorded"]
    assert count(lake) == before


def test_only_bottles_that_are_here_are_put_somewhere(lake, mixed):
    first, second, own = mixed
    for bottle_ids, unit, problem in (
        ([first, second], "walk_in_cellar", "Not in the cellar.*on order"),
        ([], "walk_in_cellar", "Say which"),
        ([first], None, "Say which"),
        ([first], "garage", "storage_unit must be one of"),
    ):
        with pytest.raises(ValueError, match=problem):
            orders.place_bottles(lake, bottle_ids, storage_unit=unit)
    assert orders.place_bottles(lake, [first, own], storage_unit="walk_in_cellar")["recorded"]


@pytest.mark.parametrize("said", [{}, {"bottles": 6}])
def test_the_same_arrival_sent_twice_adds_nothing(lake, said):
    done = order(lake, RIDGE | {"bottles": 6})
    first = orders.record_arrival(lake, arrived_on=TODAY, **said)
    before = count(lake)
    again = orders.record_arrival(lake, arrived_on=TODAY, **said)
    assert (again["question"], again["recorded"]) == (None, False) and again["bottles"] == first["bottles"]
    assert "already on record as arrived, on" in again["messages"][0] and len(again["messages"]) == 1
    named = orders.record_arrival(lake, arrived_on=TODAY, **said, order_id=done["order_id"])
    assert named["bottles"] == first["bottles"] and count(lake) == before


def test_as_many_again_on_the_same_day_are_asked_about_and_added_when_they_are_more(lake):
    order(lake)
    first = orders.record_arrival(lake, bottles=6, arrived_on=TODAY)
    before = count(lake)
    asked = orders.record_arrival(lake, bottles=6, arrived_on=TODAY)
    assert (
        f"6 bottles are already on record as arrived, on {TODAY}, and 6 are still on order"
        in asked["question"]
    )
    assert not asked["recorded"]
    assert asked["on_record"] == 6 and "besides=6" in asked["messages"][1] and count(lake) == before
    more = orders.record_arrival(lake, bottles=6, arrived_on=TODAY, besides=6)
    assert more["recorded"] and not {*more["bottles"]} & {*first["bottles"]}


@pytest.mark.parametrize("step", [orders.record_arrival, orders.cancel_order])
@pytest.mark.parametrize("on", [None, TODAY])
def test_one_of_several_calls_sent_again_adds_nothing(lake, step, on):
    order(lake, RIDGE | {"bottles": 24})
    day = {"arrived_on" if step is orders.record_arrival else "cancelled_on": on}
    calls = {"bottles": 5}, {"bottles": 6}, {"bottles": 4, "besides": 11}
    assert all(step(lake, **said, **day)["recorded"] for said in calls)
    before = count(lake)
    for said in (*calls, {"bottles": 15}, {"bottles": 1, "besides": True}, {}):
        again = step(lake, **said, **day)
        assert "15 bottles are already on record as" in again["question"] and not again["recorded"]
        assert "and 9 are still on order. Is this about those 15, or " in again["question"]
        assert again["on_record"] == len(again["bottles"]) == 15 and count(lake) == before


def test_a_broken_one_of_an_earlier_arrival_is_not_told_as_left_out(lake):
    order(lake)
    for besides in (None, 3):
        orders.record_arrival(lake, bottles=3, broken=1, besides=besides)
    again = orders.record_arrival(lake, bottles=3, broken=1)
    assert again["on_record"] == 6 and not any("broken" in said for said in again["messages"])
    more = orders.record_arrival(lake, bottles=3, broken=3)
    assert any("3 came broken was not recorded" in said for said in more["messages"])


def test_an_order_that_arrived_is_not_taken_for_the_next_one_of_the_same_wine(lake):
    order(lake, RIDGE | {"bottles": 6})
    orders.record_arrival(lake, bottles=6, arrived_on=TODAY)
    later = order(lake, RIDGE | {"bottles": 6}, ordered_on=TODAY)
    asked = orders.record_arrival(lake, bottles=6, arrived_on=TODAY)
    assert "or did more come?" in asked["question"] and set(statuses(lake, ids(later))) == {"on_order"}


def test_what_came_long_ago_is_not_meant_while_another_order_is_on_its_way(lake, monkeypatch):
    """On the day itself it may be the same call once more. Later "it came" is said of what is still to come."""
    order(lake, RIDGE | {"bottles": 6})
    orders.record_arrival(lake)
    later = ids(order(lake, RIDGE | {"bottles": 6}, ordered_on=TODAY))
    assert "or did more come?" in orders.record_arrival(lake)["question"]
    now = settings.utcnow() + timedelta(days=30)
    monkeypatch.setattr(settings, "utcnow", lambda: now)
    assert {*orders.record_arrival(lake)["bottles"]} == {*later}
    again = orders.record_arrival(lake)
    assert {*again["bottles"]} == {*later} and not again["recorded"], "the last order, not both"


@pytest.mark.parametrize("bottles", [None, 6])
def test_what_came_after_an_arrival_was_recorded_is_something_else(lake, monkeypatch, bottles):
    """Even when nobody named the day of the first one: it was here by then."""
    order(lake)
    first = orders.record_arrival(lake, bottles=6)
    now = settings.utcnow() + timedelta(days=5)
    monkeypatch.setattr(settings, "utcnow", lambda: now)
    rest = orders.record_arrival(lake, bottles=bottles, arrived_on=settings.today())
    assert rest["recorded"] and not {*rest["bottles"]} & {*first["bottles"]}


@pytest.mark.parametrize(
    "zone", ["UTC", "America/New_York", "Europe/Paris", "Asia/Tokyo", "Pacific/Honolulu"]
)
def test_a_day_is_the_same_on_a_computer_of_another_zone(lake, monkeypatch, zone):
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", zone)
    order(lake)
    orders.record_arrival(lake, bottles=6, arrived_on=DAY + timedelta(days=9))
    for other in ("UTC", "America/New_York", "Asia/Tokyo"):
        monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", other)
        for days, same in {8: False, 9: True, 10: False}.items():
            said = {"bottles": 6, "arrived_on": DAY + timedelta(days=days)}
            answer = orders.record_arrival(lake, **said, dry_run=True)
            assert ("on_record" in answer) == same, (zone, other, days)


def test_the_day_of_an_order_is_the_one_that_was_said_wherever_it_was_recorded(lake, monkeypatch):
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", "UTC")
    [bottle_id] = ids(order(lake, RIDGE | {"bottles": 1}))
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", "America/New_York")
    with pytest.raises(ValueError, match=f"not here: on order, since {DAY}."):
        cellar.log_tasting(lake, bottle_id, "opened")
    assert [event["on"] for event in provenance._recorded(lake, bottle_id)] == [str(DAY)]


def test_what_is_said_otherwise_of_an_arrival_on_record_is_not_dropped_in_silence(lake):
    order(lake, RIDGE | {"bottles": 2})
    orders.record_arrival(lake, arrived_on=TODAY, storage_unit="walk_in_cellar")
    before = count(lake)
    same = orders.record_arrival(
        lake, arrived_on=TODAY, storage_unit="walk_in_cellar", instead={"vintage": 2023}
    )
    assert len(same["messages"]) == 1, "nothing in it is new"
    other = orders.record_arrival(
        lake, arrived_on=TODAY, storage_unit="basement_fridge_1", instead={"vintage": 2022}, broken=1
    )
    said = " ".join(other["messages"])
    assert (
        "place_bottles does that" in said
        and "Another wine was not recorded" in said
        and "1 came broken" in said
    )
    assert count(lake) == before


def test_when_two_orders_fit_it_is_asked_which(lake):
    small, large = order(lake, RIDGE | {"bottles": 2}), order(lake, RIDGE | {"bottles": 6}, ordered_on=TODAY)
    wine_id = small["wines"][0]["wine_id"]
    before = count(lake)
    for said in ({}, {"wine_id": wine_id}, {"wine_id": wine_id, "bottles": 2}):
        asked = orders.record_arrival(lake, **said)
        assert "More than one order" in asked["question"] and not asked["recorded"]
        assert [o["order_id"] for o in asked["orders"]] == [small["order_id"], large["order_id"]]
    assert count(lake) == before
    came = orders.record_arrival(lake, wine_id=wine_id, bottles=5)
    assert {*came["bottles"]} <= {*ids(large)}, "only one has so many"
    assert {*orders.record_arrival(lake, order_id=small["order_id"], arrived_on=TODAY)["bottles"]} == {
        *ids(small)
    }


def test_when_an_order_is_of_two_wines_a_number_needs_the_wine(lake):
    done = order(lake, RIDGE | {"bottles": 3}, SHORE | {"bottles": 3})
    asked = orders.record_arrival(lake, bottles=3)
    assert "more than one wine" in asked["question"] and len(asked["orders"][0]["wines"]) == 2
    shore = done["wines"][1]
    came = orders.record_arrival(lake, bottles=3, wine_id=shore["wine_id"])
    assert {*came["bottles"]} == {*shore["bottle_ids"]}
    order(lake, SHORE | {"bottles": 1}, ordered_on=TODAY)
    assert len(orders.record_arrival(lake, order_id=done["order_id"], arrived_on=TODAY)["bottles"]) == 3


def test_bottles_that_cost_differently_keep_their_shares_whichever_come(lake):
    order(lake, RIDGE | {"bottles": 3, "price_for_all": 100}, shipping=10)
    before = {i: (b["purchase_price_usd"], b["shipping_usd"]) for i, b in cellar.bottles(lake).items()}
    orders.record_arrival(lake, bottles=2)
    orders.cancel_order(lake)
    assert before == {
        i: (b["purchase_price_usd"], b["shipping_usd"]) for i, b in cellar.bottles(lake).items()
    }


def test_another_vintage_came_and_one_bottle_was_broken(lake):
    done = order(lake, RIDGE | {"bottles": 3, "grapes": ["Chardonnay"]})
    was = done["wines"][0]["wine_id"]
    told = orders.record_arrival(lake, broken=1, arrived_on=TODAY, instead={"vintage": 2022})
    assert sorted(told["bottles"].values()) == ["arrived_broken", "in_cellar", "in_cellar"]
    found = cellar.bottles(lake)
    [broken] = [i for i, status in told["bottles"].items() if status == "arrived_broken"]
    [came] = {found[i]["wine_id"] for i in told["bottles"] if i != broken}
    assert came != was == found[broken]["wine_id"] and found[broken]["storage_temp_c"] is None
    record = wines.on_record(lake)
    assert (record[came]["vintage"], record[came]["grapes"]) == (2022, ["Chardonnay"])
    assert record[was]["vintage"] == 2023, "what was ordered stays as it was"
    assert f"Recorded as {came}, in place of {was}" in told["messages"][0]
    again = orders.record_arrival(lake, wine_id=was, broken=1, arrived_on=TODAY, instead={"vintage": 2022})
    assert again["bottles"] == told["bottles"] and len(again["messages"]) == 1, (
        "also by the wine that was ordered"
    )


def test_another_wine_came_and_takes_nothing_of_the_one_that_was_ordered(lake):
    [bottle_id] = ids(order(lake, RIDGE | {"bottles": 1, "abv": 12.5}))
    orders.record_arrival(lake, instead=SHORE)
    wine = wines.on_record(lake)[cellar.bottles(lake)[bottle_id]["wine_id"]]
    assert wine["producer"] == SHORE["producer"] and "abv" not in wine and "vintage" not in wine


def test_what_came_holds_over_what_was_corrected_while_it_was_on_order(lake):
    [bottle_id] = ids(order(lake, RIDGE | {"bottles": 1}))
    cellar.update_bottle(lake, bottle_id, vintage=2021, price=18)
    orders.record_arrival(lake, arrived_on=DAY, instead={"vintage": 2022})
    bottle = cellar.bottles(lake)[bottle_id]
    assert wines.on_record(lake)[bottle["wine_id"]]["vintage"] == 2022 and bottle["purchase_price_usd"] == 18


@pytest.mark.parametrize(
    ("said", "problem"),
    [
        ({"bottles": 0}, "say how many"),
        ({"bottles": True}, "say how many"),
        ({"bottles": 4}, "no order has more than 3 to come. Record each order by itself"),
        ({"broken": 4}, "how many of the 3"),
        ({"broken": -1}, "how many of the 3"),
        ({"broken": 3, "storage_unit": "walk_in_cellar"}, "All came broken"),
        ({"broken": 3, "instead": {"vintage": 2022}}, "All came broken"),
        ({"rack_slot": "A1"}, "for one bottle"),
        ({"arrived_on": DAY - timedelta(days=1)}, "before the order"),
        ({"arrived_on": TODAY + timedelta(days=2)}, "in the future"),
        ({"arrived_on": "last week"}, "arrived_on is a day: YYYY-MM-DD"),
        ({"arrived_on": 20260101}, "arrived_on is a day: YYYY-MM-DD"),
        ({"arrived_on": settings.utcnow()}, "arrived_on is a day: YYYY-MM-DD"),
        ({"instead": {"vintage": 2022}}, "bottles of one wine"),
        ({"instead": {"price": 3}}, "about the wine that came"),
        ({"storage_unit": "garage"}, "storage_unit must be one of"),
        ({"order_id": "another"}, "Nothing is on record as ordered"),
        ({"wine_id": "another"}, "Nothing is on record as ordered"),
    ],
)
def test_an_arrival_that_cannot_be_is_refused_and_nothing_is_written(lake, said, problem):
    order(lake, RIDGE | {"bottles": 2}, SHORE | {"bottles": 1})
    before = count(lake)
    with pytest.raises(ValueError, match=problem):
        orders.record_arrival(lake, **said)
    assert count(lake) == before


def test_what_was_ordered_is_not_named_as_what_came_instead(lake):
    order(lake)
    with pytest.raises(ValueError, match="what was ordered"):
        orders.record_arrival(lake, instead={"vintage": 2023})


def test_an_order_arrives_once_and_a_bottle_that_was_never_ordered_does_not(lake):
    cellar.add_bottle(lake, **RIDGE)
    with pytest.raises(ValueError, match="Nothing is on record as ordered"):
        orders.record_arrival(lake)
    order(lake, SHORE | {"bottles": 2})
    orders.record_arrival(lake, arrived_on=DAY)
    again = orders.record_arrival(lake, arrived_on=TODAY)
    said = " ".join(again["messages"])
    assert not again["recorded"] and f"as arrived, on {DAY}, so nothing was added" in said
    assert f"{TODAY} was not recorded" in said and "take_back" not in said, "it did arrive"
    with pytest.raises(ValueError, match="any more .in cellar.. If there is more, it was not on that order"):
        orders.record_arrival(lake, bottles=3)
    with pytest.raises(ValueError, match="any more .in cellar.. If that is wrong, use take_back"):
        orders.cancel_order(lake)


@pytest.mark.parametrize("there", [DAY, DAY + timedelta(days=1)])
def test_the_same_arrival_from_two_computers_is_one_and_of_different_days_a_question(lake, tmp_path, there):
    bottle_ids = ids(order(lake, RIDGE | {"bottles": 2}))
    other = twin(lake, tmp_path)
    orders.record_arrival(lake, arrived_on=DAY)
    orders.record_arrival(other, arrived_on=there)
    merge(lake, other)
    _, left_out = change.replayed(wines.latest(lake, "raw_bottle_events").values(), {})
    assert statuses(lake, bottle_ids) == ["in_cellar"] * 2 and len(left_out) == (0 if there == DAY else 2)


# --- it is cancelled, or was wrong on record --------------------------------------------------------------------------


def test_an_order_is_cancelled_in_part_and_then_the_rest(lake):
    done = order(lake, RIDGE | {"bottles": 4}, shipping=10)
    orders.record_arrival(lake, bottles=1)
    part = orders.cancel_order(lake, bottles=1, cancelled_on=TODAY)
    assert [*part["bottles"].values()] == ["cancelled"] and "2 more of the order" in part["messages"][0]
    before = count(lake)
    again = orders.cancel_order(lake, bottles=1, cancelled_on=TODAY)
    assert (
        again["bottles"] == part["bottles"]
        and "or were more cancelled?" in again["question"]
        and count(lake) == before
    )
    with pytest.raises(ValueError, match="before the order"):
        orders.cancel_order(lake, order_id=done["order_id"], cancelled_on=DAY - timedelta(days=1))
    rest = orders.cancel_order(lake, order_id=done["order_id"], besides=1)
    assert len(rest["bottles"]) == 2 and not {*rest["bottles"]} & {*part["bottles"]}
    assert rest["messages"] == ["Nobody said when it was cancelled, so no day is on record."]
    assert sorted(statuses(lake, ids(done))) == ["cancelled"] * 3 + ["in_cellar"]
    assert {b["shipping_usd"] for b in cellar.bottles(lake).values()} == {2.5}, "the shares stay as they were"
    assert not orders.cancel_order(lake)["recorded"], "said already"
    with pytest.raises(ValueError, match="None of it is on order any more .cancelled, in cellar"):
        orders.cancel_order(lake, bottles=4, cancelled_on=TODAY)
    for wrong in ({"order_id": "nothing"}, {"wine_id": "nothing"}):
        with pytest.raises(ValueError, match="Nothing is on record as ordered"):
            orders.cancel_order(lake, **wrong)


def test_duties_billed_later_are_shared_among_the_bottles_that_were_not_cancelled(lake):
    done = order(lake, RIDGE | {"bottles": 4}, shipping=10, expected_arrival="2099")
    [came] = orders.record_arrival(lake, bottles=1)["bottles"]
    [cancelled] = orders.cancel_order(lake, bottles=1)["bottles"]
    orders.correct_order(lake, done["order_id"], duties=10, shipping=7, merchant="Invented Cellars")
    found = cellar.bottles(lake)
    assert sorted(b["duties_usd"] for b in found.values()) == [0, 3.33, 3.33, 3.34]
    assert sorted(b["shipping_usd"] for b in found.values()) == [0, 2.33, 2.33, 2.34]
    assert found[cancelled]["duties_usd"] == found[cancelled]["shipping_usd"] == 0
    assert {(b["merchant"], b["expected_arrival"]) for b in found.values()} == {("Invented Cellars", "2099")}
    assert (found[came]["status"], found[cancelled]["status"]) == ("in_cellar", "cancelled")
    with pytest.raises(ValueError, match="what to correct"):
        orders.correct_order(lake, done["order_id"])
    with pytest.raises(ValueError, match="no order"):
        orders.correct_order(lake, "nothing", duties=1)


def test_the_day_of_an_order_can_be_put_right_but_not_after_it_arrived(lake):
    done = order(lake, RIDGE | {"bottles": 2})
    came = orders.record_arrival(lake, bottles=1, arrived_on=DAY + timedelta(days=5))["bottles"]
    earlier = DAY - timedelta(days=3)
    orders.correct_order(lake, done["order_id"], ordered_on=earlier)
    [waiting] = [bottle for i, bottle in cellar.bottles(lake).items() if i not in came]
    assert waiting["purchase_date"] == earlier.isoformat()
    assert waiting["status_since"] == change.as_kept(settings.start_of(earlier))
    with pytest.raises(ValueError, match="after the day it arrived"):
        orders.correct_order(lake, done["order_id"], ordered_on=DAY + timedelta(days=6))
    with pytest.raises(ValueError, match="before the order"):
        orders.correct_order(lake, done["order_id"], expected_arrival="1999")


def test_a_day_can_be_said_as_text_and_a_year_as_a_number(lake):
    done = order(lake, ordered_on=str(DAY), expected_arrival=2099)
    came = orders.record_arrival(lake, bottles=1, arrived_on=f" {TODAY} ")["bottles"]
    cancelled = orders.cancel_order(lake, bottles=1, cancelled_on=str(TODAY))["bottles"]
    found = cellar.bottles(lake)
    assert {(b["purchase_date"], b["expected_arrival"]) for b in found.values()} == {(str(DAY), "2099")}
    begins = change.as_kept(settings.start_of(TODAY))
    assert {found[i]["status_since"] for i in (*came, *cancelled)} == {begins}
    [told] = orders.correct_order(lake, done["order_id"], expected_arrival=date(2099, 3, 1))["orders"]
    assert told["expected_arrival"] == "2099-03-01"


@pytest.mark.parametrize(
    ("zone", "utc", "today"),
    [
        ("Asia/Tokyo", datetime(2026, 5, 2, 20), "2026-05-03"),
        ("Pacific/Honolulu", datetime(2026, 5, 2, 3), "2026-05-01"),
        ("UTC", datetime(2026, 5, 2, 20), "2026-05-02"),
    ],
)
def test_a_day_is_the_owners_wherever_the_server_runs(lake, monkeypatch, zone, utc, today):
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", zone)
    monkeypatch.setattr(settings, "utcnow", lambda: utc)
    order(lake, RIDGE | {"bottles": 3}, ordered_on=today)
    waiting = next(iter(cellar.bottles(lake)))
    with pytest.raises(ValueError, match=f"on order, since {today}"):
        cellar.log_tasting(lake, waiting, "opened")
    tomorrow = str(date.fromisoformat(today) + timedelta(days=1))
    with pytest.raises(ValueError, match="ordered_on is in the future"):
        order(lake, SHORE | {"bottles": 1}, ordered_on=tomorrow)
    for step, name in ((orders.record_arrival, "arrived_on"), (orders.cancel_order, "cancelled_on")):
        with pytest.raises(ValueError, match=f"{name} is in the future"):
            step(lake, bottles=1, **{name: tomorrow})
        [bottle_id] = step(lake, bottles=1, **{name: today})["bottles"]
        since = datetime.fromisoformat(cellar.bottles(lake)[bottle_id]["status_since"])
        assert str(settings.day_of(since)) == today


def test_every_step_can_be_told_first_with_nothing_written(lake):
    done = order(lake, RIDGE | {"bottles": 6}, SHORE | {"bottles": 1})
    ridge = {"wine_id": done["wines"][0]["wine_id"]}
    came = ridge | {"bottles": 3, "broken": 1, "instead": {"vintage": 2022}, "storage_unit": "kitchen_fridge"}

    def told(step, *what, **said):
        before = count(lake)
        first = step(lake, *what, **said, dry_run=True)
        assert not first["recorded"] and count(lake) == before
        after = step(lake, *what, **said)
        assert after["recorded"] and first | {"recorded": True} == after
        return after

    arrived = told(orders.record_arrival, **came)
    assert sorted(arrived["bottles"].values()) == ["arrived_broken", "in_cellar", "in_cellar"]
    assert {one["order_id"] for one in arrived["orders"]} == {done["order_id"]}
    assert any("4 more of the order are still on order" in said for said in arrived["messages"])
    assert [*told(orders.cancel_order, **ridge, bottles=1)["bottles"].values()] == ["cancelled"]
    changed = told(orders.correct_order, done["order_id"], shipping=12, merchant="Invented Cellars")
    assert changed["orders"][0]["merchant"] == "Invented Cellars"
    assert "12 US dollars of shipping are shared by 6 bottles." in changed["messages"]
    here = [i for i, status in arrived["bottles"].items() if status == "in_cellar"]
    cellar.update_bottle(lake, here[0], storage_unit="walk_in_cellar")
    placed = told(orders.place_bottles, here, storage_unit="walk_in_cellar")
    assert placed["messages"] == ["1 of the 2 are on record there already."]


def test_what_was_corrected_after_the_arrival_stays_when_that_is_taken_back_and_it_is_said(lake):
    [bottle_id] = ids(order(lake, RIDGE | {"bottles": 1}))
    was = cellar.bottles(lake)[bottle_id]["wine_id"]
    orders.record_arrival(lake)
    cellar.update_bottle(lake, bottle_id, vintage=2022)
    [said] = orders.take_back(lake, [bottle_id], "acquired", confirmed=True)["messages"]
    now = cellar.bottles(lake)[bottle_id]
    assert f"Ordered as {was}, and on order as {now['wine_id']} now" in said and now["wine_id"] != was
    cellar.update_bottle(lake, bottle_id, vintage=2023)
    orders.record_arrival(lake)
    assert orders.take_back(lake, [bottle_id], "acquired", confirmed=True)["messages"] == []


def test_a_step_is_taken_back_once_the_person_confirmed_it_and_can_be_taken_again(lake):
    [bottle_id] = ids(order(lake, RIDGE | {"bottles": 1}))
    ordered = cellar.bottles(lake)[bottle_id]
    orders.record_arrival(lake, arrived_on=DAY, instead={"vintage": 2022}, storage_unit="walk_in_cellar")
    cellar.update_bottle(lake, bottle_id, storage_unit="basement_fridge_1", rack_slot="3")
    arrived, before = cellar.bottles(lake)[bottle_id], count(lake)
    asked = orders.take_back(lake, [bottle_id], "acquired")
    assert "not arrive after all" in asked["question"] and not asked["recorded"] and count(lake) == before

    done = orders.take_back(lake, [bottle_id], "acquired", confirmed=True)
    assert done["bottles"] == {bottle_id: "on_order"} and cellar.bottles(lake)[bottle_id] == ordered
    assert count(lake) == before | {"raw_bottle_events": before["raw_bottle_events"] + 3}, (
        "lines were only added"
    )
    with pytest.raises(ValueError, match="not on record as acquired"):
        orders.take_back(lake, [bottle_id], "acquired", confirmed=True)

    orders.cancel_order(lake)
    orders.take_back(lake, [bottle_id], "cancelled", confirmed=True)
    assert cellar.bottles(lake)[bottle_id] == ordered
    orders.record_arrival(lake, broken=1)
    orders.take_back(lake, [bottle_id], "arrived_broken", confirmed=True)
    orders.record_arrival(lake, arrived_on=DAY, instead={"vintage": 2022})
    again = cellar.bottles(lake)[bottle_id]
    assert (again["status"], again["wine_id"]) == ("in_cellar", arrived["wine_id"])


def test_an_order_that_never_was_leaves_the_record_and_can_be_entered_again(lake):
    done = order(lake)
    assert "never ordered" in orders.take_back(lake, ids(done), "ordered")["question"]
    orders.take_back(lake, ids(done), "ordered", confirmed=True)
    assert cellar.bottles(lake) == {} and orders.on_order(lake)["orders"] == []
    back = mistakes.bring_back_bottle(lake, ids(done)[0])
    assert back["state"]["status"] == "on_order" and len(cellar.bottles(lake)) == 1
    orders.take_back(lake, ids(done)[:1], "ordered", confirmed=True)
    again = order(lake)
    assert again["recorded"] and len(cellar.bottles(lake)) == 12 and not {*ids(again)} & {*ids(done)}


def test_what_cannot_be_taken_back_is_refused(lake, mixed):
    first, second, own = mixed
    cellar.log_tasting(lake, first, "opened")
    before = count(lake)
    for bottle_ids, what, problem in (
        ([first], "acquired", "so it did arrive"),
        ([first], "ordered", "arrived"),
        ([second], "cancelled", "not on record as cancelled"),
        ([own], "acquired", "not on record as acquired with an order"),
        ([second], "opened", "what must be one of"),
        ([], "ordered", "which bottles"),
        (["x"], "ordered", "no bottle"),
    ):
        with pytest.raises(ValueError, match=problem):
            orders.take_back(lake, bottle_ids, what, confirmed=True)
    assert count(lake) == before


def test_a_bottle_that_is_here_is_not_proposed_for_one_that_is_on_order(lake):
    bare = cellar.add_bottle(lake, **RIDGE)["bottle_id"]
    [awaited] = ids(order(lake, RIDGE | {"bottles": 1, "price": 20}))
    asked = mistakes.take_back_bottle(lake, awaited)
    assert asked["bottle_id"] == awaited and "never ordered" in asked["question"]
    assert "cancel_order" in asked["question"] and [b["bottle_id"] for b in asked["bottles"]] == [awaited]
    asked = mistakes.take_back_bottle(lake, bare)
    assert asked["bottle_id"] == bare and "log_tasting" in asked["question"]
    done = mistakes.take_back_bottle(lake, awaited, confirmed=True)
    assert not [m for m in done["messages"] if "only bottle" in m]


# --- two computers -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("wrong", ["cancelled", "acquired"])
def test_an_arrival_here_and_a_cancellation_there_count_as_an_arrival_until_one_is_taken_back(
    lake, tmp_path, wrong
):
    done = order(lake, RIDGE | {"bottles": 1})
    [bottle_id] = ids(done)
    other = twin(lake, tmp_path)
    orders.record_arrival(lake, arrived_on=TODAY)
    orders.cancel_order(other, cancelled_on=DAY + timedelta(days=1))
    merge(lake, other)
    events = wines.latest(lake, "raw_bottle_events").values()
    [cancelled] = [e["event_id"] for e in events if e["event_type"] == "cancelled"]
    assert statuses(lake, [bottle_id]) == ["in_cellar"] and change.replayed(events, {})[1] == {cancelled}
    orders.take_back(lake, [bottle_id], wrong, confirmed=True)
    assert statuses(lake, [bottle_id]) == ["in_cellar" if wrong == "cancelled" else "cancelled"]
    assert change.replayed(wines.latest(lake, "raw_bottle_events").values(), {})[1] == set()


def test_a_delivery_without_a_day_told_on_two_computers_counts_once(lake, tmp_path):
    order(lake)
    other = twin(lake, tmp_path)
    orders.record_arrival(lake, bottles=5)
    came = orders.record_arrival(other, bottles=6)["bottles"]
    merge(lake, other)
    assert len(orders.on_order(lake)["orders"][0]["wines"][0]["bottle_ids"]) == 6
    assert set(statuses(lake, came)) == {"in_cellar"}


def test_two_came_here_and_the_other_two_were_cancelled_there(lake, tmp_path):
    order(lake, RIDGE | {"bottles": 4})
    other = twin(lake, tmp_path)
    came = orders.record_arrival(lake, bottles=2)["bottles"]
    cancelled = orders.cancel_order(other, bottles=2)["bottles"]
    merge(lake, other)
    assert statuses(lake, came) == ["in_cellar"] * 2 and statuses(lake, cancelled) == ["cancelled"] * 2


# --- what can be done with a bottle that is not here --------------------------------------------------------------------


@pytest.mark.parametrize("status", ["on_order", "cancelled", "arrived_broken"])
def test_a_bottle_that_is_not_here_cannot_be_opened_placed_or_photographed(lake, tmp_path, status):
    done = order(lake, RIDGE | {"bottles": 1})
    [bottle_id] = ids(done)
    if status == "cancelled":
        orders.cancel_order(lake)
    if status == "arrived_broken":
        orders.record_arrival(lake, broken=1, arrived_on=TODAY)
    before = count(lake)
    for attempt in (
        lambda: cellar.log_tasting(lake, bottle_id, "opened", score=9),
        lambda: cellar.update_bottle(lake, bottle_id, storage_unit="walk_in_cellar"),
        lambda: show(lake, tmp_path, RIDGE, bottle_id=bottle_id),
        lambda: show(lake, tmp_path, RIDGE, answers={1: bottle_id}),
    ):
        with pytest.raises(ValueError, match=f"is not here: {status.replace('_', ' ')}"):
            attempt()
    assert count(lake) == before


def test_a_bottle_is_not_opened_before_it_arrived(lake):
    [bottle_id] = ids(order(lake, RIDGE | {"bottles": 1}))
    orders.record_arrival(lake, arrived_on=DAY + timedelta(days=5))
    with pytest.raises(ValueError, match="before the bottle was here"):
        cellar.log_tasting(lake, bottle_id, "opened", occurred_at=DAY + timedelta(days=4))
    cellar.log_tasting(lake, bottle_id, "opened", occurred_at=DAY + timedelta(days=5))
    assert statuses(lake, [bottle_id]) == ["opened"]


def test_a_later_vintage_than_the_order_can_come_and_be_corrected(lake):
    [bottle_id] = ids(order(lake, SHORE | {"bottles": 1}, ordered_on=date(2020, 5, 1)))
    orders.record_arrival(lake, instead={"vintage": 2021})
    done = cellar.update_bottle(lake, bottle_id, storage_unit="walk_in_cellar", vintage=2022)
    assert wines.on_record(lake)[done["wine_id"]]["vintage"] == 2022


def test_a_correction_says_how_many_of_the_bottles_it_holds_for_are_only_on_order(lake):
    own, _ = (cellar.add_bottle(lake, **RIDGE)["bottle_id"] for _ in range(2))
    order(lake, RIDGE | {"bottles": 4})
    orders.cancel_order(lake, bottles=1)
    said = cellar.update_bottle(lake, own, colour="white")["messages"][0]
    assert "holds for 4 more of its bottles (3 of them on order) too" in said
    orders.cancel_order(lake, cancelled_on=TODAY, besides=1)
    assert "holds for 1 more of its bottles too" in cellar.update_bottle(lake, own, abv=12.5)["messages"][0]


# --- what is this wine to you? ---------------------------------------------------------------------------------------


def show(lake, tmp_path, *labels, role="front_label", **said):
    path = tmp_path / f"{len(labels)}{role}.png"
    Image.new("RGB", (30, 40), "teal" if len(labels) == 1 else "navy").save(path)
    reading = {"labels": [{"legibility": "clear"} | label for label in labels], "unread_bottles": 0}
    return cellar.ingest_photo(lake, path, role, **{"purpose": "cellar", "reading": reading} | said)


def test_the_answer_ordered_keeps_nothing_and_says_who_takes_it(lake, tmp_path):
    asked = show(lake, tmp_path, RIDGE, purpose=None)
    assert "ordered" in [choice["purpose"] for choice in asked["question"]["choices"]]
    told = show(lake, tmp_path, RIDGE, purpose="ordered", price=20, merchant=SHOP)
    assert (told["question"], told["recorded"]) == (None, False)
    assert told["messages"] == [settings.config("extraction")["papers"]["refused"]], "as for a picture of it"
    assert "add_order takes which they are" in told["messages"][0]
    assert sum(count(lake).values()) == 0 and not (lake.root / "blobs").exists()
    with pytest.raises(ValueError, match="bottle_id is for a bottle of the cellar"):
        own = cellar.add_bottle(lake, **SHORE)["bottle_id"]
        show(lake, tmp_path, RIDGE, purpose="ordered", bottle_id=own)


def test_one_label_of_a_group_is_on_order_and_the_other_one_is_here(lake, tmp_path):
    done = show(lake, tmp_path, RIDGE, SHORE, role="haul_group", purpose_by_label={2: "ordered"})
    assert [label["result"] for label in done["labels"]] == ["new_bottle", "ordered"]
    assert "label 2: add_order takes" in " ".join(done["messages"]) and len(done["bottle_ids"]) == 1
    before = count(lake)
    again = show(lake, tmp_path, RIDGE, SHORE, role="haul_group", purpose=None)
    assert [label["result"] for label in again["labels"]] == ["bottle_here", "ordered"]
    assert again["question"] is None and count(lake) == before, "what they said of a label holds"
    order(lake, SHORE | {"bottles": 1})
    came = show(lake, tmp_path, RIDGE, SHORE, role="haul_group", purpose=None, purpose_by_label={2: "cellar"})
    [asked] = came["open_labels"]
    assert asked["label"] == 2 and [c["status"] for c in asked["candidates"]] == ["on_order"]
    assert len(cellar.bottles(lake)) == 2, "it is a bottle here once they say that it came"
    only = show(
        lake, tmp_path, RIDGE, SHORE, role="haul_group", purpose="looking", purpose_by_label={1: "ordered"}
    )
    assert not only["recorded"]


def test_a_bottle_that_was_only_ordered_is_taken_back_when_they_say_so(lake, tmp_path):
    [wrong] = show(lake, tmp_path, RIDGE)["bottle_ids"]
    before = count(lake)
    asked = show(lake, tmp_path, RIDGE, purpose="ordered")
    assert asked["open_labels"][0]["on_record"][0]["bottle_id"] == wrong and count(lake) == before
    assert "now it is said to be on order and not here yet" in " ".join(asked["messages"])
    done = show(lake, tmp_path, RIDGE, purpose="ordered", answers={1: cellar.INSTEAD})
    assert done["recorded"] and cellar.bottles(lake) == {} and "add_order" in " ".join(done["messages"])
    [said] = wines.latest(lake, "raw_label_purposes").values()
    assert said["purpose"] == "ordered"


def test_the_photo_of_a_bottle_whose_arrival_was_a_mistake_asks_again_when_it_comes(lake, tmp_path):
    [bottle_id] = ids(order(lake, RIDGE | {"bottles": 1}))
    ordered = cellar.bottles(lake)[bottle_id]
    orders.record_arrival(lake)
    show(lake, tmp_path, RIDGE, bottle_id=bottle_id)
    orders.take_back(lake, [bottle_id], "acquired", confirmed=True)
    assert cellar.bottles(lake)[bottle_id] == ordered
    [question] = show(lake, tmp_path, RIDGE)["open_labels"]
    assert [c["bottle_id"] for c in question["candidates"]] == [bottle_id]
    orders.record_arrival(lake)
    assert show(lake, tmp_path, RIDGE, answers={1: bottle_id})["bottle_ids"] == [bottle_id]


@pytest.mark.parametrize("purpose", ["cellar", "drinking"])
def test_a_label_of_a_wine_on_order_asks_whether_it_has_come_instead_of_adding_a_bottle(
    lake, tmp_path, purpose
):
    bottle_ids = ids(order(lake, RIDGE | {"bottles": 2}))
    before = count(lake)
    asked = show(lake, tmp_path, RIDGE, purpose=purpose, dry_run=True)
    [question] = asked["open_labels"]
    assert {c["bottle_id"]: c["status"] for c in question["candidates"]} == dict.fromkeys(
        bottle_ids, "on_order"
    )
    [said] = [message for message in asked["messages"] if "2 of the candidates are on order" in message]
    assert "record_arrival first" in said
    assert count(lake) == before
    orders.record_arrival(lake)
    done = show(lake, tmp_path, RIDGE, purpose=purpose, answers={1: bottle_ids[0]})
    assert done["bottle_ids"][0] == bottle_ids[0] and len(cellar.bottles(lake)) == 2


def test_what_they_say_of_a_wine_they_had_out_is_kept_beside_an_order_of_it(lake):
    done = order(lake, RIDGE | {"bottles": 2})
    disliked = {"aspect_kind": "whole", "feeling": "disliked", "strength": "plain", "sureness": "clear"}
    words = "had a Chablis out, too oily"
    for about in ({"about_name": "Chablis"}, {"wine_ids": [done["wines"][0]["wine_id"]]}):
        noted = remarks.remember(lake, words, [disliked | {"quote": "too oily"}], **about)["noted"]
        assert "you didn't like it" in noted
    for wine in (RIDGE, SHORE):
        cellar.log_drunk_elsewhere(lake, **wine, notes="too oily")
    assert set(cellar.bottles(lake)) == {*ids(done)} and statuses(lake, ids(done)) == ["on_order"] * 2


def test_a_wine_drunk_long_ago_or_elsewhere_is_not_one_on_order(lake, tmp_path):
    order(lake, RIDGE | {"bottles": 1})
    for purpose in ("past", "elsewhere"):
        assert show(lake, tmp_path, RIDGE, purpose=purpose, dry_run=True)["open_labels"] == []


def test_a_bottle_added_by_hand_beside_an_order_is_added_and_said(lake):
    [awaited] = ids(order(lake, RIDGE | {"bottles": 1}))
    done = cellar.add_bottle(lake, **RIDGE)
    assert f"1 that may be of the same wine are on order ({awaited})" in done["messages"][0]
    assert statuses(lake, done["bottle_ids"]) == ["in_cellar"]


def test_a_label_puts_right_what_the_shop_called_the_wine(lake, tmp_path):
    [bottle_id] = ids(order(lake, RIDGE | {"producer": "Dom. Imag.", "bottles": 1}))
    orders.record_arrival(lake)
    shown = show(lake, tmp_path, RIDGE, bottle_id=bottle_id)
    [read] = shown["read_otherwise"]
    assert read["fields"]["producer"] == {"now": "Dom. Imag.", "new": RIDGE["producer"]}
    done = cellar.correct_from_photo(lake, bottle_id, read["photo_sha256"], ["producer"])
    assert wines.on_record(lake)[done["wine_id"]]["producer"] == RIDGE["producer"]
    more = order(lake, RIDGE | {"producer": "Dom. Imag.", "bottles": 1}, ordered_on=TODAY)
    assert more["wines"][0]["wine_id"] == done["wine_id"], "the shop's name for it still finds it"


# --- old lakes ----------------------------------------------------------------------------------------------------------


def test_a_lake_without_the_new_columns_still_works(lake):
    own = cellar.add_bottle(lake, **RIDGE, storage_unit="walk_in_cellar", purchase_date=DAY)["bottle_id"]
    [path] = lake.files("raw_bottle_events")
    line = json.loads(path.read_text(encoding="utf-8"))
    new = ("order_id", "shipping_usd", "duties_usd", "expected_arrival")
    path.write_text(json.dumps({k: v for k, v in line.items() if k not in new}) + "\n", encoding="utf-8")
    bottle = cellar.bottles(lake)[own]
    assert bottle["status"] == "in_cellar" and [bottle[k] for k in new] == [None] * 4
    assert orders.on_order(lake)["orders"] == []
    assert order(lake)["recorded"] and len(cellar.bottles(lake)) == 13
    cellar.log_tasting(lake, own, "opened")
    assert statuses(lake, [own]) == ["opened"]


def test_a_lake_of_a_newer_version_is_not_misread_nor_written_to(lake):
    """What this version does not know was written by a later one, as `ordered` is to the version before orders."""
    own = cellar.add_bottle(lake, **RIDGE)["bottle_id"]
    [path] = lake.files("raw_bottle_events")
    known = json.loads(path.read_text(encoding="utf-8"))
    newer = known | {"event_id": "later", "event_type": "teleported", "recorded_at": "2090-01-01T00:00:00"}
    path.with_name("235959999999-0000000a.jsonl").write_text(json.dumps(newer) + "\n", encoding="utf-8")
    before = count(lake)
    for attempt in (cellar.bottles, orders.on_order, order, lambda lake: cellar.add_bottle(lake, **SHORE)):
        with pytest.raises(
            LakeError, match="written by a newer version.*update.*raw_bottle_events: event_type"
        ):
            attempt(lake)
    assert count(lake) == before
    settled = newer | {"event_type": "corrected", "recorded_at": "2090-01-02T00:00:00"}
    path.with_name("235959999999-0000000b.jsonl").write_text(json.dumps(settled) + "\n", encoding="utf-8")
    assert statuses(lake, [own]) == ["in_cellar"], "of two lines with one id the later counts"


# --- the rules, each both ways -------------------------------------------------------------------------------------------

ORDER = str(uuid.UUID(int=7))


@pytest.mark.parametrize(
    ("rule", "line", "keeps_it"),
    [
        ("ordered_names_its_wine_and_its_order", {"event_type": "ordered"}, True),
        ("ordered_names_its_wine_and_its_order", {"event_type": "ordered", "wine_id": None}, False),
        ("ordered_names_its_wine_and_its_order", {"event_type": "ordered", "order_id": None}, False),
        ("acquired_names_its_wine", {"event_type": "acquired"}, True),
        ("acquired_names_its_wine", {"event_type": "acquired", "wine_id": None}, False),
        ("only_drinking_and_orders_have_no_date", {"event_type": "ordered", "occurred_at": None}, True),
        ("only_drinking_and_orders_have_no_date", {"event_type": "acquired", "occurred_at": None}, True),
        ("only_drinking_and_orders_have_no_date", {"event_type": "cancelled", "occurred_at": None}, True),
        (
            "only_drinking_and_orders_have_no_date",
            {"event_type": "arrived_broken", "occurred_at": None},
            True,
        ),
        ("only_drinking_and_orders_have_no_date", {"event_type": "opened", "occurred_at": None}, True),
        (
            "only_drinking_and_orders_have_no_date",
            {"event_type": "acquired", "occurred_at": None, "order_id": None},
            False,
        ),
        ("only_drinking_and_orders_have_no_date", {"event_type": "moved", "occurred_at": None}, False),
        ("only_drinking_and_orders_have_no_date", {"event_type": "corrected", "occurred_at": None}, False),
        ("what_is_not_here_has_no_place_photo_or_note", {"event_type": "acquired", "rack_slot": "1"}, True),
        ("what_is_not_here_has_no_place_photo_or_note", {"event_type": "acquired", "note": "x"}, True),
        *(
            ("what_is_not_here_has_no_place_photo_or_note", {"event_type": kind} | stated, False)
            for kind in ("ordered", "cancelled", "arrived_broken")
            for stated in ({"storage_unit": "walk_in_cellar"}, {"storage_temp_c": 9.0}, {"note": "No. 4711"})
        ),
        ("expected_arrival_pattern", {"event_type": "ordered", "expected_arrival": "2027-09"}, True),
        ("expected_arrival", {"event_type": "ordered", "expected_arrival": "autumn"}, False),
        ("shipping_usd", {"event_type": "ordered", "shipping_usd": -1.0}, False),
    ],
)
def test_a_line_about_an_order_keeps_its_rules_or_is_refused(lake, rule, line, keeps_it):
    now = settings.utcnow()
    row = {"event_id": "e", "bottle_id": str(uuid.uuid4()), "wine_id": "w", "order_id": ORDER}
    row |= {"occurred_at": now, "recorded_at": now} | line
    if keeps_it:
        assert lake.append("raw_bottle_events", [row])
    else:
        with pytest.raises(contracts.ContractError, match=rule):
            lake.append("raw_bottle_events", [row])


def life(*steps, **fields):
    """The rows of one bottle in fct_cellar_inventory, from (event, status) pairs."""
    before = [None, *(status for _, status in steps)]
    return [
        {"event_id": f"{n}", "bottle_id": "b", "event_seq": n, "event_type": kind, "wine_id": "w"}
        | {"prior_status": before[n - 1], "status": status, "is_current": n == len(steps)}
        | dict.fromkeys(("storage_temp_c", "storage_temp_basis"))
        | ({} if status in change.NEVER_HERE else {"storage_temp_c": 11.0, "storage_temp_basis": "assumed"})
        | (fields if n == len(steps) else {})
        for n, (kind, status) in enumerate(steps, 1)
    ]


ORDERED, HERE = ("ordered", "on_order"), ("acquired", "in_cellar")


@pytest.mark.parametrize(
    ("rows", "broken"),
    [
        (life(HERE), None),
        (life(ORDERED), None),
        (life(ORDERED, HERE), None),
        (life(ORDERED, ("corrected", "on_order"), HERE, ("moved", "in_cellar")), None),
        (life(ORDERED, ("cancelled", "cancelled")), None),
        (life(ORDERED, ("arrived_broken", "arrived_broken"), ("corrected", "arrived_broken")), None),
        (life(ORDERED, HERE, ("opened", "opened"), ("consumed", "consumed")), None),
        (life(HERE, ("consumed", "consumed"), ("moved", "consumed")), None),
        (life(("moved", "in_cellar")), "first_event_is_ordered_or_acquired"),
        (life(("cancelled", "cancelled")), "first_event_is_ordered_or_acquired an_order_ends_once"),
        (life(HERE, ORDERED), "first_event_is_ordered_or_acquired"),
        (life(ORDERED, ORDERED), "first_event_is_ordered_or_acquired"),
        (life(HERE, HERE), "acquired_first_or_after_ordered"),
        (life(ORDERED, ("cancelled", "cancelled"), HERE), "acquired_first_or_after_ordered"),
        (life(HERE, ("cancelled", "cancelled")), "an_order_ends_once"),
        (life(ORDERED, ("cancelled", "cancelled"), ("arrived_broken", "arrived_broken")), "an_order_ends_once"),
        (life(ORDERED, ("opened", "opened")), "inventory_conservation"),
        (life(ORDERED, ("cancelled", "cancelled"), ("consumed", "consumed")), "inventory_conservation"),
        (life(ORDERED, ("moved", "on_order")), "only_what_arrived_is_moved"),
        (life(ORDERED, storage_unit="walk_in_cellar"), "only_what_arrived_has_a_place"),
        (life(ORDERED, storage_temp_c=11.0), "only_what_arrived_has_a_place"),
        (life(HERE, storage_temp_c=None), "only_what_arrived_has_a_place"),
        (life(HERE, storage_temp_basis=None), "only_what_arrived_has_a_place"),
        (life(ORDERED, storage_temp_basis="assumed"), "only_what_arrived_has_a_place"),
    ],
)  # fmt: skip
def test_the_life_of_a_bottle_keeps_its_rules_or_breaks_the_one_it_should(rows, broken):
    with tables(fct_cellar_inventory=rows) as con:
        assert found(con, "fct_cellar_inventory") == set((broken or "").split())


@pytest.mark.parametrize(
    ("status", "listed", "broken"),
    [
        ("in_cellar", "mart_cellar_current", None),
        ("on_order", "mart_on_order", None),
        ("on_order", "mart_cellar_current", "only_bottles_that_are_here every_bottle_on_order_is_listed"),
        ("in_cellar", "mart_on_order", "every_bottle_is_listed only_bottles_on_order"),
        ("cancelled", None, None),
        ("cancelled", "mart_on_order", "only_bottles_on_order"),
        ("arrived_broken", "mart_cellar_current", "only_bottles_that_are_here"),
        ("consumed", "mart_cellar_current", "only_bottles_that_are_here"),
        ("in_cellar", None, "every_bottle_is_listed"),
        ("on_order", None, "every_bottle_on_order_is_listed"),
    ],
)
def test_a_bottle_is_in_the_cellar_or_on_order_and_never_in_both_tables(status, listed, broken):
    marts = ("mart_cellar_current", "mart_on_order")
    held = {mart: [{"bottle_id": "b"}] if mart == listed else [] for mart in marts}
    with tables(fct_cellar_inventory=life(("x", status)), **held) as con:
        rules = {rule for mart in marts for rule in found(con, mart) if "listed" in rule or "only_" in rule}
    assert rules == set((broken or "").split())


@pytest.mark.parametrize(
    ("place", "queued", "is_kept"),
    [("somewhere", False, True), (None, True, True), (None, False, False)],
)
def test_a_wine_in_the_cellar_has_a_place_or_is_asked_for_one(place, queued, is_kept):
    """That the wine is known isn't enough: dim_wines has those without a place too."""
    asked = [{"wine_id": "w", "kind": "unmatched_appellation"}] if queued else []
    with tables(fct_cellar_inventory=life(HERE), mart_review_queue=asked) as con:
        con.execute("UPDATE dim_wines SET appellation_id = ?", [place])
        assert found(con, "fct_cellar_inventory") == (set() if is_kept else {"wine_has_a_place_or_is_queued"})


def tables(**rows):
    """A database with these rows, and empty tables for what the rules look at beside them."""
    con = duckdb.connect()
    for table in {*rows, "dim_wines", "mart_review_queue", "raw_bottle_photos"}:
        columns = contracts.load(table).columns
        con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        for row in rows.get(table, []):
            con.execute(
                f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                [*row.values()],
            )
    if "fct_cellar_inventory" in rows:
        con.execute("INSERT INTO dim_wines (wine_id, appellation_id) VALUES ('w', 'somewhere')")
    return con


def found(con, table):
    """The ids of the rules that the rows of a table break."""
    return {check.id for check in contracts.checks(table) if con.execute(check.sql).fetchone()[0]}
