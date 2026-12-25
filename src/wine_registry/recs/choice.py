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
    what wines of its place cost. `is_undecided` when it may break a limit of theirs, and nobody can tell from what is known.
    `let_down` is what they said of it, when they don't want it again. `price_for_750` is what the tag comes to for 750 ml."""

    verdict: dict[str, Any]
    points: float | None = None
    times: float | None = None
    is_far_above: bool = False
    is_undecided: bool = False
    let_down: str | None = None
    price_for_750: float | None = None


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
            j.price_for_750 or last,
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
    """Those they said they don't want again, and those the tag speaks against, a line each, the worst first."""
    again = [f"{quoted(j.verdict['label'])}: {j.let_down}" for j in ranked if j.let_down]
    dear = [j for j in ranked if j.verdict["verdict"] == "OVERPRICED" and not any(j is p for p in picked)]
    worst = sorted(dear, key=lambda j: -(j.times or 0))[: config()["shelf"]["few"]]
    return again + [f"{quoted(j.verdict['label'])}: {_first_about_the_price(j)}" for j in worst]


def _first_about_the_price(judged: Judged) -> str:
    return next(r for r in judged.verdict["reasons"] if r.startswith("$"))


def best_buy(ranked: Sequence[Judged]) -> dict[str, str] | None:
    """The one to take, with why; None when nothing speaks for any."""
    if not ranked or ranked[0].verdict["verdict"] != "BUY":
        return None
    best, *others = ranked
    why = " ".join(best.verdict["reasons"][:2])
    rival = next((o for o in others if o.verdict["verdict"] == "BUY"), None)
    if rival:
        why += f" Next: {quoted(rival.verdict['label'])}{_dearer(best, rival)}."
    return {"label": best.verdict["label"], "why": why}


def _dearer(best: Judged, other: Judged) -> str:
    """Of two bottles of 750 ml: beside a half bottle the difference says nothing."""
    prices = [j.verdict["shelf_price_usd"] for j in (best, other)]
    if None in prices or prices != [j.price_for_750 for j in (best, other)]:
        return ""
    apart = prices[1] - prices[0]
    return f", ${abs(apart):.2f} {'dearer' if apart > 0 else 'cheaper'}" if apart else ", at the same price"
