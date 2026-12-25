"""What the person says they like, in their own words, and how near a wine comes to it: places, grapes and makers they name,
and how it should taste. Only what they say counts, never what they bought or were sent."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any

import duckdb
from rapidfuzz import fuzz

from .. import ontology, settings
from ..queries import rows
from ..taste import vocabulary
from . import AXES, MIDDLE, clean, config, explain, fit_of, plain_words, typical_style
from .colour import colours_named
from .dish import nothing
from .refusals import REFUSED, Item, meaning_of_name
from .rules import how_met, score_of
from .wishes import (
    BREAK,
    VINTAGE,
    Limits,
    Taste,
    Unclear,
    Wishes,
    called,
    read_parts,
    split_price,
    words_of,
)

_OTHER_END = {"high": "low", "low": "high"}


class Places:
    """The places on record, by their names and by what lies in what."""

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self.nodes = {n["appellation_id"]: n for n in rows(con, "SELECT * FROM dim_appellations")}
        self._by_name: dict[str, str] = {}
        for node_id, node in self.nodes.items():
            for name in map(ontology.normalise, (node["name"], *(node["aliases"] or []))):
                held = self._by_name.get(name)
                # Burgundy is the region, not the appellation of that name in it.
                if held is None or len(self.above(node_id)) < len(self.above(held)):
                    self._by_name[name] = node_id

    def above(self, node_id: str | None) -> list[str]:
        """The place and all it lies in, up to the country."""
        found: list[str] = []
        while node_id and node_id in self.nodes:
            found.append(node_id)
            node_id = self.nodes[node_id]["parent_id"]
        return found

    def styles(self, place: str) -> list[Mapping[str, Any]]:
        """How its wines taste, one style for each colour; of a region, the average of the places in it. Of a country none:
        they are too many."""
        node = self.nodes[place]
        own: list[Mapping[str, Any]] = [
            s for colour in node["colours"] or () if (s := typical_style(place, [], colour, None))
        ]
        if own or node["level"] not in ("region", "subregion"):
            return own
        by_colour: dict[str, list[Mapping[str, Any]]] = {}
        for other, below in self.nodes.items():
            if place in self.above(other):
                for colour in below["colours"] or ():
                    style = typical_style(other, [], colour, None)
                    if style and not style["is_sparkling"] and all(style[a] is not None for a in AXES):
                        by_colour.setdefault(colour, []).append(style)
        return [
            {
                "colour": colour,
                "is_sparkling": False,
                **{a: sum(s[a] for s in found) / len(found) for a in AXES},
            }
            for colour, found in by_colour.items()
        ]

    def akin(self, place: str) -> frozenset[str]:
        """The places beside it that have its name with something added, and its main grape: Chianti Classico for Chianti.
        In law they are two, but who says "Chianti" may mean either."""
        node, name = self.nodes[place], ontology.normalise(self.nodes[place]["name"])
        return frozenset(
            other
            for other, beside in self.nodes.items()
            if beside["parent_id"] == node["parent_id"]
            and ontology.normalise(beside["name"]).startswith(f"{name} ")
            and (beside["grapes"] or [None])[0] == (node["grapes"] or [""])[0]
        )

    def called(self, name: str) -> str | None:
        """None for a place that the tables don't have: they may have been built with another file of names."""
        known = (
            self._by_name.get(ontology.normalise(name)),
            ontology.resolve(name),
            ontology.place_meant(name),
        )
        return next((place for place in known if place in self.nodes), None)


@dataclass(frozen=True)
class Wine:
    """What is known of a wine that is compared with what they like."""

    producer: str | None
    vintage: int | None
    places: Sequence[str]  # its place and those above it
    grapes: Sequence[str]
    colour: str | None
    is_sparkling: bool
    axes: Mapping[str, float | None]


@dataclass(frozen=True)
class Named:
    """A place, a grape or a grape of a place by the name they gave it, and how such wines taste, once for each colour."""

    name: str
    place: str | None
    grape: str | None
    styles: tuple[Mapping[str, Any], ...]
    colour: str | None = None  # when they said which: "white Burgundy"
    akin: frozenset[str] = frozenset()  # places of nearly the same name

    def holds(self, wine: Wine) -> bool:
        if self.colour not in (None, wine.colour) or not (self.place or self.grape):
            return False
        return self.place in (None, *wine.places) and self.grape in (None, *wine.grapes)


