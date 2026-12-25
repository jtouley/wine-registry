"""Which bottles of a shelf to show, in what order, and which one to take."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from . import config, quoted


@dataclass
class Judged:
    """A row of contracts/shelf_verdicts without its rank, and what gives the order: how near the wine comes to what they
    like, and the tag as a multiple of the usual price; None when it is not known. Without one, whether the tag is far above
    what wines of its place cost. `is_undecided` when it may break a limit of theirs, and nobody can tell from what is known."""

    verdict: dict[str, Any]
    points: float | None = None
    times: float | None = None
    is_far_above: bool = False
    is_undecided: bool = False


def in_order(judged: Iterable[Judged]) -> list[Judged]:
    """Best first: by the verdict, then by what they like, then by the price for what it is."""
    order = config()["shelf"]["order"]
    last = float("inf")

    def key(j: Judged) -> tuple[float, ...]:
        return (
            order.index(j.verdict["verdict"]),
            -round(j.points or 0),
            last if j.times is None else round(j.times, 1),
            j.is_far_above,
            j.verdict["shelf_price_usd"] or last,
        )

    return sorted(judged, key=key)


def the_few(ranked: Sequence[Judged]) -> list[Judged]:
    """The best few. Of a long list only those that something speaks for: the first of the others is first for no reason."""
    few = config()["shelf"]["few"]
    if len(ranked) <= few:
        return list(ranked)
    told = [
        j for j in ranked if j.verdict["verdict"] == "BUY" or (j.points and j.verdict["verdict"] == "UNSURE")
    ]
    return (told or [j for j in ranked if j.points])[:few]  # with nothing that suits, what comes nearest


def to_skip(ranked: Sequence[Judged], picked: Sequence[Judged]) -> list[str]:
    """Those the tag speaks against, a line each, the worst first."""
    dear = [j for j in ranked if j.verdict["verdict"] == "OVERPRICED" and not any(j is p for p in picked)]
    worst = sorted(dear, key=lambda j: -(j.times or 0))[: config()["shelf"]["few"]]
    return [f"{quoted(j.verdict['label'])}: {_first_about_the_price(j)}" for j in worst]


def _first_about_the_price(judged: Judged) -> str:
    return next(r for r in judged.verdict["reasons"] if r.startswith("$"))


def best_buy(ranked: Sequence[Judged]) -> dict[str, str] | None:
    """The one to take, with why; None when nothing speaks for any."""
    if not ranked or ranked[0].verdict["verdict"] != "BUY":
        return None
    best, *others = (j.verdict for j in ranked)
    why = " ".join(best["reasons"][:2])
    rival = next((o for o in others if o["verdict"] == "BUY"), None)
    if rival:
        why += f" Next: {quoted(rival['label'])}{_dearer(best, rival)}."
    return {"label": best["label"], "why": why}


def _dearer(best: dict[str, Any], other: dict[str, Any]) -> str:
    if None in (best["shelf_price_usd"], other["shelf_price_usd"]):
        return ""
    apart = other["shelf_price_usd"] - best["shelf_price_usd"]
    return f", ${abs(apart):.2f} {'dearer' if apart > 0 else 'cheaper'}" if apart else ", at the same price"
