"""What somebody asks for, in their own spelling, and what to say when nothing is that.

Upper case, accents, hyphens and apostrophes do not count. A place goes by any of its names and holds what lies in it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from difflib import SequenceMatcher
from functools import cache
from operator import itemgetter
from typing import Any

from . import contracts, ontology

Bottle = Mapping[str, Any]

_ALIKE = 0.75  # from here on a word is taken for another one spelled differently
_CLOSEST = 3
_PLACES = ("country", "region", "appellation")


def folded(text: str) -> str:
    """A name in the form it is compared in: of what an apostrophe joins, one word."""
    return ontology.normalise(re.sub("['’`´]", "", text))


def words_of(text: str) -> list[str]:
    """The words to look for. A letter alone does not count beside words: "baker s oak"."""
    words = folded(text).split() or re.findall(r"[^\W_]+", text.lower())
    return [word for word in words if len(word) > 1] or words


def _in(word: str, text: str) -> bool:
    """A word may be a part of one; of two letters or fewer it is a word of its own."""
    return f" {word} " in f" {text} " if len(word) < 3 else word in text


def _has_all(words: Sequence[str], text: str) -> bool:
    return bool(words) and all(_in(word, text) for word in words)


def likely_grapes(wine: Bottle) -> list[str]:
    """The stated grapes, else those usual in its place: to find a wine or to know it again, never to say what it is
    made of."""
    return [*(wine["grapes"] or []), *(wine["usual_grapes"] or [])]


def has_words(bottle: Bottle, words: Sequence[str]) -> bool:
    return _has_all(words, _text(bottle))


def _text(bottle: Bottle) -> str:
    """Every name on record for a bottle, with an apostrophe as nothing and as a space: "cote dor", "cote d or"."""
    names = " ".join(filter(None, (bottle["display_name"], bottle["hierarchy"], *_places(bottle))))
    return " ".join((folded(names), ontology.normalise(names), *map(folded, likely_grapes(bottle))))


def _places(bottle: Bottle) -> list[str]:
    return [str(bottle[column]) for column in _PLACES if bottle[column]]


@cache
def _lies_in(place: str) -> frozenset[str]:
    """The places a name stands for: the one of that name, and what it lies in."""
    node = ontology.place_meant(place)
    return frozenset(ontology.path(node)) if node else frozenset()


def is_from(bottle: Bottle, place: str) -> bool:
    """Whether the bottle is from a place, known by any of its names, or has these words among those of its places."""
    here = _places(bottle)
    if (node := ontology.place_meant(place)) and any(node in _lies_in(name) for name in here):
        return True
    return _has_all(words_of(place), folded(" ".join([*here, bottle["hierarchy"] or ""])))


def is_of(bottle: Bottle, grape: str) -> bool:
    return (ontology.grape_id(grape) or grape.strip().lower()) in likely_grapes(bottle)


def is_called(bottle: Bottle, words: str) -> bool:
    """Whether the bottle has all of these words, or they name its place or its grape, also with its colour before or
    behind them: "white Burgundy"."""
    if _is_named(bottle, words):
        return True
    wanted = words_of(words)
    looks = [word for word in wanted if word == "sparkling" or word in contracts.enum("dim_wines", "colour")]
    rest = " ".join(word for word in wanted if word not in (*looks, "wine", "wines"))
    has_looks = all(bottle["is_sparkling"] if w == "sparkling" else bottle["colour"] == w for w in looks)
    return bool(looks) and has_looks and (not rest or _is_named(bottle, rest))


def _is_named(bottle: Bottle, words: str) -> bool:
    return has_words(bottle, words_of(words)) or is_from(bottle, words) or is_of(bottle, words)


# --- nothing found --------------------------------------------------------------------------------------------------


def nothing(
    bottles: Sequence[Bottle], asked: Mapping[str, Any], tests: Mapping[str, Callable[[Bottle], bool]]
) -> dict[str, Any]:
    """What was looked for and what comes closest, so that nobody takes a spelling for a bottle they lack.

    `tests` has one for each thing in `asked`.
    """
    about: dict[str, Any] = {"searched": {"bottles": len(bottles), "for": _as_read(asked)}}
    without = {
        left_out: sum(all(test(b) for name, test in tests.items() if name != left_out) for b in bottles)
        for left_out in tests
        if len(tests) > 1
    }
    if any(without.values()):
        about["found_without"] = {name: count for name, count in without.items() if count}
    if near := _closest(
        bottles, [words_of(str(asked[k])) for k in ("words", "style", "place") if k in asked]
    ):
        about["closest"] = near
    lacking = {
        what: sum(not known(b) for b in bottles)
        for what, known, by in (
            ("a country", itemgetter("country"), "place"),
            ("a grape", likely_grapes, "grape"),
        )
        if {by, "words", "style"} & set(asked)
    }
    if any(lacking.values()):
        about["bottles_on_record_without"] = {what: count for what, count in lacking.items() if count}
    return about


def _as_read(asked: Mapping[str, Any]) -> dict[str, str]:
    """Each thing asked for, and as which place it was understood when that has another name."""
    read = {}
    for name, value in asked.items():
        node = ontology.place_meant(str(value)) if name != "grape" else None
        called = ontology.name("place", node) if node else str(value)
        read[name] = (
            str(value) if folded(called) == folded(str(value)) else f"{value} (understood as {called})"
        )
    return read


def _closest(bottles: Iterable[Bottle], wanted: Iterable[Sequence[str]]) -> list[str]:
    """The names on record that are spelled most like one of the things asked for."""
    phrases = [words for words in wanted if words]
    scored: dict[str, float] = {}
    for bottle in bottles if phrases else ():
        words = set(_text(bottle).split())
        scored[str(bottle["display_name"])] = max(_alike(phrase, words) for phrase in phrases)
    best = sorted((-score, name) for name, score in scored.items() if score >= _ALIKE)
    return [name for _, name in best[:_CLOSEST]]


def _alike(wanted: Sequence[str], words: Iterable[str]) -> float:
    """How well the words asked for are met by some word each, from 0 to 1."""
    best = [
        max((SequenceMatcher(None, word, other).ratio() for other in words), default=0.0) for word in wanted
    ]
    return sum(best) / len(best)
