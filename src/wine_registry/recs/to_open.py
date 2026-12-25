"""Which bottle at home to open: with a meal, for what they feel like, or for both.

The judging is that of pairing.py. Here stands what a person needs of it: a few bottles with one reason each, what they
said before of these wines, and what is not known.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

import duckdb

from . import AXES, GOOD, MIDDLE, POOR, VERY_GOOD, clean, config, explain, fit_of, quoted, reminders
from .cellar import those_called, words_in_names
from .liking import Places
from .pairing import Judged, Question, judge, read_question
from .said_before import Before
from .theirs import Theirs
from .wishes import Limits, checked, words_of

WHAT_IS_THERE = "What is there to eat, or what do you feel like: something crisp, light, full-bodied, sweet?"
_IN_WORDS_OF_WINE = (
    "Say how the wine should taste: crisp, light, full-bodied, smooth, fruity, sweet, sparkling."
)


def to_open(
    con: duckdb.DuckDBPyConnection,
    *,
    dishes: Sequence[str] = (),
    feel_like: str | None = None,
    asked_about: str | None = None,
    asked: Limits | None = None,
    not_the_dearest: bool = False,
    before: Before | None = None,
) -> dict[str, Any]:
    """The best few bottles for `dishes`, one entry for each, and for how they want the wine to be. `asked_about` is a wine of
    theirs that they name: it is judged as well. What they said `before` of a wine decides whether it is named at all, and
    puts one of two that suit about equally first. Raises ValueError for a colour or a sweetness that dim_wines doesn't have."""
    dishes = [d for d in dishes if d.strip()]
    feel_like, given = (feel_like or "").strip(), checked(asked or Limits())
    if not (dishes or feel_like or not_the_dearest or given != Limits()):
        return {"question": WHAT_IS_THERE}
    places = Places(con)
    question = read_question(dishes, given, words_in_names(con), places, feel_like=feel_like or None)
    theirs = Theirs(places, before or Before(), question.liking, question.tastes, question.limits)

    def judged(question: Question) -> Judged:
        return judge(con, question, places, theirs, not_the_dearest=not_the_dearest)

    found = judged(question)
    lost = _not_understood(found, feel_like)
    if found.ask:
        return {"question": found.ask if dishes else _IN_WORDS_OF_WINE} | _unless_empty(remarks=lost)
    named = _named(con, found, asked_about)
    answer = _answer(con, found, [b["bottle_id"] for b in named if "bottle_id" in b])
    if len(found.question.reading.dishes) > 1 and not _is_good_for_all([*named, *answer.get("open", [])]):
        answer |= _one_for_each(judged, found.question)
    return _unless_empty(
        about_the_one_they_named=named,
        **answer,
        kept_to=found.choice.limits,
        remarks=[*lost, *question.remarks, *found.choice.remarks],
    )


def _answer(con: duckdb.DuckDBPyConnection, found: Judged, but: Collection[str]) -> dict[str, Any]:
    """The few to name beside the one they asked about."""
    most = config()["pairing"]["bottles_named"] - min(len(but), 1)
    others = [b for b in found.sound if b["bottle_id"] not in but]
    welcome = [b for b in others if not b["_said"].against]
    shown = [b for b in welcome if _fit(b, found.question) != POOR][:most]
    nearest = [] if shown or but else welcome[:1]
    least = shown[-1]["_order"] if len(shown) == most else 0.0

    def is_as_good(bottle: Mapping[str, Any]) -> bool:
        return bottle["_order"] >= least and _fit(bottle, found.question) != POOR

    unwanted = [b for b in others if b["_said"].against and is_as_good(b)]
    over = [b for b in found.over if b["bottle_id"] not in but and not b["_said"].against and is_as_good(b)]
    return {
        "already_open": [_entry(b, found.question) for b in shown if b["status"] == "opened"],
        "open": [_entry(b, found.question) for b in shown if b["status"] != "opened"],
        "nothing_suits": None if shown or but else _nothing_suits(found),
        "comes_nearest": [_entry(b, found.question) for b in nearest],
        "left_out_by_their_words": [
            f"{quoted(b['display_name'])}: {b['_said'].against}" for b in unwanted[:most]
        ],
        "may_be_over": [_entry(b, found.question) for b in over[:most]],
        "not_judged": [f"{quoted(b['display_name'])}: {b['reason']}" for b in found.not_judged[:most]],
        "year_to_look_for": [r["text"] for r in reminders.for_picks(con, [*shown, *nearest])],
    }


