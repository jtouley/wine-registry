"""Which bottle at home to open: with a meal, for what they feel like, or for both.

pairing.py judges the bottles and steps.py orders them. Here stands what a person needs of that: at most a few, with one reason
each, where each lies, how to serve it, and what speaks against it. No model is called.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import duckdb

from .. import settings
from . import POOR, config, fit_of, quoted, steps
from .advice import which_dish
from .cellar import Choice, words_in_names
from .dish import Reading
from .dish import read as read_dish
from .liking import Liking, Places
from .liking import read as read_liking
from .pairing import as_wine, chosen, judge_bottles, one_per_wine
from .rules import how_met, tells_nothing
from .said import Said
from .wishes import Limits, Taste, both, checked, split_price, to_ask_first

WHAT_IS_THERE = "What is there to eat, or how should the wine be: something crisp, light, full-bodied, sweet?"


@dataclass(frozen=True)
class _Question:
    reading: Reading
    now: Liking  # what they feel like
    limits: Limits
    tastes: tuple[Taste, ...]
    remarks: list[str]
    words: frozenset[str]  # every taste word of the question, also one whose quality a later word names again


def to_open(
    con: duckdb.DuckDBPyConnection,
    *,
    dishes: Sequence[str] = (),
    feel_like: str | None = None,
    asked: Limits | None = None,
) -> dict[str, Any]:
    """The best few bottles for `dishes` and for how they want the wine to be. Raises ValueError for a colour or a sweetness
    that dim_wines doesn't have."""
    dishes = [d for d in dishes if d.strip()]
    feel_like, given = (feel_like or "").strip(), checked(asked or Limits())
    if not (dishes or feel_like or given != Limits()):
        return {"question": WHAT_IS_THERE}
    places = Places(con)
    question = _read(con, places, dishes, feel_like, given)
    reading = question.reading
    unclear = (*reading.wishes.unclear, *question.now.unclear)
    if first := to_ask_first(unclear, given):
        return {"question": " ".join(first)}
    choice = chosen(con, question.limits, reading)
    if dishes and not reading.dishes:
        return {"question": which_dish(reading, reading.understood, choice.unknown)}
    if not (reading.dishes or question.tastes or question.now.likes.named or question.limits != Limits()):
        return {"question": WHAT_IS_THERE}
    return _answer(con, places, choice, question)


def _read(
    con: duckdb.DuckDBPyConnection, places: Places, dishes: Sequence[str], feel_like: str, given: Limits
) -> _Question:
    """The words of the question. A limit that was given besides them wins over the same one in the words."""
    rest, price, remarks = split_price(", ".join(dishes))
    reading = read_dish(rest, words_in_names(con))
    if any(tells_nothing(d) for d in reading.dishes):
        reading = replace(reading, dishes=())
    now, left_open = read_liking(places, feel_like)
    said = both(reading.wishes.limits, now.limits)
    limits = both(given, replace(said, max_price_usd=said.max_price_usd if price is None else price))
    tastes = {t.axis: t for t in (*reading.wishes.tastes, *now.tastes)}
    remarks += [r for r in left_open if not r.endswith("?")]
    words = frozenset(t.said for t in (*reading.wishes.tastes, *now.likes.wishes.tastes))
    return _Question(reading, now, limits, tuple(tastes.values()), remarks, words)


def _answer(
    con: duckdb.DuckDBPyConnection, places: Places, choice: Choice, question: _Question
) -> dict[str, Any]:
    dishes, now = question.reading.dishes, question.now
    judged, unjudged = judge_bottles(con, choice, dishes, question.tastes, now, places)
    said = Said(con, places, question.limits, now, choice.named)
    for bottle in judged:
        heard = said.of(bottle["_facts"], as_wine(bottle["_facts"], places))
        # What they name this time goes before what they said before.
        asked_for = (
            fit.points if now.likes.named and (fit := now.fit(as_wine(bottle["_facts"], places))) else 0
        )
        bottle |= {"_heard": heard, "_taste": round(asked_for / 10) * 1000 + heard.taste}
        bottle["_grips"] = said.grips(bottle["_facts"], dishes)
        bottle["_how_well"] = bottle["fit"] or (fit_of(bottle["_points"]) if question.tastes else None)
    ranked = one_per_wine(judged)
    most = config()["pairing"]["bottles_named"]
    sound = [b for b in ranked if not b["_is_over"] and not b["_heard"].against]
    sound.sort(key=_asked_order(choice, question))
    shown = [b for b in sound if b["_how_well"] != POOR][:most]
    least = min((steps.suits_the_food(b) for b in shown), default=0)
    left_out = [
        b
        for b in ranked
        if b["_heard"].against and b["_how_well"] != POOR and steps.suits_the_food(b) >= least
    ]
    # One that might be over is named only where it would suit better than any of those.
    best = max((steps.suits_the_food(b) for b in shown), default=0)
    over = [
        b
        for b in ranked
        if b["_is_over"]
        and not b["_heard"].against
        and b["_how_well"] != POOR
        and (not shown or steps.suits_the_food(b) > best)
    ]
    said_elsewhere = bool(left_out or over or unjudged or choice.too_long)
    answer = {
        "wines": [_entry(b) for b in shown],
        "nothing_suits": None if shown else _none(choice, sound, ranked, said_elsewhere),
        "comes_nearest": [] if shown else [_entry(b) for b in sound[:1]],
        "left_out_by_their_words": [
            f"{quoted(b['display_name'])}: {b['_heard'].against}" for b in left_out[:most]
        ],
        "may_be_over": [_entry(b) for b in over[:most]],
        "not_judged": [f"{quoted(b['display_name'])}: {b['reason']}" for b in unjudged[:most]],
        "open_too_long": choice.too_long,
        "kept_to": choice.limits,
        "remarks": [*question.remarks, *choice.remarks],
    }
    return {k: v for k, v in answer.items() if v not in (None, [])}


