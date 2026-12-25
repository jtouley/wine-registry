"""Which bottles at home are the expensive ones, for somebody who would rather not open one of those."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from statistics import median
from typing import Any

import duckdb

from . import clean, config, quoted
from .cellar import Choice, bottles
from .labels import bottles as as_labels
from .liking import Places


def leave_out_the_dearest(con: duckdb.DuckDBPyConnection, choice: Choice, places: Places) -> None:
    """Dear is what cost much more than the bottle in the middle, or what such wines usually cost where nobody noted a price."""
    here = {b["bottle_id"]: b for b in bottles(con)}
    paid = {i: float(p) for i, b in here.items() if (p := b["purchase_price_usd"]) is not None}
    usual = _usual(con, [b for i, b in here.items() if i not in paid], places)
    prices = usual | paid
    if not prices:
        choice.remarks.append("Nobody noted what the bottles cost, so the expensive ones are not known.")
        return
    most = config()["pairing"]["dear_from"] * median(prices.values())
    left = [b for b in choice.bottles if prices.get(b["bottle_id"], 0) > most]
    kept = [b for b in choice.bottles if b not in left]
    choice.bottles = kept
    choice.limits.append(f"Without the expensive ones, which are those over ${most:.0f} here.")
    if by_estimate := [b for b in left if b["bottle_id"] in usual]:
        choice.remarks.append(
            f"Nobody noted what {_named(by_estimate)} cost: left out by the usual price of such wines, an estimate."
        )
    if unknown := [b for b in kept if b["bottle_id"] not in prices]:
        choice.remarks.append(f"What {_named(unknown)} cost is not on record.")


def _usual(
    con: duckdb.DuckDBPyConnection, unpriced: Iterable[Mapping[str, Any]], places: Places
) -> dict[str, float]:
    """The middle price of the outside wines of each one's place, colour and grape, at today's price level."""
    found = {}
    for bottle in unpriced:
        label = {k: bottle[k] for k in ("producer", "cuvee", "vintage", "colour", "grapes", "is_sparkling")}
        for one in as_labels(con, [label | {"appellation_label": bottle["appellation"]}], places):
            if one.of_the_place:
                found[bottle["bottle_id"]] = median(one.of_the_place)
    return found


def _named(some: Iterable[Mapping[str, Any]]) -> str:
    return ", ".join(dict.fromkeys(quoted(clean(b["display_name"])) for b in some))
