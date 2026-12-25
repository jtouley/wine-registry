"""What a person asks of the wine in their own words: a colour or none of it, bubbles, sweetness, a taste, a highest price.

The words are in ontology/wine_wishes.yaml. Nothing is guessed: a word counts only where it is said of the wine.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

from .. import contracts, ontology, settings

_LONGEST_NAME = 6  # words
BREAK = ","  # stands for any punctuation that ends a clause
VINTAGE = re.compile(r"(19|20)\d\d")
_WORD = re.compile(r"[a-z0-9]+|,")
_AMOUNT = r"(?P<sign>[$€£])?\s?(?P<amount>\d{1,4}(?:\.\d+)?)(?!\d)\s?(?P<sign_after>[$€£])?"


@dataclass(frozen=True)
class Limits:
    """What a wine must be to be recommended. None or empty: it may be anything."""

    colour: str | None = None
    sparkling: bool | None = None
    sweetness: str | None = None
    only: tuple[str, ...] = ()  # names of countries, regions, appellations and grapes
    leave_out: tuple[str, ...] = ()
    max_price_usd: float | None = None
    not_colours: tuple[str, ...] = ()


def checked(limits: Limits) -> Limits:
    """The same limits, or a ValueError for a colour or a sweetness that dim_wines doesn't have."""
    for trait, value in (("colour", limits.colour), ("sweetness", limits.sweetness)):
        if value is not None and value not in contracts.enum("dim_wines", trait):
            raise ValueError(f"{trait} is one of {', '.join(contracts.enum('dim_wines', trait))}")
    return limits


@dataclass(frozen=True)
class Taste:
    """An axis of the structure and the end of it that is wanted, with the words that say so."""

    axis: str
    end: str  # high or low
    said: str


@dataclass(frozen=True)
class Wishes:
    limits: Limits = Limits()
    tastes: tuple[Taste, ...] = ()
    names: tuple[str, ...] = ()  # of sparkling wines: a Champagne asked for may do for any of them, or not
    refused_names: tuple[str, ...] = ()
    used: frozenset[int] = frozenset()  # the words that are said of the wine, by their place in the text

    def __bool__(self) -> bool:
        return bool(self.tastes) or self.limits != Limits()


def plain(text: str) -> str:
    """Lower case without accents and apostrophes."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return re.sub(r"['’`]", "", bare)


def words_of(text: str) -> list[str]:
    """Its plain words, with a comma for whatever ends a clause."""
    line = re.sub(r"\bw/\s?", "with ", plain(text)).replace("&", " and ")
    return _WORD.findall(re.sub(r"[,.;:!?()/\n]+|\s[-–—]+\s", " , ", line))


# --- the price ------------------------------------------------------------------------------------------------------


def split_price(text: str) -> tuple[str, float | None, list[str]]:
    """The text without a price it asks for, that highest price in US dollars, and what can't be followed."""
    line, words = plain(text), settings.ontology("wine_wishes")["price"]
    under, over, or_less = (_any_of(words[k]) for k in ("under", "over", "or_less"))
    found = re.search(rf"\b{under}\s*{_AMOUNT}(?P<after>\s*[a-z%°]*)", line) or re.search(
        rf"{_AMOUNT}(?P<after>\s*(?:{_any_of(words['dollars'])})?)\s*{or_less}\b", line
    )
    lowest = None if found else re.search(rf"\b{over}\s*{_AMOUNT}(?P<after>\s*[a-z%°]*)", line)
    match = found or lowest
    vague = re.search(rf"\b{_any_of(words['vague'])}\b", line)
    if match is None or match["after"].strip() in {*words["not_money"], "%", "°"}:
        asks = 'How much "cheap" may cost is not known: give a highest price in dollars.'
        return text, None, [asks] if vague else []
    if lowest and not (match["sign"] or match["sign_after"] or match["after"].strip() in words["dollars"]):
        return text, None, []  # "over 12 hours", "more than 2 of us"
    after = (
        match["after"] if match["after"].strip() in (*words["dollars"], *words["other_currencies"]) else ""
    )
    rest = f"{line[: match.start()]} , {match['after'] if not after else ''} {line[match.end() :]}"
    signs = {match["sign"], match["sign_after"]}
    if signs & {"€", "£"} or after.strip() in words["other_currencies"]:
        return (
            rest,
            None,
            ["The prices on record are in US dollars, so a price in another currency can't be followed."],
        )
    if lowest:
        return rest, None, ["Only a highest price can be followed, not a lowest one."]
    return rest, float(match["amount"]), []


def _any_of(words: Iterable[str]) -> str:
    return f"(?:{'|'.join(sorted(words, key=len, reverse=True))})"


# --- the other wishes -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Words:
    meaning: Mapping[
        tuple[str, ...], tuple[str, Any]
    ]  # a phrase, to the trait it speaks of and what it says of it
    longest: int
    file: Mapping[str, Any]


@cache
def _table() -> _Words:
    file = settings.ontology("wine_wishes")
    meaning: dict[tuple[str, ...], tuple[str, Any]] = {}
    for trait, by_value in (
        ("colour", file["colours"]),
        ("sweetness", file["sweetness"]),
        ("country", file["from_country"]),
    ):
        meaning |= {_key(w): (trait, value) for value, words in by_value.items() for w in words}
    meaning |= {_key(w): ("sparkling", True) for w in file["sparkling"]}
    meaning |= {_key(w): ("sparkling", False) for w in file["not_sparkling"]}
    for axis, ends in file["tastes"].items():
        meaning |= {_key(w): ("taste", (axis, end)) for end, words in ends.items() for w in words}
    phrases = [*meaning, *map(_key, (*file["negations"], *file["cues"]))]
    return _Words(meaning, max(map(len, phrases)), file)


def _key(phrase: str) -> tuple[str, ...]:
    return tuple(phrase.split())


@dataclass
class _Said:
    """One wish as written: its place in the text, the trait and the value, and where the negation starts that refuses it."""

    start: int
    end: int
    trait: str
    value: Any
    refused: int | None = None


def read(words: Sequence[str], food: Collection[int] = (), *, is_about_wine: bool = False) -> Wishes:
    """The wishes among `words` (see words_of). `food` are the places of words that belong to the longer name of a food. When
    all of it is about wine, a word for a taste needs nothing around it."""
    said = _said(words, food, is_about_wine=is_about_wine)
    for i, wish in enumerate(said):
        wish.refused = _refused(words, wish, said[i - 1] if i else None)
    # "no big reds" refuses a kind of red, and asks neither for a red nor for none.
    meant = [w for i, w in enumerate(said) if not (i and _is_only_that_kind(words, said[i - 1], w))]
    tastes = tuple(_taste(words, w) for w in meant if w.trait == "taste")
    unwanted = [w for w in meant if w.refused is not None and _name_in(words, w)]
    return Wishes(
        _limits([w for w in meant if w not in unwanted]),
        tastes,
        tuple(n for w in meant if w.refused is None and (n := _name_in(words, w))),
        tuple(n for w in unwanted if (n := _name_in(words, w))),
        frozenset(p for w in said for p in range(w.start if w.refused is None else w.refused, w.end)),
    )


def _name_in(words: Sequence[str], wish: _Said) -> str | None:
    """Prosecco: a name says more than that bubbles are wanted, and "not Prosecco" refuses only that one."""
    said = " ".join(words[wish.start : wish.end])
    return said if said in _table().file["sparkling_names"] else None


_OTHER_END = {"high": "low", "low": "high"}


def _taste(words: Sequence[str], wish: _Said) -> Taste:
    axis, end = wish.value
    return Taste(axis, end if wish.refused is None else _OTHER_END[end], _as_said(words, wish))


def _as_said(words: Sequence[str], wish: _Said) -> str:
    """The word with what qualifies it: "not too heavy", and "not too heavy" for "nothing too heavy" as well."""
    said = " ".join(words[wish.start : wish.end])
    if wish.refused is None:
        return said
    between = [w for w in words[wish.refused : wish.start] if w in _table().file["degrees"]]
    return " ".join(["not", *between, said])


def _said(words: Sequence[str], food: Collection[int], *, is_about_wine: bool) -> list[_Said]:
    """From the right, since "crisp" is said of the wine when what follows is."""
    found: list[_Said] = []
    for start in range(len(words) - 1, -1, -1):
        others = {p for w in found for p in range(w.start, w.end)}
        wish = _wish_at(words, start, food, others, is_about_wine=is_about_wine)
        if wish:
            while found and found[-1].start < wish.end:  # "dry" of "off dry"
                found.pop()
            found.append(wish)
    return found[::-1]


