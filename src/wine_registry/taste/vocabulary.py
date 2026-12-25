"""What a reading of someone's words may say: the aspects of wine, their terms in the ontology, and the checks on them.

The assistant they talk to does the reading. It gets `to_read()`; what it hands in goes through `checked()`.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Collection, Iterator, Mapping, Sequence
from functools import cache
from typing import Any

from .. import contracts, ontology, settings
from . import kinds, names

REMARKS, READINGS = "raw_taste_remarks", "raw_taste_readings"
PROMPT = settings.CONFIG / "taste_prompt.md"
_FIELDS = (
    *("aspect_kind", "term", "heard", "part_of", "amount", "than"),
    *("feeling", "strength", "sureness", "quote"),
)
KEPT = (
    *_FIELDS,
    "name_is",
)  # and how a name is known: the program works it out, unless the reader settled it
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
        "remark": {f: _described(REMARKS, f) for f in ("kind", "meant_for", "said_by")},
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
    of_qualities = [word for ends in own["qualities"].values() for end in ends.values() for word in end]
    return dict.fromkeys([*own["known"], *of_qualities], {}) | found | own["several"]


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
    aspects: Sequence[Mapping[str, Any]],
    words: str,
    subject: Sequence[str] = (),
    *,
    on_record: Collection[str] = (),
    asked: Collection[str] = (),
    is_sparkling: bool = False,
    fault_ruled_out: bool = False,
) -> list[dict[str, Any]]:
    """The aspects as they are kept. `subject` is the names of what the words are about, `on_record` the wine_ids that a
    comparison may name, `asked` those of their words that they were asked about: which name did they mean?, `is_sparkling`
    whether one of the wines is known to be. Raises ValueError with everything that is wrong with them, so that the reader
    can put it right in one go: nothing is kept that their words don't bear out."""
    kept: list[dict[str, Any]] = []
    wrong = []
    fault = None if fault_ruled_out else _fault(words, is_sparkling or _is_of_sparkling(words, *subject))
    for number, aspect in enumerate(aspects, 1):
        if not isinstance(aspect, Mapping):
            wrong.append(f"aspect {number}: it is {_short(aspect)} and not an object with its fields")
            continue
        row = dict.fromkeys(KEPT) | {name: aspect.get(name) or _USUAL.get(name) for name in KEPT}
        found = [
            *(f"there is no field {name!r}" for name in aspect if name not in KEPT),
            *(f"{name} is text, not {_short(row[name])}" for name in KEPT if not _is_text(row[name])),
        ]
        found = found or [
            *_problems(row, words, subject, on_record, asked),
            *_fault_problems(row, fault),
        ]
        wrong += [f"aspect {number}: {problem}" for problem in found]
        if row not in kept:
            kept.append(row)
    kinds.as_sure(kept)
    if wrong := wrong or [*kinds.problems(kept, words)]:
        raise ValueError(
            f"Nothing was written. {'; '.join(wrong)}. Put it right and send all of them again. What has no term goes in as"
            " `other`; what they did not say is left out."
        )
    return kept or [{name: "nothing" if name == "aspect_kind" else None for name in KEPT}]


