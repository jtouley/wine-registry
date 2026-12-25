"""Whether two wines are one: a label in a shop and a wine at home, two labels of a shelf, or two wines at home.

`compare` decides it for all of them, over everything that makes a wine another one. What one side leaves out is not
known, and that is never the same as different: it comes back as a doubt, in words. The year tells two bottles of a wine
apart, not two wines, but one that states it has no year (NV) is another wine than one of a year.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from rapidfuzz import fuzz

from .. import ontology, settings
from . import config, producer_key, quoted
from .colour import colour_name
from .liking import Places
from .reference import country_name, may_be_sweet, said_sweetness, without_sparkling_words
from .wishes import VINTAGE

NV = "NV"
_A_BLEND = 4  # grapes, from which they are counted and not named


@dataclass(frozen=True, eq=False)
class Traits:
    """What is stated of a wine, and what follows from that."""

    maker: str | None
    place: str | None  # the id of the narrowest place it names; None when that one is not on record
    place_name: str | None
    is_appellation: bool  # and no region or country
    within: tuple[str, ...]  # the ids of the narrowest known place and of all it lies in
    path: Sequence[Mapping[str, Any]]  # the nodes from its vineyard up to its appellation
    names: tuple[str, ...]  # its cuvée and its classification, and what stands behind its place
    words: frozenset[str]  # of those, without what the other fields tell
    ageing: frozenset[str]  # Riserva, Gran Reserva
    dryness: frozenset[str]  # Brut, Extra Brut
    told_already: frozenset[str]  # the words of its maker, place and grapes
    colour: str | None
    is_colour_stated: bool  # or the only one its place makes; else it is that of its grapes or its reviews
    grapes: tuple[str, ...]  # ids, the main one first
    grape_names: tuple[str, ...]  # as a label spells them; at home only those that the ontology doesn't know
    has_unknown_grape: bool
    is_sparkling: bool  # False also when nothing says
    sweetness: str | None
    may_be_sweet: bool
    year: int | str | None

    @property
    def names_a_grape(self) -> bool:
        return bool(self.grapes or self.has_unknown_grape)


def traits(
    places: Places,
    stated: Mapping[str, Any],
    *,
    colour: str | None,
    is_colour_stated: bool,
    is_sparkling: bool,
    year: int | str | None,
    grapes: Sequence[str],
    grape_names: Sequence[str] = (),
    has_unknown_grape: bool = False,
) -> Traits:
    """Of a label or of a row of dim_wines: `stated` has what both of them state, by the names of the table."""
    place, within = _place_of(places, stated)
    nodes = [places.nodes[i] for i in within]
    label = stated.get("appellation_label") or ""
    called = [*(ontology.name("grape", g) for g in grapes), *grape_names]
    told_already = words_of(stated.get("producer"), *called)
    told_already |= words_of(*(name for n in nodes for name in (n["name"], *(n["aliases"] or []))))
    if place is None:
        told_already |= words_of(label)
    known = settings.ontology("name_normalisation")
    dryness = frozenset(known["dryness_words"])
    ageing = frozenset(known["added_words"]) - dryness
    colours = {word for word, _ in ontology.colour_words()}
    small = frozenset(config()["matching"]["small_words"])
    own = [str(stated[k]) for k in ("cuvee", "classification") if stated.get(k)]
    not_behind = told_already | colours | small | words_of(*own)
    behind = [w for w in ontology.normalise(label).split() if w not in not_behind]
    names = (*own, *([" ".join(behind)] if behind else []))
    rest = words_of(*map(without_sparkling_words, names)) - told_already - colours - dryness - ageing - small
    said, whole = words_of(*names), " ".join((label, *own, *called))
    return Traits(
        maker=stated.get("producer"),
        place=place,
        place_name=_place_name(stated, nodes),
        is_appellation=bool(stated.get("appellation_id") or label),
        within=within,
        path=up_to_the_appellation(nodes),
        names=names,
        words=frozenset(w for w in rest if not VINTAGE.fullmatch(w)),
        ageing=said & ageing,
        dryness=said & dryness,
        told_already=told_already,
        colour=colour,
        is_colour_stated=is_colour_stated,
        grapes=tuple(grapes),
        grape_names=tuple(grape_names),
        has_unknown_grape=has_unknown_grape,
        is_sparkling=is_sparkling,
        sweetness=stated.get("sweetness") or said_sweetness(whole),
        may_be_sweet=may_be_sweet(whole),
        year=year,
    )


def _place_name(stated: Mapping[str, Any], nodes: Sequence[Mapping[str, Any]]) -> str | None:
    if stated.get("appellation_id") and nodes and nodes[0]["level"] == "climat":
        return str(nodes[0]["name"])  # a vineyard often stands beside the appellation, not in it
    if stated.get("appellation_id") and not stated.get("appellation_label"):
        return ontology.name("place", stated["appellation_id"])
    return stated.get("appellation_label") or stated.get("region") or stated.get("country")


def _place_of(places: Places, stated: Mapping[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    """The place that `_place_name` names, when it is known, and the narrowest known one with all it lies in."""
    if (known := stated.get("appellation_id")) in places.nodes:
        return known, tuple(places.above(known))
    region, country = stated.get("region"), stated.get("country")
    ids = (region and places.called(region), country and places.called(country_name(country)))
    within = next((tuple(places.above(i)) for i in ids if i), ())
    is_named = not stated.get("appellation_label") and (ids[0] or not region)
    return within[0] if within and is_named else None, within


def up_to_the_appellation(nodes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    path = []
    for node in nodes:
        path.append(node)
        if node["level"] not in ("climat", "cru_tier"):
            break
    return path


# --- one wine or two ------------------------------------------------------------------------------------------------


class Kind(Enum):
    """What is behind a doubt."""

    FIRST_SAYS_LESS = 1
    SECOND_SAYS_LESS = 2
    SPELLING = 3
    # One states what the other doesn't: a Riserva, bubbles, a second grape, a part of the place.
    MAYBE_ANOTHER = 4


@dataclass(frozen=True)
class Doubt:
    about: str
    kind: Kind
    why: str  # in words, where the first is a label and the second a wine at home


type _Answer = bool | Doubt


def compare(label: Traits, wine: Traits) -> list[Doubt] | None:
    """None when they are two wines. Else what keeps them from being surely one: the doubts, or nothing."""
    doubts = []
    for aspect in _ASPECTS:
        answer = aspect(label, wine)
        if answer is False:
            return None
        if isinstance(answer, Doubt):
            doubts.append(answer)
    return doubts


def _maker(label: Traits, wine: Traits) -> _Answer:
    if not label.maker or not wine.maker:
        return False
    here, theirs = producer_key(label.maker), producer_key(wine.maker)
    if fuzz.ratio(here, theirs) < config()["matching"]["producer"]:
        return False
    if here == theirs and not _are_two_houses(label.maker, wine.maker):
        return True
    why = f"the label says {quoted(label.maker, 40)}, yours is by {quoted(wine.maker, 40)}"
    return Doubt("maker", Kind.SPELLING, why)


def _are_two_houses(one: str, other: str) -> bool:
    """Whether both say what kind of house it is, and not the same: a Domaine and a Maison of one name can be two."""
    here, theirs = (words_of(name) - set(producer_key(name).split()) for name in (one, other))
    return bool(here and theirs) and not any(a.startswith(b) or b.startswith(a) for a in here for b in theirs)


def _place(label: Traits, wine: Traits) -> _Answer:
    here, theirs = label.place_name, wine.place_name
    if not here or not theirs:
        return _one_side("place", here and quoted(here, 40), theirs and f"from {quoted(theirs, 40)}")
    if label.within and wine.within and not _is_nested(label.within, wine.within):
        return False
    if (label.place and label.place == wine.place) or ontology.normalise(here) == ontology.normalise(theirs):
        return True
    kind = Kind.MAYBE_ANOTHER  # a part of an appellation, or a place that nobody knows
    if label.place in wine.within and not label.is_appellation:
        kind = Kind.FIRST_SAYS_LESS
    elif wine.place in label.within and not wine.is_appellation:
        kind = Kind.SECOND_SAYS_LESS
    return Doubt("place", kind, f"the label says {quoted(here, 40)}, yours is from {quoted(theirs, 40)}")


def _is_nested(one: Sequence[str], other: Sequence[str]) -> bool:
    return one[0] in other or other[0] in one


def _year(label: Traits, wine: Traits) -> _Answer:
    return None in (label.year, wine.year) or (label.year == NV) == (wine.year == NV)


def _name(label: Traits, wine: Traits) -> _Answer:
    here, theirs = label.words - wine.told_already, wine.words - label.told_already
    if here != theirs and same_words(here, theirs):
        why = f"the label says {_written(label, here)}, yours is {_written(wine, theirs)}"
        return Doubt("name", Kind.SPELLING, why)
    return _one_says_more(label, here, wine, theirs)


def _ageing(label: Traits, wine: Traits) -> _Answer:
    """Two words for it are two wines, also when one is a part of the other: Reserva, Gran Reserva."""
    if label.ageing and wine.ageing:
        return same_words(label.ageing, wine.ageing)
    return _one_says_more(label, label.ageing, wine, wine.ageing)


def _one_says_more(label: Traits, here: frozenset[str], wine: Traits, theirs: frozenset[str]) -> _Answer:
    """Whether the words are the same, or those of one are only fewer."""
    if here == theirs:
        return True
    if here > theirs:
        why = f"the label says {_written(label, here)}, which is not on record of yours"
    elif theirs > here:
        why = f"yours is {_written(wine, theirs)}, which the label doesn't say"
    else:
        return False
    return Doubt("name", Kind.MAYBE_ANOTHER, why)


def _colour(label: Traits, wine: Traits) -> _Answer:
    here, theirs = (one.colour and colour_name(one.colour) for one in (label, wine))
    if not here or not theirs or here == theirs:
        # A label that gives no colour leaves it to its place or its grape; nobody leaves out that it is a rosé.
        is_rare = not {"rose", "orange"}.isdisjoint((label.colour, wine.colour))
        return _one_side("colour", here, theirs, is_mostly_said=is_rare)
    if label.is_colour_stated and wine.is_colour_stated:
        return False
    # A rosé whose label doesn't say so is taken for the red wine of its grape.
    why = f"the label's is taken for {here}, yours for {theirs}, and one of the two was only worked out"
    return Doubt("colour", Kind.MAYBE_ANOTHER, why)


def _grapes(label: Traits, wine: Traits) -> _Answer:
    if not label.names_a_grape or not wine.names_a_grape:
        return _one_names_no_grape(label, wine)
    here, theirs = set(label.grapes), set(wine.grapes)
    why = f"the label says {grapes_of(label)}, yours is {grapes_of(wine)}"
    if label.has_unknown_grape or wine.has_unknown_grape:
        if _spelt(label) == _spelt(wine):
            return True
        # A name that nobody knows is no other grape: it can be cut off, misspelt, or have a word too many.
        return Doubt("grape", Kind.SPELLING if _are_spelt_alike(label, wine) else Kind.MAYBE_ANOTHER, why)
    if here == theirs:
        return True
    may_be = here < theirs or theirs < here or _may_mean(label, wine) or _may_mean(wine, label)
    return may_be and Doubt("grape", Kind.MAYBE_ANOTHER, why)


def _one_names_no_grape(label: Traits, wine: Traits) -> _Answer:
    """The one that names none is taken for the grape its place leaves, or for the one in its name. That rules out no
    other."""
    if not label.names_a_grape and not wine.names_a_grape:
        return True
    silent, other = (wine, label) if label.names_a_grape else (label, wine)
    usual = left_by_the_place(silent.path, silent.colour or other.colour, silent.is_sparkling)
    if other.grapes and not other.has_unknown_grape:
        named = words_of(*(ontology.name("grape", g) for g in other.grapes))
        if usual == set(other.grapes) or named <= words_of(*silent.names):
            return True
    stated = (one.names_a_grape and grapes_of(one) for one in (label, wine))
    return _one_side("grape", *stated, is_mostly_said=bool(usual))


def _bubbles(label: Traits, wine: Traits) -> _Answer:
    if label.is_sparkling == wine.is_sparkling:
        return True
    why = "yours is sparkling, which the label doesn't say"
    if label.is_sparkling:
        why = "the label's is sparkling, yours is not on record as that"
    return Doubt("bubbles", Kind.MAYBE_ANOTHER, why)


def _sweetness(label: Traits, wine: Traits) -> _Answer:
    if label.dryness and wine.dryness and label.dryness != wine.dryness:
        return False
    here, theirs = (one.sweetness and one.sweetness.replace("_", "-") for one in (label, wine))
    if here and theirs:
        return here == theirs
    if "dry" in (here, theirs) and not (label.may_be_sweet or wine.may_be_sweet):
        return True  # what such wines are when nothing says
    return _one_side("sweetness", here, theirs, is_mostly_said=True)


_ASPECTS: tuple[Callable[[Traits, Traits], _Answer], ...] = (
    *(_maker, _place, _year, _name, _ageing, _colour, _grapes, _bubbles, _sweetness),
)


def _one_side(
    about: str, here: str | bool | None, theirs: str | bool | None, *, is_mostly_said: bool = False
) -> _Answer:
    """The doubt when only one of them says something about it. What is mostly said when it is so, and isn't here, speaks for
    another wine."""
    if bool(here) == bool(theirs):
        return True
    kind = Kind.SECOND_SAYS_LESS if here else Kind.FIRST_SAYS_LESS
    why = f"the label gives no {about}, yours is {theirs}"
    if here:
        why = f"the label says {here}, and the {about} of yours is not on record"
    return Doubt(about, Kind.MAYBE_ANOTHER if is_mostly_said else kind, why)


# --- what tells several of them apart -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Told:
    """One thing that wines differ in: as it is compared, and in words, or None where it isn't known."""

    about: str
    key: Callable[[Traits], object]
    says: Callable[[Traits], str | None]


