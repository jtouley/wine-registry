"""Kinds of wine like a given one: places and grapes that the ontology describes alike. No bottle, maker or price."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from .. import ontology, settings
from . import AXES, clean, config, cosine, explain, structure_vector
from .reference import Atlas, Limits, allows_sweetness, said_sweetness

NOTE = (
    "Kinds of wine to ask a shop for: places and grapes that the ontology describes alike. None is a bottle; there is no"
    " maker, no price and no review behind them."
)
_MOST_NAMES = 5  # of the places that share one style


def alike(
    found: Iterable[Mapping[str, Any]],
    axes: Mapping[str, float | None],
    structure: Sequence[float] | None,
    limits: Limits,
    atlas: Atlas,
    known: Collection[str],
    limit: int,
) -> list[dict[str, Any]]:
    """The styles closest to a wine, scored like the outside wines. Places and grapes with one style are one entry.

    `known` are the ids of the places and grapes to leave out.
    """
    nodes = {n["appellation_id"]: n for n in atlas.nodes}
    kinds: dict[tuple[str, str], dict[str, Any]] = {}
    for style in found:
        if style["id"] in known or not _fits(style, limits) or not _is_allowed(style, nodes, atlas):
            continue
        score = _score(style, axes, structure)
        if score is not None:
            same = (style["colour"], style["text_sha"] or style["id"])
            kinds.setdefault(same, {**style, "score": score, "names": []})["names"].append(style["name"])
    best = sorted(kinds.values(), key=lambda k: (-k["score"], k["names"][0]))[:limit]
    return [_described(kind, axes) for kind in best]


def _fits(style: Mapping[str, Any], limits: Limits) -> bool:
    return (
        limits.colour in (None, style["colour"])
        and limits.sparkling in (None, style["is_sparkling"])
        and allows_sweetness(limits.sweetness, said_sweetness(style["name"]))
    )


def _is_allowed(style: Mapping[str, Any], nodes: Mapping[str, Mapping[str, Any]], atlas: Atlas) -> bool:
    """Whether the names to keep to and to leave out let it pass. A region is no kind of wine: it holds many."""
    only, leave_out = atlas.grapes
    if style["scope"] == "grape":
        return style["id"] in only if only else style["id"] not in leave_out and atlas.allows(None, "")
    node = nodes[style["id"]]
    made_of = {g for g in node["grapes"] if _colours()[g] == style["colour"]} or set(node["grapes"])
    if node["level"] != "appellation" or (only and made_of.isdisjoint(only)):
        return False
    return not (made_of and made_of <= set(leave_out)) and atlas.allows(
        node["appellation_id"], ontology.normalise(f"{node['country']} {node['name']}")
    )


def _colours() -> dict[str, str]:
    return {g["id"]: g["colour"] for g in settings.ontology("grapes")["grapes"]}


def _score(
    style: Mapping[str, Any], axes: Mapping[str, float | None], structure: Sequence[float] | None
) -> float | None:
    """None when the style lacks what the wine is compared by."""
    weights, likeness = config()["weights"], style["likeness"]
    if structure is None:
        return likeness
    own = structure_vector(style)
    named = own and [v if axes.get(a) is not None else 0.0 for a, v in zip(AXES, own, strict=True)]
    shape = cosine(named, structure)
    if likeness is None or shape is None:
        return shape
    return (weights["structure"] * shape + weights["notes"] * likeness) / sum(weights.values())


def _described(kind: Mapping[str, Any], axes: Mapping[str, float | None]) -> dict[str, Any]:
    shared, differs = explain(axes, kind)
    names = [clean(n, 80) for n in dict.fromkeys(kind["names"])]
    return {
        "names": names[:_MOST_NAMES],
        "more_names": max(len(names) - _MOST_NAMES, 0),
        "colour": kind["colour"],
        "tastes_of": kind["style_text"],
        "score": round(kind["score"], 3),
        "alike": shared,
        "differs": differs,
    }
