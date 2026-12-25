"""What was logged wrongly: an event with the wrong day or outcome, one of another bottle, or one that never happened.

No line is changed. An event or a note is written again under its id, and of two lines with one id the later counts.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from ..lake import Lake
from . import drinking
from .change import (
    EVENTS,
    HERE,
    LEAVES,
    MISTAKE,
    NOTES,
    TASTINGS,
    Change,
    bottle_state,
    changing,
    ended,
    refuse_unless_it_arrived,
)
from .fields import refuse_bought_before_the_vintage


def correct_event(
    lake: Lake,
    event_id: str,
    *,
    occurred_at: datetime | date | str | None = None,
    status: str | None = None,
    bottle_id: str | None = None,
    never_happened: bool = False,
) -> dict[str, Any]:
    """Put right an event that was logged wrongly: its day, what became of the bottle, or which bottle it was. Or take
    it back, when it `never_happened`. What was said of the tasting goes along.

    Refused when the bottle's events would then contradict each other.
    """
    if never_happened == any(v is not None for v in (occurred_at, status, bottle_id)):
        raise ValueError("Say what is right (occurred_at, status or bottle_id), or that it never_happened.")
    if status is not None and status not in TASTINGS:
        raise ValueError(f"status must be one of {', '.join(TASTINGS)}, not {str(status)[:60]!r}")
    with changing(lake) as change:
        event = change.events.get(event_id)
        if event is None:
            raise ValueError(f"There is no event {str(event_id)[:60]!r}.")
        _refuse_a_step_of_an_order(change, event)
        of_it = [e for e in change.events.values() if e["bottle_id"] == event["bottle_id"]]
        if any(e["event_type"] == MISTAKE for e in of_it):
            raise ValueError(
                "The bottle was entered by mistake, so none of its events counts. See bring_back_bottle."
            )
        if never_happened:
            _take_back(change, event)
        else:
            _put_right(change, event, drinking.when(occurred_at), status, bottle_id)
        _refuse_contradictions(change, [event_id])
        change.write()
    about = bottle_id or event["bottle_id"]
    state = bottle_state(lake, about)
    return {"event_id": event_id, "bottle_id": about, "state": state, "messages": change.messages}


def move_tasting(lake: Lake, from_bottle_id: str, to_bottle_id: str) -> dict[str, Any]:
    """It was another bottle that was opened, drunk or given away: all that was logged of that goes to it, with what
    was said of the taste. The first one is in the cellar again."""
    with changing(lake) as change:
        wrong, right = change.bottle(from_bottle_id), change.bottle(to_bottle_id)
        events = [e for e in _tastings_of(change, from_bottle_id) if e["event_id"] not in change.left_out]
        if wrong is right or not events:
            raise ValueError(f"The bottle {from_bottle_id} was not opened, so there is nothing to move.")
        refuse_unless_it_arrived(right)
        if right["status"] not in HERE:
            raise ValueError(f"The bottle {to_bottle_id} is already gone: {ended(right)}.")
        for event in events:
            drinking.refuse_before(
                drinking.known_since(right), _moment(event["occurred_at"]), "opened or bought"
            )
            change.again(EVENTS, event, bottle_id=to_bottle_id)
        for note in _notes_of(change, from_bottle_id):
            change.again(NOTES, note, bottle_id=to_bottle_id)
        _take_its_photos_along(change, wrong, right)
        _refuse_contradictions(change, [e["event_id"] for e in events])
        change.write()
    return {
        "event_ids": [e["event_id"] for e in events],
        "from": bottle_state(lake, from_bottle_id),
        "to": bottle_state(lake, to_bottle_id),
        "messages": change.messages,
    }


def _put_right(
    change: Change,
    event: Mapping[str, Any],
    day: datetime | date | None,
    status: str | None,
    bottle_id: str | None,
) -> None:
    kind = event["event_type"]
    if status is not None and kind not in TASTINGS:
        raise ValueError(f"The event says that the bottle was {kind}, which is not for a status to change.")
    if bottle_id is not None and kind == "acquired":
        raise ValueError("A bottle is acquired as itself. Use move_to_wine if it is another wine.")
    bottle = change.bottle(bottle_id or event["bottle_id"])
    since = None if kind == "acquired" else _known_before(change, bottle, event)
    occurred = drinking.Tasting(occurred_at=day).at(change.now, since)
    new: dict[str, Any] = {"event_type": status, "bottle_id": bottle_id, "occurred_at": occurred}
    if kind == "acquired":
        bought = day.date() if isinstance(day, datetime) else day
        refuse_bought_before_the_vintage(change.wines.get(bottle["wine_id"], {}).get("vintage"), bought)
        new["purchase_date"] = bought
    if kind in TASTINGS:
        drinking.refuse_before(since, occurred or _moment(event["occurred_at"]), "opened or bought")
        _take_what_was_said_along(change, event, bottle, _stated(bottle_id=bottle_id, opened_at=occurred))
    change.again(EVENTS, event, **_stated(**new))


def _take_what_was_said_along(
    change: Change, event: Mapping[str, Any], bottle: Mapping[str, Any], moved: Mapping[str, Any]
) -> None:
    for note in _notes_of(change, event["bottle_id"]) if moved else ():
        if note["opened_at"] == event["occurred_at"]:
            change.again(NOTES, note, **moved)
    if wrong := change.bottles.get(event["bottle_id"]):
        _take_its_photos_along(change, wrong, bottle)


def _refuse_a_step_of_an_order(change: Change, event: Mapping[str, Any]) -> None:
    """Each step has its price, its day and its place in it, and orders.take_back knows what goes with it."""
    kind, bottle = event["event_type"], change.bottles.get(event["bottle_id"]) or {}
    if kind in ("ordered", "cancelled", "arrived_broken") or (kind == "acquired" and bottle.get("order_id")):
        raise ValueError(
            f"That the bottle was {kind.replace('_', ' ')} is a step of its order: take it back with take_back, and record"
            " it again as it was."
        )


def _take_its_photos_along(change: Change, wrong: Mapping[str, Any], right: Mapping[str, Any]) -> None:
    """A photo sent as of the wine they drank is one of the bottle that it was. Of another wine it is not: its label
    shows the first one."""
    if wrong is right or wrong["wine_id"] != right["wine_id"]:
        return
    for event in [e for e in change.events.values() if e["bottle_id"] == wrong["bottle_id"]]:
        said = change.purposes.get((event["photo_sha256"], event["photo_label"]), {}).get("purpose")
        if event["event_type"] == "corrected" and said in ("drinking", "past"):
            change.again(EVENTS, event, bottle_id=right["bottle_id"])


def _stated(**fields: Any) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not None}


def _take_back(change: Change, event: Mapping[str, Any]) -> None:
    bottle_id, kind = event["bottle_id"], event["event_type"]
    if bottle_id not in change.bottles:
        # Nothing of a bottle that was never acquired counts. To say so of the bottle settles all of its events.
        change.event(bottle_id, MISTAKE)
        change.say(f"The bottle {bottle_id} was never acquired, so all that was logged of it was taken back.")
        return
    if kind == "acquired" and event["event_id"] not in change.left_out:
        raise ValueError("A bottle that never was here is taken back with take_back_bottle.")
    # The same event once more, now as one that states nothing. Its photo still is one of this bottle.
    photo = {k: event[k] for k in ("photo_sha256", "photo_label")}
    change.event(bottle_id, "corrected", event_id=event["event_id"], **photo)
    others = [e for e in _tastings_of(change, bottle_id) if e["event_id"] != event["event_id"]]
    if kind in TASTINGS and not others:
        notes = _notes_of(change, bottle_id)
        for note in notes:
            change.again(NOTES, note, taken_back=True)
        if notes:
            change.say("What was said of the taste was taken back with it.")


def _tastings_of(change: Change, bottle_id: str) -> list[dict[str, Any]]:
    return [e for e in change.events.values() if e["bottle_id"] == bottle_id and e["event_type"] in TASTINGS]


def _notes_of(change: Change, bottle_id: str) -> list[Mapping[str, Any]]:
    return [note for note in change.notes() if note["bottle_id"] == bottle_id]


def _known_before(change: Change, bottle: Mapping[str, Any], event: Mapping[str, Any]) -> datetime | None:
    """The last day on record before this event of the bottle: when it was opened, or else bought."""
    opened = [
        e["occurred_at"]
        for e in _tastings_of(change, bottle["bottle_id"])
        if e["event_type"] == "opened" and e["event_id"] != event["event_id"] and e["occurred_at"]
    ]
    before = max(opened) if opened and event["event_type"] in LEAVES else None
    return drinking.known_since({**bottle, "opened_at": before})


def _moment(kept: str | None) -> datetime | None:
    return datetime.fromisoformat(kept) if kept else None


def _refuse_contradictions(change: Change, corrected: list[str]) -> None:
    """None may be new, and none may be left in what was corrected."""
    before = change.left_out - {*corrected}
    change.replay()
    if wrong := change.left_out - before:
        raise ValueError(
            f"Then the bottle's events would contradict each other ({', '.join(sorted(wrong))}): a bottle is opened"
            " before it is gone, and goes once."
        )
