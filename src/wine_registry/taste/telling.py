"""What an assistant gets to read before it notes what somebody said, and what it gets back when it asks."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date
from typing import Any

import duckdb
from rapidfuzz import fuzz

from .. import asked, ontology, queries, settings
from ..ingest import change, wines
from ..lake import Lake
from . import phrases, vocabulary

MOST_MATCHES = 5  # wines that an answer names when they may be the one that was meant
_AN_END = re.compile(r"(?<=[.!?;])\s+|\s*\n\s*")
_STATUS = {"in_cellar": "unopened", "opened": "open", "consumed": "drunk", "on_order": "on order"}
_KINDS = {
    "request": "a wish, not an opinion",
    "choice": "a wine they took",
    "refusal": "a wine they turned down",
}
_FOR = {"someone_else": "somebody else's taste", "dish": "what a dish or an occasion calls for"}


def beyond(note: str | None, remarks: Iterable[str]) -> str | None:
    """The sentences of a note on a tasting that are no sentence of these remarks: a sentence is shown once. "Great." stays
    beside "Not great, sorry": when in doubt both are kept. A note that loses none comes back as it was written."""
    said = [sentence for words in remarks for sentence in _sentences(words)]
    sentences = _sentences(note)
    left = [one for one in sentences if not any(vocabulary.are_the_same(one, other) for other in said)]
    return note if len(left) == len(sentences) else " ".join(left) or None


def _sentences(text: str | None) -> list[str]:
    return [sentence for sentence in _AN_END.split((text or "").strip()) if sentence]


def is_of_one_day(remark: Mapping[str, Any], *noted: str | None) -> bool:
    """Whether a remark can be the same breath as a note of these times, when it was said or noted: within a day, since an
    evening goes on past midnight. When nobody knows a day, it can."""
    days = [date.fromisoformat(remark["said_on"])] if remark["said_on"] else []
    days += [settings.day_of(remark["noted_at"])] if remark["noted_at"] else []
    others = [settings.day_of(moment) for moment in noted if moment]
    return not days or not others or any(abs((one - other).days) <= 1 for one in days for other in others)


# --- which wine they mean -----------------------------------------------------------------------------------------------


def may_be(lake: Lake, called: str) -> list[dict[str, Any]]:
    """The wines on record that share the most words with what they called one, drunk ones too, each with what became of
    its bottles. When no word of it is in a name, those with a word that is nearly alike: dictated names are misspelt. Of too
    many none is named: then the words say too little."""
    wanted = [
        {word, word.removesuffix("s")} for word in asked.words_of(called) if len(word) > 2
    ]  # "the Riojas"
    known = wines.on_record(lake)
    names = {wine_id: _names_of(wine) for wine_id, wine in known.items()}
    for stands_in in (_is_in, _is_nearly_in):
        shared = {wine_id: sum(stands_in(word, names[wine_id]) for word in wanted) for wine_id in known}
        if most := max(shared.values(), default=0):
            break
    found = [wine_id for wine_id, count in shared.items() if count == most > 0]
    if len(found) > MOST_MATCHES:
        return []
    became = _what_became(lake)
    return [
        {"wine_id": i, "wine": wines.name(known[i], i), "bottles": ", ".join(became.get(i, [])) or "none"}
        for i in found
    ]


def _is_in(word: set[str], names: set[str]) -> bool:
    return not word.isdisjoint(names)


def _is_nearly_in(word: set[str], names: set[str]) -> bool:
    taste = settings.config("recommendations")["taste"]
    long = [form for form in word if len(form) >= taste["sound_letters"]]
    return any(fuzz.ratio(form, name) >= taste["name_likeness"] for form in long for name in names)


def _names_of(wine: Mapping[str, Any]) -> set[str]:
    """Every word that the wine goes by, as it is on record or in the tables: its names, the places it lies in, its grapes
    and its colour."""
    place = wine.get("place") or ontology.place_meant(wine.get("appellation_label") or "")
    grapes = list(wine.get("grapes") or ())
    names = [
        wine.get("display_name") or wines.name(wine),
        *(ontology.name("place", node) for node in (ontology.path(place) if place else ())),
        *grapes,
        *(ontology.name("grape", known) for grape in grapes if (known := ontology.grape_id(grape))),
        wine.get("colour") or "",
        "sparkling" if wine.get("is_sparkling") else "",
    ]
    return _words(*names)


def _what_became(lake: Lake) -> dict[str, list[str]]:
    said: dict[str, Counter[str]] = {}
    for bottle in change.bottles(lake).values():
        status = _STATUS.get(bottle["status"], bottle["status"].replace("_", " "))
        on = (
            f" {settings.day_of(bottle['status_since'])}"
            if status in ("open", "drunk") and bottle["status_since"]
            else ""
        )
        said.setdefault(bottle["wine_id"], Counter())[f"{status}{on}"] += 1
    for note in wines.latest(lake, change.NOTES).values():
        if note["wine_id"] and not note["taken_back"]:
            on = f" {settings.day_of(note['opened_at'])}" if note["opened_at"] else ""
            said.setdefault(note["wine_id"], Counter())[f"drunk elsewhere{on}"] += 1
    return {
        wine_id: [f"{count} {status}" if count > 1 else status for status, count in statuses.items()]
        for wine_id, statuses in said.items()
    }


# --- what they said -----------------------------------------------------------------------------------------------------

_REMARKS = "SELECT * FROM fct_taste_aspects ORDER BY said_on DESC NULLS LAST, noted_at DESC, aspect_id"
_TASTINGS = """
    SELECT wine_id, display_name, note_text, opened_at, is_faulty FROM fct_tasting_notes
    WHERE trim(note_text) <> '' ORDER BY opened_at DESC NULLS LAST, note_id
