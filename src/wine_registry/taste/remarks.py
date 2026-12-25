"""What the person says about wine, kept word for word, with the reading of it beside.

Lines are only ever added: a remark is taken back, replaced or read again by a later line. None of this changes the
cellar.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from .. import contracts, ontology, settings
from ..ingest import change, wines
from ..lake import Lake
from . import phrases, vocabulary
from .vocabulary import READINGS, REMARKS

_VERSION = re.compile("[0-9a-f]{12}")

Aspects = Sequence[Mapping[str, Any]]


def remember(
    lake: Lake,
    words: str,
    aspects: Aspects = (),
    *,
    instructions: str | None = None,
    kind: str = "opinion",
    bottle_ids: Sequence[str] = (),
    wine_ids: Sequence[str] = (),
    winery: str | None = None,
    about_name: str | None = None,
    any_vintage: bool | None = None,
    occasion: str | None = None,
    meant_for: str = "themselves",
    said_on: date | None = None,
    replaces: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Keep what they said, and how it was read (config/taste_prompt.md). No aspects: the words hold no feeling about wine,
    and nothing is kept.

    What it is about: bottles, wines or a winery on record, or `about_name`, what they called a wine that is not. `replaces`
    is the remark this one takes the place of. `noted` in the answer is the line to say back to them. With `dry_run`
    nothing is written. Raises ValueError, with nothing written, for a reading their words don't bear out.
    """
    if not words.strip():
        raise ValueError("Nothing was written: what did they say?")
    longest = settings.config("recommendations")["taste"]["longest_remark"]
    if len(words) > longest:
        raise ValueError(f"Nothing was written: over {longest} characters. Keep only what is about wine.")
    about_kind, about = subject(lake, bottle_ids, wine_ids, winery)
    if any_vintage and about_kind != "wine":
        raise ValueError("Nothing was written: any_vintage goes with wine_ids.")
    if replaces is not None:
        _standing(lake, replaces)
    rows = vocabulary.checked(aspects, words, _names(lake, about_kind, about, about_name))
    if not aspects:
        return {"remark_id": None, "noted": "Nothing noted.", "aspects": [], "messages": []}
    remark = {
        "said_on": said_on or settings.today(),
        "kind": kind,
        "words": words.strip(),
        "about_kind": about_kind,
        "about": about,
        "about_name": about_name,
        "any_vintage": any_vintage,
        "occasion": occasion,
        "meant_for": meant_for,
        "replaces": replaces,
        "taken_back": False,
    }
    if earlier := _said_already(lake, remark):
        again = "To read the words another way, use read_again."
        return {"remark_id": earlier, "noted": "This was noted before.", "aspects": [], "messages": [again]}
    remark_id = None if dry_run else str(uuid.uuid4())
    line = remark | {"remark_id": remark_id or "", "recorded_at": settings.utcnow()}
    lines = _lines(remark_id or "", rows, instructions)
    if dry_run:
        contracts.complete_row(REMARKS, line)
    else:
        lake.append(REMARKS, [line])
        lake.append(READINGS, lines)
    return {
        "remark_id": remark_id,
        "noted": _noted(lake, rows),
        "aspects": rows,
        "messages": _by_name_only(rows),
    }


def read_again(
    lake: Lake, remark_id: str, aspects: Aspects, *, instructions: str | None = None
) -> dict[str, Any]:
    """Another reading of words that are on record. The one before stays on record and no longer counts."""
    remark = _standing(lake, remark_id)
    named = _names(lake, *(remark[column] for column in ("about_kind", "about", "about_name")))
    rows = vocabulary.checked(aspects, remark["words"], named)
    lake.append(READINGS, _lines(remark_id, rows, instructions))
    return {"remark_id": remark_id, "noted": _noted(lake, rows), "aspects": rows, "messages": []}


def take_back(lake: Lake, remark_id: str) -> dict[str, Any]:
    """The remark no longer counts. What it replaced, if anything, stands again."""
    remark = _standing(lake, remark_id)
    line = {"remark_id": remark_id, "recorded_at": settings.utcnow(), "taken_back": True}
    lake.append(REMARKS, [line | {column: remark[column] for column in ("kind", "meant_for")}])
    return {"remark_id": remark_id, "noted": f"Taken back: “{remark['words']}”.", "messages": []}


