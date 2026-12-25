"""One change taken back as a whole, whatever it was: a bottle added, a place or a year corrected, a bottle drunk.

Nothing is deleted. A line that said something anew says again what it said before; a line that was new is written once
more as one that states nothing. Taking that back in turn brings the change back.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .. import contracts
from ..lake import Lake
from . import wines
from .change import EVENTS, MISTAKE, NOTES, REMARKS, WEB, WINES, Change, changing

TABLES = (EVENTS, NOTES, WINES, WEB)
_ONE_CHANGE = timedelta(milliseconds=1)  # its lines are a microsecond apart (Change.add)

Row = Mapping[str, Any]
Pair = tuple[Row | None, Row | None]


class ChangedSince(ValueError):
    """A later change speaks of the same thing, or this one was taken back already."""

    def __init__(self, bottle_ids: Iterable[str]):
        super().__init__("This was changed or taken back since, so nothing was written.")
        self.bottle_ids = sorted(set(bottle_ids))


@dataclass(frozen=True)
class TakenBack:
    """What a change taken back makes of each bottle, wine and tasting it touched: as it is on record, and as it then is.
    A tasting that is taken back counts as none."""

    change_id: str
    bottles: dict[str, Pair]
    wines: dict[str, Pair]
    notes: list[Pair]
    remarks: list[tuple[str, bool]]  # the words that were said of a wine, and whether they are again
    pages: list[tuple[str, bool]]  # each page's wine, and whether what was read there counts again


def take_back(lake: Lake, change_id: str | None = None, *, confirmed: bool = False) -> TakenBack:
    """Take back the change with this id, or the last one. Until the person `confirmed` it, nothing is written.

    Refused when a later change speaks of the same thing: that one has to be taken back first.
    """
    with changing(lake, dry_run=not confirmed) as change:
        everything = _lines(lake)
        began = _began(everything, change_id)
        taken = [(table, line) for table, line in everything if _is_of(line, began)]
        if not taken:
            raise ValueError("There is no such change on record.")
        _refuse_when_changed_since(change, taken)
        bottles, facts = dict(change.bottles), dict(change.wines)
        added = {
            line["bottle_id"]
            for table, line in taken
            if _is_the_first_of_a_bottle(change, line) and not _said_before(everything, table, line)
        }
        for table, line in taken:
            earlier = _said_before(everything, table, line)
            if earlier:
                change.again(table, earlier)
            elif _is_the_first_of_a_bottle(change, line):
                change.event(line["bottle_id"], MISTAKE)
            elif table in (NOTES, WEB):
                change.again(table, line, taken_back=True)
            elif table == EVENTS and line["bottle_id"] not in added:
                _never_happened(change, line)
        _refuse_contradictions(change)
        _take_back_facts(change, taken, bottles)
        remarks = _as_they_were(change, began)
        now = wines.merged(_with_this(change).values())
        change.wines = {line["wine_id"]: {} for line in change.lines[WINES]} | now
        change.write()
        touched = {line["bottle_id"] for table, line in taken if table == EVENTS}
        return TakenBack(
            str(min(line["recorded_at"] for _, line in taken)),
            {b: (bottles.get(b), change.bottles.get(b)) for b in sorted(touched)},
            {
                w: (facts.get(w), now.get(w))
                for w in sorted({line["wine_id"] for t, line in taken if t == WINES})
            },
            [
                (_if_it_counts(line), _if_it_counts(_said_before(everything, table, line)))
                for table, line in taken
                if table == NOTES
            ],
            remarks,
            [
                (line.get("wine_name") or wines.name(now.get(line["wine_id"], {})), bool(line["taken_back"]))
                for table, line in taken
                if table == WEB
            ],
        )


def _as_they_were(change: Change, began: datetime) -> list[tuple[str, bool]]:
    """The remarks that this change said to be about a wine, about what they were before. One that somebody changed since
    stays as it is."""
    lines = [(REMARKS, line) for line in change.lake.rows(REMARKS)]
    if not any(_is_of(line, began) for _, line in lines):
        return []
    for line in change.remarks.values():
        if _is_of(line, began) and (before := _said_before(lines, REMARKS, line)):
            change.again(REMARKS, before)
    return [(line["words"], bool(line.get("about"))) for line in change.lines[REMARKS]]


def last(lake: Lake) -> str | None:
    """When the last change to the cellar was written, as `recorded_at` says it."""
    return max((line["recorded_at"] for _, line in _lines(lake)), default=None)


def change_of(lake: Lake, recorded_at: str) -> str:
    """The id of the change that wrote a line then."""
    at = datetime.fromisoformat(recorded_at)
    return str(min(line["recorded_at"] for _, line in _lines(lake) if at - _ONE_CHANGE < _at(line) <= at))


def _if_it_counts(note: Row | None) -> Row | None:
    return None if note is None or note["taken_back"] else note


def _lines(lake: Lake) -> list[tuple[str, dict[str, Any]]]:
    return [(table, line) for table in TABLES for line in lake.rows(table)]


def _at(line: Row) -> datetime:
    return datetime.fromisoformat(line["recorded_at"])


def _is_of(line: Row, began: datetime) -> bool:
    """Was it written by the change that began then?"""
    return began <= _at(line) < began + _ONE_CHANGE


def _began(everything: list[tuple[str, dict[str, Any]]], change_id: str | None) -> datetime:
    if change_id is not None:
        with contextlib.suppress(ValueError):
            if (began := datetime.fromisoformat(change_id)).tzinfo is None:
                return began
        raise ValueError(f"{change_id[:60]!r} is not the change_id of an answer.")
    if not everything:
        raise ValueError("Nothing is on record yet.")
    last = max(_at(line) for _, line in everything)
    return min(_at(line) for _, line in everything if _at(line) > last - _ONE_CHANGE)


def _key(table: str) -> str:
    return contracts.load(table).primary_key[0]


def _refuse_when_changed_since(change: Change, taken: list[tuple[str, dict[str, Any]]]) -> None:
    on_record = {
        EVENTS: change.events,
        NOTES: change.noted,
        WINES: {r["record_id"]: r for r in change.said},
        WEB: wines.latest(change.lake, WEB),
    }
    for table, line in taken:
        gone = table == EVENTS and line["event_type"] != MISTAKE and line["bottle_id"] not in change.bottles
        if gone or on_record[table][line[_key(table)]]["recorded_at"] != line["recorded_at"]:
            raise ChangedSince(r["bottle_id"] for t, r in taken if t == EVENTS)


def _said_before(everything: list[tuple[str, dict[str, Any]]], table: str, line: Row) -> Row | None:
    """The line on record that this one took the place of."""
    key = _key(table)
    same = [r for t, r in everything if t == table and r[key] == line[key] and _at(r) < _at(line)]
    return max(same, key=_at, default=None)


def _is_the_first_of_a_bottle(change: Change, line: Row) -> bool:
    """Whether there is a bottle since this line. The arrival of one that was ordered is not that: it is on order again."""
    if line.get("event_type") != "acquired":
        return line.get("event_type") == "ordered"
    return not any(
        event["bottle_id"] == line["bottle_id"] and event["event_type"] == "ordered"
        for event in change.events.values()
    )


def _never_happened(change: Change, event: Row) -> None:
    about = {k: event[k] for k in ("event_id", "bottle_id")}
    at = datetime.fromisoformat(event["occurred_at"]) if event["occurred_at"] else change.now
    change.add(EVENTS, **about, event_type="corrected", occurred_at=at)


def _take_back_facts(
    change: Change, taken: list[tuple[str, dict[str, Any]]], before: Mapping[str, Row]
) -> None:
    """Write the statements about wines again as ones that state nothing.

    What names a wine stays while a bottle or a tasting is on record under it: a wine without a name would be taken for
    any other. A wine that nothing is on record under any more goes: its statements then belong to the wine that the
    bottle is again, or still is when it was put right once more since.
    """
    new = [line for table, line in taken if table == WINES]
    named_by = {(line["wine_id"], line["bottle_id"]) for table, line in taken if table == EVENTS}
    again = {line["record_id"] for line in change.lines[WINES]}  # that say what they said before
    ids, named = {line["record_id"] for line in new}, _named(change)
    for line in (line for line in new if line["record_id"] not in again):
        wine_id: str | None = line["wine_id"]
        bottle_ids = [b for b, was in before.items() if was["wine_id"] == wine_id or (wine_id, b) in named_by]
        others = [r for r in change.said if r["wine_id"] == wine_id and r["record_id"] not in ids]
        if wine_id not in named and others:
            raise ChangedSince(bottle_ids)
        if wine_id not in named:
            wine_id = next((change.bottles[b]["wine_id"] for b in bottle_ids if b in change.bottles), None)
        elif not any(r[name] for r in others for name in wines.NAMES):
            wine_id = None
        if wine_id:
            change.add(WINES, record_id=line["record_id"], wine_id=wine_id, source=line["source"])


def _named(change: Change) -> set[str | None]:
    """The wines that anything on record speaks of."""
    events = change.events | {line["event_id"]: line for line in change.lines[EVENTS]}
    return {e.get("wine_id") for e in events.values()} | {n["wine_id"] for n in change.notes()}


def _with_this(change: Change) -> dict[str, Row]:
    return {r["record_id"]: r for r in change.said} | {
        r["record_id"]: contracts.complete_row(WINES, r) | {"recorded_at": r["recorded_at"].isoformat()}
        for r in change.lines[WINES]
    }


def _refuse_contradictions(change: Change) -> None:
    before = change.left_out
    change.replay()
    if change.left_out - before:
        raise ValueError(
            "Then what is on record of the bottle would contradict itself. Take the later change back first."
        )