"""
_NAMES = """
    SELECT wine_id, display_name, colour, is_sparkling, appellation_id AS place, grapes FROM dim_wines
    UNION ALL BY NAME SELECT DISTINCT wine_id, display_name, colour, is_sparkling, appellation AS appellation_label, grapes
        FROM mart_cellar_current WHERE wine_id NOT IN (SELECT wine_id FROM dim_wines)
    UNION ALL BY NAME SELECT DISTINCT wine_id, display_name FROM fct_tasting_notes
        WHERE wine_id NOT IN (SELECT wine_id FROM dim_wines UNION SELECT wine_id FROM mart_cellar_current)
"""


def beside(
    con: duckdb.DuckDBPyConnection, wine_ids: Collection[str], colours: Collection[str]
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Their own remarks that bear on these wines, the latest first, in their words: those of each wine, and those of wine
    in general that don't name another colour than these have. Nothing somebody else wrote, or said of a faulty bottle."""
    most = settings.config("search")["beside"]
    of_wine: dict[str, list[dict[str, Any]]] = {}
    general: list[dict[str, Any]] = []
    aspects: dict[str, list[dict[str, Any]]] = {}
    for row in queries.rows(con, _REMARKS):
        aspects.setdefault(row["remark_id"], []).append(row)
    for said in aspects.values():
        first = said[0]
        if not first["is_own"] or first["is_faulty"] or first["meant_for"] not in (None, "themselves"):
            continue
        words = first["words"]
        if len(words) > most["letters"]:
            words = words[: most["letters"]].rsplit(" ", 1)[0] + " …"
        entry = {"words": words, "said_on": first["said_on"] and str(first["said_on"])}
        entry = {name: value for name, value in entry.items() if value}
        about = {wine_id for row in said for wine_id in row["wine_ids"]}
        for wine_id in about & set(wine_ids):
            of_wine.setdefault(wine_id, []).append(entry)
        if not about and not any(row["wineries"] for row in said) and _bears_on(first["words"], colours):
            general.append(entry)
    return {wine_id: found[: most["remarks"]] for wine_id, found in of_wine.items()}, general[
        : most["remarks"]
    ]


def _bears_on(words: str, colours: Collection[str]) -> bool:
    """A remark that names colours, and none of these, is of other wines. So is one of tannin where nothing is red."""
    said, file = _words(words), settings.ontology("colour_words")
    named = {c for c in file["names"] if said & _words(c, *file["words"].get(c, ()))}
    if colours and "red" not in colours and said & {"tannin", "tannins", "tannic"}:
        return False
    return not (named and colours) or bool(named & set(colours))


def what_they_said(
    con: duckdb.DuckDBPyConnection, words: str | None = None, limit: int = 50
) -> dict[str, Any]:
    """The remarks that stand, the latest first, in their words, and what else was noted of a taste when a bottle was
    opened. `words` are those of a wine, a place, a grape or a remark."""
    known = {row["wine_id"]: row for row in queries.rows(con, _NAMES)}
    named = {wine_id: wine["display_name"] for wine_id, wine in known.items()}
    aspects: dict[str, list[dict[str, Any]]] = {}
    for row in queries.rows(con, _REMARKS):
        aspects.setdefault(row["remark_id"], []).append(row)
    remarks = [(_remark(rows, named), _names_in(rows, known)) for rows in aspects.values()]
    tastings = [
        (_tasting(note, aspects.values()), _names_of(known[note["wine_id"]]))
        for note in queries.rows(con, _TASTINGS)
    ]
    passed_over = settings.config("search")["passed_over"]
    asked_for = [word for word in asked.words_of(words or "") if word not in passed_over]
    found, noted = (
        [entry for entry, names in entries if entry and _has(entry, names, asked_for)]
        for entries in (remarks, tastings)
    )
    about: dict[str, Any] = {"count": len(found), "said": found[:limit]}
    if noted:
        about["noted_at_a_tasting"] = noted[:limit]
    if left := sum(max(0, len(entries) - limit) for entries in (found, noted)):
        about["left_out"] = f"{left} earlier ones: narrow it down by words"
    if words and not found:
        about["in_all"] = f"{len(remarks)} remarks are on record, none with {' '.join(asked_for)!r}"
    return about


def _remark(rows: Sequence[Mapping[str, Any]], named: Mapping[str, str]) -> dict[str, Any]:
    first = rows[0]
    about = next((row for row in rows if row["wine_ids"] or row["wineries"]), first)
    several = [named.get(wine_id, wine_id) for wine_id in about["wine_ids"]]
    read: dict[bool, list[str]] = {True: [], False: []}
    for row in rows:  # their words stand beside it, so what a name was heard as need not
        read[row["corrected_by"] is None].append(
            phrases.phrase({**row, "heard": None}, row["kind"], row["meant_for"])
        )
    known = {
        "said_on": first["said_on"],
        "words": first["words"],
        "about": about["subject"] or "; ".join(several) or None,
        "said_before": [one | {"said_on": one["said_on"].isoformat()} for one in first["said_before"]],
        "read_as": read[True],
        "not_for_this_wine_any_more": read[False],
        "written_by": _written_by(first),
        "not_theirs_yet": not first["is_own"],
        "of_a_faulty_bottle": first["is_faulty"],
        "is": _KINDS.get(first["kind"]),
        "says": _FOR.get(first["meant_for"]),
        "remark_id": first["remark_id"],
    }
    return {name: value for name, value in known.items() if value}


def _written_by(row: Mapping[str, Any]) -> str | None:
    return row["said_by"] and row["said_by"].replace("_", " ")


def _tasting(
    note: Mapping[str, Any], remarks: Collection[Sequence[Mapping[str, Any]]]
) -> dict[str, Any] | None:
    of_it = [
        rows[0]["words"]
        for rows in remarks
        if any(note["wine_id"] in row["wine_ids"] for row in rows)
        and is_of_one_day(rows[0], note["opened_at"])
    ]
    if (left := beyond(note["note_text"], of_it)) is None:
        return None
    day = settings.day_of(note["opened_at"]).isoformat() if note["opened_at"] else None
    known = {"said_on": day, "words": left, "about": note["display_name"]}
    return known | ({"of_a_faulty_bottle": True} if note["is_faulty"] else {})


def _names_in(rows: Sequence[Mapping[str, Any]], known: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """What the wines of a remark go by, and the places and grapes that it names."""
    names = {
        word for row in rows for wine_id in row["wine_ids"] for word in _names_of(known.get(wine_id, {}))
    }
    for row in rows:
        kind, term, called = row["aspect_kind"], row["term"], row["subject"]
        places = term if kind == "place" else None if row["wine_ids"] else ontology.place_meant(called or "")
        names |= _words(*(ontology.name("place", node) for node in (ontology.path(places) if places else ())))
        names |= _words(ontology.name("grape", term)) if kind == "grape" else set()
    return names


def _has(entry: Mapping[str, Any], names: Collection[str], wanted: Sequence[str]) -> bool:
    """Whole words, in the singular or the plural: a "red" is not in "tired"."""
    earlier = [one["words"] for one in entry.get("said_before", ())]
    said = {*names, *_words(entry["words"], entry.get("about") or "", *entry.get("read_as", ()), *earlier)}
    singular = {word.removesuffix("s") for word in said}
    return all(word in said or word.removesuffix("s") in singular for word in wanted)


def _words(*texts: str) -> set[str]:
    return set(asked.folded(" ".join(texts)).split())
