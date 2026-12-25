"""Outside wines like one the owner has, like a taste put in words, or like the owner's palate.

score = weights.structure * cosine(structure vectors) + weights.notes * note similarity. The note similarity is the cosine
with the review of a wine, mixed with that of the words typical of its grape and place (config `typical_words`): a review
is one person's evening, and most wines without one would otherwise never come up. DuckDB compares every reference wine;
there is no index to go stale.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import duckdb

from .. import contracts, ontology
from ..queries import rows
from . import (
    AXES,
    MIDDLE,
    NO_PALATE,
    NOTE_TYPE,
    STRUCTURE_TYPE,
    Embed,
    clean,
    config,
    default_embed,
    explain,
    kinds,
    mean_vector,
    palate,
    same_producers,
    stored_vectors,
    structure_vector,
    typical_style,
    why_no_style,
)
from .colour import colour_name, stated_colours
from .likely import by_colour_and_place
from .reference import Atlas, Limits, said_sweetness, says_sparkling, styles, wines_sql

_SEPARATOR = "\x1f"


@dataclass
class _Seed:
    """Where the search starts. Of its traits, a null one is open: wines of either kind are listed."""

    kind: str  # wine, text or palate
    name: str
    axes: dict[str, float | None] = field(default_factory=dict)
    structure: list[float] | None = None
    notes: list[float] | None = None
    remarks: list[str] = field(default_factory=list)
    wine: Mapping[str, Any] | None = None
    colour: str | None = None
    sparkling: bool | None = False
    sweetness: str | None = "dry"
    place: str | None = None  # where to look, for a wine of which little more than its place is known
    why: dict[str, str] = field(
        default_factory=dict
    )  # a trait, to where its value comes from or why it is open


def recommend(
    con: duckdb.DuckDBPyConnection,
    *,
    seed_wine_id: str | None = None,
    tasting_notes: str | None = None,
    exclude_owned: bool = True,
    asked: Limits | None = None,
    limit: int = 5,
    embed: Embed | None = None,
) -> dict[str, Any]:
    """The outside wines most like a wine of the cellar, a described taste or, with neither, what the owner likes; and the kinds of
    wine that the ontology describes alike.

    What `asked` leaves open follows the wine or the words: the colour, still or sparkling, dry or sweet. Where nothing
    says, it is still and dry. `limits` of the answer names each limit applied, and why. With `exclude_owned`, the grape
    of a producer the owner has had it from is left out. `embed` turns a text into a vector like those of
    mart_wine_embeddings. Raises ValueError for a wine that is not known, for two seeds at once, and for a colour or a
    sweetness that dim_wines doesn't have.
    """
    if seed_wine_id and tasting_notes:
        raise ValueError("give a wine or a taste in words, not both")
    embed = embed or default_embed
    if seed_wine_id:
        seed = _from_wine(con, seed_wine_id, embed)
    elif tasting_notes and tasting_notes.strip():
        seed = _from_text(tasting_notes, embed)
    else:
        seed = _from_palate(con)
    asked = asked or Limits()
    if seed.place and not asked.only:
        asked = replace(asked, only=(seed.place,))
    limits, said = _limits(seed, asked)
    answer: dict[str, Any] = {
        "seed": {"kind": seed.kind, "name": seed.name, "axes": {a: seed.axes.get(a) for a in AXES}},
        "limits": said,
        "recommendations": [],
        "kinds_of_wine": [],
        "kinds_note": kinds.NOTE,
        "remarks": seed.remarks,
    }
    if seed.structure is None and seed.notes is None:
        return answer | {"limits": []}  # nothing was looked up, so nothing was kept to
    atlas = Atlas(con, limits)
    if atlas.unknown:
        names = ", ".join(clean(n, 40) for n in atlas.unknown)
        said.append(f"Not known as a place or a grape, so nothing was found or left out by it: {names}.")
    found = styles(atlas.nodes, seed.notes, embed)
    wines, counts = _nearest(con, seed, limits, atlas, found, exclude_owned, limit)
    said += _counted(counts, limits, exclude_owned)
    if not wines:
        seed.remarks.append("No reference wine passes the limits, or no corpus has been fetched yet.")
    answer["recommendations"] = [_described(i, r, seed) for i, r in enumerate(wines, 1)]
    known = _known(con, seed, atlas, exclude_owned)
    answer["kinds_of_wine"] = kinds.alike(found, seed.axes, seed.structure, limits, atlas, known, limit)
    return answer


# --- the limits -----------------------------------------------------------------------------------------------------


def _limits(seed: _Seed, asked: Limits) -> tuple[Limits, list[str]]:
    """What was asked for, else the seed's own, and the same in words."""
    said, traits = [], {}
    for trait in ("colour", "sparkling", "sweetness"):
        value, why = getattr(asked, trait), "as asked"
        if value is None:
            value, why = getattr(seed, trait), seed.why.get(trait, "")
        elif trait != "sparkling" and value not in contracts.enum("dim_wines", trait):
            raise ValueError(f"{trait} is one of {', '.join(contracts.enum('dim_wines', trait))}")
        traits[trait] = value
        if value is not None:
            said.append(f"Only {_trait_name(trait, value)} wines, {why}.")
        elif why:
            said.append(why)
    if asked.only:
        said.append(f"Kept to: {', '.join(clean(n, 60) for n in asked.only)}.")
    if asked.leave_out:
        said.append(f"Left out: {', '.join(clean(n, 60) for n in asked.leave_out)}.")
    if asked.max_price_usd is not None:
        said.append(
            f"At most ${asked.max_price_usd:g}, against the price in the review brought to today's level: an estimate."
        )
    return replace(asked, **traits), said


