"""What to open, in sentences: the words of an answer about the bottles of the cellar."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import GOOD, POOR, VERY_GOOD, clean, fit_of, quoted
from .cellar import Choice
from .dish import Dish, Reading


def as_read(reading: Reading) -> list[str]:
    """Slips of the pen come first, so that a wrong guess shows."""
    return [f"I took {quoted(w, 40)} for {meant}." for w, meant in reading.respelled.items()]


def which_dish(reading: Reading, named: Sequence[str], unknown: Sequence[str]) -> str:
    return " ".join([*as_read(reading), _what_is_missing(named, unknown)])


def _what_is_missing(named: Sequence[str], unknown: Sequence[str]) -> str:
    more = "How is it cooked, and is there a sauce or heat?"
    not_known = ", ".join(quoted(w, 40) for w in unknown)
    if named:
        first = f"I don't know {not_known}, and " if unknown else ""
        return f"{first}{' and '.join(clean(n, 40) for n in named)} alone tells too little about the dish. What is the main ingredient? {more}"
    about = f" ({not_known})" if unknown else ""
    return f"I don't know this dish{about}. What is the main ingredient? {more}"


def advice(
    sound: Sequence[Mapping[str, Any]],
    over: Sequence[Mapping[str, Any]],
    not_judged: Sequence[Mapping[str, Any]],
    reading: Reading,
    choice: Choice,
) -> list[str]:
    """What to open, in sentences: what was understood differently from what one may think comes first."""
    said = as_read(reading)
    if not reading.dishes:
        said.append("You named no dish, so this goes by what to drink first.")
    if reading.left_out:
        said.append(f"Without the {_listed([clean(w, 40) for w in reading.left_out])}, as you said.")
    if len(reading.dishes) > 1:
        said.append(f"One wine for the {_listed([d.name for d in reading.dishes])}.")
    said += choice.limits
    if sound:
        said.append(_best(sound, choice, len(reading.dishes)))
        said += _one_for_each(sound, reading.dishes)
    elif over:
        said.append(
            f"There is only {quoted(over[0]['display_name'])}, and it may be over. {' '.join(over[0]['warnings'])}"
        )
    elif choice.limits:
        said.append("No bottle in the cellar is known to be that.")
    else:
        said.append("No bottle could be judged." if not_judged else "There is no bottle in the cellar.")
    if not_judged and sound:
        said.append(_left_out(len(not_judged)))
    if choice.unknown:
        said.append(f"Not understood: {', '.join(clean(w, 40) for w in choice.unknown)}.")
    return said


def _listed(names: Sequence[str]) -> str:
    *first, last = names
    return f"{', '.join(first)} and the {last}" if first else last


def _best(sound: Sequence[Mapping[str, Any]], choice: Choice, dishes: int) -> str:
    first = sound[0]
    name = quoted(first["display_name"])
    if first["fit"] == POOR:
        which = "None of them" if choice.limits else "Nothing in the cellar"
        what = "this" if dishes < 2 else "both" if dishes == 2 else "all of them"
        return f"{which} really suits {what}. The least bad is {name}."
    lead = " ".join([first["lead_time"]["text"], *first["warnings"], *_backup(sound)])
    because = f"{first['reasons'][0].rstrip('.')}. " if first["reasons"] else ""
    fit = f": {first['fit']}" if first["fit"] else ""
    return f"{name}{fit}. {because}{_before_a_young_one(sound)}{lead}"


def _before_a_young_one(sound: Sequence[Mapping[str, Any]]) -> str:
    """Why it goes first, when the next suits as well."""
    first, second = sound[0], (sound[1] if len(sound) > 1 else None)
    if second is None or first["fit"] is None or first["fit"] != second["fit"]:
        return ""
    if first["drink_status"] not in ("PEAK", "DRINK_SOON") or second["drink_status"] != "EARLY_WINDOW":
        return ""
    return f"It is at its peak, and {quoted(second['display_name'])}, which suits as well, can wait. "


def _left_out(count: int) -> str:
    bottles = "1 bottle is" if count == 1 else f"{count} bottles are"
    return f"{bottles} left out: too little is on record to judge {'it' if count == 1 else 'them'}, see not_judged."


def _backup(ranked: Sequence[Mapping[str, Any]]) -> list[str]:
    """When the best bottle may be spoilt: the next one that suits the dish and carries no such risk."""
    if not ranked[0]["_is_a_risk"]:
        return []
    second = next((b for b in ranked[1:] if not b["_is_a_risk"] and b["fit"] != POOR), None)
    if second is None:
        return ["No other bottle suits this well enough to stand by."]
    fit = f", {second['fit']}" if second["fit"] else ""
    return [f"The bottle to have ready: {quoted(second['display_name'])}{fit}."]


def past_it(over: Sequence[Mapping[str, Any]]) -> list[str]:
    """A bottle past its window is nothing to plan a meal on. One opened long ago is not even worth a remark."""
    names = [quoted(b["display_name"]) for b in over if b["status"] != "opened"]
    if not names:
        return []
    return [f"Not counted on for this, since their time has ended by the estimate: {', '.join(names)}."]


def _one_for_each(sound: Sequence[Mapping[str, Any]], dishes: Sequence[Dish]) -> list[str]:
    """When no bottle is good for all the dishes: the best one for each."""
    if len(dishes) < 2 or sound[0]["fit"] in (GOOD, VERY_GOOD):
        return []
    said = []
    for i, dish in enumerate(dishes):
        best = max(sound, key=lambda b, i=i: b["_each"][i])  # type: ignore[misc]
        if (fit := fit_of(best["_each"][i])) != POOR:
            said.append(f"for the {dish.name} {quoted(best['display_name'])}, {fit}")
    return [f"Better a wine for each: {'; '.join(said)}."] if len(said) > 1 else []