def _wish_at(
    words: Sequence[str], start: int, food: Collection[int], wine: Collection[int], *, is_about_wine: bool
) -> _Said | None:
    table = _table()
    if start not in food and (colour := _colour_behind_a_place(words, start)):
        return _Said(start, start + 1, "colour", colour)
    for end in range(min(start + table.longest, len(words)), start, -1):
        meaning = table.meaning.get(tuple(words[start:end]))
        if meaning and not any(p in food for p in range(start, end)):
            wish = _Said(start, end, *meaning)
            is_plain = is_about_wine and wish.trait != "colour"  # "red fruit" is no red wine
            if is_plain or _is_said_of_the_wine(words, wish, food, wine):
                return wish
    return None


def _colour_behind_a_place(words: Sequence[str], at: int) -> str | None:
    """The colour that "blanc" gives to "Saint-Romain blanc". In "Beaujolais Blanc" it is part of the name of a place, and
    "no Rioja blanco" asks for no colour."""
    colour = _colour_words().get(words[at])
    for start in range(max(at - _LONGEST_NAME, 0), at) if colour else ():
        place = ontology.resolve(" ".join(words[start:at]))
        if place and place == ontology.resolve(" ".join(words[start : at + 1])):
            is_refused = start and _ends_with(words, start - 1, _table().file["negations"])
            return None if is_refused else colour
    return None


@cache
def _colour_words() -> dict[str, str]:
    by_country = settings.ontology("name_normalisation")["colour_words"].values()
    return {
        plain(word): colour
        for colours in by_country
        for colour, written in colours.items()
        for word in written
    }


def _is_said_of_the_wine(
    words: Sequence[str], wish: _Said, food: Collection[int], wine: Collection[int]
) -> bool:
    """Going by what stands around it. `wine` are the places of words behind it that are."""
    if wish.trait == "sparkling" or " ".join(words[wish.start : wish.end]) == "dessert wine":
        return True
    if wish.trait == "colour" and _is_an_ingredient(words, wish):
        return False
    file, end = _table().file, wish.end
    rest = [*words[end : end + 2], BREAK, BREAK]
    joined = rest[0] == BREAK or rest[0] in file["joining"]
    if (
        end in wine
        or (joined and end + 1 in wine)
        or rest[0] in file["wine_words"]
        or _names_a_wine(words, end, food)
    ):
        return True
    if wish.trait == "country":
        return rest[0] in ("with", "to") and _is_asked_for(words, wish.start)
    if rest[0] != BREAK and rest[0] not in file["followed_by"]:
        return False
    is_first = wish.start == 0 and wish.trait == "sweetness"  # "off-dry with Thai food"
    return wish.trait == "colour" or is_first or _is_asked_for(words, wish.start)


def _is_an_ingredient(words: Sequence[str], wish: _Said) -> bool:
    """ "white wine" in "mussels in white wine" and in "mussels, white wine, garlic", not in "white wine for mussels"."""
    if tuple(words[wish.end + 1 : wish.end + 2]) and words[wish.end + 1] in _table().file["cooked_as"]:
        return words[wish.end] == "wine"
    if wish.start < 2 or wish.end >= len(words) or words[wish.end] not in ("wine", "wines"):
        return False
    before, after = words[wish.start - 1], words[wish.end + 1 : wish.end + 3]
    listed = before == BREAK and len(after) == 2 and after[0] in (BREAK, "and")
    return listed or before in _table().file["cooked_with"]


def _names_a_wine(words: Sequence[str], start: int, food: Collection[int]) -> bool:
    names = [called(" ".join(words[start:end])) for end in range(start + 1, min(start + 3, len(words)) + 1)]
    return start not in food and any(
        BREAK not in n and (ontology.grape_id(n) or ontology.resolve(n)) for n in names
    )


def names_in(words: Sequence[str], is_a_wine: Callable[[str], bool]) -> tuple[list[str], list[str]]:
    """The names of wines among words side by side, the longest first, and the words that are left."""
    left: list[str | None] = [None if w == BREAK else w for w in words]
    found = []
    for size in range(min(len(words), _LONGEST_NAME), 0, -1):
        for start in range(len(words) - size + 1):
            part = [w for w in left[start : start + size] if w]
            if len(part) == size and is_a_wine(name := called(" ".join(part))):
                found.append(name)
                left[start : start + size] = [None] * size
    return found, [w for w in left if w]


