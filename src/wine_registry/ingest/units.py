"""The storage units: what the owner calls each, how cold it is there, and when two names are one.

The ids are the contract's. The names are the owner's, and only in the lake.
"""

from __future__ import annotations

from typing import Any

from .. import contracts
from ..lake import Lake
from . import wines

UNITS = "raw_storage_units"
IDS: tuple[str, ...] = contracts.enum(UNITS, "storage_unit")


def on_record(lake: Lake) -> dict[str, dict[str, Any]]:
    """Every unit by id, None where nobody said. dbt's int_storage_units settles the lines alike."""
    names: dict[str, str] = {}
    temperatures: dict[str, float] = {}
    lines = wines.latest(lake, UNITS).values()
    for line in sorted(lines, key=lambda said: (said["recorded_at"], said["record_id"])):
        unit = line["storage_unit"]
        if line["storage_name"]:
            names.pop(unit, None)  # to the end: the units are then in the order they got their names
            names[unit] = line["storage_name"]
        if line["storage_temp_c"] is not None:
            temperatures[unit] = line["storage_temp_c"]
    # Two computers can each give one name to another unit. The one that got it last has it.
    holders = {wines.key(name): unit for unit, name in names.items()}
    return {
        unit: {
            "storage_name": name if (name := names.get(unit)) and holders[wines.key(name)] == unit else None,
            "storage_temp_c": temperatures.get(unit),
        }
        for unit in IDS
    }


def shown(unit: str, name: str | None) -> str:
    return f"{unit} ({name!r})" if name else unit
