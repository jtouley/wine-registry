"""What a label stands for: its place, its grapes and its colour, how such a wine tastes, and the same wine among the
outside ones. A shelf holds a hundred labels, so the tables are read once for all of them."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

import duckdb

from .. import contracts, ontology, settings
from ..queries import rows
from . import AXES, clean, config, known_producers, plain_words, price_today_sql, typical_style
from .liking import Places, Wine
from .one_wine import (
    NV,
    Doubt,
    Kind,
    Traits,
    compare,
    differ_in,
    in_words,
    same_words,
    traits,
    up_to_the_appellation,
)
from .reference import says_sparkling, says_unoaked
from .wishes import VINTAGE

_IN_THE_NAME = ("cuvee", "classification")  # beside the place


@dataclass
class Bottle:
    """One label, with what the ontology and the outside wines add to it."""

    label: Mapping[str, Any]
    line: str
    appellation_id: str | None
    places: list[str]  # its node and all it lies in
    path: list[dict[str, Any]]  # its node and those above it, up to the appellation
    grapes: list[str]
    colour: str | None
    is_colour_stated: bool  # on the label or the tag, or the place makes no other
    sparkling: bool | None  # None when nothing on the label says
    vintage: int | None
    tags: list[float] = field(default_factory=list)  # every price it has on this shelf
    reviews: list[dict[str, Any]] = field(default_factory=list)  # the same wine, any vintage
    offers: list[dict[str, Any]] = field(default_factory=list)  # the same
    kin: list[dict[str, Any]] = field(
        default_factory=list
    )  # the maker's other wines of its place, level and colour
    of_the_place: list[float] = field(
        default_factory=list
    )  # what such wines cost, of any maker, from the cheapest
    style: dict[str, Any] | None = None
    axes: dict[str, float | None] = field(default_factory=dict)
    is_tasted: bool = False  # the axes come from notes on this wine, not from its place and grape
    remarks: list[str] = field(default_factory=list)

    @property
    def tag(self) -> float | None:
        return min(self.tags, default=None)

    @property
    def producer(self) -> str | None:
        return self.label.get("producer")

    @property
    def is_sparkling(self) -> bool:
        return bool(self.sparkling or (self.style and self.style["is_sparkling"]))

    @property
    def _is_of_a_sparkling_place(self) -> bool:
        """Whether the place makes no still wine, by the rule of dbt's int_wine_traits. Nobody writes that on a Champagne."""
        colours = contracts.enum("dim_wines", "colour")
        styles = [s for c in colours if (s := ontology.style(self.appellation_id, [], c))]
        return bool(styles) and all(s["is_sparkling"] for s in styles)

    @property
    def is_readable(self) -> bool:
        return bool(self.producer or self.label.get("appellation_label") or self.label.get("grapes"))

    def as_wine(self) -> Wine:
        return Wine(
            self.producer, self.vintage, self.places, self.grapes, self.colour, self.is_sparkling, self.axes
        )

    def traits(self, places: Places) -> Traits:
        """What tells whether it is another wine."""
        label, named = self.label, self.label.get("grapes") or []
        known = [ontology.grape_id(name) for name in named]
        return traits(
            places,
            {
                **{k: label.get(k) for k in ("producer", *_IN_THE_NAME, "appellation_label", "sweetness")},
                "appellation_id": self.appellation_id,
                "region": label.get("region_label"),
                "country": label.get("country_label"),
            },
            colour=self.colour,
            is_colour_stated=self.is_colour_stated,
            is_sparkling=self.is_sparkling or self._is_of_a_sparkling_place,
            year=self.vintage or (NV if label.get("is_nv") else None),
            grapes=[g for g in dict.fromkeys(known) if g],
            grape_names=named,
            has_unknown_grape=None in known,
        )


def bottles(
    con: duckdb.DuckDBPyConnection, labels: Sequence[Mapping[str, Any]], places: Places
) -> list[Bottle]:
    """The wines on the labels, each once, with all that is known of them. What is not wine is left out."""
    found = _once_each([_identified(label, places) for label in labels if not label.get("not_wine")], places)
    _find_elsewhere(con, found)
    _find_prices_of_the_place(con, found)
    for bottle in found:
        _find_structure(bottle)
        if bottle.axes and says_unoaked(str(bottle.label.get("cuvee") or "")):
            bottle.axes["oak_level"] = 0
    return found