def _is_text(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _problems(
    row: dict[str, Any],
    words: str,
    subject: Sequence[str],
    on_record: Collection[str],
    asked: Collection[str],
) -> Iterator[str]:
    """What is wrong with one aspect. A term is replaced by the ontology's own name for it, and a wine's name by the part of
    it that they said."""
    yield from _wrong_values(row)
    kind, term = row["aspect_kind"], row["term"]
    yield from _wrong_words(row, words)
    if kind not in _NAMED:
        row["heard"] = row["name_is"] = None
    if row["than"] is not None and row["than"] not in on_record:
        yield from _wrong_wine(row, "than", words, subject)
    if kind == "whole":
        if term is None and not subject:
            yield "a judgement of the whole needs the wine it is about, or in `term` what they called it"
        elif term is not None and _is_the_wine_itself(term, subject):
            row["term"] = None
        elif term is not None:
            yield from _wrong_wine(row, "term", words, subject)
    elif not (term or "").strip():
        yield "it names no term"
    elif kind in contracts.enum(READINGS, "aspect_kind"):
        yield from _wrong_term(row, words, asked)


def _wrong_words(row: Mapping[str, Any], words: str) -> Iterator[str]:
    if not stands_in(row["quote"], words):
        yield f"the quote {_short(row['quote'])} is not in their words: copy whole words, letter for letter"
    if row["part_of"] is not None and not stands_in(row["part_of"], words):
        yield f"part_of has the words that name the kind of wine, and {_short(row['part_of'])} is not in theirs"


def _wrong_values(row: Mapping[str, Any]) -> Iterator[str]:
    for name in ("aspect_kind", *_STATED, "amount", "name_is"):
        allowed = [v for v in contracts.enum(READINGS, name) if v != "nothing"]
        if row[name] not in allowed and not (name in ("amount", "name_is") and row[name] is None):
            yield f"{name} is one of {', '.join(allowed)}, not {_short(row[name])}"
    kind, compared = row["aspect_kind"], row["than"] is not None
    if compared and row["amount"] is None:
        yield "a comparison says in `amount` whether this wine has or is more (a_lot) or less (a_little) than the other"
    if row["amount"] and not compared and kind not in _IN_AMOUNTS:
        yield f"outside a comparison a {kind} has no amount"
    if row["feeling"] in ("disliked", "let_down") and row["strength"] == "favourite":
        yield "a favourite is not disliked, and lets nobody down"
    if row["feeling"] == "let_down" and (compared or row["amount"] or kind not in ("whole", "other")):
        yield "let_down is for a wine, or in `other` for what had promised more, without `than` or `amount`"
    if (kind, compared, row["feeling"], row["amount"]) == ("whole", True, "disliked", "a_lot"):
        yield (
            "it says that they like this wine more than the other one and dislike it: `a_little` if it is the worse of the"
            " two; what they think of it on its own is an entry without `than`"
        )


def _wrong_term(row: dict[str, Any], words: str, asked: Collection[str]) -> Iterator[str]:
    kind, term = row["aspect_kind"], row["term"]
    if kind in _FREE:
        row["term"] = " ".join(term.split())[:80]
        if added := [word for word in _tokens(term) if word not in _tokens(words)]:
            yield f"{_short(term)} is not how they put it: they did not say {', '.join(map(repr, added))}"
        return
    row["term"] = known = term_id(kind, term)
    if known is None:
        yield f"the ontology has no {kind} {_short(term)}"
    elif kind in _NAMED:
        yield from name_problems(row, words, asked)
    elif kind in ("word", "style"):
        if row["amount"] is None and _is_denied(known, words):
            yield f"they said that it was not {_short(known)}: give `amount`, a_little for little or none of it"
        if not is_in_quote(row):
            row["sureness"] = "likely"


def _is_denied(term: str, words: str) -> bool:
    """Whether they only ever said "not crisp", and never that it was crisp."""
    denied = settings.ontology("taste_words")["denied"]
    called, said = re.escape(ontology.normalise(term.replace("_", " "))), ontology.normalise(words)
    before = rf"\b(?:{'|'.join(denied['by'])})(?: (?:{'|'.join(denied['between'])}))* "
    return 0 < len(re.findall(rf"\b{called}\b", said)) == len(re.findall(before + rf"{called}\b", said))


def is_in_quote(row: Mapping[str, Any]) -> bool:
    """Whether a tasting word or a style stands in the words the aspect rests on, "crispness" for crisp too."""
    quoted = _tokens(row["quote"] or "")
    return all(
        any(said.startswith(word) for said in quoted) for word in _tokens(row["term"].replace("_", " "))
    )


def _is_of_sparkling(*texts: str) -> bool:
    """Whether words or names speak of a sparkling wine."""
    told_by = {
        *settings.ontology("name_normalisation")["sparkling_words"],
        *settings.ontology("taste_words")["lost_bubbles"]["of"],
    }
    return any(
        f" {ontology.normalise(word)} " in f" {ontology.normalise(t)} " for t in texts for word in told_by
    )


def _fault(words: str, is_sparkling: bool) -> str | None:
    """Why the bottle itself may be to blame: its cork, or bubbles that were gone. The reader sees whether it is."""
    own, said = settings.ontology("taste_words"), f" {ontology.normalise(words)} "
    if named := next((f for f in own["faults"] if f" {f} " in said), None):
        return f"they speak of {named!r}, and a spoiled bottle says nothing of their taste"
    if is_sparkling and (named := next((f for f in own["lost_bubbles"]["said"] if f" {f} " in said), None)):
        return f"{named!r} can mean that the bubbles were gone, which says nothing of their taste: ask them"
    return None


def _fault_problems(row: Mapping[str, Any], fault: str | None) -> Iterator[str]:
    """What a bottle's fault says of their taste: nothing."""
    if (term := ontology.normalise(row["term"] or "")) in settings.ontology("taste_words")["faults"]:
        yield f"{term!r} is a fault of the bottle and not their taste: leave it out"
    elif fault and row["feeling"] in ("disliked", "mixed", "let_down"):
        yield (
            f"{fault}. Leave out what they disliked about it. If they said that the bottle was not to blame, or mean another"
            " wine, send all of it again with fault_ruled_out"
        )


def _wrong_wine(row: dict[str, Any], field: str, words: str, subject: Sequence[str]) -> Iterator[str]:
    """Another wine is known by what they called it. A reader fills in the rest of the name ("Domaine Quillo Sancerre" for
    "the Quillo"): only their part of it is kept. The wine that the words are about is on record with its whole name."""
    given, said = row[field], _tokens(words)
    common = settings.config("recommendations")["matching"]
    own = [w for w in _tokens(given) if w not in {*common["generic_words"], *common["wine_words"]}]
    if stands_in(given, words) or (own and any(set(own) <= set(_tokens(name)) for name in subject)):
        return
    if own and own[0] in said:
        row[field] = " ".join(w for w in given.split() if set(_tokens(w)) & set(own) & set(said))
    else:
        yield f"they did not speak of {_short(given)}: in `{field}` give what they called the wine"


def _is_the_wine_itself(term: str, subject: Sequence[str]) -> bool:
    """Whether a reader named the wine that the remark is about once more. "The other Chablis" is another one."""
    common = settings.config("recommendations")["matching"]["generic_words"]
    own = {*_tokens(term)} - {*common, *settings.ontology("taste_words")["pointing"]}
    return bool(_tokens(term)) and any(own <= {*_tokens(name)} for name in subject)


def name_problems(row: dict[str, Any], words: str, asked: Collection[str] = ()) -> Iterator[str]:
    """A name counts when it stands in the words. When it only sounds like them, the reader settles a plain slip, and of
    anything else they are asked. `asked` are the words that they were asked about: whatever name they answer with holds."""
    kind, key, heard = row["aspect_kind"], row["term"], row["heard"]
    settled, row["name_is"] = row.get("name_is"), None
    if heard is None:
        heard = names.written(kind, key, words)
        if heard is None:
            yield f"they did not name the {kind} {ontology.name(kind, key)}, or `heard` lacks the words that do"
            return
    elif not stands_in(heard, words):
        yield f"the words {_short(heard)} in `heard` are not in theirs"
        return
    if settled == names.CONFIRMED and any(_plain(heard) == _plain(one) for one in asked):
        row |= {"heard": heard, "name_is": names.CONFIRMED, "sureness": "clear"}
        return
    row["name_is"] = names.basis(kind, key, heard)
    if row["name_is"] is None:
        # The name it is more like is left out: a reader that is told one takes it.
        yield f"{heard!r} is too far from {ontology.name(kind, key)}: ask them which {kind} they mean"
    elif row["name_is"] == names.TO_CONFIRM:
        row["heard"] = heard
        if settled == names.UNDERSTOOD:
            yield from _wrong_slip(row)


def _wrong_slip(row: dict[str, Any]) -> Iterator[str]:
    """The reader took it for a plain slip: is it one?"""
    kind, key, heard = row["aspect_kind"], row["term"], row["heard"]
    if names.may_be_a_slip(kind, key, heard):
        row["name_is"] = names.UNDERSTOOD
    else:
        yield f"{heard!r} can mean something else than {ontology.name(kind, key)}: leave name_is out, and ask them"


def stands_in(part: str | None, words: str) -> bool:
    """Whether it stands in the words, whole words for whole words."""
    wanted = _plain(part or "")
    return bool(wanted) and re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", _plain(words)) is not None


def are_the_same(one: str, other: str) -> bool:
    """Whether two texts are word for word the same, but for what a keyboard or a transcript changes."""
    return _plain(one) == _plain(other)


def _tokens(text: str) -> list[str]:
    return ontology.normalise(text).split()


def _plain(text: str) -> str:
    """Without what a keyboard or a transcript changes on its own: case, quotation marks, dashes, spaces, and how a letter
    with its accent is stored."""
    for pattern, usual in ((r"[‘’`´]", "'"), (r"[“”]", '"'), (r"[‐‑‒–—]", "-"), (r"\s+", " ")):
        text = re.sub(pattern, usual, text)
    return unicodedata.normalize("NFC", text).strip(" .,;:!?").lower()


def _short(value: Any) -> str:
    return repr(str(value)[:60])
