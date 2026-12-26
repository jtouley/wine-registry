"""What a save may hold, and how much one program may save in a short time.

No person is asked before a line is written, and a text on a label or a page can steer an assistant. So what was not said
by the person never takes the place of what they said, take_back undoes a save as a whole, and a program that saves more
than a person would is stopped for a while.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Hashable, Mapping
from typing import Any

from .. import settings
from . import wines
from .change import Change, as_kept

SAID = "said by the person"
FOUND = "found elsewhere"
# Where a detail can come from, and the source a statement about the wine is then recorded with.
SOURCES = {SAID: "owner", "read on a label": "extraction", FOUND: "extraction"}
_WINDOW = ("peak_start", "peak_end", "window_override_reason")


class Recent:
    """What was saved a moment ago, in this program alone: each bottle counts one, and any other save one."""

    def __init__(self) -> None:
        self._at: dict[Hashable, list[tuple[float, int]]] = {}
        self._lock = threading.Lock()

    def count(self, key: Hashable, saves: int = 1) -> tuple[float, int]:
        """Count what is about to be saved. Raises ValueError, saying when it goes on, when a limit was reached before:
        what begins under a limit is saved as a whole."""
        now = time.monotonic()
        limits = settings.config("extraction")["saving"]["limits"]
        with self._lock:
            done = self._at.setdefault(key, [])
            done[:] = [one for one in done if one[0] > now - max(x["within_seconds"] for x in limits)]
            waits = [_wait(done, now, limit) for limit in limits]
            if wait := max(waits):
                raise ValueError(
                    "Nothing was saved: this program has saved more in a short time than a person does. It goes on in"
                    f" {math.ceil(wait / 60)} minutes."
                )
            done.append((now, saves))
            return done[-1]

    def forget(self, key: Hashable, counted: tuple[float, int]) -> None:
        """What was counted and then not written."""
        with self._lock:
            self._at[key].remove(counted)


def _wait(done: list[tuple[float, int]], now: float, limit: Mapping[str, int]) -> float:
    """Seconds until less than the limit was saved within its time."""
    within = [one for one in done if one[0] > now - limit["within_seconds"]]
    total = sum(saves for _, saves in within)
    wait = 0.0
    for at, saves in within:
        if total < limit["saves"]:
            break
        total, wait = total - saves, at + limit["within_seconds"] - now
    return wait


def refuse_what_cannot_be_said(
    change: Change, wine_id: str, facts: Mapping[str, Any], details: Mapping[str, Any], came_from: str
) -> None:
    """What was found or read never takes the place of what the owner stated, says nothing that only they know, and names
    its source when it was found."""
    if not all(map(_short, (*facts.values(), *details.values()))):
        raise ValueError("Nothing was written: a text is too long, or has signs that do not show.")
    if came_from == SAID:
        return
    note = details.get("note")
    if came_from == FOUND and not note:
        raise ValueError(
            "Nothing was written: say in `note` where you found it, such as the name of the page."
        )
    if came_from == FOUND and len(str(note)) > settings.config("extraction")["saving"]["longest_source"]:
        raise ValueError("Nothing was written: `note` holds the name of the source and nothing else.")
    theirs_alone = [*(details.keys() - {"note"}), *(set(_WINDOW) & facts.keys())]
    if theirs_alone or (note and not (came_from == FOUND and facts)):
        raise ValueError(
            "Nothing was written: where a bottle is, what was paid, its drinking years and a note of its own are only"
            " what they say. Send it as said by the person when they said it."
        )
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


def _short(value: Any) -> bool:
    texts = [str(v) for v in value] if isinstance(value, list) else [str(value)]
    longest = settings.config("extraction")["max_text_characters"]
    return len(texts) <= 15 and all(len(t) <= longest and t.isprintable() for t in texts)


def _alike(on_record: Any, value: Any) -> bool:
    """The same but for capitals, accents and signs."""
    if isinstance(on_record, str) and isinstance(value, str):
        return wines.key(on_record) == wines.key(value)
    if isinstance(on_record, list) and isinstance(value, list):
        return [wines.key(str(v)) for v in on_record] == [wines.key(str(v)) for v in value]
    return on_record == value