def _once_each(bottles: Sequence[Bottle], places: Places) -> list[Bottle]:
    """A wine that is on two photos, or has two tags, is one, whichever photo came first. A label that leaves something out
    is one with another only when no second wine of the shelf fits it too."""
    seen = [(b, b.traits(places)) for b in bottles]
    doubts = {
        (i, j): found
        for (i, (a, x)), (j, (b, y)) in combinations(enumerate(seen), 2)
        if a.vintage == b.vintage and (found := compare(x, y)) is not None
    }
    wine = list(range(len(bottles)))  # for each label the first that is of the same wine
    for (i, j), why in doubts.items():
        if _is_one(i, j, {d.kind for d in why}, doubts):
            wine = [wine[i] if w == wine[j] else w for w in wine]
    once: list[Bottle] = []
    for first in dict.fromkeys(wine):
        of_it = [bottles[i] for i, w in enumerate(wine) if w == first]
        bottle = max(of_it, key=_how_much_it_says)
        bottle.tags = sorted({t for b in of_it for t in b.tags})
        once.append(bottle)
    _tell_apart(once, places)
    return once


type _Doubts = Mapping[tuple[int, int], Sequence[Doubt]]


def _is_one(i: int, j: int, why: Collection[Kind], doubts: _Doubts) -> bool:
    if Kind.MAYBE_ANOTHER in why:
        return False
    silent = {Kind.FIRST_SAYS_LESS: i, Kind.SECOND_SAYS_LESS: j}
    return all(_fits_one_wine(label, doubts) for kind, label in silent.items() if kind in why)


def _fits_one_wine(label: int, doubts: _Doubts) -> bool:
    """Whether all that a label can be the same as can be one wine among themselves."""
    fitting = sorted({label}.union(*(pair for pair in doubts if label in pair)))
    among_them = [doubts.get(pair) for pair in combinations(fitting, 2)]
    return all(d is not None and all(x.kind != Kind.MAYBE_ANOTHER for x in d) for d in among_them)


def _how_much_it_says(bottle: Bottle) -> tuple[int, str]:
    """The fullest label stands for the wine; the text decides between two, so that their order does not."""
    stated = {k: v for k, v in bottle.label.items() if v not in (None, [], "")}
    return len(stated), json.dumps(stated, sort_keys=True, default=str)


def _tell_apart(bottles: Sequence[Bottle], places: Places) -> None:
    """Two wines of one name get what tells them apart in their line, such as the grape."""
    lines = Counter(b.line for b in bottles)
    for line in [line for line, count in lines.items() if count > 1]:
        alike = [(b, b.traits(places)) for b in bottles if b.line == line]
        about = differ_in([wine for _, wine in alike])
        for bottle, wine in alike:
            if more := in_words(wine, about, unknown=False):
                bottle.line = f"{line}, {clean(more)}"


# --- what the label says --------------------------------------------------------------------------------------------


def _identified(label: Mapping[str, Any], places: Places) -> Bottle:
    remarks: list[str] = []
    vintage = _vintage(label, remarks)
    name = label.get("appellation_label")
    appellation_id = ontology.resolve(name, label.get("cuvee")) if name else None
    above = places.above(appellation_id)
    path = up_to_the_appellation([places.nodes[p] for p in above])
    grapes = _grapes(label, path)
    price = label.get("shelf_price_usd")
    colour = _colour(label, path, remarks) or _only_colour(path, grapes)
    return Bottle(
        label=label,
        line=_line(label, vintage),
        appellation_id=appellation_id,
        places=above,
        path=path,
        grapes=grapes,
        colour=colour,
        is_colour_stated=colour is not None,
        sparkling=_is_sparkling(label),
        vintage=vintage,
        tags=[] if price is None else [float(price)],
        remarks=remarks,
    )


def _vintage(label: Mapping[str, Any], remarks: list[str]) -> int | None:
    """The year of the bottle, else that of the tag."""
    on_bottle, on_tag = label.get("vintage"), label.get("tag_vintage")
    if on_bottle and on_tag and on_bottle != on_tag:
        remarks.append(f"The tag says {on_tag}, the bottle {on_bottle}: this goes by the bottle.")
    elif on_tag and not on_bottle:
        remarks.append(f"The year {on_tag} is from the tag.")
    return on_bottle or on_tag


