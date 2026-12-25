"""The owner names a storage unit, or says how cold it is there: one line added to the lake."""

from __future__ import annotations

from typing import Any

from ..lake import Lake
from . import units
from .change import changing


def describe_unit(
    lake: Lake, unit: str, *, name: str | None = None, storage_temp_c: float | None = None
) -> dict[str, Any]:
    """Record a new name, a temperature or both. `unit` is its id or present name; what is left out stays as it was.

    The temperature holds for every bottle kept there, except one with a temperature of its own.
    """
    # On one line, and without what cannot be seen.
    name = " ".join("".join(c if c.isprintable() else " " for c in name or "").split()) or None
    if name is None and storage_temp_c is None:
        raise ValueError("Say what the unit is called, how cold it is there, or both.")
    with changing(lake) as change:
        id_ = units.called(lake, unit)
        if name:
            _refuse_a_name_in_use(units.on_record(lake), id_, name)
        change.add(units.UNITS, storage_unit=id_, storage_name=name, storage_temp_c=storage_temp_c)
        change.write()
    return {"storage_unit": id_} | units.on_record(lake)[id_] | {"messages": change.messages}


def _refuse_a_name_in_use(known: dict[str, dict[str, Any]], unit: str, name: str) -> None:
    if not units.key(name):
        raise ValueError(f"{name!r} has no letter or digit: nobody could ask for it.")
    for other, about in known.items():
        taken = {units.key(other), units.key(about["storage_name"] or "")}
        if other != unit and units.key(name) in taken:
            raise ValueError(
                f"{units.shown(other, about['storage_name'])} is called that already: two units cannot have one name."
            )
