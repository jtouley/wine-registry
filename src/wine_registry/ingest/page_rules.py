"""What a page has to say, and in what form, before it counts: the rules for one line of raw_web_facts.

They hold when a page is written (web.add_pages), and again for every line on record each time the tables are built (stage). So
a page that was kept before there was a rule counts for nothing once there is one. Its line stays as it is, and
mart_review_queue has the reason. Whether a page speaks of the wine on record, which can be corrected later, is not asked here
but by web.py, and in the tables by int_page_makers and int_page_fit.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from operator import itemgetter
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

import pyarrow as pa
import pyarrow.parquet as pq

from .. import contracts, ontology, settings
from ..contracts import given
from ..lake import Lake
from . import page_words

TABLE = "raw_web_facts"
COUNTS = ("this_wine", "any_vintage")  # what a page is about when its facts are this wine's
_ENDS = (("first_year", "last_year"), ("first_after", "last_after"))
_NAMED = {
    "stated_by": "the name of who gives the years, a person or a house",
    "producer": "who made the wine",
    "cuvee": "what the wine is called",
    "appellation_label": "a place",
    "grapes": "a grape",
}
_NOW = datetime.min  # stands for when a line was written, which no rule is about
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")


def stage(lake: Lake, staged: Path) -> None:
    """Write web_facts_refused.parquet: the lines on record that break a rule of today, each with the reason."""
    lines = {line["reading_id"]: line for line in sorted(lake.rows(TABLE), key=itemgetter("recorded_at"))}
    pages = [line for line in lines.values() if counts(line) and not line["taken_back"]]
    reasons = {line["reading_id"]: why_refused(line) for line in pages}
    refused = {reading_id: reason for reading_id, reason in reasons.items() if reason}
    columns = {"reading_id": [*refused], "reason": [*refused.values()]}
    table = pa.table({name: pa.array(values, pa.string()) for name, values in columns.items()})
    pq.write_table(table, staged / "web_facts_refused.parquet")


def why_refused(line: Mapping[str, Any]) -> str | None:
    """Which rule a line on record breaks, in the words for whoever brings such a page now."""
    said = given(line)
    try:
        said = checked(said)
        contracts.complete_row(
            TABLE, {c: said.get(c) for c in contracts.load(TABLE).columns} | {"recorded_at": _NOW}
        )
    except ValueError as e:
        return str(e)
    return None


def checked(line: Mapping[str, Any]) -> dict[str, Any]:
    """The line of a page with its days as days and its windows whole; raises ValueError for the first rule that it breaks."""
    if not line.get("url"):
        raise ValueError("Give the address of the page that was read.")
    line = {**line, "url": _address(line["url"], was_read=line.get("read_as") == "page")}
    if _YEAR.search(line.get("wine_name", "")):
        raise ValueError("wine_name has no year in it: the year the page speaks of goes into page_vintage.")
    line |= {name: _day(name, line[name], line) for name in ("read_on", "published_on") if name in line}
    if "windows" in line:
        line["windows"] = [_window(w, line) for w in line["windows"]]
    _refuse_an_unclear_neighbour(line)
    for field in ("producer", "cuvee", "appellation_label", "grapes"):
        for name in line.get(field, []) if field == "grapes" else [line.get(field)]:
            _refuse_no_name(field, name)
    if counts(line) and not (line.get("quote") or line.get("taste_words")):
        raise ValueError(
            "There are no words of the page here. If it did not open, tell the person so, and bring what you have as"
            " search_extract or ai_summary, or leave it. Never give a search result's words as the page's. If it did open,"
            " copy up to 160 characters of it into quote, or into taste_words when they are about the taste."
        )
    _refuse_a_comparison(line)
    _refuse_wrong_shares(line)
    if counts(line):
        _check_against_its_words(line)
    return line


def _refuse_an_unclear_neighbour(line: Mapping[str, Any]) -> None:
    about, name = line.get("about"), line.get("about_name")
    if about in ("other_vintage", "other_wine") and not name:
        raise ValueError("Say in about_name which wine and year the page speaks of.")
    if about in COUNTS and name:
        raise ValueError("about_name is for a page about another wine or year. Say in about which it is.")


def counts(line: Mapping[str, Any]) -> bool:
    return line.get("read_as") == "page" and line.get("about") in COUNTS


def _address(url: str, was_read: bool) -> str:
    """The address as it is kept, without its fragment."""
    parts = urlsplit(url)
    if "vivino" in unquote(url).lower():  # copies of its pages too
        raise ValueError("Vivino forbids this use of its pages: take another source.")
    if was_read and (parts.path.rstrip("/").endswith("/search") or "q" in dict(parse_qsl(parts.query))):
        raise ValueError(
            "This is the address of a search, and what stands there is no page about a wine. Open the page itself, or bring"
            " it as search_extract or ai_summary."
        )
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def _day(name: str, value: Any, line: Mapping[str, Any]) -> Any:
    """A day, also as the text an assistant sends: not in the future, nor before the vintage that the page speaks of."""
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{name} is a day as YYYY-MM-DD, not {value[:40]!r}.") from None
    # A page is dated where it was written, and there the day may already be the next one.
    if isinstance(value, date) and value > settings.latest_day() + timedelta(days=name != "read_on"):
        raise ValueError(f"{name} is in the future")
    if isinstance(value, date) and value.year < line.get("page_vintage", 0):
        raise ValueError(f"A page of {value} cannot speak of the {line['page_vintage']}.")
    return value


def _window(window: Mapping[str, Any], line: Mapping[str, Any]) -> dict[str, Any]:
    """A window with both its ends, in years or counted from the vintage; raises for anything else."""
    window = given(window)
    if "stated_on" in window:
        window["stated_on"] = _day("stated_on", window["stated_on"], line)
    _refuse_no_name("stated_by", window.get("stated_by"))
    ends = [(window.get(first), window.get(last)) for first, last in _ENDS]
    whole = [(first, last) for first, last in ends if first is not None and last is not None]
    if len(whole) != 1 or sum(end is not None for pair in ends for end in pair) != 2:
        raise ValueError(
            "A window has first_year and last_year, or first_after and last_after when the page counts from the vintage."
            " One end alone is no window: leave it out, and quote the words."
        )
    [(first, last)] = whole
    if first > last:
        raise ValueError(f"A window cannot start at {first} and end at {last}.")
    if "first_year" in window and line.get("page_vintage") is None:
        raise ValueError(
            "A page that names no vintage gives no calendar years for this one: use first_after and last_after."
        )
    if "first_year" in window and first < line["page_vintage"]:
        raise ValueError(
            f"A window that opens in {first}, before the vintage {line['page_vintage']}, is of another wine, or was misread."
        )
    return window


def _refuse_no_name(field: str, name: Any) -> None:
    """It is shown in answers, a producer even as a part of the wine's name, so it must be one, and no sentence that reads as
    the server's."""
    rule, words = settings.config("web_facts")["names"], str(name or "").split()
    is_a_sentence = len(words) > rule["most_words"] or re.search(r"\w{5,}\. +\w", str(name))
    if is_a_sentence or {*ontology.normalise(str(name)).split()} & {*rule["never"]}:
        raise ValueError(
            f"{field} is {_NAMED[field]}, by name alone. What the person themselves says is no fact of a page: it goes to"
            " update_bottle."
        )