def _line(label: Mapping[str, Any], vintage: int | None) -> str:
    """What was read, in one line. A doubt about the year stays with it, since the line is what gets passed on."""
    names = [label.get(k) for k in ("producer", "appellation_label", "cuvee")]
    line = clean(" ".join(str(n) for n in names if n)) or clean(" ".join(label.get("grapes") or []))
    if vintage and line and label.get("legibility") == "poor":
        return f"{vintage}? {line} (hard to read: check the year on the bottle)"
    return f"{vintage or ''} {line}".strip() or "Unreadable label"


def _grapes(label: Mapping[str, Any], path: Sequence[Mapping[str, Any]]) -> list[str]:
    """Those on the label, else the one of the appellation when it leaves no choice: a list of authorised grapes is not this
    wine's blend."""
    named = [g for g in map(ontology.grape_id, label.get("grapes") or []) if g]
    own: list[str] = next((n["grapes"] for n in path if n["grapes"]), [])
    return named or (list(own) if len(own) == 1 else [])


def _colour(label: Mapping[str, Any], path: Sequence[Mapping[str, Any]], remarks: list[str]) -> str | None:
    if said := label.get("colour") or _said_colour(label, path):
        return str(said)
    if on_tag := label.get("tag_colour"):
        remarks.append("Its colour is from the tag or the sign over the shelf.")
    return on_tag


def made_in(path: Sequence[Mapping[str, Any]]) -> list[str]:
    """The colours its place makes."""
    return next((n["colours"] for n in path if n["colours"]), [])


def _said_colour(label: Mapping[str, Any], path: Sequence[Mapping[str, Any]]) -> str | None:
    """The colour a word of the label names, by the rule of dbt's int_wine_traits: behind the place any does ("Sancerre
    Blanc"), in the wine's own name only one the place makes, and not a rose without its accent: that is a flower."""
    words = settings.ontology("name_normalisation")["colour_words"].values()
    written = {(ontology.normalise(w), c) for by_colour in words for c, ws in by_colour.items() for w in ws}
    made, named = made_in(path), " ".join(str(label.get(k) or "") for k in _IN_THE_NAME)

    def told(text: str) -> set[str]:
        return {colour for word, colour in written if f" {word} " in f" {ontology.normalise(text)} "}

    behind = told(str(label.get("appellation_label") or ""))
    own = {c for c in told(named) if (not made or c in made) and (c != "rose" or "rosé" in named.lower())}
    return next((found.pop() for found in (behind, own) if len(found) == 1), None)


def _only_colour(path: Sequence[Mapping[str, Any]], grapes: Sequence[str]) -> str | None:
    """The one colour the appellation makes. Not of grapes of another colour: then the place or the grapes were misread,
    and neither tells. A rosé is made of either."""
    made = made_in(path)
    if len(made) != 1:
        return None
    theirs = {s["colour"] for g in grapes if (s := ontology.style(None, [g], None))}
    return made[0] if made[0] == "rose" or len(theirs) != 1 or theirs == {made[0]} else None


def _is_sparkling(label: Mapping[str, Any]) -> bool | None:
    """True when the label or one of its words says so. A reading of False is no proof that the wine is still."""
    named = " ".join(str(label.get(k) or "") for k in ("appellation_label", *_IN_THE_NAME))
    return True if label.get("is_sparkling") or says_sparkling(named) else None


# --- the same wine elsewhere ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Compared:
    """The words that make no difference between two names, and those of a rosé."""

    generic: frozenset[str]
    rose: frozenset[str]

    def rest(self, text: str, others: Collection[str]) -> set[str]:
        """The words of a name that tell the wine, without its maker, vintage, grape and colour."""
        words = ontology.normalise(text).split()
        return {w for w in words if w not in self.generic and w not in others and not VINTAGE.fullmatch(w)}

    def is_rose(self, text: str) -> bool:
        return not self.rose.isdisjoint(plain_words(text))


