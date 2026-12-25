"""Bottles whose vintage is not known: which to photograph again, what to photograph, and when to ask.

The year is only ever read off the bottle: it is neither guessed here nor taken from outside data. A wine stated to be
non-vintage is not asked about.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import duckdb

from ..lake import Lake
from ..queries import drink_now, rows
from . import clean, config

UNDATED_WINES = "SELECT wine_id FROM mart_review_queue WHERE kind = 'unknown_vintage'"
# Where a year may be printed, and the photo_role of a photo that shows the place already. A group photo doesn't: it
# is taken from too far away.
_PLACES = {
    "front label": "front_label",
    "neck label": "close_up",
    "back label": "back_label",
    "capsule": "close_up",
}
_NECK = "part of the neck that no photo shows yet"  # a close-up is of the neck label or of the capsule, not of both
_CORK = "cork end"  # out of sight until the bottle is open
_NO_YEAR = "If no year is printed anywhere, not even on the cork, it can be marked non-vintage."
_ALL_SHOWN = f"There are photos of every place where a year may be printed. {_NO_YEAR}"


def missing_vintages(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """One reminder for each wine in the cellar whose vintage is not known, naming all its bottles."""
    return [
        _reminder(
            bottles, f"{_name(bottles)} has no vintage on record, {_unknown(bottles)}. {_request(bottles)}"
        )
        for bottles in _undated(con).values()
    ]


def for_picks(con: duckdb.DuckDBPyConnection, picks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The reminders that go with an answer: with the pairings of `pairing.pair`, or the rows of `queries.drink_now`.

    One for each wine picked that needs it. Strong picks come first, in firm words; the others get a short note.
    Never more than config `reminders` allows. The picks themselves are left as they are.
    """
    limits, undated = config()["reminders"], _undated(con)
    found = []
    for pick in sorted(picks, key=lambda p: not _is_strong(p, limits)):
        bottles = undated.get(pick["wine_id"], [])
        picked = next((b for b in bottles if b["bottle_id"] == pick["bottle_id"]), None)
        if picked is None:
            continue
        del undated[pick["wine_id"]]
        strong = _is_strong(pick, limits)
        found.append(_reminder(bottles, _firm(pick, picked, bottles) if strong else _note(bottles), strong))
    return found[: limits["most_per_answer"]]


def with_queue(con: duckdb.DuckDBPyConnection, *, limit: int, style: str | None = None) -> dict[str, Any]:
    """`queries.drink_now` with the reminders for the bottles it shows. Any others without a vintage are only counted."""
    queue = drink_now(con, limit=limit, style=style)
    answer: dict[str, Any] = {"queue": queue, "reminders": for_picks(con, queue)}
    named = {b["bottle_id"] for r in answer["reminders"] for b in r["bottles"]} | {
        b["bottle_id"] for b in queue
    }
    others = sum(b["bottle_id"] not in named for bottles in _undated(con).values() for b in bottles)
    if others:
        whose, them = (
            ("1 other bottle has", "it") if others == 1 else (f"{others} other bottles have", "them")
        )
        answer["others_without_a_vintage"] = (
            f"{whose} no vintage on record and can't be judged by age without a year. The cellar check lists {them}."
        )
    return answer


def _is_strong(pick: Mapping[str, Any], limits: Mapping[str, Any]) -> bool:
    """A pairing by its score. The queue has none: there it is a bottle to drink at once."""
    if "score" in pick:
        return pick["score"] >= limits["strong_from"]
    return pick["urgency_tier"] == "DRINK_IMMEDIATELY"


# --- the bottles ----------------------------------------------------------------------------------------------------


def _undated(con: duckdb.DuckDBPyConnection) -> dict[str, list[dict[str, Any]]]:
    """The bottles still here of every wine without a known vintage, by wine_id."""
    wines: dict[str, list[dict[str, Any]]] = {}
    for bottle in rows(
        con,
        "SELECT bottle_id, wine_id, display_name, status, storage_unit, rack_slot, drink_from FROM mart_cellar_current"
        f" WHERE wine_id IN ({UNDATED_WINES}) ORDER BY display_name, wine_id, storage_unit, rack_slot, bottle_id",
    ):
        wines.setdefault(bottle["wine_id"], []).append(bottle)
    photos = _photos(con) if wines else {}
    for bottle in (b for bottles in wines.values() for b in bottles):
        bottle["photos"] = photos.get(bottle["bottle_id"], [])
        bottle["photograph"] = _still_to_photograph(bottle)
    return wines


