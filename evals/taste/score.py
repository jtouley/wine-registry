"""How often a remark is read right, and a misheard name known:  uv run python evals/taste/score.py

Prints the tables of README.md, which also says where the remarks, the two keys, the readings and the names come from.
How things are counted was fixed before any reading was made; only what the check does with a reading came later.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz, process

from wine_registry import settings
from wine_registry.taste import kinds, names, vocabulary

HERE = Path(__file__).parent
_THINGS = ("style", "word", "axis", "grape", "place", "other")
_LOOSE = ("occasion", "dish", "other")  # in their own words: compared by the words they rest on


def _load(name: str) -> Any:
    return json.loads((HERE / f"{name}.json").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Said:
    """One thing said, from a key or from a reading. A key can name it in several right ways."""

    terms: tuple[tuple[str, str | None], ...]
    amount: str | None
    than: str | None
    feeling: str
    strength: str
    quote: str
    what: str

    @classmethod
    def of_key(cls, label: Mapping[str, Any]) -> Said:
        amount = (label["amount"] or "").replace(" ", "_") or None
        terms = tuple((kind, term) for kind, term in label["terms"])
        rest = (label[f] for f in ("than", "feeling", "strength", "quote", "what"))
        return cls(terms, amount, *rest)

    @classmethod
    def of_reading(cls, aspect: Mapping[str, Any]) -> Said:
        rest = (aspect.get(f) for f in ("amount", "than", "feeling", "strength", "quote"))
        return cls(((aspect["aspect_kind"], aspect.get("term")),), *rest, what="")  # type: ignore[arg-type]

    @property
    def things(self) -> set[tuple[str, str]]:
        """What it is about, by the ontology's names. A whole wine, a dish and the like are told apart by the words."""
        return {
            (kind, "")
            if kind in ("whole", *_LOOSE)
            else (kind, vocabulary.term_id(kind, term or "") or (term or "").lower())
            for kind, term in self.terms
        }

    @property
    def ends(self) -> list[tuple[str, str, int]]:
        """(term, the axis it moves most, which way) for every term that moves one."""
        found = []
        for kind, term in self.terms:
            moved = (
                vocabulary.effects(kind, vocabulary.term_id(kind, term or "") or "")
                if kind in ("axis", "word")
                else {}
            )
            if moved:
                axis = max(moved, key=lambda a: abs(moved[a]))
                found.append((term or "", axis, 1 if moved[axis] > 0 else -1))
        return found

    @property
    def axes(self) -> set[str]:
        return {axis for _, axis, _ in self.ends}

    @property
    def wants(self) -> int:
        """1 when they want more of it, -1 when less."""
        return 1 if (self.feeling == "liked") == (self.amount != "a_little") else -1

    @property
    def direction(self) -> str:
        if self.feeling in ("mixed", "unsure"):
            return self.feeling
        if self.than and self.amount and any(kind == "whole" for kind, _ in self.terms):
            return "+" if self.amount == "a_lot" else "-"
        return "+" if self.wants > 0 else "-"

    def end_on(self, axis: str) -> int:
        """Which end of an axis a label speaks of, 1 much of it or -1 little. A label about little of a quality can hold the
        word for it and the word for its lack ("heavy", "light"): its own description tells which was meant."""
        ends = [(term, way) for term, on, way in self.ends if on == axis]
        if len({way for _, way in ends}) == 1:
            return ends[0][1]
        spoken = self.what.lower().replace(",", " ").split()
        parts = [(part, way) for term, way in ends for part in term.lower().replace("_", " ").split()]
        named = {way for part, way in parts for word in spoken if word[:4] == part[:4]}
        if len(named) == 1:
            return named.pop()
        return 1 if self.amount == "a_little" else ends[0][1]


# --- comparing two of them ----------------------------------------------------------------------------------------------


def _same(a: Said, b: Said) -> int:
    """2 the same term, 1 the same axis, 0 another thing."""
    return 2 if a.things & b.things else int(bool(a.axes & b.axes))


def _only_loosely(a: Said, b: Said) -> bool:
    return not a.axes & b.axes and all(kind in _LOOSE for kind, _ in a.things & b.things)


def _same_way(a: Said, b: Said) -> bool:
    shared, one, two = sorted(a.axes & b.axes), a.direction, b.direction
    if not shared or one not in "+-" or two not in "+-":
        return one == two
    return a.end_on(shared[0]) * a.wants == b.end_on(shared[0]) * b.wants


