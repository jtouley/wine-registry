"""What they said of wine, held against a bottle of theirs. Only their own words that still count; that they own or bought a
wine says nothing of their taste. A wish for one evening says nothing of it either, nor does what is meant for somebody else or
was said of a faulty bottle. A remark that was taken back or replaced is not in fct_taste_aspects at all."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

import duckdb

from .. import ontology, settings
from ..queries import rows
from ..taste import vocabulary
from . import MIDDLE, clean, config
from .colour import colour_name
from .dish import Dish
from .liking import Liking, Places, Wine, names_maker
from .liking import read as read_liking
from .rules import how_met
from .wishes import Limits, words_of

_LIKED, _DISLIKED = "liked", "disliked"
# The latest first, since the last word on a wine, a place or a taste is the one that counts. A reason that a later remark
# corrected (`corrected_by`) still counts in general, and no longer for the wine it was said of.
_TASTE = """
SELECT a.*, coalesce(a.subject, w.display_name) AS name, w.colour AS its_colour
FROM fct_taste_aspects AS a
LEFT JOIN dim_wines AS w ON list_contains(a.wine_ids, w.wine_id)
WHERE a.is_own AND a.meant_for = 'themselves' AND a.kind <> 'request' AND a.is_faulty IS NOT TRUE
ORDER BY a.said_on DESC NULLS LAST, a.noted_at DESC, a.aspect_id, w.wine_id
"""


@dataclass(frozen=True)
class Heard:
    """What their words come to for one bottle."""

    level: int = 0  # 2 this wine, liked; 1 its maker, place or grape; -1 something speaks against it
    likeness: float | None = None  # to what they liked, 0 to 100; None when nothing on record can be compared
    because: str | None = None  # what they liked, in their words
    against: str | None = None  # why it is not offered, in their words
    doubts: Sequence[str] = ()

    @property
    def taste(self) -> float:
        """For the order: what they said of it first, then how near it is to what they liked, in a few steps."""
        near = 50 if self.likeness is None else self.likeness
        return self.level * 100 + round(near / config()["pairing"]["equal_liking"])


class Said:
    """What they ask for this time, `limits` and what they name `now`, goes before what they said of it before: an older
    dislike of a colour, a grape or a place they ask for is then a doubt about the bottle, not a reason to keep it back.
    `is_named`: the bottles are only those they named."""

    def __init__(
        self, con: duckdb.DuckDBPyConnection, places: Places, limits: Limits, now: Liking, is_named: bool
    ) -> None:
        of_any = rows(con, _TASTE)
        said = [
            a for a in of_any if a["than"] is None
        ]  # a comparison says how two differ, not what they like
        self._limits, self._now, self._is_named = limits, now, is_named
        whole = [a for a in said if a["aspect_kind"] == "whole" and a["name"]]
        self._of_wines = [a for a in whole if a["about_kind"] != "winery"]
        self._of_makers = [a for a in whole if a["about_kind"] == "winery"]
        self._complaints = [  # also "softer than the other one"
            a
            for a in of_any
            if a["aspect_kind"] in ("axis", "word", "style")
            and a["feeling"] == _DISLIKED
            and not a["corrected_by"]
        ]
        self._of_names = [
            (named, a)
            for a in _last_words(
                (a for a in said if a["aspect_kind"] in ("grape", "place") and a["term"]), "term"
            )
            for named in read_liking(places, ontology.name(a["aspect_kind"], a["term"]))[0].likes.named
        ]
        self._looks = {
            a["term"]: a
            for a in _last_words((a for a in said if a["aspect_kind"] == "style" and a["term"]), "term")
            if a["feeling"] == _DISLIKED
        }
        wanted, unwanted = _wishes(said)
        self._too_much = read_liking(places, None, ", ".join(unwanted) or None)[0].tastes
        self._tannin = _bothering_tannin(said)
        self._liked = _likings(places, self._of_wines, self._of_makers, self._of_names, wanted, unwanted)

    def of(self, bottle: Mapping[str, Any], wine: Wine) -> Heard:
        fits = [fit.points for liking in self._liked if (fit := liking.fit(wine))]
        is_asked = self._is_named or any(n.holds(wine) for n in self._now.likes.named)
        level, because, against, doubts = self._verdict(bottle, wine, is_asked)
        if look := self._look_against(bottle):
            if is_asked or self._asks_for(bottle):
                doubts, level = [*doubts, _quoted(look)], level if level > 0 else -1
            else:
                against, because, level = _quoted(look), None, 0
        if level == 0 and not against:
            doubts = [*doubts, *self._likely_too_much(bottle, wine)]
            level = -1 if doubts else 0
        return Heard(level, max(fits, default=None), because, against, doubts)

    def _verdict(
        self, bottle: Mapping[str, Any], wine: Wine, is_asked: bool
    ) -> tuple[int, str | None, str | None, list[str]]:
        """By the last word on this wine, else on its maker, else on its grape or place."""
        found: Mapping[str, Any] | None
        found, level = (
            next((a for a in self._of_wines if bottle["wine_id"] in (a["wine_ids"] or ())), None),
            2,
        )
        if found is None:
            found, level = next((a for a in self._of_makers if _is_by(a, bottle)), None), 1
        if found is None:
            found = next((a for named, a in self._of_names if named.holds(wine)), None)
            if found and found["feeling"] == _DISLIKED and is_asked:
                return -1, None, None, [_quoted(found)]
        if found is None:
            return 0, None, None, []
        if found["feeling"] == _LIKED:
            # Liked, and still with something against this very wine: "good, but softer than the other".
            since = _when(found) if level == 2 else ("", "")  # a later word on this wine goes before
            but = next(
                (
                    a
                    for a in self._complaints
                    if bottle["wine_id"] in (a["wine_ids"] or ()) and _when(a) >= since
                ),
                None,
            )
            return (-1, None, None, [_quoted(but)]) if but else (level, _quoted(found), None, [])
        if found["feeling"] == _DISLIKED:
            return 0, None, _quoted(found), []
        return -1, None, None, [_quoted(found)]

    def _look_against(self, bottle: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """A colour, bubbles or a sweetness they said they don't care for."""
        looks = _looks_of(bottle)
        return next((a for look, a in self._looks.items() if look in looks), None)

    def _asks_for(self, bottle: Mapping[str, Any]) -> bool:
        """Whether the colour, bubbles or sweetness they said that of is what they ask for now."""
        limits = self._limits
        asked = {limits.colour, *limits.colours, limits.sweetness, "sparkling" if limits.sparkling else None}
        return any(look in asked for look in _looks_of(bottle) if look in self._looks)

    def _likely_too_much(self, bottle: Mapping[str, Any], wine: Wine) -> list[str]:
        least = config()["pairing"]["reason_from"]
        again = [
            config()["explain"]["words"][t.axis]["high" if t.end == "low" else "low"]
            for t in self._too_much
            if how_met(t, wine.axes) <= -least
        ]  # in a sweet wine it is something else
        if not again or bottle["sweetness"] == "sweet":
            return []
        colour = colour_name(bottle["colour"]) if bottle["colour"] else "wine"
        return [f"A {colour} of its kind likely has {' and '.join(again)}, which you said you liked less."]

    def grips(self, axes: Mapping[str, Any], dishes: Sequence[Dish]) -> str | None:
        """A very tannic wine with fatty red meat, for somebody whom tannin has bothered. Fat softens it and doesn't take
        it away. The real rule is step 3 of issue #164 (steps.py)."""
        limits = config()["pairing"]
        tannin = axes.get("tannin")
        # A complaint of this very wine counts no more once they have liked it since.
        said = next((a for a in self._tannin if not self._is_outdone(a, wine_id=axes.get("wine_id"))), None)
        if not said or tannin is None or tannin < limits["tannic_from"]:
            return None
        if not any(
            d.categories["protein"] in ("red_meat", "game")
            and (d.attributes["fat"] or MIDDLE) >= limits["fatty_from"]
            for d in dishes
        ):
            return None
        return f"Very tannic, even with the fat. {_quoted(said)}"

    def _is_outdone(self, aspect: Mapping[str, Any], wine_id: str | None) -> bool:
        if wine_id not in (aspect["wine_ids"] or ()):
            return False
        last = next((a for a in self._of_wines if wine_id in (a["wine_ids"] or ())), None)
        return last is not None and last["feeling"] == _LIKED and _when(last) > _when(aspect)


