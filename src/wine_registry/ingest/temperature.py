"""A temperature as people say it, in °C."""

from __future__ import annotations

import re

from .. import settings

_SAID = re.compile(r"([+-]?\d+(?:[.,]\d+)?)\s*(?:°|º|degrees?\b)?\s*(c|celsius|f|fahrenheit)?", re.IGNORECASE)


def celsius(said: float | str) -> float:
    """°C of 11, "11 °C" or "52 °F". A number without its unit is taken for °C only where that is likely for a place wine
    is kept in; else this raises a ValueError that asks: 38 is a warm room in °C, and a kitchen fridge in °F."""
    found = None if isinstance(said, bool) else _SAID.fullmatch(str(said).strip())
    if not found:
        raise ValueError(f"{str(said)[:40]!r} must be a number of degrees, such as '11 °C' or '52 °F'.")
    degrees, unit = float(found[1].replace(",", ".")), (found[2] or "")[:1].lower()
    from_fahrenheit = round((degrees - 32) * 5 / 9, 1)
    if unit == "f":
        return from_fahrenheit
    low, high = settings.config("storage")["bare_number_is_celsius"]
    if not unit and not low <= degrees <= high:
        raise ValueError(
            f"Is that {degrees:g} °C or {degrees:g} °F, which is {from_fahrenheit:g} °C? Say it with the unit:"
            f" a number without one is taken for °C from {low} to {high} only."
        )
    return degrees
