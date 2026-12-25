"""Outside wines like one the owner has, or like a taste put in words.

score = weights.structure * cosine(structure vectors) + weights.notes * note similarity. The note similarity is the cosine
with the review of a wine, mixed with that of the words typical of its grape and place (config `typical_words`): a review
is one person's evening, and most wines without one would otherwise never come up. DuckDB compares every reference wine;
there is no index to go stale.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import duckdb

from .. import ontology, settings
from ..enrichment import embeddings
from ..queries import check_limit, likely_grapes, rows
from . import (
    AXES,
    MIDDLE,
    NO_PALATE,
    NOTE_TYPE,
    STRUCTURE_TYPE,
    clean,
    config,
    explain,
    kinds,
    known_producers,
    mean_vector,
    plain_words,
    stored_vectors,
    structure_vector,
    typical_style,
    why_no_style,
)
from .colour import colour_name, colours_named, stated_colours
from .likely import by_colour_and_place
from .liking import Named, Places
from .liking import read as read_liking
from .reference import Atlas, colours_from, said_sweetness, styles, wines_sql
from .refusals import BREAK, REFUSED
from .wishes import Limits, Wishes, checked, split_price, to_ask_first, words_of
from .wishes import read as read_wishes

_SEPARATOR = "\x1f"
_AS_SAID = "as your words say"
_NO_MODEL = "The text model is not on this computer, or the tables were built without it"
_GET_MODEL = "`wine-registry fetch model` and then `wine-registry build` change that."


@dataclass
class _Seed:
    """Where the search starts. Of its traits, a null one is open: wines of either kind are listed."""

    kind: str  # wine, text or nothing
    name: str
    axes: dict[str, float | None] = field(default_factory=dict)
    structure: list[float] | None = None
    notes: list[float] | None = None
    keywords: list[str] = field(default_factory=list)  # in place of notes, when there is no text model
    remarks: list[str] = field(default_factory=list)
    wine: Mapping[str, Any] | None = None
    colour: str | None = None
    sparkling: bool | None = False
    sweetness: str | None = "dry"
    is_told_dry: bool = False  # and not only taken for it, as most wines are
    not_sweetness: tuple[str, ...] = ()
    max_price_usd: float | None = None
    not_colours: tuple[str, ...] = ()
    only: tuple[str, ...] = ()  # countries, which are too large to be a taste
    leave_out: tuple[str, ...] = ()
    place: str | None = None  # where to look, for a wine of which little more than its place is known
    why: dict[str, str] = field(
        default_factory=dict
    )  # a trait, to where its value comes from or why it is open
    to_ask: list[str] = field(default_factory=list)  # before any wine is named


def recommend(
    con: duckdb.DuckDBPyConnection,
    *,
    seed_wine_id: str | None = None,
    tasting_notes: str | None = None,
    exclude_owned: bool = True,
    asked: Limits | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """The outside wines most like a wine of the cellar or a described taste, and the kinds of wine that the ontology describes
    alike. Both are in order of likeness, with what they share and what sets them apart.

    What `asked` leaves open follows the wine or the words: the colour, still or sparkling, dry or sweet, the highest price.
    Where nothing says, it is still and dry. `limits` of the answer names each limit applied, and why. With
    `exclude_owned`, the grape of a producer the owner has had it from is left out. Only a taste in words needs the text
    model; without it, the words are looked for as they are. Raises ValueError for a wine that is not known, for two seeds
    at once, and for a colour or a sweetness that dim_wines doesn't have.
    """
    check_limit(limit)
    asked = checked(asked or Limits())
    seed = _seed(con, seed_wine_id, tasting_notes, asked)
    everywhere, said = _limits(seed, asked)
    answer: dict[str, Any] = {
        "seed": {
            "kind": seed.kind,
            "name": seed.name,
            "taste": explain(seed.axes, seed.axes, seed.colour)[0],
        },
        "limits": said,
        "recommendations": [],
        "kinds_of_wine": [],
        "kinds_note": kinds.NOTE,
        "remarks": seed.to_ask or seed.remarks,
    }
    if seed.to_ask or seed.structure is None and seed.notes is None and not seed.keywords:
        return answer | {"limits": []}  # nothing was looked up, so nothing was kept to
    atlas, limits = Atlas(con, everywhere), everywhere
    if seed.place and not everywhere.only and not atlas.leaves_out(seed.place):
        limits, said[:] = _limits(seed, replace(asked, only=(seed.place,)))
        atlas = Atlas(con, limits)
        seed.remarks.append(
            f"The wines are from {clean(seed.place, 60)}, where such a wine is at home; the kinds of wine may be from anywhere."
        )
    if atlas.unknown:
        names = ", ".join(clean(n, 40) for n in atlas.unknown)
        said.append(f"Not known as a place or a grape, so nothing was found or left out by it: {names}.")
    found = styles(con, atlas.nodes, seed.notes, seed.keywords)
    is_dry_for_sure = limits.sweetness == "dry" and (asked.sweetness == "dry" or seed.is_told_dry)
    if is_dry_for_sure:
        said.append(
            "Left out, if there are any: wines made dry as well as sweet, where the name doesn't say which."
        )
    wines_there = wines_sql(limits, atlas, found, is_dry_for_sure=is_dry_for_sure)
    wines, counts = _nearest(con, seed, limits, wines_there, exclude_owned, limit)
    said += _counted(counts, limits, exclude_owned)
    if not wines:
        seed.remarks.append("No reference wine passes the limits, or no corpus has been fetched yet.")
    answer["recommendations"] = [_described(i, r, seed, atlas) for i, r in enumerate(wines, 1)]
    known = _known(con, seed, atlas, exclude_owned)
    if everywhere != limits:  # the wines are from near it, the kinds of wine may be from anywhere
        atlas = Atlas(con, everywhere)
    answer["kinds_of_wine"] = kinds.alike(found, seed.axes, seed.structure, everywhere, atlas, known, limit)
    return answer


# --- the limits -----------------------------------------------------------------------------------------------------


def _limits(seed: _Seed, asked: Limits) -> tuple[Limits, list[str]]:
    """What was asked for, else the seed's own, and the same in words."""
    traits, said = _kind_of_wine(seed, asked)
    traits["max_price_usd"] = seed.max_price_usd if asked.max_price_usd is None else asked.max_price_usd
    traits["not_colours"] = asked.not_colours or (() if asked.colour else seed.not_colours)
    if traits["not_colours"]:
        said.append(f"No {' or '.join(map(colour_name, traits['not_colours']))} wines.")
    traits["only"], traits["leave_out"] = asked.only or seed.only, (*asked.leave_out, *seed.leave_out)
    if traits["only"]:
        said.append(f"Kept to: {', '.join(clean(n, 60) for n in traits['only'])}.")
    if traits["leave_out"]:
        said.append(f"Left out: {', '.join(clean(n, 60) for n in traits['leave_out'])}.")
    if traits["max_price_usd"] is not None:
        said.append(
            f"At most ${traits['max_price_usd']:g}, against the price in the review brought to today's level: an estimate."
        )
    return replace(asked, **traits), said