@dataclass(frozen=True)
class Said:
    """One text about wine: what it names, how it says the wine tastes, and its words, in which a maker may be."""

    named: tuple[Named, ...] = ()
    refused: tuple[
        str, ...
    ] = ()  # the names they don't want; in a complaint, those they turn down altogether
    wishes: Wishes = Wishes()
    years: frozenset[int] = frozenset()
    words: frozenset[str] = frozenset()
    max_price: float | None = None
    not_by: frozenset[str] = frozenset()  # words behind a "not", in which a maker may be as well
    text: str = ""
    qualities: tuple[tuple[str, str], ...] = ()  # words such as "earthy", each with whether it is wanted
    others: frozenset[str] = frozenset()  # all words beside those that name a wish, a place or a grape

    @property
    def turned_down(self) -> list[str]:
        """The colours that a complaint is about as such: "I'm off reds" and a mere "reds", but not "the red was too heavy"."""
        is_bare = not (self.named or self.wishes.tastes or self.qualities)
        return [c for c, s in self.wishes.colours if s.is_dislike or s.meaning == REFUSED or is_bare]


@dataclass(frozen=True)
class Fit:
    """How near a wine comes to it. The points, 0 to 100, give the order and are never shown."""

    points: float
    reasons: list[str]
    cautions: list[str]
    near_to: str | None = None  # the wine they named that it is most like

    @property
    def said(self) -> str:
        return fit_of(self.points)


