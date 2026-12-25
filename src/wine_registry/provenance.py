"""Where a fact comes from: who stated it and when, what was worked out from what, and which data stand behind it."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import duckdb

from . import contracts, settings
from .finished import Reading
from .ingest import wines
from .lake import Lake
from .queries import WINDOW, rows

_AXES = ("acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice")
_WINES, _EVENTS = "raw_wine_records", "raw_bottle_events"
_OF_AN_EVENT = (
    "storage_unit",
    "rack_slot",
    "merchant",
    "purchase_price_usd",
    "purchase_date",
    "note",
    "photo_sha256",
)


def of_bottle(reading: Reading, bottle_id: str) -> dict[str, Any]:
    """Every fact on record about a bottle and its wine, each with its source."""
    found = rows(reading.con, "SELECT * FROM mart_cellar_current WHERE bottle_id = ?", [bottle_id])
    if not found:
        raise ValueError(
            f"There is no bottle {bottle_id[:60]!r} in this cellar: take the id from query_cellar."
        )
    [bottle] = found
    lines = reading.lines([_WINES, _EVENTS])
    return {
        "bottle": bottle["display_name"],
        "wine_id": bottle["wine_id"],
        "stated": _stated(lines, bottle["wine_id"]),
        "worked_out": _worked_out(reading.con, bottle),
        "recorded": list(_recorded(lines, bottle_id)),
        "tables": {
            "dataset_commit": reading.commit or "none: worked out on this computer",
            "built_at": reading.manifest.get("built_at"),
        },
        "outside_data_in_the_tables": outside(reading.manifest),
    }


def outside(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The outside data the tables were made with, and on what terms."""
    config = settings.config("corpora")
    known = {**config["registers"], **config["corpora"]}
    used = {name: count for name, count in manifest.get("sources", {}).items() if count and name in known}
    return [
        {"source": known[name]["title"], "licence": known[name]["licence"], "rows": count}
        for name, count in used.items()
    ]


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
    # Nobody states that a wine with a vintage is not a non-vintage one: that follows.
    return {name: _voices(name, holds[name], lines) for name, lines in said.items() if lines}


def _voices(name: str, value: Any, lines: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by, *others = lines
    fact = {"value": value, **_voice(by)}
    if differing := [{"value": o[name], **_voice(o)} for o in others if o[name] != value]:
        fact["goes_before"] = differing
    return fact


def _voice(line: Mapping[str, Any]) -> dict[str, Any]:
    photo = {"photo_sha256": line["photo_sha256"]} if line.get("photo_sha256") else {}
    return {"by": _meaning(_WINES, "source", line["source"]), "on": line["recorded_at"][:10], **photo}


def _worked_out(con: duckdb.DuckDBPyConnection, bottle: Mapping[str, Any]) -> dict[str, Any]:
    """What nobody stated: colour and grapes when they follow from something else, the structure and the window."""
    [wine] = rows(con, "SELECT * FROM dim_wines WHERE wine_id = ?", [bottle["wine_id"]]) or [{}]
    if not wine:
        return {"nothing_else": "the ontology does not know the wine's place", **_window(bottle, {})}
    follows = {
        name: {"value": wine[name], "from": _meaning("dim_wines", f"{name}_basis", wine[f"{name}_basis"])}
        for name in ("colour", "grapes")
        if wine[name] and wine[f"{name}_basis"] != "stated"
    }
    structure = {axis: wine[axis] for axis in _AXES if wine[axis] is not None}
    if structure:
        basis = _meaning("dim_wines", "structure_basis", wine["structure_basis"])
        follows["structure"] = {"value": structure, "scale": "0 to 5", "from": basis}
    return follows | _window(bottle, wine)


def _window(bottle: Mapping[str, Any], wine: Mapping[str, Any]) -> dict[str, Any]:
    years = {year: bottle[year] for year in WINDOW if bottle[year] is not None}
    return {
        "drinking_window": {
            "value": years or None,
            "from": _meaning("dim_wines", "window_source", bottle["window_source"]),
            "estimated_years": [year for year in years if bottle[f"{year}_is_estimate"]],
            **{k: wine[k] for k in ("window_note", "window_override_reason") if wine.get(k)},
        }
    }


def _recorded(lines: Lake, bottle_id: str) -> Iterator[dict[str, Any]]:
    """What was recorded about the bottle, the first entry first. A note there often says where a correction is from."""
    events = [e for e in wines.latest(lines, _EVENTS).values() if e["bottle_id"] == bottle_id]
    for event in sorted(events, key=lambda e: (e["occurred_at"], e["recorded_at"])):
        said = {k: event[k] for k in _OF_AN_EVENT if event.get(k) is not None}
        yield {"what": event["event_type"], "on": event["occurred_at"][:10], **said}


def _meaning(table: str, column: str, value: str) -> str:
    """What the contract says about a value, or the value itself."""
    texts = {v["value"]: v.get("description", v["value"]) for v in contracts.load(table).spec(column)["enum"]}
    return texts.get(value, value)
