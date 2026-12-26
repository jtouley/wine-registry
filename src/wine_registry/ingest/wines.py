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
from operator import itemgetter
from typing import Any

from rapidfuzz import fuzz

from .. import contracts, ontology, settings
from ..lake import Lake, LakeError

Facts = dict[str, Any]
RECORDS = "raw_wine_records"
THE_OWNER = ("owner", "seed")  # sources that are the owner's own word
_ABOUT_THE_LINE = ("record_id", "wine_id", "source", "photo_sha256", "photo_label", "recorded_at")
FIELDS = tuple(c for c in contracts.load(RECORDS).columns if c not in _ABOUT_THE_LINE)
NAMES = ("producer", "cuvee", "appellation_label", "classification")
# Two wines may share their names and vintage. When both state one of these and it differs, they are two all the same.
OF_THE_YEAR = ("vintage", "is_nv", "no_year_on_label")  # of these one can be true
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
    """wine_id to its facts: for each field the strongest source that states it, then its latest line. The shares of the
    grapes come with their names, see `_with_shares`."""
    strongest_first = contracts.enum(RECORDS, "source")
    wines: dict[str, Facts] = {}
    newest_first = sorted(records, key=lambda r: r["recorded_at"], reverse=True)
    by_strength = sorted(newest_first, key=lambda r: strongest_first.index(r["source"]))
    named: dict[str, Mapping[str, Any]] = {}  # the line whose grapes count
    for line in by_strength:
        wine = wines.setdefault(line["wine_id"], {})
        settled = any(wine.get(f) for f in OF_THE_YEAR)  # by a stronger statement
        found = {
            f: line[f]
            for f in FIELDS
            if line[f] not in (None, []) and f not in wine and not (settled and f in OF_THE_YEAR and line[f])
        }
        if "grapes" in found:
            named[line["wine_id"]] = line
        wine.update(found)
    for wine_id, wine in wines.items():
        if wine.get("vintage"):
            wine["is_nv"] = False
        if wine.pop("grape_shares", None):
            wine.update(_with_shares(named[wine_id], (r for r in by_strength if r["wine_id"] == wine_id)))
    return wines


def _with_shares(named: Mapping[str, Any], lines: Iterable[Mapping[str, Any]]) -> Facts:
    """The grapes and their shares, always from one line, or the shares of one list would stand beside the names of
    another. That is the line whose grapes count. If it has no shares, it is the strongest one that has some and names
    all of its grapes, and was written after it or names no other. A line from before with more grapes stays out: somebody
    named fewer since. The order stays that of the line that counts, and what only the other one names comes last."""
    grapes = _grape_keys(named)
    for line in (named, *lines):
        others = _grape_keys(line)
        later = line["recorded_at"] > named["recorded_at"]
        if line["grape_shares"] and (grapes == others or (later and grapes < others)):
            if line is not named:
                line = _in_order_of(named, line)
            return {"grapes": line["grapes"], "grape_shares": line["grape_shares"]}
    return {}


def _in_order_of(named: Mapping[str, Any], line: Mapping[str, Any]) -> Facts:
    order = [ontology.grape_key(grape) for grape in named["grapes"]]

    def place(one: tuple[str, float | None]) -> int:
        key = ontology.grape_key(one[0])
        return order.index(key) if key in order else len(order)

    grapes, shares = zip(
        *sorted(zip(line["grapes"], line["grape_shares"], strict=True), key=place), strict=True
    )
    return {"grapes": list(grapes), "grape_shares": list(shares)}