_TOLD_BY = (
    _Told("name", lambda w: w.words | w.ageing | w.dryness, lambda w: _own_name(w)),
    _Told("sweetness", lambda w: w.sweetness, lambda w: w.sweetness and w.sweetness.replace("_", "-")),
    _Told("colour", lambda w: w.colour, lambda w: w.colour and colour_name(w.colour)),
    _Told("bubbles", lambda w: w.is_sparkling, lambda w: "sparkling" if w.is_sparkling else None),
    _Told("grape", lambda w: _spelt(w), lambda w: grapes_of(w) if w.names_a_grape else None),
    _Told(
        "place",
        lambda w: w.place or w.place_name,
        lambda w: w.place_name and f"from {quoted(w.place_name, 40)}",
    ),
)

_LACKING = {"name": "with no further name", "bubbles": "not known to sparkle"}


def differ_in(wines: Sequence[Traits]) -> list[str]:
    return [t.about for t in _TOLD_BY if len({t.key(w) for w in wines}) > 1]


def in_words(wine: Traits, about: Collection[str], *, unknown: bool = True) -> str:
    """What this wine is in these things; with `unknown`, also which of them nobody knows."""
    said = {t.about: t.says(wine) for t in _TOLD_BY if t.about in about}
    known = [text for text in said.values() if text]
    if unknown:
        lacking = [name for name, text in said.items() if not text]
        known += [text for name, text in _LACKING.items() if name in lacking]
        if others := [name for name in lacking if name not in _LACKING]:
            known.append(f"of unknown {' and '.join(others)}")
    return " ".join(known)