def refused_in(words: Sequence[str], is_a_wine: Callable[[str], bool]) -> tuple[list[str], list[str]]:
    """The names of wines that are refused, as in "nothing from Burgundy" and "no Chardonnay or Riesling", and the words
    without them."""
    left, found, file = list(words), [], _table().file
    waits = False  # a negation, or a refused name and "or" behind it
    at = 0
    while at < len(left):
        longest = left.index(BREAK, at) if BREAK in left[at:] else len(left)
        ends = range(min(at + _LONGEST_NAME, longest), at, -1) if waits else ()
        end = next((e for e in ends if is_a_wine(called(" ".join(left[at:e])))), None)
        if end:
            found.append(called(" ".join(left[at:end])))
            left[at:end] = [BREAK] * (end - at)
            waits = left[end : end + 1] in (["or"], ["nor"], ["and"])
            at = end + waits
        else:
            waits = bool(_ends_with(left, at, file["negations"])) or (
                waits and left[at] in file["passed_over"]
            )
            at += 1
    return found, left


def called(name: str) -> str:
    """The name of a wine in full: "cab" is Cabernet Sauvignon."""
    return str(_table().file["nicknames"].get(name, name))


def _is_asked_for(words: Sequence[str], start: int) -> bool:
    """Whether "something", "not" or another cue leads up to the word at `start`, past other words of its kind."""
    table = _table()
    between = {
        *table.file["passed_over"],
        *table.file["joining"],
        *(k[0] for k in table.meaning if len(k) == 1),
    }
    for at in range(start - 1, -1, -1):
        if _ends_with(words, at, table.file["cues"]) or _ends_with(words, at, table.file["negations"]):
            return True
        if words[at] not in between:
            return False
    return False


def _ends_with(words: Sequence[str], at: int, phrases: Iterable[str]) -> int:
    """How many words up to the one at `at` make up one of the phrases; the most, or 0."""
    sizes = [len(k) for k in map(_key, phrases) if tuple(words[max(at + 1 - len(k), 0) : at + 1]) == k]
    return max(sizes, default=0)


def _refused(words: Sequence[str], wish: _Said, before: _Said | None) -> int | None:
    """Where the negation starts that is said of the wish: "no red", "I don't want a red", and the second of "no red or white"."""
    file, at = _table().file, wish.start - 1
    if before and before.refused is not None and before.end == at and words[at] in ("or", "nor", "and"):
        return before.refused
    while at >= 0:
        if size := _ends_with(words, at, file["negations"]):
            return at + 1 - size
        if words[at] not in file["passed_over"]:
            return None
        at -= 1
    return None


def _is_only_that_kind(words: Sequence[str], before: _Said, wish: _Said) -> bool:
    if before.refused is None or before.end != wish.start or before.trait == wish.trait:
        return False
    return not any(w in _table().file["degrees"] for w in words[before.refused : before.start])


def _limits(said: Sequence[_Said]) -> Limits:
    """What the wishes ask for, but for the tastes."""

    def values(trait: str, *, refused: bool) -> list[Any]:
        return list(
            dict.fromkeys(w.value for w in said if w.trait == trait and (w.refused is not None) == refused)
        )

    wanted, unwanted = values("colour", refused=False), values("colour", refused=True)
    if len(wanted) > 1:  # "red or white": anything but the others
        unwanted += [c for c in contracts.enum("dim_wines", "colour") if c not in wanted]
    sparkling = values("sparkling", refused=False) + [not v for v in values("sparkling", refused=True)]
    sweetness = values("sweetness", refused=False) + [
        "dry" for v in values("sweetness", refused=True) if v != "dry"
    ]
    return Limits(
        colour=wanted[0] if len(wanted) == 1 else None,
        sparkling=sparkling[0] if sparkling else None,
        sweetness=sweetness[0] if sweetness else None,
        only=tuple(values("country", refused=False)),
        leave_out=tuple(values("country", refused=True)),
        not_colours=tuple(unwanted),
    )