def _trait_name(trait: str, value: str | bool) -> str:
    if isinstance(value, bool):
        return "sparkling" if value else "still"
    return colour_name(value) if trait == "colour" else value.replace("_", "-")


def _counted(counts: Mapping[str, int], limits: Limits, exclude_owned: bool) -> list[str]:
    said = []
    if limits.max_price_usd is not None:
        said.append(
            f"{counts['unpriced']:,} reference wines are left out because no price is on record for them."
        )
    if not exclude_owned:
        return said
    others = "Other producers of the grapes and places you have stay in."
    if counts["owned"]:
        said.append(
            f"Left out as known to you: {counts['owned']} reference wines by {counts['makers']} of your producers, of a grape"
            f" you have had from them. {others}"
        )
    else:
        said.append(
            f"None of these wines is of a grape and a producer you have had, so none was left out for that. {others}"
        )
    return said


# --- where to start from --------------------------------------------------------------------------------------------


def _from_wine(con: duckdb.DuckDBPyConnection, wine_id: str, embed: Embed) -> _Seed:
    # A wine whose appellation is not resolved is only in the cellar's own table.
    found = rows(con, "SELECT * FROM dim_wines WHERE wine_id = ?", [wine_id]) or rows(
        con,
        "SELECT *, NULL AS appellation_id, NULL AS sweetness, NULL AS classification, 'stated' AS grapes_basis,"
        " appellation AS appellation_label"
        " FROM mart_cellar_current WHERE wine_id = ? LIMIT 1",
        [wine_id],
    )
    if not found:
        raise ValueError(
            f"nothing is known about the wine {clean(wine_id, 80)!r}: take a wine_id from query_cellar"
        )
    wine = found[0]
    seed = _Seed(
        "wine", clean(wine["display_name"]), {a: wine[a] for a in AXES}, structure_vector(wine), wine=wine
    )
    _traits_of_wine(seed, wine)
    notes = rows(
        con,
        "SELECT note_text, sha256(note_text) AS sha FROM fct_tasting_notes"
        " WHERE wine_id = ? AND trim(note_text) <> '' ORDER BY note_id",
        [wine_id],
    )
    texts = [(n["sha"], n["note_text"]) for n in notes]
    texts += _typical_words(wine, seed)
    seed.notes = mean_vector(stored_vectors(con, texts, embed))
    if likely := by_colour_and_place(con, [wine]).get(wine_id):
        seed.axes = {a: likely.axes[a] for a in AXES}
        seed.structure, seed.place = structure_vector(seed.axes), likely.place
        near = f" and wines from {clean(likely.place, 60)} are listed" if likely.place else ""
        seed.remarks.append(f"How it tastes is not on record, so it is taken for {likely.said}{near}.")
        return seed
    if seed.structure is None and seed.notes is None:
        seed.remarks.append(
            f"Nothing is known about how it tastes: {why_no_style(seed.colour, seed.sparkling)}."
        )
        return seed
    if wine["appellation_id"] is None:
        seed.remarks.append("Its appellation is not resolved: this rests on its grape, not on its place.")
    if seed.structure is None:
        seed.remarks.append("Its structure is not known, so only tasting words are compared.")
    if seed.notes is None:
        seed.remarks.append("There are no tasting words for it, so only structure is compared.")
    elif notes:
        seed.remarks.append(f"Uses {len(notes)} of your own notes on it.")
    return seed