def _own_name(wine: Traits) -> str | None:
    words = wine.words | wine.ageing | wine.dryness
    return _written(wine, words) if words else None


# --- grapes ---------------------------------------------------------------------------------------------------------


def grapes_of(wine: Traits) -> str:
    names = [ontology.name("grape", g) for g in wine.grapes]
    if wine.has_unknown_grape:
        return quoted(", ".join(wine.grape_names), 40) if wine.grape_names else "of a grape not known here"
    return "-".join(names) if len(names) < _A_BLEND else f"a blend of {len(names)} grapes"


def left_by_the_place(path: Sequence[Mapping[str, Any]], colour: str | None, is_sparkling: bool) -> set[str]:
    """The one grape that goes without saying: nobody writes Chardonnay on a white Burgundy. Only where the place makes one, or
    has rules about its grapes and one of them is usual for the colour."""
    node = next((n for n in path if n["grapes"]), None)
    if node is None:
        return set()
    usual = set(node["grapes"])
    if node["prescribed_grapes"] and colour in ("red", "white") and not is_sparkling:
        usual = {g for g in usual if ontology.entry("grape", g).get("colour") == colour}
    return usual if len(usual) == 1 else set()


def _may_mean(one: Traits, other: Traits) -> bool:
    """Whether what one states can stand for the grapes of the other: the name of a blend, which doesn't say of what, or a
    name that others begin with. Cabernet is Cabernet Franc, too."""
    if any(ontology.entry("grape", g).get("is_blend") for g in one.grapes):
        return True
    names = {name for g in other.grapes for name in _names_of_grape(g)}
    return any(
        name.startswith(f"{ontology.normalise(short)} ") for short in one.grape_names for name in names
    )


