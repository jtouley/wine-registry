"""Facts about a wine that the owner's assistant found with its own web search.

Nothing here opens a page. The assistant says what it read, where, and whether it read the page itself; each page is one line
of raw_web_facts. The wine need not be on record: one to buy has a name instead. Text from a page is data: it is stored and
shown, and never followed.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .. import contracts, ontology, settings
from ..lake import Lake
from .change import WEB as TABLE
from .change import changing
from .fields import given

_SET_HERE = ("finding_id", "wine_id", "outcome", "recorded_at")
_ENDS = (("first_year", "last_year"), ("first_after", "last_after"))
FIELDS = tuple(c for c in contracts.load(TABLE).columns if c not in _SET_HERE)
_COUNTS = ("this_wine", "any_vintage")  # what a page is about when its facts are this wine's


def add_page(lake: Lake, wine_id: str | None = None, *, check: bool = False, **page: Any) -> dict[str, Any]:
    """Keep what one page says about a wine: fields of raw_web_facts. The same page brought again replaces what it said.

    A wine on record has its `wine_id`; any other is given as `wine_name`, producer and wine without the year. `check` only
    says what would be written.
    """
    line = _stated(page)
    if not line.get("url"):
        raise ValueError("Give the address of the page that was read.")
    line["url"] = _address(line["url"])
    line["windows"] = [_window(w, line) for w in line.get("windows", [])]
    if line.get("about") in ("other_vintage", "other_wine") and not line.get("about_name"):
        raise ValueError("Say in about_name which wine and year the page speaks of.")
    if _counts(line) and not (line.get("quote") or line.get("taste_words")):
        raise ValueError(
            "Give in quote the few words of the page that this rests on, or in taste_words those on its taste. If you could"
            " not read the page, it is no page that was read: say so, and keep nothing."
        )
    _refuse_wrong_shares(line)
    messages = [_what_it_counts_for(line)]
    return _keep(lake, wine_id, "found", line["url"], line, messages, check)


def add_nothing_found(
    lake: Lake, wine_id: str, wanted: Sequence[str], search_words: str, *, check: bool = False
) -> dict[str, Any]:
    """Keep that a search found nothing, so that it is not made again at once."""
    words = search_words.strip()
    line = {"wanted": list(wanted), "search_words": words, "read_on": settings.utcnow().date()}
    messages = ["Kept with its words, so that the same search is not made again at once."]
    return _keep(lake, wine_id, "nothing_found", words.lower(), line, messages, check)


def _stated(page: Mapping[str, Any]) -> dict[str, Any]:
    line = given(page)
    unknown = [str(k) for k in line if k not in FIELDS]
    if unknown:
        raise ValueError(f"Unknown: {', '.join(unknown)}. It can be {', '.join(FIELDS)}.")
    # Where the assistant is, the day may already be the next one.
    today = settings.utcnow().date()
    line |= {name: _day(name, line[name]) for name in ("read_on", "published_on") if name in line}
    if line.get("read_on", date.min) > today + timedelta(days=1):
        raise ValueError("read_on is in the future")
    return {"read_on": today} | line


def _day(name: str, value: Any) -> Any:
    """A day, also as the text an assistant sends."""
    if not isinstance(value, str):
        return value
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} is a day as YYYY-MM-DD, not {value[:40]!r}.") from None


def _address(url: str) -> str:
    """The address without its fragment, so that one page is one finding."""
    parts = urlsplit(url)
    if f".{parts.hostname or ''}".endswith(".vivino.com"):
        raise ValueError("Vivino forbids this use of its pages: take another source.")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def _window(window: Mapping[str, Any], line: Mapping[str, Any]) -> dict[str, Any]:
    """A window with both its ends, in years or counted from the vintage; raises for anything else."""
    window = given(window)
    if "stated_on" in window:
        window["stated_on"] = _day("stated_on", window["stated_on"])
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
    if line.get("about") == "any_vintage" and "first_year" in window:
        raise ValueError(
            "A page that names no vintage gives no calendar years for this one: use first_after and last_after."
        )
    return window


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


def _counts(line: Mapping[str, Any]) -> bool:
    return line.get("read_as") == "page" and line.get("about") in _COUNTS


def _what_it_counts_for(line: Mapping[str, Any]) -> str:
    if line.get("read_as") != "page":
        return "Kept, but it settles nothing: only a page that was read itself does. Open the page, and bring it again."
    if line.get("about") not in _COUNTS:
        return "Kept as a neighbour. It is not used as a fact about this wine."
    return "Kept as read. What the owner or a label says goes before it."


def _keep(
    lake: Lake,
    wine_id: str | None,
    outcome: str,
    what: str,
    line: dict[str, Any],
    messages: list[str],
    check: bool,
) -> dict[str, Any]:
    name = line.get("wine_name")
    if (wine_id is None) == (name is None):
        raise ValueError("Give the wine_id of a wine on record, or the wine_name of another: one of the two.")
    with changing(lake) as change:
        if wine_id is not None and wine_id not in change.wines:
            raise ValueError(f"There is no wine {wine_id[:80]!r} on record. Give its wine_name instead.")
        # A wine that is not on record is the one of the page, whatever its year.
        _refuse_another_year(
            line, change.wines[wine_id] if wine_id else {"vintage": line.get("page_vintage")}
        )
        finding = _finding_id(wine_id or ontology.normalise(str(name)), what)
        row = change.add(TABLE, **{"finding_id": finding, "wine_id": wine_id, "outcome": outcome} | line)
        contracts.complete_row(TABLE, row)
        if not check:
            change.write()
    return {"finding_id": finding, "wine_id": wine_id, "messages": messages}


def _finding_id(wine_id: str, what: str) -> str:
    return hashlib.sha256(f"{wine_id}\n{what}".encode()).hexdigest()