def _overlap(words: str, a: Said, b: Said) -> bool:
    """Whether the two rest on some of the same words."""
    text, quotes = _plain(words), [_plain(a.quote or ""), _plain(b.quote or "")]
    if not all(quote and quote in text for quote in quotes):
        return False
    (one, long), (two, wide) = ((text.find(quote), len(quote)) for quote in quotes)
    return one < two + wide and two < one + long


def _plain(text: str) -> str:
    straight = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return " ".join(straight.split()).strip(" .,;:!?").lower()


def _pairs(words: str, these: Sequence[Said], those: Sequence[Said]) -> dict[int, int]:
    """Which are the same thing, each used once: the same term first, then the same words, then the same way."""
    likely = sorted(
        (
            (_same(a, b), _overlap(words, a, b), _same_way(a, b), -i, -j)
            for i, a in enumerate(these)
            for j, b in enumerate(those)
            if _same(a, b) and (_overlap(words, a, b) or not _only_loosely(a, b))
        ),
        reverse=True,
    )
    found: dict[int, int] = {}
    for *_, i, j in likely:
        if -i not in found and -j not in found.values():
            found[-i] = -j
    return found


def _found(words: str, key: Sequence[Said], read: Sequence[Said]) -> tuple[dict[int, int], set[int]]:
    """The labels of a key that a reading has, and all its entries that are in the key: a further entry for a label that is
    found (the grape of a place: both were named) is not read in."""
    pairs = _pairs(words, key, read)
    more = {
        j
        for j, b in enumerate(read)
        if j not in pairs.values()
        and any(_same(key[i], b) == 2 and _overlap(words, key[i], b) and _same_way(key[i], b) for i in pairs)
    }
    return pairs, {*pairs.values(), *more}


def _near(words: str, labels: Sequence[Said], entry: Said) -> bool:
    """On the words of a label where one of the two has no term of its own: neither right nor read in."""

    def loose(one: Said) -> bool:
        return all(kind == "other" for kind, _ in one.terms)

    kind = entry.terms[0][0]
    return kind not in ("grape", "place", "whole") and any(
        (loose(label) or kind == "other") and _overlap(words, label, entry) for label in labels
    )


# --- the readings -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Remark:
    words: str
    subject: tuple[str, ...]
    writer: list[Said]
    labeller: list[Said]
    agreed: list[Said]


def _remarks() -> dict[int, Remark]:
    second = {r["id"]: [Said.of_key(label) for label in r["labels"]] for r in _load("second_key")}
    found = {}
    for r in _load("remarks"):
        first, other = [Said.of_key(label) for label in r["labels"]], second[r["id"]]
        pairs = _pairs(r["words"], first, other)
        agreed = [first[i] for i, j in pairs.items() if _same_way(first[i], other[j])]
        found[r["id"]] = Remark(r["words"], tuple(filter(None, [r["subject"]])), first, other, agreed)
    return found


def _verdict(remark: Remark, aspect: Mapping[str, Any]) -> str:
    """What the check does with one entry at the first go: counts, asks for the name, or sends it back."""
    try:
        [row] = vocabulary.checked([aspect], remark.words, remark.subject)
    except ValueError:
        return "refused"
    return "asked" if row["name_is"] == names.TO_CONFIRM else "counted"


def _count(
    remarks: Mapping[int, Remark], readings: Sequence[Mapping[str, Any]], checked: bool
) -> Counter[str]:
    n: Counter[str] = Counter()
    by_id = {r["id"]: r for r in readings}
    for i, remark in remarks.items():
        entries = [a for a in by_id[i]["aspects"] if a["aspect_kind"] != "nothing"]
        verdicts = [_verdict(remark, a) for a in entries]
        read = [Said.of_reading(a) for a in entries]
        _, right = _found(remark.words, remark.agreed, read)
        for j, verdict in enumerate(verdicts):
            n[verdict] += 1
            n[f"{verdict}_right"] += j in right
        kept = [
            one for one, verdict in zip(read, verdicts, strict=True) if verdict == "counted" or not checked
        ]
        pairs, right = _found(remark.words, remark.agreed, kept)
        in_one = _found(remark.words, remark.writer, kept)[1] | _found(remark.words, remark.labeller, kept)[1]
        n["labels"] += len(remark.agreed)
        n["found"] += len(pairs)
        n["same_way"] += sum(_same_way(remark.agreed[x], kept[y]) for x, y in pairs.items())
        n["entries"] += len(kept)
        others = [one for j, one in enumerate(kept) if j not in right]
        n["not_agreed"] += len(others)
        n["read_in"] += sum(
            j not in {*right, *in_one} and not _near(remark.words, remark.writer + remark.labeller, one)
            for j, one in enumerate(kept)
        )
    return n