def _kind_of_wine(seed: _Seed, asked: Limits) -> tuple[dict[str, Any], list[str]]:
    said: list[str] = []
    traits: dict[str, Any] = {}
    for trait in ("colour", "sparkling", "sweetness"):
        value, why = getattr(asked, trait), "as asked"
        if value is None:
            value, why = getattr(seed, trait), seed.why.get(trait, "")
        traits[trait] = value
        if value is not None:
            said.append(f"Only {_trait_name(trait, value)} wines, {why}.")
        elif why:
            said.append(why)
    traits["not_sweetness"] = () if asked.sweetness else seed.not_sweetness
    if traits["not_sweetness"]:
        said.append(f"Only {replace(asked, **traits).said_of_sweetness} wines, {_AS_SAID}.")
    return traits, said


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


def _seed(con: duckdb.DuckDBPyConnection, wine_id: str | None, text: str | None, asked: Limits) -> _Seed:
    if wine_id and text:
        raise ValueError("give a wine or a taste in words, not both")
    if wine_id:
        return _from_wine(con, wine_id)
    if text and text.strip():
        return _from_text(con, text, asked)
    nowhere = f"{NO_PALATE}, so there is nothing to start from: give a wine or a taste in words."
    return _Seed("nothing", "nothing yet", remarks=[nowhere])


