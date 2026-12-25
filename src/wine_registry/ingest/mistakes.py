"""A bottle that was entered by mistake. It is taken back by a line of its own, and brought back by another."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from ..lake import Lake
from . import wines
from .change import LEAVES, MISTAKE, NEVER_HERE, NOTES, Change, bottle_state, changing, ended

# What the real one of two entries is likely to have on record.
_TELLS = {
    "photo_sha256": "a photo",
    "purchase_price_usd": "a price",
    "merchant": "a shop",
    "purchase_date": "a purchase date",
    "storage_unit": "a place",
    "rack_slot": "a slot",
}


def take_back_bottle(lake: Lake, bottle_id: str, *, confirmed: bool = False) -> dict[str, Any]:
    """Record that a bottle was entered by mistake: it leaves the cellar, the counts and the palate, as if it had
    never been there. Until the person `confirmed` it, nothing is written, and the answer is what to ask them.

    Of several entries of one wine, the one with less on record is proposed. bring_back_bottle undoes it.
    """
    with changing(lake, dry_run=not confirmed) as change:
        bottle = change.bottle(bottle_id)
        notes = wines.latest(lake, NOTES).values()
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
            change.event(
                bottle_id,
                "corrected",
                event_id=event["event_id"],
                occurred_at=datetime.fromisoformat(event["occurred_at"]),
            )
        change.write()
    return _done(change, bottle_id, mistakes[-1]["event_id"])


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