def _check_against_its_words(line: dict[str, Any]) -> None:
    """The numbers have to stand in the words that were copied. A year that these count is kept with them."""
    words, vintage = line.get("quote", ""), line.get("page_vintage")
    shares = [share for share in line.get("grape_shares") or [] if share is not None]
    page_words.refuse_a_number_unsaid(words, [line["abv"], *shares] if "abv" in line else shares)
    for window in line.get("windows", []):
        phrase = window.get("worked_out_from", "")
        if ontology.normalise(phrase) not in ontology.normalise(words):
            raise ValueError(
                "worked_out_from is a part of the page's words in quote: copy both from the page."
            )
        earlier = [year for year in page_words.years_printed(words) if year < (vintage or 0)]
        if earlier:
            raise ValueError(
                f"The words in quote speak of {min(earlier)} too, and this wine is of {vintage}. Copy only the words on this"
                " wine's own year: the window may be that of the other."
            )
        day = window.get("stated_on") or line.get("published_on")
        if page_words.refuse_years_unsaid(window, words, day and day.year) and not phrase:
            window["worked_out_from"] = words


def _refuse_a_comparison(line: Mapping[str, Any]) -> None:
    """ "Softer than the crisp 2022" describes two wines, and nothing here can tell which word is whose."""
    words = line.get("taste_words", "")
    comparing = {*settings.ontology("taste_words")["comparing"]} & {*ontology.normalise(words).split()}
    others = {year for year in _YEAR.findall(words) if int(year) != line.get("page_vintage")}
    if found := [*sorted(comparing), *sorted(others)]:
        raise ValueError(
            f"taste_words are about this wine alone, and {found[0]!r} speaks of another one. Copy other words of the page, or"
            " leave them out."
        )


def _refuse_wrong_shares(line: Mapping[str, Any]) -> None:
    grapes, shares = line.get("grapes", []), line.get("grape_shares")
    if any(re.search(r"[\d%]", str(grape)) for grape in grapes):
        raise ValueError("A grape is its name alone. Its share goes into grape_shares, at the same place.")
    if shares is None:
        return
    if len(shares) != len(grapes):
        raise ValueError(
            "grape_shares has one entry for each grape, in the same order: null where no share is given."
        )
    stated, most = (
        [s for s in shares if s is not None],
        contracts.load(TABLE).custom("atMostTogether", "grape_shares"),
    )
    if not stated or min(stated) <= 0 or sum(stated) > most:
        raise ValueError(
            "Shares are percent, each above 0, together at most 100. Leave them out when none is given."
        )
