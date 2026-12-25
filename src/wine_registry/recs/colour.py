"""The colour a description says the wine has. White pepper, red cherries and the fish it goes with say nothing."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

from .. import ontology, settings

_END = ","  # any punctuation that ends a clause
_LONGEST_NAME = 3  # words of a region or a grape looked at after a colour


@dataclass(frozen=True)
class _Rules:
    words: dict[str, str]
    phrases: dict[tuple[str, ...], str | None]  # to the colour each states; None for one that never does
    doubtful: frozenset[tuple[str, ...]]
    followed_by: frozenset[str]
    colours: frozenset[str]  # every word for a colour, a wine's or not
    joining: frozenset[str]
    new_clause: frozenset[str]
    longest: int


@cache
def _rules() -> _Rules:
    file = settings.ontology("colour_words")
    words = {word: colour for colour, listed in file["words"].items() for word in listed}
    phrases: dict[tuple[str, ...], str | None] = {_split(p): None for p in file["never"]}
    phrases |= {_split(p): colour for colour, listed in file["phrases"].items() for p in listed}
    doubtful = frozenset(map(_split, file["doubtful_after"]))
    return _Rules(
        words,
        phrases,
        doubtful,
        frozenset(file["followed_by"]) | {_END},
        frozenset(file["other_colours"]) | words.keys(),
        frozenset(file["joining"]),
        frozenset(file["new_clause"]) | {_END},
        max(map(len, (*phrases, *doubtful))),
    )


def stated_colours(text: str) -> list[str]:
    """The colours of dim_reference_wines that `text` gives the wine; several when it names several, none in doubt."""
    rules, words = _rules(), _split(text)
    stated: set[str] = set()
    doubtful = False
    start = 0
    while start < len(words):
        phrase = _phrase(words[start : start + rules.longest])
        if phrase in rules.doubtful:
            doubtful = True
        elif words[start] in rules.new_clause:
            doubtful = False
        elif not doubtful:
            if not phrase and _is_open(words, start):
                return []
            stated.update(_colour(words, start, phrase))
        start += len(phrase) or 1
    return sorted(stated)


def colour_name(colour: str) -> str:
    return settings.ontology("colour_words")["names"][colour]


def colours_named(colours: Sequence[str]) -> str:
    """Several of them in a sentence: white, red and rosé."""
    *first, last = map(colour_name, colours)
    return f"{', '.join(first)} and {last}" if first else last


def _split(text: str) -> tuple[str, ...]:
    """Lower-case words with their accents, and a comma for whatever ends a clause."""
    line = re.sub(r"['’`]", "", unicodedata.normalize("NFC", text).lower())
    line = re.sub(r"[/&+]", " and ", line)
    line = re.sub(r"[,.;:!?()\n]+|\s[-–—]+\s", f" {_END} ", line)
    return tuple(re.findall(rf"\w+|{_END}", line))


def _phrase(words: Sequence[str]) -> tuple[str, ...]:
    """The longest phrase of the rules that `words` begin with, or nothing."""
    rules = _rules()
    starts = (tuple(words[:n]) for n in range(len(words), 0, -1))
    return next((p for p in starts if p in rules.phrases or p in rules.doubtful), ())


def _colour(words: Sequence[str], at: int, phrase: tuple[str, ...]) -> list[str]:
    """What the phrase or the word at `at` states."""
    rules = _rules()
    if phrase:
        colour = rules.phrases[phrase]
    else:
        colour = rules.words.get(words[at]) if _is_the_wines(words, at) else None
    return [colour] if colour else []


def _is_open(words: Sequence[str], at: int) -> bool:
    """A colour joined to a word that isn't one: "red and juicy", "red and ripe berries", "white or a rosé"."""
    rules = _rules()
    first, second = (*words[at + 1 : at + 3], _END, _END)[:2]
    return words[at] in rules.words and first in rules.joining and second not in rules.colours


def _is_the_wines(words: Sequence[str], at: int) -> bool:
    """Whether the colour word at `at` is said of the wine, going by what comes after it."""
    rules = _rules()
    first, second, third, fourth = (*words[at + 1 : at + 5], _END, _END, _END, _END)[:4]
    if first in rules.joining and second in rules.colours:
        # "red and white" are two wines, "red and black fruit" is neither: the last of them decides.
        return second in rules.words and _is_the_wines(words, at + 2)
    if first == _END and second in rules.colours:
        if third in rules.joining and fourth in rules.colours:  # "red, black and blue fruit"
            return second in rules.words and _is_the_wines(words, at + 2)
        if third == _END and second not in rules.words:  # "red, black"
            return False
    return first in rules.followed_by or _names_a_wine(words[at + 1 : at + 1 + _LONGEST_NAME])


def _names_a_wine(words: Sequence[str]) -> bool:
    """Whether they begin with a region or a grape. The ontology also knows some blends by their colour."""
    if not words or words[0] in _rules().colours:
        return False
    names = [" ".join(words[:n]) for n in range(1, len(words) + 1)]
    return any(ontology.resolve(n) or ontology.grape_id(n) for n in names)


def grape_colours() -> dict[str, str]:
    """The colour of the wine each grape makes, where the ontology has one."""
    return {g["id"]: g["colour"] for g in settings.ontology("grapes")["grapes"] if g.get("colour")}
