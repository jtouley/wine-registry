"""What the person said, added up, for whoever compares wines: does this one go with it, and which words speak for that.

It tells what they said and what follows from it, never how much they will like a bottle: tried on people who had rated
wines, it was little better than chance at that (docs/ARCHITECTURE.md).
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import duckdb

from .. import contracts, ontology, queries, settings
from . import phrases, vocabulary

# What a part of a wine is looked up by, in the wine and in `mart_taste_leanings`.
_BY = {"wine": "wine_id", "winery": "producer", "place": "appellation_id", "grape": "grape_id"}
# What they said themselves, or confirmed. `direction` is null where it counts for neither side.
_SAID = """
    SELECT a.*, w.direction, coalesce(w.is_earlier_favourite, false) AS is_earlier_favourite
    FROM fct_taste_aspects AS a LEFT JOIN mart_taste_weights AS w ON w.evidence_id = a.aspect_id
    WHERE a.is_own ORDER BY a.said_on, a.noted_at, a.aspect_id
"""
_CHOSEN = """
    SELECT 'origin:' || wine_id AS aspect_id, 'whole' AS aspect_kind, 'chosen' AS feeling, 1 AS direction, NULL AS than,
        any_value(display_name) AS subject, arg_max(words, recorded_at) AS quote, [wine_id] AS wine_ids, [] AS wineries
    FROM fct_bottle_origins WHERE came_by IN ('chosen', 'bought_again') GROUP BY wine_id
"""
_HABITS = """
    SELECT w.evidence_id AS aspect_id, 'habit' AS aspect_kind, 1 AS direction, h.words AS quote, [] AS wine_ids, [] AS wineries
    FROM mart_taste_weights AS w JOIN fct_buying_habits AS h ON w.evidence_id = 'habit:' || h.habit_id
"""
_DISAPPOINTED = """
    SELECT DISTINCT a.aspect_id, w.appellation_id, w.colour, w.is_sparkling
    FROM fct_taste_aspects AS a, unnest(a.wine_ids) AS i (wine_id)
    JOIN mart_taste_weights AS t ON t.evidence_id = a.aspect_id AND t.direction < 0
    JOIN dim_wines AS w ON w.wine_id = i.wine_id
    WHERE a.aspect_kind = 'whole' AND a.than IS NULL ORDER BY a.aspect_id
