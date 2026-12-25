"""The owner names a storage unit, or says how cold it is there: one line added to the lake. And which unit a name means."""

from __future__ import annotations

from typing import Any

from .. import contracts
from ..lake import Lake
from . import units, wines
from .change import HERE, bottles, changing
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
        id_ = called(lake, unit)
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


def called(lake: Lake, text: str) -> str:
    """The id of the unit with this name or id, however it is typed. Raises for one nobody gave: a near miss is not
    guessed at, and the message lists what there is."""
    known = units.on_record(lake)
    found = {wines.key(unit["storage_name"]): id_ for id_, unit in known.items() if unit["storage_name"]}
    found |= {
        wines.key(id_): id_ for id_ in known
    }  # an id means itself, also when it is newer than such a name
    if wines.key(text) not in found:
        raise ValueError(f"No storage unit is called {text[:60]!r}. {listed(lake)}")
    return found[wines.key(text)]


def listed(lake: Lake) -> str:
    """The units, for a sentence to the owner: first those with a name, a temperature or a bottle, then those that are
    possible as well. Together they would read as if all of them stood in the house."""
    known = units.on_record(lake)
    filled = {bottle["storage_unit"] for bottle in bottles(lake).values() if bottle["status"] in HERE}
    in_use = [id_ for id_, unit in known.items() if id_ in filled or set(unit.values()) != {None}]
    parts = {"In use": in_use, "Not in use so far": [id_ for id_ in known if id_ not in in_use]}
    return " ".join(
        f"{what}: {', '.join(units.shown(id_, known[id_]['storage_name']) for id_ in ids)}."
        for what, ids in parts.items()
        if ids
    )


def _refuse_a_name_in_use(known: dict[str, dict[str, Any]], unit: str, name: str) -> None:
    if not wines.key(name):
        raise ValueError(f"{name!r} has no letter or digit: nobody could ask for it.")
    longest = contracts.load(units.UNITS).spec("storage_name")["logicalTypeOptions"]["maxLength"]
    if len(name) > longest:
        raise ValueError(f"A name has at most {longest} characters, and this one {len(name)}.")
    for other, about in known.items():
        taken = {wines.key(other), wines.key(about["storage_name"] or "")}
        if other != unit and wines.key(name) in taken:
            raise ValueError(
                f"{units.shown(other, about['storage_name'])} is called that already: two units cannot have one name."
            )