def _typical_words(wine: Mapping[str, Any], seed: _Seed) -> list[tuple[str, str]]:
    """What the ontology says such a wine tastes of. Its grapes alone don't tell a colour that the tables leave open, and
    the usual ones of a place are not this wine's."""
    if not seed.colour:
        return []
    grapes = wine["grapes"] if wine["grapes_basis"] == "stated" else []
    style = typical_style(wine["appellation_id"], grapes, seed.colour, seed.sparkling)
    return [(style["text_sha"], style["style_text"])] if style and style["style_text"] else []


def _traits_of_wine(seed: _Seed, wine: Mapping[str, Any]) -> None:
    """Its colour, whether it sparkles and how sweet it is, each with where that comes from."""
    like = "like the wine you gave"
    seed.colour, seed.sparkling = wine["colour"], bool(wine["is_sparkling"])
    named = " ".join(str(wine[k] or "") for k in ("cuvee", "classification", "appellation_label"))
    sweetness = wine["sweetness"] or said_sweetness(named)
    seed.sweetness = sweetness or "dry"
    seed.why = {
        "colour": like
        if seed.colour
        else "The colour of the wine you gave is not known, so wines of every colour are listed.",
        "sparkling": like,
        "sweetness": like if sweetness else "as most are: how sweet the wine you gave is, is not on record",
    }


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
    _traits_of_words(seed, text)
    seed.remarks.append(
        "Of the words only the taste and a colour count. A place, a grape, a price or a 'not' in them is no limit: that"
        " needs only, leave_out or max_price_usd."
    )
    return seed


def _traits_of_words(seed: _Seed, text: str) -> None:
    """A colour the words state. Where they speak of bubbles or of sweetness, that trait is left open."""
    colours = stated_colours(text)
    if len(colours) == 1:
        seed.colour, seed.why["colour"] = colours[0], "as your words say"
    elif colours:
        named = " and ".join(map(colour_name, colours))
        seed.why["colour"] = f"The words name {named}, so wines of every colour are listed."
    seed.why["sparkling"] = seed.why["sweetness"] = "as your words ask for no other"
    if says_sparkling(text):
        seed.sparkling = None
        seed.why["sparkling"] = "Sparkling and still wines are listed: give sparkling to keep to one of them."
    if said_sweetness(text) in ("sweet", "off_dry"):
        seed.sweetness = None
        seed.why["sweetness"] = "Dry and sweet wines are listed: give sweetness to keep to one of them."


def _from_palate(con: duckdb.DuckDBPyConnection) -> _Seed:
    liked = palate(con)
    if liked is None:
        nowhere = f"{NO_PALATE}, so there is nothing to start from: give a wine or a taste in words."
        return _Seed("palate", "what you like", remarks=[nowhere])
    seed = _Seed(
        "palate",
        "your palate",
        {a: liked[a] for a in AXES},
        liked["structure_vector"] and list(liked["structure_vector"]),
        liked["note_vector"] and list(liked["note_vector"]),
        why=dict.fromkeys(("sparkling", "sweetness"), "as nothing asks for others"),
    )
    if seed.structure is None or seed.notes is None:
        missing = "structure" if seed.structure is None else "tasting words"
        seed.remarks.append(f"The profile has no {missing}: only the other half is compared.")
    return seed


