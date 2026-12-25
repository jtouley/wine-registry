"""What the table of outside wines doesn't say outright: the place in the ontology, still or sparkling, dry or sweet, and
what the place changes in the structure and the words of the grape. Worked out from names, reviews and the ontology.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

import duckdb

from .. import contracts, ontology, settings
from ..queries import rows
from . import AXES, config, cosine, plain_words, price_today_sql, stored_vectors
from .wishes import Limits

_PLACE = (
    "country VARCHAR, region VARCHAR, label VARCHAR, place VARCHAR, is_sparkling BOOLEAN, is_allowed BOOLEAN"
)
_AXES = ", ".join(f"{a} DOUBLE" for a in AXES)
_STYLE = f"scope VARCHAR, id VARCHAR, colour VARCHAR, is_sparkling BOOLEAN, {_AXES}, likeness DOUBLE"


# --- what a name tells ----------------------------------------------------------------------------------------------


def _words() -> dict[str, Any]:
    return settings.ontology("reference_words")


def _any_of(words: Iterable[str]) -> str:
    return rf"\b(?:{'|'.join(words)})\b"


@cache
def _sparkling() -> str:
    return _any_of(ontology.normalise(w) for w in settings.ontology("name_normalisation")["sparkling_words"])


def says_sparkling(name: str) -> bool:
    return re.search(_sparkling(), ontology.normalise(name)) is not None


def without_sparkling_words(name: str) -> str:
    """The name as `ontology.normalise` writes it, without the words that say it sparkles."""
    return re.sub(_sparkling(), " ", ontology.normalise(name))


def says_unoaked(name: str) -> bool:
    """By the rule of dbt's int_wine_enriched: "Unoaked Chardonnay" has not the oak of its grape."""
    words = settings.ontology("name_normalisation")["unoaked_words"]
    return re.search(_any_of(map(ontology.normalise, words)), ontology.normalise(name)) is not None


def said_sweetness(name: str) -> str | None:
    """dry, off_dry or sweet; None when no word of the name tells."""
    plain = re.sub(_any_of(_words()["not_these"]), "", ontology.normalise(name))
    groups = _words()["sweetness"]
    return next((g["is"] for g in groups if re.search(_any_of(g["words"]), plain)), None)


def may_be_sweet(name: str) -> bool:
    """Whether wines of this name are sold dry as well as sweet."""
    return re.search(_any_of(_words()["dry_or_sweet"]), ontology.normalise(name)) is not None


def allows_sweetness(limits: Limits, found: str | None) -> bool:
    """A wine that doesn't say how sweet it is passes for dry."""
    sweetness = found or "dry"
    return limits.sweetness in (None, sweetness) and sweetness not in limits.not_sweetness


# --- places ---------------------------------------------------------------------------------------------------------


@cache
def country_name(name: str) -> str:
    """A country in the one name that countries are compared in."""
    plain = ontology.normalise(name)
    for usual, others in _words()["countries"].items():
        if plain in map(ontology.normalise, others):
            return ontology.normalise(usual)
    return plain


@cache
def _place(country: str, region: str, label: str) -> tuple[str | None, str]:
    """The place of an outside wine in the ontology, and all its names as they are compared."""
    names = " | ".join((country_name(country), ontology.normalise(region), ontology.normalise(label)))
    return ontology.resolve(label) or ontology.resolve(region), names


@dataclass(frozen=True)
class _Named:
    """A name someone gave: a grape, or a place with all that lies in it."""

    words: str
    grape: str | None
    places: frozenset[str]

    def is_of(self, place: str | None, names: str) -> bool:
        return place in self.places or f" {self.words} " in f" {names} "


