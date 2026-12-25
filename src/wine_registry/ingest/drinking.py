"""A wine that was drunk and what the owner thought of it: a bottle of the cellar, or a wine that was never in it.

When it was is what the person says. A day that nobody named stays unknown: it is not today.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from .. import contracts, settings
from ..lake import Lake
from .change import EVENTS, FAULTY, HERE, LEAVES, NOTES, Change, ended, refuse_unless_it_arrived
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
    again: bool = False  # they said that it was another time than the one on record
    under_way: bool = False  # they are drinking it, and nobody named a day: it is now

    @property
    def says_something(self) -> bool:
        """More than that they drank it."""
        return bool(self.taste or self.served or (self.occurred_at and not self.under_way))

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
    known = (*TASTE, *SERVED, "occurred_at", "finished", "again")
    if unknown := [str(k)[:60] for k in stated if k not in known]:
        raise ValueError(f"Unknown: {', '.join(unknown)}. A tasting takes {', '.join(known)}.")
    taste, served = ({c: stated[k] for k, c in names.items() if k in stated} for names in (TASTE, SERVED))
    now = settings.utcnow()
    contracts.complete_row(NOTES, {"note_id": "-", "wine_id": "x", "recorded_at": now} | taste | served)
    finished, again = bool(stated.get("finished")), bool(stated.get("again"))
    return Tasting(taste, served, when(stated.get("occurred_at")), finished, again=again)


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
    if isinstance(stated, datetime):
        day, is_to_come = settings.day_of(stated), stated > settings.utcnow()
    else:
        day, is_to_come = stated, stated > settings.latest_day()
    if is_to_come:
        raise ValueError(f"{day} is still to come: occurred_at is a day that has been, or today.")
    return stated


def of_a_bottle(
    change: Change,
    bottle: Mapping[str, Any],
    status: str,
    tasting: Tasting,
    photo_sha256: str | None = None,
    call: str | None = None,
    *,
    instead: bool = False,
) -> tuple[str | None, str | None]:
    """Give a bottle of the cellar its new status, and note what was thought of it: the ids of the event and the note.
    Of one that has this status already, it adds the day or the taste that is not on record yet. A `call` is the id of
    a call that has no photo to tell it by. `instead`: one that `ended_otherwise` gets this status in place of its own."""
    if instead and ended_otherwise(bottle, status):
        return _put_right(change, bottle, status, tasting, photo_sha256)
    if bottle["status"] in LEAVES and not says_more(change, bottle, status, tasting):
        raise ValueError(_already_gone(change, bottle, status))
    refuse_unless_it_arrived(bottle)
    occurred = _time_of(change, bottle, tasting)
    if occurred and bottle["status"] == status:
        _refuse_another_day(change, bottle, occurred)
    event_id = None
    if bottle["status"] != status:
        about_it = {"occurred_at": occurred} | ({"event_id": call} if call else {})
        event_id = change.event(bottle["bottle_id"], status, **about_it)["event_id"]
        if occurred is None:
            change.say(
                f"Nobody said when, so no day is on record. If they remember it, log_tasting with {status} and"
                " occurred_at adds it."
            )
    elif _is_the_day(bottle, tasting):
        event_id = add_the_day(change, bottle, occurred)
    return event_id, _note_of(change, bottle, tasting, occurred, photo_sha256, call)


def ended_otherwise(bottle: Mapping[str, Any], status: str) -> bool:
    """Whether this says of a bottle that is gone that it ended another way: it was drunk, and turns out to have been
    corked, or the other way round. Then the person may mean the same bottle, and not another one of the wine."""
    ends = ("consumed", *FAULTY)
    return bottle["status"] in ends and status in ends and status != bottle["status"]


def _put_right(
    change: Change, bottle: Mapping[str, Any], status: str, tasting: Tasting, photo_sha256: str | None
) -> tuple[str, str | None]:
    """The event that ended it is written again with this status. A day on record stays."""
    occurred = _time_of(change, bottle, tasting)
    if occurred:
        _refuse_another_day(change, bottle, occurred)
    event_id = _its_event_again(change, bottle, status, occurred if _is_the_day(bottle, tasting) else None)
    if occurred is None and bottle["status_since"]:
        occurred = datetime.fromisoformat(bottle["status_since"])
    return event_id, _note_of(change, bottle, tasting, occurred, photo_sha256)


def _time_of(change: Change, bottle: Mapping[str, Any], tasting: Tasting) -> datetime | None:
    since = known_since(bottle)
    occurred = tasting.at(change.now, since)
    refuse_before(since, occurred, _what_happened(bottle))
    return occurred


def _note_of(
    change: Change,
    bottle: Mapping[str, Any],
    tasting: Tasting,
    occurred: datetime | None,
    photo_sha256: str | None,
    call: str | None = None,
) -> str | None:
    about = given(tasting.taste | {"photo_sha256": photo_sha256})
    if not about:
        return None
    ids = {"note_id": call} if call else {}
    opened = datetime.fromisoformat(bottle["opened_at"]) if bottle["opened_at"] else occurred
    return change.add(NOTES, **ids, bottle_id=bottle["bottle_id"], opened_at=opened, **about)["note_id"]


def _already_gone(change: Change, bottle: Mapping[str, Any], status: str) -> str:
    said = f"The bottle {bottle['bottle_id']} is already gone: {ended(bottle)}."
    if ended_otherwise(bottle, status):
        return f"{said} If they say that this very bottle ended otherwise, log_tasting with `instead` puts it right."
    noted = _notes_of(change, bottle)
    return (
        f"{said} To add to what was said of it, use add_to_tasting with {noted[0]['note_id']}."
        if noted
        else said
    )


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


def _refuse_another_day(change: Change, bottle: Mapping[str, Any], moment: datetime) -> None:
    last = bottle["status_since"]
    if last is None:
        refuse_after(
            first_noted(change, bottle), moment, f"The bottle {bottle['bottle_id']}: {ended(bottle)}"
        )
    elif bottle["status"] in LEAVES and not is_between(bottle["opened_at"] or last, moment, last):
        raise ValueError(
            f"The bottle {bottle['bottle_id']} is already gone: {ended(bottle)}, and not on {settings.day_of(moment)}."
            " To add to that very bottle, leave the day out."
        )


def is_between(first: str, moment: datetime, last: str) -> bool:
    """Is it one of the days from the first to the last? Those two as the lake keeps them."""
    return settings.day_of(first) <= settings.day_of(moment) <= settings.day_of(last)


def is_this_evening(began: str | None, evening: datetime) -> bool:
    """Is a wine that they drink on that evening, a Tasting.at, the one they began then? An evening does not end at
    midnight."""
    if began is None:
        return False
    hours = timedelta(hours=settings.config("extraction")["purpose"]["one_evening_hours"])
    same_day = settings.day_of(began) == settings.day_of(evening)
    return same_day or abs(evening - datetime.fromisoformat(began)) < hours


def was_here(bottle: Mapping[str, Any], evening: datetime) -> bool:
    """Can they have drunk of this bottle on that evening? Not when it came or was opened later, or was empty by then."""
    day, since, last = settings.day_of(evening), known_since(bottle), bottle["status_since"]
    is_gone = bottle["status"] in LEAVES and last is not None and settings.day_of(last) < day
    return not is_gone and (since is None or settings.day_of(since) <= day)


def _is_the_day(bottle: Mapping[str, Any], tasting: Tasting) -> bool:
    return bottle["status_since"] is None and tasting.occurred_at is not None


def add_the_day(change: Change, bottle: Mapping[str, Any], occurred: datetime | None) -> str:
    """The event and the notes of a bottle again, with the day that is remembered now."""
    return _its_event_again(change, bottle, bottle["status"], occurred)


def _its_event_again(
    change: Change, bottle: Mapping[str, Any], status: str, occurred: datetime | None
) -> str:
    """The event that gave a bottle its status once more, with the status it had in truth, and the day if that is new."""
    of_it = (e for e in change.events.values() if e["bottle_id"] == bottle["bottle_id"])
    event = next(
        e for e in of_it if e["event_type"] == bottle["status"] and e["event_id"] not in change.left_out
    )
    change.again(EVENTS, event, event_type=status, **given({"occurred_at": occurred}))
    for note in _notes_of(change, bottle) if occurred else ():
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
    day = occurred and settings.day_of(occurred)
    for note in change.notes():
        if note["wine_id"] != wine_id or tasting.again:
            continue
        if (note["opened_at"] and settings.day_of(note["opened_at"])) == day:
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


def completed(change: Change, note_id: str, tasting: Tasting) -> dict[str, Any]:
    """The note again, with what is said now: words after those it has, the rest in place of what it said there. The
    latest line of a note counts."""
    before = change.noted.get(note_id)
    if before is None or before["taken_back"]:
        raise ValueError(f"There is no tasting {str(note_id)[:60]!r}.")
    now = given(tasting.taste | tasting.served | {"opened_at": tasting.at(change.now)})
    if not now:
        raise ValueError("There is nothing to add to the tasting.")
    if tasting.again:
        raise ValueError(
            "What was another time is a tasting of its own: note the wine once more, with `again`."
        )
    if tasting.served and (before["bottle_id"] or before["own_bottle"]):
        raise ValueError(ONLY_ELSEWHERE)
    if tasting.occurred_at and before["bottle_id"]:
        raise ValueError(
            "The day of a bottle of the cellar goes with the bottle: log_tasting with its status and occurred_at adds it,"
            " when none is on record."
        )
    if before["note_text"] and "note_text" in now:
        now["note_text"] = with_words(before["note_text"], now["note_text"])
    return change.again(NOTES, before, **now)


def with_words(there: str, words: str) -> str:
    """What was said once and what is said now, each on its line. What is there already isn't said twice."""
    return there if has_said(there, words) else f"{there}\n{words}"


