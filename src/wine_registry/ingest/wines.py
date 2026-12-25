"""Which wine is it: what is on record about each wine, its id, and recognising one the cellar already knows.

The rule by which one statement outranks another is the contract's (raw_wine_records); dbt applies the same rule to
build dim_wines.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz

from .. import contracts, ontology, settings
from ..lake import Lake

Facts = dict[str, Any]
RECORDS = "raw_wine_records"
_ABOUT_THE_LINE = ("record_id", "wine_id", "source", "photo_sha256", "recorded_at")
FIELDS = tuple(c for c in contracts.load(RECORDS).columns if c not in _ABOUT_THE_LINE)
NAMES = ("producer", "cuvee", "appellation_label", "classification")
# Two wines may share their names and vintage. When both state one of these and it differs, they are two all the same.
TRAITS = ("colour", "sweetness", "is_sparkling", "grapes")
# Where the words of a name may stand on another label of the same wine.
_MAY_STAND_IN = {
    "producer": ("producer", "cuvee"),
    "cuvee": NAMES,
    "appellation_label": ("cuvee", "appellation_label"),
    "classification": NAMES,
}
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
    return merged(latest(lake, RECORDS).values())


def latest(lake: Lake, table: str) -> dict[str, dict[str, Any]]:
    """The rows of a raw table by key, as the tables hold them: of several lines with one key, the latest."""
    contract = contracts.load(table)
    [key], newest = contract.primary_key, contract.custom("latestBy")
    rows: dict[str, dict[str, Any]] = {}
    for line in lake.rows(table):
        if line[key] not in rows or line[newest] >= rows[line[key]][newest]:
            rows[line[key]] = line
    return rows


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
    classification: str | None = None,
) -> str:
    named = [_slug(producer), _slug(cuvee), _slug(appellation_label)]
    # As the ontology reads it: without a classification of estates, and nothing twice ("Chianti Riserva", "Riserva").
    said = ontology.normalise(" ".join((producer, cuvee or "", appellation_label or ""))).split()
    rank = "-".join(w for w in ontology.normalise(classification or "").split() if w not in said)
    return "-".join(p for p in (*named, rank, when({"vintage": vintage, "is_nv": is_nv})) if p)


def new_id(wine: Mapping[str, Any], known: Mapping[str, Mapping[str, Any]]) -> str:
    """An id no wine of `known` has. When the names and the vintage are another wine's too, it goes on with what sets
    this one apart, and with a number when nothing stated does."""
    base = _own_id(wine)
    while base in known:
        apart = next(_set_apart(wine, known[base]), None)
        if apart is None or f"-{apart}-" in f"{base}-":
            break
        base = f"{base}-{apart}"
    return next(i for i in (base, *(f"{base}-{n}" for n in range(2, 1000))) if i not in known)


def _own_id(wine: Mapping[str, Any]) -> str:
    return wine_id_for(
        wine.get("producer") or "",
        wine.get("cuvee"),
        wine.get("appellation_label"),
        wine.get("vintage"),
        wine.get("is_nv"),
        wine.get("classification"),
    )


def _set_apart(wine: Mapping[str, Any], other: Mapping[str, Any]) -> Iterator[str]:
    """What is stated of this wine and not of the other, as parts of an id; first where the two contradict."""
    for trait in sorted(TRAITS, key=lambda t: not unlike(t, wine, other)):
        stated, others = _value(wine, trait), _value(other, trait)
        if stated is None or (others is not None and not unlike(trait, wine, other)):
            continue
        if trait == "grapes":
            stated = [g for g in stated if not _among([g], others or [], loosely=True)][:1]
        yield _slug(worded(trait, stated))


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
    own = _own_id(wine)
    # What was learnt of the grapes' names since counts only when no wine is alike without it, so that the wines on
    # record keep their ids.
    for loosely in (False, True):
        if alike := [
            (_closeness(wine, other), wine_id)
            for wine_id, other in known.items()
            if same_wine(wine, other, loosely)
        ]:
            break
    if alike:
        closeness, wine_id = max(alike, key=lambda a: (a[1] == own, a[0], a[1]))
        spelling = "the same names" if closeness == 100 else "the same names but for spelling"
        return Identity(wine_id, True, f"{spelling} and the same vintage ({when(wine)})")
    return Identity(
        new_id(wine, known), False, "no wine on record has these names, this vintage and these traits"
    )


def same_wine(a: Mapping[str, Any], b: Mapping[str, Any], loosely: bool = True) -> bool:
    """The same names and vintage, and no trait that both state and that differs."""
    if when(a) != when(b) or any(unlike(trait, a, b, loosely) for trait in TRAITS):
        return False
    # "Lirac Blanc" and a white "Lirac" say the same; without a known colour the word is a difference.
    said_twice = set() if None in (_colour(a), _colour(b)) else _colour_words()
    first, second = ([w for w in _words(wine, NAMES) if w not in said_twice] for wine in (a, b))
    return _same_words(first, second)


def unlike(field: str, a: Mapping[str, Any], b: Mapping[str, Any], loosely: bool = True) -> bool:
    """Both state it, and not the same but for spelling. Of the grapes one may name only a part. `loosely`: a grape's
    name may be cut off, "Sauvignon Bl", or newer in the ontology than the wines on record."""
    one, other = _value(a, field), _value(b, field)
    if one is None or other is None:
        return False
    if field == "grapes":
        return not (_among(one, other, loosely) or _among(other, one, loosely))
    if field in TRAITS or not isinstance(one, str):
        return one != other
    return not _same_words(_words(a, (field,)), _words(b, (field,)))


def contradiction(
    label: Mapping[str, Any], wine: Mapping[str, Any], least: float | None = None
) -> str | None:
    """Why a label cannot be of this wine, or None when nothing on it speaks against that.

    A name may be shorter on one side: a back label gives the firm in full, a front label the vineyard alone. `least`
    is how alike two words must be to count as one; without it, as alike as for one wine.
    """
    for field in NAMES:
        if label.get(field) and wine.get(field) and _names_apart(field, label, wine, least):
            by = "by " if field == "producer" else ""
            return f"the label reads {label[field]!r}, the wine is {by}{wine[field]!r}"
    if "undated" not in (when(label), when(wine)) and when(label) != when(wine):
        return f"the label reads {when(label)}, the wine is {when(wine)}"
    peak = min((wine[f] for f in ("peak_start", "peak_end") if wine.get(f)), default=None)
    if peak and label.get("vintage") and peak < label["vintage"]:
        return f"the label reads {label['vintage']}, and the peak on record is {peak}"
    for trait in TRAITS:
        if unlike(trait, label, wine):
            said, held = (worded(trait, _value(w, trait)) for w in (label, wine))
            return f"the label says {said}, the wine is {held}"
    return None


def may_be(label: Mapping[str, Any], wine: Mapping[str, Any]) -> bool:
    """Whether to ask if the label is of this wine: some name on both, and nothing that speaks against it.

    More generous with spelling than `same_wine`: to ask once too often costs an answer, not to ask a second bottle.
    """
    named = any(label.get(f) and wine.get(f) for f in NAMES)
    return named and contradiction(label, wine, _rules()["min_word_similarity_to_ask"]) is None


def fits(label: Mapping[str, Any], wine: Mapping[str, Any]) -> bool:
    """Whether the label is, by its own words, of this wine: the same producer, the same stated vintage, and no name
    that the wine does not have."""
    if not label.get("producer") or not label.get("vintage") or when(label) != when(wine):
        return False
    same_producer = _same_words(_words(label, ("producer",)), _words(wine, ("producer",)))
    named = [w for w in _words(label, ("cuvee", "classification")) if w not in _colour_words()]
    return same_producer and _covered(named, _words(wine, NAMES)) and contradiction(label, wine) is None


def _names_apart(field: str, label: Mapping[str, Any], wine: Mapping[str, Any], least: float | None) -> bool:
    """Neither name is a part of what the other side is called. Colours are compared as colours."""
    colours = set() if field == "producer" else _colour_words()

    def words(of: Mapping[str, Any], fields: Iterable[str]) -> list[str]:
        return [w for w in _words(of, fields) if w not in colours]

    return not any(
        _covered(words(one, (field,)), words(other, _MAY_STAND_IN[field]), least)
        for one, other in ((label, wine), (wine, label))
    )


def _value(wine: Mapping[str, Any], field: str) -> Any:
    """The value, None when it is not stated."""
    value = _colour(wine) if field == "colour" else wine.get(field)
    return None if value == [] else value


def worded(field: str, value: Any) -> str:
    """A value as a person would say it."""
    if field == "is_sparkling":
        return "sparkling" if value else "still"
    return ", ".join(value) if isinstance(value, list) else str(value).replace("_", " ")


def _among(grapes: Iterable[str], others: Iterable[str], loosely: bool) -> bool:
    return all(any(_same_grape(grape, other, loosely) for other in others) for grape in grapes)


def _same_grape(a: str, b: str, loosely: bool) -> bool:
    ids = ontology.settled_grape(a), ontology.settled_grape(b)
    if None not in ids and ids[0] == ids[1]:
        return True
    one, other = (_words({"grape": g}, ("grape",)) for g in (a, b))
    if None in ids and (_covered(one, other) or _covered(other, one)):
        return True
    return loosely and ontology.may_be_one_grape(a, b)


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


def _covered(a: list[str], b: list[str], least: float | None = None) -> bool:
    """Every word of `a` is in `b`, but for spelling."""
    least = _rules()["min_word_similarity"] if least is None else least
    return all(word in b or any(_spelled_alike(word, other, least) for other in b) for word in a)


def _spelled_alike(a: str, b: str, least: float) -> bool:
    if any(c.isdigit() for c in a + b):  # "Cuvée 7" is not "Cuvée 8"
        return a == b
    return fuzz.ratio(a, b) >= least


def _closeness(a: Mapping[str, Any], b: Mapping[str, Any]) -> float:
    return fuzz.ratio(*(" ".join(sorted(_words(w, NAMES))) for w in (a, b)))
