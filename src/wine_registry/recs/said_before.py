"""What the person said before, for whoever advises what to buy: the wines they loved and those that let them down, how
wine should taste, their rules for buying, and what comes and goes or stays put.

All of it is read here and nowhere else in recs/. Only their own words count, and what they confirmed.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

import duckdb

from .. import ontology, settings
from ..queries import rows
from ..taste import buying
from .usual import Wish, of_word

GOOD, BAD = ("liked",), ("disliked", "let_down")
_STRENGTHS = ("favourite", "strong", "plain", "slight")  # which of the wines they liked comes first

# A request says what they wanted once, and what they say of a guest's taste or for a dish is not theirs.
_TASTE = """
FROM fct_taste_aspects
WHERE is_own AND meant_for = 'themselves' AND kind <> 'request' AND than IS NULL
ORDER BY said_on DESC, aspect_id
"""
_HABITS = """
FROM fct_buying_habits
WHERE to_confirm IS NULL AND (until IS NULL OR until >= ?) AND habit IN ('comes_and_goes', 'stays')
ORDER BY said_on DESC, habit_id
"""


@dataclass(frozen=True)
class OfAWine:
    """What they said of a wine as a whole."""

    name: str  # as it is on record, or as they called it
    wine_ids: Sequence[str]
    words: str
    said_on: date


@dataclass(frozen=True)
class Habit:
    words: str
    kind: buying.Kind


@dataclass(frozen=True)
class Before:
    liked: Sequence[OfAWine] = ()  # the favourite first
    let_down: Sequence[OfAWine] = ()
    makers: Sequence[OfAWine] = ()  # those they like, whatever the wine
    makers_less: Sequence[OfAWine] = ()  # those they want nothing from
    wishes: Sequence[Wish] = ()  # how wine should taste
    names: Sequence[str] = ()  # of places and grapes that they like, whoever makes the wine
    names_less: Sequence[str] = ()
    looks: Sequence[str] = ()  # colours, sparkling and how sweet: those they like
    looks_less: Sequence[str] = ()
    rules: Sequence[buying.Rule] = ()
    comes_and_goes: Sequence[Habit] = ()
    stays: Sequence[Habit] = ()


def said_before(con: duckdb.DuckDBPyConnection) -> Before:
    said, habits = rows(con, _TASTE), rows(con, _HABITS, [settings.today()])
    of_makers = [a for a in said if a["about_kind"] == "winery"]
    wines, makers = _of_wines(a for a in said if a not in of_makers), _of_wines(of_makers)
    return Before(
        liked=[w for w, feeling in wines if feeling in GOOD],
        let_down=[w for w, feeling in wines if feeling in BAD],
        makers=[w for w, feeling in makers if feeling in GOOD],
        makers_less=[w for w, feeling in makers if feeling in BAD],
        wishes=_wishes(said),
        names=[ontology.name(kind, term) for kind, term in _terms(said, ("place", "grape"), GOOD)],
        names_less=[ontology.name(kind, term) for kind, term in _terms(said, ("place", "grape"), BAD)],
        looks=[look for _, look in _terms(said, ("style",), GOOD)],
        looks_less=[look for _, look in _terms(said, ("style",), BAD)],
        rules=buying.rules(con),
        comes_and_goes=_habits(habits, "comes_and_goes"),
        stays=_habits(habits, "stays"),
    )


def _of_wines(said: Iterable[Mapping[str, Any]]) -> list[tuple[OfAWine, str]]:
    """Of each wine, or of each maker, the last word."""
    last: dict[str, tuple[int, OfAWine, str]] = {}
    for aspect in said:
        name = aspect["term"] or aspect["subject"]
        if aspect["aspect_kind"] == "whole" and name and aspect["feeling"] in (*GOOD, *BAD, "mixed"):
            one = OfAWine(
                name, aspect["wine_ids"], aspect["quote"], date.fromisoformat(str(aspect["said_on"]))
            )
            last.setdefault(name, (_STRENGTHS.index(aspect["strength"]), one, aspect["feeling"]))
    return [(one, feeling) for _, one, feeling in sorted(last.values(), key=lambda w: w[0])]


def _terms(
    said: Iterable[Mapping[str, Any]], kinds: Collection[str], feelings: Collection[str]
) -> list[tuple[str, str]]:
    """Of each term the last word."""
    last: dict[tuple[str, str], str] = {}
    for aspect in said:
        if aspect["aspect_kind"] in kinds:
            last.setdefault((aspect["aspect_kind"], aspect["term"]), aspect["feeling"])
    return [term for term, feeling in last.items() if feeling in feelings]


def _wishes(said: Iterable[Mapping[str, Any]]) -> list[Wish]:
    """How wine should taste: of each word the last time they used it. "Too heavy" asks for a wine that is not heavy, and
    "not crisp enough" for a crisp one."""
    found: dict[str, Wish] = {}
    for aspect in said:
        kind, term = aspect["aspect_kind"], aspect["term"]
        if kind not in ("axis", "word") or aspect["feeling"] not in (*GOOD, *BAD):
            continue
        is_unwanted = (aspect["feeling"] in BAD) != (aspect["amount"] == "a_little")
        if wish := of_word(term, is_unwanted=is_unwanted, of_axis=term if kind == "axis" else None):
            found.setdefault(wish.word, replace(wish, is_a_fault=is_unwanted))
    return list(found.values())


def _habits(held: Iterable[Mapping[str, Any]], habit: str) -> list[Habit]:
    return [
        Habit(h["words"], buying.Kind(h["place"], h["grape"], h["colour"], h["is_sparkling"]))
        for h in held
        if h["habit"] == habit
    ]
