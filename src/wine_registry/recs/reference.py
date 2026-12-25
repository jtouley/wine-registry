"""What the table of outside wines doesn't say outright: the place in the ontology, still or sparkling, dry or sweet, and
what the place changes in the structure and the words of the grape. Worked out from names, reviews and the ontology.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

import duckdb

from .. import contracts, ontology, settings
from ..queries import rows
from . import AXES, Embed, config, cosine, price_today_sql

_PLACE = (
    "country VARCHAR, region VARCHAR, label VARCHAR, place VARCHAR, is_sparkling BOOLEAN, is_allowed BOOLEAN"
)
_AXES = ", ".join(f"{a} DOUBLE" for a in AXES)
_STYLE = f"scope VARCHAR, id VARCHAR, colour VARCHAR, is_sparkling BOOLEAN, {_AXES}, likeness DOUBLE"


@dataclass(frozen=True)
class Limits:
    """What a wine must be to be recommended. None or empty: it may be anything."""

    colour: str | None = None
    sparkling: bool | None = None
    sweetness: str | None = None
    only: tuple[str, ...] = ()  # names of countries, regions, appellations and grapes
    leave_out: tuple[str, ...] = ()
    max_price_usd: float | None = None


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


def said_sweetness(name: str) -> str | None:
    """dry, off_dry or sweet; None when no word of the name tells."""
    plain = ontology.normalise(name)
    groups = _words()["sweetness"]
    return next((g["is"] for g in groups if re.search(_any_of(g["words"]), plain)), None)


def allows_sweetness(wanted: str | None, found: str | None) -> bool:
    """A wine that doesn't say how sweet it is passes for dry."""
    return wanted is None or (found or "dry") == wanted


# --- places ---------------------------------------------------------------------------------------------------------


@cache
def _country(name: str) -> str:
    """A country in the one name that countries are compared in."""
    plain = ontology.normalise(name)
    for usual, others in _words()["countries"].items():
        if plain in map(ontology.normalise, others):
            return ontology.normalise(usual)
    return plain


@cache
def _place(country: str, region: str, label: str) -> tuple[str | None, str]:
    """The place of an outside wine in the ontology, and all its names as they are compared."""
    names = " | ".join((_country(country), ontology.normalise(region), ontology.normalise(label)))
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
        self._only = [self._find(n) for n in limits.only]
        self._leave_out = [self._find(n) for n in limits.leave_out]
        self.labels = [self._label(r) for r in rows(con, _LABELS)]

    def _find(self, name: str) -> _Named:
        words = _country(name)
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

    def _label(self, row: Mapping[str, Any]) -> dict[str, Any]:
        place, names = _place(row["country"], row["region"], row["label"])
        return {**row, "place": place, "names": names, "is_allowed": self.allows(place, names)}

    def allows(self, place: str | None, names: str) -> bool:
        wanted = [n for n in self._only if not n.grape]
        return (not wanted or any(n.is_of(place, names) for n in wanted)) and not any(
            n.is_of(place, names) for n in self._leave_out
        )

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


_LABELS = """
SELECT DISTINCT coalesce(country, '') AS country, coalesce(region, '') AS region, coalesce(appellation_label, '') AS label
FROM dim_reference_wines ORDER BY ALL
"""


# --- styles ---------------------------------------------------------------------------------------------------------


def styles(
    nodes: Iterable[Mapping[str, Any]], notes: Sequence[float] | None, embed: Embed
) -> list[dict[str, Any]]:
    """Every style of these places (rows of dim_appellations) and of any grape, with how close its words are to `notes`."""
    found = _styles(tuple((n["appellation_id"], n["name"]) for n in nodes))
    texts = {s["style_text"] for s in found if s["style_text"]} if notes is not None else ()
    likeness = {text: cosine(embed(text), notes) for text in texts}
    return [{**s, "likeness": likeness.get(s["style_text"])} for s in found]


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


def wines_sql(limits: Limits, atlas: Atlas, found: Sequence[Mapping[str, Any]]) -> tuple[str, dict[str, Any]]:
    """The table expression `wines`, with its parameters: the outside wines within the limits but for the price.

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
    WHERE p.is_allowed {_of_colour(limits.colour)} {_of_grape(*atlas.grapes)}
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
    WHERE NOT regexp_matches(name, '{_any_of(config()["not_sold"])}')
),
wines AS (
    SELECT
        t.* REPLACE (CASE WHEN a.id IS NULL THEN t.structure_basis ELSE 'appellation' END AS structure_basis, {axes}),
        coalesce(a.likeness, CASE WHEN g.is_sparkling = t.is_sparkling THEN g.likeness END) AS typical
    FROM told AS t
    LEFT JOIN styles AS a
        ON a.scope = 'appellation' AND a.id = t.place AND a.colour = t.colour AND a.is_sparkling = t.is_sparkling
    LEFT JOIN styles AS g ON g.scope = 'grape' AND g.id = t.grape_id AND g.colour = t.colour
    WHERE {_of_kind(limits)}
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


def _of_colour(colour: str | None) -> str:
    return f"AND r.colour = {contracts.literal(colour)}" if colour else ""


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
    return " AND ".join(wanted) or "true"
