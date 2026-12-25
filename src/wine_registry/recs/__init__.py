"""What to drink with a dish, what else to try, and what to buy from a shelf.

Every function takes a connection that has the marts as views, answers with plain dicts and writes nothing. Weights
and thresholds are in config/recommendations.yaml, food rules in ontology/food_pairing_rules.yaml.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cache, lru_cache
from typing import Any

import duckdb
import numpy as np
from rapidfuzz import fuzz, process

from .. import contracts, ontology, settings
from ..queries import rows

Embed = Callable[[str], Sequence[float]]
MIDDLE = 2.5  # of the 0 to 5 scale; structure_vector is the axes less this (contracts/mart_palate.odcs.yaml)
AXES = tuple(p["name"] for p in contracts.load("mart_palate").properties if p["logicalType"] == "number")
STRUCTURE_TYPE = contracts.load("mart_palate").columns["structure_vector"]
NOTE_TYPE = contracts.load("mart_wine_embeddings").columns["embedding"]


def config() -> dict[str, Any]:
    """config/recommendations.yaml with the owner's private profile over it."""
    return settings.recommendations(settings.lake_dir())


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


def stored_vectors(
    con: duckdb.DuckDBPyConnection, texts: list[tuple[str, str]], embed: Embed
) -> list[Sequence[float]]:
    """The vector of each (text_sha, text): the one in mart_wine_embeddings, else a new one."""
    stored = dict(
        con.execute(
            "SELECT text_sha, embedding FROM mart_wine_embeddings WHERE text_sha IN (SELECT unnest(?::VARCHAR[]))",
            [[sha for sha, _ in texts]],
        ).fetchall()
    )
    return [stored[sha] if sha in stored else embed(text) for sha, text in texts]


@lru_cache(maxsize=4096)  # the ontology's own words are compared with every question
def default_embed(text: str) -> Sequence[float]:
    """The vector of a text from the model behind mart_wine_embeddings; loaded only when a text is new."""
    from ..enrichment.embeddings import embed

    return embed([text])[0].tolist()


def explain(seed: Mapping[str, float | None], wine: Mapping[str, Any]) -> tuple[list[str], str | None]:
    """What the two share most, away from the middle of the scale, and where they are furthest apart."""
    limits = config()["explain"]
    shared, apart = [], []
    for axis in AXES:
        a, b = seed.get(axis), wine.get(axis)
        if a is None or b is None:
            continue
        words = limits["words"][axis]
        product = (a - MIDDLE) * (b - MIDDLE)
        if product >= limits["shared_from"]:
            shared.append((product, f"{words['high' if a > MIDDLE else 'low']} ({a:.1f} and {b:.1f})"))
        if abs(a - b) >= limits["differs_from"]:
            apart.append((abs(a - b), f"{words['more' if b > a else 'less']} ({b:.1f} against {a:.1f})"))
    shared.sort(key=lambda s: -s[0])
    return [text for _, text in shared[:3]], max(apart)[1] if apart else None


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


def plain_words(text: str) -> list[str]:
    """Lower-case words without accents or punctuation."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", re.sub(r"['’`]", " ", bare))


@cache
def _producer_key(name: str, generic: frozenset[str]) -> str:
    """A producer's name without the words many producers share: 'Domaine Dupont & Fils' and 'Dupont' are one."""
    words = plain_words(name)
    return " ".join([w for w in words if w not in generic] or words)


def same_producers(name: str, others: Iterable[str]) -> list[str]:
    """The names among `others` that are the producer `name`."""
    matching = config()["matching"]
    generic = frozenset(matching["generic_words"])
    wanted = _producer_key(name, generic)
    if not wanted:
        return []
    choices = {other: _producer_key(other, generic) for other in others}
    found = process.extract(
        wanted, choices, scorer=fuzz.token_sort_ratio, score_cutoff=matching["producer"], limit=None
    )
    return [other for _, _, other in found]


def palate(con: duckdb.DuckDBPyConnection) -> dict[str, Any] | None:
    """What the owner likes. None as long as nobody said so: what they bought or were sent is not what they like."""
    return next(iter(rows(con, "SELECT * FROM mart_palate WHERE basis <> 'cold_start'")), None)


NO_PALATE = "What you like is not on record yet"  # to end a sentence with


# --- prices ---------------------------------------------------------------------------------------------------------


def price_today_sql() -> str:
    """SQL for the price of a dim_reference_wines row at today's level (config `prices`)."""
    cases = " ".join(
        f"WHEN {contracts.literal(corpus)} THEN price_usd * {float(p['factor'])}"
        for corpus, p in config()["prices"].items()
    )
    return f"CASE corpus {cases} END"