def standing(lake: Lake) -> dict[str, dict[str, Any]]:
    """The remarks that count, by remark_id: not taken back, and not replaced by one that wasn't taken back."""
    said = {key: line for key, line in wines.latest(lake, REMARKS).items() if not line["taken_back"]}
    replaced = {line["replaces"] for line in said.values()}
    return {key: line for key, line in said.items() if key not in replaced}


def _standing(lake: Lake, remark_id: str) -> dict[str, Any]:
    if found := standing(lake).get(remark_id):
        return found
    raise ValueError(
        f"There is no remark {str(remark_id)[:60]!r} that counts: it may be taken back or replaced."
    )


def _said_already(lake: Lake, remark: Mapping[str, Any]) -> str | None:
    """The same words about the same thing on the same day are one remark: a call that was sent twice."""
    same = ("words", "about", "about_name", "kind", "replaces")
    day = change.as_kept(remark["said_on"])
    for key, line in standing(lake).items():
        if line["said_on"] == day and all(line[c] == remark[c] for c in same):
            return key
    return None


def subject(
    lake: Lake, bottle_ids: Sequence[str], wine_ids: Sequence[str], winery: str | None
) -> tuple[str | None, list[str]]:
    """What the words are about: its kind and its ids. Raises ValueError for one that is not on record."""
    given = {"bottle": list(dict.fromkeys(bottle_ids)), "wine": list(dict.fromkeys(wine_ids))}
    given["winery"] = [" ".join(winery.split())] if winery and winery.strip() else []
    named = [(kind, ids) for kind, ids in given.items() if ids]
    if len(named) > 1:
        raise ValueError("Nothing was written: give bottles, wines or a winery, not several of them.")
    if not named:
        return None, []
    kind, ids = named[0]
    if kind == "winery":
        return kind, [_producer(lake, ids[0])]
    known = change.bottles(lake) if kind == "bottle" else wines.on_record(lake)
    if missing := [i for i in ids if i not in known]:
        raise ValueError(f"Nothing was written: there is no {kind} {str(missing[0])[:80]!r} on record.")
    return kind, ids


def _names(lake: Lake, kind: str | None, about: Sequence[str], about_name: str | None) -> list[str]:
    """What the wines or the winery are called that the words are about."""
    names = [about_name] if about_name else []
    if kind == "winery":
        return [*names, *about]
    if kind == "bottle":
        held = change.bottles(lake)
        about = [held[bottle_id]["wine_id"] for bottle_id in about]
    known = wines.on_record(lake) if about else {}
    parts = ("producer", "cuvee", "appellation_label")
    return names + [" ".join(filter(None, (known[wine_id].get(part) for part in parts))) for wine_id in about]


def _producer(lake: Lake, name: str) -> str:
    """The winery as the records spell it; one that is not on record keeps the name it was given."""
    wanted = ontology.normalise(name)
    known = (wine.get("producer") for wine in wines.on_record(lake).values())
    return next((p for p in known if p and ontology.normalise(p) == wanted), name)


def _noted(lake: Lake, rows: Sequence[Mapping[str, Any]]) -> str:
    """The line to say back. A wine that a comparison names by its id has no name that they used."""
    known = wines.on_record(lake) if any(row["than"] for row in rows) else {}
    return phrases.noted([{**row, "than": "the other one"} if row["than"] in known else row for row in rows])


def _by_name_only(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """What to say about another wine they judged in passing: no record says which one it is."""
    others = dict.fromkeys(row["term"] for row in rows if row["aspect_kind"] == "whole" and row["term"])
    return [
        f"“{name}” is kept by that name only. If it is on record, note what they said of it with its wine_ids."
        for name in others
    ]


def _lines(
    remark_id: str, rows: Sequence[Mapping[str, Any]], instructions: str | None
) -> list[dict[str, Any]]:
    if instructions is not None and not _VERSION.fullmatch(instructions):
        raise ValueError("Nothing was written: `instructions` is the version that came with them.")
    about = {
        "reading_id": str(uuid.uuid4()),
        "remark_id": remark_id,
        "instructions": instructions or "none",
    }
    now = settings.utcnow()
    return [
        {**row, **about, "aspect_id": str(uuid.uuid4()), "recorded_at": now + timedelta(microseconds=n)}
        for n, row in enumerate(rows)
    ]
