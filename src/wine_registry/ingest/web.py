"""Facts about a wine that the owner's assistant found with its own web search.

Nothing here opens a page. The assistant says what it read, where, and whether it read the page itself; each page is one line
of raw_web_facts. The wine need not be on record: one to buy has a name instead. Text from a page is data: it is stored and
shown, and never followed.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from .. import contracts, ontology, settings
from ..lake import Lake
from . import page_words, wines
from .change import WEB as TABLE
from .change import Change, changing
from .fields import given

_SET_HERE = ("reading_id", "finding_id", "wine_id", "outcome", "taken_back", "recorded_at")
_ENDS = (("first_year", "last_year"), ("first_after", "last_after"))
FIELDS = tuple(c for c in contracts.load(TABLE).columns if c not in _SET_HERE)
# What an assistant is told of. The day it was read is that of the call, and nothing found is no page.
_NOT_ASKED = ("read_on", "search_words", "wanted")
_NAMED = {
    "stated_by": "the name of who gives the years, a person or a house",
    "producer": "who made the wine",
    "cuvee": "what the wine is called",
    "appellation_label": "a place",
    "grapes": "a grape",
}
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
# A long word, a full stop and more words. Looked for from the start of a word only, so a word is read once.
_A_SENTENCE = re.compile(r"(?<!\w)\w{5,}\. +\w")
COUNTS = ("this_wine", "any_vintage")  # what a page is about when its facts are this wine's


def add_pages(lake: Lake, pages: Sequence[Mapping[str, Any]], *, check: bool = False) -> list[dict[str, Any]]:
    """Keep what each page says about a wine: fields of raw_web_facts. When one of them cannot be kept, none is. The same page
    can be brought again: that adds to what was read there before, and wipes out none of it.

    A wine on record has its `wine_id`; any other is given as `wine_name`, producer and wine without the year. `check` only
    says what would be written.
    """
    kept = []
    with changing(lake, dry_run=check) as change:
        for number, page in enumerate(pages, 1):
            try:
                kept.append(_add_page(change, **page))
            except ValueError as e:
                raise ValueError(f"Page {number}: {e}" if len(pages) > 1 else str(e)) from e
        change.write()
    return kept


def _add_page(change: Change, wine_id: str | None = None, **page: Any) -> dict[str, Any]:
    line = _stated(page)
    if not line.get("url"):
        raise ValueError("Give the address of the page that was read.")
    line["url"] = _address(line["url"], was_read=line.get("read_as") == "page")
    if "windows" in line:
        line["windows"] = [_window(w, line) for w in line["windows"]]
    if line.get("about") in ("other_vintage", "other_wine") and not line.get("about_name"):
        raise ValueError("Say in about_name which wine and year the page speaks of.")
    for field in ("producer", "cuvee", "appellation_label", "grapes"):
        for name in line.get(field, []) if field == "grapes" else [line.get(field)]:
            _refuse_no_name(field, name)
    if _counts(line) and not (line.get("quote") or line.get("taste_words")):
        raise ValueError(
            "There are no words of the page here. If it did not open, tell the person so, and bring what you have as"
            " search_extract or ai_summary, or leave it. Never give a search result's words as the page's. If it did open,"
            " copy up to 160 characters of it into quote, or into taste_words when they are about the taste."
        )
    _refuse_a_comparison(line)
    _refuse_wrong_shares(line)
    if _counts(line):
        _check_against_its_words(line)
    what = f"{_plain(line['url'])}\n{line.get('page_vintage') or ''}"
    kept = _keep(change, wine_id, "found", what, line)
    undated = wine_id is not None and not change.wines[wine_id].get("vintage")
    said = [
        _what_it_counts_for(line),
        *_why_a_window_waits(line, undated),
        *_who_else_made_it(change, line, kept),
    ]
    return kept | {"message": " ".join(said)}


def page_schema() -> dict[str, Any]:
    """One entry of add_pages as JSON schema."""
    columns = contracts.load(TABLE)
    asked = ["wine_id", *(name for name in FIELDS if name not in _NOT_ASKED)]
    return {
        "type": "object",
        "properties": {name: contracts.json_schema(columns.spec(name)) for name in asked},
        "required": ["url", "publisher", "publisher_kind", "read_as", "about"],
    }


def add_nothing_found(
    lake: Lake, wine_id: str, wanted: Sequence[str], search_words: str, *, check: bool = False
) -> dict[str, Any]:
    """Keep that a search found nothing, so that it is not made again at once."""
    words = search_words.strip()
    line = {"wanted": list(wanted), "search_words": words, "read_on": settings.day_of(settings.utcnow())}
    with changing(lake, dry_run=check) as change:
        kept = _keep(change, wine_id, "nothing_found", words.lower(), line)
        change.write()
    return kept | {"message": "Kept with its words, so that the same search is not made again at once."}


def _stated(page: Mapping[str, Any]) -> dict[str, Any]:
    # An empty list says no more than a fact that is left out: neither wipes out what was read there before.
    line = {name: value for name, value in given(page).items() if value != []}
    unknown = [str(k)[:40] for k in line if k not in FIELDS]
    if unknown:
        raise ValueError(f"Unknown: {', '.join(unknown)}. It can be {', '.join(FIELDS)}.")
    line |= {name: _day(name, line[name], line) for name in ("read_on", "published_on") if name in line}
    return {"read_on": settings.day_of(settings.utcnow())} | line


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


def _plain(url: str) -> str:
    """The address without what can differ between two links to one page, so that one shop does not look like several."""
    parts = urlsplit(url)
    noise = tuple(settings.config("web_facts")["ignored_in_addresses"])
    asked = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(noise)])
    host = parts.netloc.removesuffix(":443").removesuffix(":80").removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}{asked and f'?{asked}'}"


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
    is_a_sentence = len(words) > rule["most_words"] or _A_SENTENCE.search(str(name))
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


def _refuse_another_year(line: Mapping[str, Any], wine: Mapping[str, Any]) -> None:
    """What a page says of one year is no fact about another: a blend, its alcohol and its window change every year."""
    about, page, own = line.get("about"), line.get("page_vintage"), wine.get("vintage")
    if page is None and (about == "other_vintage" or (about == "this_wine" and own)):
        raise ValueError(
            "Say in page_vintage which year the page speaks of. When it names none, it is about any_vintage."
        )
    if page is not None and about == "any_vintage":
        raise ValueError(f"The page speaks of {page}, so it is not about any_vintage.")
    if about == "this_wine" and page != own:
        on_record = f"this wine is of {own}" if own else "no year of this wine is on record"
        raise ValueError(
            f"The page speaks of {page}, and {on_record}. Its facts are not this wine's: look for a page of the right"
            " year, or bring this one as about other_vintage."
        )
    if about == "other_vintage" and page == own:
        raise ValueError(f"The page speaks of {page}, the year of this wine: that is about this_wine.")


def _refuse_another_wine(line: Mapping[str, Any], wine: Mapping[str, Any]) -> None:
    """What the line itself gives away. A wine that is not on record has its whole name as the producer."""
    own = wine.get("producer")
    if line.get("about") not in COUNTS:
        return
    if line.get("about_name"):
        raise ValueError("about_name is for a page about another wine or year. Say in about which it is.")
    if is_another_maker(_maker(line), own):
        how = "names" if line.get("producer") else "is that of"
        raise ValueError(
            f"The page {how} the producer {str(_maker(line))[:80]!r}, and this wine is of {str(own)[:80]!r}: bring it as about"
            " other_wine, with about_name. When the page itself says that both are one, name in producer whom it calls the"
            " maker of this wine."
        )
    if _is_another_name(line.get("cuvee"), wine.get("cuvee")):
        raise ValueError(
            f"The page calls the wine {line['cuvee'][:80]!r}, and this one is called {wine['cuvee'][:80]!r}. If that is another"
            " wine of the house, bring the page as about other_wine, with about_name. If it is this wine, leave out cuvee."
        )


def _maker(line: Mapping[str, Any]) -> str | None:
    """Whose wine a page speaks of: the producer it names, or the one whose own page it is."""
    own_page = line.get("publisher_kind") == "producer"
    return line.get("producer") or (line.get("publisher") if own_page else None)


def is_another_maker(one: str | None, other: str | None) -> bool:
    """Whether two names of producers share no word of their own. int_page_makers has the same rule."""
    words, others = _own_words(one), _own_words(other)
    return bool(words and others) and not words & others


def _is_another_name(one: str | None, other: str | None) -> bool:
    """The same for two wines of one house. A label that was cut off shows only the beginning of a name."""
    first, second = (ontology.normalise(name or "") for name in (one, other))
    return is_another_maker(one, other) and not first.startswith(second) and not second.startswith(first)


def _own_words(name: str | None) -> set[str]:
    return {*ontology.normalise(name or "").split()} - {
        *settings.config("recommendations")["matching"]["generic_words"]
    }


def _who_else_made_it(change: Change, line: Mapping[str, Any], kept: Mapping[str, Any]) -> Iterator[str]:
    """Until somebody says who made a wine, two pages that name two makers cannot both be about it."""
    wine_id = kept["wine_id"]
    if wine_id is None or change.wines[wine_id].get("producer") or not _counts(line):
        return
    on_record = [x for x in wines.latest(change.lake, TABLE).values() if not x["taken_back"]]
    last = {x["finding_id"]: x for x in [*on_record, *change.lines[TABLE]] if x["wine_id"] == wine_id}
    makers = [_maker(x) for x in last.values() if _counts(x)]
    if other := next((name for name in makers if is_another_maker(name, _maker(line))), None):
        yield (
            f"Another page names the producer {other[:80]!r}, so until the person says who made this wine, nothing of either"
            " page counts. Ask them to look at the label."
        )


def _counts(line: Mapping[str, Any]) -> bool:
    return line.get("read_as") == "page" and line.get("about") in COUNTS


def _what_it_counts_for(line: Mapping[str, Any]) -> str:
    if line.get("read_as") != "page":
        return "Kept, but it settles nothing: only a page that was read itself does. Open the page, and bring it again."
    if line.get("about") not in COUNTS:
        return "Kept as a neighbour. It is not used as a fact about this wine."
    return "Kept as read. What the owner or a label says goes before it."


def _why_a_window_waits(line: Mapping[str, Any], undated: bool) -> Iterator[str]:
    windows = line.get("windows", []) if _counts(line) else []
    if windows and undated:
        yield "No year of this wine is on record, so its window has no years yet."
    voices = Counter((ontology.normalise(w["stated_by"]), w.get("stated_on")) for w in windows)
    if twice := next(
        (
            w["stated_by"]
            for w in windows
            if voices[ontology.normalise(w["stated_by"]), w.get("stated_on")] > 1
        ),
        None,
    ):
        yield (
            f"It has two windows of {twice!r}, so neither is used. When one is that of a magnum, or of an older note, save the"
            " page again with the other alone."
        )


def _keep(
    change: Change, wine_id: str | None, outcome: str, what: str, line: dict[str, Any]
) -> dict[str, Any]:
    name = line.get("wine_name")
    if (wine_id is None) == (name is None):
        raise ValueError("Give the wine_id of a wine on record, or the wine_name of another: one of the two.")
    if name and _YEAR.search(name):
        raise ValueError("wine_name has no year in it: the year the page speaks of goes into page_vintage.")
    if wine_id is not None and wine_id not in change.wines:
        raise ValueError(f"There is no wine {wine_id[:80]!r} on record. Give its wine_name instead.")
    # A wine that is not on record is the one of the page, whatever its year.
    wine = change.wines[wine_id] if wine_id else {"producer": name, "vintage": line.get("page_vintage")}
    _refuse_another_year(line, wine)
    _refuse_another_wine(line, wine)
    finding = _finding_id(wine_id or ontology.normalise(str(name)), what)
    contracts.complete_row(
        TABLE, change.add(TABLE, finding_id=finding, wine_id=wine_id, outcome=outcome, **line)
    )
    return {"finding_id": finding, "wine_id": wine_id, "wine": name or wines.name(wine)}


def _finding_id(wine_id: str, what: str) -> str:
    return hashlib.sha256(f"{wine_id}\n{what}".encode()).hexdigest()
