"""Whether the years and numbers that an assistant brings stand in the words it copied from the page.

Whoever reads a page can slip: take this year for a "now" written long ago, or make up a last year that nobody gave. The
page isn't here to look at, only its words are, so a number that they neither show nor count is refused.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import cache
from typing import Any

from .. import ontology, settings

_YEAR = re.compile(r"(?<!\d)(?:19|2[01])\d\d(?!\d)")
_SHORT_YEAR = re.compile(r"['’‘](\d\d)(?!\d)")
_REST_OF_A_RANGE = re.compile(r"(?<!\d)(?:(19|2[01])\d\d|['’‘]\d\d)\s?[-–—/]\s?(\d\d)(?!\d)")  # noqa: RUF001


def years_printed(words: str) -> set[int]:
    """The years that stand there, also those of "2026-34" and "'26-'34"."""
    short = [("", year) for year in _SHORT_YEAR.findall(words)] + _REST_OF_A_RANGE.findall(words)
    whole = {int((century or ("19" if year >= "60" else "20")) + year) for century, year in short}
    return whole | {int(year) for year in _YEAR.findall(words)}


def refuse_a_number_unsaid(words: str, numbers: Iterable[float]) -> None:
    """Alcohol and shares are figures on every page, with a point or a comma."""
    there = {float(number.replace(",", ".")) for number in re.findall(r"\d+(?:[.,]\d+)?", words)}
    if unsaid := [f"{number:g}" for number in numbers if number not in there]:
        raise ValueError(
            f"The words in quote don't have {' and '.join(unsaid)}. Copy the few words of the page with the numbers into quote."
            " What has no room there is brought as one more entry with the same address."
        )


def refuse_years_unsaid(window: Mapping[str, Any], words: str, written_in: int | None) -> bool:
    """Raises for a year of the window that the words neither print nor count from the day of the page or from the vintage.
    Returns whether one was counted."""
    said, counted = {*ontology.normalise(words).split()}, _counted(words)
    from_now = bool(said & _listed("now"))
    if "first_after" in window:
        if from_now and not said & _listed("vintage"):
            raise ValueError(
                "These words count from the day the page was written, not from the vintage: give first_year and last_year."
            )
        _refuse_unsaid({window["first_after"], window["last_after"]} - counted)
        return False
    unprinted = {window["first_year"], window["last_year"]} - years_printed(words)
    if unprinted and written_in is None:
        raise ValueError(
            f'The words in quote don\'t have {_listed_out(unprinted)}, and the page has no day to count from: "now" on a page'
            " without a day is no year. Leave the window out, keep the words in quote, and say so to the person."
        )
    from_the_day = (
        {written_in + years for years in counted | ({0} if from_now else set())} if written_in else set()
    )
    _refuse_unsaid(unprinted - from_the_day)
    return bool(unprinted)


def _refuse_unsaid(years: set[int]) -> None:
    if years:
        raise ValueError(
            f"The words in quote neither have {_listed_out(years)} nor count to it. Copy the page's words with the years into"
            " quote. When the page gives only one end, or none, there is no window: leave it out, and say so to the person."
        )


def _listed_out(years: set[int]) -> str:
    return " and ".join(map(str, sorted(years)))


def _counted(words: str) -> set[int]:
    """The numbers of years in the words: "4-5", "ten", "two decades"."""
    said = ontology.normalise(words).split()
    numbers = {int(word) for word in said if word.isdecimal() and len(word) < 4}
    numbers |= {number for number, written in _numbers().items() if written & {*said}}
    return numbers | {10 * n for n in (numbers | {1}) if _listed("decades") & {*said}}


@cache
def _listed(kind: str) -> frozenset[str]:
    return frozenset(map(ontology.normalise, settings.ontology("window_words")[kind]))


@cache
def _numbers() -> dict[int, frozenset[str]]:
    written = settings.ontology("window_words")["numbers"]
    return {number: frozenset(map(ontology.normalise, words)) for number, words in written.items()}
