"""How a wine is likely to taste when all that is known of it is its colour and place, and perhaps what the owner wrote.

An average to compare a bottle by, so that one is not passed over only because nobody stated its grape. It is no fact about
the wine: it is never stored, and whoever uses it says so.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import duckdb

from .. import ontology, settings
from ..queries import rows
from . import AXES, clean, config
from .colour import colour_name


@dataclass(frozen=True)
class Likely:
    axes: dict[str, float]  # and abv, when the outside wines tell it
    place: str | None  # where the wines are from; None: the average of the grapes that make this colour
    said: str  # what it rests on, to end a sentence with


def by_colour_and_place(
    con: duckdb.DuckDBPyConnection, wines: Iterable[Mapping[str, Any]]
) -> dict[str, Likely]:
    """By wine_id, for the wines without a structure whose colour is known. A sparkling wine has none: the outside wines
    don't say which of them are. `wines` need wine_id, colour, is_sparkling, acidity and appellation_id."""
    unknown = {
        w["wine_id"]: w
        for w in wines
        if any(w[a] is None for a in AXES) and w["colour"] and not w["is_sparkling"]
    }
    if not unknown:
        return {}
    averages = _averages(con, unknown.values())
    words = _own_words(con, list(unknown))
    found = {}
    for wine_id, wine in unknown.items():
        likely = averages.get(wine_id) or _of_the_colour(wine["colour"])
        if likely is None:
            continue
        own = words.get(wine_id, {})
        said = f"{likely.said}, and what you wrote about it" if own else likely.said
        found[wine_id] = Likely(likely.axes | own, likely.place, said)
    return found


_AVERAGES = f"""
WITH asked AS (
    SELECT unnest($asked::STRUCT(wine_id VARCHAR, depth INTEGER, name VARCHAR, colour VARCHAR)[], max_depth := 2)
),
named AS (
    SELECT DISTINCT r.reference_id, r.colour, unnest([r.appellation_label, r.region, r.country]) AS name
    FROM dim_reference_wines AS r
    WHERE r.structure_vector IS NOT NULL AND r.colour IN (SELECT colour FROM asked)
)
SELECT a.wine_id, a.name, count(*) AS wines, avg(r.abv) AS abv, {", ".join(f"avg(r.{a}) AS {a}" for a in AXES)}
FROM asked AS a
INNER JOIN named AS n ON n.colour = a.colour AND lower(strip_accents(n.name)) = lower(strip_accents(a.name))
INNER JOIN dim_reference_wines AS r USING (reference_id)
GROUP BY a.wine_id, a.name, a.depth
HAVING count(*) >= $least
QUALIFY row_number() OVER (PARTITION BY a.wine_id ORDER BY a.depth) = 1
"""  # noqa: S608 - fixed names, values bound


def _averages(con: duckdb.DuckDBPyConnection, wines: Iterable[Mapping[str, Any]]) -> dict[str, Likely]:
    """The outside wines of the colour from the nearest place around each wine that has enough of them."""
    nodes = {
        n["appellation_id"]: n
        for n in rows(con, "SELECT appellation_id, parent_id, name FROM dim_appellations")
    }
    asked = [
        {"wine_id": wine["wine_id"], "depth": depth, "name": name, "colour": wine["colour"]}
        for wine in wines
        for depth, name in enumerate(_names_up(nodes, wine["appellation_id"]))
    ]
    colours = {w["wine_id"]: w["colour"] for w in asked}
    if not asked:
        return {}
    found = rows(con, _AVERAGES, {"asked": asked, "least": config()["likely"]["min_wines"]})
    return {
        f["wine_id"]: Likely(
            {k: f[k] for k in (*AXES, "abv") if f[k] is not None},
            f["name"],
            f"the average of {f['wines']:,} {colour_name(colours[f['wine_id']])} wines from {clean(f['name'], 60)}",
        )
        for f in found
    }


def _names_up(nodes: Mapping[str, Mapping[str, Any]], place: str | None) -> list[str]:
    names = []
    while place and place in nodes:
        names.append(nodes[place]["name"])
        place = nodes[place]["parent_id"]
    return names


def _of_the_colour(colour: str) -> Likely | None:
    """The average of the grapes, for a place that is not known or has too few outside wines."""
    grapes = [ontology.style(None, [g["id"]], colour) for g in settings.ontology("grapes")["grapes"]]
    styles = [s for s in grapes if s and not s["is_sparkling"] and all(s[a] is not None for a in AXES)]
    if not styles:
        return None
    axes = {a: sum(s[a] for s in styles) / len(styles) for a in AXES}
    return Likely(axes, None, f"the average of {len(styles)} grapes that make {colour_name(colour)} wine")


def _own_words(con: duckdb.DuckDBPyConnection, wine_ids: list[str]) -> dict[str, dict[str, float]]:
    """The axes that the owner's notes on a wine name."""
    notes = rows(
        con,
        "SELECT wine_id, string_agg(note_text, '. ' ORDER BY note_id) AS words FROM fct_tasting_notes"
        " WHERE list_contains(?::VARCHAR[], wine_id) AND trim(note_text) <> '' GROUP BY wine_id",
        [wine_ids],
    )
    return {n["wine_id"]: axes for n in notes if (axes := ontology.text_axes(n["words"]))}
