"""What somebody said and no part of the answer goes by, in their own words, so that they hear it: every word either changes
something or is told here."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from .. import settings
from . import clean, config, plain_words, quoted
from .asked import one_kind, sums
from .liking import Places
from .liking import read as read_liking
from .wishes import split_price, words_of

_ENDS = re.compile(r"[;!?\n]+|[.,](?!\d)|\s[-–—]+\s")
_JOINTS = re.compile(r"\b(?:and|but)\b", re.IGNORECASE)
_A_NAME = r"[A-ZÀ-Þ][\w'’-]+(?:\s+[A-ZÀ-Þ][\w'’-]+)*"
_BY_OR_FROM = re.compile(rf"\b(by|from)\s+({_A_NAME})")
_NAMES = re.compile(_A_NAME)
# What the ontology lists as said around a wish, a refusal, a price or a number. A better bottle is told with the numbers.
_AROUND = (
    *("around_a_wish", "refusals", "passed_over", "for_the_case", "amounts", "a_few", "a_better_one"),
    *(
        "nothing_else",
        "nothing_else_right_before",
        "nothing_else_all",
        "cues",
        "wine_words",
        "degrees",
        "joining",
    ),
)
_OF_A_PRICE = ("under", "over", "or_less", "dollars", "other_currencies", "vague")
_SUM = re.compile(r"[$€£]\s*\d")


def left_over(
    places: Places, text: str, makers_in: Callable[[str], Sequence[str]], *, is_complaint: bool = False
) -> list[str]:
    """Each run of words in which nothing was understood, the names behind a "by" or a "from" that are on no record, and the
    single words that say nothing here beside those that do."""

    def is_a_maker(name: str) -> bool:
        return bool(makers_in(name))

    found, names = [], [*_unknown_names(places, text, is_a_maker), *_unknown_makers(places, text, is_a_maker)]
    for sentence in _ENDS.split(text):
        run: list[str] = []
        for part in (*_JOINTS.split(sentence), ""):
            if part.strip() and not _says_something(places, part, is_a_maker, is_complaint=is_complaint):
                run.append(part.strip())
                continue
            found += [quoted(" and ".join(run), 120)] if _asks_for_something(" ".join(run)) else []
            run = []
            for word in _unread(places, part, makers_in(part), is_complaint=is_complaint):
                if not any(word in told for told in names):
                    found.append(f"{quoted(clean(part.strip(), 80))}: nothing here goes by “{word}”")
    return [*found, *names]


def _unread(places: Places, part: str, makers: Sequence[str], *, is_complaint: bool) -> list[str]:
    """The "organic" of "organic crisp whites"."""
    liking, _ = read_liking(places, *((None, part) if is_complaint else (part, None)))
    said, file = liking.less if is_complaint else liking.likes, settings.ontology("wine_wishes")
    around = {w for key in _AROUND for w in _words_in(file[key])}
    around |= {w for key in _OF_A_PRICE for w in _words_in(file["price"][key])}
    known = {*around, *config()["matching"]["generic_words"], *(w for m in makers for w in plain_words(m))}
    unread = {w for w in said.others - known if not w.isdigit()}
    return [clean(w.strip(".,()\"'"), 40) for w in part.split() if not unread.isdisjoint(words_of(w))]


def _words_in(listed: Any) -> Iterator[str]:
    """Of all phrases in a part of the ontology."""
    if isinstance(listed, str):
        yield from listed.split()
    elif not isinstance(listed, (int, float)):
        for one in listed.values() if isinstance(listed, dict) else listed:
            yield from _words_in(one)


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