def _from_wine(con: duckdb.DuckDBPyConnection, wine_id: str) -> _Seed:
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
        "SELECT sha256(note_text) AS sha FROM fct_tasting_notes WHERE wine_id = ? AND trim(note_text) <> ''",
        [wine_id],
    )
    texts = [n["sha"] for n in notes] + _typical_words(wine, seed)
    seed.notes = mean_vector(stored_vectors(con, texts).values())
    if likely := by_colour_and_place(con, [wine]).get(wine_id):
        seed.axes = {a: likely.axes[a] for a in AXES}
        seed.structure, seed.place = structure_vector(seed.axes), likely.place
        seed.remarks.append(f"How it tastes is not on record, so it is taken for {likely.said}.")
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
        why = f"{_NO_MODEL}. {_GET_MODEL} Until then" if texts else "There are no tasting words for it, so"
        seed.remarks.append(f"{why} only structure is compared.")
    elif notes:
        seed.remarks.append(f"Uses {len(notes)} of your own notes on it.")
    return seed


def _typical_words(wine: Mapping[str, Any], seed: _Seed) -> list[str]:
    """The text_sha of what the ontology says such a wine tastes of. Its grapes alone don't tell a colour that the tables leave open, and
    the usual ones of a place are not this wine's."""
    if not seed.colour:
        return []
    grapes = wine["grapes"] if wine["grapes_basis"] == "stated" else []
    style = typical_style(wine["appellation_id"], grapes, seed.colour, seed.sparkling)
    return [style["text_sha"]] if style and style["style_text"] else []


def _traits_of_wine(seed: _Seed, wine: Mapping[str, Any]) -> None:
    """Its colour, whether it sparkles and how sweet it is, each with where that comes from."""
    like = "like the wine you gave"
    seed.colour, seed.sparkling = wine["colour"], bool(wine["is_sparkling"])
    named = " ".join(str(wine[k] or "") for k in ("cuvee", "classification", "appellation_label"))
    sweetness = wine["sweetness"] or said_sweetness(named)
    seed.sweetness, seed.is_told_dry = sweetness or "dry", sweetness == "dry"
    seed.why = {
        "colour": like
        if seed.colour
        else "The colour of the wine you gave is not known, so wines of every colour are listed.",
        "sparkling": like,
        "sweetness": like if sweetness else "as most are: how sweet the wine you gave is, is not on record",
    }


def _from_text(con: duckdb.DuckDBPyConnection, text: str, asked: Limits) -> _Seed:
    taste, price, remarks = split_price(text)
    places = Places(con)
    liking, _ = read_liking(places, taste, colour=asked.colour)
    wishes = liking.likes.wishes
    if first := to_ask_first(wishes.unclear, asked):
        return _Seed("text", clean(text), to_ask=first)
    remarks += [u.question for u in wishes.unclear]
    axes, wanted = _axes_of(taste, wishes)
    only = tuple(n.name for n in liking.likes.named if n.place and not n.styles)
    if named := next((n for n in liking.likes.named if n.styles), None):
        seed = _like_a(con, named, places, axes, clean(text))
        seed.max_price_usd, seed.remarks = price, [*remarks, *seed.remarks]
        seed.only, seed.leave_out = only, liking.limits.leave_out
        _sweetness_as_said(seed, wishes.limits)
        return seed
    known = [a for a in AXES if axes.get(a) is not None]
    seed = _Seed("text", clean(text), {a: axes.get(a) for a in AXES}, notes=_vector(con, wanted))
    seed.max_price_usd, seed.remarks = price, remarks
    seed.only, seed.leave_out = only, liking.limits.leave_out
    if seed.notes is None:
        seed.keywords = _keywords(wanted)
        said = f": {', '.join(clean(k, 40) for k in seed.keywords)}" if seed.keywords else ""
        seed.remarks.append(
            f"{_NO_MODEL}, so your words are looked for in the reviews as they are, not by their meaning{said}. {_GET_MODEL}"
        )
    elif not any(seed.notes):
        seed.notes = None  # not one word the model knows
    if known:
        # An axis the text says nothing about has no say: _nearest leaves it out of the wines' vectors too.
        seed.structure = [(axes[a] - MIDDLE) if a in known else 0.0 for a in AXES]
    if seed.structure is None or not any(seed.structure):
        seed.structure = None
        seed.remarks.append(
            "The words say nothing about acidity, body, tannin or oak: only the wording is compared."
        )
    _traits_of_words(seed, wanted, read_wishes(words_of(taste)).limits)
    return seed