def _share(part: int, whole: int) -> str:
    """The share with its 95 % interval (Wilson)."""
    z, p = 1.96, part / whole
    middle, wide = p + z * z / 2 / whole, z * math.sqrt(p * (1 - p) / whole + z * z / 4 / whole / whole)
    low, high = ((middle + side * wide) / (1 + z * z / whole) for side in (-1, 1))
    return f"{part} of {whole}, {p:.0%} ({max(0, low):.0%} to {min(1, high):.0%})"


def _table(title: str, columns: Sequence[str], rows: Sequence[tuple[str, ...]]) -> Iterator[str]:
    yield f"| {' | '.join((title, *columns))} |"
    yield "|" + "---|" * (len(columns) + 1)
    yield from (f"| {' | '.join(row)} |" for row in rows)


def reading_tables() -> Iterator[str]:
    remarks = _remarks()
    both = sum(len(_pairs(r.words, r.writer, r.labeller)) for r in remarks.values())
    of_all = sum(len(r.writer) + len(r.labeller) for r in remarks.values()) - both
    yield f"The two keys have the same thing in {_share(both, of_all)}."
    yield ""
    for title, checked in (("As read", False), ("What the check lets count at the first go", True)):
        by_reader = [_count(remarks, _load(f"readings_{size}"), checked) for size in ("large", "small")]
        lines = {
            "feelings found": ("found", "labels"),
            "the right way": ("same_way", "found"),
            "read in: in neither key": ("read_in", "entries"),
            "not in both keys, the worst case": ("not_agreed", "entries"),
        }
        rows = [(name, *(_share(n[a], n[b]) for n in by_reader)) for name, (a, b) in lines.items()]
        yield from _table(title, ("large reader", "small reader"), rows)
        yield ""
    rows = [
        (name, *(f"{n[verdict]}, of these {n[f'{verdict}_right']} right" for n in by_reader))
        for name, verdict in (
            ("counted", "counted"),
            ("the person is asked about the name", "asked"),
            ("sent back to the reader", "refused"),
        )
    ]
    yield from _table("Entries", ("large reader", "small reader"), rows)


# --- a kind of wine -----------------------------------------------------------------------------------------------------


def _held(words: str, aspects: Sequence[Mapping[str, Any]], *, checked: bool) -> str:
    """Whether the things in a reading hold together: `one` kind of wine, or at least one thing that stands `alone`."""
    rows = [dict.fromkeys(vocabulary.KEPT) | dict(aspect) for aspect in aspects]
    if checked:
        try:
            rows = vocabulary.checked(aspects, words, ["it"])
        except ValueError:
            return "sent back"
    found = kinds.together([row for row in rows if row["aspect_kind"] in kinds.PARTS])
    if not found:
        return "nothing"
    return "alone" if any(len(parts) == 1 for parts in found) else "one"


def kind_tables() -> Iterator[str]:
    remarks = [remark for remark in _load("kinds") if remark["held_out"]]
    columns = [(when, size) for size in ("large", "small") for when in ("before", "now")]
    lines = {
        "one liking of several things: read as one": (True, False, "one"),
        "one of the things read as liked by itself": (True, False, "alone"),
        "kept as one": (True, True, "one"),
        "kept, with one of them liked by itself": (True, True, "alone"),
        "sent back to the reader": (True, True, "sent back"),
        "two likings in one breath: read as one": (False, False, "one"),
        "kept as one, wrongly": (False, True, "one"),
    }
    rows = []
    for name, (is_one, checked, verdict) in lines.items():
        of = [remark for remark in remarks if remark["is_one"] == is_one]
        counts = (
            sum(_held(r["words"], r["readings"][when][size], checked=checked) == verdict for r in of)
            for when, size in columns
        )
        rows.append((name, *(_share(count, len(of)) for count in counts)))
    yield from _table("A kind of wine", [f"{size} reader, {when}" for when, size in columns], rows)


