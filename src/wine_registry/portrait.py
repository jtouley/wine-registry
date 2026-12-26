"""What a wine is like, in a few plain words with what they rest on."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import ontology, settings

_OF = {
    "grape": "typical of its grape, nobody's words on this wine",
    "appellation": "typical of its appellation, nobody's words on this wine",
    "colour": "typical of its colour, nobody's words on this wine",
    "label": "typical of the kind of blend its name gives, nobody's words on this wine",
    "vivino": "how people on Vivino find it",
    "stated": "what is on record for this wine",
}


def axis_words(codes: Iterable[str]) -> str:
    """ "acidity+", "oak_level-" in words: "high acidity, little or no oak"."""
    words = settings.config("recommendations")["explain"]["words"]
    return ", ".join(str(words[code[:-1]]["high" if code.endswith("+") else "low"]) for code in codes)


def axis_codes(wine: Mapping[str, Any]) -> list[str]:
    """The axes of a wine that are clearly high (+) or low (-). Nobody asks a white for its tannin."""
    rule = settings.config("search")["portrait"]
    found = []
    for axis in ontology.axes():
        value = wine.get(axis)
        if value is None or (axis == "tannin" and wine.get("colour") in ("white", "rose")):
            continue
        if value >= rule["high_from"] or value <= rule["low_to"]:
            found.append(axis + ("+" if value >= rule["high_from"] else "-"))
    return found


def of_axes(wine: Mapping[str, Any]) -> dict[str, str] | None:
    """The `portrait` of a row with the axes, structure_basis, stated_axes and colour; None with nothing to say."""
    codes = axis_codes(wine)
    basis = wine.get("structure_basis")
    if not codes or basis not in _OF:
        return None
    stated = [c for c in codes if c[:-1] in (wine.get("stated_axes") or [])]
    other = [c for c in codes if c not in stated]
    said = {"of": _OF[basis] if other else _OF["stated"]}
    if stated:
        said["on_record"] = axis_words(stated)
    if other:
        said["typical_of_its_kind"] = axis_words(other)
    return said