def _axes_of(text: str, wishes: Wishes) -> tuple[dict[str, float], str]:
    """How the wine that the text asks for tastes, and the text without what it refuses or leaves open. A taste that is
    refused counts the other way, wherever its "not" stands."""
    if not wishes.not_wanted:
        return ontology.text_axes(text), text
    words, no = words_of(text), wishes.not_wanted
    axes = ontology.text_axes(
        " ".join(BREAK if no.get(i, REFUSED) != REFUSED else w for i, w in enumerate(words))
    )
    for taste in wishes.tastes:
        is_low = axes.get(taste.axis, MIDDLE) < MIDDLE
        if taste.said.startswith(("not ", "no ")) and (
            axes.get(taste.axis, MIDDLE) == MIDDLE or is_low != (taste.end == "low")
        ):
            axes |= ontology.text_axes(taste.said)
    return axes, " ".join(BREAK if i in no else w for i, w in enumerate(words))


def _like_a(
    con: duckdb.DuckDBPyConnection, named: Named, places: Places, said: Mapping[str, float], text: str
) -> _Seed:
    """A place or a grape that the words name: how such wines taste, moved by what else the words say of the taste."""
    style, taken_for = _most_usual(con, named)

    def moved(axis: str) -> float | None:
        usual, wanted = style[axis], said.get(axis)
        if wanted is None or usual is None:
            return usual if wanted is None else wanted
        return max(usual, wanted) if wanted > MIDDLE else min(usual, wanted)

    like = f"like a wine from {named.name}" if named.place else f"like a {named.name}"
    grapes = [named.grape] if named.grape else []
    wine: dict[str, Any] = {"producer": None, "appellation_id": named.place}
    wine |= {"grapes": grapes, "usual_grapes": [], "grapes_basis": "stated"}
    axes = {a: moved(a) for a in AXES}
    seed = _Seed("name", text, axes, structure_vector(axes), wine=wine | {"colour": style["colour"]})
    seed.colour, seed.sparkling = style["colour"], bool(style["is_sparkling"])
    seed.why = {"colour": like, "sparkling": like, "sweetness": "as most are"}
    if sweetness := said_sweetness(named.name):
        seed.sweetness, seed.is_told_dry, seed.why["sweetness"] = sweetness, sweetness == "dry", like
    if style.get("style_text"):
        seed.notes = mean_vector(stored_vectors(con, [style["text_sha"]]).values())
    region = next(
        (places.nodes[p] for p in places.above(named.place) if places.nodes[p]["level"] == "region"), None
    )
    if region:
        seed.place = region["name"]
    seed.remarks += taken_for
    return seed


def _most_usual(con: duckdb.DuckDBPyConnection, named: Named) -> tuple[Mapping[str, Any], list[str]]:
    """How such a wine tastes. Where the words leave its colour open, it is that of most outside wines from there."""
    if len(named.styles) == 1:
        return named.styles[0], []
    order = colours_from(con, named.name)
    style = min(named.styles, key=lambda s: order.index(s["colour"]) if s["colour"] in order else len(order))
    colours = colours_named([s["colour"] for s in named.styles])
    return style, [
        f"{named.name} is made in {colours}, so this goes by the colour of most: {colour_name(style['colour'])}. Name another"
        " if you mean that."
    ]


def _vector(con: duckdb.DuckDBPyConnection, text: str) -> list[float] | None:
    """What the words mean, to compare with the vectors of the tables: the only place that needs the text model. None
    without the model, or when a build without it left nothing to compare with."""
    if not con.execute("SELECT count(*) FROM (SELECT 1 FROM mart_wine_embeddings LIMIT 1)").fetchall()[0][0]:
        return None
    try:
        return embeddings.embed([text])[0].tolist()
    except embeddings.ModelMissing:
        return None


def _keywords(text: str) -> list[str]:
    """The words that may tell a taste, without those that name none."""
    passed_over = {
        *settings.ontology("food_pairing_rules")["ignored"],
        *config()["matching"]["generic_words"],
    }
    return [w for w in dict.fromkeys(plain_words(text)) if len(w) > 2 and w not in passed_over]


