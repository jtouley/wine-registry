"""A kind of wine by its short name, as somebody fills it in for the person: "Spain", "Willamette Valley Pinot Noir", "3 red".

A name is taken whole or refused: a word that is passed over would allow more than they said."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from .. import ontology
from . import config, quoted
from .colour import colour_name
from .liking import Places
from .liking import read as read_liking
from .reviewed import Kind

_COUNTED = re.compile(r"\s*(\d{1,3})\s*(?:[x×]\s)?\s*(\S.*)", re.DOTALL)
_SEPARATOR = "|"


@dataclass(frozen=True)
class Wanted:
    """Every part that is given must hold."""

    place: str | None = None
    grape: str | None = None
    colour: str | None = None
    sparkling: bool | None = None
    sweetness: str | None = None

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
    def described(self) -> str:
        """In a sentence: "red wine from Italy"."""
        return _wine(self) + (f" from {ontology.name('place', self.place)}" if self.place else "")

    @property
    def called(self) -> str:
        fizz = {None: None, True: "sparkling", False: "still"}[self.sparkling]
        names = (
            ontology.name("place", self.place) if self.place else None,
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
    if said.words or said.refused or said.not_by or said.wishes.not_wanted or said.wishes.tastes:
        meant = " or ".join(near for w in sorted(said.words) if (near := _near(w)) and near != w)
        raise ValueError(
            f"{quoted(name, 80)} is not known: give a place, a grape, a colour or 'sparkling', one kind for each name"
            + (f". Did they mean {meant.title()}?" if meant else "")
        )
    limits = said.wishes.limits
    grape = next((n for n in said.named if n.grape), None)
    usual = (
        grape.styles[0]["colour"] if grape and grape.styles else None
    )  # a rosé is not what "Pinot Noir" means
    found = Wanted(
        next((n.place for n in said.named if n.place), None),
        grape.grape if grape else None,
        limits.colour or usual,
        limits.sparkling,
        limits.sweetness,
    )
    if found == Wanted() or len(said.named) > bool(found.place) + bool(found.grape):
        raise ValueError(f"{quoted(name, 80)} is not one kind of wine: give each place or grape by itself")
    return found


def _near(word: str) -> str | None:
    """The word of a place or a grape that it may be a slip for."""
    known = {w for kind in ("place", "grape") for name in ontology.all_names(kind) for w in name.split()}
    found = process.extractOne(word, known, scorer=fuzz.ratio, score_cutoff=config()["matching"]["producer"])
    return found[0] if found else None


def counted(line: str) -> tuple[int, str]:
    """A number and what it counts: "3 Chablis"."""
    if not (match := _COUNTED.fullmatch(line)):
        raise ValueError(f"{quoted(line, 80)} has no number before it, as in '3 Chablis'")
    return int(match[1]), match[2].strip()


@dataclass(frozen=True)
class Found:
    """A bottle for a line of the case: "the line | the bottle | its price | who sells it | what a description says"."""

    line: str
    bottle: str
    price: float | None
    sold_by: str | None
    description: str
    page_of: str | None = None  # whose page describes it, when that is on record


def found_bottle(text: str) -> Found:
    parts: Sequence[str] = [p.strip() for p in text.split(_SEPARATOR)]
    if not 2 <= len(parts) <= 5 or not all(parts[:2]):
        raise ValueError(
            f"{quoted(text, 80)}: write 'the line {_SEPARATOR} the bottle {_SEPARATOR} its price in dollars"
            f" {_SEPARATOR} who sells it {_SEPARATOR} what its description says'"
        )
    line, bottle, price, sold_by, description = (*parts, "", "", "")[:5]
    amount = re.fullmatch(r"(?:US)?\s*\$?\s*(\d{1,5}(?:\.\d{1,2})?)", price.replace(",", ""))
    if price and not amount:
        raise ValueError(f"{quoted(price, 40)} is no price in US dollars")
    return Found(line, bottle, float(amount[1]) if amount else None, sold_by or None, description)
