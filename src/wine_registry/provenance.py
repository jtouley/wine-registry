"""Where a fact comes from: who stated it and when, what was worked out from what, and which data stand behind it."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import duckdb

from . import contracts, portrait, settings
from .enrichment import outside as catalog
from .finished import Reading
from .ingest import wines
from .ingest.change import HERE, NEVER_HERE, TASTINGS, bottles
from .lake import Lake
from .queries import WINDOW, rows, to_look_up

_AXES = ("acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice")
_WINES, _EVENTS = "raw_wine_records", "raw_bottle_events"
_OF_AN_EVENT = (
    "storage_unit",
    "rack_slot",
    "merchant",
    "purchase_price_usd",
    "shipping_usd",
    "duties_usd",
    "purchase_date",
    "expected_arrival",
    "note",
    "photo_sha256",
)
_HAS_ITS_DAY = (*TASTINGS, "ordered", "arrived_broken", "cancelled")  # the one that somebody named, or none
# Who stated a fact, and where a window is from, as a person would say it: the contracts' meanings speak of "the owner".
_SAID_BY = {
    "owner": "you told me",
    "seed": "your own list of bottles",
    "extraction": "read from a photo, or filled in by the assistant",
    "order": "your order",
    "openfoodfacts": "Open Food Facts",
}
_WINDOW_FROM = {"owner_override": "the years you gave; any marked as estimated are not yours"}


def of_bottle(reading: Reading, bottle_id: str, here: Lake) -> dict[str, Any]:
    """Every fact on record about a bottle and its wine, each with its source.

    A bottle that no table holds, because it is gone or was recorded a moment ago, is known from the lines: those the
    tables are made of, or the ones on this computer.
    """
    lines = reading.lines([_WINES, _EVENTS])
    if found := rows(reading.con, "SELECT * FROM mart_cellar_current WHERE bottle_id = ?", [bottle_id]):
        [bottle] = found
        name = bottle["display_name"]
        worked_out = _from_the_web(reading.con, bottle) | _worked_out(reading.con, bottle)
        worked_out |= _serving(reading.con, bottle)
        said = portrait.of_wines(reading.con, [bottle["wine_id"]], counts=True).get(bottle["wine_id"])
        worked_out |= {"portrait": said} if said else {}
    else:
        if bottle_id not in bottles(lines):
            lines = here
        if bottle_id not in bottles(lines):
            raise ValueError(
                f"There is no bottle {bottle_id[:60]!r} on record: take the id from query_cellar."
            )
        bottle = bottles(lines)[bottle_id]
        name = wines.name(wines.on_record(lines).get(bottle["wine_id"], {}))
        why = "it is not in the tables yet: ask again in a minute"
        if bottle["status"] not in HERE:
            why = "it is not here" if bottle["status"] in NEVER_HERE else "it is gone"
        worked_out = {"nothing": why}
    built = reading.manifest.get("built_at")
    return {
        "bottle": name,
        "status": bottle["status"],
        "wine_id": bottle["wine_id"],
        "stated": _stated(lines, bottle["wine_id"]),
        "worked_out": worked_out,
        "recorded": list(_recorded(lines, bottle_id)),
        "tables": {
            "dataset_commit": reading.commit or "none: worked out on this computer",
            "built_at": built and settings.minute_of(built),
        },
        "outside_data_in_the_tables": outside(reading.manifest),
    }


def outside(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The outside data the tables were made with, and on what terms."""
    used = {name: count for name, count in manifest.get("sources", {}).items() if count}
    return [{**about, "rows": count} for name, count in used.items() if (about := _terms(name))]


def _terms(source: str) -> dict[str, str] | None:
    if source in catalog.sources():
        spec = catalog.entry(source)
        return {"source": spec["title"], "licence": spec["licence"]["name"]}
    # Vivino is no download, so it is in no catalog. Tables of another version can name a source unknown here.
    spec = settings.config("corpora")["corpora"].get(source)
    return {"source": spec["title"], "licence": spec["licence"]} if spec else None


def _stated(lines: Lake, wine_id: str) -> dict[str, Any]:
    """Each fact somebody stated about the wine: the value that holds, who gave it and when; then what it goes before.

    It holds by the rule of wines.merged: the strongest source, then its latest line.
    """
    strongest_first = contracts.enum(_WINES, "source")
    of_this = [line for line in wines.latest(lines, _WINES).values() if line["wine_id"] == wine_id]
    of_this.sort(key=lambda line: line["recorded_at"], reverse=True)
    of_this.sort(key=lambda line: strongest_first.index(line["source"]))
    holds = wines.merged(of_this).get(wine_id, {})
    said = {name: [line for line in of_this if line.get(name) not in (None, [])] for name in holds}
    notes = [e for e in wines.latest(lines, _EVENTS).values() if e.get("note")]
    # Nobody states that a wine with a vintage is not a non-vintage one: that follows.
    return {name: _voices(name, holds[name], lines, notes) for name, lines in said.items() if lines}


def notes_of(lake: Lake) -> dict[str, str]:
    """The last note of each bottle, in the words it was recorded with."""
    events = sorted(wines.latest(lake, _EVENTS).values(), key=lambda e: e["recorded_at"])
    return {e["bottle_id"]: e["note"] for e in events if e.get("note")}


