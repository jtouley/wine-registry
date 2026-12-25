"""A wine that was drunk and what the owner thought of it: a bottle of the cellar, or a wine that was never in it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from .. import contracts, settings
from . import wines
from .change import LEAVES, NOTES, Change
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
ONLY_ELSEWHERE = f"{', '.join(SERVED)}: these are for a wine drunk elsewhere, not for a bottle of the cellar."


@dataclass(frozen=True)
class Tasting:
    """What was said about drinking a wine, as columns of raw_tasting_notes: how it was, and who served it for how much,
    which only a wine that did not come from the cellar has."""

    taste: dict[str, Any] = field(default_factory=dict)
    served: dict[str, Any] = field(default_factory=dict)
    occurred_at: datetime | None = None
    finished: bool = False

    def as_one_of_several(self) -> Tasting:
        """What holds for each of several wines drunk together: where and when, not a score or a price."""
        return replace(self, taste={}, served={k: v for k, v in self.served.items() if k == "venue"})


def said(fields: Mapping[str, Any]) -> Tasting:
    """Checked before anything is written; raises for a name or a value that raw_tasting_notes does not hold."""
    stated = given(fields)
    known = (*TASTE, *SERVED, "occurred_at", "finished")
    if unknown := [str(k)[:60] for k in stated if k not in known]:
        raise ValueError(f"Unknown: {', '.join(unknown)}. A tasting takes {', '.join(known)}.")
    occurred, now = stated.get("occurred_at"), settings.utcnow()
    occurred = _utc(occurred) if occurred else None
    if occurred and occurred > now:
        raise ValueError("occurred_at is in the future")
    taste, served = ({c: stated[k] for k, c in names.items() if k in stated} for names in (TASTE, SERVED))
    line = {"note_id": "-", "wine_id": "x", "opened_at": now, "recorded_at": now}
    contracts.complete_row(NOTES, line | taste | served)
    return Tasting(taste, served, occurred, bool(stated.get("finished")))


def of_a_bottle(
    change: Change, bottle: Mapping[str, Any], status: str, tasting: Tasting, photo_sha256: str | None = None
) -> tuple[str | None, str | None]:
    """Give a bottle of the cellar its new status, and note what was thought of it: the ids of the event and the note."""
    if bottle["status"] in LEAVES:
        raise ValueError(f"The bottle is already gone: {bottle['status']} on {bottle['status_since'][:10]}.")
    occurred = tasting.occurred_at or change.now
    _refuse_before_it_was_here(bottle, occurred)
    event_id = note_id = None
    if bottle["status"] != status:
        event_id = change.event(bottle["bottle_id"], status, occurred_at=occurred)["event_id"]
    about = given(tasting.taste | {"photo_sha256": photo_sha256})
    if about:
        opened = datetime.fromisoformat(bottle["opened_at"]) if bottle["opened_at"] else occurred
        note_id = change.add(NOTES, bottle_id=bottle["bottle_id"], opened_at=opened, **about)["note_id"]
    return event_id, note_id


def of_a_wine(
    change: Change,
    wine_id: str,
    tasting: Tasting,
    photo_sha256: str | None = None,
    taken: datetime | None = None,
) -> str:
    """A wine drunk that was never in the cellar, also without a word on its taste. Returns the id of the note."""
    occurred = tasting.occurred_at or taken or change.now
    for note in wines.latest(change.lake, NOTES).values():
        if note["wine_id"] == wine_id and note["opened_at"][:10] == occurred.isoformat()[:10]:
            change.say(
                f"{wine_id} is on record as drunk on that day already (note {note['note_id']}): this is a second time."
            )
    return change.add(
        NOTES,
        wine_id=wine_id,
        opened_at=occurred,
        photo_sha256=photo_sha256,
        **tasting.served,
        **tasting.taste,
    )["note_id"]


def completed(change: Change, note_id: str, tasting: Tasting) -> dict[str, Any]:
    """The note again, with what is said now in place of what it said there. The latest line of a note counts."""
    before = wines.latest(change.lake, NOTES).get(note_id)
    if before is None:
        raise ValueError(f"There is no tasting {str(note_id)[:60]!r}.")
    now = given(tasting.taste | tasting.served | {"opened_at": tasting.occurred_at})
    if not now:
        raise ValueError("There is nothing to add to the tasting.")
    if tasting.served and before["bottle_id"]:
        raise ValueError(ONLY_ELSEWHERE)
    kept = {k: v for k, v in before.items() if k != "recorded_at"}
    return change.add(NOTES, **kept | {"opened_at": datetime.fromisoformat(before["opened_at"])} | now)


def _refuse_before_it_was_here(bottle: Mapping[str, Any], occurred: datetime) -> None:
    since = datetime.fromisoformat(bottle["status_since"])
    if occurred < since:
        event = "acquired" if bottle["status"] == "in_cellar" else "opened"
        raise ValueError(f"occurred_at is before the bottle was {event} ({since:%Y-%m-%d %H:%M} UTC).")


def _utc(moment: datetime) -> datetime:
    """The lake holds UTC without a zone; a time without one is taken to be UTC."""
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment
