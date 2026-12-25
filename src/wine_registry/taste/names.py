"""Whether a grape or a place was named: people dictate, and a transcript hears "barrel oh" for Barolo.

A reader who knows wine is quick to add a name nobody said. So the name it understood is held against the words it says
stand for it.
"""

from __future__ import annotations

import re
from functools import cache

from rapidfuzz import fuzz

from .. import ontology, settings


def known(kind: str) -> dict[str, str]:
    """Every normalised name of the grapes or the places to its id, as people speak of them."""
    if kind == "grape":
        return ontology.all_names(kind)
    spoken = settings.ontology("taste_words")["places"]
    return ontology.all_names(kind) | {name: key for key, names in spoken.items() for name in names}


def problem(kind: str, key: str, heard: str) -> str | None:
    """Why the words can't stand for the grape or the place, or None when they can."""
    said = ontology.normalise(heard)
    if any(_is_short_for(said, name) for name, thing in known(kind).items() if thing == key):
        return None
    limits = settings.config("recommendations")["taste"]
    likeness = _likeness(said)
    like, best = likeness[kind, key], max(likeness.values())
    if like >= limits["name_likeness"] and like >= best - limits["name_behind_closest"]:
        return None
    # The name it is more like is left out: a reader that is told one takes it.
    return f"{heard!r} is too far from {ontology.name(kind, key)}: ask them which {kind} they mean"


def is_spelled(kind: str, key: str, words: str) -> bool:
    """Whether one of its names stands in the words as it is written, or in the plural."""
    said = f" {ontology.normalise(words)} "
    mine = [name for name, thing in known(kind).items() if thing == key]
    return any(f" {name}{plural} " in said for name in mine for plural in ("", "s"))


def _is_short_for(said: str, name: str) -> bool:
    """The name itself, or how people cut it short: "cab", "zins", "pinot"."""
    return any(
        short == name or (len(short) > 2 and name.startswith(short))
        for short in (said, said.removesuffix("s"))
    )


def _likeness(said: str) -> dict[tuple[str, str], float]:
    """Every grape and place to how much its most similar name is like the words, by letters or by sound."""
    letters, sound = said.replace(" ", ""), _sound(said)
    found: dict[tuple[str, str], float] = {}
    for thing, name, its_sound in _all_names():
        like = max(fuzz.ratio(letters, name), fuzz.ratio(sound, its_sound))
        found[thing] = max(like, found.get(thing, 0.0))
    return found


@cache
def _all_names() -> list[tuple[tuple[str, str], str, str]]:
    return [
        ((kind, key), name.replace(" ", ""), _sound(name))
        for kind in ("grape", "place")
        for name, key in known(kind).items()
    ]


def _sound(name: str) -> str:
    text = name.replace(" ", "")
    for pattern, sound in settings.ontology("taste_words")["sounds"]:
        text = re.sub(pattern, sound, text)
    return text
