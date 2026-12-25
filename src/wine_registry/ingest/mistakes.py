"""A bottle or a tasting that was entered by mistake. It is taken back by a line of its own, and brought back by another."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .. import settings
from ..lake import Lake
from . import wines
from .change import EVENTS, LEAVES, MISTAKE, NEVER_HERE, NOTES, Change, bottle_state, changing, ended

# What the real one of two entries is likely to have on record.
_TELLS = {
    "photo_sha256": "a photo",
    "purchase_price_usd": "a price",
    "merchant": "a shop",
    "purchase_date": "a purchase date",
    "storage_unit": "a place",
    "rack_slot": "a slot",
}
_OF_THE_TASTING = {"personal_score_10": "a score", "note_text": "a note", "venue": "where it was"}


def take_back_bottle(lake: Lake, bottle_id: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Record that a bottle was entered by mistake: it leaves the cellar, the counts and the palate, as if it had
    never been there. Until the person `confirmed` it, nothing is written, and the answer is what to ask them.

    Of several entries of one wine, the one with less on record is proposed. bring_back_bottle undoes it.
    """
    with changing(lake, dry_run=not confirmed) as change:
        bottle = change.bottle(bottle_id)
        notes = change.notes()
        same = [b for b in change.bottles.values() if b["wine_id"] == bottle["wine_id"]]
        about = {b["bottle_id"]: _on_record(b, {n["bottle_id"] for n in notes}) for b in same}
        if not confirmed:
            # A bottle that stands in the cellar is no second entry of one that is on order.
            ordered = bottle["status"] in NEVER_HERE
            alike = [b for b in same if (b["status"] in NEVER_HERE) == ordered]
            return _to_confirm(change, bottle, alike, about)
        event = change.event(bottle_id, MISTAKE)
        change.say(f"The bottle {bottle_id} was taken back. If that was wrong, bring_back_bottle undoes it.")
        if len(same) == 1 and not any(n["wine_id"] == bottle["wine_id"] for n in notes):
            change.say(f"It was the only bottle of {bottle['wine_id']}, which leaves the lists with it.")
        change.write()
    return _done(change, bottle_id, event["event_id"])


def bring_back_bottle(lake: Lake, bottle_id: str) -> dict[str, Any]:
    """The bottle was here after all: it counts again, as it did before it was taken back."""
    with changing(lake) as change:
        mistakes = [
            e for e in change.events.values() if e["bottle_id"] == bottle_id and e["event_type"] == MISTAKE
        ]
        if not mistakes:
            raise ValueError(f"The bottle {str(bottle_id)[:60]!r} was not taken back.")
        for event in mistakes:
            # The same event once more, now as one that states nothing.
            change.again(EVENTS, event, event_type="corrected")
        change.replay()
        _say_what_took_its_place(change, bottle_id)
        change.write()
    return _done(change, bottle_id, mistakes[-1]["event_id"])


def _say_what_took_its_place(change: Change, bottle_id: str) -> None:
    """A label can have led to another bottle while this one was away."""
    labels = {b: _label_it_came_from(change, b) for b in change.bottles}
    others = [b for b, label in labels.items() if b != bottle_id and label and label == labels[bottle_id]]
    if others:
        change.say(
            f"The same label of its photo led to {', '.join(others)} since, so both count now. If they are one bottle,"
            " take one of them back."
        )


def _label_it_came_from(change: Change, bottle_id: str) -> tuple[str, int | None] | None:
    came = (
        e for e in change.events.values() if e["bottle_id"] == bottle_id and e["event_type"] == "acquired"
    )
    return next(((e["photo_sha256"], e["photo_label"]) for e in came if e["photo_sha256"]), None)


