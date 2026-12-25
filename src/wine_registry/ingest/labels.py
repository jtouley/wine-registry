"""What is on record for each label of a photo, and what a photo that comes again may change of it: nothing by itself.

What the person said that a wine is to them holds until they say something else of its label. When that does not go
with the bottle or the tasting it led to, they are asked, and their answer adds lines: the old ones stay.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from .. import settings
from .change import EVENTS, HERE, LEAVES, MISTAKE, NOTES, Change, as_kept, ended

ANOTHER = "new"  # the answer that a label is of a bottle or a tasting that is not on record yet
INSTEAD = "instead"  # the answer that what is on record for a label was wrong
NOW = {
    "cellar": "to be in the cellar",
    "drinking": "to be the one they are drinking",
    "elsewhere": "to have been drunk elsewhere",
    "past": "to be a bottle they had once",
    "ordered": "to be on order and not here yet",
}


@dataclass
class OnRecord:
    """What one label of a photo led to so far."""

    said: str | None = None  # what the wine is to them
    said_at: str | None = field(default=None, compare=False)  # when they said that
    bottles: list[dict[str, Any]] = field(default_factory=list)
    tastings: list[Mapping[str, Any]] = field(default_factory=list)  # of a wine that never was in the cellar
    mistaken: list[str] = field(default_factory=list)  # bottles that were taken back
    undone: list[Mapping[str, Any]] = field(default_factory=list)  # tastings that were taken back
    maybe: list[Mapping[str, Any]] = field(
        default_factory=list
    )  # tastings that may be of it: the photo was read again

    @property
    def counts(self) -> bool:
        return bool(self.bottles or self.tastings)

    def add_a_bottle(self, change: Change, bottle_id: str) -> None:
        bottle = change.bottles.get(bottle_id)
        if bottle and bottle not in self.bottles:
            self.bottles.append(bottle)
        elif bottle_id in change.mistakes() and bottle_id not in self.mistaken:
            self.mistaken.append(bottle_id)

    def agrees(self, purpose: str) -> bool:
        """Does it say already what is said now?"""
        return (
            (self.counts and purpose == self.said)
            or any(led_to(purpose, tasting) for tasting in self.tastings)
            or any(_says(purpose, bottle) for bottle in self.bottles)
        )

    def verdict(self, now: str | None, answer: str | None) -> str:
        """Whether it `stays` as it is, whether to `ask` about it, or to `go` on with what was said. `now` is what they
        say of this very label."""
        if self.counts and (now in (None, "looking") or self.agrees(str(now))):
            return "stays"
        if answer is not None:
            return "go"
        if self.counts or (self.maybe and now != "looking"):
            return "ask"
        returns = (self.mistaken or self.undone) and self.would_return(now or self.said)
        return ("ask" if now else "stays") if returns else "go"

    def would_return(self, purpose: str | None) -> bool:
        """Would this bring back what was taken back?"""
        if purpose is None:
            return True
        return bool(self.mistaken) if purpose == "cellar" else any(led_to(purpose, t) for t in self.undone)

    def refuse_unless_one_is_wrong(self, number: int) -> None:
        if len(self.maybe) > 1:
            raise ValueError(
                f"The photo led to several tastings, and which one label {number} is of is not known. Take the wrong one"
                " back with take_back_tasting."
            )
        if not (self.counts or self.maybe):
            raise ValueError(f"Nothing is on record for label {number} that could be a mistake.")

    def in_words(self) -> str:
        said = [f"bottle {b['bottle_id']}, {_where(b)}" for b in self.bottles]
        for tasting in (*self.tastings, *self.maybe):
            how = "drunk elsewhere" if tasting["own_bottle"] is False else "drunk"
            said.append(f"{how} (note {tasting['note_id']})")
        return " and ".join(said)

    def taken_back(self) -> str:
        """What was entered by mistake, and what would bring it back."""
        said = [f"bottle {bottle_id} (bring_back_bottle)" for bottle_id in self.mistaken]
        said += [f"tasting {tasting['note_id']} (bring_back_tasting)" for tasting in self.undone]
        return " and ".join(said)

    def question(self, number: int, now: str | None) -> str:
        """What to ask when that is not what is on record, and how to send the answer."""
        if self.maybe:
            return (
                f"the photo was read again, and no label names the wine it is on record with: {self.in_words()}. Nothing"
                f" was recorded for it. Ask whether it is that wine, then send the photo again with answers, for label"
                f" {number}: {INSTEAD!r} if it is, which takes the old entry back, or {ANOTHER!r} if it is another wine."
            )
        if not self.counts:
            return (
                f"it led to {self.taken_back()}, taken back as entered by mistake, so nothing was added. Ask whether it"
                f" is that one after all, which the function named brings back, or another: then send the photo again with"
                f" the same purpose and answers {{{number}: {ANOTHER!r}}}."
            )
        here = [b["bottle_id"] for b in self.bottles if b["status"] in HERE and now in ("drinking", "past")]
        this = "".join(f"{bottle_id!r} if it is this very bottle, " for bottle_id in here)
        return (
            f"it is on record as {self.in_words()}, and now it is said {NOW[str(now)]}. Nothing was changed. Ask which is"
            f" right, then send the photo again with the same purpose and with answers, for label {number}: {this}"
            f"{ANOTHER!r} if both are true, or {INSTEAD!r} if what is on record was a mistake, which takes it back."
        )

    def listed(self) -> list[dict[str, Any]]:
        """The same for a caller that goes on with it."""
        return [{"bottle_id": b["bottle_id"], "status": b["status"]} for b in self.bottles] + [
            {k: t[k] for k in ("note_id", "wine_id", "own_bottle")} | {"opened_on": opened_on(t)}
            for t in (*self.tastings, *self.maybe)
        ]


def opened_on(tasting: Mapping[str, Any]) -> str | None:
    """The day of a tasting, for an answer. Its time is UTC, and whoever reads that would take it for theirs."""
    return str(settings.day_of(tasting["opened_at"])) if tasting["opened_at"] else None


def _says(purpose: str, bottle: Mapping[str, Any]) -> bool:
    if purpose == "drinking":
        return bottle["status"] == "opened"
    return purpose == "cellar" or (purpose == "past" and bottle["status"] in LEAVES)


def led_to(purpose: str, tasting: Mapping[str, Any]) -> bool:
    """Is this the tasting of such a purpose? One they were drinking has its day, and is had once from then on."""
    if tasting["own_bottle"] is False:
        return purpose == "elsewhere"
    return purpose == "past" or (purpose == "drinking" and tasting["opened_at"] is not None)


def _where(bottle: Mapping[str, Any]) -> str:
    if bottle["status"] in LEAVES:
        return ended(bottle)
    return "in the cellar" if bottle["status"] == "in_cellar" else bottle["status"].replace("_", " ")


def on_record(change: Change, row: Mapping[str, Any], of_one_bottle: bool) -> dict[int, OnRecord]:
    """By the number of the label. A photo of one bottle has one, whatever was read on it; on another, the numbers are
    those of the reading on record, since an earlier one had its own."""
    found: dict[int, OnRecord] = {}

    def of_it(lines: Iterable[Mapping[str, Any]]) -> Iterator[tuple[OnRecord, Mapping[str, Any]]]:
        for number, line in lines_by_label(lines, row, of_one_bottle):
            yield found.setdefault(number, OnRecord()), line

    for label, line in of_it(change.purposes.values()):
        label.said, label.said_at = line["purpose"], line["recorded_at"]
    for label, event in of_it(change.events.values()):
        label.add_a_bottle(change, event["bottle_id"])
    for label, tasting in of_it(note for note in change.notes() if note["wine_id"]):
        label.tastings.append(tasting)
    for label, tasting in of_it(note for note in change.notes(taken_back=True) if note["wine_id"]):
        label.undone.append(tasting)
    return found


def lines_by_label(
    lines: Iterable[Mapping[str, Any]], row: Mapping[str, Any], of_one_bottle: bool
) -> Iterator[tuple[int, Mapping[str, Any]]]:
    """The lines that came with this photo, each with the number of its label in the reading on record."""
    sha, since = row["photo_sha256"], as_kept(row.get("ingested_at"))
    single = of_one_bottle and len((row["extracted_json"] or {}).get("labels", [])) < 2
    for line in lines:
        if not sha or line["photo_sha256"] != sha:
            continue
        if single:
            yield 1, line
        elif line["photo_label"] and line["recorded_at"] > since:
            yield line["photo_label"], line


def take_back(change: Change, photo_sha256: str, record: OnRecord) -> None:
    """What the label led to was wrong. A bottle that was here before the photo came only loses the photo."""
    for bottle in record.bottles:
        bottle_id = bottle["bottle_id"]
        links = [
            e
            for e in change.events.values()
            if e["bottle_id"] == bottle_id and e["photo_sha256"] == photo_sha256
        ]
        if any(e["event_type"] == "acquired" for e in links):
            change.event(bottle_id, MISTAKE)
            change.say(
                f"The bottle {bottle_id} was taken back. If that was wrong, bring_back_bottle undoes it."
            )
            continue
        for event in links:
            change.again(EVENTS, event, photo_sha256=None, photo_label=None)
        change.say(f"The photo is no longer linked to bottle {bottle_id}, which stays as it was.")
    undone = {note["note_id"] for note in change.notes(taken_back=True)}
    for tasting in (*record.tastings, *record.maybe):
        if tasting["note_id"] in undone:
            raise ValueError(
                f"Two labels cannot both be of the wine of note {tasting['note_id']}: answer {INSTEAD!r} for the one that"
                f" is, and {ANOTHER!r} for the other."
            )
        change.again(NOTES, tasting, taken_back=True)
        change.say(
            f"The tasting {tasting['note_id']} was taken back. If that was wrong, bring_back_tasting undoes it."
        )
    change.replay()