def _traits_of_words(seed: _Seed, text: str, limits: Limits) -> None:
    """The colour, the bubbles and the sweetness that the words ask for or refuse. `text` has only what they ask for."""
    as_said, colours = _AS_SAID, stated_colours(text)
    if len(colours) == 1:
        seed.colour, seed.why["colour"] = colours[0], as_said
    elif colours and not limits.not_colours:
        seed.why["colour"] = f"The words name {colours_named(colours)}, so wines of every colour are listed."
    if len(colours) != 1:
        seed.not_colours = limits.not_colours
    if limits.sparkling is not None:
        seed.sparkling = limits.sparkling
    seed.why["sparkling"] = as_said if limits.sparkling is not None else "as your words ask for no other"
    seed.why["sweetness"] = "as your words ask for no other"
    _sweetness_as_said(seed, limits)
    said = said_sweetness(text)
    if limits.sweetness or limits.not_sweetness or said is None:
        return
    if said == "dry":
        seed.is_told_dry, seed.why["sweetness"] = True, as_said
    else:  # a Port, an Auslese: a wine that is sweet, named for its taste
        seed.sweetness = None
        seed.why["sweetness"] = "Dry and sweet wines are listed: give sweetness to keep to one of them."


def _sweetness_as_said(seed: _Seed, limits: Limits) -> None:
    if limits.sweetness:
        seed.sweetness, seed.is_told_dry, seed.why["sweetness"] = (
            limits.sweetness,
            limits.sweetness == "dry",
            _AS_SAID,
        )
    elif limits.not_sweetness:
        seed.sweetness, seed.not_sweetness = None, limits.not_sweetness
        seed.why["sweetness"] = ""


# --- the search -----------------------------------------------------------------------------------------------------