@dataclass(frozen=True)
class Liking:
    likes: Said = Said()
    less: Said = Said()
    known: str = "you named"  # how a wine, a place or a grape in `likes` is known, for the reasons

    @property
    def limits(self) -> Limits:
        """What their words rule out. A colour is only a wish when they also name a place that doesn't make it."""
        said, unwanted = self.likes.wishes.limits, self.less.wishes.limits
        colour = said.colour
        if colour and any(
            colour not in {s["colour"] for s in n.styles} for n in self.likes.named if n.styles
        ):
            colour = None
        return Limits(
            colour=colour,
            sparkling=False if said.sparkling is None and unwanted.sparkling is not None else said.sparkling,
            sweetness=said.sweetness or ("dry" if unwanted.sweetness not in (None, "dry") else None),
            not_sweetness=said.not_sweetness,
            leave_out=self.likes.refused,
            max_price_usd=self.likes.max_price,
            not_colours=(
                *said.not_colours,
                *self.less.turned_down,
            ),
        )

    @property
    def unclear(self) -> tuple[Unclear, ...]:
        """What may be a wish or a refusal."""
        return self.likes.wishes.unclear + self.less.wishes.unclear

    @property
    def tastes(self) -> tuple[Taste, ...]:
        """How it should taste. "Too oaky" about a wine they liked less asks for one that is not."""
        found = {t.axis: t for t in self.less.wishes.tastes}
        turned = {
            a: Taste(
                a,
                _OTHER_END[t.end],
                t.said.removeprefix("not ") if t.said.startswith("not ") else f"not {t.said}",
            )
            for a, t in found.items()
        }
        return tuple((turned | {t.axis: t for t in self.likes.wishes.tastes}).values())

    def __bool__(self) -> bool:
        """Whether there is anything to go by."""
        return bool(self.likes.named or self.tastes or self.likes.words or self.less.named)

    def fit(self, wine: Wine) -> Fit | None:
        """None when they said nothing that this wine can be compared by."""
        parts = [p for p in (self._by_name(wine), self._by_taste(wine)) if p]
        if not parts:
            return None
        points = sum(p.points for p in parts) / len(parts)
        fit = Fit(
            points,
            [r for p in parts for r in p.reasons],
            [c for p in parts for c in p.cautions],
            next((p.near_to for p in parts if p.near_to), None),
        )
        if said := self._liked_less(wine):
            return replace(
                fit, points=points - config()["liking"]["liked_less"], cautions=[said, *fit.cautions]
            )
        return fit

    def _by_name(self, wine: Wine) -> Fit | None:
        """By the maker, the place or the grape they named, else by how much it is like such wines."""
        return self._as_named(wine) or self._by_likeness(wine)

    def _as_named(self, wine: Wine) -> Fit | None:
        points = config()["liking"]
        if wine.producer and names_maker(self.likes.words, wine.producer):
            return Fit(points["maker"], [f"By {clean(wine.producer, 60)}, whom {self.known}."], [])
        for named in self.likes.named:
            if named.holds(wine):
                if named.place and not named.grape:
                    return Fit(points["place"], [f"From {named.name}, which {self.known}."], [])
                return Fit(
                    points["place" if named.place else "grape"],
                    [f"{_a(named.name)[0].upper()}{_a(named.name)[1:]}, which {self.known}."],
                    [],
                )
        akin = next((n for n in self.likes.named if not n.akin.isdisjoint(wine.places)), None)
        return Fit(points["akin"], [f"Much like the {akin.name} that {self.known}."], []) if akin else None

    def _by_likeness(self, wine: Wine) -> Fit | None:
        near = [(likeness(wine, s), n, s) for n in self.likes.named for s in n.styles]
        best = max(((p, n, s) for p, n, s in near if p is not None), key=lambda x: x[0], default=None)
        if best is None:
            return self._elsewhere(wine)
        points_of_it, named, style = best
        alike, differs = explain(style, wine.axes, wine.colour)
        if points_of_it < config()["pairing"]["poor_below"]:
            return Fit(
                points_of_it, [], [f"Not much like {_a(named.name)}{f': {differs}' if differs else ''}."]
            )
        but = f"; {differs}" if differs else ""
        said = [f"Like {_a(named.name)}: {', '.join(alike)}{but}."] if alike else []
        return Fit(points_of_it, said, [], named.name)

    def _elsewhere(self, wine: Wine) -> Fit | None:
        """Outside every country they named, whose wines are too many to have one taste."""
        named = [n.name for n in self.likes.named if n.place and not n.styles]
        if not named or not wine.places:
            return None
        return Fit(config()["liking"]["elsewhere"], [], [f"Not from {' or '.join(named)}."])

    def _by_taste(self, wine: Wine) -> Fit | None:
        score = score_of(wine.axes, nothing(), self.tastes) if self.tastes else None
        if score is None:
            return None
        met, least = (
            [(how_met(t, wine.axes), t.said) for t in self.tastes if wine.axes.get(t.axis) != MIDDLE],
            config()["pairing"]["reason_from"],
        )
        yes, no = [said for m, said in met if m >= least], [said for m, said in met if m <= -least]
        soft = soft_year(wine, self.tastes)
        return Fit(
            score.points - (config()["liking"]["soft_year"] if soft else 0),
            [f"As you like it: such wines are usually {', '.join(yes)}."] if yes else [],
            [*_not_so(no), *([soft] if soft else [])],
        )

    def _liked_less(self, wine: Wine) -> str | None:
        said = self.less
        by_maker = bool(wine.producer) and names_maker(said.words, wine.producer or "")
        places = [n for n in said.named if n.holds(wine)]
        if said.years and wine.vintage not in said.years:
            return None
        if not (by_maker or places or (said.years and not said.named)):
            return None
        what = " ".join(
            [
                *([str(wine.vintage)] if said.years else []),
                *([clean(wine.producer, 60)] if by_maker else []),
                *(n.name for n in places[:1]),
            ]
        )
        return f"You liked {what} less."


def as_wine(bottle: Mapping[str, Any], places: Places) -> Wine:
    """One at home, as cellar.bottles has it."""
    return Wine(
        bottle["producer"],
        bottle["vintage"],
        places.above(bottle["appellation_id"]),
        bottle["grapes"] or [],  # the stated ones only: a reason may say "A Merlot, which you named."
        bottle["colour"],
        bottle["is_sparkling"],
        {a: bottle[a] for a in AXES},
    )


def _not_so(wanted: Sequence[str]) -> Iterator[str]:
    """What it is probably not of what they want: "crisp", "not too heavy", "no oak"."""
    refusals = [said for said in wanted if said.startswith(("not ", "no "))]
    if some := [said for said in wanted if said not in refusals]:
        yield f"By its kind it is hardly {' or '.join(some)}."
    if refusals:
        yield f"By its kind it is rather the opposite of what you want: {', '.join(refusals)}."


