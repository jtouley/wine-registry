"""What a label stands for: its place, its grapes and its colour, how such a wine tastes, and the same wine among the
outside ones. A shelf holds a hundred labels, so the tables are read once for all of them."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import duckdb
from rapidfuzz import fuzz

from .. import ontology, settings
from ..queries import rows
from . import AXES, clean, config, known_producers, plain_words, price_today_sql, typical_style
from .liking import Places, Wine
from .reference import may_be_sweet, said_sweetness, says_sparkling
from .wishes import VINTAGE

_IN_THE_NAME = ("cuvee", "classification")  # beside the place
_USUAL_ML = 750  # the size that prices are for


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
    def price_for_750(self) -> float | None:
        """What its cheapest tag comes to for a bottle of the usual size, so that a half bottle isn't the cheaper one."""
        return self.tag and self.tag * _USUAL_ML / (self.other_size or _USUAL_ML)

    @property
    def other_size(self) -> int | None:
        """In ml, when it is no bottle of the size that prices are for."""
        size = self.label.get("bottle_ml")
        return int(size) if size and size != _USUAL_ML else None

    @property
    def producer(self) -> str | None:
        return self.label.get("producer")

    @property
    def stated_grapes(self) -> set[str]:
        """Their ids, or the name of one that the ontology doesn't know."""
        return {
            ontology.grape_id(name) or ontology.normalise(name) for name in self.label.get("grapes") or []
        }

    @property
    def is_sparkling(self) -> bool:
        return bool(self.sparkling or (self.style and self.style["is_sparkling"]))

    @property
    def sweetness(self) -> str | None:
        return self.label.get("sweetness") or said_sweetness(self.line)

    @property
    def is_dry_or_sweet(self) -> bool:
        """Whether such wines are made both ways, and nothing on the label tells which this is."""
        return self.sweetness is None and may_be_sweet(self.line)

    @property
    def is_readable(self) -> bool:
        return bool(self.producer or self.label.get("appellation_label") or self.label.get("grapes"))

    def as_wine(self) -> Wine:
        return Wine(
            self.producer, self.vintage, self.places, self.grapes, self.colour, self.is_sparkling, self.axes
        )


def bottles(
    con: duckdb.DuckDBPyConnection, labels: Sequence[Mapping[str, Any]], places: Places
) -> list[Bottle]:
    """The wines on the labels, each once, with all that is known of them. What is not wine is left out."""
    found = _once_each([_identified(label, places) for label in labels if not label.get("not_wine")])
    _find_elsewhere(con, found)
    _find_prices_of_the_place(con, found)
    for bottle in found:
        _find_structure(bottle)
    return found


def _once_each(bottles: Sequence[Bottle]) -> list[Bottle]:
    """A wine that is on two photos, or has two tags, is one."""
    makers = {b.producer for b in bottles if b.producer}
    kin = known_producers(makers, makers)
    found: list[Bottle] = []
    for bottle in bottles:
        same = next((b for b in found if _is_same_wine(b, bottle, kin)), None)
        if same:
            same.tags += [t for t in bottle.tags if t not in same.tags]
        else:
            found.append(bottle)
    return found


def _is_same_wine(a: Bottle, b: Bottle, kin: Mapping[str, Sequence[str]]) -> bool:
    """The same maker, place, wine and vintage, however each is spelled."""
    if not a.producer or not b.producer or b.producer not in kin.get(a.producer, ()):
        return False
    if (a.vintage, a.other_size) != (b.vintage, b.other_size) or len({a.colour, b.colour} - {None}) > 1:
        return False
    if same_grapes(a.stated_grapes, b.stated_grapes) is False:
        return False
    place, other = (ontology.normalise(str(x.label.get("appellation_label") or "")) for x in (a, b))
    is_same_place = place == other or (a.appellation_id is not None and a.appellation_id == b.appellation_id)
    return is_same_place and same_words(*(set(plain_words(str(x.label.get("cuvee") or ""))) for x in (a, b)))


# --- what the label says --------------------------------------------------------------------------------------------


