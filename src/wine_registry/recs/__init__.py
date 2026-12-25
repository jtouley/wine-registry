"""What to drink with a dish, what else to try, and what to buy from a shelf.

Every function takes a connection that has the marts as views, answers with plain dicts and writes nothing. Weights
and thresholds are in config/recommendations.yaml, food rules in ontology/food_pairing_rules.yaml.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from typing import Any

import duckdb
import numpy as np
from rapidfuzz import fuzz, process

from .. import contracts, ontology, settings

MIDDLE = 2.5  # of the 0 to 5 scale; structure_vector is the axes less this (contracts/mart_palate.odcs.yaml)
AXES = tuple(p["name"] for p in contracts.load("mart_palate").properties if p["logicalType"] == "number")
STRUCTURE_TYPE = contracts.load("mart_palate").columns["structure_vector"]
# How well a bottle suits a dish. Every answer is in words: the points behind them only give the order.
VERY_GOOD, GOOD, FAIR, POOR = "a very good match", "a good match", "it'll do", "a poor match"
NOTE_TYPE = contracts.load("mart_wine_embeddings").columns["embedding"]


def config() -> dict[str, Any]:
    """config/recommendations.yaml with the owner's private profile over it."""
    return settings.recommendations(settings.lake_dir())


def fit_of(points: float) -> str:
    """The points in words, the only way they are ever shown."""
    limits = config()["pairing"]
    if points >= limits["very_good_from"]:
        return VERY_GOOD
    return GOOD if points >= limits["good_from"] else POOR if points < limits["poor_below"] else FAIR


# --- vectors --------------------------------------------------------------------------------------------------------


def structure_vector(axes: Mapping[str, Any]) -> list[float] | None:
    """The seven axes around the middle of the scale, or None when one is missing."""
    values = [axes.get(a) for a in AXES]
    if any(v is None for v in values):
        return None
    return [float(v) - MIDDLE for v in values if v is not None]


def mean_vector(vectors: Iterable[Sequence[float]]) -> list[float] | None:
    found = [np.asarray(v, dtype=float) for v in vectors]
    return np.mean(found, axis=0).tolist() if found else None


def cosine(a: Sequence[float] | None, b: Sequence[float] | None) -> float | None:
    """None when either is missing or all zeros, which has no direction."""
    if a is None or b is None:
        return None
    x, y = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    length = float(np.linalg.norm(x) * np.linalg.norm(y))
    return float(x @ y) / length if length else None


def stored_vectors(con: duckdb.DuckDBPyConnection, shas: Iterable[str]) -> dict[str, Sequence[float]]:
    """The vectors of texts of the tables and the ontology, by text_sha: a build made them. Empty when it had no text model.

    Only what a person asks in words needs the model again, see `similar`.
    """
    return dict(
        con.execute(
            "SELECT text_sha, embedding FROM mart_wine_embeddings WHERE text_sha IN (SELECT unnest(?::VARCHAR[]))",
            [list(shas)],
        ).fetchall()
    )


def explain(
    seed: Mapping[str, float | None], wine: Mapping[str, Any], colour: str | None
) -> tuple[list[str], str | None]:
    """In words: what the two share most, away from the middle of the scale, and where they are furthest apart. Without
    what goes without saying of a wine of that `colour`."""
    limits = config()["explain"]
    pairs = [
        (limits["words"][x], a, b)
        for x in AXES
        if colour is None or colour in limits["only_of"].get(x, [colour])
        if (a := seed.get(x)) is not None and (b := wine.get(x)) is not None
    ]
    shared = [((a - MIDDLE) * (b - MIDDLE), words["high" if a > MIDDLE else "low"]) for words, a, b in pairs]
    alike = sorted((s for s in shared if s[0] >= limits["shared_from"]), key=lambda s: -s[0])
    differs = max(
        ((abs(a - b), words["more" if b > a else "less"]) for words, a, b in pairs), default=(0.0, "")
    )
    if differs[0] < limits["differs_from"]:
        return [text for _, text in alike[:3]], None
    how_much = "" if differs[0] >= limits["clearly_from"] else "a bit "
    return [text for _, text in alike[:3]], how_much + differs[1]


