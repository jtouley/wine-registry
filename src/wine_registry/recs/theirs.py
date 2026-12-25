"""What the person said before of wine, held against a bottle they have. That they own it says nothing of their taste."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import clean, config
from .colour import colour_name
from .liking import Fit, Liking, Named, Places, Wine, names_maker
from .liking import read as read_liking
from .rules import how_met
from .said_before import Before, OfAWine
from .suits import yardstick
from .wishes import Limits, Taste, words_of


@dataclass(frozen=True)
class Said:
    """What their words come to for one bottle."""

    against: str | None = None  # why it is not named first, in their words
    of_it: str | None = None  # what they liked of this very wine, its place or its grape
    doubts: Sequence[str] = ()
    fit: Fit | None = None  # how near it is to what they liked
    is_the_very_wine: bool = False  # that they liked, and not only one like it

    @property
    def moves(self) -> float:
        """The points that this gives or takes, for the order alone."""
        if self.doubts:
            return -float(config()["liking"]["too_much"])
        return float(config()["pairing"]["liked_it_points"]) if self.is_the_very_wine else 0.0


NOTHING_SAID = Said()


class Theirs:
    """What they ask for this time goes before what they said of the same thing before: the places and grapes they name `now`, the
    tastes `wanted`, and the `limits`."""

    def __init__(
        self, places: Places, before: Before, now: Liking, wanted: Sequence[Taste], limits: Limits
    ) -> None:
        self._before, self._now, self._limits = before, now, limits
        self._wanted = {t.axis for t in wanted}
        self._held = yardstick(places, Liking(), Limits(), (), before)
        self._liked, self._less = (
            [n for name in names for n in read_liking(places, name)[0].likes.named]
            for names in (before.names, before.names_less)
        )

    def of(self, bottle: Mapping[str, Any], wine: Wine) -> Said:
        of_it = _of_it(self._before.liked, bottle)
        liked = of_it or self._of_its_kind(wine)
        fits = [fit for liking in self._held.earlier if (fit := liking.fit(wine))]
        return Said(
            self._against(bottle, wine, is_liked=bool(liked)),
            liked,
            [] if liked else [*self._too_much(bottle, wine), *self._by_a_maker(bottle)],
            max(fits, key=lambda f: f.points, default=None),
            bool(of_it),
        )

    def _against(self, bottle: Mapping[str, Any], wine: Wine, *, is_liked: bool) -> str | None:
        if said := _of_it(self._before.let_down, bottle):
            return said
        if is_liked:
            return None
        if look := next((x for x in _looks(bottle) if x in self._before.looks_less), None):
            asked = (
                self._limits.colour,
                self._limits.sweetness,
                "sparkling" if self._limits.sparkling else "",
            )
            return None if look in asked else _not_for_you(f"{colour_name(look).replace('_', '-')} wine")
        named = next((n for n in self._less if n.holds(wine)), None)
        if named and not any(n.holds(wine) for n in self._now.likes.named):
            return _not_for_you(named.name)
        return next((m.said for m in self._before.makers_less if _is_by(m, bottle)), None)

    def _of_its_kind(self, wine: Wine) -> str | None:
        named: Named | None = next((n for n in self._liked if n.holds(wine)), None)
        return f"You said before that you like {named.name}." if named else None

    def _too_much(self, bottle: Mapping[str, Any], wine: Wine) -> Iterator[str]:
        """What they found too much of in another wine, unless they ask for it now. In a sweet wine it is something else."""
        if bottle["sweetness"] == "sweet":
            return
        least = config()["pairing"]["reason_from"]
        again = [
            t.said.removeprefix("not ")
            for t in self._held.found_too_much
            if t.axis not in self._wanted and how_met(t, wine.axes) <= -least
        ]
        if again:
            yield f"Likely {' and '.join(again)}, which you said before you liked less."

    def _by_a_maker(self, bottle: Mapping[str, Any]) -> Iterator[str]:
        for one in self._before.let_down:
            if _is_by(one, bottle):
                yield f"By {clean(bottle['producer'], 60)}, too. {one.said}"
                return


def _of_it(wines: Sequence[OfAWine], bottle: Mapping[str, Any]) -> str | None:
    return next((one.said for one in wines if bottle["wine_id"] in one.wine_ids), None)


def _is_by(one: OfAWine, bottle: Mapping[str, Any]) -> bool:
    return bool(bottle["producer"]) and names_maker(words_of(one.name), bottle["producer"])


def _looks(bottle: Mapping[str, Any]) -> tuple[str | None, ...]:
    return ("sparkling" if bottle["is_sparkling"] else bottle["colour"], bottle["sweetness"])


def _not_for_you(what: str) -> str:
    return f"You said before that {what} is not for you."
