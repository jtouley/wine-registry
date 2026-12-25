"""Kinds of wine that can be bought: a place, a colour and a grape, as the outside wines have them."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from statistics import median
from typing import Any

import duckdb

from .. import ontology
from ..queries import rows
from . import AXES, clean, config, plain_words
from .colour import colour_name
from .liking import Places, Wine
from .reference import Atlas, styles, wines_sql
from .wishes import Limits, plain

_SWEET = {"sweet": "sweet", "off_dry": "off-dry"}


@dataclass(frozen=True)
class Price:
    """What bottles of a kind cost by the reviews, at today's level."""

    usd: float  # the median, of those within the highest price if there is one
    count: int
    affordable: float  # share of them within the highest price
    corpora: Sequence[str]


@dataclass(frozen=True)
class Kind:
    place: str
    path: Sequence[str]  # the place and those above it
    colour: str
    is_sparkling: bool
    sweetness: str
    grape: str | None
    axes: Mapping[str, float | None]
    is_an_appellation: bool = True  # or a part of one; else a region, whose wines are of many kinds
    makers: Sequence[
        str
    ] = ()  # those whose wines the reviews call what was asked for, then those most often reviewed
    made_by: int = 0
    is_well_known: bool = False  # enough reviews and makers to be suggested by itself
    price: Price | None = None
    called_so: Mapping[str, float] = field(default_factory=dict)  # share of the reviews that use a word

    @property
    def look(self) -> tuple[object, ...]:
        return self.colour, self.is_sparkling, self.sweetness, self.grape

    @property
    def called(self) -> str:
        """The place, the colour and the grape."""
        fizz = "sparkling " if self.is_sparkling else ""
        look = " ".join(filter(None, (_SWEET.get(self.sweetness), f"{fizz}{colour_name(self.colour)}")))
        says_nothing = config()["case"]["unnamed_grapes"]  # "White Blend"
        grape = ontology.name("grape", self.grape) if self.grape and self.grape not in says_nothing else None
        place = ontology.name("place", self.place)
        return ", ".join(filter(None, (place, look, None if grape and grape in place else grape)))

    def as_wine(self) -> Wine:
        return Wine(
            None,
            None,
            self.path,
            [self.grape] if self.grape else [],
            self.colour,
            self.is_sparkling,
            self.axes,
        )


# --- the kinds ------------------------------------------------------------------------------------------------------


def kinds(
    con: duckdb.DuckDBPyConnection,
    places: Places,
    *,
    leave_out: Sequence[str] = (),
    named: Collection[str] = (),
    described_as: Iterable[str] = (),
    told_by: Sequence[str] = (),
    max_price: float | None = None,
) -> list[Kind]:
    """Every kind that enough makers make, and all of the `named` places. A single vineyard counts as the place it is in.
    Of each kind the makers come first whose wines the reviews call one of `described_as`, and Kind.called_so has how many
    of its reviews use each word of `told_by`."""
    limits = Limits(leave_out=tuple(leave_out))
    atlas = Atlas(con, limits)
    wines, params = wines_sql(limits, atlas, styles(con, atlas.nodes, None))
    kind = "place, colour, is_sparkling, sweetness, grape_id"
    within = "true" if max_price is None else "price_today <= $most"
    sql = f"""
WITH {wines},
placed AS (
    SELECT
        w.* REPLACE (
            CASE WHEN n.level = 'climat' THEN n.parent_id ELSE w.place END AS place,
            coalesce(w.sweetness, 'dry') AS sweetness
        )
    FROM wines AS w
    INNER JOIN dim_appellations AS n ON n.appellation_id = w.place
    WHERE w.grape_id IS NOT NULL AND w.colour IS NOT NULL AND w.producer IS NOT NULL
),
made AS (
    SELECT {kind}, producer, count(*) AS wines,
        count(*) FILTER (WHERE $says <> '' AND regexp_matches(lower(note_text), $says)) AS called_so
    FROM placed WHERE {within} GROUP BY ALL
),
known_for AS (
    SELECT {kind}, list(producer ORDER BY called_so DESC, wines DESC, producer)[1:$makers] AS makers FROM made GROUP BY ALL
),
counted AS (
    SELECT
        {kind}, {", ".join(f"avg({a}) AS {a}" for a in AXES)}, count(*) AS wines, count(DISTINCT producer) AS made_by,
        [{", ".join(f"avg(CAST(regexp_matches(lower(note_text), $word{i}) AS INTEGER))" for i in range(len(told_by)))}]
            AS called_so,
        list(price_today) FILTER (WHERE price_today IS NOT NULL) AS prices,
        list_sort(list(DISTINCT corpus) FILTER (WHERE price_today IS NOT NULL)) AS corpora
    FROM placed
    GROUP BY ALL
)
SELECT c.*, k.makers FROM counted AS c LEFT JOIN known_for AS k USING ({kind})
ORDER BY c.wines DESC, {kind}
"""
    params |= {"makers": config()["case"]["makers"], "says": _any_of(described_as)}
    params |= {f"word{i}": _any_of([word]) for i, word in enumerate(told_by)}
    found = rows(con, sql, params | ({} if max_price is None else {"most": max_price}))
    listed = (
        replace(_kind(row, places, max_price), called_so=dict(zip(told_by, row["called_so"], strict=True)))
        for row in found
    )
    kept = [k for k in listed if k.is_well_known or k.place in named]
    # "Bourgogne, Aligoté" and "Bourgogne Aligoté" are one: the one that is reviewed most stands for both.
    return list({frozenset(plain_words(k.called)): k for k in reversed(kept)}.values())[::-1]


