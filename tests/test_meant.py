"""Which bottle somebody means who names the wine and the day. Every wine is invented."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from wine_registry.ingest import cellar, meant, orders
from wine_registry.lake import Lake

HILL = {"producer": "Weingut Beispiel", "cuvee": "Steiler Hang", "vintage": 2018, "grapes": ["Riesling"]}
SUNDAY, MONDAY = date(2026, 5, 3), date(2026, 5, 4)


def bottle(lake: Lake, status: str | None = None, day: date | None = None, **said: Any) -> str:
    """A bottle of the one wine: closed, or what became of it on that day."""
    tasted = {"notes": said.pop("notes")} if "notes" in said else {}
    bottle_id = str(cellar.add_bottle(lake, **HILL | said)["bottle_id"])
    if status:
        cellar.log_tasting(lake, bottle_id, status, occurred_at=day, **tasted)
    return bottle_id


def they_mean(
    lake: Lake, status: str, day: date | None = None, words: str = "Riesling"
) -> tuple[list[str], bool]:
    found = meant.among(meant.by_words(lake, words, {}), status, day, lake)
    return [one["bottle_id"] for one, _ in found.bottles], found.is_sure


@pytest.mark.parametrize(
    "words", ["the Riesling", "Beispiel", "steiler hang 2018", "that one from Weingut Beispiel we had"]
)
def test_the_words_of_the_label_name_it_before_any_table_does(lake: Lake, words: str):
    here = bottle(lake)
    bottle(lake, producer="Bodega Ejemplo", cuvee=None, vintage=2015, grapes=None)
    assert they_mean(lake, "corked", words=words) == ([here], True)


@pytest.mark.parametrize("words", ["", " ", "the", "Barolo", "Weingut Muster", "Riesling 2017"])
def test_other_words_name_nothing(lake: Lake, words: str):
    bottle(lake)
    assert they_mean(lake, "corked", words=words) == ([], False)


def test_a_fault_is_of_the_one_that_was_opened_and_never_of_a_closed_one_unasked(lake: Lake):
    closed = bottle(lake)
    assert they_mean(lake, "corked") == ([closed], True), "none was opened"
    drunk = bottle(lake, "consumed", SUNDAY)
    assert they_mean(lake, "corked") == ([drunk], True)
    assert they_mean(lake, "flawed_other", SUNDAY) == ([drunk], True)
    assert they_mean(lake, "corked", MONDAY) == ([drunk, closed], False), "the day of neither"


@pytest.mark.parametrize("gone", ["consumed", "gifted", "corked"])
def test_the_only_one_is_asked_about_when_the_day_is_another(lake: Lake, gone: str):
    drunk = bottle(lake, gone, SUNDAY)
    assert they_mean(lake, "corked", MONDAY) == ([drunk], False)
    assert they_mean(lake, "consumed", MONDAY) == ([drunk], False)


def test_one_that_nobody_said_the_day_of_may_be_of_any_day(lake: Lake):
    drunk = bottle(lake, "consumed")
    assert they_mean(lake, "corked", MONDAY) == ([drunk], True)
    bottle(lake, "consumed", SUNDAY)
    assert they_mean(lake, "corked", MONDAY)[1] is False


def test_what_they_drank_can_be_told_again_or_be_one_more(lake: Lake):
    drunk, closed = bottle(lake, "consumed", SUNDAY), bottle(lake)
    assert they_mean(lake, "consumed") == ([drunk, closed], False)
    assert they_mean(lake, "consumed", SUNDAY) == ([drunk], True)
    assert they_mean(lake, "consumed", MONDAY) == ([closed], True)
    assert they_mean(lake, "opened") == they_mean(lake, "gifted") == ([closed], True)
    opened = bottle(lake, "opened", SUNDAY)
    assert they_mean(lake, "consumed", MONDAY) == ([opened, closed], False)


def test_bottles_that_nothing_tells_apart_are_one_to_choose(lake: Lake):
    here = [bottle(lake, storage_unit="basement_fridge_1") for _ in range(3)]
    found = meant.among(meant.by_words(lake, "Riesling", {}), "corked", None, lake)
    assert found.is_sure and found.bottles[0][0]["bottle_id"] in here and found.bottles[0][1] == 2
    bottle(lake, storage_unit="basement_fridge_2")
    assert they_mean(lake, "corked")[1] is False
    first, _ = bottle(lake, "consumed", SUNDAY), bottle(lake, "consumed", SUNDAY)
    assert they_mean(lake, "corked")[1] is True
    cellar.log_tasting(lake, first, "consumed", notes="Lovely.")
    assert len(they_mean(lake, "corked")[0]) == 2, "what was said of one tells them apart"


def test_what_never_came_is_no_bottle(lake: Lake):
    orders.add_order(lake, [HILL | {"bottles": 2}], ordered_on="2026-05-01")
    assert they_mean(lake, "corked") == ([], False) and len(meant.by_words(lake, "Riesling", {})) == 2
