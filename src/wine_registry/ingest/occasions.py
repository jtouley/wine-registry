"""Which time they drank a wine is meant by what they say of it now: one that is on record, or another.

What is said of a wine that is on record as drunk goes to that time. Another one is only noted when the words say so: that
they had it again, another day, another place. Where several can be meant, they are asked. No word is dropped and no day is
moved to make it fit: rather one question or one entry too many than words on the wrong evening.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .. import settings
from . import drinking
from .change import LEAVES, NOTES, Change, ended

_TEXT, _GIVEN = "note_text", "gifted"


@dataclass(frozen=True)
class Occasion:
    """One time a wine was drunk: a note of it, a bottle of the cellar that is gone, or both."""

    note: Mapping[str, Any] | None
    bottle: Mapping[str, Any] | None = None

    @property
    def elsewhere(self) -> bool:
        return self.note is not None and self.bottle is None and self.note["own_bottle"] is False

    @property
    def wine_id(self) -> str:
        return str((self.bottle or self.note or {})["wine_id"])

    @property
    def ids(self) -> list[str]:
        return [of[key] for of, key in ((self.note, "note_id"), (self.bottle, "bottle_id")) if of]

    @property
    def day(self) -> str | None:
        """When it was drunk, as the lake keeps it: of a bottle, when it was empty."""
        return self.bottle["status_since"] if self.bottle else (self.note or {}).get("opened_at")

    def was_on(self, moment: datetime) -> bool:
        """Was it that day, or between the day the bottle was opened and the day it was empty?"""
        last, opened = self.day, self.bottle and self.bottle["opened_at"]
        return last is not None and drinking.is_between(opened or last, moment, last)

    def holds(self, tasting: drinking.Tasting, now: datetime) -> bool:
        """Is all of this on record there already? Also when nothing was said that could be."""
        note, moment = self.note or {}, None if tasting.under_way else tasting.at(now)
        if moment and not self.was_on(moment):
            return False
        return all(
            drinking.has_said(note.get(_TEXT), value) if column == _TEXT else note.get(column) == value
            for column, value in _stated(tasting).items()
        )

    def differs(self, tasting: drinking.Tasting) -> dict[str, tuple[Any, Any]]:
        """What is on record there and what is said now, where the two cannot both hold."""
        note = self.note or {}
        return {
            column: (note[column], value)
            for column, value in _stated(tasting).items()
            if column != _TEXT and note.get(column) not in (None, value)
        }

    def is_another(self, tasting: drinking.Tasting, change: Change) -> bool:
        """Do the words say that they mean another time than this one?"""
        venue = tasting.served.get("venue")
        if not self.can_be_on_the_day_of(tasting, change):
            return True
        if tasting.own_bottle is False and not self.elsewhere:
            return True
        there = (self.note or {}).get("venue")
        return bool(venue and there and venue.strip().casefold() != there.strip().casefold())

    def can_be_on_the_day_of(self, tasting: drinking.Tasting, change: Change) -> bool:
        """Also when nobody named a day. Of a wine that they were drinking it is the evening on which they said so, which
        need not be today."""
        moment = tasting.at(change.now)
        if moment is None:
            return True
        if tasting.under_way:
            return drinking.is_this_evening(self.day, moment) or self.was_on(moment)
        if self.day:
            return self.was_on(moment)
        # A day can be remembered later, but what was noted by then did not happen after it.
        return settings.day_of(moment) <= settings.day_of(self.first_noted(change))

    def first_noted(self, change: Change) -> datetime:
        if self.bottle:
            return drinking.first_noted(change, self.bottle)
        return change.first_said(NOTES, note_id=self.ids[0])

    def was_just_noted(self, now: datetime) -> bool:
        """So short a time ago that the same words again are a call that came twice."""
        return self.note is not None and just_written(self.note, now)

    def in_words(self) -> str:
        """As in "it is on record as …"."""
        noted = f"note {self.note['note_id']}" if self.note else "without a note"
        if self.bottle:
            return f"bottle {self.bottle['bottle_id']}, {ended(self.bottle)} ({noted})"
        venue = (self.note or {}).get("venue")
        where = " elsewhere" * self.elsewhere + (f", at {venue}," if venue else "")
        when = f" on {settings.day_of(self.day)}" if self.day else f"{'' if venue else ','} nobody said when"
        return f"drunk{where}{when} ({noted})"

    def listed(self) -> dict[str, Any]:
        """For a caller that asks which one is meant."""
        note = self.note or {}
        return {
            "note_id": note.get("note_id"),
            "bottle_id": self.bottle and self.bottle["bottle_id"],
            "own_bottle": not self.elsewhere,
            "opened_on": self.day and str(settings.day_of(self.day)),
            "venue": note.get("venue"),
            "notes": note.get(_TEXT),
            "score": note.get("personal_score_10"),
        }


@dataclass(frozen=True)
class Meant:
    """What was found: the time that is meant, those to ask about with the likeliest first, or none, for another time."""

    times: list[Occasion] = field(default_factory=list)
    known: bool = False  # it says that already
    asks: bool = False


def just_written(line: Mapping[str, Any], now: datetime) -> bool:
    within = timedelta(minutes=settings.config("extraction")["occasions"]["repeated_call_minutes"])
    return abs(now - datetime.fromisoformat(line["recorded_at"])) < within


def on_record(change: Change, wine_id: str) -> list[Occasion]:
    """Each time that this wine was drunk, the latest first, and those of which nobody knows the day after them."""
    gone = {
        b["bottle_id"]: b
        for b in change.bottles.values()
        if b["wine_id"] == wine_id and b["status"] in LEAVES
    }
    notes = [n for n in change.notes() if n["wine_id"] == wine_id or n["bottle_id"] in gone]
    noted = {n["bottle_id"] for n in notes}
    found = [Occasion(n, gone.get(n["bottle_id"])) for n in notes]
    found += [Occasion(None, bottle) for bottle_id, bottle in gone.items() if bottle_id not in noted]
    return sorted(found, key=_when, reverse=True)


def meant(
    change: Change,
    occasions: Iterable[Occasion],
    tasting: drinking.Tasting,
    answer: str | None = None,
    photo_sha256: str | None = None,
) -> Meant:
    """Which of the `occasions` is meant: the one of the `answer`, a note_id or bottle_id, or the one that the words
    leave. A photo that led to one of them before tells a call that came twice from a further time."""
    now, occasions = change.now, [*occasions]
    if answer:
        chosen = [o for o in occasions if answer in o.ids][:1]
        return Meant(chosen, known=any(o.holds(tasting, now) for o in chosen))
    if tasting.again:
        twice = [o for o in occasions if _same_call(o, tasting, photo_sha256, now) and o.holds(tasting, now)]
        return Meant(twice[:1], known=bool(twice))
    if tasting.says_something:
        occasions = [o for o in occasions if not (o.bottle and o.bottle["status"] == _GIVEN)]
    may_be = [o for o in occasions if not o.is_another(tasting, change)]
    same = [o for o in may_be if o.elsewhere == (tasting.own_bottle is False)]
    if not same:
        return Meant(may_be, asks=bool(may_be))
    there = [o for o in same if o.holds(tasting, now)]
    if twice := [o for o in there if o.was_just_noted(now)]:
        return Meant(twice[:1], known=True)
    if there and _says_which(tasting, len(same)):
        return Meant(there[:1], known=True)
    return Meant(same, asks=bool(there) or len(same) > 1 or bool(same[0].differs(tasting)))


def _says_which(tasting: drinking.Tasting, times: int) -> bool:
    """Of what is on record already: is it clear that it is the same time? They can have found a wine as good again, and a
    restaurant can have poured it on two evenings."""
    if tasting.own_bottle is False:
        return times == 1 and tasting.occurred_at is not None
    return times == 1 or not tasting.says_something


def add(change: Change, occasion: Occasion, tasting: drinking.Tasting, photo_sha256: str | None) -> str:
    """Say it of that time: its note once more with what is new, or the first note of a bottle that is gone. Words are
    added to those that are there. Returns the id of the note."""
    if tasting.served and not occasion.elsewhere:
        raise ValueError(drinking.ONLY_ELSEWHERE)
    said, note = _stated(tasting), occasion.note
    if moment := None if tasting.under_way else tasting.at(change.now):
        said |= _remembered(change, occasion, moment)
        note = next((n for n in change.notes() if n["note_id"] in occasion.ids), None)
    if note is None:
        return _first_note(change, occasion.ids[0], said, photo_sha256)
    if note[_TEXT] and _TEXT in said:
        said[_TEXT] = drinking.with_words(note[_TEXT], said[_TEXT])
    return change.again(NOTES, note, **said)["note_id"]


def _remembered(change: Change, occasion: Occasion, moment: datetime) -> dict[str, Any]:
    """The day, where none is on record: of a bottle with the bottle, else for its note. One that is there stays."""
    on_record = f"It is on record as {occasion.in_words()}"
    if occasion.day:
        if not occasion.was_on(moment):
            raise ValueError(f"{on_record}, and not on {settings.day_of(moment)}.")
        return {}
    drinking.refuse_after(occasion.first_noted(change), moment, on_record)
    if occasion.bottle is None:
        return {"opened_at": moment}
    event = "opened" if occasion.bottle["opened_at"] else "bought"
    drinking.refuse_before(drinking.known_since(occasion.bottle), moment, event)
    drinking.add_the_day(change, occasion.bottle, moment)
    change.replay()
    return {}


def _first_note(change: Change, bottle_id: str, said: dict[str, Any], photo_sha256: str | None) -> str:
    bottle = change.bottle(bottle_id)
    when = bottle["opened_at"] or bottle["status_since"]
    about = {"bottle_id": bottle_id, "opened_at": when and datetime.fromisoformat(when)}
    return change.add(NOTES, **about, photo_sha256=photo_sha256, **said)["note_id"]


def _same_call(
    occasion: Occasion, tasting: drinking.Tasting, photo_sha256: str | None, now: datetime
) -> bool:
    if occasion.elsewhere != (tasting.own_bottle is False) or not occasion.was_just_noted(now):
        return False
    if photo_sha256:
        return occasion.note is not None and occasion.note["photo_sha256"] == photo_sha256
    return bool(tasting.taste)


def _stated(tasting: drinking.Tasting) -> dict[str, Any]:
    return {**tasting.taste, **tasting.served}


def _when(occasion: Occasion) -> tuple[bool, str, str]:
    of = occasion.note or occasion.bottle or {}
    recorded = of.get("recorded_at") or of.get("status_recorded_at") or ""
    return occasion.day is not None, occasion.day or "", recorded
