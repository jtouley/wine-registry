"""The owner names a storage unit, or says how cold it is there: one line added to the lake."""

from __future__ import annotations

from typing import Any

from .. import contracts
from ..lake import Lake
from . import units
from .change import HERE, changing
from .temperature import celsius


def describe_unit(
    lake: Lake, unit: str, *, name: str | None = None, temperature: float | str | None = None
) -> dict[str, Any]:
    """Record a new name, a temperature or both. `unit` is its id or present name; what is left out stays as it was.

    A temperature is a number or a text with its unit, "52 °F" (temperature.celsius). It holds for every bottle kept
    there, except one with a temperature of its own.
    """
    # On one line, and without what cannot be seen.
    name = " ".join("".join(c if c.isprintable() else " " for c in name or "").split()) or None
    degrees = None if temperature is None else celsius(temperature)
    if name is None and degrees is None:
        raise ValueError("Say what the unit is called, how cold it is there, or both.")
    with changing(lake) as change:
        id_ = units.called(lake, unit)
        if name:
            _refuse_a_name_in_use(units.on_record(lake), id_, name)
        change.add(units.UNITS, storage_unit=id_, storage_name=name, storage_temp_c=degrees)
        change.write()
        if degrees is not None:
            own = [b for b in change.bottles.values() if b["storage_unit"] == id_ and b["status"] in HERE]
            if kept := sum(b["storage_temp_basis"] == "bottle" for b in own):
                change.say(
                    f"{kept} of the {len(own)} bottles there keep the temperature stated for the bottle itself."
                )
        now = units.on_record(lake)[id_]
        asked = {"storage_name": name, "storage_temp_c": degrees}
        for field in (f for f, value in asked.items() if value is not None and now[f] != value):
            change.say(
                f"{field} is still {now[field]!r}: that line has a later time, from a computer whose clock is ahead."
                " This one was added all the same."
            )
    return {"storage_unit": id_} | now | {"messages": change.messages}


def _refuse_a_name_in_use(known: dict[str, dict[str, Any]], unit: str, name: str) -> None:
    if not units.key(name):
        raise ValueError(f"{name!r} has no letter or digit: nobody could ask for it.")
    longest = contracts.load(units.UNITS).spec("storage_name")["logicalTypeOptions"]["maxLength"]
    if len(name) > longest:
        raise ValueError(f"A name has at most {longest} characters, and this one {len(name)}.")
    for other, about in known.items():
        taken = {units.key(other), units.key(about["storage_name"] or "")}
        if other != unit and units.key(name) in taken:
            raise ValueError(
                f"{units.shown(other, about['storage_name'])} is called that already: two units cannot have one name."
            )
