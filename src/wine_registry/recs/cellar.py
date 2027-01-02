"""The bottles of the cellar an answer may choose from: which are past their best, and which are what was asked for."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import duckdb
from rapidfuzz import fuzz

from .. import ontology, settings
from ..queries import likely_grapes, rows
from . import config, quoted, typical_style
from .colour import grape_colours
from .reference import allows_sweetness, said_sweetness
from .wishes import VINTAGE, Limits, names_in, words_of

UNDATED_WINES = "SELECT wine_id FROM mart_review_queue WHERE kind = 'unknown_vintage'"

# dim_wines leaves out a wine whose appellation is not resolved; the queue has every bottle. The cellar's own columns come
# last, so that they win over one of the same name.
_BOTTLES = f"""
SELECT w.appellation_id, q.*, q.reason AS queue_reason, c.*,
    coalesce(w.sweetness, c.sweetness) AS sweetness, coalesce(w.abv, c.abv) AS abv,
    coalesce(w.classification, c.classification) AS classification,
    c.wine_id IN ({UNDATED_WINES}) AS is_undated,
    o.opened_at AS opened_at
FROM mart_cellar_current AS c
LEFT JOIN dim_wines AS w USING (wine_id)
LEFT JOIN mart_drink_now AS q USING (bottle_id)
LEFT JOIN (
    SELECT bottle_id, max(occurred_at) AS opened_at FROM fct_cellar_inventory WHERE event_type = 'opened' GROUP BY bottle_id
) AS o USING (bottle_id)
ORDER BY c.bottle_id
"""


def bottles(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Every bottle still here, with how sweet its name says it is where nobody stated it."""
    found = rows(con, _BOTTLES)
    for bottle in found:
        bottle["sweetness"] = bottle["sweetness"] or said_sweetness(names_of(bottle))
        opened = bottle.pop("opened_at")
        bottle["opened_on"] = settings.day_of(opened) if opened else None
        bottle["days_open"] = (
            (date.fromisoformat(bottle["as_of"]) - bottle["opened_on"]).days if opened else None
        )
    return found


def words_in_names(con: duckdb.DuckDBPyConnection) -> frozenset[str]:
    """Every word in the names of the wines that are here, their makers' too."""
    return frozenset(w for b in bottles(con) for w in words_of(f"{b['producer'] or ''} {names_of(b)}"))


def names_of(bottle: Mapping[str, Any]) -> str:
    """What it is called but for its maker, whose name may hold any word."""
    parts = (bottle["cuvee"], bottle["classification"], bottle["appellation"], *(bottle["grapes"] or []))
    return " ".join(str(p).replace("_", " ") for p in parts if p)


def is_open_too_long(bottle: Mapping[str, Any]) -> bool:
    """Whether an opened bottle is no longer offered: open for more days than config `open_bottle` gives its kind, or nobody
    knows since when. It stays on record as opened."""
    if bottle["status"] != "opened":
        return False
    return bottle["days_open"] is None or bottle["days_open"] > config()["open_bottle"][_keeps_as(bottle)]


def _keeps_as(bottle: Mapping[str, Any]) -> str:
    if _is_fortified(bottle):
        return "fortified"
    return "sparkling" if bottle.get("is_sparkling") else "still"


def _is_fortified(bottle: Mapping[str, Any]) -> bool:
    """By its grape, made as whatever colour, or by its place. A place that has a style for the colour speaks for it; one
    that has none, and doesn't make the colour, is judged by its other wines."""
    grapes = bottle.get("grapes") or []
    if any(_says_fortified(ontology.entry("grape", grape)) for grape in grapes):
        return True
    place, colour = bottle.get("appellation_id"), bottle.get("colour")
    typical = typical_style(place, grapes, colour, None)
    if _says_fortified(typical):
        return True
    if not place:
        return False
    colour = colour or (typical or {}).get("colour")
    if own := ontology.style(place, [], colour):
        return _says_fortified(own)
    makes = ontology.entry("place", place).get("colours") or []
    return colour not in makes and any(_says_fortified(ontology.style(place, [], c)) for c in makes)


def _says_fortified(style: Mapping[str, Any] | None) -> bool:
    return "fortified" in str((style or {}).get("style_text"))


