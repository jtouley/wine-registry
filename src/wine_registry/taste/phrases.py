"""A reading said back in plain words: no scale, no score, and their own words where they used one.

The line is how a wrong reading comes to light, so it says all that counts later: which wine, whose taste, whether it was a
wish or an opinion, how strongly, against what it was compared, and who put it so when it wasn't them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .. import ontology, settings
from . import names, vocabulary

_WHOSE = {"someone_else": "as someone else's taste, not yours", "dish": "for that dish or occasion only"}
_KIND = {
    "request": "as a wish for this time",
    "choice": "from what you picked",
    "refusal": "from what you turned down",
}
# How strongly a thing is said, by the place it has in a sentence.
_DEGREES = {
    "slight": {
        "like": "quite like",
        "want": "wouldn't mind",
        "refuse": "would rather not have",
        "not": "not quite",
    }
    | {"nearly": "quite ", "by": "a bit "},
    "plain": {"like": "like", "want": "want", "refuse": "don't want", "not": "not", "nearly": "", "by": ""},
    "strong": {"like": "love", "want": "really want", "refuse": "really don't want", "not": "not at all"}
    | {"nearly": "nearly ", "by": "far "},
}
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
    ("let_down", "slight"): "{it} let you down a little",
    ("let_down", "plain"): "{it} let you down",
    ("let_down", "strong"): "{it} let you down badly",
    ("unsure", "plain"): "you're not sure about {it}",
}
# The same where they have not drunk it yet.
_NOT_YET = {
    ("request", "liked"): "you {want} {it}",
    ("request", "disliked"): "you {refuse} {it}",
    ("choice", "liked"): "you picked {it}",
    ("refusal", "disliked"): "you turned {it} down",
}
_WHOLE_COMPARED = {
    ("liked", "a_lot"): "you liked {it} {by}more than {than}",
    ("liked", "a_little"): "you liked {it}, though {by}less than {than}",
    ("disliked", "a_little"): "you didn't like {it}, and {than} was {by}better",
    ("mixed", "a_lot"): "{it} was all right, and {by}better than {than}",
    ("mixed", "a_little"): "{it} was all right, but {than} was {by}better",
    ("unsure", "a_lot"): "you're not sure whether you liked {it} more than {than}",
    ("unsure", "a_little"): "you're not sure whether you liked {it} less than {than}",
}
# The same about one thing, by feeling and amount. {it} is the thing.
_THING = {
    ("liked", None): "you {like} {it}",
    ("liked", "a_lot"): "you {like} plenty of {it}",
    ("liked", "a_little"): "you {like} little {it}",
    ("disliked", None): "{it} is {not} for you",
    ("disliked", "a_lot"): "{by}too much {it} for you",
    ("disliked", "a_little"): "you'd like {by}more {it}",
    ("mixed", None): "you're in two minds about {it}",
    ("unsure", None): "you're not sure about {it}",
    ("let_down", None): "you had hoped for more from {it}",
}
_WISHED = {
    ("liked", None): "you {want} {it}",
    ("liked", "a_lot"): "you {want} plenty of {it}",
    ("liked", "a_little"): "you {want} little {it}",
    ("disliked", None): "you {refuse} {it}",
    ("disliked", "a_lot"): "you {refuse} too much {it}",
    ("disliked", "a_little"): "you want {by}more {it}",
}
# And how a wine can be, by a tasting word or a style: "sweet", "crisp".
_BEING = {
    ("liked", "a_lot"): "you {like} it very {it}",
    ("liked", "a_little"): "you {like} it not too {it}",
    ("disliked", "a_lot"): "{by}too {it} for you",
    ("disliked", "a_little"): "not {nearly}{it} enough for you",
}
_WISHED_BEING = {
    ("liked", "a_lot"): "you {want} it very {it}",
    ("liked", "a_little"): "you {want} it not too {it}",
    ("disliked", "a_lot"): "you {refuse} it too {it}",
    ("disliked", "a_little"): "you want it {it} enough",
}
_COMPARED = {
    "liked": "{more} {it} than {than}, which you {like}",
    "disliked": "{more} {it} than {than}, and you'd want {other}",
    "mixed": "{more} {it} than {than}, and you're in two minds about that",
    "unsure": "{more} {it} than {than}, and you're not sure about that",
}


def noted(
    rows: Sequence[Mapping[str, Any]],
    *,
    kind: str = "opinion",
    meant_for: str = "themselves",
    about: str | None = None,
    said_by: str | None = None,
) -> str:
    """One short line about a reading, for the person to agree with or take back, and at most one short question: about a
    name that only sounds like what they said."""
    said = [
        phrase(row, kind, meant_for) for row in rows if row["aspect_kind"] != "nothing" and _is_known(row)
    ]
    asked = next((row for row in rows if row["name_is"] == names.TO_CONFIRM), None)
    about = f"on {about}" if about else None
    from_whom = f"as {said_by} put it, not yet from you" if said_by else None
    how = ", ".join(filter(None, (about, _KIND.get(kind), _WHOSE.get(meant_for), from_whom)))
    line = f"Noted{how and f' {how}'}: {'; '.join(said)}." if said else ""
    question = f"Did you mean {ontology.name(asked['aspect_kind'], asked['term'])}?" if asked else ""
    return " ".join(filter(None, (line, question))) or "Noted, in your words."


def _is_known(row: Mapping[str, Any]) -> bool:
    return row["name_is"] is None or row["name_is"] in names.COUNT


def phrase(row: Mapping[str, Any], kind: str = "opinion", meant_for: str = "themselves") -> str:
    """What one aspect says. A term that they did not say like that shows what it came from."""
    return _in_words(row, kind, meant_for) + _came_from(row)


def _in_words(
    row: Mapping[str, Any], kind: str = "opinion", meant_for: str = "themselves", subject: str = "it"
) -> str:
    """`subject` is the wine or the winery, where that isn't clear from what went before."""
    said, it = _whole(row, kind, subject) if row["aspect_kind"] == "whole" else _thing(row, kind)
    if meant_for == "someone_else":
        for you, they in ((r"\b(for|let) you\b", r"\1 them"), (r"\byour\b", "their"), (r"\byou\b", "they")):
            said = re.sub(you, they, said)
    more, other = ("more", "less") if row["amount"] == "a_lot" else ("less", "more")
    degree = _DEGREES.get(row["strength"], _DEGREES["plain"])
    return said.format(it=it, than=row["than"], more=more, other=other, **degree)


