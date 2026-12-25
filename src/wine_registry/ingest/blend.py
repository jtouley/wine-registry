"""Which grapes a wine is made of, and how much of each. A label or a list gives the share with the name, "38 % Merlot";
on record the two are apart, because a name with a number in it is no grape that the ontology knows.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

_SHARE = r"(?P<share>[0-9]{1,3}(?:[.,][0-9]+)?)\s*(?:%|percent\b|per cent\b)"
# Before the name or after it, also in brackets: "38 % Merlot", "38% de Merlot", "Merlot (38 %)".
_FORMS = tuple(
    re.compile(form, re.IGNORECASE)
    for form in (
        rf"{_SHARE}\s*(?:(?:de|di|of)\s+)?(?P<name>.+)",
        rf"(?P<name>.+?)[\s:,-]*[(\[]?{_SHARE}[)\]]?",
    )
)
_HOLDS_A_SHARE = re.compile(
    r"%|\bper ?cent\b|(?<![\w.,])[0-9]{1,2}(?:[.,][0-9]+)?(?![\w.,])|\b100\b", re.IGNORECASE
)


def read(grapes: Iterable[str]) -> tuple[list[str], list[float | None], list[str]]:
    """The names, the share of each or None, and what cannot be told apart, such as "80-85 % Merlot"."""
    names: list[str] = []
    shares: list[float | None] = []
    unclear: list[str] = []
    for text in grapes:
        found = next((m for form in _FORMS if (m := form.fullmatch(text.strip()))), None)
        name = found["name"].strip() if found else text
        share = float(found["share"].replace(",", ".")) if found else None
        if _HOLDS_A_SHARE.search(name) or (share is not None and not 0 < share <= 100):
            unclear.append(text)
            continue
        names.append(name)
        shares.append(share)
    return names, shares, unclear


def apart(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The facts about a wine, with the shares that were given with the names in `grape_shares`. Raises for shares that
    cannot be."""
    facts = dict(facts)
    said = facts.pop("grape_shares", None) or []
    if not facts.get("grapes"):
        if said:
            raise ValueError("grape_shares go with grapes: give both, in the same order.")
        return facts
    names, shares, unclear = read(facts["grapes"])
    if unclear:
        raise ValueError(
            f"Which grape and which share is {', '.join(map(repr, unclear))}? Give the names in grapes, and in"
            " grape_shares the percent of each, null where it is not known."
        )
    if said and any(shares):
        raise ValueError("The shares are given twice, in grapes and in grape_shares: give them once.")
    shares = said or shares
    if problem := _cannot_be(names, shares):
        raise ValueError(problem)
    return facts | {"grapes": names} | ({"grape_shares": shares} if any(shares) else {})


def _cannot_be(names: list[str], shares: list[float | None]) -> str | None:
    """The rules of the contract, before anything is written."""
    if len(names) != len(shares):
        return f"There are {len(names)} grapes and {len(shares)} grape_shares: give one for each, null where not known."
    if wrong := [share for share in shares if share is not None and not 0 < share <= 100]:
        return f"A share is above 0 and at most 100 percent, not {wrong[0]:g}."
    # Each one may have been rounded up by half a percent.
    if (total := sum(filter(None, shares))) > 100 + len(names) / 2:
        return f"The shares add up to {total:g} percent."
    return None