def take_back_tasting(lake: Lake, note_id: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Record that a tasting was entered by mistake, such as a wine that they never had: it counts nowhere. Until the
    person `confirmed` it, nothing is written, and the answer is what to ask them. bring_back_tasting undoes it."""
    with changing(lake, dry_run=not confirmed) as change:
        note = _tasting(change, note_id, taken_back=False)
        if confirmed:
            change.again(NOTES, note, taken_back=True)
            change.say(
                f"The tasting {note_id} was taken back. If that was wrong, bring_back_tasting undoes it."
            )
            change.write()
            return _of_a_tasting(change, note)
        change.say("Nothing was recorded: ask the person, then send the same with confirmed.")
    question = (
        f"Was this entered by mistake? On record: {_told(change, note)}. It would no longer count anywhere."
    )
    if note["bottle_id"]:
        question += " What was said of the taste would go, and the bottle would stay as it is."
    return _of_a_tasting(change, note, question)


def bring_back_tasting(lake: Lake, note_id: str) -> dict[str, Any]:
    """They had that wine after all: the tasting counts again, as it was."""
    with changing(lake) as change:
        note = _tasting(change, note_id, taken_back=True)
        change.again(NOTES, note, taken_back=None)
        change.write()
    return _of_a_tasting(change, note)


def _tasting(change: Change, note_id: str, taken_back: bool) -> dict[str, Any]:
    found = {note["note_id"]: note for note in change.notes(taken_back)}
    if note_id not in found:
        were = " that was taken back" if taken_back else ""
        raise ValueError(f"There is no tasting {str(note_id)[:60]!r}{were}.")
    return found[note_id]


def _told(change: Change, note: Mapping[str, Any]) -> str:
    """A tasting in words, with what would go with it."""
    bottle = change.bottles.get(note["bottle_id"] or "", {})
    wine = (
        wines.name(change.wines.get(note["wine_id"] or bottle.get("wine_id") or "", {}))
        or "a wine without a name"
    )
    how = "drunk elsewhere" if note["own_bottle"] is False else "drunk"
    day = f"on {settings.day_of(note['opened_at'])}" if note["opened_at"] else "nobody said when"
    kept = [words for column, words in _OF_THE_TASTING.items() if note[column] is not None]
    return f"{wine}, {how}, {day}" + (f", with {' and '.join(kept)}" if kept else "")


def _of_a_tasting(change: Change, note: Mapping[str, Any], question: str | None = None) -> dict[str, Any]:
    about = {k: note[k] for k in ("note_id", "bottle_id", "wine_id")}
    return {"question": question, "recorded": question is None} | about | {"messages": change.messages}


def _done(change: Change, bottle_id: str, event_id: str) -> dict[str, Any]:
    return {
        "question": None,
        "recorded": True,
        "bottle_id": bottle_id,
        "event_id": event_id,
        "state": bottle_state(change.lake, bottle_id),
        "messages": change.messages,
    }


def _to_confirm(
    change: Change,
    bottle: Mapping[str, Any],
    same: list[dict[str, Any]],
    about: Mapping[str, list[str]],
) -> dict[str, Any]:
    """What to ask before a bottle is taken back, about the one of its wine that has the least to lose."""
    asked = bottle["bottle_id"]
    barer = [b["bottle_id"] for b in same if set(about[b["bottle_id"]]) < set(about[asked])]
    proposed = min(barer, key=lambda bottle_id: len(about[bottle_id])) if barer else asked
    if proposed != asked:
        change.say(
            f"The bottle {asked} has {', '.join(about[asked])} on record, so {proposed}, which has less, is proposed"
            " instead."
        )
    state, kept = change.bottles[proposed], ", ".join(about[proposed]) or "nothing else"
    question = (
        f"Was this bottle entered by mistake? On record of it: {kept}. It would no longer count anywhere. If it was"
        " drunk, given away or faulty, that is logged with log_tasting instead."
    )
    if state["status"] in NEVER_HERE:
        question = (
            f"Was this bottle never ordered? On record of it: {kept}. It would no longer be listed. If the order was"
            " cancelled, that is recorded with cancel_order instead."
        )
    if state["status"] in LEAVES:
        question = (
            f"This bottle is on record as {ended(state)}. Was there never such a bottle all the same? It would no"
            f" longer count as {state['status'].replace('_', ' ')}. On record of it: {kept}."
        )
    change.say("Nothing was recorded: ask the person, then send the bottle_id they mean with confirmed.")
    wine = change.wines.get(bottle["wine_id"], {})
    return {
        "question": question,
        "recorded": False,
        "bottle_id": proposed,
        "event_id": None,
        "state": state,
        "wine": {k: wine.get(k) for k in (*wines.NAMES, "vintage")},
        "bottles": [
            {"bottle_id": b["bottle_id"], "status": b["status"], "on_record": about[b["bottle_id"]]}
            for b in same
        ],
        "messages": change.messages,
    }


def _on_record(bottle: Mapping[str, Any], tasted: set[str | None]) -> list[str]:
    """What would be lost with a bottle, in words."""
    found = [words for column, words in _TELLS.items() if bottle[column] is not None]
    found += ["a tasting"] if bottle["bottle_id"] in tasted else []
    return found + ([] if bottle["status"] == "in_cellar" else [bottle["status"].replace("_", " ")])
