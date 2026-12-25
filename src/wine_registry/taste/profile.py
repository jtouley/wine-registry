"""What the person said, added up, for whoever compares wines: does this one go with it, and which words speak for that.

It tells what they said and what follows from it, never how much they will like a bottle: tried on people who had rated
wines, it was little better than chance at that (docs/ARCHITECTURE.md).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import duckdb

from .. import contracts, ontology, queries, settings
from . import phrases

# What a part of a wine is looked up by, in the wine and in `mart_taste_leanings`.
_BY = {"wine": "wine_id", "winery": "producer", "place": "appellation_id", "grape": "grape_id"}
_CHOSEN = """
    SELECT 'origin:' || wine_id AS aspect_id, 'whole' AS aspect_kind, 'chosen' AS feeling, 1 AS direction, NULL AS than,
        any_value(display_name) AS subject, arg_max(words, recorded_at) AS quote, [wine_id] AS wine_ids, [] AS wineries
    FROM fct_bottle_origins WHERE came_by IN ('chosen', 'bought_again') GROUP BY wine_id
"""


@dataclass(frozen=True)
class Fit:
    score: float  # above 0 it goes with what they said, below 0 against it; it compares wines and means nothing else
    known: float  # 0 to 1, how much there is to go by
    why: tuple[str, ...]  # what they said that speaks for it or against it, the strongest first


@dataclass(frozen=True)
class _Part:
    """What one thing about a wine adds to its score."""

    about: str
    adds: float
    known: float
    leaning: Mapping[str, Any]
    side: int = 1  # of an axis: -1 when the wine has less of it than most

    @property
    def aspect_id(self) -> str | None:
        """The strongest remark behind it."""
        with_it = self.leaning["speaks_for" if self.adds * self.side > 0 else "speaks_against"]
        return with_it[0] if with_it else None


@dataclass(frozen=True)
class Taste:
    """The profile, read once: nothing here goes back to the database."""

    palates: Mapping[str, Mapping[str, Any]]  # by kind of wine
    leanings: Mapping[tuple[str, str, str | None], Mapping[str, Any]]  # by about, term and kind of wine
    aspects: Mapping[str, Mapping[str, Any]]
    weights: Mapping[str, Any]  # taste.profile of config/recommendations.yaml

    @classmethod
    def load(cls, con: duckdb.DuckDBPyConnection, weights: Mapping[str, Any] | None = None) -> Taste | None:
        """The profile in the tables of `warehouse.connect`, or None when they have said nothing about wine."""
        aspects, chosen = (
            queries.rows(con, "FROM fct_taste_aspects ORDER BY said_on, aspect_id"),
            queries.rows(con, _CHOSEN),
        )
        if not aspects and not chosen:
            return None
        return cls(
            {r["wine_kind"]: r for r in queries.rows(con, "FROM mart_palate")},
            {
                (r["about"], r["term"], r["wine_kind"]): r
                for r in queries.rows(con, "FROM mart_taste_leanings")
            },
            {r["aspect_id"]: r for r in [*aspects, *chosen]},
            weights or settings.config("recommendations")["taste"]["profile"],
        )

    def fit(self, wine: Mapping[str, Any]) -> Fit | None:
        """How a wine goes with what they said; None when nothing they said bears on it, or without its colour.

        Read from `wine`, each if it is there: colour, is_sparkling, sweetness, wine_id, producer, appellation_id, grape_id,
        the seven axes, and is_likely when these are only what such wines are usually like.
        """
        parts = sorted(self._parts(wine), key=lambda p: (-abs(p.adds), p.about))
        if not parts:
            return None
        return Fit(
            round(sum(p.adds for p in parts), 4),
            round(max(p.known for p in parts), 2),
            self._why(parts, wine),
        )

    def _why(self, parts: Sequence[_Part], wine: Mapping[str, Any]) -> tuple[str, ...]:
        """Each remark speaks once, for the part where it says most."""
        why: dict[str, str] = {}
        for part in parts:
            aspect = self.aspects.get(part.aspect_id or "")
            if aspect is None or aspect["aspect_id"] in why or abs(part.adds) < self.weights["reason_from"]:
                continue
            # That two wines are both white is no reason.
            if part.about != "style" or aspect["aspect_kind"] == "style":
                why[aspect["aspect_id"]] = phrases.reason(part.about, part.side, part.adds > 0, aspect, wine)
        return tuple(why.values())[: self.weights["reasons"]]

    def _parts(self, wine: Mapping[str, Any]) -> Iterator[_Part]:
        kind = wine_kind(wine.get("colour"), wine.get("is_sparkling"))
        if kind is None:
            return
        for about, column in _BY.items():
            term = wine.get(column) or ""
            yield from self._part(about, ontology.normalise(term) if about == "winery" else term, kind)
        for style in _styles(wine):
            yield from self._part("style", style, None)
        yield from self._axes(wine, kind)

    def _part(self, about: str, term: str, kind: str | None) -> Iterator[_Part]:
        if leaning := self.leanings.get((about, term, kind)):
            # That a wine they loved was white says next to nothing about the next white.
            weight = leaning["said_for"] + leaning["said_against"] if about == "style" else leaning["weight"]
            known = weight / (weight + self.weights["doubt"]["other"])
            yield _Part(about, self.weights["parts"][about] * leaning["lean"], known, leaning)

    def _axes(self, wine: Mapping[str, Any], kind: str) -> Iterator[_Part]:
        """One part for each axis of a wine whose every axis is known."""
        axes, palate = ontology.axes(), self.palates.get(kind)
        if palate is None or any(wine.get(axis) is None for axis in axes):
            return
        known = palate["known"] * (self.weights["sureness"]["likely"] if wine.get("is_likely") else 1)
        for i, axis in enumerate(axes):
            if leaning := self.leanings.get(("axis", axis, kind)):
                apart = (wine[axis] - palate["average_vector"][i]) / palate["spread_vector"][i]
                adds = self.weights["parts"]["axes"] * apart * palate["lean_vector"][i] / len(axes)
                yield _Part(axis, adds, known, leaning, 1 if apart > 0 else -1)

    def fit_sql(self, columns: Mapping[str, str]) -> str:
        """`fit().score` as an SQL expression over the columns named, for ranking many wines at once: null where nothing
        bears on the row. `columns` maps the names `fit` reads to SQL; that of the producer has to be normalised."""
        colour, sparkling = columns["colour"], f"coalesce({columns.get('is_sparkling', 'false')}, false)"
        kind = (
            f"(CASE WHEN {colour} IN ('red', 'white') AND NOT {sparkling} THEN {colour}"
            f" WHEN {colour} IS NOT NULL THEN 'other' END)"
        )
        style = f"(CASE WHEN {sparkling} THEN 'sparkling' ELSE {colour} END)"
        parts = [self._look_up(about, columns[c], kind) for about, c in _BY.items() if c in columns]
        parts += [self._look_up("style", s, None) for s in (style, columns.get("sweetness")) if s]
        found = [p for p in (*parts, self._axes_sql(columns, kind)) if p]
        if not found:
            return "CAST(NULL AS DOUBLE)"
        total = " + ".join(f"coalesce({p}, 0)" for p in found)
        return f"(CASE WHEN {kind} IS NOT NULL AND coalesce({', '.join(found)}) IS NOT NULL THEN {total} END)"

    def _look_up(self, about: str, column: str, kind: str | None) -> str | None:
        """What the part adds, by the term in `column`."""
        term = column if kind is None else f"{kind} || ':' || {column}"
        adds = {
            term_id if of is None else f"{of}:{term_id}": self.weights["parts"][about] * leaning["lean"]
            for (what, term_id, of), leaning in self.leanings.items()
            if what == about and (of is None) == (kind is None)
        }
        cases = " ".join(f"WHEN {contracts.literal(t)} THEN {a!r}" for t, a in sorted(adds.items()))
        return f"CASE {term} {cases} END" if cases else None

    def _axes_sql(self, columns: Mapping[str, str], kind: str) -> str | None:
        axes, cases = ontology.axes(), []
        if not columns.keys() >= set(axes):
            return None
        for of, palate in sorted(self.palates.items()):
            share = self.weights["parts"]["axes"] / len(axes)
            terms = zip(
                axes, palate["average_vector"], palate["spread_vector"], palate["lean_vector"], strict=True
            )
            adds = " + ".join(
                f"({columns[a]} - {avg!r}) * {share * lean / sd!r}" for a, avg, sd, lean in terms
            )
            cases.append(f"WHEN '{of}' THEN {adds}")
        return f"CASE {kind} {' '.join(cases)} END" if cases else None

    def said_about(self, winery: str) -> list[Mapping[str, Any]]:
        """Every aspect of what they said of a winery or of one of its wines, the latest first."""
        wanted = ontology.normalise(winery)
        found = [a for a in self.aspects.values() if a.get("said_on") and wanted in a["wineries"]]
        return sorted(found, key=lambda a: a["said_on"], reverse=True)


def wine_kind(colour: str | None, is_sparkling: bool | None) -> str | None:
    """Taste is kept apart for still reds, still whites and the rest, as in the macro of that name."""
    if colour is None:
        return None
    return colour if colour in ("red", "white") and not is_sparkling else "other"


def _styles(wine: Mapping[str, Any]) -> list[str]:
    """The styles it is of, as people speak of them: who says white wine doesn't mean Champagne."""
    return [
        s for s in ("sparkling" if wine.get("is_sparkling") else wine["colour"], wine.get("sweetness")) if s
    ]