def _last_words(said: Iterable[Mapping[str, Any]], of: str) -> list[Mapping[str, Any]]:
    last: dict[str, Mapping[str, Any]] = {}
    for aspect in said:
        last.setdefault(aspect[of], aspect)
    return list(last.values())


def _quoted(aspect: Mapping[str, Any]) -> str:
    # Of a wine or a maker, whose it was said of; a grape or a place may have been named in passing.
    of = f" of {clean(aspect['name'], 80)}" if aspect["aspect_kind"] == "whole" and aspect["name"] else ""
    day = f" on {date.fromisoformat(str(aspect['said_on'])):%-d %B %Y}" if aspect["said_on"] else ""
    return f"You said{of}{day}: “{clean(aspect['quote'], 160)}”."


def _is_by(aspect: Mapping[str, Any], bottle: Mapping[str, Any]) -> bool:
    return bool(bottle["producer"]) and names_maker(words_of(aspect["name"]), bottle["producer"])


def _looks_of(bottle: Mapping[str, Any]) -> set[str | None]:
    return {bottle["colour"], "sparkling" if bottle["is_sparkling"] else None, bottle["sweetness"]}


def _when(aspect: Mapping[str, Any]) -> tuple[str, str]:
    return str(aspect["said_on"] or ""), str(aspect["noted_at"] or "")


