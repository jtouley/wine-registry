"""Which wine is it: what is on record about each wine, its id, and recognising one the cellar already knows.

The rule by which one statement outranks another is the contract's (raw_wine_records); dbt applies the same rule to
build dim_wines.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz

from .. import contracts, ontology, settings
from ..lake import Lake

Facts = dict[str, Any]
RECORDS = "raw_wine_records"
_ABOUT_THE_LINE = ("record_id", "wine_id", "source", "photo_sha256", "recorded_at")
FIELDS = tuple(c for c in contracts.load(RECORDS).columns if c not in _ABOUT_THE_LINE)
NAMES = ("producer", "cuvee", "appellation_label")
# Letters that Unicode does not take apart into a base letter and an accent.
_LETTERS = str.maketrans({"œ": "oe", "æ": "ae", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"})


@dataclass(frozen=True)
class Identity:
    wine_id: str
    known: bool
    why: str


# --- what is on record ----------------------------------------------------------------------------------------------


def merged(records: Iterable[Mapping[str, Any]]) -> dict[str, Facts]:
    """wine_id to its facts: for each field the strongest source that states it, then its latest line."""
    strongest_first = contracts.enum(RECORDS, "source")
    wines: dict[str, Facts] = {}
    for line in sorted(records, key=lambda r: (-strongest_first.index(r["source"]), r["recorded_at"])):
        wine = wines.setdefault(line["wine_id"], {})
        overlay(wine, {f: line[f] for f in FIELDS if line[f] not in (None, [])})
    return wines


def overlay(wine: Facts, stated: Mapping[str, Any]) -> None:
    """Lay a stronger statement over the facts. A vintage and "non-vintage" exclude each other."""
    if stated.get("is_nv"):
        wine.pop("vintage", None)
    wine.update(stated)
    if stated.get("vintage") is not None:
        wine["is_nv"] = False


def on_record(lake: Lake) -> dict[str, Facts]:
    return merged(lake.rows(RECORDS))


def when(wine: Mapping[str, Any]) -> str:
    """The vintage; 'nv' when the wine is stated to have none; 'undated' when nobody said."""
    return str(wine.get("vintage") or ("nv" if wine.get("is_nv") else "undated"))


# --- ids ------------------------------------------------------------------------------------------------------------


def wine_id_for(
    producer: str,
    cuvee: str | None = None,
    appellation_label: str | None = None,
    vintage: int | None = None,
    is_nv: bool | None = None,
) -> str:
    parts = [
        _slug(producer),
        _slug(cuvee),
        _slug(appellation_label),
        when({"vintage": vintage, "is_nv": is_nv}),
    ]
    return "-".join(p for p in parts if p)


def _slug(text: str | None) -> str:
    plain = unicodedata.normalize("NFKD", (text or "").casefold().translate(_LETTERS))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    words = re.findall(r"[a-z0-9]+", plain)
    if any(c.isalpha() and not c.isascii() for c in plain):
        # Another alphabet: a digest keeps two such names apart.
        words.append(hashlib.sha256(plain.encode()).hexdigest()[:8])
    return "-".join(words)


# --- recognising a wine ---------------------------------------------------------------------------------------------


def identify(wine: Mapping[str, Any], known: Mapping[str, Mapping[str, Any]]) -> Identity:
    """The wine of `known` that this is, else a new id, and why. Never a wine of another vintage."""
    names = {f: wine.get(f) for f in NAMES}
    own = wine_id_for(
        names["producer"] or "",
        names["cuvee"],
        names["appellation_label"],
        wine.get("vintage"),
        wine.get("is_nv"),
    )
    alike = [(_closeness(wine, other), wine_id) for wine_id, other in known.items() if same_wine(wine, other)]
    if alike:
        closeness, wine_id = max(alike, key=lambda a: (a[1] == own, a[0], a[1]))
        spelling = "the same names" if closeness == 100 else "the same names but for spelling"
        return Identity(wine_id, True, f"{spelling} and the same vintage ({when(wine)})")
    # The id is taken when only the colour differs, or when the owner has since corrected that wine's names.
    base = f"{own}-{wine['colour']}" if own in known and wine.get("colour") else own
    free = next(i for i in (base, *(f"{base}-{n}" for n in range(2, 1000))) if i not in known)
    return Identity(free, False, "no wine on record has these names and this vintage")


def same_wine(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    colours = {_colour(a), _colour(b)}
    if when(a) != when(b) or len(colours - {None}) > 1:
        return False
    # "Lirac Blanc" and a white "Lirac" say the same; without a known colour the word is a difference.
    said_twice = set() if None in colours else _colour_words()
    first, second = ([w for w in _words(wine, NAMES) if w not in said_twice] for wine in (a, b))
    return _same_words(first, second)


def contradiction(label: Mapping[str, Any], wine: Mapping[str, Any]) -> str | None:
    """Why a label cannot be of this wine, or None when nothing on it speaks against that."""
    if None not in (label.get("producer"), wine.get("producer")):
        a, b = _words(label, ("producer",)), _words(wine, ("producer",))
        # A back label often names the firm in full: the shorter name must be contained in the longer.
        if not (_covered(a, b) or _covered(b, a)):
            return f"the label reads {label['producer']!r}, the wine is by {wine['producer']!r}"
    if (
        label.get("cuvee")
        and wine.get("cuvee")
        and not _covered(_words(label, ("cuvee",)), _words(wine, NAMES))
    ):
        return f"the label reads {label['cuvee']!r}, the wine is {wine['cuvee']!r}"
    if "undated" not in (when(label), when(wine)) and when(label) != when(wine):
        return f"the label reads {when(label)}, the wine is {when(wine)}"
    if None not in (_colour(label), _colour(wine)) and _colour(label) != _colour(wine):
        return f"the label shows a {_colour(label)} wine, the wine is {_colour(wine)}"
    return None


def fits(label: Mapping[str, Any], wine: Mapping[str, Any]) -> bool:
    """Whether the label is, by its own words, of this wine: the same producer and the same stated vintage."""
    if not label.get("producer") or not label.get("vintage") or when(label) != when(wine):
        return False
    same_producer = _same_words(_words(label, ("producer",)), _words(wine, ("producer",)))
    return same_producer and contradiction(label, wine) is None


def _rules() -> dict[str, Any]:
    return settings.config("extraction")["matching"]


def _words(wine: Mapping[str, Any], fields: Iterable[str]) -> list[str]:
    text = " ".join(wine.get(f) or "" for f in fields)
    words = ontology.normalise(text).split()
    # The ontology's names are Latin, so its rule drops a word in another alphabet. Here it still tells wines apart.
    words += [w for w in text.casefold().split() if not w.isascii() and not ontology.normalise(w)]
    ignored = _rules()["ignored_words"]
    return [w for w in words if w not in ignored] or words


def _colour_words() -> set[str]:
    return {word for words in _rules()["colour_words"].values() for word in words}


def _colour(wine: Mapping[str, Any]) -> str | None:
    """The stated colour, else the one its names say in a word."""
    if wine.get("colour"):
        return wine["colour"]
    words = _words(wine, ("cuvee", "appellation_label"))
    said = [colour for colour, names in _rules()["colour_words"].items() if set(words) & set(names)]
    return said[0] if len(said) == 1 else None


def _same_words(a: list[str], b: list[str]) -> bool:
    """The same words but for spelling. Comparing only what is left over keeps a long shared part, such as producer
    and appellation, from hiding that the vineyard is another one."""
    a, b = [w for w in a if w not in b], [w for w in b if w not in a]
    split_elsewhere = "".join(a) == "".join(b)  # "Mont Fictif", "Montfictif"
    return split_elsewhere or (_covered(a, b) and _covered(b, a))


def _covered(a: list[str], b: list[str]) -> bool:
    """Every word of `a` is in `b`, but for spelling."""
    return all(word in b or any(_spelled_alike(word, other) for other in b) for word in a)


def _spelled_alike(a: str, b: str) -> bool:
    if any(c.isdigit() for c in a + b):  # "Cuvée 7" is not "Cuvée 8"
        return a == b
    return fuzz.ratio(a, b) >= _rules()["min_word_similarity"]


def _closeness(a: Mapping[str, Any], b: Mapping[str, Any]) -> float:
    return fuzz.ratio(*(" ".join(sorted(_words(w, NAMES))) for w in (a, b)))
