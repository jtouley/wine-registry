"""A reading said back in plain words: no scale, no score, and their own words where they used one."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .. import ontology, settings
from . import names

# How a feeling about a wine as a whole is said. Without a strength of its own, the plain one is taken.
_WHOLE = {
    ("liked", "slight"): "you quite liked {it}",
    ("liked", "plain"): "you liked {it}",
    ("liked", "strong"): "you loved {it}",
    ("liked", "favourite"): "{it} is your favourite so far",
    ("disliked", "slight"): "you didn't much like {it}",
    ("disliked", "plain"): "you didn't like {it}",
    ("disliked", "strong"): "you want no more of {it}",
    ("mixed", "plain"): "{it} was all right, no more than that",
    ("unsure", "plain"): "you're not sure about {it}",
}
# The same about one thing, by feeling and amount. {it} is the thing.
_THING = {
    ("liked", None): "you like {it}",
    ("liked", "a_lot"): "you like plenty of {it}",
    ("liked", "a_little"): "you like little {it}",
    ("disliked", None): "{it} is not for you",
    ("disliked", "a_lot"): "too much {it} for you",
    ("disliked", "a_little"): "you'd like more {it}",
    ("mixed", None): "you're in two minds about {it}",
    ("unsure", None): "you're not sure about {it}",
}
# And how a wine can be, by a tasting word or a style: "sweet", "crisp".
_BEING = {
    ("liked", "a_lot"): "you like it very {it}",
    ("liked", "a_little"): "you like it not too {it}",
    ("disliked", "a_lot"): "too {it} for you",
    ("disliked", "a_little"): "not {it} enough for you",
}
_COMPARED = {"a_lot": "more {it} than {than}", "a_little": "less {it} than {than}"}


def noted(rows: Sequence[Mapping[str, Any]]) -> str:
    """One short line about a reading, for the person to agree with or take back."""
    said = [phrase(row) for row in rows if row["aspect_kind"] != "nothing"]
    return f"Noted: {'; '.join(said)}." if said else "Noted, in your words."


def phrase(row: Mapping[str, Any]) -> str:
    if row["aspect_kind"] == "whole":
        return _whole(row)
    if row["than"]:
        return _compared(row)
    key = (row["feeling"], row["amount"])
    if row["aspect_kind"] in ("word", "style") and key in _BEING:
        return _BEING[key].format(it=thing(row).removesuffix(" wine"))
    return (_THING.get(key) or _THING[row["feeling"], None]).format(it=thing(row))


def _whole(row: Mapping[str, Any]) -> str:
    it = f"“{row['term']}”" if row["term"] else "it"
    if row["than"]:
        return f"you liked {it} {'more' if row['amount'] == 'a_lot' else 'less'} than {row['than']}"
    return (_WHOLE.get((row["feeling"], row["strength"])) or _WHOLE[row["feeling"], "plain"]).format(it=it)


def _compared(row: Mapping[str, Any]) -> str:
    said = _COMPARED[row["amount"]].format(it=thing(row), than=row["than"])
    if row["feeling"] == "disliked":
        return f"{said}, and you'd want {'less' if row['amount'] == 'a_lot' else 'more'}"
    return f"{said}, which you like" if row["feeling"] == "liked" else said


def thing(row: Mapping[str, Any]) -> str:
    """What an aspect is called to a person. A name that was not spelled like that in their words shows what it came from."""
    kind, term = row["aspect_kind"], str(row["term"])
    if kind == "axis":
        return str(settings.ontology("taste_words")["axes"][term]["name"])
    if kind == "style":
        return {"rose": "rosé"}.get(term, term.replace("_", "-")) + " wine"
    if kind in ("grape", "place"):
        heard = row["heard"]
        came_from = f" (from “{heard}”)" if heard and not names.is_spelled(kind, term, heard) else ""
        return ontology.name(kind, term) + came_from
    return {"dish": f"it with {term}", "occasion": f"it for {term}"}.get(kind, f"“{term}”")
