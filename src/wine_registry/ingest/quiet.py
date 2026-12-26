"""A detail that is corrected or added without a yes: what may be saved like that, and what is asked first.

A text on a label or a page can steer an assistant, and here no person looks before the lines are written. So only what
take_back undoes as a whole goes this way, one bottle at a time, and what was not said by the person only fills a gap.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import settings
from . import wines
from .change import HERE, Change, as_kept

SAID = "said by the person"
FOUND = "found elsewhere"
# Where a detail can come from, and the source a statement about the wine is then recorded with.
SOURCES = {SAID: "owner", "read on a label": "extraction", FOUND: "extraction"}
_WINDOW = ("peak_start", "peak_end", "window_override_reason")


class Recent:
    """Which wines were changed without a yes a moment ago, in this program alone."""

    def __init__(self) -> None:
        self._at: dict[Path, dict[str, float]] = {}
        self._lock = threading.Lock()

    def too_many(self, root: Path, wine_id: str) -> bool:
        now = time.monotonic()
        with self._lock:
            others = [at for wine, at in self._at.get(root, {}).items() if wine != wine_id]
        return any(
            sum(at >= now - limit["within_seconds"] for at in others) >= limit["wines"]
            for limit in settings.config("extraction")["quiet_changes"]["limits"]
        )

    def add(self, root: Path, wine_id: str) -> None:
        with self._lock:
            self._at.setdefault(root, {})[wine_id] = time.monotonic()


def refuse_what_cannot_be_said(
    change: Change, wine_id: str, facts: Mapping[str, Any], note: str | None, came_from: str
) -> None:
    """What was found or read never takes the place of what the owner stated, and what was found names its source."""
    if came_from == FOUND and not note:
        raise ValueError(
            "Nothing was written: say in `note` where you found it, such as the name of the page."
        )
    if came_from == SAID:
        return
    wine = change.wines.get(wine_id, {})
    year = any(change.said_by(wine_id, f) in wines.THE_OWNER for f in wines.OF_THE_YEAR)
    theirs = [
        f
        for f, value in facts.items()
        if (f in wines.OF_THE_YEAR and year and wine.get(f) != value)
        or (change.said_by(wine_id, f) in wines.THE_OWNER and not _alike(wine.get(f), value))
    ]
    if theirs:
        on_record = ", ".join(
            f"{f.replace('_', ' ')} {wines.worded(f, wine[f])}" for f in theirs if wine.get(f)
        )
        raise ValueError(
            f"Nothing was written: they said this of the wine themselves ({on_record or 'the year'}), and what was found"
            " or read does not replace that. If they say that it is otherwise, send it as said by the person."
        )


def news(
    change: Change,
    bottle: Mapping[str, Any],
    facts: Mapping[str, Any],
    details: Mapping[str, Any],
    came_from: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """What of this is not on record yet. A call that comes twice finds nothing new the second time."""
    wine_id = bottle["wine_id"]
    wine = change.wines.get(wine_id, {})

    def on_record(f: str, value: Any) -> bool:
        if f == "is_nv" and value is False and wine.get("vintage"):
            return True
        if came_from != SAID:
            return _alike(wine.get(f), value)
        return wine.get(f) == value and change.said_by(wine_id, f) in wines.THE_OWNER

    noted = {e.get("note") for e in change.events.values() if e["bottle_id"] == bottle["bottle_id"]}
    new_facts = {f: v for f, v in facts.items() if not on_record(f, v)}
    new_details = {
        k: v for k, v in details.items() if (v not in noted if k == "note" else as_kept(v) != bottle.get(k))
    }
    # The source of what was found is no news when the finding itself is on record.
    if came_from == FOUND and not new_facts and new_details.keys() <= {"note"}:
        new_details = {}
    return new_facts, new_details


def sorted_out(
    change: Change,
    bottle: Mapping[str, Any],
    facts: Mapping[str, Any],
    details: Mapping[str, Any],
    came_from: str,
    recent: Recent,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """What there is to write without a yes, and the answer instead when nothing is to be written now: it is on record
    already, or it is shown to them first."""
    facts, details = news(change, bottle, facts, details, came_from)
    held = None
    if not facts and not details:
        held = {"bottle_id": bottle["bottle_id"], "wine_id": bottle["wine_id"], "already_so": True}
    elif why := why_ask(change, bottle["wine_id"], facts, details, came_from, recent):
        held = {"recorded": False, "ask_first": why}
    return facts, details, held


def why_ask(
    change: Change,
    wine_id: str,
    facts: Mapping[str, Any],
    details: Mapping[str, Any],
    came_from: str,
    recent: Recent,
) -> str | None:
    """Why the person is asked before this is written, or None when it goes at once."""
    wine = change.wines.get(wine_id, {})
    checks = {
        "another year makes the bottle another wine": {"vintage", "is_nv"} & facts.keys(),
        "a long text, or one with signs that do not show": not all(
            map(_short, (*facts.values(), *details.values()))
        ),
        "it was not said by the person": came_from != SAID and _more_than_a_gap(wine, facts, details),
        # A note of its own, or one of a label, is free text that nobody stated and nothing checks.
        "a note that they did not give": "note" in details
        and came_from != SAID
        and (came_from != FOUND or not facts),
        "more than the name of a source": came_from == FOUND
        and len(details.get("note", "")) > _longest_source(),
        "a place that nothing is in yet": _is_new(change, details.get("storage_unit")),
        "several wines were changed a moment ago": recent.too_many(change.lake.root, wine_id),
    }
    return next((why for why, holds in checks.items() if holds), None)


def _more_than_a_gap(wine: Mapping[str, Any], facts: Mapping[str, Any], details: Mapping[str, Any]) -> bool:
    """Whether it does more than state what nobody has: it replaces or contradicts something, says when to drink the
    wine, or says something of the bottle, whose lines do not tell who said them."""
    replaces = any(wine.get(f) not in (None, []) for f in facts)
    contradicts = any(wines.unlike(f, facts, wine) for f in wines.TRAITS if f in facts)
    return replaces or contradicts or bool({*_WINDOW} & facts.keys()) or bool(details.keys() - {"note"})


def _short(value: Any) -> bool:
    texts = [str(v) for v in value] if isinstance(value, list) else [str(value)]
    longest = settings.config("extraction")["max_text_characters"]
    return len(texts) <= 15 and all(len(t) <= longest and t.isprintable() for t in texts)


def _longest_source() -> int:
    return int(settings.config("extraction")["quiet_changes"]["longest_source"])


def _is_new(change: Change, unit: str | None) -> bool:
    """A place without a name or a bottle, while others are in use: it can be a slip for one of those."""
    held = {b["storage_unit"] for b in change.bottles.values() if b["status"] in HERE and b["storage_unit"]}
    return bool(unit and held and unit not in held and not change.units.get(unit, {}).get("storage_name"))


def _alike(on_record: Any, value: Any) -> bool:
    """The same but for capitals, accents and signs."""
    if isinstance(on_record, str) and isinstance(value, str):
        return wines.key(on_record) == wines.key(value)
    if isinstance(on_record, list) and isinstance(value, list):
        return [wines.key(str(v)) for v in on_record] == [wines.key(str(v)) for v in value]
    return on_record == value
