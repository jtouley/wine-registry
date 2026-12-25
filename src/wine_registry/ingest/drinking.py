"""A wine that was drunk and what the owner thought of it: a bottle of the cellar, or a wine that was never in it.

When it was is what the person says. A day that nobody named stays unknown: it is not today.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from .. import contracts, settings
from ..lake import Lake
from .change import EVENTS, HERE, LEAVES, NOTES, Change, ended, refuse_unless_it_arrived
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
OF_ONE_WINE = (
    *TASTE,
    "menu_price",
    "menu_price_for",
)  # what does not hold for each of several wines drunk together
# Where nobody said where the owner is, their day may have begun already: somewhere it has, this long before.
_FIRST_TO_SEE_A_DAY = timedelta(hours=14)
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
        if now < ends and (begins <= now or not settings.time_zone()):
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
    ahead = timedelta() if isinstance(stated, datetime) or settings.time_zone() else _FIRST_TO_SEE_A_DAY
    if begins - ahead > settings.utcnow():
        raise ValueError(f"{stated:%Y-%m-%d} is still to come: occurred_at is a day that has been, or today.")
    return stated


def of_a_bottle(
    change: Change,
    bottle: Mapping[str, Any],
    status: str,
    tasting: Tasting,
    photo_sha256: str | None = None,
    call: str | None = None,
) -> tuple[str | None, str | None]:
    """Give a bottle of the cellar its new status, and note what was thought of it: the ids of the event and the note.
    Of one that has this status already, it adds the day or the taste that is not on record yet. A `call` is the id of
    a call that has no photo to tell it by."""
    bottle_id, noted = bottle["bottle_id"], _notes_of(change, bottle)
    if bottle["status"] in LEAVES and not says_more(change, bottle, status, tasting):
        more = (
            f" To add to what was said of it, use add_to_tasting with {noted[0]['note_id']}." if noted else ""
        )
        raise ValueError(f"The bottle {bottle_id} is already gone: {ended(bottle)}.{more}")
    refuse_unless_it_arrived(bottle)
    since = known_since(bottle)
    occurred = tasting.at(change.now, since)
    refuse_before(since, occurred, _what_happened(bottle))
    event_id = None
    if bottle["status"] != status:
        about_it = {"occurred_at": occurred} | ({"event_id": call} if call else {})
        event_id = change.event(bottle_id, status, **about_it)["event_id"]
        if occurred is None:
            change.say(
                f"Nobody said when, so no day is on record. If they remember it, log_tasting with {status} and"
                " occurred_at adds it."
            )
    elif _is_the_day(bottle, tasting):
        event_id = _add_the_day(change, bottle, occurred, noted)
    about = given(tasting.taste | {"photo_sha256": photo_sha256})
    if not about:
        return event_id, None
    ids = {"note_id": call} if call else {}
    opened = datetime.fromisoformat(bottle["opened_at"]) if bottle["opened_at"] else occurred
    return event_id, change.add(NOTES, **ids, bottle_id=bottle_id, opened_at=opened, **about)["note_id"]


def would_add(lake: Lake, bottle: Mapping[str, Any], status: str, fields: Mapping[str, Any]) -> bool:
    """Whether log_tasting has anything to record of this bottle: a new status, or more about the one it has."""
    refuse_unless_it_arrived(bottle)
    if bottle["status"] in HERE and bottle["status"] != status:
        return True
    return says_more(Change(lake, dry_run=True), bottle, status, said(fields))


def says_more(change: Change, bottle: Mapping[str, Any], status: str, tasting: Tasting) -> bool:
    """Is there something to add to a bottle that has this status already: a day where none is on record, or how it was?
    Of one that is gone that is said once, and then belongs to the note that is there."""
    if bottle["status"] != status:
        return False
    if tasting.taste:
        return status == "opened" or not _notes_of(change, bottle)
    return _is_the_day(bottle, tasting)


def _is_the_day(bottle: Mapping[str, Any], tasting: Tasting) -> bool:
    return bottle["status_since"] is None and tasting.occurred_at is not None


def _add_the_day(
    change: Change, bottle: Mapping[str, Any], occurred: datetime | None, noted: list[dict[str, Any]]
) -> str:
    """The event and the notes of a bottle again, with the day that is remembered now."""
    of_it = (e for e in change.events.values() if e["bottle_id"] == bottle["bottle_id"])
    event = next(
        e for e in of_it if e["event_type"] == bottle["status"] and e["event_id"] not in change.left_out
    )
    change.again(EVENTS, event, occurred_at=occurred)
    for note in noted:
        if note["opened_at"] is None:
            change.again(NOTES, note, opened_at=occurred)
    return event["event_id"]


def _notes_of(change: Change, bottle: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [note for note in change.notes() if note["bottle_id"] == bottle["bottle_id"]]


def of_a_wine(
    change: Change,
    wine_id: str,
    tasting: Tasting,
    photo: Mapping[str, Any] | None = None,
    note_id: str | None = None,
) -> str:
    """A wine drunk that was never in the cellar, also without a word on its taste, with the `photo` and the label it was
    read from. Returns the id of the note."""
    occurred = tasting.at(change.now)
    for note in _notes_on(change, wine_id):
        if _day(note["opened_at"]) == _day(occurred):
            on = "on that day" if occurred else "on a day nobody named"
            change.say(
                f"{wine_id} is on record as drunk {on} already (note {note['note_id']}), so it is there twice now. Ask"
                " whether it was a second bottle. If not, take_back_tasting takes one of the two back."
            )
    line = change.add(
        NOTES,
        **({"note_id": note_id} if note_id else {}),
        wine_id=wine_id,
        opened_at=occurred,
        own_bottle=tasting.own_bottle,
        **(photo or {}),
        **tasting.served,
        **tasting.taste,
    )
    return line["note_id"]


def known_already(change: Change, wine_id: str, tasting: Tasting) -> str | None:
    """Where it is on record already, for a note that would tell nothing new: what was said of it word for word, only the
    day, as with the front and the back of one bottle, or only that they had it."""
    notes = _notes_on(change, wine_id)
    said = {**tasting.taste, **tasting.served}
    for note in notes:
        same = all(note[column] == value for column, value in said.items())
        when = _day(note["opened_at"]) == _day(tasting.at(change.now))
        if (
            (tasting.taste or tasting.occurred_at)
            and same
            and when
            and note["own_bottle"] == tasting.own_bottle
        ):
            return (
                f"in note {note['note_id']}, {'with the same words' if tasting.taste else 'on the same day'}"
            )
    if not tasting.own_bottle or tasting.occurred_at or tasting.taste:
        return None
    if had := [note["note_id"] for note in notes if note["own_bottle"]]:
        return f"in note {had[0]}"
    gone = (b for b in change.bottles.values() if b["wine_id"] == wine_id and b["status"] in LEAVES)
    return next((f"as bottle {b['bottle_id']}, {ended(b)}" for b in gone), None)


def _day(moment: datetime | str | None) -> date | None:
    return settings.day_of(moment) if moment else None


def _notes_on(change: Change, wine_id: str) -> list[Mapping[str, Any]]:
    """The notes about a wine that was never in the cellar: on record, and of this change."""
    return [note for note in change.notes() if note["wine_id"] == wine_id]


def completed(change: Change, note_id: str, tasting: Tasting) -> dict[str, Any]:
    """The note again, with what is said now in place of what it said there. The latest line of a note counts."""
    before = change.noted.get(note_id)
    if before is None or before["taken_back"]:
        raise ValueError(f"There is no tasting {str(note_id)[:60]!r}.")
    now = given(tasting.taste | tasting.served | {"opened_at": tasting.at(change.now)})
    if not now:
        raise ValueError("There is nothing to add to the tasting.")
    if tasting.served and (before["bottle_id"] or before["own_bottle"]):
        raise ValueError(ONLY_ELSEWHERE)
    if tasting.occurred_at and before["bottle_id"]:
        raise ValueError(
            "The day of a bottle of the cellar goes with the bottle: log_tasting with its status and occurred_at adds it,"
            " when none is on record."
        )
    return change.again(NOTES, before, **now)


def known_since(bottle: Mapping[str, Any]) -> datetime | None:
    """The last day on record before the bottle is opened or gone: when it was opened, or else arrived with an order, or
    else was bought. The time at which it was entered here is none: it may have been drunk before that."""
    if last := bottle["opened_at"] or (bottle["order_id"] and bottle["acquired_at"]):
        return datetime.fromisoformat(last)
    return settings.start_of(date.fromisoformat(bottle["purchase_date"])) if bottle["purchase_date"] else None


def _what_happened(bottle: Mapping[str, Any]) -> str:
    """What the day of known_since is the day of."""
    if bottle["opened_at"]:
        return "opened"
    return "here" if bottle["order_id"] and bottle["acquired_at"] else "bought"


def refuse_before(since: datetime | None, occurred: datetime | None, event: str) -> None:
    if since and occurred and occurred < since:
        raise ValueError(f"occurred_at is before the bottle was {event} ({since:%Y-%m-%d %H:%M} UTC).")
