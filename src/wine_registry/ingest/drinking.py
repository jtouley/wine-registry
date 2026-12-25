"""A wine that was drunk and what the owner thought of it: a bottle of the cellar, or a wine that was never in it.

When it was is what the person says. A day that nobody named stays unknown: it is not today.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from .. import contracts, settings
from . import wines
from .change import LEAVES, NOTES, Change, ended, refuse_unless_it_arrived
from .fields import given

# What a caller says, and the column that holds it.
TASTE = {
    "score": "personal_score_10",
    "notes": "note_text",
    "paired_dish": "paired_dish",
    "would_rebuy": "would_rebuy",
    "acidity": "acidity",
    "minerality": "minerality",
    "tannin": "tannin",
    "oak_perception": "oak_perception",
    "finish_length": "finish_length",
}
SERVED = {"venue": "venue", "menu_price": "menu_price_usd", "menu_price_for": "menu_price_for"}
ONLY_ELSEWHERE = f"{', '.join(SERVED)}: these are for a wine drunk elsewhere, not for a bottle of their own."


@dataclass(frozen=True)
class Tasting:
    """What was said about drinking a wine: how it was, as columns of raw_tasting_notes, and who served it for how
    much, which only a wine drunk elsewhere has."""

    taste: dict[str, Any] = field(default_factory=dict)
    served: dict[str, Any] = field(default_factory=dict)
    occurred_at: datetime | date | None = None  # a day when nobody said at what time
    finished: bool = False
    own_bottle: bool | None = None

    def as_one_of_several(self) -> Tasting:
        """What holds for each of several wines drunk together: where and when, not a score or a price."""
        return replace(self, taste={}, served={k: v for k, v in self.served.items() if k == "venue"})

    def at(self, now: datetime, since: datetime | None = None) -> datetime | None:
        """The time to record. Of a day it is where the day begins; today it is now, and on the day of `since`, which
        is on record as before it, that."""
        day = self.occurred_at
        if day is None or isinstance(day, datetime):
            return day
        begins, ends = settings.start_of(day), settings.start_of(day + timedelta(days=1))
        if begins <= now < ends:
            return now
        return since if since and begins <= since < ends else begins


def said(fields: Mapping[str, Any]) -> Tasting:
    """Checked before anything is written; raises for a name or a value that raw_tasting_notes does not hold."""
    stated = given(fields)
    known = (*TASTE, *SERVED, "occurred_at", "finished")
    if unknown := [str(k)[:60] for k in stated if k not in known]:
        raise ValueError(f"Unknown: {', '.join(unknown)}. A tasting takes {', '.join(known)}.")
    taste, served = ({c: stated[k] for k, c in names.items() if k in stated} for names in (TASTE, SERVED))
    now = settings.utcnow()
    contracts.complete_row(NOTES, {"note_id": "-", "wine_id": "x", "recorded_at": now} | taste | served)
    return Tasting(taste, served, when(stated.get("occurred_at")), bool(stated.get("finished")))


def when(stated: datetime | date | str | None) -> datetime | date | None:
    """A time as the lake keeps it, or a day: midnight without a zone is a day that was written as a time."""
    if isinstance(stated, str):
        stated = datetime.fromisoformat(stated)
    if isinstance(stated, datetime):
        if stated.tzinfo:
            stated = stated.astimezone(UTC).replace(tzinfo=None)
        elif stated.time() == time():
            stated = stated.date()
    if stated is None:
        return None
    begins = stated if isinstance(stated, datetime) else settings.start_of(stated)
    if begins > settings.utcnow():
        raise ValueError("occurred_at is in the future")
    return stated


def of_a_bottle(
    change: Change,
    bottle: Mapping[str, Any],
    status: str,
    tasting: Tasting,
    photo_sha256: str | None = None,
    note_id: str | None = None,
) -> tuple[str | None, str | None]:
    """Give a bottle of the cellar its new status, and note what was thought of it: the ids of the event and the note."""
    if bottle["status"] in LEAVES:
        raise ValueError(f"The bottle is already gone: {ended(bottle)}.")
    refuse_unless_it_arrived(bottle)
    since = known_since(bottle)
    occurred = tasting.at(change.now, since)
    arrived = bottle["order_id"] and bottle["acquired_at"]
    refuse_before(since, occurred, "opened" if bottle["opened_at"] else "here" if arrived else "bought")
    event_id = None
    if bottle["status"] != status:
        event_id = change.event(bottle["bottle_id"], status, occurred_at=occurred)["event_id"]
        if occurred is None:
            change.say("Nobody said when, so no day is on record.")
    about = given(tasting.taste | {"photo_sha256": photo_sha256})
    if about:
        ids = {"note_id": note_id} if note_id else {}
        opened = datetime.fromisoformat(bottle["opened_at"]) if bottle["opened_at"] else occurred
        line = change.add(NOTES, **ids, bottle_id=bottle["bottle_id"], opened_at=opened, **about)
        note_id = line["note_id"]
    return event_id, note_id if about else None


def of_a_wine(
    change: Change,
    wine_id: str,
    tasting: Tasting,
    photo_sha256: str | None = None,
    note_id: str | None = None,
) -> str:
    """A wine drunk that was never in the cellar, also without a word on its taste. Returns the id of the note."""
    occurred = tasting.at(change.now)
    for note in _notes_on(change, wine_id):
        if str(note["opened_at"])[:10] == str(occurred)[:10]:
            on = "on that day" if occurred else "on a day nobody named"
            change.say(
                f"{wine_id} is on record as drunk {on} already (note {note['note_id']}): this is a second time."
            )
    line = change.add(
        NOTES,
        **({"note_id": note_id} if note_id else {}),
        wine_id=wine_id,
        opened_at=occurred,
        own_bottle=tasting.own_bottle,
        photo_sha256=photo_sha256,
        **tasting.served,
        **tasting.taste,
    )
    return line["note_id"]


def known_already(change: Change, wine_id: str, tasting: Tasting, note_id: str | None = None) -> str | None:
    """Where it is on record already, for a note that would tell nothing new: of a call that comes a second time, and
    of a past wine of which they only say that they had it."""
    notes = _notes_on(change, wine_id)
    if note_id in [note["note_id"] for note in notes]:
        return f"by the same call (note {note_id})"
    if not tasting.own_bottle or tasting.occurred_at or tasting.taste:
        return None
    if had := [note["note_id"] for note in notes if note["own_bottle"]]:
        return f"in note {had[0]}"
    gone = (b for b in change.bottles.values() if b["wine_id"] == wine_id and b["status"] in LEAVES)
    return next((f"as bottle {b['bottle_id']}, {ended(b)}" for b in gone), None)


def _notes_on(change: Change, wine_id: str) -> list[Mapping[str, Any]]:
    """The notes about a wine that was never in the cellar: on record, and of this change."""
    notes = [*wines.latest(change.lake, NOTES).values(), *change.lines[NOTES]]
    return [note for note in notes if note.get("wine_id") == wine_id]


def completed(change: Change, note_id: str, tasting: Tasting) -> dict[str, Any]:
    """The note again, with what is said now in place of what it said there. The latest line of a note counts."""
    before = wines.latest(change.lake, NOTES).get(note_id)
    if before is None:
        raise ValueError(f"There is no tasting {str(note_id)[:60]!r}.")
    now = given(tasting.taste | tasting.served | {"opened_at": tasting.at(change.now)})
    if not now:
        raise ValueError("There is nothing to add to the tasting.")
    if tasting.served and (before["bottle_id"] or before["own_bottle"]):
        raise ValueError(ONLY_ELSEWHERE)
    if tasting.occurred_at and before["bottle_id"]:
        raise ValueError("occurred_at can be added to a wine drunk elsewhere, not to a bottle of the cellar.")
    return change.again(NOTES, before, **now)


def known_since(bottle: Mapping[str, Any]) -> datetime | None:
    """The last day on record before the bottle is opened or gone: when it was opened, or else arrived with an order, or
    else was bought. The time at which it was entered here is none: it may have been drunk before that."""
    if last := bottle["opened_at"] or (bottle["order_id"] and bottle["acquired_at"]):
        return datetime.fromisoformat(last)
    return settings.start_of(date.fromisoformat(bottle["purchase_date"])) if bottle["purchase_date"] else None


def refuse_before(since: datetime | None, occurred: datetime | None, event: str) -> None:
    if since and occurred and occurred < since:
        raise ValueError(f"occurred_at is before the bottle was {event} ({since:%Y-%m-%d %H:%M} UTC).")
