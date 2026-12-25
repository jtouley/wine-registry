"""A kind of wine by its short name, as somebody fills it in for the person: "Spain", "Mosel Riesling", "3 red".

A name is taken whole or refused: a word that is passed over would allow more than they said. And the bottles that somebody
found."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from rapidfuzz import fuzz, process

from .. import ontology, settings
from . import config, quoted
from .colour import colour_name
from .liking import Places, Said
from .liking import read as read_liking
from .reviewed import Kind
from .wishes import words_of

_SEPARATOR = "|"


class UnknownName(ValueError):
    """No place, grape or colour on record here has it. `meant` is what it may be a slip for."""

    def __init__(self, said: str, meant: str | None) -> None:
        super().__init__(said + (f". Did they mean {meant}?" if meant else ""))
        self.meant = meant


@dataclass(frozen=True)
class Wanted:
    """Every part that is given must hold."""

    place: str | None = None
    grape: str | None = None
    colour: str | None = None
    sparkling: bool | None = None
    sweetness: str | None = None
    place_name: str | None = field(default=None, compare=False)

    def holds(self, kind: Kind) -> bool:
        return (
            self.place in (None, *kind.path)
            and self.grape in (None, kind.grape)
            and self.colour in (None, kind.colour)
            and self.sparkling in (None, kind.is_sparkling)
            and self.sweetness in (None, kind.sweetness)
        )

    @property
    def names_a_wine(self) -> bool:
        """Whether it says more than how a wine looks."""
        return bool(self.place or self.grape)

    @property
    def _from(self) -> str:
        """By the tables where it was looked up there."""
        return self.place_name or ontology.name("place", str(self.place))

    @property
    def described(self) -> str:
        """In a sentence: "red wine from Italy"."""
        return _wine(self) + (f" from {self._from}" if self.place else "")

    @property
    def called(self) -> str:
        fizz = {None: None, True: "sparkling", False: "still"}[self.sparkling]
        names = (
            self._from if self.place else None,
            ontology.name("grape", self.grape) if self.grape else None,
            colour_name(self.colour) if self.colour and not self.grape else None,
            fizz,
            self.sweetness and self.sweetness.replace("_", "-"),
        )
        return " ".join(n for n in names if n)


def _wine(kind: Wanted) -> str:
    grape = ontology.name("grape", kind.grape) if kind.grape else None
    words = (
        kind.sweetness and kind.sweetness.replace("_", "-"),
        {None: None, True: "sparkling", False: "still"}[kind.sparkling],
        colour_name(kind.colour) if kind.colour and not grape else None,
        grape or "wine",
    )
    return " ".join(w for w in words if w)


def wanted(name: str, places: Places) -> Wanted:
    """Raises ValueError for a name that is not known as a whole."""
    said = read_liking(places, name)[0].likes
    limits, places_said = said.wishes.limits, [n for n in said.named if n.place]
    grape = next((n for n in said.named if n.grape), None)
    if not _is_known(said):
        raise _unknown(name, said, places)
    if len(said.named) > bool(places_said) + bool(grape):
        raise ValueError(f"{quoted(name, 80)} is not one kind of wine: give each place or grape by itself")
    usual = grape.styles[0]["colour"] if grape and grape.styles else None  # "Pinot Noir" means no rosé
    is_still = limits.sparkling is None and "still" in words_of(name)
    return Wanted(
        places_said[0].place if places_said else None,
        grape.grape if grape else None,
        limits.colour or usual,
        False if is_still else limits.sparkling,
        limits.sweetness,
        places.nodes[places_said[0].place]["name"] if places_said else None,
    )


def _is_known(said: Said) -> bool:
    limits = said.wishes.limits
    says_how_it_looks = (limits.colour, limits.sparkling, limits.sweetness) != (None, None, None)
    if said.words or _is_a_wish(said) or any(not (n.place or n.grape) for n in said.named):
        return False
    return bool(said.named) or says_how_it_looks


def _is_a_wish(said: Said) -> bool:
    return bool(said.refused or said.not_by or said.wishes.not_wanted or said.wishes.tastes)


def _unknown(name: str, said: Said, places: Places) -> ValueError:
    near = (near.title() for w in sorted(said.words) if (near := _near(w)) and near != w)
    meant = " or ".join([*_that_begin_so(name, places), *near])
    why = f"{quoted(name, 80)} is not known: give a place, a grape, a colour or 'sparkling', one kind for each name"
    return ValueError(why) if _is_a_wish(said) else UnknownName(why, meant or None)


def _that_begin_so(name: str, places: Places) -> list[str]:
    """ "Crémant" is made in several places, and each has a name of its own."""
    start = f"{ontology.normalise(name)} "
    return sorted(
        n["name"] for n in places.nodes.values() if ontology.normalise(n["name"]).startswith(start)
    )[:3]


def _near(word: str) -> str | None:
    """The word of a place or a grape that it may be a slip for."""
    known = {w for kind in ("place", "grape") for name in ontology.all_names(kind) for w in name.split()}
    found = process.extractOne(word, known, scorer=fuzz.ratio, score_cutoff=config()["matching"]["producer"])
    return found[0] if found else None


@dataclass(frozen=True)
class Found:
    """A bottle for a line of the case: "the line | the bottle | its price | who sells it | what a description says"."""

    line: str
    bottle: str
    price: float | None
    sold_by: str | None
    description: str
    page_of: str | None = None  # whose page describes it, when that is on record
    against: str | None = None  # why nobody can buy it, as the end of a sentence


def found_bottle(text: str) -> Found:
    """Raises ValueError for a text without a line and a bottle. An offer that is no use is told, and spoils no other."""
    parts: Sequence[str] = [p.strip() for p in text.split(_SEPARATOR, 4)]
    if len(parts) < 2 or not all(parts[:2]):
        raise ValueError(
            f"{quoted(text, 80)}: write 'the line {_SEPARATOR} the bottle {_SEPARATOR} its price in dollars"
            f" {_SEPARATOR} who sells it {_SEPARATOR} what its description says'"
        )
    line, bottle, price, sold_by, description = (*parts, "", "", "")[:5]
    amount = re.fullmatch(r"(?:US)?\s*\$?\s*(\d{1,5}(?:\.\d{1,2})?)", price.replace(",", ""))
    usd = float(amount[1]) if amount else None
    return Found(line, bottle, usd, sold_by or None, description, None, _no_use(bottle, price, sold_by, usd))


def _no_use(bottle: str, price: str, sold_by: str, usd: float | None) -> str | None:
    words = _words_for("sold_out")
    if any(_says(text, words) for text in (bottle, price, sold_by)):
        return "it is sold out"
    if _says(bottle, _words_for("other_sizes")):
        return "it is not a bottle of the usual size"
    if price and not usd:
        return f"{quoted(price, 40)} is no price in US dollars"
    return None


def _words_for(key: str) -> Sequence[str]:
    words: Sequence[str] = settings.ontology("wine_wishes")[key]
    return words


def _says(text: str, phrases: Iterable[str]) -> bool:
    """Whether one of the phrases is in it, as whole words."""
    return any(re.search(rf"(?<![\w.]){re.escape(p)}(?!\w)", text.lower()) for p in phrases)
