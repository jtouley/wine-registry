"""The order in which bottles are named, one step after the other: what suits the food, then their taste, then what is running
out. A step speaks only where all before it find two bottles equal. It gives a number, the higher the sooner, or None for no
opinion. A step that isn't built yet has none, so it changes nothing (issue #164)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import FAIR, GOOD, POOR, VERY_GOOD, fit_of

Candidate = Mapping[str, Any]  # a bottle as pairing.py judged it
Step = Callable[[Candidate], float | None]
_TIERS = (POOR, FAIR, GOOD, VERY_GOOD)


def suits_the_food(bottle: Candidate) -> float:
    """By the words an answer uses, so two that are both "a good match" suit equally. Without a dish, by the taste asked for."""
    return _TIERS.index(fit_of(bottle["_points"]))


def their_taste(bottle: Candidate) -> float:
    return float(bottle["_taste"])


def running_out(bottle: Candidate) -> float:
    return float(bottle["_due"])


# --- not built yet --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Disagreement:
    """Step 2 (#161): an axis on which the grape and the place say different things of a wine."""

    axis: str
    by_grape: float
    by_place: float


def grape_beside_place(bottle: Candidate) -> float | None:
    """Step 2 (#161): the grape counts beside the place, and a Disagreement is said. It needs each quality of a wine by its
    source, a table of the build (#135)."""
    return None


def disagreements(bottle: Candidate) -> Sequence[Disagreement]:
    """Step 2 (#161): where the grape and the place of this wine differ."""
    raise NotImplementedError("#161")


def fat_and_tannin(bottle: Candidate) -> float | None:
    """Step 3 (#130): fat softens tannin but never cancels it."""
    return None


@dataclass(frozen=True)
class Remark:
    """Step 4 (#164): one thing they said. A general one is the prior, one of a single wine (`wine_id`) updates it."""

    words: str
    liking: float  # -1 to 1
    traits: Mapping[str, float]
    wine_id: str | None = None


@dataclass(frozen=True)
class Preference:
    """Step 4 (#164): how much they would like a wine, how unsure that is, and the words of theirs that cause it."""

    liking: float
    uncertainty: float
    cause: str


def predict_preference(remarks: Sequence[Remark], traits: Mapping[str, float]) -> Preference:
    """Step 4 (#164): Bayesian linear regression in closed form, on their remarks (fct_taste_aspects), fitted at question time.
    What was known at an earlier day needs the history of preferences (#135)."""
    raise NotImplementedError("#164, step 4")


def preference_model(bottle: Candidate) -> float | None:
    """Step 4 (#164): orders by predict_preference."""
    return None


STEPS: tuple[Step, ...] = (
    suits_the_food,
    grape_beside_place,
    fat_and_tannin,
    their_taste,
    preference_model,
    running_out,
)


@dataclass(frozen=True)
class Buying:
    """Step 5 (#164, #69): a kind of wine to buy, its makers by the learned average, and why in their words."""

    grape_id: str | None
    appellation_id: str | None
    makers: Sequence[str]
    because: str


def what_to_buy(remarks: Sequence[Remark], limit: int) -> Sequence[Buying]:
    """Step 5 (#164, #69): kinds from the preference model, makers from the learned average, a table still to come (#135)."""
    raise NotImplementedError("#69")


def key(bottle: Candidate) -> tuple[float, ...]:
    """For sorting, the first to name first."""
    return tuple(-(step(bottle) or 0.0) for step in STEPS)