def _still_to_photograph(bottle: Mapping[str, Any]) -> list[str]:
    shown = [p["photo_role"] for p in bottle["photos"]]
    places = [place for place, role in _PLACES.items() if role not in shown]
    close_ups = shown.count("close_up")
    if close_ups == 1:
        places.append(_NECK)
    if bottle["status"] == "opened" and close_ups < 3:
        places.append(_CORK)
    return places


def _photos(con: duckdb.DuckDBPyConnection) -> dict[str, list[dict[str, Any]]]:
    """Every photo linked to a bottle, by bottle_id, oldest link first. What a photo shows is only in the lake."""
    roles = {photo["photo_sha256"]: photo["photo_role"] for photo in Lake().rows("raw_bottle_photos")}
    linked = rows(
        con,
        "SELECT bottle_id, photo_sha256 FROM fct_cellar_inventory WHERE photo_sha256 IS NOT NULL"
        " GROUP BY ALL ORDER BY min(event_seq), photo_sha256",
    )
    photos: dict[str, list[dict[str, Any]]] = {}
    for link in linked:
        sha = link["photo_sha256"]
        photos.setdefault(link["bottle_id"], []).append({"photo_role": roles.get(sha), "photo_sha256": sha})
    return photos


# --- the words ------------------------------------------------------------------------------------------------------


def _reminder(bottles: Sequence[Mapping[str, Any]], text: str, strong: bool = False) -> dict[str, Any]:
    shown = ("bottle_id", "status", "storage_unit", "rack_slot", "photos", "photograph")
    return {
        "wine_id": bottles[0]["wine_id"],
        "display_name": _name(bottles),
        "strong": strong,
        "text": text,
        "bottles": [{k: b[k] for k in shown} for b in bottles],
    }


def _firm(pick: Mapping[str, Any], picked: Mapping[str, Any], bottles: Sequence[Mapping[str, Any]]) -> str:
    why = f"a good match ({pick['score']} of 100)" if "score" in pick else "one of the first to drink now"
    before = "finish it" if picked["status"] == "opened" else "open it" if len(bottles) == 1 else "open one"
    request = _request(bottles, f"Before you {before}, ")
    return f"{_name(bottles)} is {why}, but its vintage is missing, {_unknown(bottles)}. {request}"


def _note(bottles: Sequence[Mapping[str, Any]]) -> str:
    """One sentence, with the places that no bottle of the wine has a photo of."""
    left = [b["photograph"] for b in bottles if b["photograph"]]
    if not left:
        return f"The vintage of {_name(bottles)} is missing. {_ALL_SHOWN}"
    places = [p for p in left[0] if all(p in b for b in left)] or left[0]
    of_each = f" of each of its {len(bottles)} bottles" if len(bottles) > 1 else ""
    return (
        f"The vintage of {_name(bottles)} is missing: photograph {_any_of(places)}{of_each}, or mark it non-vintage if"
        " no year is printed anywhere."
    )


def _unknown(bottles: Sequence[Mapping[str, Any]]) -> str:
    if bottles[0]["drink_from"] is None:
        return "so it is not known whether it is ready to drink"
    return "so the peak years you gave cannot be compared with an ageing curve"


def _request(bottles: Sequence[Mapping[str, Any]], before: str = "") -> str:
    left = [b for b in bottles if b["photograph"]]
    if not left:
        return _ALL_SHOWN
    if len(left) == 1:
        what = f"photograph {_any_of(left[0]['photograph'])} ({_where(left[0])})"
    else:
        each = "; ".join(f"{_where(b)}: {_any_of(b['photograph'])}" for b in left)
        what = f"photograph each of its {len(left)} bottles, since each could be another year ({each})"
    request = before + what
    return f"{request[0].upper()}{request[1:]}. {_NO_YEAR}"


def _any_of(places: Sequence[str]) -> str:
    *first, last = [f"the {place}" for place in places]
    return f"{', '.join(first)} or {last}" if first else last


def _where(bottle: Mapping[str, Any]) -> str:
    if not bottle["storage_unit"]:
        return "not placed yet"
    unit = bottle["storage_unit"].replace("_", " ")
    return f"{unit}, slot {clean(bottle['rack_slot'])}" if bottle["rack_slot"] else unit


def _name(bottles: Sequence[Mapping[str, Any]]) -> str:
    return clean(bottles[0]["display_name"])