def _identified(label: Mapping[str, Any], places: Places) -> Bottle:
    remarks: list[str] = []
    vintage = _vintage(label, remarks)
    name = label.get("appellation_label")
    appellation_id = ontology.resolve(name, label.get("cuvee")) if name else None
    above = places.above(appellation_id)
    path = _up_to_the_appellation([places.nodes[p] for p in above])
    grapes = _grapes(label, path)
    price, before = label.get("shelf_price_usd"), label.get("regular_price_usd")
    if price and before and before > price:
        remarks.append(f"On sale, from ${before:.2f}.")
    found = Bottle(
        label=label,
        line=_line(label, vintage),
        appellation_id=appellation_id,
        places=above,
        path=path,
        grapes=grapes,
        colour=_colour(label, path, remarks) or _only_colour(path, grapes),
        sparkling=_is_sparkling(label),
        vintage=vintage,
        tags=[] if price is None else [float(price)],
        remarks=remarks,
    )
    if found.other_size:
        found.line += f" ({found.other_size} ml)"
    return found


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


def same_grapes(one: set[str], other: set[str]) -> bool | None:
    """Whether two wines are of the same grapes. None where that isn't known: one of them states none, or only a part of the
    other's, as a label that names the main grape alone, or the name of a blend, which doesn't say of what."""
    if one == other:
        return True
    is_of_a_part = one <= other or other <= one
    return (
        None
        if is_of_a_part or any(ontology.entry("grape", g).get("is_blend") for g in one | other)
        else False
    )


def left_by_the_place(bottle: Bottle, colour: str | None) -> set[str]:
    """The one grape that goes without saying: nobody writes Chardonnay on a white Burgundy. Only where the place makes one, or
    has rules about its grapes and one of them is usual for the colour."""
    node = next((n for n in bottle.path if n["grapes"]), None)
    if node is None:
        return set()
    usual = set(node["grapes"])
    if node["prescribed_grapes"] and colour in ("red", "white") and not bottle.is_sparkling:
        usual = {g for g in usual if ontology.entry("grape", g).get("colour") == colour}
    return usual if len(usual) == 1 else set()


def _colour(label: Mapping[str, Any], path: Sequence[Mapping[str, Any]], remarks: list[str]) -> str | None:
    if said := label.get("colour") or _said_colour(label, path):
        return str(said)
    if on_tag := label.get("tag_colour"):
        remarks.append("Its colour is from the tag or the sign over the shelf.")
    return on_tag


def _up_to_the_appellation(nodes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    path = []
    for node in nodes:
        path.append(node)
        if node["level"] not in ("climat", "cru_tier"):
            break
    return path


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


def same_words(a: set[str], b: set[str]) -> bool:
    """One word more or less ("Gran Reserva", "Reserva") makes another wine; a slip of spelling doesn't."""
    if len(a) != len(b) or a == b:
        return a == b
    likeness = config()["matching"]["word"]
    return all(
        any(fuzz.ratio(x, y) >= likeness for y in others) for some, others in ((a, b), (b, a)) for x in some
    )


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
        moved = [_as_made_here(r, style) for r in described]
        bottle.axes = {a: sum(m[a] for m in moved) / len(moved) for a in AXES}
        bottle.is_tasted = True
        return
    if style:
        bottle.axes = {a: style[a] for a in AXES}
        profile = next((o for o in bottle.offers if o["acidity"] is not None), {})
        bottle.axes |= {a: profile[a] for a in ("acidity", "body", "tannin") if profile.get(a) is not None}


def _as_made_here(review: Mapping[str, Any], style: Mapping[str, Any] | None) -> dict[str, float]:
    """The table has the structure of the grape, moved by the words of the review: a Chablis starts from a Chardonnay of
    anywhere. What the place changes in that comes on top, as in reference.wines_sql."""
    grape = ontology.style(None, [review["grape_id"]], review["colour"]) if review["grape_id"] else None
    if style is None or grape is None or review["structure_basis"] != "grape":
        return {a: review[a] for a in AXES}
    return {a: min(max(review[a] + style[a] - grape[a], 0), 5) for a in AXES}


def _is_of_a_still_grape(reviews: Iterable[Mapping[str, Any]]) -> bool:
    """The reference tables don't know that a wine sparkles: they give a sparkling Chardonnay the still one's structure."""
    return not any(typical_style(None, [r["grape_id"]], None, True) for r in reviews if r["grape_id"])
