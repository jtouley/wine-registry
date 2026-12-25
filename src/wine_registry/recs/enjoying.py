"""Which bottle to drink has two answers: the one that has to be drunk soon, and the one they would enjoy. The list of what
to drink first goes by the years alone. Beside it stands here what they said against a bottle on it, the next one that suits
them, and a bottle of those that stay put when its best years end soon."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

import duckdb

from .. import settings
from ..queries import MOST, drink_now
from ..taste import buying
from . import clean, config
from .cellar import bottles, is_over
from .colour import colour_name
from .liking import Fit, Liking, Named, Places, Said, Wine, as_wine, names_maker
from .liking import read as read_liking
from .said_before import Before, OfAWine, said_before
from .usual import tastes_of
from .wishes import Wishes, words_of


def beside_the_list(
    con: duckdb.DuckDBPyConnection,
    shown: Sequence[Mapping[str, Any]],
    *,
    style: str | None = None,
    by_date: bool = False,
    before: Before | None = None,
) -> dict[str, Any]:
    """For the bottles `shown` of queries.drink_now, with its `style` and `by_date`: `against`, a sentence by bottle_id;
    `next_that_suits`, a row of that list, when something speaks against its first bottle, and `why_it_suits`, or `none_suits`;
    `stays_put`, a sentence. Each is left out when there is nothing to say."""
    before = before or said_before(con)
    if before == Before() or not shown:
        return {}
    theirs = _Theirs(before, Places(con))
    here = {b["bottle_id"]: b for b in bottles(con)}
    against = {i: why for b in shown if (why := theirs.against(here[i := b["bottle_id"]]))}
    found: dict[str, Any] = {"against": against} if against else {}
    first = shown[0]["bottle_id"]
    if first in against:
        others = drink_now(con, limit=MOST, style=style, by_date=by_date)
        found |= theirs.next_that_suits([b for b in others if not is_over(here[b["bottle_id"]])], here)
    if unnoticed := _unnoticed((b for i, b in here.items() if i != first), before, theirs.places):
        found["stays_put"] = unnoticed
    return found


class _Theirs:
    """What they said, held against a bottle. That they own it says nothing."""

    def __init__(self, before: Before, places: Places) -> None:
        self.before, self.places = before, places
        self._liked, self._less = (
            [n for name in names for n in read_liking(places, name)[0].likes.named]
            for names in (before.names, before.names_less)
        )

    def next_that_suits(
        self, listed: Iterable[Mapping[str, Any]], here: Mapping[str, Mapping[str, Any]]
    ) -> dict[str, Any]:
        """The first for which something speaks, else the first with nothing against it."""
        good = [b for b in listed if not self.against(here[b["bottle_id"]])]
        for row in good:
            if why := self.speaks_for(here[row["bottle_id"]]):
                return {"next_that_suits": row, "why_it_suits": why}
        if good:
            why = "Nothing you said speaks against it, and nothing for it."
            return {"next_that_suits": good[0], "why_it_suits": why}
        return {"none_suits": "Something you said speaks against every other bottle of that kind here, too."}

    def against(self, bottle: Mapping[str, Any]) -> str | None:
        wine = as_wine(bottle, self.places)
        if said := _said_of_it(bottle, self.before.let_down):
            return said
        if self._is_liked(bottle, wine):
            return None
        look = next((x for x in _looks(bottle) if x in self.before.looks_less), None)
        if less := _look_named(look) if look else _name_of(self._less, wine):
            return f"You said you don't like {less}."
        by = next((w for w in self.before.let_down if _is_by(w, bottle)), None)
        if by:
            return f"It is by {clean(bottle['producer'], 60)}, and {clean(by.name, 120)} let you down."
        fit = self._by_taste(wine)
        return fit.cautions[0] if fit and fit.cautions and not fit.reasons else None

    def speaks_for(self, bottle: Mapping[str, Any]) -> str | None:
        wine = as_wine(bottle, self.places)
        if said := _said_of_it(bottle, self.before.liked):
            return said
        if name := _name_of(self._liked, wine):
            return f"You said you like {name}."
        fit = self._by_taste(wine)
        return fit.reasons[0] if fit and fit.reasons and not fit.cautions else None

    def _is_liked(self, bottle: Mapping[str, Any], wine: Wine) -> bool:
        return bool(_said_of_it(bottle, self.before.liked) or _name_of(self._liked, wine))

    def _by_taste(self, wine: Wine) -> Fit | None:
        wishes = [w for w in self.before.wishes if w.colour in (None, wine.colour)]
        return Liking(Said(wishes=Wishes(tastes=tuple(tastes_of(wishes))))).fit(wine) if wishes else None


def _said_of_it(bottle: Mapping[str, Any], wines: Iterable[OfAWine]) -> str | None:
    one = next((w for w in wines if bottle["wine_id"] in w.wine_ids), None)
    return f"You said of it on {one.said_on:%-d %B %Y}: “{clean(one.words, 160)}”." if one else None


def _name_of(named: Iterable[Named], wine: Wine) -> str | None:
    return next((n.name for n in named if n.holds(wine)), None)


def _looks(bottle: Mapping[str, Any]) -> Iterator[str]:
    """In the words of the ontology's styles, which are those of said_before."""
    yield "sparkling" if bottle["is_sparkling"] else bottle["colour"]
    yield bottle["sweetness"]


def _look_named(look: str) -> str:
    return f"{colour_name(look).replace('_', '-')} wine"


def _is_by(one: OfAWine, bottle: Mapping[str, Any]) -> bool:
    return bool(bottle["producer"]) and names_maker(words_of(one.name), bottle["producer"])


def _unnoticed(here: Iterable[Mapping[str, Any]], before: Before, places: Places) -> str | None:
    """One sentence on those that stay put while their best years end. A window from the grape or the colour alone is too rough
    for that."""
    rule, now = config()["stays_put"], settings.today().year
    found = []
    for bottle in here:
        end, wine = bottle["peak_end"], buying.Wine(*_on_record(bottle, places))
        habit = next((h for h in before.stays if h.kind.holds(wine).allowed), None)
        is_near = end is not None and 0 <= end - now <= rule["years_left"]
        if habit and is_near and bottle["window_source"] in rule["sources"] and bottle["status"] != "opened":
            found.append((end, clean(bottle["display_name"], 160), habit, bottle["peak_end_is_estimate"]))
    if not found:
        return None
    end, name, habit, is_estimate = min(found, key=lambda f: f[:2])
    more = f" {len(found) - 1} more of them are as far." if len(found) > 1 else ""
    return (
        f"Apart from that: of those that stay put with you (“{clean(habit.words, 160)}”), {name} has its best years until"
        f" {end}{', by the estimate' if is_estimate else ''}.{more}"
    )


def _on_record(bottle: Mapping[str, Any], places: Places) -> tuple[Any, ...]:
    return (
        places.above(bottle["appellation_id"]),
        bottle["grapes"] or (),
        bottle["colour"],
        bottle["is_sparkling"],
    )