def _whole(row: Mapping[str, Any], kind: str, subject: str) -> tuple[str, str]:
    feeling, strength = row["feeling"], row["strength"]
    if row["than"]:
        said = _WHOLE_COMPARED[feeling, row["amount"]]
    else:
        said = _NOT_YET.get((kind, feeling)) or _WHOLE.get((feeling, strength)) or _WHOLE[feeling, "plain"]
    return said, f"“{row['term']}”" if row["term"] else subject


def _thing(row: Mapping[str, Any], kind: str) -> tuple[str, str]:
    key, it, wished = (row["feeling"], row["amount"]), thing(row), kind == "request"
    how = it.removesuffix(" wine")
    if row["than"]:
        return _COMPARED[row["feeling"]], how
    is_thing = row["term"] in settings.ontology("taste_words")["nouns"]
    if row["aspect_kind"] in ("word", "style") and key in _BEING and not is_thing:
        return (_WISHED_BEING if wished else _BEING)[key], how
    if row["strength"] == "favourite" and row["feeling"] == "liked":
        return "{it} is your favourite", it
    return (wished and _WISHED.get(key)) or _THING.get(key) or _THING[row["feeling"], None], it


def thing(row: Mapping[str, Any]) -> str:
    """What an aspect is called to a person."""
    kind, term = row["aspect_kind"], str(row["term"])
    if kind == "axis":
        return str(settings.ontology("taste_words")["axes"][term]["name"])
    if kind == "style":
        return {"rose": "rosé"}.get(term, term.replace("_", "-")) + " wine"
    if kind in ("grape", "place"):
        return ontology.name(kind, term)
    return {"dish": f"it with {term}", "occasion": f"it for {term}"}.get(kind, f"“{term}”")


def _came_from(row: Mapping[str, Any]) -> str:
    """Their words, where a name, a tasting word or a style is not in them."""
    kind, heard = row["aspect_kind"], row["heard"]
    if kind in ("grape", "place"):
        shown = heard if heard and not names.written(kind, row["term"], heard) else None
    else:
        shown = None if kind not in ("word", "style") or vocabulary.is_in_quote(row) else row["quote"]
    return f" (from “{shown}”)" if shown else ""


# --- why a wine goes with it --------------------------------------------------------------------------------------------

# What a wine shares with another that they spoke of.
_SHARED = {
    "winery": "It is by the winery of {it}",
    "place": "It is from the same area as {it}",
    "grape": "It is of the same grape as {it}",
}


def reason(
    about: str, side: int, speaks_for: bool, aspect: Mapping[str, Any], wine: Mapping[str, Any]
) -> str:
    """Why a wine goes with what they said or against it, with their words. `about` is the part of the wine: an axis, of
    which it has more than most (`side` 1) or less, or wine, winery, place, grape or style."""
    whole = aspect["aspect_kind"] == "whole"
    subject = "it" if wine.get("wine_id") in aspect["wine_ids"] else aspect["subject"] or "a wine"
    other = _likened(aspect, subject)
    if how := settings.ontology("taste_words")["axes"].get(about):
        kind = {"red": "a red", "white": "a white"}.get(wine["colour"], "its kind")
        alike = "like" if (aspect["direction"] > 0) == speaks_for else "unlike"
        # What it is like is mostly worked out from its label, so it is never said as a fact.
        shared = f"For {kind} it is probably {how['a_lot' if side > 0 else 'a_little']}"
        shared += f", {alike} {other}" if other else ""
    elif whole and other and aspect.get("about_kind") != "winery":
        shared = _SHARED[about].format(it=other)
    else:
        return _said(aspect, subject)
    return f"{shared}. {_said(aspect, 'that one' if whole and other else subject)}"


def _likened(aspect: Mapping[str, Any], subject: str) -> str | None:
    """The other wine, the grape or the place that they spoke of. A word for a taste says itself what it is about."""
    if subject == "it" or aspect["than"] or aspect["aspect_kind"] in ("axis", "word"):
        return None
    return subject if aspect["aspect_kind"] == "whole" else thing(aspect)


def _said(aspect: Mapping[str, Any], subject: str) -> str:
    if aspect["feeling"] == "chosen":
        told = f"you chose {subject} yourself"
    elif aspect["than"] and aspect["aspect_kind"] != "whole":
        told = f"{subject} is {_in_words(aspect)}"
    else:
        now = {**aspect, "strength": "strong"} if aspect["is_earlier_favourite"] else aspect
        told = _in_words(now, subject=subject)
    return f"{told[0].upper()}{told[1:]}: “{aspect['quote']}”."