def has_said(there: str | None, words: str) -> bool:
    """Was this said there, as remarks of their own? "Flat" is not in "Not flat"."""
    said = _remarks(words)
    return bool(said) and said <= _remarks(there or "")


def _remarks(text: str) -> set[str]:
    """Its lines and their sentences, but for capitals, spaces and the full stop."""
    parts = (" ".join(part.split()).casefold().rstrip(" .!") for part in re.split(r"\n|(?<=[.!?])\s", text))
    return {part for part in parts if part}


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


def first_noted(change: Change, bottle: Mapping[str, Any]) -> datetime:
    """When it was first written down that a bottle has the status it has."""
    return change.first_said(EVENTS, bottle_id=bottle["bottle_id"], event_type=bottle["status"])


def refuse_after(noted: datetime, occurred: datetime, what: str) -> None:
    """What was written down one day did not happen on a later one."""
    if settings.day_of(occurred) > settings.latest_day(noted):
        raise ValueError(
            f"{what}. That was written down on {settings.day_of(noted)}, so it was not on {settings.day_of(occurred)}."
        )


def refuse_before(since: datetime | None, occurred: datetime | None, event: str) -> None:
    if since and occurred and occurred < since:
        raise ValueError(f"occurred_at is before the bottle was {event} ({settings.minute_of(since)}).")
