"""What a reading of someone's words may say: the aspects of wine, their terms in the ontology, and the checks on them.

The assistant they talk to does the reading. It gets `to_read()`; what it hands in goes through `checked()`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator, Mapping, Sequence
from functools import cache
from typing import Any

from .. import contracts, ontology, settings
from . import names

REMARKS, READINGS = "raw_taste_remarks", "raw_taste_readings"
PROMPT = settings.CONFIG / "taste_prompt.md"
_FIELDS = ("aspect_kind", "term", "heard", "amount", "than", "feeling", "strength", "sureness", "quote")
_STATED = ("feeling", "strength", "sureness")
_FREE = ("occasion", "dish", "other")  # their own words are the term
_NAMED = ("grape", "place")
_IN_AMOUNTS = ("axis", "word", "style", "other")
# What is taken when a reader leaves it out.
_USUAL = {"strength": "plain", "sureness": "likely"}


# --- for the reader ---------------------------------------------------------------------------------------------------


@cache
def instructions() -> tuple[str, str]:
    """The instructions for reading a remark, and their version."""
    text = PROMPT.read_text(encoding="utf-8")
    return text, hashlib.sha256(text.encode()).hexdigest()[:12]


def to_read() -> dict[str, Any]:
    """All that an assistant needs to read a remark. Nothing in it is about the person."""
    text, version = instructions()
    taxonomy, own = settings.ontology("tasting_taxonomy"), settings.ontology("taste_words")
    aromas = {
        family.replace("_", " "): list(members) for family, members in taxonomy["aroma_families"].items()
    }
    listed = {w for members in aromas.values() for w in members} | aromas.keys()
    # One word each, and not the plural beside the singular: a longer term is known as well, but says no more.
    single = {w for w in _words() - listed if " " not in w and w.removesuffix("s") not in _words() - {w}}
    return {
        "instructions": text,
        "version": version,
        "remark": {f: _described(REMARKS, f) for f in ("kind", "meant_for")},
        "aspect": {f: _described(READINGS, f) for f in _FIELDS},
        "terms": {
            "axis": {axis: words["is"] for axis, words in own["axes"].items()},
            "word": {"tasting words": sorted(single), "aromas": aromas},
            "style": list(styles()),
            "grape and place": "Any name, in its usual spelling.",
            "occasion, dish and other": "Theirs, in a word or two.",
        },
    }


def _described(table: str, column: str) -> str:
    allowed = contracts.enum_text(table, column)
    return contracts.load(table).spec(column)["description"] + (f" One of: {allowed}" if allowed else "")


# --- what the terms mean ----------------------------------------------------------------------------------------------


def styles() -> tuple[str, ...]:
    return (*contracts.enum("dim_wines", "colour"), "sparkling", *contracts.enum("dim_wines", "sweetness"))


@cache
def _effects() -> dict[str, dict[str, float]]:
    """A tasting word to what it says about the axes, each from -1 to 1. An aroma without a word of its own says what its
    family says on average; a family no word of which says anything is known all the same, and says nothing."""
    taxonomy = settings.ontology("tasting_taxonomy")
    denied = set(taxonomy["negation"]["negating"]) | {"little", "minimal", "low"}
    found: dict[str, dict[str, float]] = {
        term: {axis: max(-1.0, min(1.0, effect))}
        for axis, terms in taxonomy["terms"].items()
        for term, effect in terms.items()
        if denied.isdisjoint(term.split())
    }
    for family, members in taxonomy["aroma_families"].items():
        told = [found[m] for m in members if m in found]
        axes = {axis for effects in told for axis in effects}
        mean = {axis: round(sum(t.get(axis, 0.0) for t in told) / len(members), 3) for axis in sorted(axes)}
        for word in (family.replace("_", " "), *members):
            found.setdefault(word, mean)
    own = settings.ontology("taste_words")
    return dict.fromkeys(own["known"], {}) | found | own["several"]


def _words() -> set[str]:
    return set(_effects())


def effects(kind: str, term: str) -> dict[str, float]:
    """What much of an axis or a tasting word says about the seven axes."""
    return {term: 1.0} if kind == "axis" else dict(_effects().get(term, {}))


def term_id(kind: str, said: str) -> str | None:
    """The ontology's own name of a term, or None when it has none."""
    plain = " ".join(said.lower().replace("_", " ").replace("-", " ").split())
    if kind == "axis":
        return next((a for a in ontology.axes() if a.replace("_", " ") == plain), None)
    if kind == "word":
        return plain if plain in _words() else None
    if kind == "style":
        return next((s for s in styles() if s.replace("_", " ") == plain), None)
    if kind == "grape":
        return ontology.grape_id(said)
    return names.known(kind).get(ontology.normalise(said)) or ontology.resolve(said)


# --- the checks -------------------------------------------------------------------------------------------------------