def _any_of(words: Iterable[str]) -> str:
    found = sorted(set(map(plain, words)))
    return rf"\b({'|'.join(found)})\b" if found else ""


def _kind(row: Mapping[str, Any], places: Places, most: float | None) -> Kind:
    rule = config()["case"]
    return Kind(
        place=row["place"],
        path=places.above(row["place"]),
        colour=row["colour"],
        is_sparkling=row["is_sparkling"],
        sweetness=row["sweetness"],
        grape=row["grape_id"],
        axes={a: row[a] for a in AXES},
        is_an_appellation=is_an_appellation(places, row["place"]),
        makers=[clean(m, 60) for m in row["makers"] or ()],
        made_by=row["made_by"],
        is_well_known=row["wines"] >= rule["min_wines"] and row["made_by"] >= rule["min_makers"],
        price=_price(row, most),
    )


def _price(row: Mapping[str, Any], most: float | None) -> Price | None:
    """A wider place says nothing of it: the famous names set the price there."""
    prices = row["prices"] or []
    if len(prices) < config()["case"]["min_prices"]:
        return None
    within = prices if most is None else [p for p in prices if p <= most]
    return Price(median(within or prices), len(prices), len(within) / len(prices), row["corpora"])


# --- the makers -----------------------------------------------------------------------------------------------------


def makers_from(
    con: duckdb.DuckDBPyConnection, places: Places, words: Collection[str]
) -> list[tuple[str, str, str | None]]:
    """The makers of whose name one of the words is a part, each with a place and a colour of a wine of theirs."""
    if not words:
        return []
    sql = f"""
SELECT DISTINCT producer, colour, coalesce(country, '') AS country, coalesce(region, '') AS region,
    coalesce(appellation_label, '') AS label
FROM dim_reference_wines
WHERE regexp_matches(lower(strip_accents(producer)), '\\b({"|".join(sorted(words))})\\b')
ORDER BY ALL
"""
    found = rows(con, sql)
    placed = {
        (r["country"], r["region"], r["label"]): r["place"]
        for r in (Atlas(con, Limits()).labels if found else ())
    }
    return [
        (r["producer"], place, r["colour"])
        for r in found
        if (place := placed.get((r["country"], r["region"], r["label"])))
    ]


# --- places ---------------------------------------------------------------------------------------------------------


def whole(places: Places, place: str) -> str:
    """The place, or for a single vineyard the one it is in."""
    node = places.nodes[place]
    return str(node["parent_id"]) if node["level"] == "climat" else place


def is_an_appellation(places: Places, place: str) -> bool:
    return places.nodes[place]["level"] in ("appellation", "cru_tier", "climat")