def stale_open(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """The bottle_ids of those, each with what `left_open` says of it."""
    return {b["bottle_id"]: left_open(b) for b in bottles(con) if is_open_too_long(b)}


def left_open(bottle: Mapping[str, Any]) -> str:
    """One that is not offered for that, as a fact."""
    day = bottle["opened_on"]
    since = f"open since {day:%-d %B %Y}" if day else "open, no day on record"
    return f"{quoted(bottle['display_name'])}: {since}."


def is_over(bottle: Mapping[str, Any]) -> bool:
    """Whether it might be over already: its window has ended, or it was opened too long ago. Such a bottle is offered
    beside the others, never before them. One just opened is there to be finished, whatever its age."""
    return is_open_too_long(bottle) if bottle["status"] == "opened" else bottle["drink_status"] == "PAST_PEAK"


def said_open(bottle: Mapping[str, Any]) -> str:
    days = bottle["days_open"]
    if days is None:
        return "Already open, nobody said since when: taste it before you count on it."
    since = "Opened today" if days < 1 else f"Opened {_days(days)} ago"
    if is_open_too_long(bottle):
        return f"{since}: it is probably past drinking."
    return f"{since}: taste it first."


def _days(count: int) -> str:
    return "a day" if count == 1 else f"{count} days"


# --- what was asked for ---------------------------------------------------------------------------------------------


@dataclass
class Choice:
    """The bottles that are what was asked for, and in words what they were kept to."""

    bottles: list[dict[str, Any]]
    not_known: list[tuple[dict[str, Any], str]] = field(
        default_factory=list
    )  # may be it: nobody can tell, and why
    limits: list[str] = field(default_factory=list)
    remarks: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)  # words that are no food and no wine of the cellar
    too_long: list[str] = field(
        default_factory=list
    )  # bottles that would be here, had they not stood open so long
    named: list[str] = field(default_factory=list)  # the names the bottles are kept to


def choose(
    con: duckdb.DuckDBPyConnection,
    limits: Limits,
    names: Sequence[str] = (),
    refused: Sequence[str] = (),
    sparkling: Sequence[str] = (),
) -> Choice:
    """`names` are words of the question that no food has: a wine of the cellar, perhaps, or a misspelt dish; `refused` those
    behind a "no"; `sparkling` the names of sparkling wines in it."""
    choice = Choice(bottles(con))
    _by_name(con, choice, limits, names, refused, sparkling)
    for bottle in choice.bottles:
        if (limits.colour or limits.not_colours) and not bottle["colour"] and _has_the_rest(bottle, limits):
            choice.not_known.append((bottle, "Its colour is not known."))
    asked_for = [b for b in choice.bottles if _has_the_colour(b, limits) and _has_the_rest(b, limits)]
    choice.too_long = list(dict.fromkeys(left_open(b) for b in asked_for if is_open_too_long(b)))
    choice.bottles = [b for b in asked_for if not is_open_too_long(b)]
    choice.limits += _said(limits, choice.bottles)
    return choice


def _has_the_colour(bottle: Mapping[str, Any], limits: Limits) -> bool:
    if limits.not_colours and (bottle["colour"] is None or bottle["colour"] in limits.not_colours):
        return False
    return limits.colour in (None, bottle["colour"])


def _has_the_rest(bottle: Mapping[str, Any], limits: Limits) -> bool:
    """A price that nobody noted is no reason to pass a bottle over."""
    price = bottle["purchase_price_usd"]
    return (
        limits.sparkling in (None, bool(bottle["is_sparkling"]))
        and allows_sweetness(limits, bottle["sweetness"])
        and (limits.max_price_usd is None or price is None or price <= limits.max_price_usd)
    )


def _said(limits: Limits, kept: Sequence[Mapping[str, Any]]) -> list[str]:
    said = kinds_said(limits)
    if limits.max_price_usd is not None:
        unpriced = sum(b["purchase_price_usd"] is None for b in kept)
        text = f"Nothing that cost more than ${limits.max_price_usd:g}"
        bottles_have = "1 bottle has" if unpriced == 1 else f"{unpriced} bottles have"
        said.append(f"{text}; {bottles_have} no price on record." if unpriced else f"{text}.")
    return said