"""


@dataclass(frozen=True)
class Fit:
    score: float  # above 0 it goes with what they said, below 0 against it; it compares wines and means nothing else
    known: float  # 0 to 1, how much there is to go by
    why: tuple[str, ...]  # what they said that speaks for it or against it, the strongest first
    beside: tuple[str, ...] = ()  # what else they said that points the other way, and doesn't count for this wine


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
    aspects: Mapping[str, Mapping[str, Any]]  # what they said, by what `speaks_for` and `speaks_against` name
    disappointed: Mapping[tuple[str, str], tuple[str, ...]]  # by place and kind of wine: whole wines they didn't like
    weights: Mapping[str, Any]  # taste.profile of config/recommendations.yaml

    @classmethod
    def load(cls, con: duckdb.DuckDBPyConnection, weights: Mapping[str, Any] | None = None) -> Taste | None:
        """The profile in the tables of `warehouse.connect`, or None when they have said nothing about wine."""
        said = [row for sql in (_SAID, _CHOSEN, _HABITS) for row in queries.rows(con, sql)]
        if not said:
            return None
        disappointed: dict[tuple[str, str], tuple[str, ...]] = {}
        for row in queries.rows(con, _DISAPPOINTED):
            if (kind := wine_kind(row["colour"], row["is_sparkling"])) and row["appellation_id"]:
                key = row["appellation_id"], kind
                disappointed[key] = (*disappointed.get(key, ()), row["aspect_id"])
        return cls(
            {r["wine_kind"]: r for r in queries.rows(con, "FROM mart_palate")},
            {
                (r["about"], r["term"], r["wine_kind"]): r
                for r in queries.rows(con, "FROM mart_taste_leanings")
            },
            {r["aspect_id"]: r for r in said},
            disappointed,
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
        why = self._why(parts, wine)
        return Fit(
            round(sum(p.adds for p in parts), 4),
            round(max(p.known for p in parts), 2),
            tuple(why.values()),
            tuple(self._beside(parts, wine, why)),
        )

    def _why(self, parts: Sequence[_Part], wine: Mapping[str, Any]) -> dict[str, str]:
        """Each remark speaks once, for the part where it says most. A wish for one evening is no opinion and no reason."""
        why: dict[str, str] = {}
        for part in parts:
            aspect = self.aspects.get(part.aspect_id or "")
            if aspect is None or aspect["aspect_id"] in why or abs(part.adds) < self.weights["reason_from"]:
                continue
            if aspect.get("kind") != "request" and len(why) < self.weights["reasons"]:
                why[aspect["aspect_id"]] = phrases.reason(part.about, part.side, part.adds > 0, aspect, wine)
        return why

    def _beside(self, parts: Sequence[_Part], wine: Mapping[str, Any], why: Mapping[str, str]) -> Iterator[str]:
        """What isn't averaged away: that they also said the opposite of a thing, and that a wine of a place they love was a
        let-down."""
        for part in parts:
            leaning = part.leaning
            if leaning["said_for"] and leaning["said_against"] and part.aspect_id in why:
                other = self.aspects[leaning["speaks_against" if part.adds * part.side > 0 else "speaks_for"][0]]
                if other["aspect_id"] not in why:
                    yield phrases.also(other)
            if part.about == "place" and part.adds > 0:
                kind = wine_kind(wine.get("colour"), wine.get("is_sparkling"))
                for aspect_id in self.disappointed.get((wine["appellation_id"], kind or ""), ()):
                    if wine.get("wine_id") not in self.aspects[aspect_id]["wine_ids"]:
                        yield phrases.from_there(self.aspects[aspect_id])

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
            known = leaning["weight"] / (leaning["weight"] + self.weights["doubt"]["other"])
            yield _Part(about, self.weights["parts"][about] * leaning["lean"], known, leaning)

    def _axes(self, wine: Mapping[str, Any], kind: str) -> Iterator[_Part]:
        """One part for each axis of a wine whose every axis is known."""
        axes, palate = ontology.axes(), self.palates.get(kind)
        if palate is None or any(wine.get(axis) is None for axis in axes):
            return
        known = palate["known"] * (self.weights["sureness"]["likely"] if wine.get("is_likely") else 1)
        found = self.found(wine.get("wine_id"))
        for i, axis in enumerate(axes):
            if leaning := self.leanings.get(("axis", axis, kind)):
                usual = (wine[axis] - palate["average_vector"][i]) / palate["spread_vector"][i]
                apart = found.get(axis, usual)
                adds = self.weights["parts"]["axes"] * apart * palate["lean_vector"][i] / len(axes)
                yield _Part(axis, adds, known, leaning, 1 if apart > 0 else -1)

    def found(self, wine_id: str | None) -> dict[str, float]:
        """How they found this very wine, on the axes they spoke of: 1 for much, -1 for little, in standard deviations from the
        average wine of its kind. It goes before what its place and grape usually are."""
        found: dict[str, float] = {}
        for aspect in self.aspects.values():  # the latest word counts
            kind, term = aspect["aspect_kind"], aspect.get("term")
            if wine_id not in aspect["wine_ids"] or aspect.get("corrected_by") or aspect["than"]:
                continue
            if kind in ("axis", "word") and term:
                side = -1 if aspect["amount"] == "a_little" else 1
                found |= {a: math.copysign(1, s * side) for a, s in vocabulary.effects(kind, term).items() if s}
        return found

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
