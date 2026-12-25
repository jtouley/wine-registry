"""What somebody said and no part of the answer goes by, in their own words, so that they hear it."""

from __future__ import annotations

import re
from collections.abc import Callable

from .. import settings
from . import clean, quoted
from .asked import one_kind, sums
from .liking import Places
from .liking import read as read_liking
from .wishes import split_price, words_of

_ENDS = re.compile(r"[;!?\n]+|[.,](?!\d)|\s[-–—]+\s")
_JOINTS = re.compile(r"\b(?:and|but)\b", re.IGNORECASE)
_A_NAME = r"[A-ZÀ-Þ][\w'’-]+(?:\s+[A-ZÀ-Þ][\w'’-]+)*"
_BY_OR_FROM = re.compile(rf"\b(by|from)\s+({_A_NAME})")
_NAMES = re.compile(_A_NAME)
_SUM = re.compile(r"[$€£]\s*\d")


def left_over(
    places: Places, text: str, is_a_maker: Callable[[str], bool], *, is_complaint: bool = False
) -> list[str]:
    """Each run of words in which nothing was understood, and the names behind a "by" or a "from" that are on no record."""
    found = []
    for sentence in _ENDS.split(text):
        run: list[str] = []
        for part in (*_JOINTS.split(sentence), ""):
            if part.strip() and not _says_something(places, part, is_a_maker, is_complaint=is_complaint):
                run.append(part.strip())
            else:
                found += [quoted(" and ".join(run), 120)] if _asks_for_something(" ".join(run)) else []
                run = []
    return [*found, *_unknown_names(places, text, is_a_maker), *_unknown_makers(places, text, is_a_maker)]


def _says_something(
    places: Places, part: str, is_a_maker: Callable[[str], bool], *, is_complaint: bool
) -> bool:
    liking, _ = read_liking(places, *((None, part) if is_complaint else (part, None)))
    said = liking.less if is_complaint else liking.likes
    return bool(
        said.named
        or said.refused
        or said.wishes
        or said.wishes.unclear
        or said.qualities
        or any(split_price(part)[1:])
        or any(sums(part))
        or is_a_maker(part)
    )


def _asks_for_something(text: str) -> bool:
    """Whether a word is in it beside those that people say around a wish, or a sum."""
    file = settings.ontology("wine_wishes")
    words = {w for w in words_of(text) if w != "," and not w.isdigit()}
    if any(p in text.lower() for p in file["a_better_one"]):
        return False  # that is named with the numbers
    return bool(_SUM.search(text)) or not words <= {*file["around_a_wish"]}


def _unknown_names(places: Places, text: str, is_a_maker: Callable[[str], bool]) -> list[str]:
    """ "Chablis by Rosalba", "something from Croatia"."""
    around, found = settings.ontology("wine_wishes")["around_a_wish"], []
    for word, name in _BY_OR_FROM.findall(text):
        words = name.split()
        starts = (" ".join(words[:n]) for n in range(1, len(words) + 1))
        if words[0].lower() in around or is_a_maker(name) or any(one_kind(s, places) for s in starts):
            continue
        what = "maker" if word.lower() == "by" else "place or maker"
        found.append(f"{quoted(clean(name, 60))}: no {what} of that name is on record here")
    return found


def _unknown_makers(places: Places, text: str, is_a_maker: Callable[[str], bool]) -> list[str]:
    """The Fringuello of "the Fringuello Langhe Rosso was great"."""
    found = []
    for run in _NAMES.finditer(text):
        words = run[0].split()
        for at in range(len(words)):
            rest = [" ".join(words[at:end]) for end in range(at + 1, len(words) + 1)]
            if not any(one_kind(name, places) for name in rest):
                continue
            name = " ".join(words[:at])
            if name and not _is_understood(places, name, is_a_maker):
                found.append(f"{quoted(clean(name, 60))}: nothing on record here goes by that name")
            break
    return found


def _is_understood(places: Places, name: str, is_a_maker: Callable[[str], bool]) -> bool:
    around = settings.ontology("wine_wishes")["around_a_wish"]
    return {*name.lower().split()} <= {*around} or _says_something(
        places, name, is_a_maker, is_complaint=False
    )