def _is_as_asked(bottle: Mapping[str, Any], tastes: Sequence[Taste]) -> bool:
    """Whether it is all that was asked, and not only somewhat."""
    return all(how_met(taste, bottle["_facts"]) >= 1 for taste in tastes)


def _asked_order(choice: Choice, question: _Question) -> Callable[[Mapping[str, Any]], tuple[float, ...]]:
    """A grape on record goes before one that is only likely; with a dish, what suits it better goes first; then what is all
    that they ask for now; then, when the word they ask with is one said of other wines and they name no colour or wine,
    what is no red."""
    limits = question.limits
    is_named = limits.colour or limits.colours or choice.named or question.now.likes.named
    is_of_whites = not is_named and not question.words.isdisjoint(
        settings.ontology("wine_wishes")["said_of_whites"]
    )
    by_food = bool(question.reading.dishes)

    def order(bottle: Mapping[str, Any]) -> tuple[float, ...]:
        facts = bottle["_facts"]
        return (
            "guess" in facts,
            -steps.suits_the_food(bottle) * by_food,
            not _is_as_asked(bottle, question.tastes),
            is_of_whites and facts["colour"] == "red" and not facts["is_sparkling"],
        )

    return order


def _none(choice: Choice, sound: Sequence[Any], ranked: Sequence[Any], said_elsewhere: bool) -> str | None:
    """Why no wine is named. None where another key of the answer says why."""
    if sound:
        return "No bottle here really suits this."
    if said_elsewhere:
        return None
    if ranked:
        return "No bottle here really suits this."
    return "No bottle here is what they asked for." if choice.limits else "There is no bottle here to name."


def _entry(bottle: Mapping[str, Any]) -> dict[str, Any]:
    heard, facts = bottle["_heard"], bottle["_facts"]
    why = heard.because or next(iter(bottle["_reasons"] or bottle["reasons"]), None)
    but = [
        *([facts["guess"]] if "guess" in facts else []),
        *([heard.against] if heard.against else _beside_the_warning(heard.doubts, bottle["_grips"])),
        *([bottle["_grips"]] if bottle["_grips"] else []),
        *_goes_anyway(bottle),
        *bottle["warnings"],
        *bottle["cautions"][:1],
        *bottle["_not_known"],
    ]
    entry = {
        "wine": bottle["display_name"],
        "bottle_id": bottle["bottle_id"],
        "how_well": bottle["_how_well"],
        "why": why,
        "but": list(dict.fromkeys(but)),
        "bottles_here": bottle["bottles"] if bottle["bottles"] > 1 else None,
        "kept_in": facts["storage_name"] or bottle["storage_unit"],
        "rack_slot": bottle["rack_slot"],
        "serve": bottle["serve"],
        "decant_minutes": bottle["decant_minutes"] or None,
        "before_the_meal": bottle["lead_time"]["text"],
        "facts_from_the_web": bottle.get("facts_from_the_web"),
    }
    return {k: v for k, v in entry.items() if v not in (None, [], "")}


def _beside_the_warning(doubts: Sequence[str], grips: str | None) -> list[str]:
    """The warning says it of tannin already."""
    return [d for d in doubts if not (grips and (d in grips or (d.startswith("A ") and "tannin" in d)))]


def _goes_anyway(bottle: Mapping[str, Any]) -> list[str]:
    """A wine that should go soon and isn't their style."""
    if bottle["drink_status"] != "DRINK_SOON" and bottle["status"] != "opened":
        return []
    heard = bottle["_heard"]
    if heard.level > 0 or not heard.is_off_style:
        return []
    return ["It should go soon, but by what you have said it is not your usual style."]