def _subject(aspect: Mapping[str, Any]) -> tuple[str, ...]:
    """What it was said of: these wines, this name, or wine in general."""
    return tuple(aspect["wine_ids"] or ()) or (str(aspect["subject"] or ""),)


def _side_on_tannin(aspect: Mapping[str, Any]) -> bool | None:
    """True: too much tannin, or a liking for little of it. False: the opposite. None: takes no side."""
    if aspect["aspect_kind"] not in ("axis", "word"):
        return None
    more = vocabulary.effects(aspect["aspect_kind"], aspect["term"]).get("tannin", 0)
    if aspect["amount"] == "a_little":
        more = -more
    if not more or aspect["feeling"] not in (_LIKED, _DISLIKED, "mixed"):
        return None
    if aspect["feeling"] == "mixed":
        return True if more > 0 else None
    return (more > 0) == (aspect["feeling"] == _DISLIKED)


def _bothering_tannin(said: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """What they said against tannin and have not since said the opposite of, about the same thing. The latest first."""
    sides = [(a, side) for a in said if (side := _side_on_tannin(a)) is not None]
    last: dict[tuple[str, ...], bool] = {}
    for a, side in sides:
        last.setdefault(_subject(a), side)
    return [a for a, side in sides if side and last[_subject(a)]]


def _wishes(said: Iterable[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """The tastes they want and those they don't, in words that wishes.read knows. "I like little oak" asks for none. Of
    two remarks of one thing that pull one quality opposite ways, the later counts."""
    wanted: dict[str, bool] = {}
    ends: dict[tuple[tuple[str, ...], str], bool] = {}  # is the high end of the quality wanted
    for a in said:
        if a["aspect_kind"] not in ("axis", "word") or a["feeling"] not in (_LIKED, _DISLIKED):
            continue
        if word := _known_word(a["aspect_kind"], a["term"]):
            is_wanted = (a["feeling"] == _LIKED) == (a["amount"] != "a_little")
            axis, is_high = _end_of(word)
            if ends.setdefault((_subject(a), axis), is_high == is_wanted) == (is_high == is_wanted):
                wanted.setdefault(word, is_wanted)
    return [w for w, is_wanted in wanted.items() if is_wanted], [
        w for w, is_wanted in wanted.items() if not is_wanted
    ]


def _end_of(word: str) -> tuple[str, bool]:
    """The quality a wish's word is about, and whether it asks for much of it."""
    return next(
        (axis, end == "high")
        for axis, ends in settings.ontology("wine_wishes")["tastes"].items()
        for end, words in ends.items()
        if word in words
    )


def _known_word(kind: str, term: str) -> str | None:
    """Their word, or else the plainest one a wish has for what theirs says most about."""
    tastes = settings.ontology("wine_wishes")["tastes"]
    if any(term in words for ends in tastes.values() for words in ends.values()):
        return term
    axis, effect = max(vocabulary.effects(kind, term).items(), key=lambda e: abs(e[1]), default=("", 0.0))
    words = tastes.get(axis, {}).get("high" if effect > 0 else "low")
    return words[0] if words and effect else None


def _likings(
    places: Places,
    of_wines: Sequence[Mapping[str, Any]],
    of_makers: Sequence[Mapping[str, Any]],
    of_names: Sequence[tuple[Any, Mapping[str, Any]]],
    wanted: Sequence[str],
    unwanted: Sequence[str],
) -> list[Liking]:
    """What a bottle is compared with: each wine, maker, place and grape they liked, by itself, with the tastes they want."""
    wines = _last_words([*of_wines, *of_makers], "name")
    liked = [(a["name"], a["its_colour"]) for a in wines if a["feeling"] == _LIKED]
    liked += [(named.name, None) for named, a in of_names if a["feeling"] == _LIKED]
    less = ", ".join(unwanted)
    found = [
        read_liking(places, ", ".join([name, *wanted]), less, colour)[0]
        for name, colour in liked[: config()["liking"]["most_said_before"]] or [("", None)]
    ]
    return [replace(liking, known="you have liked") for liking in found]
