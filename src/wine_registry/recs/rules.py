"""How well a wine suits a dish: the traits of the dish against the rules of ontology/food_pairing_rules.yaml."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .. import settings
from . import config
from .dish import CATEGORIES, Dish, nothing
from .wishes import Taste


@dataclass
class Score:
    points: float  # 0 to 100, before the bottle's own adjustments
    reasons: list[str]
    cautions: list[str]


def _strength(rule: Mapping[str, Any], dish: Dish) -> tuple[float, str]:
    """How much a rule applies, 0 to 1, and the word of the dish that makes it apply."""
    if "when" not in rule:  # a wish holds whatever the dish
        return 1.0, ""
    strength, source = _how_much(rule["when"], dish)
    return strength * (1 - _how_much(rule.get("unless", {}), dish)[0]), source


def _how_much(conditions: Mapping[str, Any], dish: Dish) -> tuple[float, str]:
    """The strongest of the conditions, and the word of the dish behind it."""
    best, source = 0.0, ""
    for trait, wanted in conditions.items():
        if trait in CATEGORIES:
            strength = 1.0 if dish.categories[trait] in wanted else 0.0
        else:
            value = dish.attributes[trait]
            start, full = wanted
            strength = 0.0 if value is None else min(max((value - start) / (full - start), 0.0), 1.0)
        if strength > best:
            best, source = strength, dish.sources.get(trait, "dish")
    return best, source


def _match(rule: Mapping[str, Any], wine: Mapping[str, Any], dish: Dish) -> float | None:
    """From +1, what the rule hopes for, to -1; None when the wine's value is not known."""
    value = wine.get(rule["wine"])  # whether a grape to buy is made sparkling is not on record
    if value is None:
        return None
    if "one_of" in rule:
        return 1.0 if value in rule["one_of"] else -1.0
    if "than" in rule:
        value -= dish.attributes[rule["than"]] or 0.0
    elif "near" in rule:
        near = rule["near"]
        value = abs(value - ((dish.attributes[near] or 0.0) if isinstance(near, str) else near))
    share = (value - rule["best"]) / (rule["worst"] - rule["best"])
    return 1 - 2 * min(max(share, 0.0), 1.0)


def score_of(wine: Mapping[str, Any], dish: Dish, tastes: Sequence[Taste]) -> Score | None:
    """The weighted mean of the rules' matches; None when too little is known about the wine."""
    file, limits = settings.ontology("food_pairing_rules"), config()["pairing"]
    wine = {**wine, "sweetness": file["sweetness_scale"][wine.get("sweetness") or "dry"]}
    total = weight = missing = 0.0
    effects: list[tuple[float, float, str, str]] = []
    for rule in [*file["rules"], *map(_wish_rule, tastes)]:
        strength, source = _strength(rule, dish)
        if not strength:
            continue
        match, share = _match(rule, wine, dish), rule["weight"] * strength
        if match is None:
            missing += share
            continue
        if (rule.get("bonus") and match <= 0) or (rule.get("penalty") and match >= 0):
            continue
        total, weight = total + share * match, weight + share
        text = rule["for"] if match > 0 else rule["against"]
        effects.append((share * match, match, rule["wine"], _sentence(text, source)))
    if weight == 0 or weight < limits["min_known"] * (weight + missing):
        return None
    reasons, cautions = _strongest(effects, limits["reason_from"])
    return Score(50 + 50 * total / (weight + limits["prior_weight"]), reasons[:3], cautions[:2])


def how_met(taste: Taste, wine: Mapping[str, Any]) -> float:
    """From +1, all that was asked for, to -1; 0 when it is not known."""
    return _match(_wish_rule(taste), wine, nothing()) or 0.0


def _wish_rule(taste: Taste) -> dict[str, Any]:
    """A taste that was asked for, as a rule beside those of the dish."""
    wanted = settings.ontology("wine_wishes")["wanted"]
    best, worst = wanted[taste.end]
    return {
        "wine": taste.axis,
        "best": best,
        "worst": worst,
        "weight": wanted["weight"],
        "for": f"as you asked: {taste.said}",
        "against": f'you asked for "{taste.said}", which this hardly is',
    }


def for_all(wine: Mapping[str, Any], dishes: Sequence[Dish], tastes: Sequence[Taste]) -> Score | None:
    """One wine for several dishes is as good as it is for the one it suits least."""
    scores = [score_of(wine, dish, tastes) for dish in dishes]
    known = [s for s in scores if s]
    if not known or len(known) < len(scores):
        return None
    each = 3 if len(known) == 1 else 2
    return Score(
        min(s.points for s in known),
        list(dict.fromkeys(r for s in known for r in s.reasons[:each])),
        list(dict.fromkeys(c for s in known for c in s.cautions[:each])),
    )


def tells_nothing(dish: Dish) -> bool:
    """Whether no rule has anything to say about it."""
    return not any(_strength(rule, dish)[0] for rule in settings.ontology("food_pairing_rules")["rules"])


def _sentence(text: str, source: str) -> str:
    text = text.replace("{source}", source)
    return text[0].upper() + text[1:]


def _strongest(effects: list[tuple[float, float, str, str]], least: float) -> tuple[list[str], list[str]]:
    """The sentences for the wine and those against it, what weighed most first. One for each property of it: tannin that
    grips the beef isn't harsh with it as well."""
    kept: dict[str, tuple[float, str]] = {}
    for effect, match, column, text in sorted(effects, key=lambda e: -abs(e[0])):
        if abs(match) >= least:
            kept.setdefault(column, (effect, text))
    return [t for e, t in kept.values() if e > 0], [t for e, t in kept.values() if e < 0]
