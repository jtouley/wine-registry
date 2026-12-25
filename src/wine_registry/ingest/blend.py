"""Which grapes a wine is made of, and how much of each. A label or a list gives the share with the name, "38 % Merlot";
on record the two are apart, because a name with a number in it is no grape that the ontology knows.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .. import ontology

_SHARE = r"[(\[]?(?P<share>[0-9]{1,3}(?:[.,][0-9]+)?)\s*(?:%|percent\b|per cent\b)[)\]]?"
_SHARE_FIRST = re.compile(_SHARE, re.IGNORECASE)
_SHARE_LAST = re.compile(rf"(?<![0-9])(?<![0-9][.,]){_SHARE}$", re.IGNORECASE)
_OF = re.compile(r"(?:de|del|della|di|of)\s+|d['’]\s*", re.IGNORECASE)
_AROUND_A_NAME = " \t\n,;:=|–—-([."
_HOLDS_A_SHARE = re.compile(
    r"%|\bper ?cent\b|(?<![\w.,])(?:[0-9]{1,2}(?:[.,][0-9]+)?|100)(?!\w|[.,][0-9])", re.IGNORECASE
)
_ABOUT = {"about", "approx", "ca", "cent", "circa", "max", "min", "over", "per", "percent", "to"}


def read(grapes: Iterable[str]) -> tuple[list[str], list[float | None], list[str]]:
    """The names, the share of each or None, and what cannot be told apart, such as "80-85 % Merlot"."""
    names: list[str] = []
    shares: list[float | None] = []
    unclear: list[str] = []
    for text in grapes:
        name, share = _parts(text.strip())
        if not name or _HOLDS_A_SHARE.search(name) or (share is not None and not 0 < share <= 100):
            unclear.append(text)
            continue
        names.append(name)
        shares.append(share)
    return names, shares, unclear


def _parts(text: str) -> tuple[str, float | None]:
    """The share stands before the name or after it: "38 % Merlot", "38% de Merlot", "Merlot (38 %)"."""
    if found := _SHARE_FIRST.match(text):
        rest = text[found.end() :].strip(_AROUND_A_NAME)
        of = _OF.match(rest)
        name = rest[of.end() :] if of else rest
    elif found := _SHARE_LAST.search(text.rstrip(",;. ")):
        name = text[: found.start()].strip(_AROUND_A_NAME)
    else:
        return text, None
    return name, float(found["share"].replace(",", "."))


def read_label(grapes: Iterable[str]) -> tuple[list[str], list[float | None], list[str]]:
    """The names and shares on a label, where nobody is there to ask, and what to say of it. Of "80-85 % Merlot" the name
    is kept without a share when the ontology knows it. When a grape stays unclear, none of the list is taken: it may be
    the main one, and the wine would be taken for one of the others."""
    grapes = list(grapes)
    known = {text: name for text in read(grapes)[2] if (name := _known_in(text))}
    names, shares, unclear = read(known.get(text, text) for text in grapes)
    if unclear:
        why = f"The label gives {', '.join(unclear)}: which grape and how much is not clear, so none of its grapes was"
        return [], [], [f'{why} taken. Ask the person for them, such as "60 % Merlot", or the names alone.']
    return (
        names,
        shares,
        [f"The label gives {t}: how much is not clear, so only the name was kept." for t in known],
    )


def _known_in(text: str) -> str | None:
    """The grape in a text whose share cannot be told, if it names just one that is known. A share of 0 is none."""
    words = [word.strip(_AROUND_A_NAME + ")]") for word in text.split()]
    name = " ".join(w for w in words if w and w.lower() not in _ABOUT and not re.search(r"[0-9%]", w))
    return name if ontology.grape_id(name) and not re.match(r"\s*0+(?:[.,]0+)?\s*%", text) else None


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
            f'Which grape and how much of it is {", ".join(map(repr, unclear))}? Give each as "60 % Merlot", or the'
            " name alone when the share is not known."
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
