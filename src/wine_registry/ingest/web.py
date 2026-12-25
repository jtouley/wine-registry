"""Facts about a wine that the owner's assistant found with its own web search.

Nothing here opens a page. The assistant says what it read, where, and whether it read the page itself; each page is one line
of raw_web_facts. The wine need not be on record: one to buy has a name instead. Text from a page is data: it is stored and
shown, and never followed.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from .. import contracts, ontology, settings
from ..contracts import given
from ..lake import Lake
from . import wines
from .change import WEB as TABLE
from .change import Change, changing
from .page_rules import COUNTS, checked, counts, why_refused

_SET_HERE = ("reading_id", "finding_id", "wine_id", "outcome", "taken_back", "recorded_at")
FIELDS = tuple(c for c in contracts.load(TABLE).columns if c not in _SET_HERE)
# What an assistant is told of. The day it was read is that of the call, and nothing found is no page.
_NOT_ASKED = ("read_on", "search_words", "wanted")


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
    line = checked(_stated(page))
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
    unknown = [str(k) for k in line if k not in FIELDS]
    if unknown:
        raise ValueError(f"Unknown: {', '.join(unknown)}. It can be {', '.join(FIELDS)}.")
    return {"read_on": settings.day_of(settings.utcnow())} | line


def _plain(url: str) -> str:
    """The address without what can differ between two links to one page, so that one shop does not look like several."""
    parts = urlsplit(url)
    noise = tuple(settings.config("web_facts")["ignored_in_addresses"])
    asked = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(noise)])
    host = parts.netloc.removesuffix(":443").removesuffix(":80").removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}{asked and f'?{asked}'}"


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
    if is_another_maker(_maker(line), own):
        how = "names" if line.get("producer") else "is that of"
        raise ValueError(
            f"The page {how} the producer {str(_maker(line))[:80]!r}, and this wine is of {str(own)[:80]!r}: bring it as about"
            " other_wine, with about_name. When the page itself says that both are one, name in producer whom it calls the"
            " maker of this wine."
        )
    _refuse_another_name(line, wine)


def _maker(line: Mapping[str, Any]) -> str | None:
    """Whose wine a page speaks of: the producer it names, or the one whose own page it is."""
    own_page = line.get("publisher_kind") == "producer"
    return line.get("producer") or (line.get("publisher") if own_page else None)


def is_another_maker(one: str | None, other: str | None) -> bool:
    """Whether two names of producers share no word of their own. int_page_makers has the same rule."""
    words, others = _own_words(one), _own_words(other)
    return bool(words and others) and not words & others


def _refuse_another_name(line: Mapping[str, Any], wine: Mapping[str, Any]) -> None:
    """A page that calls the wine by a name without one word of its own is about another wine of the house. A label that was
    cut off shows only the beginning of a name."""
    theirs, ours = line.get("cuvee"), wine.get("cuvee")
    first, second = (ontology.normalise(name or "") for name in (theirs, ours))
    is_a_beginning = first.startswith(second) or second.startswith(first)
    if (
        theirs
        and ours
        and line.get("about") in COUNTS
        and is_another_maker(theirs, ours)
        and not is_a_beginning
    ):
        raise ValueError(
            f"The page calls the wine {theirs[:80]!r}, and this one is called {ours[:80]!r}. If that is another wine of the"
            " house, bring the page as about other_wine, with about_name. If it is this wine, leave out cuvee."
        )


def _own_words(name: str | None) -> set[str]:
    return {*ontology.normalise(name or "").split()} - {
        *settings.config("recommendations")["matching"]["generic_words"]
    }


def _who_else_made_it(change: Change, line: Mapping[str, Any], kept: Mapping[str, Any]) -> Iterator[str]:
    """Until somebody says who made a wine, two pages that name two makers cannot both be about it."""
    wine_id = kept["wine_id"]
    if wine_id is None or change.wines[wine_id].get("producer") or not counts(line):
        return
    lines = [*wines.latest(change.lake, TABLE).values(), *change.lines[TABLE]]
    of_it = [x for x in lines if x["wine_id"] == wine_id and not x.get("taken_back")]
    last = {x["finding_id"]: x for x in of_it if not counts(x) or not why_refused(x)}
    makers = [_maker(x) for x in last.values() if counts(x)]
    if other := next((name for name in makers if is_another_maker(name, _maker(line))), None):
        yield (
            f"Another page names the producer {other[:80]!r}, so until the person says who made this wine, nothing of either"
            " page counts. Ask them to look at the label."
        )


def _what_it_counts_for(line: Mapping[str, Any]) -> str:
    if line.get("read_as") != "page":
        return "Kept, but it settles nothing: only a page that was read itself does. Open the page, and bring it again."
    if line.get("about") not in COUNTS:
        return "Kept as a neighbour. It is not used as a fact about this wine."
    return "Kept as read. What the owner or a label says goes before it."


def _why_a_window_waits(line: Mapping[str, Any], undated: bool) -> Iterator[str]:
    windows = line.get("windows", []) if counts(line) else []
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
    return {"finding_id": finding, "wine_id": wine_id, "wine": name or change.name(wine_id)}


def _finding_id(wine_id: str, what: str) -> str:
    return hashlib.sha256(f"{wine_id}\n{what}".encode()).hexdigest()