# --- styles ---------------------------------------------------------------------------------------------------------


def typical_style(
    appellation_id: str | None, grape_ids: Sequence[str], colour: str | None, sparkling: bool | None
) -> dict[str, Any] | None:
    """`ontology.style`, without the styles of the other kind of wine: that of a still wine says nothing about a
    sparkling one, nor the other way round. dbt's int_wine_styles does the same. None for `sparkling`: nothing says.
    """
    found = ontology.style(appellation_id, grape_ids, colour)
    if found is None or sparkling is None:
        return found
    made = found["colour"]

    def is_other_kind(place: str | None, grapes: Sequence[str]) -> bool:
        style = ontology.style(place, grapes, made)
        return style is not None and style["is_sparkling"] != sparkling

    grapes = [g for g in grape_ids if not is_other_kind(None, [g])]
    return ontology.style(None if is_other_kind(appellation_id, []) else appellation_id, grapes, made)


def why_no_style(colour: str | None, sparkling: bool | None) -> str:
    """Why nothing is typical of a wine whose appellation is known, to end a sentence with."""
    if colour is None:
        return "its colour is not known"
    return f"no style is on record for a {'sparkling ' if sparkling else ''}wine of its place and grapes"


# --- names ----------------------------------------------------------------------------------------------------------


def clean(text: Any, limit: int = 200) -> str:
    """Text from a label, a review or a person, safe to show: printable characters only, one line, cut at `limit`."""
    line = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return line if len(line) <= limit else line[: limit - 3].rstrip() + "..."


def quoted(text: Any, limit: int = 90) -> str:
    """A name inside a sentence of ours. It was read off a label, so the quotation marks show where it starts and ends."""
    return f'"{clean(text, limit).replace('"', "'")}"'


def dollars(amount: float) -> str:
    return f"${amount:,.2f}".removesuffix(".00")


def plain_words(text: str) -> list[str]:
    """Lower-case words without accents or punctuation."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", re.sub(r"['’`]", " ", bare))


@cache
def _producer_key(name: str, generic: frozenset[str]) -> str:
    """A producer's name without the words many producers share, in alphabetical order: 'Domaine Dupont & Fils' and
    'Dupont' are one."""
    words = plain_words(name)
    return " ".join(sorted([w for w in words if w not in generic] or words))


def same_producers(name: str, others: Iterable[str]) -> list[str]:
    """The names among `others` that are the producer `name`, the likest first."""
    return known_producers([name], others).get(name, [])


def known_producers(names: Iterable[str], others: Iterable[str]) -> dict[str, list[str]]:
    """For each of `names`, the names among `others` that are the same producer. All are compared in one go, which a cellar
    of hundreds of wines against the makers of all outside wines needs."""
    matching = config()["matching"]
    generic = frozenset(matching["generic_words"])
    mine = {n: key for n in names if (key := _producer_key(n, generic))}
    theirs = [(o, key) for o in others if (key := _producer_key(o, generic))]
    if not mine or not theirs:
        return {}
    # Sorted words compared as they are: what token_sort_ratio does, without sorting them again for every pair.
    likeness = process.cdist(
        list(mine.values()),
        [k for _, k in theirs],
        scorer=fuzz.ratio,
        score_cutoff=matching["producer"],
        dtype=np.uint8,
    )
    best_first = {
        n: np.argsort(-found.astype(int), kind="stable") for n, found in zip(mine, likeness, strict=True)
    }
    return {
        name: [theirs[i][0] for i in best_first[name] if found[i]]
        for name, found in zip(mine, likeness, strict=True)
        if found.any()
    }


# What someone bought or was sent is not what they like, so nothing here goes by it. To end a sentence with.
NO_PALATE = "What you like is not on record yet"


# --- prices ---------------------------------------------------------------------------------------------------------


def price_today_sql() -> str:
    """SQL for the price of a dim_reference_wines row at today's level (config `prices`)."""
    cases = " ".join(
        f"WHEN {contracts.literal(corpus)} THEN price_usd * {float(p['factor'])}"
        for corpus, p in config()["prices"].items()
    )
    return f"CASE corpus {cases} END"
