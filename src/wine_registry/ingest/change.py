"""The state of the cellar, and one change to it: the lines to add, checked together before the first is written.

Everything is an added line; nothing is ever edited. A bottle's state is its events replayed, a wine's facts are the
statements about it merged (wines.py). A change that is refused leaves the lake as it was.
"""

from __future__ import annotations

import fcntl
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

from .. import contracts, settings
from ..lake import Lake
from . import units, wines
from .fields import BOUGHT, PLACE, refuse_what_cannot_be
from .photos import Photo

PHOTOS, WINES, EVENTS, NOTES = (
    "raw_bottle_photos",
    wines.RECORDS,
    "raw_bottle_events",
    "raw_tasting_notes",
)
HERE = ("in_cellar", "opened")
LEAVES = ("consumed", "gifted", "flawed_premox")  # events after which the bottle is gone
TASTINGS = ("opened", *LEAVES)


def bottles(lake: Lake) -> dict[str, dict[str, Any]]:
    """Every bottle the lake knows, gone ones included, by bottle_id: its state after its last event."""
    return _replayed(wines.latest(lake, EVENTS).values(), units.on_record(lake))


def _replayed(
    events: Iterable[Mapping[str, Any]], kept_in: Mapping[str, Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """dbt's int_bottle_events leaves out the same events, and mart_review_queue names them."""
    found: dict[str, dict[str, Any]] = {}
    for event in sorted(events, key=_event_order):
        state = found.get(event["bottle_id"])
        if (event["event_type"] == "acquired") != (state is None):
            continue  # of a bottle that was never acquired, or acquired a second time
        if state and state["status"] in LEAVES and event["event_type"] in TASTINGS:
            continue  # a bottle is opened before it is gone, and goes once
        _apply(found.setdefault(event["bottle_id"], {"bottle_id": event["bottle_id"], "status": None}), event)
    for state in found.values():
        _fill_in_the_temperature(state, kept_in.get(state["storage_unit"], {}))
    return found


def _fill_in_the_temperature(state: dict[str, Any], unit: Mapping[str, Any]) -> None:
    """A bottle without a temperature of its own is as cold as its unit; where nobody said, the default is assumed."""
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


def as_kept(value: Any) -> Any:
    """A time or a day as the lake keeps it, so that a new line can be compared with those on record."""
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    return value.isoformat() if isinstance(value, date) else value


def _event_order(event: Mapping[str, Any]) -> tuple[Any, ...]:
    """Acquired first, whatever the dates say, then in time, and drunk last of what happened at one time. dbt's
    int_bottle_events orders alike."""
    kind = event["event_type"]
    rank = {"moved": 1, "corrected": 1, "opened": 2}.get(kind, 3)
    return kind != "acquired", event["occurred_at"], rank, event["recorded_at"], event["event_id"]


def _apply(state: dict[str, Any], event: Mapping[str, Any]) -> None:
    kind, unit = event["event_type"], state.get("storage_unit")
    if event["storage_unit"] not in (None, unit):
        # The slot and the temperature are those of the place the bottle leaves, also when nobody said which that was.
        state |= {"rack_slot": None, "storage_temp_c": None}
    for column in ("wine_id", "photo_sha256", *PLACE, *BOUGHT):
        state[column] = event[column] if event[column] is not None else state.get(column)
    if kind in ("acquired", *TASTINGS):
        state["status"] = "in_cellar" if kind == "acquired" else kind
        state["status_since"] = event["occurred_at"]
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
        self.wines, self.bottles = wines.merged(self.said), bottles(lake)
        self.lines: dict[str, list[dict[str, Any]]] = {
            t: [] for t in (PHOTOS, WINES, EVENTS, NOTES, units.UNITS)
        }
        self.messages: list[str] = []

    def bottle(self, bottle_id: str) -> dict[str, Any]:
        return bottle_among(self.bottles, bottle_id)

    def say(self, message: str) -> None:
        self.messages.append(message)

    def add(self, table: str, **fields: Any) -> dict[str, Any]:
        """One line. Its key is a new UUID unless given; each line of a change is a microsecond after the last."""
        contract = contracts.load(table)
        self.count += 1
        line = {contract.primary_key[0]: str(uuid.uuid4())} | fields
        line[contract.custom("latestBy")] = self.now + timedelta(microseconds=self.count)
        self.lines[table].append(line)
        return line

    def event(self, bottle_id: str, event_type: str, **fields: Any) -> dict[str, Any]:
        return self.add(
            EVENTS, **{"bottle_id": bottle_id, "event_type": event_type, "occurred_at": self.now} | fields
        )

    def state(self, wine_id: str, source: str, **facts: Any) -> None:
        """One statement about a wine. `wines` then holds what the tables will say of it."""
        self.said.append(_kept(WINES, self.add(WINES, wine_id=wine_id, source=source, **facts)))
        about = [other for other in self.said if other["wine_id"] == wine_id]
        self.wines[wine_id] = wines.merged(about)[wine_id]

    def replay(self) -> None:
        """Bring `bottles` up to the lines of this change. Until then it holds what was on record before."""
        new = [_kept(EVENTS, line) for line in self.lines[EVENTS]]
        self.bottles = _replayed(
            [*wines.latest(self.lake, EVENTS).values(), *new], units.on_record(self.lake)
        )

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


def _kept(table: str, line: Mapping[str, Any]) -> dict[str, Any]:
    return {k: as_kept(v) for k, v in contracts.complete_row(table, line).items()}
