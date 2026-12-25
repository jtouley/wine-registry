"""Outside wines like one the owner has, like a taste put in words, or like the owner's palate.

score = weights.structure * cosine(structure vectors) + weights.notes * cosine(note embeddings), as in
dbt/macros/structure.sql. DuckDB compares every reference wine; there is no index to go stale.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import duckdb

from .. import contracts, ontology
from ..queries import rows
from . import (
    AXES,
    MIDDLE,
    NOTE_TYPE,
    STRUCTURE_TYPE,
    Embed,
    clean,
    config,
    default_embed,
    explain,
    mean_vector,
    same_producers,
    stored_vectors,
    structure_vector,
)
from .colour import colour_name, stated_colours

_SEPARATOR = "\x1f"


@dataclass
class _Seed:
    kind: str  # wine, text or palate
    name: str
    axes: dict[str, float | None] = field(default_factory=dict)
    structure: list[float] | None = None
    notes: list[float] | None = None
    remarks: list[str] = field(default_factory=list)
    wine: Mapping[str, Any] | None = None
    colour: str | None = None  # the one the words ask for: no other is recommended


def recommend(
    con: duckdb.DuckDBPyConnection,
    *,
    seed_wine_id: str | None = None,
    tasting_notes: str | None = None,
    exclude_owned: bool = True,
    limit: int = 5,
    embed: Embed | None = None,
) -> dict[str, Any]:
    """The reference wines most like a wine of the cellar, a described taste or, with neither, the palate.

    `embed` turns a text into a vector like those of mart_wine_embeddings; the model is loaded only when a text has
    no vector there yet. When the words state the wine's colour, only wines of that colour are given. Raises ValueError
    for a wine that is not known and for two seeds at once.
    """
    if seed_wine_id and tasting_notes:
        raise ValueError("give a wine or a taste in words, not both")
    if seed_wine_id:
        seed = _from_wine(con, seed_wine_id, embed or default_embed)
    elif tasting_notes and tasting_notes.strip():
        seed = _from_text(tasting_notes, embed or default_embed)
    else:
        seed = _from_palate(con)
    answer: dict[str, Any] = {
        "seed": {
            "kind": seed.kind,
            "name": seed.name,
            "colour": seed.colour,
            "axes": {a: seed.axes.get(a) for a in AXES},
        },
        "recommendations": [],
        "remarks": seed.remarks,
    }
    if seed.structure is None and seed.notes is None:
        return answer
    found = _nearest(con, seed, exclude_owned, limit)
    if not found:
        seed.remarks.append("No reference wine passes the filters, or no corpus has been fetched yet.")
    answer["recommendations"] = [_described(i, r, seed) for i, r in enumerate(found, 1)]
    return answer


# --- where to start from --------------------------------------------------------------------------------------------


def _from_wine(con: duckdb.DuckDBPyConnection, wine_id: str, embed: Embed) -> _Seed:
    found = rows(con, "SELECT * FROM dim_wines WHERE wine_id = ?", [wine_id])
    if not found:
        waiting = rows(con, "SELECT 1 FROM mart_cellar_current WHERE wine_id = ?", [wine_id])
        reason = "its appellation is not resolved yet" if waiting else "take a wine_id from query_cellar"
        raise ValueError(f"nothing is known about the wine {clean(wine_id, 80)!r}: {reason}")
    wine = found[0]
    seed = _Seed(
        "wine", clean(wine["display_name"]), {a: wine[a] for a in AXES}, structure_vector(wine), wine=wine
    )
    notes = rows(
        con,
        "SELECT note_text, sha256(note_text) AS sha FROM fct_tasting_notes"
        " WHERE wine_id = ? AND trim(note_text) <> '' ORDER BY note_id",
        [wine_id],
    )
    texts = [(n["sha"], n["note_text"]) for n in notes]
    style = ontology.style(wine["appellation_id"], wine["grapes"], wine["colour"])
    if style and style["style_text"]:
        texts.append((style["text_sha"], style["style_text"]))
    seed.notes = mean_vector(stored_vectors(con, texts, embed))
    if seed.structure is None:
        seed.remarks.append("Its structure is not known, so only tasting words are compared.")
    if seed.notes is None:
        seed.remarks.append("There are no tasting words for it, so only structure is compared.")
    elif notes:
        seed.remarks.append(f"Uses {len(notes)} of your own notes on it.")
    return seed


def _from_text(text: str, embed: Embed) -> _Seed:
    axes = ontology.text_axes(text)
    known = [a for a in AXES if axes.get(a) is not None]
    seed = _Seed("text", clean(text), {a: axes.get(a) for a in AXES}, notes=list(embed(text)))
    if not any(seed.notes or []):
        seed.notes = None  # not one word the model knows
    if known:
        # An axis the text says nothing about has no say: _nearest leaves it out of the wines' vectors too.
        seed.structure = [(axes[a] - MIDDLE) if a in known else 0.0 for a in AXES]
    if seed.structure is None or not any(seed.structure):
        seed.structure = None
        seed.remarks.append(
            "The words say nothing about acidity, body, tannin or oak: only the wording is compared."
        )
    colours = stated_colours(text)
    if len(colours) == 1:
        seed.colour = colours[0]
        seed.remarks.append(
            f"You asked for {colour_name(seed.colour)}: only wines known to be {colour_name(seed.colour)} are listed."
        )
    elif colours:
        named = " and ".join(map(colour_name, colours))
        seed.remarks.append(f"The words name {named}, so wines of every colour are listed.")
    return seed


def _from_palate(con: duckdb.DuckDBPyConnection) -> _Seed:
    found = rows(con, "SELECT * FROM mart_palate")
    if not found:
        return _Seed(
            "palate", "your palate", remarks=["There is no palate profile yet: the cellar is empty."]
        )
    palate = found[0]
    seed = _Seed(
        "palate",
        "your palate",
        {a: palate[a] for a in AXES},
        palate["structure_vector"] and list(palate["structure_vector"]),
        palate["note_vector"] and list(palate["note_vector"]),
    )
    if palate["basis"] == "cold_start":
        seed.remarks.append(
            f"No tasting has been scored above the liking threshold yet: this rests on the {palate['wines_used']} wines"
            " you bought, not on what you liked."
        )
    if seed.structure is None or seed.notes is None:
        missing = "structure" if seed.structure is None else "tasting words"
        seed.remarks.append(f"The profile has no {missing}: only the other half is compared.")
    return seed


# --- the search -----------------------------------------------------------------------------------------------------


def _nearest(
    con: duckdb.DuckDBPyConnection, seed: _Seed, exclude_owned: bool, limit: int
) -> list[dict[str, Any]]:
    settings = config()
    weights, limits, caps = settings["weights"], settings["hard_filters"], settings["diversity"]
    if seed.notes is None:
        score, needed = "structure_similarity", "structure_similarity IS NOT NULL"
    elif seed.structure is None:
        score, needed = "note_similarity", "note_similarity IS NOT NULL"
    else:
        # A wine without a review gets the average note similarity: no words is neither a plus nor a minus.
        share = weights["structure"] / (weights["structure"] + weights["notes"])
        score = (
            f"{share} * structure_similarity"
            f" + {1 - share} * coalesce(note_similarity, avg(note_similarity) OVER (), structure_similarity)"
        )
        needed = "structure_similarity IS NOT NULL"
    # A wine whose alcohol or oak is not known stays in; one whose colour is not known may be of another.
    allowed = [
        f"(r.{column} IS NULL OR r.{column} <= {float(limits[limit])})"
        for column, limit in (("abv", "max_abv"), ("oak_level", "max_oak_level"))
        if limits[limit] is not None
    ]
    if seed.colour:
        allowed.append(f"r.colour = {contracts.literal(seed.colour)}")
    structure = _cosine("r.structure_vector", "$1", STRUCTURE_TYPE)
    if seed.kind == "text":
        named = [
            f"r.structure_vector[{i}]" if seed.axes[a] is not None else "0" for i, a in enumerate(AXES, 1)
        ]
        structure = _cosine(f"[{', '.join(named)}]::{STRUCTURE_TYPE}", "$1", STRUCTURE_TYPE)
        # In the middle on every axis that is named: neither like it nor unlike it.
        structure = (
            f"CASE WHEN r.structure_vector IS NOT NULL AND $1 IS NOT NULL THEN coalesce({structure}, 0) END"
        )
    sql = f"""
WITH compared AS (
    SELECT
        r.reference_id, r.corpus, r.title, r.producer, r.vintage, r.grape_id, r.variety, r.colour, r.country,
        r.region, r.appellation_label, r.price_usd, r.structure_basis, {", ".join(f"r.{a}" for a in AXES)},
        {structure} AS structure_similarity,
        {_cosine("e.embedding", "$2", NOTE_TYPE)} AS note_similarity
    FROM dim_reference_wines AS r
    LEFT JOIN mart_wine_embeddings AS e ON e.text_sha = r.text_sha
    WHERE {" AND ".join(allowed) or "true"}
),
scored AS (SELECT *, {score} AS score FROM compared WHERE {needed}),
named AS (
    SELECT
        *,
        coalesce({_plain("producer")}, reference_id) AS maker,
        -- The title without its vintage: producer, designation, grape and place.
        concat_ws(' ', {_plain("producer")}, regexp_replace({_plain("title")}, '\\b(19|20)[0-9]{{2}}\\b', '', 'g'), grape_id)
            AS wine
    FROM scored
    WHERE NOT list_contains($3::VARCHAR[], concat_ws('{_SEPARATOR}', producer, colour, grape_id))
),
wines AS (
    SELECT *, list_sort(list_distinct(list(vintage) OVER (PARTITION BY wine))) AS vintages
    FROM named
    QUALIFY row_number() OVER (PARTITION BY wine ORDER BY score DESC, reference_id) = 1
),
best_of_producer AS (
    SELECT * FROM wines
    QUALIFY row_number() OVER (PARTITION BY maker ORDER BY score DESC, reference_id) <= {caps["per_producer"]}
),
best_of_grape AS (
    SELECT * FROM best_of_producer
    QUALIFY row_number() OVER (
        PARTITION BY coalesce(grape_id, variety, reference_id) ORDER BY score DESC, reference_id
    ) <= {caps["per_grape"]}
)
SELECT * EXCLUDE (maker, wine) FROM best_of_grape ORDER BY score DESC, reference_id LIMIT $4
"""
    excluded = _owned(con, seed) if exclude_owned else []
    return rows(con, sql, [seed.structure, seed.notes, excluded, limit])


def _cosine(column: str, parameter: str, kind: str) -> str:
    value = f"array_cosine_similarity({column}, {parameter}::{kind})"
    return f"CASE WHEN isfinite({value}) THEN {value}::DOUBLE END"


def _plain(column: str) -> str:
    return f"strip_accents(lower({column}))"


def _owned(con: duckdb.DuckDBPyConnection, seed: _Seed) -> list[str]:
    """The producer, colour and grape of every reference wine the owner knows: bought once, or the seed itself."""
    mine = rows(
        con,
        "SELECT producer, colour, grapes FROM dim_wines UNION SELECT producer, colour, grapes FROM mart_cellar_current",
    )
    if seed.wine:
        mine.append(dict(seed.wine))
    theirs = rows(
        con, "SELECT DISTINCT producer, colour, grape_id FROM dim_reference_wines WHERE producer IS NOT NULL"
    )
    by_producer: dict[str, list[dict[str, Any]]] = {}
    for t in theirs:
        by_producer.setdefault(t["producer"], []).append(t)
    excluded = set()
    for wine in mine:
        for producer in same_producers(wine["producer"] or "", by_producer):
            for t in by_producer[producer]:
                # A corpus names a blend as a blend, not by its grapes.
                blend = len(wine["grapes"]) > 1 and t["colour"] == wine["colour"]
                if t["grape_id"] in wine["grapes"] or blend:
                    excluded.add(_SEPARATOR.join(v for v in (producer, t["colour"], t["grape_id"]) if v))
    return sorted(excluded)


# --- the explanation ------------------------------------------------------------------------------------------------


def _described(rank: int, wine: Mapping[str, Any], seed: _Seed) -> dict[str, Any]:
    alike, differs = explain(seed.axes, wine)
    return {
        "rank": rank,
        "title": clean(wine["title"]),
        "producer": wine["producer"] and clean(wine["producer"]),
        "grape": wine["variety"] and clean(wine["variety"], 60),
        "appellation": wine["appellation_label"] and clean(wine["appellation_label"], 80),
        "region": wine["region"] and clean(wine["region"], 80),
        "country": wine["country"] and clean(wine["country"], 60),
        "colour": wine["colour"],
        "vintages_seen": [v for v in wine["vintages"] if v is not None],
        "price_usd": wine["price_usd"],
        "price_note": config()["prices"][wine["corpus"]]["age"] if wine["price_usd"] is not None else None,
        "score": wine["score"],
        "structure_similarity": wine["structure_similarity"],
        "note_similarity": wine["note_similarity"],
        "structure_basis": wine["structure_basis"],
        "alike": alike,
        "differs": differs,
        "reference_id": wine["reference_id"],
    }
