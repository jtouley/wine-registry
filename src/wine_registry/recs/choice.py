"""Which bottle of a shelf to take: the order of the verdicts, and in words what sets each apart from the best."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import config, explain


@dataclass
class Judged:
    """A row of contracts/shelf_verdicts without its rank, and the axes behind it."""

    verdict: dict[str, Any]
    axes: Mapping[str, float | None] = field(default_factory=dict)


def choose(judged: Sequence[Judged]) -> tuple[list[dict[str, Any]], dict[str, str] | None]:
    """The verdicts, best first, each with what sets it apart from the best buy; and the best buy, with why.

    The verdict goes first, then the fit. Of wines that fit about equally well, the one that is cheapest for what it is.
    """
    ranked: list[Judged] = []
    for verdict in config()["shelf"]["order"]:
        left = [j for j in judged if j.verdict["verdict"] == verdict]
        while left:
            ranked.append(left.pop(left.index(_best(left))))
    if not ranked or ranked[0].verdict["verdict"] != "BUY":
        return [j.verdict for j in ranked], None
    best, *others = ranked
    for other in others:
        if other.verdict["fit"] is not None:
            apart = _apart(best, other)
            other.verdict["reasons"].append(f"Against {best.verdict['label']}, the best buy here: {apart}.")
    return [j.verdict for j in ranked], {"label": best.verdict["label"], "why": _why(best, others)}


def _best(left: Sequence[Judged]) -> Judged:
    closest = max(j.verdict["fit"] or 0.0 for j in left)
    near = [j for j in left if (j.verdict["fit"] or 0.0) > closest - config()["shelf"]["fit_apart"]]
    return min(near, key=lambda j: (_for_what_it_is(j), j.verdict["shelf_price_usd"] or 0.0))


def _for_what_it_is(judged: Judged) -> float:
    """The price as a multiple of the usual one; 1 when either is not known."""
    tag, usual = judged.verdict["shelf_price_usd"], judged.verdict["typical_price_usd"]
    return round(tag / usual, 1) if tag and usual else 1.0


def _apart(best: Judged, other: Judged) -> str:
    """How `other` differs from `best`: fit, the largest difference in taste, price."""
    gap = best.verdict["fit"] - other.verdict["fit"]
    far = config()["shelf"]["fit_apart"]
    fit = (
        "further from your palate"
        if gap >= far
        else "closer to your palate"
        if gap <= -far
        else "it fits as well"
    )
    said = [f"{fit} ({other.verdict['fit']:.2f} against {best.verdict['fit']:.2f})"]
    said.append(explain(best.axes, other.axes)[1] or "much the same style")
    tags = best.verdict["shelf_price_usd"], other.verdict["shelf_price_usd"]
    if None not in tags:
        dearer = tags[1] - tags[0]
        said.append(
            f"${abs(dearer):.2f} {'dearer' if dearer > 0 else 'cheaper'}" if dearer else "the same price"
        )
    return ", ".join(said)


def _why(best: Judged, others: Sequence[Judged]) -> str:
    said = [best.verdict["reasons"][0]]
    tag, usual = best.verdict["shelf_price_usd"], best.verdict["typical_price_usd"]
    if usual:
        said.append(f"${tag:.2f} against a usual ${usual:.2f}.")
    rival = next((o for o in others if o.verdict["verdict"] == "BUY"), None)
    if rival:
        said.append(f"The next, {rival.verdict['label']}: {_apart(best, rival)}.")
        if _for_what_it_is(best) < _for_what_it_is(rival):
            said.append("It costs less than the next for what it is.")
    return " ".join(said)