def _nearest(
    con: duckdb.DuckDBPyConnection,
    seed: _Seed,
    limits: Limits,
    wines_there: tuple[str, dict[str, Any]],
    exclude_owned: bool,
    limit: int,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The best of `wines_there` (reference.wines_sql), and how many were left out as known to the owner or for want of a
    price."""
    caps, typical = config()["diversity"], float(config()["typical_words"])
    score, needed = _score(seed)
    affordable = "true" if limits.max_price_usd is None else "coalesce(price_today <= $max_price, false)"
    wines, params = wines_there
    sql = f"""
WITH {wines},
compared AS (
    SELECT
        w.*,
        list_contains($owned::VARCHAR[], concat_ws('{_SEPARATOR}', w.producer, w.colour, w.grape_id)) AS is_owned,
        {_structure(seed)} AS structure_similarity,
        {_wording(seed)} AS review_similarity
    FROM wines AS w
    LEFT JOIN mart_wine_embeddings AS e ON e.text_sha = w.text_sha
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
    SELECT *, list_sort(list_distinct(list(vintage) OVER (PARTITION BY wine))) AS vintages_seen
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
    params |= {"notes": seed.notes, "keywords": seed.keywords, "structure": seed.structure, "limit": limit}
    params["owned"] = _owned(con, seed) if exclude_owned else []
    if limits.max_price_usd is not None:
        params["max_price"] = limits.max_price_usd
    best = rows(con, sql, {k: v for k, v in params.items() if f"${k}" in sql})
    counts = {k: best[0][k] for k in ("owned", "makers", "unpriced")}
    return [w for w in best if w["reference_id"] is not None], counts


def _score(seed: _Seed) -> tuple[str, str]:
    """The score of a wine, and what it takes to have one."""
    if seed.notes is None and not seed.keywords:
        return "structure_similarity", "structure_similarity IS NOT NULL"
    if seed.structure is None:
        return "note_similarity", "note_similarity IS NOT NULL"
    weights = config()["weights"]
    share = weights["structure"] / (weights["structure"] + weights["notes"])
    return (
        f"{share} * structure_similarity + {1 - share} * coalesce(note_similarity, structure_similarity)",
        "structure_similarity IS NOT NULL",
    )


def _wording(seed: _Seed) -> str:
    """How close a review is in its words; without the text model, the share of the keywords that is in it."""
    if not seed.keywords:
        return _cosine("e.embedding", "$notes", NOTE_TYPE)
    found = f"list_filter($keywords::VARCHAR[], lambda k: contains({_plain('w.note_text')}, k))"
    return f"CASE WHEN w.note_text <> '' THEN len({found}) / len($keywords::VARCHAR[]) END"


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
        mine += rows(con, "SELECT appellation_id, grapes, usual_grapes FROM dim_wines")
    places = {p for wine in mine for p in atlas.path(wine["appellation_id"])}
    return places | {grapes[0] for wine in mine if len(grapes := likely_grapes(wine)) == 1}


def _owned(con: duckdb.DuckDBPyConnection, seed: _Seed) -> list[str]:
    """The producer, colour and grape of every reference wine that was theirs once, or is the seed itself. What is on order
    is theirs too, unless it was cancelled or came broken. One they only had elsewhere is no bottle they have had enough of."""
    mine = rows(
        con,
        "SELECT producer, colour, grapes, usual_grapes FROM mart_cellar_current"
        " UNION SELECT producer, colour, grapes, usual_grapes FROM dim_wines"
        " WHERE wine_id IN (SELECT wine_id FROM fct_cellar_inventory WHERE bottle_id NOT IN"
        " (SELECT bottle_id FROM fct_cellar_inventory WHERE is_current AND status IN ('cancelled', 'arrived_broken')))"
        " OR wine_id IN (SELECT wine_id FROM fct_tasting_notes WHERE own_bottle)",
    )
    if seed.wine:
        mine.append(dict(seed.wine))
    theirs = rows(
        con, "SELECT DISTINCT producer, colour, grape_id FROM dim_reference_wines WHERE producer IS NOT NULL"
    )
    by_producer: dict[str, list[dict[str, Any]]] = {}
    for t in theirs:
        by_producer.setdefault(t["producer"], []).append(t)
    makers = known_producers({w["producer"] for w in mine if w["producer"]}, by_producer)
    return sorted(
        {
            _SEPARATOR.join(v for v in (producer, t["colour"], t["grape_id"]) if v)
            for wine in mine
            for producer in makers.get(wine["producer"], [])
            for t in by_producer[producer]
            if _is_known(wine, t)
        }
    )


def _is_known(wine: Mapping[str, Any], theirs: Mapping[str, Any]) -> bool:
    """Whether the owner has had this grape of the producer. A corpus names a blend as a blend, not by its grapes; of a
    wine whose grape nobody can tell, and of a colour that isn't known, it may be the same."""
    same_colour = None in (theirs["colour"], wine["colour"]) or theirs["colour"] == wine["colour"]
    grapes = likely_grapes(wine)
    return theirs["grape_id"] in grapes or (len(grapes) != 1 and same_colour)


# --- the explanation ------------------------------------------------------------------------------------------------


def _price_note(wine: Mapping[str, Any]) -> str | None:
    if wine["price_usd"] is None:
        return None
    age = config()["prices"][wine["corpus"]]["age"]
    return f"{age[0].upper()}{age[1:]}, not today's: about ${wine['price_today']:.0f} at today's price level, an estimate."


def _in_common(wine: Mapping[str, Any], seed: _Seed, atlas: Atlas) -> list[str]:
    """The place and the grape, when they are those of the wine it is like."""
    if seed.wine is None:
        return []
    grapes = seed.wine["grapes"] if seed.wine["grapes_basis"] == "stated" else []
    place, own = atlas.appellation(wine["place"]), atlas.appellation(seed.wine["appellation_id"])
    same = {
        "the same grape": grapes == [wine["grape_id"]],
        "the same place": own is not None and place == own,
    }
    return [what for what, holds in same.items() if holds]


def _described(rank: int, wine: Mapping[str, Any], seed: _Seed, atlas: Atlas) -> dict[str, Any]:
    alike, differs = explain(seed.axes, wine, wine["colour"])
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
        "vintages_seen": [v for v in wine["vintages_seen"] if v is not None],
        "price_usd": wine["price_usd"],
        "price_note": _price_note(wine),
        "has_a_review": wine["review_similarity"] is not None,
        "structure_basis": wine["structure_basis"],
        "alike": _in_common(wine, seed, atlas) + alike,
        "differs": differs,
        "reference_id": wine["reference_id"],
    }