def same_grapes(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return bool(a.get("grapes")) and _grape_keys(a) == _grape_keys(b)


def _grape_keys(line: Mapping[str, Any]) -> set[str]:
    return {ontology.grape_key(grape) for grape in line.get("grapes") or []}


def overlay(wine: Facts, stated: Mapping[str, Any]) -> None:
    """Lay a stronger statement over the facts. A vintage, "non-vintage" and "the label states no year" exclude each
    other."""
    if any(stated.get(f) for f in OF_THE_YEAR):
        for f in OF_THE_YEAR:
            wine.pop(f, None)
    wine.update(stated)
    if stated.get("vintage"):
        wine["is_nv"] = False


def not_on_record(
    stated: Mapping[str, Any], wine: Mapping[str, Any], said: Iterable[Mapping[str, Any]]
) -> Facts:
    """What nobody has stated of the wine yet; `said` are the lines about it. The shares of its grapes come with their
    names, which are then stated again. Not when a grape on record would be missing, and not when it was said before: then
    somebody named other grapes since, and a label that is sent again must not undo that."""
    new = {k: v for k, v in stated.items() if wine.get(k) in (None, [])}
    if "grape_shares" in new and "grapes" not in new:
        again = any(
            same_grapes(line, stated) and line["grape_shares"] == stated["grape_shares"] for line in said
        )
        if again or not _grape_keys(wine) <= _grape_keys(stated):
            del new["grape_shares"]
        else:
            new["grapes"] = stated["grapes"]
    return new


def shares_left_out(stated: Mapping[str, Any], new: Mapping[str, Any], wine: Mapping[str, Any]) -> str | None:
    """What to say when `not_on_record` leaves the shares out though the wine has none."""
    if not stated.get("grape_shares") or new.get("grape_shares") or wine.get("grape_shares"):
        return None
    return (
        f"How much there is of each grape was left out ({worded('grape_shares', stated['grape_shares'])} of"
        f" {worded('grapes', stated['grapes'])}), since the grapes on record are {worded('grapes', wine['grapes'])}."
    )


def names_before(records: Iterable[Mapping[str, Any]]) -> dict[str, list[Facts]]:
    """The names that were read on one photo or on an order and corrected from a later photo, by wine_id. A label can
    show only a part of a name, and another photo of it still shows that part; so does the next order of the shop."""
    records = sorted(records, key=lambda r: r["recorded_at"])
    now, read = merged(records), [r for r in records if r["source"] in ("extraction", "order")]
    found: dict[str, list[Facts]] = {}
    for n, line in enumerate(read):
        later = [r for r in read[n + 1 :] if r["wine_id"] == line["wine_id"]]
        wine = now[line["wine_id"]]
        old = {
            f: line[f] for f in NAMES if line[f] and line[f] != wine[f] and wine[f] in [r[f] for r in later]
        }
        if old:
            found.setdefault(line["wine_id"], []).append(old)
    return found


def on_record(lake: Lake) -> dict[str, Facts]:
    return merged(latest(lake, RECORDS).values())


def named(lake: Lake) -> dict[str, Facts]:
    """The same for an answer that only names them: a line of a newer version is passed over, and stops nothing."""
    return merged(_latest(RECORDS, contracts.understood(RECORDS, lake.rows(RECORDS))).values())


def latest(lake: Lake, table: str) -> dict[Any, dict[str, Any]]:
    """The rows of a raw table by key, as the tables hold them: of several lines with one key, the latest. A key of
    several columns is a tuple. Raises for a lake of a newer version: what this one does not know it could only misread,
    and write more on top."""
    rows = _latest(table, lake.rows(table))
    if unknown := contracts.unknown_values(table, rows.values()):
        raise LakeError(f"{contracts.NEWER} ({table}: {', '.join(unknown)})")
    return rows


def _latest(table: str, lines: Iterable[dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    contract = contracts.load(table)
    key, newest = itemgetter(*contract.primary_key), contract.custom("latestBy")
    rows: dict[Any, dict[str, Any]] = {}
    for line in lines:
        if key(line) not in rows or line[newest] >= rows[key(line)][newest]:
            rows[key(line)] = line
    return rows


def when(wine: Mapping[str, Any]) -> str:
    """The vintage; 'nv' when the wine is stated to have none; 'undated' when nobody said."""
    return str(wine.get("vintage") or ("nv" if wine.get("is_nv") else "undated"))


def name(wine: Mapping[str, Any], wine_id: str = "") -> str:
    """What a wine is called, from what is stated of it: the display_name of dbt's int_wine_enriched, which has the same
    rule. A classification or a vineyard that the rest says already is left out, and so is the grape. The `wine_id`
    stands in where no name but the grape was stated."""
    producer, cuvee, place, rank = (_visible(wine.get(f) or "") for f in NAMES)
    norm = ontology.normalise
    parts = [producer, place]
    if not {*norm(rank).split()} <= {*norm(f"{producer} {cuvee} {place}").split()}:
        parts.append(rank)
    if not norm(cuvee) or f" {norm(cuvee)} " not in f" {norm(place)} ":
        parts.append(cuvee)
    parts = [part for part in parts if part] or [wine_id]
    if not _says_the_grape(f"{producer} {place} {rank} {cuvee}", grape := _only_grape(wine)):
        parts.append(grape)
    vintage = "NV" if when(wine) == "nv" else str(wine.get("vintage") or "")
    return " ".join(filter(None, [vintage, *parts]))


def _only_grape(wine: Mapping[str, Any]) -> str:
    """The grape, spelled as it was stated first, when it was the only one: two names of one grape are one. Several are a
    blend, also when they were stated in one text with a sign between them, such as a comma: the name of a grape has
    letters only."""
    stated = [(ontology.grape_id(grape), _visible(grape)) for grape in wine.get("grapes") or []]
    first = {grape_id or name: name for grape_id, name in reversed(stated) if name}
    only = [*first.values()][0] if len(first) == 1 else ""
    return only if all(c in " .·'’-" or unicodedata.category(c)[0] in "LM" for c in only) else ""


def _says_the_grape(names: str, grape: str) -> bool:
    """By its first or its last word: the "d" of "Nero d'Avola" is in many a name. A colour or another word that many
    grapes share tells none. The whole grape is found in any alphabet, which `normalise` does not keep."""
    words = ontology.normalise(grape).split()
    telling = {*words[:1], *words[-1:]} - ontology.words_that_tell_no_grape()
    return bool(telling & {*ontology.normalise(names).split()}) or f" {key(grape)} " in f" {key(names)} "


def key(name: str) -> str:
    """What two names are compared by: their letters and digits, without case and accents. A Greek sigma is one letter,
    also at the end of a word. The dbt macro name_key does the same."""
    split = unicodedata.normalize("NFD", name.lower()).replace("ς", "σ")
    letters = "".join(c for c in split if unicodedata.category(c)[0] != "M")
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", letters)))


# --- ids ------------------------------------------------------------------------------------------------------------


def _visible(text: str) -> str:
    """As dbt's clean: without the characters that nobody sees, which could hide or turn round what stands beside them."""
    seen = ("\0" if unicodedata.category(c)[0] == "C" else c for c in text)
    return re.sub("\0+", " ", "".join(seen)).strip()


def lacks_a_year(wine: Mapping[str, Any]) -> bool:
    """Whether there is a year to look for: none is on record, and nobody said that the label states none."""
    return when(wine) == "undated" and not wine.get("no_year_on_label")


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


def identify(
    wine: Mapping[str, Any],
    known: Mapping[str, Mapping[str, Any]],
    before: Mapping[str, Iterable[Facts]] | None = None,
) -> Identity:
    """The wine of `known` that this is, also by the names it had `before`, else a new id, and why. Never a wine of
    another vintage."""
    own = _own_id(wine)
    called = [
        (wine_id, {**other, **names})
        for wine_id, other in known.items()
        for names in ({}, *(before or {}).get(wine_id, ()))
    ]
    # What was learnt of the grapes' names since counts only when no wine is alike without it, so that the wines on
    # record keep their ids.
    for loosely in (False, True):
        if alike := [
            (_closeness(wine, other), wine_id) for wine_id, other in called if same_wine(wine, other, loosely)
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
    if field == "grape_shares":  # of the grapes that both name
        shares, others = (
            dict(zip(map(ontology.normalise, w["grapes"]), w[field], strict=True)) for w in (a, b)
        )
        return any(None not in (s, others.get(g)) and s != others[g] for g, s in shares.items())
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


def unmatched(label: Mapping[str, Any], wine: Mapping[str, Any]) -> tuple[bool, ...]:
    """What only one of the two states, or both otherwise: the vineyard before the grape, and the vintage last. Sorted
    by it, a label's likeliest wine comes first, and the ordinary bottle of the house after those of its vineyard."""

    def stated(of: Mapping[str, Any], field: str) -> Any:
        return None if field == "vintage" and when(of) == "undated" else _value(of, field)

    fields = ("cuvee", "grapes", "classification", "appellation_label", "colour", "vintage")
    return tuple(
        (stated(label, f) is None) != (stated(wine, f) is None) or unlike(f, label, wine) for f in fields
    )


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
    if field == "grape_shares":
        return ", ".join("not stated" if share is None else f"{share:g} %" for share in value)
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