def soft_year(wine: Wine, tastes: Iterable[Taste]) -> str | None:
    """What is on record against a crisp wine of that year. Of most years nothing is."""
    wants_it_crisp = any((t.axis, t.end) == ("acidity", "high") for t in tastes)
    chart = ontology.vintage_chart(next(iter(wine.places), None), wine.colour, wine.vintage)
    if not (wants_it_crisp and chart and chart.get("acidity") == "low"):
        return None
    note, source = (str(chart[k]).rstrip(".") for k in ("note", "source"))
    return f"{wine.vintage} speaks against it there: {note[0].lower()}{note[1:]} ({source[0].lower()}{source[1:]})."


def likeness(wine: Wine, style: Mapping[str, Any]) -> float | None:
    """How near a wine tastes to a style, in the points of a Fit. None when either is not known on every axis."""
    apart = [abs(a - b) for x in AXES if (a := style[x]) is not None and (b := wine.axes.get(x)) is not None]
    if len(apart) < len(AXES):
        return None
    points = config()["liking"]
    is_other = wine.colour not in (None, style["colour"]) or wine.is_sparkling != style["is_sparkling"]
    return float(
        points["alike"] - points["per_step"] * sum(apart) / len(AXES) - is_other * points["other_kind"]
    )


def read(
    places: Places, likes: str | None, liked_less: str | None = None, colour: str | None = None
) -> tuple[Liking, list[str]]:
    """What the two texts say, and what of the first can't be followed or is left open. `colour` is one that was asked for
    besides them."""
    rest, price, remarks = split_price(likes or "")
    (said,) = _said(rest, places, whole)
    named, asks = _of_one_colour(said.named, said.wishes.limits.colour or colour)
    if len([look for look in said.wishes.looks if look[0] == "colour"]) > 1:
        asks = []  # "red or white Burgundy" is both
    (less,) = _said(split_price(liked_less or "")[0], places, whole, is_complaint=True)
    less = replace(less, words=less.words | less.not_by | said.not_by)
    liking = Liking(replace(said, named=named, max_price=price), less)
    return liking, [*remarks, *(u.question for u in liking.unclear), *asks]


def clauses(text: str, places: Places, *, is_complaint: bool = False) -> list[Said]:
    """Each part of a text by itself, since the colour of one wine is not that of the next. What a "not" in one part says of
    another holds all the same."""
    return _said(split_price(text)[0], places, _between_joints, is_complaint=is_complaint)


def whole(words: Sequence[str]) -> list[range]:
    return [range(len(words))]


def _between_joints(words: Sequence[str]) -> list[range]:
    joints = {BREAK, *settings.ontology("wine_wishes")["joining"]}
    ends = [-1, *(i for i, w in enumerate(words) if w in joints), len(words)]
    return [range(a + 1, b) for a, b in pairwise(ends) if b > a + 1]


def _said(
    text: str, places: Places, in_parts: Callable[[Sequence[str]], list[range]], *, is_complaint: bool = False
) -> list[Said]:
    words = words_of(text)
    matching = config()["matching"]
    plain = {*matching["generic_words"], *matching["wine_words"]}  # "white" is no name of a blend

    def is_a_wine(name: str) -> bool:
        return not plain.issuperset(name.split()) and bool(places.called(name) or ontology.grape_meant(name))

    parts = in_parts(words)
    read_so = read_parts(words, parts, is_a_wine, _is_a_quality, is_complaint=is_complaint)
    return [
        _said_in(words, part, wishes, places, is_complaint=is_complaint)
        for part, wishes in zip(parts, read_so, strict=True)
    ]