# --- the search -----------------------------------------------------------------------------------------------------


def _nearest(
    con: duckdb.DuckDBPyConnection,
    seed: _Seed,
    limits: Limits,
    atlas: Atlas,
    found: Sequence[Mapping[str, Any]],
    exclude_owned: bool,
    limit: int,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The best wines, and how many were left out as known to the owner or for want of a price."""
    settings = config()
    caps, typical = settings["diversity"], float(settings["typical_words"])
    score, needed = _score(seed)
    # A wine whose alcohol or oak is not known stays in.
    allowed = [
        f"(w.{column} IS NULL OR w.{column} <= {float(settings['hard_filters'][name])})"
        for column, name in (("abv", "max_abv"), ("oak_level", "max_oak_level"))
        if settings["hard_filters"][name] is not None
    ]
    affordable = "true" if limits.max_price_usd is None else "coalesce(price_today <= $max_price, false)"
    wines, params = wines_sql(limits, atlas, found)
    sql = f"""
WITH {wines},
compared AS (
    SELECT
        w.*,
        list_contains($owned::VARCHAR[], concat_ws('{_SEPARATOR}', w.producer, w.colour, w.grape_id)) AS is_owned,
        {_structure(seed)} AS structure_similarity,
        {_cosine("e.embedding", "$notes", NOTE_TYPE)} AS review_similarity
    FROM wines AS w
    LEFT JOIN mart_wine_embeddings AS e ON e.text_sha = w.text_sha
    WHERE {" AND ".join(allowed) or "true"}
),
-- A wine without a review gets the average of its grape: no words is neither a plus nor a minus.
worded AS (
    SELECT
        *,
        coalesce(review_similarity, avg(review_similarity) OVER (PARTITION BY grape_id, colour), avg(review_similarity) OVER ())
            AS likely_review,
        coalesce({typical} * typical + {1 - typical} * likely_review, typical, likely_review) AS note_similarity
    FROM compared
),
scored AS (SELECT *, {score} AS score FROM worded WHERE {needed}),
counted AS (
    SELECT
        count(*) FILTER (WHERE is_owned) AS owned,
        count(DISTINCT producer) FILTER (WHERE is_owned) AS makers,
        count(*) FILTER (WHERE NOT is_owned AND price_today IS NULL) AS unpriced
    FROM scored
),
titled AS (
    SELECT
        *,
        coalesce({_plain("producer")}, reference_id) AS maker,
        -- The title without its vintage: producer, designation, grape and place.
        concat_ws(' ', {_plain("producer")}, regexp_replace({_plain("title")}, '\\b(19|20)[0-9]{{2}}\\b', '', 'g'), grape_id)
            AS wine
    FROM scored
    WHERE NOT is_owned AND {affordable}
),
best_of_wine AS (
    SELECT *, list_sort(list_distinct(list(vintage) OVER (PARTITION BY wine))) AS vintages
    FROM titled
    QUALIFY row_number() OVER (PARTITION BY wine ORDER BY score DESC, reference_id) = 1
),
best_of_producer AS (
    SELECT * FROM best_of_wine
    QUALIFY row_number() OVER (PARTITION BY maker ORDER BY score DESC, reference_id) <= {caps["per_producer"]}
),
best_of_grape AS (
    SELECT * FROM best_of_producer
    QUALIFY row_number() OVER (
        PARTITION BY coalesce(grape_id, variety, reference_id) ORDER BY score DESC, reference_id
    ) <= {caps["per_grape"]}
)
SELECT c.*, b.* EXCLUDE (maker, wine)
FROM counted AS c LEFT JOIN (SELECT * FROM best_of_grape ORDER BY score DESC, reference_id LIMIT $limit) AS b ON true
ORDER BY b.score DESC, b.reference_id
"""
    params |= {"notes": seed.notes, "structure": seed.structure, "limit": limit}
    params["owned"] = _owned(con, seed) if exclude_owned else []
    if limits.max_price_usd is not None:
        params["max_price"] = limits.max_price_usd
    best = rows(con, sql, {k: v for k, v in params.items() if f"${k}" in sql})
    counts = {k: best[0][k] for k in ("owned", "makers", "unpriced")}
    return [w for w in best if w["reference_id"] is not None], counts


def _score(seed: _Seed) -> tuple[str, str]:
    """The score of a wine, and what it takes to have one."""
    if seed.notes is None:
        return "structure_similarity", "structure_similarity IS NOT NULL"
    if seed.structure is None:
        return "note_similarity", "note_similarity IS NOT NULL"
    weights = config()["weights"]
    share = weights["structure"] / (weights["structure"] + weights["notes"])
    return (
        f"{share} * structure_similarity + {1 - share} * coalesce(note_similarity, structure_similarity)",
        "structure_similarity IS NOT NULL",
    )


def _structure(seed: _Seed) -> str:
    """The likeness of the seven axes, or of those that the words name."""
    axes = [f"w.{a} - {MIDDLE}" if seed.kind != "text" or seed.axes[a] is not None else "0" for a in AXES]
    likeness = _cosine(f"[{', '.join(axes)}]::{STRUCTURE_TYPE}", "$structure", STRUCTURE_TYPE)
    if seed.kind == "text":  # in the middle on every axis that is named: neither like it nor unlike it
        likeness = f"coalesce({likeness}, 0)"
    known = " AND ".join(f"w.{a} IS NOT NULL" for a in AXES)
    return f"CASE WHEN {known} AND $structure IS NOT NULL THEN {likeness} END"


def _cosine(column: str, parameter: str, kind: str) -> str:
    value = f"array_cosine_similarity({column}, {parameter}::{kind})"
    return f"CASE WHEN isfinite({value}) THEN {value}::DOUBLE END"


def _plain(column: str) -> str:
    return f"strip_accents(lower({column}))"


def _known(con: duckdb.DuckDBPyConnection, seed: _Seed, atlas: Atlas, exclude_owned: bool) -> set[str]:
    """The places and grapes that are no news: those of the seed and, with `exclude_owned`, of every wine on record."""
    mine = [dict(seed.wine)] if seed.wine else []
    if exclude_owned:
        mine += rows(con, "SELECT appellation_id, grapes FROM dim_wines")
    places = {p for wine in mine for p in atlas.path(wine["appellation_id"])}
    return places | {wine["grapes"][0] for wine in mine if len(wine["grapes"] or []) == 1}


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
    return sorted(
        {
            _SEPARATOR.join(v for v in (producer, t["colour"], t["grape_id"]) if v)
            for wine in mine
            for producer in same_producers(wine["producer"] or "", by_producer)
            for t in by_producer[producer]
            if _is_known(wine, t)
        }
    )


def _is_known(wine: Mapping[str, Any], theirs: Mapping[str, Any]) -> bool:
    """Whether the owner has had this grape of the producer. A corpus names a blend as a blend, not by its grapes; of a
    wine whose grape nobody stated, and of a colour that isn't known, it may be the same."""
    same_colour = None in (theirs["colour"], wine["colour"]) or theirs["colour"] == wine["colour"]
    grapes = wine["grapes"] or []
    return theirs["grape_id"] in grapes or (len(grapes) != 1 and same_colour)


# --- the explanation ------------------------------------------------------------------------------------------------


def _price_note(wine: Mapping[str, Any]) -> str | None:
    if wine["price_usd"] is None:
        return None
    age = config()["prices"][wine["corpus"]]["age"]
    return f"{age[0].upper()}{age[1:]}, not today's: about ${wine['price_today']:.0f} at today's price level, an estimate."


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
        "is_sparkling": wine["is_sparkling"],
        "sweetness": wine["sweetness"],
        "vintages_seen": [v for v in wine["vintages"] if v is not None],
        "price_usd": wine["price_usd"],
        "price_note": _price_note(wine),
        "score": wine["score"],
        "structure_similarity": wine["structure_similarity"],
        "note_similarity": wine["note_similarity"],
        "has_a_review": wine["review_similarity"] is not None,
        "structure_basis": wine["structure_basis"],
        "alike": alike,
        "differs": differs,
        "reference_id": wine["reference_id"],
    }
