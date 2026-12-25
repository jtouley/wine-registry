"""Which of their bottles somebody means who names the wine, and not the bottle: "the Chablis on Friday was corked".

A bottle that is gone is in no answer about the cellar, so in a new conversation nobody has its id. Nothing is guessed here:
what they leave open is asked.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from .. import asked, ontology, settings
from ..lake import Lake
from . import wines
from .change import FAULTY, HERE, NEVER_HERE, NOTES, bottles

Bottle = Mapping[str, Any]


@dataclass(frozen=True)
class Meant:
    """The bottles that they can mean, the last one first, each with how many more are just like it. `is_sure` when it is
    one, and it was opened on the day that they said."""

    bottles: list[tuple[Bottle, int]]
    is_sure: bool


def by_words(lake: Lake, words: str, known: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The bottles of the wines that these words name, those that are gone too, each with what it goes by. `known` has the
    wines as the tables have them, with their place and colour; of any other only the label counts."""
    rules = settings.config("search")
    no_name = {*rules["passed_over"], *rules["passed_over_in_talk"]}
    said = " ".join(word for word in asked.words_of(words) if word not in no_name)
    on_record = wines.on_record(lake)
    named = {}
    for wine_id, wine in on_record.items():
        goes_by = _as_on_the_label(wine) | dict(known.get(wine_id, {}))
        if said and asked.is_called(goes_by, said):
            named[wine_id] = goes_by["display_name"]
    return [b | {"wine": named[b["wine_id"]]} for b in bottles(lake).values() if b["wine_id"] in named]


def _as_on_the_label(wine: Mapping[str, Any]) -> dict[str, Any]:
    grapes = [ontology.grape_id(grape) or grape.lower() for grape in wine.get("grapes") or []]
    label = {"display_name": wines.name(wine), "appellation": wine.get("appellation_label"), "grapes": grapes}
    nowhere = dict.fromkeys(("hierarchy", "country", "region", "usual_grapes"))
    return label | nowhere | {k: wine.get(k) for k in ("colour", "is_sparkling")}


def among(fitting: Iterable[Bottle], status: str, day: date | None, lake: Lake) -> Meant:
    """The ones they can mean by what became of it, `status`, and the day they said.

    One of that very day goes before all others. A fault is found in a bottle that was opened: a closed one is meant only
    when no other fits, or, with a day on which none was opened, along with those, and then it is asked. What was drunk is
    not opened or given away once more.
    """
    there = [bottle for bottle in fitting if bottle["status"] not in NEVER_HERE]
    begun = [bottle for bottle in there if bottle["status"] != "in_cellar"]
    closed = [bottle for bottle in there if bottle["status"] == "in_cellar"]
    if of_that_day := [bottle for bottle in begun if day in _days(bottle)]:
        can_be = of_that_day
    elif status in FAULTY:
        can_be = begun + closed if day else begun or closed
    elif status == "consumed":
        can_be = [b for b in begun if not (day and _ended_on_another_day(b, day))] + closed or begun
    else:
        can_be = [b for b in there if b["status"] in HERE] or begun
    alike = _alike(sorted(can_be, key=_since, reverse=True), _with_a_note(lake))
    return Meant(alike, len(alike) == 1 and not (day and _ended_on_another_day(alike[0][0], day)))


def _days(bottle: Bottle) -> set[date]:
    return {settings.day_of(at) for at in (bottle["opened_at"], bottle["status_since"]) if at}


def _since(bottle: Bottle) -> str:
    """Since when it is open or gone. Of a closed one the day says when it was bought."""
    return "" if bottle["status"] == "in_cellar" else bottle["status_since"] or ""


def _ended_on_another_day(bottle: Bottle, day: date) -> bool:
    return bottle["status"] not in HERE and bool(_days(bottle)) and day not in _days(bottle)


def _alike(found: Sequence[Bottle], noted: set[str]) -> list[tuple[Bottle, int]]:
    """Of bottles that nothing tells apart any one is right."""
    groups: dict[tuple[Any, ...], list[Bottle]] = {}
    for bottle in found:
        place = (bottle["storage_unit"], bottle["rack_slot"]) if bottle["status"] in HERE else None
        own = bottle["bottle_id"] if bottle["bottle_id"] in noted else None
        about = bottle["wine_id"], bottle["status"], place, _since(bottle), own
        groups.setdefault(about, []).append(bottle)
    return [(same[0], len(same) - 1) for same in groups.values()]


def _with_a_note(lake: Lake) -> set[str]:
    return {note["bottle_id"] for note in wines.latest(lake, NOTES).values() if not note["taken_back"]}