def _said_in(
    words: Sequence[str], part: range, wishes: Wishes, places: Places, *, is_complaint: bool
) -> Said:
    unknown = {
        i: words[i] for i in part if i not in wishes.used and i not in wishes.places and words[i] != BREAK
    }
    generic = {*config()["matching"]["generic_words"], *_small_words()}
    makers = {i for i, w in unknown.items() if len(w) > 2 and w not in generic and not w.isdigit()}
    not_by = {
        i for i in makers if (wishes.qualities.get(i) or meaning_of_name(words, i, wishes.items)) == REFUSED
    }
    named = dict.fromkeys((*wishes.limits.only, *wishes.wines, *wishes.names))
    refused = (*wishes.limits.leave_out, *wishes.refused_names, *wishes.refused_wines, *wishes.disliked)
    meant = [_named(name, places) for name in dict.fromkeys((*named, *(refused if is_complaint else ())))]
    return Said(
        _joined(meant, words, wishes.items, places),
        tuple(_named(name, places).name for name in dict.fromkeys(refused)),
        wishes,
        frozenset(int(w) for w in unknown.values() if VINTAGE.fullmatch(w)),
        frozenset(words[i] for i in makers - not_by),
        not_by=frozenset(words[i] for i in not_by),
        text=" ".join(words[i] for i in part),
        qualities=tuple((words[i], meaning) for i, meaning in wishes.qualities.items()),
        others=frozenset(words[i] for i in part if i not in wishes.said_at) - {BREAK},
    )


def _is_a_quality(word: str) -> bool:
    return vocabulary.term_id("word", word) is not None


def _small_words() -> Iterable[str]:
    file = settings.ontology("wine_wishes")
    of_refusals = (file["refusals"][k] for k in ("contractions", "passed_over", "copulas"))
    listed = (settings.ontology("food_pairing_rules")["ignored"], file["passed_over"], *of_refusals)
    return [w for phrases in listed for p in phrases for w in p.split()]


def _named(name: str, places: Places) -> Named:
    place, grape = places.called(name), ontology.grape_meant(name)
    if place:
        return Named(
            places.nodes[place]["name"], place, None, tuple(places.styles(place)), akin=places.akin(place)
        )
    style = typical_style(None, [grape] if grape else [], None, None)
    return Named(called(name).title(), None, grape, (style,) if style else ())


def _joined(
    named: Sequence[Named], words: Sequence[str], items: Sequence[Item], places: Places
) -> tuple[Named, ...]:
    """A "Napa Cabernet" and a "Pinot Noir from Oregon" are one kind of wine each. Read as a place and a grape, any wine of
    the place would do, and the grape from anywhere."""
    found = [
        (_named(called(" ".join(words[i.start : i.end])), places), i) for i in items if i.trait == "name"
    ]
    for (one, a), (other, b) in pairwise(found):
        place, grape = (one, other) if one.place else (other, one)
        between = [] if one.place else ["from"]
        if place.place and grape.grape and place in named and list(words[a.end : b.start]) == between:
            style = typical_style(place.place, [grape.grape], None, None)
            both = Named(
                f"{place.name} {grape.name}", place.place, grape.grape, (style,) if style else grape.styles
            )
            named = [both if n == place else n for n in named if n.grape != grape.grape or n.place]
    return tuple(named)


def _of_one_colour(named: Sequence[Named], said: str | None) -> tuple[tuple[Named, ...], list[str]]:
    """The styles of the colour they mean: the one they say, else the one that all the places they name make. "Chablis and
    Saint-Romain" are two white wines. When that leaves it open, what to ask."""
    made = [{s["colour"] for s in n.styles} for n in named if n.styles]
    meant = {said} if said else set.intersection(*made) if made else set()
    kept = tuple(
        replace(n, styles=tuple(s for s in n.styles if s["colour"] in meant) or n.styles) for n in named
    )
    asks = [n for n in kept if len(n.styles) > 1]
    if not asks:
        return kept, []
    colours = colours_named([s["colour"] for s in asks[0].styles])
    return kept, [f"{asks[0].name} is made in {colours}: which do you mean?"]


def _a(name: str) -> str:
    return f"{'an' if name[0] in 'AEIOUÉ' else 'a'} {name}"


def may_name_maker(words: Set[str], producer: str) -> bool:
    """Whether any word that tells this maker from others is among those of the text: enough to leave a maker out."""
    generic = config()["matching"]["generic_words"]
    return any(len(w) > 3 and w in words for w in plain_words(producer) if w not in generic)


def names_maker(words: Iterable[str], producer: str) -> bool:
    """Whether every word that tells this maker from others is among the words of the text. Initials are left out as often
    as not."""
    matching = config()["matching"]
    telling = [w for w in plain_words(producer) if w not in matching["generic_words"] and len(w) > 1]
    return any(len(w) > 3 for w in telling) and all(
        any(fuzz.ratio(w, x) >= matching["producer"] for x in words) for w in telling
    )