def _spelt(wine: Traits) -> frozenset[str]:
    """Its grapes: the ids, and the names of those that have none."""
    unknown = _unknown_names(wine)
    # A grape that is only known to be an unknown one is that of no other wine.
    nameless = [f"? {id(wine)}"] if wine.has_unknown_grape and not unknown else []
    return frozenset((*wine.grapes, *unknown, *nameless))


def _unknown_names(wine: Traits) -> set[str]:
    return {ontology.normalise(name) for name in wine.grape_names if not ontology.grape_id(name)}


def _are_spelt_alike(one: Traits, other: Traits) -> bool:
    """Whether a name that nobody knows is that of the other's grape, misspelt, cut off or with a word more. "Pinot" alone
    is none of them: there are several."""
    likeness = config()["matching"]["word"]

    def names(wine: Traits) -> set[str]:
        return {name for g in wine.grapes for name in _names_of_grape(g)} | _unknown_names(wine)

    def is_it(unknown: str, known: str) -> bool:
        return bool(known) and all(
            any(fuzz.ratio(w, k) >= likeness or (len(w) > 2 and k.startswith(w)) for w in unknown.split())
            for k in known.split()
        )

    return any(
        is_it(a, b) for x, y in ((one, other), (other, one)) for a in _unknown_names(x) for b in names(y)
    )


def _names_of_grape(grape: str) -> set[str]:
    entry = ontology.entry("grape", grape)
    return {ontology.normalise(n) for n in (entry["name"], *entry.get("aliases", []))}


# --- words ----------------------------------------------------------------------------------------------------------


def words_of(*texts: str | None) -> frozenset[str]:
    return frozenset(w for text in texts if text for w in ontology.normalise(text).split())


def same_words(a: Collection[str], b: Collection[str]) -> bool:
    """One word more or less ("Gran Reserva", "Reserva") makes another wine; a slip of spelling doesn't."""
    if len(a) != len(b) or a == b:
        return a == b
    likeness = config()["matching"]["word"]
    return all(
        any(fuzz.ratio(x, y) >= likeness for y in others) for some, others in ((a, b), (b, a)) for x in some
    )


def _written(wine: Traits, words: Iterable[str]) -> str:
    """The names that these words are from."""
    names = [name for name in wine.names if not words_of(name).isdisjoint(words)]
    return quoted(" ".join(dict.fromkeys(names)), 40)
