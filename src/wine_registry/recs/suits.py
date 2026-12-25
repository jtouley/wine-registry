"""How well a bottle in a shop suits: what the person says now, the dish it is for, and what they said before.

Their words of now decide. What is on record speaks where those can't be compared with the bottle, puts one of two that suit
about equally first, and is told in their own words.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from ..ontology import grape_id
from ..taste import buying
from . import clean, config, plain_words, quoted
from .colour import colour_name
from .dish import Dish
from .dish import read as read_dish
from .labels import Bottle
from .liking import Fit, Liking, Places, names_maker
from .liking import read as read_liking
from .rules import for_all, how_met, tells_nothing
from .said_before import Before, OfAWine
from .wishes import Limits, Taste

_SWEET = ("sweet", "off_dry")  # to ask for it says what they like; most wines are dry


@dataclass(frozen=True)
class Occasion:
    """What the wine is to go with, and what of the wine these words ask for besides."""

    dishes: tuple[Dish, ...] = ()
    limits: Limits = Limits()
    remarks: tuple[str, ...] = ()


def occasion(dish: str | None) -> Occasion:
    if not dish or not dish.strip():
        return Occasion()
    reading = read_dish(dish)
    dishes = tuple(d for d in reading.dishes if not tells_nothing(d))
    meant = [f"{quoted(w, 40)} is taken for {food}." for w, food in reading.respelled.items()]
    if not dishes:
        meant = [
            f"{quoted(dish, 60)} is no dish that is known here: name its main ingredient and how it is cooked."
        ]
    return Occasion(dishes, reading.wishes.limits, tuple(meant))


@dataclass(frozen=True)
class Yardstick:
    """What each bottle is held against."""

    places: Places
    now: Liking = Liking()
    limits: Limits = Limits()
    dishes: tuple[Dish, ...] = ()
    before: Before = Before()
    earlier: Sequence[Liking] = field(default=())  # what `before` comes to, one for each wine, place or grape
    found_too_much: tuple[Taste, ...] = ()  # "too oaky", said before of whatever wine: the other end of each

    @property
    def is_known(self) -> bool:
        """Whether there is anything but the price to go by."""
        return bool(
            self.now
            or self.dishes
            or self.limits.sweetness in _SWEET
            or self.before.has_likes
            or any(r.within for r in self.before.rules)
        )

    @property
    def tastes(self) -> tuple[Taste, ...]:
        return self.now.tastes or next((liking.tastes for liking in self.earlier), ())

    def fit(self, bottle: Bottle) -> Fit | None:
        """By the words of now and the dish. What they said before decides where there is neither."""
        earlier, looks, too_much = (
            self._as_said_before(bottle),
            self._looks_less(bottle),
            self._too_much_again(bottle),
        )
        now = [
            p
            for p in (self.now.fit(bottle.as_wine()), self._as_sweet(bottle), self._with_the_dish(bottle))
            if p
        ]
        parts = now or ([earlier] if earlier else [])
        if not parts and not looks:
            return None
        said = next((w.said for w in self.before.liked if self._is_meant(w, bottle)), None)
        limits = config()["liking"]
        points = sum(p.points for p in parts) / len(parts) if parts else limits["elsewhere"]
        if now and earlier:
            points += limits["said_before"] * ((100 if said else earlier.points) - 50) / 50
            if earlier.points >= config()["pairing"]["good_from"]:
                parts.append(replace(earlier, cautions=[]))
        reasons = [r for p in parts for r in p.reasons if not (said and r.startswith("By "))]
        return Fit(
            points - limits["liked_less"] * bool(looks) - limits["too_much"] * bool(too_much),
            list(dict.fromkeys([said, *reasons] if said else reasons)),
            [*looks, *too_much, *(c for p in parts for c in p.cautions)],
        )

    def _as_said_before(self, bottle: Bottle) -> Fit | None:
        """By the wine, the place or the grape they liked that it comes nearest to, or because it is what they buy."""
        fits = [fit for liking in self.earlier if (fit := liking.fit(bottle.as_wine()))]
        for rule, allowed, _ in self._by_the_rules(bottle):
            if (
                allowed
                and rule.only
                and any(k.holds(self._for_the_rules(bottle)).allowed for k in rule.within)
            ):
                fits.append(Fit(config()["liking"]["bought"], [_of_what_they_buy(rule.words)], []))
        return max(fits, key=lambda fit: fit.points, default=None)

    def _as_sweet(self, bottle: Bottle) -> Fit | None:
        wanted = self.limits.sweetness
        if wanted not in _SWEET or bottle.sweetness != wanted:
            return None
        return Fit(config()["liking"]["sweet"], [f"It is {wanted.replace('_', '-')}, as you asked."], [])

    def _with_the_dish(self, bottle: Bottle) -> Fit | None:
        wine: dict[str, Any] = {
            **bottle.axes,
            "colour": bottle.colour,
            "is_sparkling": bottle.is_sparkling,
            "sweetness": bottle.sweetness,
        }
        score = for_all(wine, self.dishes, ()) if self.dishes and bottle.axes else None
        if score is None:
            return None
        return Fit(score.points, [f"{r}." for r in score.reasons[:2]], [f"{c}." for c in score.cautions[:1]])

    # --- their own words ----------------------------------------------------------------------------------------------

    def _looks_less(self, bottle: Bottle) -> list[str]:
        """The colour, the bubbles or the sweetness they said they don't care for, unless they ask for it now."""
        looks = {bottle.colour, "sparkling" if bottle.is_sparkling else None, bottle.sweetness}
        looks -= {self.limits.colour, "sparkling" if self.limits.sparkling else None, self.limits.sweetness}
        return [
            f"You said before that {colour_name(look).replace('_', '-')} wine is not for you."
            for look in self.before.looks_less
            if look in looks
        ]

    def _too_much_again(self, bottle: Bottle) -> list[str]:
        """The dish says nothing of their taste, so what they found too much of before is told beside it."""
        if self.now or not self.dishes:
            return []
        least = config()["pairing"]["reason_from"]
        again = [
            t.said.removeprefix("not ") for t in self.found_too_much if how_met(t, bottle.axes) <= -least
        ]
        return [f"Likely {' and '.join(again)}, which you said before you liked less."] if again else []

    def _is_meant(self, one: OfAWine, bottle: Bottle) -> bool:
        if not bottle.producer or not names_maker(plain_words(one.name), bottle.producer):
            return False
        named = read_liking(self.places, one.name)[0].likes.named
        wine = bottle.as_wine()
        is_its_colour = None in (one.colour, wine.colour) or one.colour == wine.colour
        return is_its_colour and all(n.holds(wine) for n in named)

    # --- what they don't buy ------------------------------------------------------------------------------------------

    def let_down(self, bottle: Bottle) -> str | None:
        """What they said of it, when it let them down or they want nothing from its maker again, and don't ask for it now."""
        if names_maker(self.now.likes.words, bottle.producer or ""):
            return None
        unwanted = (*self.before.let_down, *self.before.makers_less)
        return next((one.said for one in unwanted if self._is_meant(one, bottle)), None)

    def rule_against(self, bottle: Bottle) -> str | None:
        """A rule goes before all but what they ask for now by its name."""
        broken = (rule for rule, allowed, _ in self._by_the_rules(bottle) if allowed is False)
        return next((_of_what_they_buy(rule.words) for rule in broken), None)

    def open_rules(self, bottle: Bottle) -> list[str]:
        return [
            f"Your rule “{clean(rule.words, 160)}” may rule it out: {' and '.join(unknown)}."
            for rule, allowed, unknown in self._by_the_rules(bottle)
            if allowed is None
        ]

    def _by_the_rules(self, bottle: Bottle) -> Iterator[tuple[buying.Rule, bool | None, tuple[str, ...]]]:
        wine = self._for_the_rules(bottle)
        for rule in self.before.rules:
            if not self._is_set_aside(rule, bottle):
                answer = rule.passes(wine)
                yield rule, answer.allowed, answer.unknown

    def _for_the_rules(self, bottle: Bottle) -> buying.Wine:
        """Where nobody has its place on record, the country of the maker's other wines from there."""
        places = bottle.places
        countries = {r["country"] for r in (*bottle.reviews, *bottle.kin)} - {None}
        if not places and len(countries) == 1:
            places = self.places.above(self.places.called(countries.pop()))
        return buying.Wine(places, bottle.grapes, bottle.colour, bottle.is_sparkling)

    def _is_set_aside(self, rule: buying.Rule, bottle: Bottle) -> bool:
        """They ask for its maker, or for a place or a grape that the rule keeps out: "a Rioja this time". "A Pinot Noir" lifts
        no rule about places."""
        if names_maker(self.now.likes.words, bottle.producer or ""):
            return True
        named = [n for n in self.now.likes.named if n.holds(bottle.as_wine())]
        places = {n.place for n in named} | {self.places.called(name) for name in self.limits.only}
        grapes = {n.grape for n in named} | {grape_id(name) for name in self.limits.only}
        kept_out = (*rule.never, *rule.within)
        is_about_all = bool(rule.only and not rule.within)
        return any(
            is_about_all or any(kind.place in self.places.above(place) for kind in kept_out if kind.place)
            for place in places & set(bottle.places)
        ) or any(kind.grape in grapes for kind in rule.never if kind.grape)


def _of_what_they_buy(words: str) -> str:
    return f"You said of what you buy: “{clean(words, 160)}”."


def yardstick(
    places: Places, now: Liking, limits: Limits, dishes: tuple[Dish, ...], before: Before | None
) -> Yardstick:
    """With what is on record read as if they said it now, each wine by itself: "white Burgundy" and "red Rioja" are two."""
    before = before or Before()
    tastes = ", ".join(before.wishes)
    less = ", ".join([*before.names_less, *before.wishes_less])
    named: list[tuple[str, str | None]] = [(w.name, w.colour) for w in before.liked]
    named += [(name, None) for name in (*(maker.name for maker in before.makers), *before.names)]
    if not named and before.has_likes:
        named = [("", None)]
    earlier = [
        replace(
            read_liking(places, ", ".join(filter(None, (name, tastes))), less, colour)[0],
            known="you have liked before",
        )
        for name, colour in named[: config()["liking"]["most_said_before"]]
    ]
    too_much = read_liking(places, None, ", ".join(before.wishes_less) or None)[0].tastes
    return Yardstick(places, now, limits, dishes, before, earlier, too_much)