def kinds_said(limits: Limits) -> list[str]:
    """The colour, the bubbles and the sweetness that are kept to, in words."""
    called = settings.ontology("colour_words")["names"]
    said = []
    if limits.colour:
        said.append(f"Only {called[limits.colour]} wines.")
    if limits.not_colours:
        said.append(f"No {' or '.join(called[c] for c in limits.not_colours)} wine.")
    if limits.sparkling is not None:
        said.append("Only sparkling wines." if limits.sparkling else "No sparkling wine.")
    if limits.sweetness:
        said.append(f"Only {limits.sweetness.replace('_', '-')} wines.")
    if limits.not_sweetness:
        said.append(f"Only {limits.said_of_sweetness} wines.")
    return said


# --- a wine by its name ---------------------------------------------------------------------------------------------


class _Names:
    """What a name from the question stands for: a grape, a place with all that lies in it, or words on a label."""

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        nodes = rows(con, "SELECT appellation_id, parent_id FROM dim_appellations")
        self._parents = {n["appellation_id"]: n["parent_id"] for n in nodes}

    def is_a_wine(self, name: str) -> bool:
        return bool(ontology.grape_id(name) or ontology.resolve(name))

    def fits(self, name: str, bottle: Mapping[str, Any]) -> bool:
        grape = ontology.grape_id(name)
        if grape and grape in likely_grapes(bottle):  # a Champagne is no Pinot, whatever is in it
            return bottle["colour"] != "white" or grape_colours().get(grape) == "white"
        place, at = ontology.resolve(name), bottle["appellation_id"]
        while at and place:
            if at == place:
                return True
            at = self._parents.get(at)
        written = words_of(" ".join(str(bottle[k] or "") for k in ("display_name", "region", "country")))
        likeness = settings.ontology("food_pairing_rules")["spelling"]["alike"]["likeness"]
        telling = [w for w in words_of(name) if len(w) > 3 and w not in config()["matching"]["generic_words"]]
        return bool(telling) and all(any(fuzz.ratio(w, x) >= likeness for x in written) for w in telling)


def _by_name(
    con: duckdb.DuckDBPyConnection,
    choice: Choice,
    limits: Limits,
    names: Sequence[str],
    refused: Sequence[str],
    sparkling: Sequence[str],
) -> None:
    known = _Names(con)
    wanted = [*limits.only, *(n for name in names for n in _wines_in(name, known, choice))]
    here = [n for n in (*wanted, *sparkling) if any(known.fits(n, b) for b in choice.bottles)]
    for name in wanted:
        if name not in here:
            choice.remarks.append(f"There is no {quoted(name, 40)} in the cellar, so this goes without it.")
    for name in sparkling:
        if name not in here:
            choice.remarks.append(
                f"There is no {quoted(name)} in the cellar, so any other sparkling wine will do."
            )
    unwanted = [*limits.leave_out, *(n for name in refused for n in _wines_in(name, known, choice))]
    if here:
        choice.bottles = [b for b in choice.bottles if any(known.fits(n, b) for n in here)]
        guessed = [
            b for b in choice.bottles if not any(known.fits(n, {**b, "usual_grapes": []}) for n in here)
        ]
        for bottle in guessed:
            bottle["guess"] = f"No grape is on record for it: {_listed(here)} is a guess from its place."
        choice.limits.append(f"Kept to {_listed(here)}{', on record or guessed' if guessed else ''}.")
        choice.named = here
    if unwanted:
        choice.bottles = [b for b in choice.bottles if not any(known.fits(n, b) for n in unwanted)]
        choice.limits.append(f"Left out: {_listed(unwanted)}.")


def _wines_in(name: str, known: _Names, choice: Choice) -> list[str]:
    """The wines among words side by side, the longest name first. The words that are left are no wine: they go to `unknown`."""
    found, left = names_in(
        name.split(), lambda text: known.is_a_wine(text) or any(known.fits(text, b) for b in choice.bottles)
    )
    for year in filter(VINTAGE.fullmatch, left):
        if not found and any(known.fits(year, b) for b in choice.bottles):
            return [year]
        choice.remarks.append(f"There is no {year} {'of it ' if found else ''}in the cellar.")
    choice.unknown += [w for w in left if not VINTAGE.fullmatch(w)]
    return found


def _listed(names: Iterable[str]) -> str:
    return ", ".join(quoted(n, 40) for n in names)