class Atlas:
    """The places of the ontology and of the outside wines, and what the limits' names mean among them."""

    def __init__(self, con: duckdb.DuckDBPyConnection, limits: Limits) -> None:
        self.nodes = rows(con, "SELECT * FROM dim_appellations ORDER BY appellation_id")
        self._parents = {n["appellation_id"]: n["parent_id"] for n in self.nodes}
        self._levels = {n["appellation_id"]: n["level"] for n in self.nodes}
        self._only = [self._find(n) for n in limits.only]
        self._leave_out = [self._find(n) for n in limits.leave_out]
        self.labels = [self._label(r) for r in rows(con, _LABELS)]

    def _find(self, name: str) -> _Named:
        words = country_name(name)
        found = {
            n["appellation_id"]
            for n in self.nodes
            if words in map(ontology.normalise, (n["name"], *n["aliases"]))
        } | ({ontology.resolve(name)} & self._parents.keys())
        inside = frozenset(i for i in self._parents if not found.isdisjoint(self.path(i)))
        return _Named(words, None if found else ontology.grape_id(name), inside)

    def path(self, place: str | None) -> list[str]:
        path: list[str] = []
        while place and place not in path:
            path.append(place)
            place = self._parents.get(place)
        return path

    def appellation(self, place: str | None) -> str | None:
        """The appellation a place is or lies in; the place itself when it is wider than one."""
        return next((p for p in self.path(place) if self._levels.get(p) == "appellation"), place)

    def _label(self, row: Mapping[str, Any]) -> dict[str, Any]:
        place, names = _place(row["country"], row["region"], row["label"])
        return {**row, "place": place, "names": names, "is_allowed": self.allows(place, names)}

    def allows(self, place: str | None, names: str) -> bool:
        wanted = [n for n in self._only if not n.grape]
        return (not wanted or any(n.is_of(place, names) for n in wanted)) and not any(
            n.is_of(place, names) for n in self._leave_out
        )

    def leaves_out(self, name: str) -> bool:
        """Whether all of the place by this name is among what is left out."""
        places = self._find(name).places
        return any(n.places and places <= n.places for n in self._leave_out)

    @property
    def grapes(self) -> tuple[list[str], list[str]]:
        """The only ones to give, and those to leave out."""
        return [n.grape for n in self._only if n.grape], [n.grape for n in self._leave_out if n.grape]

    @property
    def unknown(self) -> list[str]:
        """The names that are no grape, no place of the ontology and no place of an outside wine."""
        return [
            n.words
            for n in (*self._only, *self._leave_out)
            if not (n.grape or n.places or any(n.is_of(None, row["names"]) for row in self.labels))
        ]


def colours_from(con: duckdb.DuckDBPyConnection, place: str) -> list[str]:
    """The colours of the outside wines from a place, the most frequent first."""
    allowed = {
        (row["country"], row["region"], row["label"])
        for row in Atlas(con, Limits(only=(place,))).labels
        if row["is_allowed"]
    }
    wines: Counter[str] = Counter()
    for row in rows(con, _COLOURS):
        if (row["country"], row["region"], row["label"]) in allowed:
            wines[row["colour"]] += row["wines"]
    return [colour for colour, _ in wines.most_common()]


_COLOURS = """
SELECT coalesce(country, '') AS country, coalesce(region, '') AS region, coalesce(appellation_label, '') AS label, colour,
    count(*) AS wines
FROM dim_reference_wines WHERE colour IS NOT NULL GROUP BY ALL ORDER BY ALL
"""
_LABELS = """
SELECT DISTINCT coalesce(country, '') AS country, coalesce(region, '') AS region, coalesce(appellation_label, '') AS label
FROM dim_reference_wines ORDER BY ALL
"""


# --- styles ---------------------------------------------------------------------------------------------------------