# --- a wine that let them down ------------------------------------------------------------------------------------------


def _said_of_it(remark: Mapping[str, Any], size: str) -> set[str]:
    """What a reading makes of the wine: `let_down`, and `against` its grape or place, which they never said of one wine."""
    aspects = remark["readings"][size]
    names = [aspect for aspect in aspects if aspect["aspect_kind"] in ("grape", "place")]
    found = {"let_down"} & {aspect["feeling"] for aspect in aspects}
    found |= {"against"} if any(name["feeling"] in ("disliked", "let_down") for name in names) else set()
    return found | ({f"{one}, kept" for one in found} if _is_kept(remark["words"], aspects) else set())


def _is_kept(words: str, aspects: Sequence[Mapping[str, Any]]) -> bool:
    try:
        return bool(vocabulary.checked(aspects, words, ["it"]))
    except ValueError:
        return False


def let_down_tables() -> Iterator[str]:
    remarks, one_wine = _load("let_downs"), ("let_down", "disliked", "mixed", "none")
    lines = (
        ("it let them down: read as that", ("let_down",), "let_down"),
        ("kept as that", ("let_down",), "let_down, kept"),
        ("it did not: read as if it had", ("disliked", "mixed", "in_general", "none"), "let_down"),
        ("one wine: read against its grape or place", one_wine, "against"),
        ("kept against its grape or place", one_wine, "against, kept"),
        ("a grape or a place as such: read against it", ("in_general",), "against"),
    )
    rows = []
    for name, kinds_of, verdict in lines:
        of = [remark for remark in remarks if remark["is"] in kinds_of]
        counts = (sum(verdict in _said_of_it(remark, size) for remark in of) for size in ("large", "small"))
        rows.append((name, *(_share(count, len(of)) for count in counts)))
    yield from _table("A wine that let them down", ("large reader", "small reader"), rows)


# --- the names ----------------------------------------------------------------------------------------------------------


def _nearest() -> Callable[[str], str | None]:
    """What the check says of a word under the names that are most like it: the worst a reader could make of it."""
    everything = [(kind, key, name) for kind in ("grape", "place") for name, key in names.known(kind).items()]
    letters = [name.replace(" ", "") for *_, name in everything]
    # A shorter sound doesn't count, so it must not hide a longer one that does.
    least = settings.config("recommendations")["taste"]["sound_letters"]
    sounds = {i: sound for i, name in enumerate(letters) if len(sound := names.sound_of(name)) >= least}

    def said_of(word: str) -> str | None:
        nearest = (
            process.extractOne(word, letters, scorer=fuzz.ratio),
            process.extractOne(names.sound_of(word), sounds, scorer=fuzz.ratio),
        )
        found = {names.basis(kind, key, word) for _, _, i in nearest for kind, key, _ in [everything[i]]}
        return next((basis for basis in (names.SAID, names.TO_CONFIRM) if basis in found), None)

    return said_of


def _heard(row: Mapping[str, str]) -> tuple[bool, str | None]:
    """Whether the name was written down right, and what the check says to a reader who understood it."""
    key = vocabulary.term_id(row["kind"], row["name"]) or ""
    return bool(names.written(row["kind"], key, row["heard"])), names.basis(row["kind"], key, row["heard"])


def name_tables() -> Iterator[str]:
    halves = ("tuning", "held_out")
    heard = {half: [_heard(row) for row in _load("names") if row["half"] == half] for half in halves}
    wrong = {half: Counter(basis for right, basis in heard[half] if not right) for half in halves}
    said_of = _nearest()
    everyday = {half: Counter(map(said_of, words)) for half, words in _load("everyday").items()}
    answers = (
        ("counts", names.SAID),
        ("the person is asked", names.TO_CONFIRM),
        ("sent back to the reader", None),
    )
    columns = ("half it was set on", "held out")
    for title, counted in (
        ("Misheard names, under the right name", wrong),
        ("Everyday words, under the nearest name", everyday),
    ):
        rows = [
            (what, *(_share(counted[half][basis], counted[half].total()) for half in halves))
            for what, basis in answers
        ]
        yield from _table(title, columns, rows)
        yield ""


def tables() -> str:
    return "\n".join(
        [*reading_tables(), "", *kind_tables(), "", *let_down_tables(), "", *name_tables()]
    ).strip()


if __name__ == "__main__":
    print(tables())
