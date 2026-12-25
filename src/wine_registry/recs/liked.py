"""The single wines that somebody names, now or before: a wine on record, a wine by its maker, or an appellation. A region
stands for many wines, and naming one wine of a wide place, a Langhe Rosso, says nothing of the others made there."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import duckdb

from .. import settings
from . import AXES, clean, plain_words, typical_style
from .colour import colour_name
from .liking import Named, Places, Said, clauses, names_maker
from .reviewed import Kind, is_an_appellation, makers_from, whole
from .said_before import OfAWine
from .stock import Stock
from .wishes import words_of

_NOW = "You said you like it."
_CAPITALS = re.compile(r"\b[A-ZÀ-Þ][\w'’-]+")


@dataclass(frozen=True)
class Liked:
    """A wine they like, or one that let them down."""

    name: str
    kind: Kind
    said: str  # how that is known, as a sentence
    maker: str | None = None
    paid: Mapping[str, Any] | None = None  # what they last paid for it, and when

    def as_named(self) -> Named:
        """For comparing others with it. It holds no other wine, not even of the same place."""
        look = {"colour": self.kind.colour, "is_sparkling": self.kind.is_sparkling}
        return Named(self.name, None, None, ({**self.kind.axes, **look},))


@dataclass(frozen=True)
class Target:
    """What was named, before its kind is looked up."""

    place: str
    colours: tuple[str, ...]  # that it may have, the likeliest first
    said: str
    grape: str | None = None
    sparkling: bool = False
    maker: str | None = None
    has_a_name: bool = False  # "Langhe Rosso", which is a wine and no "red Langhe"
    wine: Mapping[str, Any] | None = None

    @property
    def is_one(self) -> bool:
        """Whether it is a single wine, however wide its place is."""
        return bool(self.maker or self.has_a_name)


class Namer:
    """What the names in a text stand for."""

    def __init__(self, con: duckdb.DuckDBPyConnection, places: Places, stock: Stock) -> None:
        self._con, self._places, self._stock = con, places, stock
        self._known: dict[frozenset[str], dict[str, list[tuple[str, str | None]]]] = {}

    def of_text(
        self, text: str, said: str = _NOW, *, is_complaint: bool = False
    ) -> tuple[list[Target], list[Named]]:
        """The single wines, and the names that stand for many: a region, a grape."""
        parts = clauses(text, self._places, is_complaint=is_complaint)
        refused = {name for part in parts for name in (*part.refused, *_all_it_says(part))}
        words = frozenset(w for part in parts for w in (*part.words, *(part.not_by if is_complaint else ())))
        found = [
            (
                self._of_a_place(named, part, words, said) if named.place else None,
                replace(named, colour=part.wishes.limits.colour),
            )
            for part in parts
            for named in self._narrowest(n for n in part.named if is_complaint or n.name not in part.refused)
        ]
        whole = refused if is_complaint else set()
        many = [n for t, n in found if t is None or self._stands_for_many(t, n.name in whole)]
        single = [t for t, n in found if t and not (n.name in whole and self._stands_for_many(t, True))]
        known = {t.wine["producer"] for t in single if t.wine}
        return [*single, *self._of_a_maker_alone(words, known, said)], many

    def _stands_for_many(self, target: Target, is_turned_down: bool) -> bool:
        """ "I'm off Soave" is said of all of it, "a dull Soave" of one."""
        return not (target.is_one or is_an_appellation(self._places, target.place) and not is_turned_down)

    def makers_named(self, text: str) -> list[str]:
        """The makers whose whole name is in it, with a capital letter: "Juicy" may be one, and "juicy" is none."""
        words = {w for name in _CAPITALS.findall(text) for w in plain_words(name)}
        theirs = [w["producer"] for w in self._stock.wines if w["producer"]]
        return [m for m in dict.fromkeys((*theirs, *self._makers_from(words))) if names_maker(words, m)]

    def _makers_from(self, words: Collection[str]) -> dict[str, list[tuple[str, str | None]]]:
        """The makers among the outside wines of whose name one of the words is a part, each with the places and colours of
        their wines."""
        of_them: dict[str, list[tuple[str, str | None]]] = {}
        if (key := frozenset(words)) not in self._known:
            for maker, place, colour in makers_from(self._con, self._places, words):
                of_them.setdefault(maker, []).append((place, colour))
            self._known[key] = of_them
        return self._known[key]

    def of_before(self, wines: Iterable[OfAWine]) -> tuple[list[Target], list[Named]]:
        """The same for the wines they spoke of earlier."""
        single: list[Target] = []
        many: list[Named] = []
        for one in wines:
            said = f"You said of it on {one.said_on:%-d %B %Y}: “{clean(one.words, 160)}”."
            held = [self._stock.by_id[i] for i in one.wine_ids if i in self._stock.by_id]
            if held := [w for w in held if w["path"]]:
                single.append(self._of_a_wine(held[0], said))
            else:
                targets, names = self.of_text(one.name, said)
                single, many = [*single, *targets], [*many, *names]
        return single, many

    def _narrowest(self, named: Iterable[Named]) -> Iterator[Named]:
        """ "Volnay in Burgundy" is one place."""
        found = list(named)
        around = {p for n in found if n.place for p in self._places.above(n.place)[1:]}
        yield from (n for n in found if n.place not in around)

    def _of_a_place(self, named: Named, part: Said, words: Collection[str], said: str) -> Target | None:
        assert named.place
        limits, grape = part.wishes.limits, next((n.grape for n in part.named if n.grape), None)
        there = [w for w in self._stock.wines if named.place in w["path"]]
        colours = [limits.colour] if limits.colour else [s["colour"] for s in named.styles]
        theirs = [w for w in there if names_maker(words, w["producer"])]
        if theirs := [w for w in theirs if not limits.colour or w["colour"] == limits.colour]:
            return self._of_a_wine(theirs[0], said)
        if not limits.colour:  # of a place that makes several, the colour they have bought comes first
            colours = list(dict.fromkeys([*(w["colour"] for w in there if w["colour"] in colours), *colours]))
            if grape and (made := typical_style(None, [grape], None, None)):
                colours = [made["colour"]]
        target = Target(whole(self._places, named.place), tuple(colours), said, grape, bool(limits.sparkling))
        target = replace(
            target,
            maker=self._maker_there(named.place, part.words, limits.colour),
            has_a_name=bool(limits.colour) and _plain_words(limits.colour).isdisjoint(part.text.split()),
        )
        is_wide = not is_an_appellation(self._places, named.place)
        return None if is_wide and not (target.is_one or grape) else target

    def _maker_there(self, place: str, words: Collection[str], colour: str | None) -> str | None:
        """A maker of whom no wine is on record here, but among the outside wines from there."""
        found = [
            (where != place, maker)
            for maker, wines in self._makers_from(words).items()
            if names_maker(words, maker)
            for where, made in wines
            if colour in (None, made) and place in self._places.above(where)
        ]
        return min(found, default=(False, None))[1]

    def _of_a_maker_alone(self, words: Collection[str], known: set[str], said: str) -> list[Target]:
        """ "The Dupont was great", when they had one wine of theirs."""
        found: dict[str, list[Mapping[str, Any]]] = {}
        for wine in self._stock.wines:
            if wine["producer"] not in known and wine["path"] and names_maker(words, wine["producer"]):
                found.setdefault(wine["producer"], []).append(wine)
        kinds = {maker: {(w["appellation_id"], w["colour"]) for w in wines} for maker, wines in found.items()}
        return [self._of_a_wine(wines[0], said) for maker, wines in found.items() if len(kinds[maker]) == 1]

    def _of_a_wine(self, wine: Mapping[str, Any], said: str) -> Target:
        grapes = wine["grapes"] or wine["usual_grapes"] or []
        return Target(
            whole(self._places, wine["appellation_id"]),
            (wine["colour"],) if wine["colour"] else (),
            said,
            grapes[0] if len(grapes) == 1 else None,
            bool(wine["is_sparkling"]),
            wine["producer"],
            wine=wine,
        )


# --- with its kind --------------------------------------------------------------------------------------------------


def _plain_words(colour: str | None) -> set[str]:
    """Those that name the colour and no wine: "Italian reds", but "Langhe Rosso"."""
    return {*settings.ontology("wine_wishes")["colours"].get(colour, ())}


def _all_it_says(part: Said) -> Iterator[str]:
    """A name that stands alone is meant as a whole."""
    yield from (n.name for n in part.named if part.text.split() == words_of(n.name))


def liked(target: Target, found: Sequence[Kind], places: Places) -> Liked | None:
    """With the kind it is of, or the one that the ontology describes where no review does. None when even its colour is not
    known."""
    kind = _kind_of(target, found) or _from_the_ontology(target, places)
    if kind is None:
        return None
    if target.maker is None:
        return Liked(kind.called, kind, target.said)
    maker, wine = clean(target.maker, 60), target.wine
    kind = replace(kind, makers=[maker, *(m for m in kind.makers if m != maker)])
    if wine and wine["structure_basis"] != "unknown":
        kind = replace(kind, axes=wine["axes"])
    name = _name(wine, kind, places) if wine else f"{maker} {kind.called}"
    return Liked(name, kind, target.said, maker, wine and wine["paid"])


def _name(wine: Mapping[str, Any], kind: Kind, places: Places) -> str:
    """As it is on record but for the year, with the colour where its place makes several."""
    name = re.sub(rf"^{wine['vintage']}\s+", "", clean(wine["display_name"]))
    made = places.nodes[kind.place]["colours"] or ()
    says_it = {colour_name(kind.colour), kind.colour} & set(plain_words(name))
    return name if len(made) < 2 or says_it else f"{name}, {colour_name(kind.colour)}"


def _kind_of(target: Target, found: Sequence[Kind]) -> Kind | None:
    """The kind of that place and look that is reviewed most. In a wide place nobody can say what a wine is like without its
    grape."""
    there = [
        k
        for k in found
        if k.place == target.place
        and (not target.colours or k.colour == target.colours[0])
        and k.is_sparkling == target.sparkling
        and k.sweetness == ((target.wine and target.wine["sweetness"]) or "dry")
        and target.grape in (None, k.grape)
    ]
    return there[0] if there and (target.grape or there[0].is_an_appellation) else None


def _from_the_ontology(target: Target, places: Places) -> Kind | None:
    colour = next(iter(target.colours), None)
    if colour is None:
        return None
    node = places.nodes[target.place]
    is_one = is_an_appellation(places, target.place)
    grapes = [target.grape] if target.grape else list(node["grapes"] or ()) if is_one else []
    style = (
        typical_style(target.place if is_one else None, grapes, colour, target.sparkling) if grapes else None
    )
    return Kind(
        place=target.place,
        place_name=node["name"],
        path=places.above(target.place),
        colour=colour,
        is_sparkling=target.sparkling,
        sweetness=(target.wine and target.wine["sweetness"]) or "dry",
        grape=grapes[0] if len(grapes) == 1 else None,
        axes={a: style[a] if style else None for a in AXES},
        is_an_appellation=is_one,
    )
