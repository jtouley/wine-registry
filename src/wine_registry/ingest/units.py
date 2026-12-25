"""The storage units: what the owner calls each, how cold it is there, and when two names are one.

The ids are the contract's. The names are the owner's, and only in the lake.
"""

from __future__ import annotations

import re
import unicodedata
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
    holders = {key(name): unit for unit, name in names.items()}
    return {
        unit: {
            "storage_name": name if (name := names.get(unit)) and holders[key(name)] == unit else None,
            "storage_temp_c": temperatures.get(unit),
        }
        for unit in IDS
    }


def key(name: str) -> str:
    """What two names are compared by: their letters and digits, without case and accents. A Greek sigma is one letter,
    also at the end of a word. The dbt macro name_key does the same."""
    split = unicodedata.normalize("NFD", name.lower()).replace("ς", "σ")
    letters = "".join(c for c in split if unicodedata.category(c)[0] != "M")
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", letters)))


def shown(unit: str, name: str | None) -> str:
    return f"{unit} ({name!r})" if name else unit
