"""A kind of wine that only several things together describe. "Loire reds" is no feeling about red wine, nor about the Loire.

Each of the things is an aspect of its own, so that a name among them is checked like any other. `part_of`, the words that
name the kind, holds them together: they count together or not at all.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from itertools import combinations, product
from typing import Any

from .. import contracts, ontology
from . import names

Aspect = Mapping[str, Any]
PARTS = ("style", "word", "axis", "grape", "place", "other")
_A_BREAK = re.compile(r"[,.;:!?()\n]+|\s[-–—]+\s")
# What can stand between two things that are said in one: "whites from the Loire".
_BETWEEN = r"\s+(?:(?:wines?\s+)?(?:from|of|in)\s+(?:the\s+)?)?"


def together[Row: Aspect](rows: Sequence[Row]) -> list[list[Row]]:
    """The aspects one by one, those of one kind of wine side by side."""
    found: dict[str | int, list[Row]] = {}
    for number, row in enumerate(rows):
        found.setdefault(row["part_of"] or number, []).append(row)
    return list(found.values())


def as_sure(rows: Sequence[dict[str, Any]]) -> None:
    """A kind of wine is read as surely as the part that is read least surely."""
    for parts in together(rows):
        if any(row["sureness"] == "likely" for row in parts):
            for row in parts:
                row["sureness"] = "likely"


def problems(rows: Sequence[Aspect], words: str) -> Iterator[str]:
    """What is wrong with the kinds of wine in a reading, and those that it pulls apart."""
    kinds = [parts for parts in together(rows) if parts[0]["part_of"]]
    for parts in kinds:
        yield from (f"part_of {parts[0]['part_of']!r}: {problem}" for problem in _wrong_kind(parts))
    alone = [row for row in rows if not row["part_of"] and row["aspect_kind"] in PARTS and not row["than"]]
    yield from _said_once(alone, kinds, ontology.normalise(words))
    for one, other in combinations(alone, 2):
        if one["feeling"] == other["feeling"] and _are_said_in_one(one, other, words):
            yield (
                f"{_named(one)} and {_named(other)} stand side by side in their words, as one kind of wine: they said"
                " nothing about either alone. Give both the same `part_of`, the words that name that kind"
            )


def _said_once(alone: Sequence[Aspect], kinds: Sequence[Sequence[Aspect]], words: str) -> Iterator[str]:
    """What was entered twice, as a part and for itself, though they named it once."""
    for row, part in product(alone, (part for parts in kinds for part in parts)):
        is_same = all(row[name] == part[name] for name in ("aspect_kind", "term", "feeling"))
        called = _called(row, words) if is_same else None
        if called and len(re.findall(rf"\b{called}\b", words)) == 1:
            yield f"they named {_named(row)} once, as part of {part['part_of']!r}: leave out the entry without part_of"


def _wrong_kind(parts: Sequence[Aspect]) -> Iterator[str]:
    if len(parts) < 2:
        yield f"it has one part, {_named(parts[0])}: what stands for itself has no part_of"
    if any(row["aspect_kind"] not in PARTS or row["than"] for row in parts):
        yield f"only {', '.join(PARTS)} can be parts of a kind of wine, and nothing with `than`"
    if len({(row["feeling"], row["strength"]) for row in parts}) > 1:
        yield "it is one feeling about one kind of wine: the same `feeling` and `strength` for every part"
    colours = {row["term"] for row in parts} & {*contracts.enum("dim_wines", "colour")}
    places = [row["term"] for row in parts if row["aspect_kind"] == "place"]
    if len(colours) > 1 or any(not _is_inside(*two) for two in combinations(places, 2)):
        yield "no wine has two colours or comes from two places: those are two kinds, each with a part_of of its own"


def _is_inside(one: str, other: str) -> bool:
    return one in ontology.path(other) or other in ontology.path(one)


def _are_said_in_one(one: Aspect, other: Aspect, words: str) -> bool:
    for clause in map(ontology.normalise, _A_BREAK.split(words)):
        first, second = _called(one, clause), _called(other, clause)
        if (
            first
            and second
            and re.search(rf"\b(?:{first}{_BETWEEN}{second}|{second}{_BETWEEN}{first})\b", clause)
        ):
            return True
    return False


def _called(row: Aspect, clause: str) -> str | None:
    """What a thing is called in these words, as a pattern."""
    if row["aspect_kind"] in ("grape", "place"):
        said = names.written(row["aspect_kind"], row["term"], clause) or ontology.normalise(
            row["heard"] or ""
        )
        return re.escape(said) if said else None
    if row["aspect_kind"] == "axis":
        return None
    return re.escape(ontology.normalise(row["term"].replace("_", " "))) + "(?:s|er|est)?"


def _named(row: Aspect) -> str:
    return f"{row['aspect_kind']} {row['term']!r}"