def checked(
    aspects: Sequence[Mapping[str, Any]], words: str, subject: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """The aspects as they are kept. `subject` is the names of what the words are about. Raises ValueError with everything that is wrong with them, so that the reader can put
    it right in one go: nothing is kept that their words don't bear out."""
    kept, wrong = [], []
    for number, aspect in enumerate(aspects, 1):
        row = {name: aspect.get(name) or _USUAL.get(name) for name in _FIELDS}
        found = [
            *(f"there is no field {name!r}" for name in aspect if name not in _FIELDS),
            *_problems(row, words, subject),
        ]
        wrong += [f"aspect {number}: {problem}" for problem in found]
        kept.append(row)
    if wrong:
        raise ValueError(
            f"Nothing was written. {'; '.join(wrong)}. Put it right and send all of them again. What has no term goes in as"
            " `other`; what they did not say is left out."
        )
    return kept or [{name: "nothing" if name == "aspect_kind" else None for name in _FIELDS}]


def _problems(row: dict[str, Any], words: str, subject: Sequence[str]) -> Iterator[str]:
    """What is wrong with one aspect. A term is replaced by the ontology's own name for it."""
    yield from _wrong_values(row)
    kind, term = row["aspect_kind"], row["term"]
    if not _stands_in(row["quote"], words):
        yield f"the quote {_short(row['quote'])} is not in their words"
    if fault := next((f for f in settings.ontology("taste_words")["faults"] if _names_fault(f, row)), None):
        yield f"{fault!r} is a fault of the bottle and not their taste: leave it out"
    if kind not in _NAMED:
        row["heard"] = None
    if kind == "whole":
        yield from _wrong_whole(term, words, subject)
    elif not isinstance(term, str) or not term.strip():
        yield "it names no term"
    elif kind in _FREE:
        row["term"] = " ".join(term.split())[:80]
    elif kind in contracts.enum(READINGS, "aspect_kind"):
        row["term"] = known = term_id(kind, term)
        if known is None:
            yield f"the ontology has no {kind} {_short(term)}"
        elif kind in _NAMED:
            yield from _wrong_name(row, words)


def _wrong_values(row: Mapping[str, Any]) -> Iterator[str]:
    for name in ("aspect_kind", *_STATED, "amount"):
        allowed = [v for v in contracts.enum(READINGS, name) if v != "nothing"]
        if row[name] not in allowed and not (name == "amount" and row[name] is None):
            yield f"{name} is one of {', '.join(allowed)}, not {_short(row[name])}"
    compared = row["than"] is not None
    if compared and not (isinstance(row["than"], str) and row["than"].strip()):
        yield "`than` names the other wine"
    if compared and row["amount"] is None:
        yield "a comparison says in `amount` whether this wine has more or less"
    if row["amount"] and not compared and row["aspect_kind"] not in _IN_AMOUNTS:
        yield f"outside a comparison a {row['aspect_kind']} has no amount"


def _names_fault(fault: str, row: Mapping[str, Any]) -> bool:
    said = ontology.normalise(f"{row['quote']} {row['term'] if row['aspect_kind'] in _FREE else ''}")
    return f" {fault} " in f" {said} "


def _wrong_whole(term: Any, words: str, subject: Sequence[str]) -> Iterator[str]:
    """Another wine is known by one word of its name: they say "the Quillo", and a reader fills in the rest."""
    if term is None and not subject:
        yield "a judgement of the whole needs the wine it is about, or in `term` what they called it"
    if term is not None and not _stands_in(term, words):
        common = settings.config("recommendations")["matching"]
        spoken = ontology.normalise(" ".join([words, *subject])).split()
        own = set(ontology.normalise(str(term)).split()) - {*common["generic_words"], *common["wine_words"]}
        if own.isdisjoint(spoken):
            yield f"they did not speak of {_short(term)}"


def _wrong_name(row: Mapping[str, Any], words: str) -> Iterator[str]:
    """A name counts when it stands in the words, or when the words given for it can be that name, misspelt or misheard."""
    kind, key, heard = row["aspect_kind"], row["term"], row["heard"]
    if heard is None:
        if not names.is_spelled(kind, key, words):
            yield f"they did not name the {kind} {ontology.name(kind, key)}, or `heard` lacks the words that do"
    elif not _stands_in(heard, words):
        yield f"the words {_short(heard)} in `heard` are not in theirs"
    elif found := names.problem(kind, key, heard):
        yield found


def _stands_in(part: Any, words: str) -> bool:
    return isinstance(part, str) and bool(_plain(part)) and _plain(part) in _plain(words)


def _plain(text: str) -> str:
    """Without what a keyboard or a transcript changes on its own: case, quotation marks, spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[‘’`´]", "'", re.sub(r"[“”]", '"', text))).strip(" .,;:!?").lower()


def _short(value: Any) -> str:
    return repr(str(value)[:60])