def _voices(
    name: str, value: Any, lines: Sequence[Mapping[str, Any]], notes: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    by, *others = lines
    fact = {"value": value, **_voice(by, notes)}
    if differing := [{"value": o[name], **_voice(o, notes)} for o in others if o[name] != value]:
        fact["goes_before"] = differing
    return fact


def _voice(line: Mapping[str, Any], notes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    photo = {"photo_sha256": line["photo_sha256"]} if line.get("photo_sha256") else {}
    recorded = _day(line["recorded_at"])
    by = _SAID_BY[line["source"]]
    # What was found has its source in a note of the same change (quiet.py): it is not to be taken for a label.
    if line["source"] == "extraction" and not photo and (note := _noted_with(line, notes)):
        by = f"Not said by the owner. Noted with it: “{note}”"
    return {"by": by, "recorded_on": recorded, **photo}


def _noted_with(line: Mapping[str, Any], notes: Sequence[Mapping[str, Any]]) -> str | None:
    """The note that was written in the same change: its lines are a microsecond apart."""
    at = datetime.fromisoformat(line["recorded_at"])
    apart = timedelta(milliseconds=1)
    near = (e for e in notes if abs(datetime.fromisoformat(e["recorded_at"]) - at) < apart)
    return next((e["note"] for e in near), None)


def _serving(con: duckdb.DuckDBPyConnection, bottle: Mapping[str, Any]) -> dict[str, Any]:
    """How to serve it, and how others rate it."""
    of_it = rows(con, "SELECT * FROM mart_drink_now WHERE bottle_id = ?", [bottle["bottle_id"]])
    names = ("serve_temp_min_c", "serve_temp_max_c", "decant_minutes", "serving_warning")
    serving = {name: of_it[0][name] for name in names if of_it and of_it[0].get(name) is not None}
    if serving and of_it[0].get("serve_temp_basis"):
        serving["from"] = contracts.meaning("dim_wines", "serve_temp_basis", of_it[0]["serve_temp_basis"])
    rating = bottle.get("vivino_rating")
    said = {"serving": serving} if serving else {}
    out_of = settings.config("corpora")["corpora"]["vivino"]["rating_out_of"]
    return said | ({"vivino_rating": f"{rating:g} out of {out_of}"} if rating else {})


def _from_the_web(con: duckdb.DuckDBPyConnection, bottle: Mapping[str, Any]) -> dict[str, Any]:
    """What only a web page says, and what no page has said yet, with the words to search for."""
    web = {
        "nobody_stated_but_a_web_page_says": bottle.get("facts_from_the_web"),
        "look_up": to_look_up(con).get(bottle["wine_id"]),
    }
    return {name: value for name, value in web.items() if value}


def _worked_out(con: duckdb.DuckDBPyConnection, bottle: Mapping[str, Any]) -> dict[str, Any]:
    """What nobody stated: the colour when it follows from something else, usual grapes, the structure and the window."""
    [wine] = rows(con, "SELECT * FROM dim_wines WHERE wine_id = ?", [bottle["wine_id"]]) or [{}]
    if not wine:
        return {"nothing_else": "the ontology does not know the wine's place", **_window(bottle, {})}
    follows = {
        name: {
            "value": wine[name],
            "from": contracts.meaning("dim_wines", basis, wine[basis]),
        }
        for name, basis in (("colour", "colour_basis"), ("usual_grapes", "grapes_basis"))
        if wine[name] and wine[basis] != "stated"
    }
    structure = {
        axis: wine[axis] for axis in _AXES if wine[axis] is not None and axis not in wine["stated_axes"]
    }
    if structure:
        basis = contracts.meaning("dim_wines", "structure_basis", wine["structure_basis"])
        follows["structure"] = {"value": structure, "scale": "0 to 5", "from": basis}
    return follows | _window(bottle, wine)


def _window(bottle: Mapping[str, Any], wine: Mapping[str, Any]) -> dict[str, Any]:
    years = {year: bottle[year] for year in WINDOW if bottle[year] is not None}
    return {
        "drinking_window": {
            "value": years or None,
            "from": _WINDOW_FROM.get(bottle["window_source"])
            or contracts.meaning("dim_wines", "window_source", bottle["window_source"]),
            "estimated_years": [year for year in years if bottle[f"{year}_is_estimate"]],
            **{k: wine[k] for k in ("window_note", "window_override_reason") if wine.get(k)},
        }
    }


def _recorded(lines: Lake, bottle_id: str) -> Iterator[dict[str, Any]]:
    """What was recorded about the bottle, the first entry first. A note there often says where a correction is from.

    `on` is a day that somebody named. Of the rest only the day it was recorded is known.
    """
    events = [e for e in wines.latest(lines, _EVENTS).values() if e["bottle_id"] == bottle_id]
    for event in sorted(events, key=lambda e: e["recorded_at"]):
        said = {k: event[k] for k in _OF_AN_EVENT if event.get(k) is not None}
        # Of a bottle that was not ordered, "acquired" has the time at which it was entered.
        named = (event["event_type"] in _HAS_ITS_DAY or event["order_id"]) and event["occurred_at"]
        on = {"on": _day(event["occurred_at"])} if named else {}
        if event["event_type"] == "ordered" and event["purchase_date"]:
            on = {"on": event["purchase_date"]}  # the day as it was said, wherever that was
        yield {"what": event["event_type"], **on, "recorded_on": _day(event["recorded_at"]), **said}


def _day(moment: str) -> str:
    return settings.day_of(moment).isoformat()
