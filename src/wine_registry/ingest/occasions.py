"""Which time they drank a wine is meant by what they say of it now: one that is on record, or another.

What is said of a wine that is on record as drunk goes to that time. Another one is only noted when the words say so: that
they had it again, another day, another place. Where several can be meant, they are asked.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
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
            _has(note.get(_TEXT), value) if column == _TEXT else note.get(column) == value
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

    def is_another(self, tasting: drinking.Tasting, now: datetime) -> bool:
        """Do the words say that they mean another time than this one?"""
        moment, venue = tasting.at(now), tasting.served.get("venue")
        if moment and not self.day:
            return tasting.under_way  # a day can be remembered later, but what is being drunk now is not over
        if moment and self.day and not self.was_on(moment):
            return True
        if tasting.own_bottle is False and not self.elsewhere:
            return True
        there = (self.note or {}).get("venue")
        return bool(venue and there and venue.strip().casefold() != there.strip().casefold())

    def in_words(self) -> str:
        noted = f"note {self.note['note_id']}" if self.note else "without a note"
        if self.bottle:
            return f"bottle {self.bottle['bottle_id']}, {ended(self.bottle)} ({noted})"
        when = f"on {_day(self.day)}" if self.day else "nobody said when"
        where = "a bottle they had once"
        if self.elsewhere:
            venue = (self.note or {}).get("venue")
            where = "drunk elsewhere" + (f", at {venue}" if venue else "")
        return f"{where}, {when} ({noted})"

    def listed(self) -> dict[str, Any]:
        """For a caller that asks which one is meant."""
        note = self.note or {}
        return {
            "note_id": note.get("note_id"),
            "bottle_id": self.bottle and self.bottle["bottle_id"],
            "own_bottle": not self.elsewhere,
            "opened_at": self.day,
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
        twice = [o for o in occasions if _same_call(o, tasting, photo_sha256) and o.holds(tasting, now)]
        return Meant(twice[:1], known=bool(twice))
    if tasting.says_something:
        occasions = [o for o in occasions if not (o.bottle and o.bottle["status"] == _GIVEN)]
    may_be = [o for o in occasions if not o.is_another(tasting, now)]
    same = [o for o in may_be if o.elsewhere == (tasting.own_bottle is False)]
    if not same:
        return Meant(may_be, asks=bool(may_be))
    if there := [o for o in same if o.holds(tasting, now)]:
        return Meant(there[:1], known=True)
    return Meant(same, asks=len(same) > 1 or bool(same[0].differs(tasting)))


def add(change: Change, occasion: Occasion, tasting: drinking.Tasting, photo_sha256: str | None) -> str:
    """Say it of that time: its note once more with what is new, or the first note of a bottle that is gone. Words are
    added to those that are there. Returns the id of the note."""
    if tasting.served and not occasion.elsewhere:
        raise ValueError(drinking.ONLY_ELSEWHERE)
    said, note = _stated(tasting), occasion.note
    if moment := None if tasting.under_way else tasting.at(change.now):
        if occasion.bottle:
            _remember_the_day(change, occasion, moment)
            note = next((n for n in change.notes() if n["note_id"] in occasion.ids), None)
        else:
            said["opened_at"] = moment
    if note is None:
        return _first_note(change, occasion.ids[0], said, photo_sha256)
    if note[_TEXT] and _TEXT in said:
        said[_TEXT] = note[_TEXT] if _has(note[_TEXT], said[_TEXT]) else f"{note[_TEXT]}\n{said[_TEXT]}"
    return change.again(NOTES, note, **said)["note_id"]


def _remember_the_day(change: Change, occasion: Occasion, moment: datetime) -> None:
    """Of a bottle that is gone. One that is on record is not changed by the way."""
    bottle = occasion.bottle or {}
    if occasion.day is None:
        event = "opened" if bottle["opened_at"] else "bought"
        drinking.refuse_before(drinking.known_since(bottle), moment, event)
        drinking.add_the_day(change, bottle, moment)
        change.replay()
    elif not occasion.was_on(moment):
        raise ValueError(f"It is on record as {occasion.in_words()}, and not on {_day(moment)}.")


def _first_note(change: Change, bottle_id: str, said: dict[str, Any], photo_sha256: str | None) -> str:
    bottle = change.bottle(bottle_id)
    when = bottle["opened_at"] or bottle["status_since"]
    about = {"bottle_id": bottle_id, "opened_at": when and datetime.fromisoformat(when)}
    return change.add(NOTES, **about, photo_sha256=photo_sha256, **said)["note_id"]


def _same_call(occasion: Occasion, tasting: drinking.Tasting, photo_sha256: str | None) -> bool:
    if occasion.elsewhere != (tasting.own_bottle is False):
        return False
    if photo_sha256:
        return occasion.note is not None and occasion.note["photo_sha256"] == photo_sha256
    return bool(tasting.taste)


def _stated(tasting: drinking.Tasting) -> dict[str, Any]:
    return {**tasting.taste, **tasting.served}


def _has(there: str | None, words: str) -> bool:
    return " ".join(words.split()).casefold() in " ".join((there or "").split()).casefold()


def _when(occasion: Occasion) -> tuple[bool, str, str]:
    of = occasion.note or occasion.bottle or {}
    recorded = of.get("recorded_at") or of.get("status_recorded_at") or ""
    return occasion.day is not None, occasion.day or "", recorded


def _day(moment: datetime | str) -> date:
    return settings.day_of(datetime.fromisoformat(moment) if isinstance(moment, str) else moment)
