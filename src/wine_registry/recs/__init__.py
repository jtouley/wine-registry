"""What to drink with a dish, what else to try, and what to buy from a shelf.

Every function takes a connection that has the marts as views, answers with plain dicts and writes nothing. Weights
and thresholds are in config/recommendations.yaml, food rules in ontology/food_pairing_rules.yaml.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cache
from typing import Any

import duckdb
import numpy as np
from rapidfuzz import fuzz, process

from .. import contracts, settings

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
            "SELECT text_sha, embedding FROM mart_wine_embeddings WHERE list_contains(?::VARCHAR[], text_sha)",
            [[sha for sha, _ in texts]],
        ).fetchall()
    )
    return [stored[sha] if sha in stored else embed(text) for sha, text in texts]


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


# --- prices ---------------------------------------------------------------------------------------------------------


def price_today_sql() -> str:
    """SQL for the price of a dim_reference_wines row at today's level (config `prices`)."""
    cases = " ".join(
        f"WHEN {contracts.literal(corpus)} THEN price_usd * {float(p['factor'])}"
        for corpus, p in config()["prices"].items()
    )
    return f"CASE corpus {cases} END"