def _nothing_suits(found: Judged) -> str:
    if not found.ranked and found.not_judged:
        return "Too little is on record of these bottles to say what suits."
    if not found.ranked:
        return "No bottle here is what they asked for." if found.choice.limits else "There is no bottle here."
    what = "really suits this" if found.question.reading.dishes else "is what they feel like"
    return f"Nothing here {what}. Say so, and don't sell what comes nearest as a match."


def _is_good_for_all(named: Iterable[Mapping[str, Any]]) -> bool:
    return any(b.get("how_well") in (GOOD, VERY_GOOD) for b in named)


def _one_for_each(judged: Callable[[Question], Judged], question: Question) -> dict[str, Any]:
    """The best bottle for each of the dishes, where one does well with it."""
    found = []
    for dish in question.reading.dishes:
        alone = replace(question, reading=replace(question.reading, dishes=(dish,)))
        best = next((b for b in judged(alone).sound if not b["_said"].against), None)
        if best and best["fit"] != POOR:
            found.append({"for": dish.name} | _entry(best, alone))
    if len(found) < 2:
        return {}
    said = "No bottle here goes well with all of it. Better one for each:"
    return {"nothing_suits": said, "one_for_each": found, "open": [], "comes_nearest": []}


def _entry(bottle: Mapping[str, Any], question: Question) -> dict[str, Any]:
    said, wine = bottle["_said"], bottle["_bottle"]
    doubts = [said.against] if said.against else list(said.doubts)
    return {"wine": bottle["display_name"], "bottle_id": bottle["bottle_id"]} | _unless_empty(
        how_well=_fit(bottle, question),
        why=bottle["_why"][:2],
        typically=_typically(wine),
        they_said=said.of_it,
        but=[*doubts, *bottle["warnings"], *bottle["cautions"][:1], *bottle["_not_known"]],
        bottles_here=bottle["bottles"] if bottle["bottles"] > 1 else None,
        kept_in=wine["storage_name"] or bottle["storage_unit"],
        rack_slot=bottle["rack_slot"],
        serve=bottle["serve"],
        decant_minutes=bottle["decant_minutes"] or None,
        before_the_meal=bottle["lead_time"]["text"],
        facts_from_the_web=bottle.get("facts_from_the_web"),
    )


def _typically(wine: Mapping[str, Any]) -> list[str]:
    """What sets it apart from others. That a white has no tannin tells nobody anything."""
    expected = ("oak_level",) if wine["colour"] == "red" else ("oak_level", "tannin")
    telling = {a: v for a in AXES if (v := wine[a]) is not None and (v > MIDDLE or a not in expected)}
    sweet = [] if wine["sweetness"] in (None, "dry") else [wine["sweetness"].replace("_", "-")]
    return [*sweet, *explain(telling, telling)[0]]


def _fit(bottle: Mapping[str, Any], question: Question) -> str | None:
    """Without a dish and without a taste there is nothing that it could suit."""
    return bottle["fit"] or (fit_of(bottle["_points"]) if question.tastes else None)


def _named(con: duckdb.DuckDBPyConnection, found: Judged, name: str | None) -> list[dict[str, Any]]:
    """The wine they ask about, whatever speaks against it."""
    if not name:
        return []
    theirs = {b["wine_id"]: b for b in those_called(con, name)}
    if not theirs:
        return [{"wine": clean(name, 80), "but": ["There is none in the cellar."]}]
    judged = {b["wine_id"]: b for b in found.ranked}
    return [
        _entry(judged[wine_id], found.question)
        if wine_id in judged
        else {"wine": clean(bottle["display_name"]), "but": [_why_not(found, wine_id)]}
        for wine_id, bottle in list(theirs.items())[: config()["pairing"]["bottles_named"]]
    ]


def _why_not(found: Judged, wine_id: str) -> str:
    reason = next((b["reason"] for b in found.not_judged if b["wine_id"] == wine_id), None)
    return reason or " ".join(["It is not what they asked for.", *found.choice.limits])


def _not_understood(found: Judged, feel_like: str) -> list[str]:
    """Words for a wine that no taste, place, grape or maker of theirs has."""
    words = found.question.liking.likes.words if feel_like else ()
    makers = {w for b in found.ranked for w in words_of(b["_bottle"]["producer"] or "")}
    lost = [*([] if found.ask else found.choice.unknown), *sorted(set(words) - makers)]
    return [f"Not understood: {', '.join(quoted(w, 40) for w in lost)}."] if lost else []


def _unless_empty(**parts: Any) -> dict[str, Any]:
    return {k: v for k, v in parts.items() if v not in (None, [], "")}
