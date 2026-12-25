"""The state of the cellar, and one change to it: the lines to add, checked together before the first is written.

Everything is an added line; nothing is ever edited. A bottle's state is its events replayed, a wine's facts are the
statements about it merged (wines.py). A change that is refused leaves the lake as it was.
"""

from __future__ import annotations

import fcntl
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import cached_property
from operator import itemgetter
from typing import Any

from .. import contracts, settings
from ..lake import Lake
from . import pages, units, wines
from .fields import BOUGHT, PLACE, refuse_what_cannot_be
from .photos import Photo

PHOTOS, WINES, EVENTS, NOTES, PURPOSES = (
    "raw_bottle_photos",
    wines.RECORDS,
    "raw_bottle_events",
    "raw_tasting_notes",
    "raw_label_purposes",
)
WEB = "raw_web_facts"
HERE = ("in_cellar", "opened")
NEVER_HERE = ("on_order", "cancelled", "arrived_broken")  # that were ordered: dbt's never_here has the same
FAULTY = ("corked", "flawed_premox", "flawed_other")
LEAVES = ("consumed", "gifted", *FAULTY)  # after these the bottle is gone
TASTINGS = ("opened", *LEAVES)
MISTAKE = "entered_by_mistake"  # the event of a bottle that never was
# What comes first in the life of a bottle, whatever the dates say. Of what became of an order an arrival counts before
# a cancellation: a bottle that somebody had in hand did come.
_FIRST = ("ordered", "acquired", "arrived_broken", "cancelled")
_IN_WORDS = {  # that do not say it by themselves
    "gifted": "given away",
    "corked": "found corked",
    "flawed_premox": "found faulty",
    "flawed_other": "found faulty",
}
# The status after an event that is not called like it.
_STATUS_AFTER = {"ordered": "on_order", "acquired": "in_cellar"}


def bottles(lake: Lake) -> dict[str, dict[str, Any]]:
    """Every bottle the lake knows, gone ones included, by bottle_id: its state after its last event."""
    return replayed(wines.latest(lake, EVENTS).values(), units.on_record(lake))[0]