def _find_elsewhere(con: duckdb.DuckDBPyConnection, found: Sequence[Bottle]) -> None:
    """Fill in the reviews and offers of each wine, whatever their vintage, and those of its maker's wines beside it."""
    names = rows(
        con,
        "SELECT producer FROM dim_reference_wines WHERE producer IS NOT NULL"
        " UNION SELECT producer FROM dim_vivino_wines WHERE producer IS NOT NULL",
    )
    makers = known_producers({b.producer for b in found if b.producer}, [n["producer"] for n in names])
    theirs = sorted({name for names in makers.values() for name in names})
    reviews = _by_producer(
        rows(
            con,
            f"SELECT *, {price_today_sql()} AS price_today FROM dim_reference_wines"
            " WHERE list_contains(?::VARCHAR[], producer) ORDER BY reference_id",
            [theirs],
        )
    )
    offers = _by_producer(
        rows(
            con,
            "SELECT * FROM dim_vivino_wines WHERE list_contains(?::VARCHAR[], producer) ORDER BY fetched_at DESC, vivino_key",
            [theirs],
        )
    )
    matching = config()["matching"]
    compared = _Compared(
        frozenset((*matching["generic_words"], *matching["wine_words"])), frozenset(matching["rose_words"])
    )
    for bottle in found:
        same = makers.get(bottle.producer or "", [])
        _find_same_wine(bottle, [r for m in same for r in reviews.get(m, [])], compared)
        named = [
            (o, f"{o['name']} {o['region'] or ''}", o["grapes"]) for m in same for o in offers.get(m, [])
        ]
        bottle.offers = sorted(
            (
                o
                for o, name, grapes in named
                if _is_named_alike(bottle, name, o["producer"], grapes, compared)
            ),
            key=lambda o: o["vintage"] != bottle.vintage,
        )
        if bottle.colour is None:
            _settle_colour(bottle)
        if not bottle.grapes and len({r["variety"] for r in bottle.reviews}) > 1:
            # The label names no grape, so nothing tells which of the maker's wines it is.
            bottle.kin, bottle.reviews = [*bottle.kin, *bottle.reviews], []