def styles(
    con: duckdb.DuckDBPyConnection,
    nodes: Iterable[Mapping[str, Any]],
    notes: Sequence[float] | None,
    keywords: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Every style of these places (rows of dim_appellations) and of any grape, with how close its words are to `notes`;
    or, where there are only `keywords`, the share of them that is among its words."""
    found = _styles(tuple((n["appellation_id"], n["name"]) for n in nodes))
    texts = {s["text_sha"]: s["style_text"] for s in found if s["style_text"]}
    likeness: dict[str, float | None] = {}
    if keywords:
        likeness = {sha: _share(keywords, text) for sha, text in texts.items()}
    elif notes is not None:
        likeness = {sha: cosine(v, notes) for sha, v in stored_vectors(con, texts).items()}
    return [{**s, "likeness": likeness.get(s["text_sha"])} for s in found]


def _share(keywords: Sequence[str], text: str) -> float:
    plain = " ".join(plain_words(text))
    return sum(k in plain for k in keywords) / len(keywords)


@cache
def _styles(places: tuple[tuple[str, str], ...]) -> list[dict[str, Any]]:
    grapes = [("grape", g["id"], g["name"]) for g in settings.ontology("grapes")["grapes"]]
    found = []
    for scope, key, name in (*(("appellation", *p) for p in places), *grapes):
        for colour in contracts.enum("dim_wines", "colour"):
            place, of = (key, []) if scope == "appellation" else (None, [key])
            if style := ontology.style(place, of, colour):
                found.append({**style, "id": key, "name": name})
    return found


def _only_sparkling(found: Iterable[Mapping[str, Any]], scope: str) -> set[str]:
    kinds: dict[str, set[bool]] = {}
    for style in found:
        if style["scope"] == scope:
            kinds.setdefault(style["id"], set()).add(style["is_sparkling"])
    return {key for key, sparkling in kinds.items() if sparkling == {True}}


# --- the wines ------------------------------------------------------------------------------------------------------


def wines_sql(
    limits: Limits, atlas: Atlas, found: Sequence[Mapping[str, Any]], *, is_dry_for_sure: bool = False
) -> tuple[str, dict[str, Any]]:
    """The table expression `wines`, with its parameters: the outside wines within the limits but for the price. With
    `is_dry_for_sure`, not the ones made dry as well as sweet that don't say which.

    To dim_reference_wines it adds place, is_sparkling, sweetness (null: nothing says), price_today and `typical`, the
    likeness of the words typical of its place and grape. The structure is that of the grape moved by the review, as in
    the table, and by what the place's own style changes.
    """
    words, fizz = _words(), _only_sparkling(found, "appellation")
    grapes = [contracts.literal(g) for g in sorted(_only_sparkling(found, "grape"))]
    sweetness = " ".join(
        f"WHEN regexp_matches(name, '{_any_of(g['words'])}') THEN '{g['is']}'" for g in words["sweetness"]
    )
    axes = ", ".join(
        "CASE WHEN a.id IS NOT NULL OR g.id IS NULL OR g.is_sparkling = t.is_sparkling THEN"
        f" least(greatest(coalesce(t.{x} + CASE t.structure_basis WHEN 'source' THEN 0 ELSE coalesce(a.{x} - g.{x}, 0) END,"
        f" a.{x}), 0), 5) END AS {x}"
        for x in AXES
    )
    sql = f"""
places AS (SELECT unnest($places::STRUCT({_PLACE})[], max_depth := 2)),
styles AS (SELECT unnest($styles::STRUCT({_STYLE})[], max_depth := 2)),
named AS (
    SELECT
        r.*, p.place, p.is_sparkling AS from_sparkling_place, {price_today_sql()} AS price_today,
        regexp_replace({_plain("concat_ws(' ', " + _UNNAMED + ", appellation_label, variety)")}, '{_any_of(words["not_these"])}', '', 'g')
            AS name
    FROM dim_reference_wines AS r
    INNER JOIN places AS p
        ON p.country = coalesce(r.country, '') AND p.region = coalesce(r.region, '') AND p.label = coalesce(appellation_label, '')
    WHERE p.is_allowed {_of_colour(limits)} {_of_grape(*atlas.grapes)}
),
told AS (
    SELECT
        *,
        from_sparkling_place
        OR regexp_matches(name, '{_sparkling()}')
        OR coalesce(regexp_matches(note_text, '{_in_a_review(words["sparkling_in_a_review"])}'), false)
        OR coalesce(grape_id IN ({", ".join(grapes) or "NULL"}), false) AS is_sparkling,
        CASE {sweetness} WHEN regexp_matches(note_text, '{_in_a_review(words["off_dry_in_a_review"])}') THEN 'off_dry' END AS sweetness
    FROM named
    WHERE NOT regexp_matches(name, '{_any_of(config()["not_sold"])}') {_not_at_odds(limits)}
),
wines AS (
    SELECT
        t.* REPLACE (CASE WHEN a.id IS NULL THEN t.structure_basis ELSE 'appellation' END AS structure_basis, {axes}),
        coalesce(a.likeness, CASE WHEN g.is_sparkling = t.is_sparkling THEN g.likeness END) AS typical
    FROM told AS t
    LEFT JOIN styles AS a
        ON a.scope = 'appellation' AND a.id = t.place AND a.colour = t.colour AND a.is_sparkling = t.is_sparkling
    LEFT JOIN styles AS g ON g.scope = 'grape' AND g.id = t.grape_id AND g.colour = t.colour
    WHERE {_of_kind(limits)}{_dry_for_sure() if is_dry_for_sure else ""}
)"""
    places = [{**row, "is_sparkling": row["place"] in fizz} for row in atlas.labels]
    return sql, {"places": _rows(places, _PLACE), "styles": _rows(found, _STYLE)}


# A maker's name may hold any word: Rosato, Port.
_UNNAMED = "CASE WHEN starts_with(lower(title), lower(producer)) THEN substr(title, length(producer) + 1) ELSE title END"


def _plain(text: str) -> str:
    return f"regexp_replace(lower(strip_accents({text})), '[^a-z0-9]+', ' ', 'g')"


def _in_a_review(words: Iterable[str]) -> str:
    return f"(?i){_any_of(words)}".replace(" ", "[ -]")


def _rows(found: Iterable[Mapping[str, Any]], columns: str) -> list[dict[str, Any]]:
    names = [c.split()[0] for c in columns.split(", ")]
    return [{name: row[name] for name in names} for row in found]


def _of_colour(limits: Limits) -> str:
    refused = "".join(
        f" AND r.colour <> {contracts.literal(c)}" for c in limits.not_colours
    )  # nor one not known
    return (f"AND r.colour = {contracts.literal(limits.colour)}" if limits.colour else "") + refused


def _not_at_odds(limits: Limits) -> str:
    """Without the wines whose name says the other colour than the table, when one is asked for."""
    words = settings.ontology("colour_words")["at_odds"]
    if limits.colour not in words:
        return ""
    own, other = words[limits.colour], [w for c, ws in words.items() if c != limits.colour for w in ws]
    place = _plain("coalesce(appellation_label, '')")  # it may be a Red Mountain
    title = f"replace({_plain(_UNNAMED)}, trim({place}), '')"
    return (
        f"AND (regexp_matches({title}, '{_any_of(own)}') OR NOT regexp_matches({title}, '{_any_of(other)}'))"
    )


def _dry_for_sure() -> str:
    return (
        f" AND (t.sweetness IS NOT NULL OR NOT regexp_matches(t.name, '{_any_of(_words()['dry_or_sweet'])}'))"
    )


def _of_grape(only: Sequence[str], leave_out: Sequence[str]) -> str:
    wanted = f"AND r.grape_id IN ({', '.join(map(contracts.literal, only))})" if only else ""
    others = f"AND coalesce(r.grape_id NOT IN ({', '.join(map(contracts.literal, leave_out))}), true)"
    return f"{wanted} {others}" if leave_out else wanted


def _of_kind(limits: Limits) -> str:
    wanted = []
    if limits.sparkling is not None:
        wanted.append(f"t.is_sparkling = {contracts.literal(limits.sparkling)}")
    if limits.sweetness:
        wanted.append(f"coalesce(t.sweetness, 'dry') = {contracts.literal(limits.sweetness)}")
    for sweetness in limits.not_sweetness:
        wanted.append(f"coalesce(t.sweetness, 'dry') <> {contracts.literal(sweetness)}")
    return " AND ".join(wanted) or "true"