def replayed(
    events: Iterable[Mapping[str, Any]], kept_in: Mapping[str, Mapping[str, Any]]
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """The bottles, and the event_id of what cannot have happened and is left out. dbt's int_bottle_events leaves out
    the same, and mart_review_queue names it. A bottle that was entered by mistake is in neither."""
    found: dict[str, dict[str, Any]] = {}
    left_out = set()
    events = sorted(events, key=_event_order)
    mistakes = {event["bottle_id"] for event in events if event["event_type"] == MISTAKE}
    for event in (event for event in events if event["bottle_id"] not in mistakes):
        status = found.get(event["bottle_id"], {}).get("status")
        if _can_follow(event["event_type"], status):
            _apply(found.setdefault(event["bottle_id"], {"bottle_id": event["bottle_id"]}), event)
        else:
            left_out.add(event["event_id"])
    for state in found.values():
        _fill_in_the_temperature(state, kept_in.get(state["storage_unit"], {}))
    return found, left_out


def _can_follow(kind: str, status: str | None) -> bool:
    """Whether this can happen to a bottle of that status, which is None before its first event."""
    if kind == "acquired":  # once: at first, or when what was ordered arrives
        return status in (None, "on_order")
    if kind in TASTINGS:  # a bottle is opened before it is gone, and goes once
        return status in HERE
    if kind in ("arrived_broken", "cancelled"):
        return status == "on_order"
    return (status is None) == (kind == "ordered") and not (kind == "moved" and status in NEVER_HERE)


def _fill_in_the_temperature(state: dict[str, Any], unit: Mapping[str, Any]) -> None:
    """A bottle without a temperature of its own is as cold as its unit; where nobody said, the default is assumed. One
    that never arrived has none."""
    if state["status"] in NEVER_HERE:
        state["storage_temp_basis"] = None
        return
    assumed = contracts.load(EVENTS).custom("default", "storage_temp_c")
    said = {"bottle": state["storage_temp_c"], "storage_unit": unit.get("storage_temp_c"), "assumed": assumed}
    state["storage_temp_basis"] = next(who for who, degrees in said.items() if degrees is not None)
    state["storage_temp_c"] = said[state["storage_temp_basis"]]


def bottle_state(lake: Lake, bottle_id: str) -> dict[str, Any] | None:
    return bottles(lake).get(bottle_id)


def bottle_among(known: Mapping[str, dict[str, Any]], bottle_id: str) -> dict[str, Any]:
    if bottle_id not in known:
        raise ValueError(f"There is no bottle {str(bottle_id)[:60]!r} in this cellar.")
    return known[bottle_id]


def ended(bottle: Mapping[str, Any]) -> str:
    """How a bottle left the cellar, and when, in words."""
    how = _IN_WORDS.get(bottle["status"], bottle["status"].replace("_", " "))
    since = bottle["status_since"]
    return f"{how} on {settings.day_of(since)}" if since else f"{how}, nobody said when"


def refuse_unless_it_arrived(bottle: Mapping[str, Any]) -> None:
    """Nothing can be done with a bottle that is on order, was cancelled or came broken."""
    if bottle["status"] not in NEVER_HERE:
        return
    if bottle["status"] == "on_order":
        day = f"since {bottle['purchase_date']}" if bottle["purchase_date"] else ""
    else:
        since = bottle["status_since"]
        day = f"on {settings.day_of(since)}" if since else ""
    then = "Record its arrival first, with record_arrival." if bottle["status"] == "on_order" else ""
    raise ValueError(
        f"The bottle {bottle['bottle_id']} is not here: {bottle['status'].replace('_', ' ')}, {day or 'nobody said when'}."
        f" {then or 'If that is wrong, take it back with take_back.'}"
    )


def as_kept(value: Any) -> Any:
    """A time or a day as the lake keeps it, so that a new line can be compared with those on record."""
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    return value.isoformat() if isinstance(value, date) else value


def _event_order(event: Mapping[str, Any]) -> tuple[Any, ...]:
    """Ordered and acquired first, whatever the dates say, then in time, and drunk last of what happened at one time.
    Without a date an opening comes first and an end last. dbt's int_bottle_events orders alike."""
    kind, at = event["event_type"], event["occurred_at"]
    rank = {"moved": 1, "corrected": 1, "opened": 2}.get(kind, 3)
    ends_some_day = kind in LEAVES and at is None
    first = _FIRST.index(kind) if kind in _FIRST else len(_FIRST)
    return first, ends_some_day, at or "", rank, event["recorded_at"], event["event_id"]


def _apply(state: dict[str, Any], event: Mapping[str, Any]) -> None:
    kind, unit = event["event_type"], state.get("storage_unit")
    if event["storage_unit"] not in (None, unit):
        # The slot and the temperature are those of the place the bottle leaves, also when nobody said which that was.
        state |= {"rack_slot": None, "storage_temp_c": None}
    for column in ("wine_id", "order_id", "expected_arrival", "photo_sha256", *PLACE, *BOUGHT):
        state[column] = event[column] if event[column] is not None else state.get(column)
    if kind not in ("moved", "corrected"):
        state["status"] = _STATUS_AFTER.get(kind, kind)
        state["status_since"] = event["occurred_at"]
        state["status_recorded_at"] = event["recorded_at"]
    if state["status"] in NEVER_HERE:
        state |= dict.fromkeys(PLACE)
    state["acquired_at"] = event["occurred_at"] if kind == "acquired" else state.get("acquired_at")
    state["opened_at"] = event["occurred_at"] if kind == "opened" else state.get("opened_at")


@contextmanager
def alone(lake: Lake) -> Iterator[None]:
    """One writer at a time, also between programs: what it finds on record still holds when it writes."""
    lock = lake.root / ".build" / "cellar.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as handle:
        # The system lets go of the lock when its holder ends, however that ends.
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


@contextmanager
def changing(lake: Lake, dry_run: bool = False) -> Iterator[Change]:
    """A change to the cellar, alone."""
    with alone(lake):
        yield Change(lake, dry_run)


class Change:
    """What is on record, the lines to add, and what the caller should be told.

    The lines are gathered, checked together, then written, photos before what points at them.
    """

    def __init__(self, lake: Lake, dry_run: bool = False):
        self.lake, self.now, self.count, self.dry_run = lake, settings.utcnow(), 0, dry_run
        self.said = list(wines.latest(lake, WINES).values())
        self.events, self.noted = wines.latest(lake, EVENTS), wines.latest(lake, NOTES)
        self.units, self.purposes = units.on_record(lake), wines.latest(lake, PURPOSES)
        self.wines, self.corrected = wines.merged(self.said), wines.names_before(self.said)
        self.bottles, self.left_out = replayed(self.events.values(), self.units)
        self.lines: dict[str, list[dict[str, Any]]] = {
            t: [] for t in (PHOTOS, WINES, EVENTS, NOTES, PURPOSES, units.UNITS, WEB)
        }
        self.messages: list[str] = []

    def bottle(self, bottle_id: str) -> dict[str, Any]:
        return bottle_among(self.bottles, bottle_id)

    def notes(self, taken_back: bool = False) -> list[dict[str, Any]]:
        """The tastings that count, with those of this change, or the ones that were taken back."""
        new = {line["note_id"]: _kept(NOTES, line) for line in self.lines[NOTES]}
        notes = (self.noted | new).values()
        return [note for note in notes if bool(note["taken_back"]) == taken_back]

    def first_said(self, table: str, **of: Any) -> datetime:
        """When this was first written down. What adds to it later is a line of its own, with a later time."""
        said = [line["recorded_at"] for line in self.lake.rows(table) if of.items() <= line.items()]
        return datetime.fromisoformat(min(said)) if said else self.now

    def mistakes(self) -> set[str]:
        """The bottles that were entered by mistake."""
        return {e["bottle_id"] for e in self.events.values() if e["event_type"] == MISTAKE}

    def called(self, wine_id: str) -> list[wines.Facts]:
        """A wine as it is on record, and once more under each name that was corrected from a later photo."""
        wine = self.wines.get(wine_id, {})
        return [wine | names for names in ({}, *self.names_before.get(wine_id, ()))]

    @cached_property
    def on_pages(self) -> dict[str, wines.Facts]:
        return pages.in_names(self.lake)

    @cached_property
    def names_before(self) -> dict[str, list[wines.Facts]]:
        """The names a wine had, and the whole cuvée of one that the label showed in part: a clearer photo has that."""
        whole = {
            wine_id: [{"cuvee": parts["cuvee"]}]
            for wine_id, parts in self.on_pages.items()
            if "cuvee" in parts
        }
        return self.corrected | {
            wine_id: [*self.corrected.get(wine_id, []), *names] for wine_id, names in whole.items()
        }

    def name(self, wine_id: str | None, default: str = "") -> str:
        """What the tables call a wine on record: also by what only a page says of it."""
        wine, parts = self.wines.get(wine_id or "", {}), self.on_pages.get(wine_id or "", {})
        return wines.name(pages.whole(wine, parts, self.about(wine_id or "")), default)

    def about(self, wine_id: str) -> list[Mapping[str, Any]]:
        """Every statement about a wine."""
        return [line for line in self.said if line["wine_id"] == wine_id]

    def said_by(self, wine_id: str, column: str) -> str | None:
        """Whose word on one field of a wine counts: the strongest source that states it."""
        said = {line["source"] for line in self.about(wine_id) if line[column] not in (None, [])}
        return next((source for source in contracts.enum(WINES, "source") if source in said), None)

    def say(self, message: str) -> None:
        self.messages.append(message)

    def add(self, table: str, **fields: Any) -> dict[str, Any]:
        """One line. Its key is a new UUID unless given; each line of a change is a microsecond after the last. A key that
        this change has a line for already gets this one in its place."""
        contract = contracts.load(table)
        key, latest = itemgetter(*contract.primary_key), contract.custom("latestBy")
        self.count += 1
        line = {contract.primary_key[0]: str(uuid.uuid4())} | fields
        line[latest] = self.now + timedelta(microseconds=self.count)
        on_record: dict[str, Mapping[Any, Mapping[str, Any]]] = {
            EVENTS: self.events,
            NOTES: self.noted,
            PURPOSES: self.purposes,
        }
        if before := on_record.get(table, {}).get(key(line)):
            # The computer that wrote that one can have a clock that is ahead of this one's.
            line[latest] = max(
                line[latest], datetime.fromisoformat(before[latest]) + timedelta(microseconds=1)
            )
        self.lines[table] = [other for other in self.lines[table] if key(other) != key(line)] + [line]
        return line

    def event(self, bottle_id: str, event_type: str, **fields: Any) -> dict[str, Any]:
        return self.add(
            EVENTS, **{"bottle_id": bottle_id, "event_type": event_type, "occurred_at": self.now} | fields
        )

    def again(self, table: str, line: Mapping[str, Any], **new: Any) -> dict[str, Any]:
        """A line on record once more, with what is said now in place of what it said there: of two lines with one key
        the later counts."""
        contract = contracts.load(table)
        kinds: dict[str, Callable[[str], Any]] = {
            "timestamp": datetime.fromisoformat,
            "date": date.fromisoformat,
        }
        typed = {
            k: kinds.get(contract.spec(k)["logicalType"], lambda v: v)(v)
            for k, v in line.items()
            if v is not None and k != contract.custom("latestBy")
        }
        return self.add(table, **typed | new)

    def state(self, wine_id: str, source: str, **facts: Any) -> None:
        """One statement about a wine. `wines` then holds what the tables will say of it."""
        self.said.append(_kept(WINES, self.add(WINES, wine_id=wine_id, source=source, **facts)))
        self.wines[wine_id] = wines.merged(self.about(wine_id))[wine_id]

    def replay(self) -> None:
        """Bring `bottles` up to the lines of this change. Until then it holds what was on record before."""
        new = {line["event_id"]: _kept(EVENTS, line) for line in self.lines[EVENTS]}
        self.bottles, self.left_out = replayed((self.events | new).values(), self.units)

    def check(self) -> None:
        for table in self.lines:
            for line in self.lines[table]:
                contracts.complete_row(table, line)
        for wine_id in {line["wine_id"] for line in self.lines[WINES]}:
            refuse_what_cannot_be(self.wines[wine_id])

    def write(self, photo: Photo | None = None) -> None:
        if photo:
            uri = self.lake.blob_uri(self.lake.blob_path(photo.sha256, photo.extension))
            for line in self.lines[PHOTOS]:
                line["hf_blob_uri"] = uri
        self.check()
        if self.dry_run:
            return
        if photo and self.lines[PHOTOS]:
            self.lake.put_blob(photo.data, photo.extension)
        for table, lines in self.lines.items():
            self.lake.append(table, lines)
        said = [line["recorded_at"] for table in (WINES, EVENTS, NOTES, WEB) for line in self.lines[table]]
        self.lake.last_change = as_kept(min(said)) if said else None


def _kept(table: str, line: Mapping[str, Any]) -> dict[str, Any]:
    return {k: as_kept(v) for k, v in contracts.complete_row(table, line).items()}