def _by_producer(found: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    by_producer: dict[str, list[dict[str, Any]]] = {}
    for row in found:
        by_producer.setdefault(row["producer"], []).append(row)
    return by_producer


def _find_same_wine(bottle: Bottle, reviews: Iterable[dict[str, Any]], compared: _Compared) -> None:
    here = _names_of_the_place(bottle)
    level = _level(_name_of(bottle))
    for review in reviews:
        if not _agrees(bottle, review["colour"], review["grape_id"], review["variety"]):
            continue
        title = f"{review['title']} {review['appellation_label'] or ''}"
        if _is_named_alike(bottle, title, review["producer"], [review["variety"]], compared):
            bottle.reviews.append(review)
        elif ontology.normalise(review["appellation_label"] or "") in here and _level(title) == level:
            bottle.kin.append(review)


def _find_prices_of_the_place(con: duckdb.DuckDBPyConnection, found: Sequence[Bottle]) -> None:
    """The prices of its place, level, colour and grape. The tables don't know a wine that sparkles, so it gets none."""
    wanted = [b for b in found if b.path and not b.sparkling]
    names = {i: _names_of_the_place(b) for i, b in enumerate(wanted)}
    here = set().union(*names.values())
    labels = [
        row["label"]
        for row in rows(
            con,
            "SELECT DISTINCT appellation_label AS label FROM dim_reference_wines WHERE price_usd IS NOT NULL",
        )
        if ontology.normalise(row["label"] or "") in here
    ]
    prices = rows(
        con,
        "SELECT appellation_label AS label, title, colour, grape_id, variety,"
        f" {price_today_sql()} AS price_today FROM dim_reference_wines"
        " WHERE price_usd IS NOT NULL AND corpus <> 'vivino' AND list_contains(?::VARCHAR[], appellation_label)",
        [labels],
    )
    for i, bottle in enumerate(wanted):
        level = _level(_name_of(bottle))
        bottle.of_the_place = sorted(
            p["price_today"]
            for p in prices
            if ontology.normalise(p["label"]) in names[i]
            and _level(f"{p['title']} {p['label']}") == level
            and _agrees(bottle, p["colour"], p["grape_id"], p["variety"])
        )


def _names_of_the_place(bottle: Bottle) -> set[str]:
    return {ontology.normalise(n) for node in bottle.path for n in (node["name"], *node["aliases"])}


def _name_of(bottle: Bottle) -> str:
    return " ".join(str(bottle.label.get(k) or "") for k in ("appellation_label", *_IN_THE_NAME))


def _level(name: str) -> str | None:
    """Premier or grand cru, when the name says so."""
    tiers = map(ontology.normalise, settings.ontology("name_normalisation")["cru_words"])
    return next((tier for tier in tiers if f" {tier} " in f" {ontology.normalise(name)} "), None)


def _settle_colour(bottle: Bottle) -> None:
    """Take the colour of nearly all reviews; when the producer makes it in several, the reviews are of no use."""
    colours = Counter(r["colour"] for r in bottle.reviews if r["colour"])
    if not colours:
        return
    colour, count = colours.most_common(1)[0]
    if count >= config()["matching"]["colour_majority"] * colours.total():
        bottle.colour = colour
        bottle.reviews = [r for r in bottle.reviews if r["colour"] in (colour, None)]
        bottle.kin = [r for r in bottle.kin if r["colour"] in (colour, None)]
    else:
        bottle.reviews, bottle.offers, bottle.kin = [], [], []


def _agrees(bottle: Bottle, colour: str | None, grape_id: str | None, variety: str | None) -> bool:
    """False when both sides give a colour, or a single grape, and they differ."""
    if colour and bottle.colour and colour != bottle.colour:
        return False
    if len(bottle.grapes) != 1 or not variety:
        return True
    if grape_id:
        return grape_id == bottle.grapes[0]
    # A grape the ontology doesn't have, or a blend: the same only if the label names all of it.
    named = {w for g in bottle.label.get("grapes") or [] for w in plain_words(g)}
    return not named or named >= set(plain_words(variety)) - set(config()["matching"]["wine_words"])


def _is_named_alike(
    bottle: Bottle, name: str, producer: str, grapes: Iterable[str | None], compared: _Compared
) -> bool:
    """Whether two names are one wine once producer, vintage, grape and colour are taken out of both."""
    wanted = " ".join(str(bottle.label.get(k) or "") for k in ("appellation_label", "cuvee"))
    if compared.is_rose(name) != (bottle.colour == "rose" or compared.is_rose(wanted)):
        return False
    taken = {
        w
        for text in (bottle.producer, producer, *(bottle.label.get("grapes") or []), *grapes)
        for w in (*ontology.normalise(text or "").split(), *plain_words(text or ""))
    }
    return same_words(compared.rest(wanted, taken), compared.rest(name, taken))


# --- how it tastes --------------------------------------------------------------------------------------------------


def _find_structure(bottle: Bottle) -> None:
    """The axes: from reviews of the wine, or those of its style with Vivino's profile of the wine over them. The colour
    too, when nothing but its grapes tells it."""
    colours = {r["colour"] for r in bottle.reviews if r["colour"]}
    style = typical_style(bottle.appellation_id, bottle.grapes, bottle.colour, bottle.sparkling)
    if style:
        bottle.style, bottle.colour = style, bottle.colour or style["colour"]
    # A row without words has the structure of its grape and nothing of its own.
    described = [r for r in bottle.reviews if r["note_text"] and r["structure_vector"] is not None]
    if described and len(colours) < 2 and not (bottle.sparkling and _is_of_a_still_grape(described)):
        bottle.axes = {a: sum(r[a] for r in described) / len(described) for a in AXES}
        bottle.is_tasted = True
        return
    if style:
        bottle.axes = {a: style[a] for a in AXES}
        profile = next((o for o in bottle.offers if o["acidity"] is not None), {})
        bottle.axes |= {a: profile[a] for a in ("acidity", "body", "tannin") if profile.get(a) is not None}


def _is_of_a_still_grape(reviews: Iterable[Mapping[str, Any]]) -> bool:
    """The reference tables don't know that a wine sparkles: they give a sparkling Chardonnay the still one's structure."""
    return not any(typical_style(None, [r["grape_id"]], None, True) for r in reviews if r["grape_id"])
