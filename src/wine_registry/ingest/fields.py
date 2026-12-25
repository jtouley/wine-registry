"""What the owner states about a bottle and its wine: names, types and limits, checked before anything is written.

The types, allowed values and limits are those of the contracts. What is compared here is what one line, or one table,
cannot hold together.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from .. import contracts, settings
from . import blend, wines
from .temperature import celsius
from .wines import Facts

PLACE = ("storage_unit", "rack_slot", "storage_temp_c")
BOUGHT = ("merchant", "purchase_price_usd", "shipping_usd", "duties_usd", "purchase_date", "provenance_risk")
OF_A_BOTTLE = (*PLACE, *BOUGHT, "note")
ALSO_CALLED = {"price": "purchase_price_usd", "shipping": "shipping_usd", "duties": "duties_usd"}
_DEGREES = ("storage_temp_c", "serve_temp_min_c", "serve_temp_max_c")


def given(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The fields that say something: a blank string does not."""
    stripped = {k: (v.strip() or None) if isinstance(v, str) else v for k, v in fields.items()}
    return {k: v for k, v in stripped.items() if v is not None}


def split(fields: Mapping[str, Any]) -> tuple[Facts, dict[str, Any]]:
    """What is stated about the wine, and about the bottle; raises for a name that is neither, or a wrong value."""
    stated = given(fields)
    for short, column in ALSO_CALLED.items():
        if short in stated and column in stated:
            raise ValueError(f"{short} and {column} are the same: give one of them.")
        if short in stated:
            stated[column] = stated.pop(short)
    for column in stated.keys() & {*_DEGREES}:
        try:
            stated[column] = celsius(stated[column])
        except ValueError as e:
            raise ValueError(f"{column}: {e}") from e
    unknown = [str(k) for k in stated if k not in (*wines.FIELDS, *OF_A_BOTTLE)]
    if unknown:
        raise ValueError(
            f"Unknown: {', '.join(unknown)}. It can be {', '.join((*wines.FIELDS, *OF_A_BOTTLE))}."
        )
    facts = {k: v for k, v in stated.items() if k in wines.FIELDS}
    details = {k: v for k, v in stated.items() if k in OF_A_BOTTLE}
    now = settings.utcnow()
    event = {"event_id": "-", "bottle_id": str(UUID(int=0)), "event_type": "acquired", "occurred_at": now}
    contracts.complete_row("raw_bottle_events", event | {"recorded_at": now} | details)
    record = {"record_id": "-", "wine_id": "x", "source": "owner", "recorded_at": now}
    contracts.complete_row(wines.RECORDS, record | facts)
    facts = blend.apart(facts)

    if facts.get("vintage", 0) > now.year:
        raise ValueError(f"vintage must not be later than {now.year}")
    if sum(bool(facts.get(f)) for f in wines.OF_THE_YEAR) > 1:
        raise ValueError(
            "A wine has a vintage, or is non-vintage, or its label states no year: one of the three."
        )
    # Where the owner is, the day may already be the next one.
    if details.get("purchase_date", date.min) > now.date() + timedelta(days=1):
        raise ValueError("purchase_date is in the future")
    refuse_what_cannot_be(facts)
    refuse_bought_before_the_vintage(facts.get("vintage"), details.get("purchase_date"))
    return facts, details


def refuse_what_cannot_be(wine: Mapping[str, Any]) -> None:
    """Years and temperatures that contradict each other, in one statement or in all that is then on record.

    Such a line could not be taken back, and dim_wines, whose contract has these rules, could not be built until another
    line put it right.
    """
    start, end, vintage = (wine.get(f) for f in ("peak_start", "peak_end", "vintage"))
    if start is not None and end is not None and start > end:
        raise ValueError(
            f"The peak cannot start in {start} and end in {end}: give both peak_start and peak_end."
        )
    for name, year in (("peak_start", start), ("peak_end", end)):
        if year is not None and vintage is not None and year < vintage:
            raise ValueError(f"{name} is {year}, before the vintage {vintage}.")
    low, high = wine.get("serve_temp_min_c"), wine.get("serve_temp_max_c")
    if low is not None and high is not None and low > high:
        raise ValueError(
            f"It cannot be served at no less than {low} and no more than {high} °C: give both serve_temp_min_c"
            " and serve_temp_max_c."
        )


def bought_before_the_vintage(vintage: int | None, bought: date | None) -> bool:
    return vintage is not None and bought is not None and bought.year < vintage


def refuse_bought_before_the_vintage(vintage: int | None, bought: date | None) -> None:
    if bought_before_the_vintage(vintage, bought):
        raise ValueError(f"purchase_date is {bought}, before the vintage {vintage}.")
