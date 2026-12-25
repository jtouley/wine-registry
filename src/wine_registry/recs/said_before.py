"""What the person said of wine before, for whoever judges one in a shop: the wines they liked and those they didn't, how wine
should taste, places and grapes, and their rules for buying.

Only their own words count, and what they confirmed. A wish for one evening says nothing of their taste, and neither does
what is meant for somebody else or for a dish, or was said of a faulty bottle.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import duckdb

from .. import ontology, settings
from ..queries import rows
from ..taste import buying, vocabulary
from . import clean

_GOOD, _BAD = "liked", "disliked"
_STRENGTHS = ("favourite", "strong", "plain", "slight")  # which of the wines they liked comes first
# The latest first, since the last word on a wine, a place or a taste is the one that counts.
_TASTE = """
SELECT a.*, coalesce(a.subject, w.display_name) AS name, w.colour AS its_colour
FROM fct_taste_aspects AS a
LEFT JOIN dim_wines AS w ON list_contains(a.wine_ids, w.wine_id)
WHERE a.is_own AND a.meant_for = 'themselves' AND a.kind <> 'request' AND a.than IS NULL AND a.corrected_by IS NULL
    AND a.is_faulty IS NOT TRUE
ORDER BY a.said_on DESC NULLS LAST, a.noted_at DESC, a.aspect_id, w.wine_id
"""


@dataclass(frozen=True)
class OfAWine:
    """What they said of a wine as a whole."""

    name: str  # as it is on record, or as they called it
    colour: str | None
    words: str
    said_on: date | None
    wine_ids: tuple[str, ...] = ()  # those on record that it was said of

    @property
    def said(self) -> str:
        return f"You said of {clean(self.name, 80)}{_on(self.said_on)}: “{clean(self.words, 160)}”."


@dataclass(frozen=True)
class Before:
    liked: Sequence[OfAWine] = ()  # the favourite first
    let_down: Sequence[OfAWine] = ()
    makers: Sequence[OfAWine] = ()  # whoever's wine they like as such
    makers_less: Sequence[OfAWine] = ()  # those they want nothing from again
    wishes: Sequence[str] = ()  # how wine should taste, in words that `wishes.read` knows
    wishes_less: Sequence[str] = ()
    names: Sequence[str] = ()  # of places and grapes, whoever makes the wine
    names_less: Sequence[str] = ()
    looks_less: Sequence[str] = ()  # a colour, "sparkling" or how sweet
    rules: Sequence[buying.Rule] = ()
    remarks: Sequence[str] = ()  # what of this they like, as they said it, the latest first

    @property
    def has_likes(self) -> bool:
        return bool(self.liked or self.makers or self.names or self.wishes or self.wishes_less)


def said_before(con: duckdb.DuckDBPyConnection) -> Before:
    said = rows(con, _TASTE)
    whole = [a for a in said if a["aspect_kind"] == "whole" and a["name"]]
    wines = _last_words((a for a in whole if a["about_kind"] != "winery"), "name")
    makers = _last_words((a for a in whole if a["about_kind"] == "winery"), "name")
    wishes, wishes_less = _wishes(said)
    return Before(
        liked=[_of_a_wine(a) for a in sorted(wines, key=_strength) if a["feeling"] == _GOOD],
        let_down=[_of_a_wine(a) for a in wines if a["feeling"] == _BAD],
        makers=[_of_a_wine(a) for a in sorted(makers, key=_strength) if a["feeling"] == _GOOD],
        makers_less=[_of_a_wine(a) for a in makers if a["feeling"] == _BAD],
        wishes=wishes,
        wishes_less=wishes_less,
        names=_names(said, _GOOD),
        names_less=_names(said, _BAD),
        looks_less=_terms(said, "style", _BAD),
        rules=buying.rules(con),
        remarks=list(
            dict.fromkeys(f"“{clean(a['words'], 160)}”{_on(_day(a))}" for a in said if a["feeling"] == _GOOD)
        ),
    )


def _on(day: date | None) -> str:
    return f" on {day:%-d %B %Y}" if day else ""


def _day(aspect: Mapping[str, Any]) -> date | None:
    return date.fromisoformat(str(aspect["said_on"])) if aspect["said_on"] else None


def _of_a_wine(aspect: Mapping[str, Any]) -> OfAWine:
    return OfAWine(
        aspect["name"], aspect["its_colour"], aspect["words"], _day(aspect), tuple(aspect["wine_ids"] or ())
    )


def _strength(aspect: Mapping[str, Any]) -> int:
    return _STRENGTHS.index(aspect["strength"])


def _last_words(said: Iterable[Mapping[str, Any]], of: str) -> list[Mapping[str, Any]]:
    last: dict[str, Mapping[str, Any]] = {}
    for aspect in said:
        last.setdefault(aspect[of], aspect)
    return list(last.values())


def _terms(said: Iterable[Mapping[str, Any]], kind: str, feeling: str) -> list[str]:
    last = _last_words((a for a in said if a["aspect_kind"] == kind and a["term"]), "term")
    return [a["term"] for a in last if a["feeling"] == feeling]


def _names(said: Sequence[Mapping[str, Any]], feeling: str) -> list[str]:
    return [ontology.name(kind, term) for kind in ("place", "grape") for term in _terms(said, kind, feeling)]


def _wishes(said: Iterable[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """The tastes they want and those they don't. "Not crisp enough" asks for a crisp wine, and "I like little oak" for one
    without."""
    wanted: dict[str, bool] = {}
    for aspect in said:
        kind, feeling = aspect["aspect_kind"], aspect["feeling"]
        if (
            kind in ("axis", "word")
            and feeling in (_GOOD, _BAD)
            and (word := _known_word(kind, aspect["term"]))
        ):
            wanted.setdefault(word, (feeling == _GOOD) == (aspect["amount"] != "a_little"))
    return [w for w, is_wanted in wanted.items() if is_wanted], [
        w for w, is_wanted in wanted.items() if not is_wanted
    ]


def _known_word(kind: str, term: str) -> str | None:
    """Their word, or where a wish knows it by another the plainest for what it says most about."""
    tastes = settings.ontology("wine_wishes")["tastes"]
    if any(term in words for ends in tastes.values() for words in ends.values()):
        return term
    axis, effect = max(vocabulary.effects(kind, term).items(), key=lambda e: abs(e[1]), default=("", 0.0))
    words = tastes.get(axis, {}).get("high" if effect > 0 else "low")
    return words[0] if words and effect else None
