"""The write side of the cellar: photos taken in, bottles added, placed, corrected, opened and drunk.

Each function checks everything it is about to write before it writes the first line, so a call that is refused leaves
the lake as it was (change.py).
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import contracts, ontology, settings
from ..enrichment import openfoodfacts
from ..lake import Lake
from . import blend, drinking, occasions, photos, seeds, undo, wines
from .assistant import handed_in
from .change import (
    EVENTS,
    HERE,
    LEAVES,
    NEVER_HERE,
    NOTES,
    PHOTOS,
    PURPOSES,
    REMARKS,
    TASTINGS,
    WINES,
    Change,
    as_kept,
    bottle_among,
    bottle_state,
    bottles,
    changing,
    ended,
    refuse_unless_it_arrived,
)
from .extract import Extractor, Reading
from .fields import (
    ALSO_CALLED,
    OF_A_BOTTLE,
    PLACE,
    bought_before_the_vintage,
    given,
    refuse_bought_before_the_vintage,
    refuse_what_cannot_be,
    split,
)
from .labels import ANOTHER, INSTEAD, NOW, OnRecord, led_to, lines_by_label, on_record, take_back
from .occasions import Meant, Occasion
from .photos import Photo
from .wines import Facts, Identity, wine_id_for

__all__ = [
    "ANOTHER",
    "INSTEAD",
    "add_bottle",
    "add_past_wines",
    "add_to_tasting",
    "another_wine",
    "bottle_state",
    "bottles",
    "correct_from_photo",
    "ingest_photo",
    "ingest_photos",
    "log_drunk_elsewhere",
    "log_tasting",
    "may_hold",
    "move_to_wine",
    "named_since",
    "seed",
    "state_no_year",
    "state_producer",
    "store_photo",
    "update_bottle",
    "wine_id_for",
    "without_a_producer",
]

_SEED_IDS = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/jtouley/wine-registry/seeds")
_CALL_IDS = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/jtouley/wine-registry/readings")

# Roles of a photo that is of one bottle.
_ONE_BOTTLE = ("front_label", "back_label", "close_up", "pour_color")
_ADDS_BOTTLES = ("front_label", "haul_group")
_OF_A_BOTTLE_HERE = {"back_label": "back label", "close_up": "close-up"}  # may come before its front label
_ADDS_NOTHING = {
    "pour_color": "The photo belongs to no bottle: send it again with its bottle_id.",
    "shelf_scan": "A shelf_scan adds no bottle. For bottles you bought, send the photo as haul_group.",
}
_DRUNK = ("drinking", "elsewhere", "past")  # purposes of a wine that adds no bottle to the cellar
# Purposes for which a photo adds nothing, and what its label is said to have come to.
_NOT_FROM_A_PHOTO = {"looking": "looked_at", "ordered": "ordered"}
_READ_AGAIN = ("failed", "skipped")
_THE_OWNER = ("owner", "seed")  # sources that are the owner's own word
_OWNERS_ONLY = wines.OF_THE_YEAR  # what makes a bottle another wine is not corrected from a photo
_PER_BOTTLE = ("purchase_price_usd", "rack_slot")  # what cannot hold for several bottles at once
_TELLS_APART = (*wines.NAMES, "vintage", "is_nv", "colour", "grapes")  # of a bottle in a question
_SAY_WHO_MADE_IT = (
    "If the person knows who made it, send it again with producer or producer_by_label, or give the producer to"
    " state_producer when the photo is on record. If not, send a clearer photo."
)
_NO_BOTTLE_OF_THEIRS = "The wine on label {number} was drunk elsewhere, so it is no bottle of the cellar."
_SEVERAL_WERE_DRUNK = (
    "What was said of the taste and the price was not recorded, since several wines were drunk."
)
_SHORT = {column: short for short, column in ALSO_CALLED.items()}
# The peak years were stated for one vintage and do not follow a bottle to another.
_OF_ONE_VINTAGE = ("peak_start", "peak_end", "window_override_reason")
# What a bottle takes along to a wine of its own. The rest was stated of the wine it was taken for.
_TAKEN_ALONG = (*wines.NAMES, *wines.OF_THE_YEAR, "colour", "region_label", "country_label")


# --- one more bottle ------------------------------------------------------------------------------------------------


def _acquire(
    change: Change,
    facts: Facts,
    source: str,
    details: Mapping[str, Any],
    of: Mapping[str, Any] | None = None,
    ids: tuple[str, str, str] | None = None,
    producer: str | None = None,
) -> tuple[str, Identity]:
    """One new bottle of the wine described, which is a wine on record or becomes one. `of` names photo and label, and
    `producer` is the one the owner stated for it."""
    record_id, bottle_id, event_id = ids or (str(uuid.uuid4()) for _ in range(3))
    of = of or {}
    identity = _state(change, facts, source, record_id, of, producer)
    _arrive(change, bottle_id, event_id, identity.wine_id, details, of)
    return bottle_id, identity


def _state(
    change: Change,
    facts: Facts,
    source: str,
    record_id: str,
    of: Mapping[str, Any],
    producer: str | None = None,
) -> Identity:
    """What is described of a wine, which is a wine on record or becomes one. `of` names photo and label. A `producer` that
    the owner stated for a label without one is a statement of its own: the rest stays the word of the photo."""
    identity = wines.identify(
        facts | ({"producer": producer} if producer else {}), change.wines, change.names_before
    )
    before = change.wines.get(identity.wine_id, {})
    if source == "extraction":
        facts = _new_in(change, facts, identity.wine_id)
    elif source == "owner":  # one more bottle by hand: the names on record stay as they are spelled there
        facts = {k: v for k, v in facts.items() if k not in wines.NAMES or before.get(k) is None}
    if producer and not _producer_is_known(change, identity.wine_id, producer):
        change.state(identity.wine_id, "owner", producer=producer)
    if facts:
        change.state(identity.wine_id, source, record_id=record_id, **of, **facts)
    after = change.wines[identity.wine_id]
    if changed := [f for f in wines.FIELDS if wines.unlike(f, before, after)]:
        said = "; ".join(_was(f, before, after) for f in changed)
        change.say(
            f"The wine {identity.wine_id} is on record already, and this changes it for all its bottles: {said}."
        )
    return identity


def _is_on_record_as(change: Change, wine_id: str, row: Mapping[str, Any], number: int) -> bool:
    """Does a statement say that this label of the reading on record is of the wine?"""
    lines = lines_by_label(change.said, row, row["photo_role"] in _ONE_BOTTLE)
    return any(label == number and line["wine_id"] == wine_id for label, line in lines)


def _keep_which_wine(change: Change, wine_id: str, row: Mapping[str, Any], number: int) -> None:
    """Of a label that added nothing: that it is of this wine. Without that they would be asked who made it for ever."""
    if row["photo_sha256"] and not _is_on_record_as(change, wine_id, row, number):
        change.state(wine_id, "extraction", **_photo_of(row, number))


def _producer_is_known(change: Change, wine_id: str, producer: str) -> bool:
    """Is it on record who made this wine? A name that is only spelled otherwise stays as it is for all its bottles. If
    the owner named somebody else before, neither is taken over the other."""
    wine = change.wines.get(wine_id, {})
    if wine.get("producer") and not wines.unlike("producer", wine, {"producer": producer}):
        return True
    stated = change.said_by(wine_id, "producer") in _THE_OWNER
    if stated:
        change.say(
            f"The producer was stated as {producer!r} now, and as {wine['producer']!r} before, which was left as it is."
            " Ask which is right, and record it with update_bottle."
        )
    return stated


def _arrive(
    change: Change,
    bottle_id: str,
    event_id: str,
    wine_id: str,
    details: Mapping[str, Any],
    of: Mapping[str, Any],
) -> None:
    bought = details.get("purchase_date")
    occurred = min(settings.start_of(bought), change.now) if bought else change.now
    ids = {"event_id": event_id, "wine_id": wine_id}
    change.event(bottle_id, "acquired", **ids, occurred_at=occurred, **of, **details)


def _was(name: str, before: Mapping[str, Any], after: Mapping[str, Any]) -> str:
    return f"{name} was {wines.worded(name, before[name])} and is now {wines.worded(name, after[name])}"


def _new_in(change: Change, label: Facts, wine_id: str) -> Facts:
    """What a label adds to a wine on record: only what nobody has stated. What it reads otherwise is reported."""
    wine = change.wines.get(wine_id, {})
    known = wines.OF_THE_YEAR if wine.get("no_year_on_label") else ()  # a year is then for the owner to say
    stated = wines.not_on_record(label, wine, change.about(wine_id))
    new = {k: v for k, v in stated.items() if k not in known}
    if left_out := wines.shares_left_out(label, new, wine):
        change.say(left_out)
    if other := [f for f in label if f not in new and wines.unlike(f, label, wine)]:
        said = "; ".join(
            f"{f} {wines.worded(f, label[f])}, on record {wines.worded(f, wine[f])}" for f in other
        )
        change.say(f"The label reads something else than the record, which was left as it is: {said}.")
    return new


def _maybe_here(change: Change, facts: Facts, taken: str | None = None) -> list[dict[str, Any]]:
    """The bottles that this may be: those in the cellar, and those that left it after the photo was taken."""
    return [
        bottle
        for bottle in change.bottles.values()
        if (bottle["status"] in HERE or (taken and bottle["status"] in LEAVES and _left_at(bottle) > taken))
        and may_hold(change, facts, bottle)
    ]


def _taken_at(photo: Mapping[str, Any]) -> datetime:
    """When a photo was taken, as the lake keeps the other times. What a camera wrote is on its own clock, which is taken
    for the owner's."""
    taken = datetime.fromisoformat(as_kept(photo["captured_at"]))
    return settings.from_the_clock(taken) if photo.get("captured_at_source") == "exif" else taken


def _maybe_ordered(change: Change, facts: Facts) -> list[dict[str, Any]]:
    """The bottles on order that this may be, now that it has come."""
    return [b for b in change.bottles.values() if b["status"] == "on_order" and may_hold(change, facts, b)]


def may_hold(change: Change, facts: Facts, bottle: Mapping[str, Any]) -> bool:
    """Whether to ask if a bottle is of the wine described, by any name it has or had."""
    return any(_may_be_the_wine(facts, called) for called in change.called(bottle["wine_id"]))


def _left_at(bottle: Mapping[str, Any]) -> str:
    """When a bottle left, at the latest: when that was recorded, if nobody said when it was."""
    return bottle["status_since"] or bottle["status_recorded_at"]


def _may_be_the_wine(facts: Facts, wine: Facts) -> bool:
    """Each rule sees what the other does not: `same_wine` a name that is split otherwise, `may_be` a missing one."""
    return wines.may_be(facts, wine) or wines.same_wine(facts, wine)


def _say_what_is_here(change: Change, facts: Facts) -> None:
    """A bottle entered by hand is added as told. Its photo may have come first, so say what is here."""
    if here := [bottle["bottle_id"] for bottle in _maybe_here(change, facts)]:
        change.say(
            f"A bottle was added beside {len(here)} here that may be of the same wine ({', '.join(here)})."
        )
    if ordered := [bottle["bottle_id"] for bottle in _maybe_ordered(change, facts)]:
        change.say(
            f"{len(ordered)} that may be of the same wine are on order ({', '.join(ordered)}). If this is one of them,"
            " record that it arrived with record_arrival, and take this entry back with take_back_bottle."
        )


# --- photos ---------------------------------------------------------------------------------------------------------


@dataclass
class _Outcome:
    """What a photo came to: label by label, the bottles it is of, their wines, what is left to ask, what it may be of,
    and what was said with it, or can be read on it, that would change a bottle that is here."""

    bottle_ids: list[str]
    labels: list[dict[str, Any]] = field(default_factory=list)
    wines: list[Identity] = field(default_factory=list)
    open_labels: list[dict[str, Any]] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    note_ids: list[str] = field(default_factory=list)
    tastings: list[Mapping[str, Any]] = field(default_factory=list)  # that were on record for its labels
    changes: list[dict[str, Any]] = field(default_factory=list)
    differs: list[dict[str, Any]] = field(default_factory=list)
    unsaid: list[int] = field(default_factory=list)  # labels of which nobody said what the wine is to them
    producers: dict[int, str] = field(default_factory=dict)  # that the owner stated for a label without one
    told: bool = False  # what they said of the tasting is on record already, or asked about

    def read_on(self, number: int, label: Facts) -> Facts:
        """What the photo itself says on a label."""
        return {k: v for k, v in label.items() if k != "producer" or number not in self.producers}

    def nameless(self) -> list[int]:
        return [entry["label"] for entry in self.labels if entry["result"] == "no_producer"]

    def ask(self, number: int, label: Facts, candidates: list[dict[str, Any]], **more: Any) -> None:
        read = self.read_on(number, label)
        self.open_labels.append({"label": number, "read": read, "candidates": candidates} | more)
        self.note(number, label, "question")

    def note(self, number: int, label: Facts, result: str, **more: Any) -> None:
        about = {"wine_id": None, "on_record_before": None, "bottle_id": None} | more
        read = wines.name(self.read_on(number, label)) or None
        self.labels.append({"label": number, "read": read, "result": result} | about)

    def came_to(self, bottle_id: str, result: str) -> None:
        """What became of a bottle, for the labels that are of it."""
        for entry in self.labels:
            if entry["bottle_id"] == bottle_id:
                entry["result"] = result


@dataclass(frozen=True)
class _Said:
    """What the person said about a photo: what its wines are to them, and what goes with that."""

    purpose: str | None
    by_label: Mapping[int, str]
    bottle_id: str | None
    answers: Mapping[int, str]
    details: dict[str, Any]
    tasting: drinking.Tasting
    producer: str | None = None
    producer_by_label: Mapping[int, str] = field(default_factory=dict)
    # What they said of a label when the photo came earlier, when that was, and the labels they answer for now.
    before: Mapping[int, str] = field(default_factory=dict)
    since: Mapping[int, datetime] = field(default_factory=dict)
    answered: Collection[int] = ()
    only: int | None = None  # the one label that this is about

    def of(self, number: int) -> str | None:
        """What a label's wine is to them: what is said of it now, else what they said of it before, else what holds
        for the photo. None while nobody said."""
        return self.by_label.get(number) or self.before.get(number) or self.purpose

    def spoken_of(self, number: int) -> bool:
        """Is anything said now that holds for this label? What is said of the whole photo does, unless they said
        something else of the label before."""
        for_all = self.producer or (self.purpose and self.purpose == self.of(number))
        each = (self.by_label, self.answers, self.producer_by_label)
        return bool(for_all) or any(number in said for said in each)

    def drunk(self, number: int) -> drinking.Tasting | None:
        """The tasting of a wine that was drunk. Only of one that they are drinking is it known when: as they said so."""
        purpose = self.of(number)
        if purpose == "drinking":
            before = None if number in self.by_label else self.since.get(number)
            now = self.tasting.occurred_at or before or settings.utcnow()
            under_way = self.tasting.occurred_at is None
            return replace(self.tasting, occurred_at=now, own_bottle=True, under_way=under_way)
        if purpose == "past":
            return replace(self.tasting, finished=True, own_bottle=True)
        return replace(self.tasting, own_bottle=False) if purpose == "elsewhere" else None

    def only_looking(self) -> bool:
        return {self.purpose, *self.by_label.values()} - {None} == {"looking"}

    def adds_nothing(self) -> bool:
        """Is each wine only looked at, or on order? What was ordered is for orders.add_order."""
        purposes = {self.purpose, *self.by_label.values()} - {None}
        return bool(purposes) and purposes <= _NOT_FROM_A_PHOTO.keys()


@dataclass(frozen=True)
class _Sent:
    """What came in: the photo, what was read on it, whether that is known to be of this photo, and whether it is to
    replace the reading on record."""

    photo: Photo | None
    reading: Reading | None
    checked: bool = True
    replaces: bool = False


def ingest_photo(
    lake: Lake,
    source: Path | bytes | str | None,
    role: str,
    *,
    purpose: str | None,
    purpose_by_label: Mapping[int, str] | None = None,
    tasting: Mapping[str, Any] | None = None,
    producer: str | None = None,
    producer_by_label: Mapping[int, str] | None = None,
    storage_unit: str | None = None,
    price: float | None = None,
    merchant: str | None = None,
    purchase_date: date | None = None,
    rack_slot: str | None = None,
    bottle_id: str | None = None,
    answers: Mapping[int, str] | None = None,
    reading: Mapping[str, Any] | None = None,
    prompt_version: str | None = None,
    photo_sha256: str | None = None,
    replace_reading: bool = False,
    extractor: Extractor | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Store a photo with what was read on it, and record what follows from what the wine is to the person.

    `purpose` is one of config extraction `purpose`, as the person said it, and `purpose_by_label` names the labels it
    does not hold for. While they have not said, pass None: nothing is written, and the answer holds the `question`. What
    they said of a label holds when the photo comes again. Of a wine that is "ordered" the photo is not kept: the answer
    names add_order. A `bottle_id` says as much as "cellar". `tasting` goes with a wine that was drunk: the fields of `log_tasting`, venue,
    menu_price and menu_price_for (glass or bottle) of a wine drunk elsewhere, occurred_at, and finished when the bottle
    is empty.

    `role` is a photo_role. A picture of an order, a bill or a mail is named as that, and refused: it can show a name and
    an address, and nothing that is stored is ever deleted.

    `source` is a file, the bytes of an image, or the SHA-256 of a photo that is stored. `reading` is what the
    assistant read, in the schema of assistant.to_read, with the prompt_version and the photo_sha256 it was given: a
    reading of another photo is refused. Without a `source` that names a stored photo; without either, the reading is
    recorded as one whose photo is not stored. Only an `extractor` has the photo read by someone else.

    A label may show no producer, or only his picture. The one the person then names holds for each label that lacks one,
    and `producer_by_label` for single ones. It is their word, and the rest stays what was read. A label that names
    another producer adds nothing until they said which is right. It can also be said later, with
    `state_producer`.

    A reading on record that names a wine stays, unless the new one is handed in with `replace_reading`.

    A label that may be of a bottle already here adds nothing: it is listed in `open_labels` with those bottles, and one
    that may be of a wine they drank with its `tastings`, as when the back of a bottle says less than its front.
    `answers` says which it is, by the label's number: a bottle_id, a note_id, or ANOTHER for one more. A reading on
    record is used for that; the photo is not read again.

    What is said of a wine that is on record as drunk goes to that tasting. Another one is only noted when the words say
    so: another day, another place, or `again` in `tasting` ("had it again", "better than last time"). When several can
    be meant, or a bottle of the wine stands in the cellar too, `open_labels` lists them in `tastings`, the likeliest
    first, and nothing is recorded of the wine until `answers` names the note_id of one, or ANOTHER for another time.

    A photo that comes again changes nothing on record by itself. When something else is said of a label than what it
    led to, `open_labels` says what is `on_record`, and INSTEAD answers that this was a mistake (labels.py).

    Place, price, shop and date hold for the bottles that the photo adds, also for a label that is answered for later.
    What they would change of a bottle that is here is listed in `changes_to_confirm`, for update_bottle.

    A `dry_run` returns the same answer with nothing written and nothing looked up, so that the person can be told
    first, and `would_record`. What would be new has no id yet.
    """
    _, details = split(
        {
            "storage_unit": storage_unit,
            "price": price,
            "merchant": merchant,
            "purchase_date": purchase_date,
            "rack_slot": rack_slot,
        }
    )
    _refuse_what_does_not_go_together(role, bottle_id, answers, reading, extractor, dry_run)
    if bottle_id is not None:
        refuse_unless_it_arrived(bottle_among(bottles(lake), bottle_id))
    sent = _sent(lake, source, role, reading, prompt_version, photo_sha256, replace_reading)
    if _is_only_ordered(lake, sent.photo, purpose, bottle_id, purpose_by_label):
        return _to_add_order(role, sent.reading)
    answers = _by_number(answers)
    said = _Said(
        purpose or None,
        _by_number(purpose_by_label),
        bottle_id,
        answers,
        details,
        drinking.said(tasting or {}),
        *_producers(producer, _by_number(producer_by_label), bottle_id),
    )
    _refuse_what_a_purpose_rules_out(role, said, bool(tasting))
    photo = sent.photo
    if photo and extractor and not answers and (said.purpose or said.by_label):
        sent = _Sent(photo, _read(lake, photo, role, extractor))
    with changing(lake, dry_run) as change:
        for_nothing = _adds_nothing(change, photo, said)
        change.dry_run = dry_run or for_nothing
        _refuse_another_role_without_a_reading(change, sent, role)
        if answers:
            _refuse_answers_to_another_reading(change, sent, role)
        row, was_here = _row(change, sent, role, said)
        role = row["photo_role"]  # what it was on record as, when the reading on record stays
        found = on_record(change, row, role in _ONE_BOTTLE)
        if not (said.purpose or said.by_label or bottle_id or found):
            return _question(role, row["extracted_json"])
        outcome = _follow(change, role, row, was_here, said, found)
        if role in _ADDS_BOTTLES:
            _pick_up_loose_photos(change, row, outcome)
        labels = [_within_limits(label) for label in (row["extracted_json"] or {}).get("labels", [])]
        others = [
            one for one in _without_a_producer(change).values() if one["photo_sha256"] != row["photo_sha256"]
        ]
        _ask_whether_it_is_this_wine(change, others, [label for label in labels if label.get("producer")])
        _say_what_to_confirm(change, outcome)
        _say_what_is_not_kept(change, photo, role, said, outcome)
        _say_when_unchecked(change, sent)
        change.write(photo)
    would_be = _what_would_be(change, dry_run, for_nothing)
    answer: dict[str, Any] = _answer(change, row, was_here, outcome) | would_be
    if outcome.unsaid:
        asked = _question(role, row["extracted_json"], outcome.unsaid)
        answer |= {"question": asked["question"], "messages": [*asked["messages"], *answer["messages"]]}
    return answer


def _adds_nothing(change: Change, photo: Photo | None, said: _Said) -> bool:
    """Of a wine that was only looked at the photo is not kept either, unless it is on record."""
    return said.adds_nothing() and not _before(change, photo)


def _what_would_be(change: Change, dry_run: bool, for_nothing: bool) -> dict[str, bool]:
    """For a caller that asks before it writes: is there anything to write?"""
    return {"would_record": any(change.lines.values()) and not for_nothing} if dry_run else {}


def _by_number(said: Mapping[Any, str] | None) -> dict[int, str]:
    """What was said by the number of a label, which is a text in JSON."""
    return {int(k) if isinstance(k, str) and k.isdecimal() else k: v for k, v in (said or {}).items()}


def state_producer(
    lake: Lake,
    label_id: str,
    producer: str,
    *,
    answer: str | None = None,
    remark_ids: Collection[str] = (),
    storage_unit: str | None = None,
    rack_slot: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Who made the wine of a label on record, as the person says it later: one of those that `without_a_producer` lists.
    It is their word, a line of its own, and what they said of the photo then happens to the wine, on the day they said
    it. `remark_ids` are what they said of the wine by a name of their own: from then on it is said of the wine.

    The answer is that of ingest_photo, also when the wine may be one on record. `answer` then says which.
    """
    place = given({"storage_unit": storage_unit, "rack_slot": rack_slot})
    with changing(lake, dry_run) as change:
        lacking = _without_a_producer(change)
        if (this := lacking.pop(label_id, None)) is None:
            raise ValueError("There is no such label on record that lacks a producer.")
        if place and this["purpose"] != "cellar":
            raise ValueError("A place is for a bottle that goes into the cellar, and this wine is not one.")
        label = this["label"]
        stated = _producers(None, {label: producer}, None)
        row = wines.latest(lake, PHOTOS)[this["photo_sha256"]]
        answers = {label: answer} if answer else {}
        said = _Said(None, {}, None, answers, place, drinking.said({}), *stated, only=label)
        role = row["photo_role"]
        outcome = _follow(change, role, row, True, said, on_record(change, row, role in _ONE_BOTTLE))
        if role in _ADDS_BOTTLES:
            _pick_up_loose_photos(change, row, outcome)
        _take_along(change, outcome, remark_ids)
        _ask_whether_it_is_this_wine(change, lacking.values(), [this["facts"] | {"producer": producer}])
        change.write()
    return _answer(change, row, True, outcome)


def _take_along(change: Change, outcome: _Outcome, remark_ids: Collection[str]) -> None:
    """What they said of the wine while it was on no record, and had only the name they gave it."""
    named = [entry["wine_id"] for entry in outcome.labels if entry["wine_id"]]
    if remark_ids and not named:
        change.say("What they said of the wine is taken along once it is known which one it is.")
        return
    for remark_id in dict.fromkeys(remark_ids):
        line = change.remarks.get(remark_id)
        if line is None or line["taken_back"] or line["about"]:
            raise ValueError(f"There is no remark {str(remark_id)[:60]!r} about a wine that is on no record.")
        first = datetime.fromisoformat(line["noted_at"] or line["recorded_at"])
        change.again(REMARKS, line, about_kind="wine", about=named, noted_at=first)


def _ask_whether_it_is_this_wine(
    change: Change, lacking: Iterable[Mapping[str, Any]], named: Collection[Facts]
) -> None:
    """What names the producer of one wine may name the one that another label left open. That it is the same wine is for
    them to say."""
    for entry in lacking:
        if fitting := [one for one in named if _may_be_the_wine(entry["facts"], one)]:
            change.say(
                f"Also on record, without a producer: {entry['read']}, which may be this wine. If they say that it is,"
                f" state_producer takes it, with label_id {entry['label_id']} and producer {fitting[0]['producer']!r}."
            )


def without_a_producer(lake: Lake) -> list[dict[str, Any]]:
    """The labels on record of a wine the owner has, had or drank that name no producer, while nobody said who made it: no
    wine is recorded for them. The last one first. The review queue asks about the same."""
    with changing(lake, dry_run=True) as change:
        found = _without_a_producer(change)
    of = ("label_id", "read", "purpose", "bottle_details")
    return [
        {k: entry[k] for k in of} | {"said_on": str(settings.day_of(entry["said_at"]))}
        for entry in found.values()
    ]


def _without_a_producer(change: Change) -> dict[str, dict[str, Any]]:
    """By label_id. The last one first."""
    found = [
        about
        for about, _, is_known in _naming_no_producer(change)
        if not is_known and about["purpose"] not in (None, *_NOT_FROM_A_PHOTO)
    ]
    found.sort(key=lambda entry: entry["said_at"], reverse=True)
    return {entry["label_id"]: entry for entry in found}


def _naming_no_producer(change: Change) -> Iterator[tuple[dict[str, Any], OnRecord, bool]]:
    """Every label on record that names no producer, with its label_id, which is the photo and the number of the label in
    the reading on record; what it led to; and whether it is known which wine it is of. The model int_unnamed_labels has
    the same rule."""
    of_something = {of["wine_id"] for of in (*change.bottles.values(), *change.notes())}
    for sha, row in wines.latest(change.lake, PHOTOS).items():
        one = row["photo_role"] in _ONE_BOTTLE
        record = on_record(change, row, one)
        known = {n for n, line in lines_by_label(change.said, row, one) if line["wine_id"] in of_something}
        # Sent as one of a bottle, all that is on it is of that bottle.
        is_of_a_bottle = any(event["photo_label"] is None for event in _linked(change, sha))
        for number, label in enumerate((row["extracted_json"] or {}).get("labels", []), 1):
            if label.get("producer") or label.get("not_wine"):
                continue
            of = record.get(number, OnRecord())
            about = {
                "label_id": f"{sha}/{number}",
                "photo_sha256": sha,
                "label": number,
                "read": wines.name(label) or None,
                "bottle_details": {k: as_kept(v) for k, v in _kept_with(row).items()},
                "purpose": of.said,
                "said_at": of.said_at,
                "facts": _within_limits(label),
            }
            yield about, of, is_of_a_bottle or of.counts or number in known


def named_since(lake: Lake) -> list[dict[str, Any]]:
    """The labels that name no producer whose wine is on record, since the person said who made it. The last one first. Of a
    bottle of the cellar the bottle_id, by which it is corrected. Of a wine that was only drunk the change_id: taken back,
    the label is asked about again."""
    with changing(lake, dry_run=True) as change:
        found = [
            (about, of) for about, record, _ in _naming_no_producer(change) for of in _all_it_led_to(record)
        ]
    first: dict[str, str] = {}
    for line in lake.rows(NOTES):
        first.setdefault(line["note_id"], line["recorded_at"])
    found.sort(key=lambda one: one[0]["said_at"] or "", reverse=True)
    return [
        {k: about[k] for k in ("label_id", "read", "purpose")}
        | {"wine": wines.name(change.wines.get(of["wine_id"], {}))}
        | (
            {"change_id": undo.change_of(lake, first[of["note_id"]])}
            if "note_id" in of
            else {"bottle_id": of["bottle_id"]}
        )
        for about, of in found
    ]


def _all_it_led_to(record: OnRecord) -> list[Mapping[str, Any]]:
    return [*record.bottles, *record.tastings]


def ingest_photos(
    lake: Lake,
    sent: Iterable[Mapping[str, Any]],
    *,
    purpose: str | None,
    tasting: Mapping[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Several photos for which the person gave one answer, such as twenty of past wines. Each of `sent` holds the
    arguments of ingest_photo for one photo: source, role, reading, and what goes with them, such as its own `tasting`.
    The one for all of them holds the place and the day, not a score or a price.

    One that is refused stops none of the others: its answer says why.
    """
    sent, shared = [*sent], dict(tasting or {})
    if len(sent) > 1:
        shared = {k: v for k, v in shared.items() if k not in drinking.OF_ONE_WINE}
    answers = [_one_of_several(lake, photo, purpose, shared, dry_run) for photo in sent]
    refused = [n for n, answer in enumerate(answers, 1) if answer.get("refused")]
    messages = [f"Refused: photo {', '.join(map(str, refused))}."] if refused else []
    if len(shared) < len(tasting or {}):
        messages.append(
            f"{_SEVERAL_WERE_DRUNK} Give it in the tasting of its photo, or to add_to_tasting with its note_id."
        )
    question = next((answer["question"] for answer in answers if answer.get("question")), None)
    if question:
        labels = [
            {"photo": n} | label
            for n, answer in enumerate(answers, 1)
            for label in (answer.get("question") or {}).get("labels", [])
        ]
        question = question | {"labels": labels}
    return {
        "question": question,
        "recorded": any(answer["recorded"] for answer in answers),
        "photos": answers,
        "messages": messages,
    }


def _one_of_several(
    lake: Lake,
    photo: Mapping[str, Any],
    purpose: str | None,
    tasting: Mapping[str, Any] | None,
    dry_run: bool,
) -> dict[str, Any]:
    said: dict[str, Any] = {"source": None, "purpose": purpose, "tasting": tasting, "dry_run": dry_run}
    try:
        return ingest_photo(lake, **said | dict(photo))
    except (ValueError, TypeError) as e:
        return {"refused": str(e), "recorded": False}


def store_photo(lake: Lake, source: Path | bytes, role: str) -> dict[str, Any]:
    """Keep a photo that nobody has read yet, and nothing else, because the person said to store this file: it stays for
    good. What its wine is to them is asked when it is read. ingest_photo then takes the reading with its SHA-256."""
    _refuse_what_does_not_go_together(role, None, None, None, None, False)
    photo = photos.read_image(source)
    with changing(lake) as change:
        row, was_here = _photo_row(change, _Sent(photo, None), role)
        change.write(photo)
    kept = ("photo_sha256", "photo_role", "extraction_status", "near_duplicate_of")
    return {k: row[k] for k in kept} | {"already_here": was_here, "messages": change.messages}


def _answer(change: Change, row: Mapping[str, Any], was_here: bool, outcome: _Outcome) -> dict[str, Any]:
    new = _stated(change)
    answer = {
        "question": None,
        "recorded": not change.dry_run and any(change.lines.values()),
        "photo_sha256": row["photo_sha256"],
        "photo_role": row["photo_role"],
        "already_here": was_here,
        "extraction_status": row["extraction_status"],
        "extraction_model": row["extraction_model"],
        "near_duplicate_of": row["near_duplicate_of"],
        "read": row["extracted_json"],
        "labels": [
            entry
            | {"wine": wines.name(change.wines.get(entry["wine_id"], {})) or None}
            | {"fills_in": new.get(entry["wine_id"], {})}
            for entry in sorted(outcome.labels, key=lambda entry: entry["label"])
        ],
        "wines": [_shown(i) for i in outcome.wines],
        "open_labels": sorted(outcome.open_labels, key=lambda entry: entry["label"]),
        "candidates": outcome.candidates,
        "changes_to_confirm": outcome.changes,
        "read_otherwise": outcome.differs,
        "bottle_ids": list(dict.fromkeys(outcome.bottle_ids)),
        "note_ids": outcome.note_ids,
        "messages": change.messages,
    }
    return _without_new_ids(answer, change) if change.dry_run else answer


def _stated(change: Change) -> dict[str, dict[str, Any]]:
    """What this change states anew of each wine."""
    new: dict[str, dict[str, Any]] = {}
    for line in change.lines[WINES]:
        said = {k: line[k] for k in wines.FIELDS if line.get(k) not in (None, [])}
        new.setdefault(line["wine_id"], {}).update(said)
    return new


def _question(role: str, data: Mapping[str, Any] | None, about: Iterable[int] = ()) -> dict[str, Any]:
    """The answer while nobody said what the wine is to the person: what to ask them, and what was read so far. With the
    labels it is `about`, when they said it of the others."""
    asked = settings.config("extraction")["purpose"]
    labels = list(enumerate((data or {}).get("labels", []), 1))
    if about := {*about}:
        labels = [(n, label) for n, label in labels if n in about]
    unnamed = [str(n) for n, label in labels if not label.get("producer") and not label.get("not_wine")]
    nameless = [
        f"No producer could be read on label {', '.join(unnamed)}. If the person knows who made it, send that along, in"
        " producer or producer_by_label."
    ]
    of = f" of label {', '.join(str(n) for n, _ in labels)}, and say it in purpose_by_label" if about else ""
    return {
        "question": {
            "text": asked["question"],
            "choices": [{"purpose": k, "means": v} for k, v in asked["choices"].items()],
            "labels": [{"label": n, "read": wines.name(label) or None} for n, label in labels],
        },
        "recorded": False,
        "photo_role": role,
        "read": data,
        "messages": [
            f"Nothing was recorded{of}: ask the person, then send the same again with purpose.",
            *(nameless if unnamed else []),
        ],
    }


def _is_only_ordered(lake: Lake, photo: Photo | None, purpose: str | None, *said_too: Any) -> bool:
    """Is all that they said that the wine is on order, and the photo none that is stored? What a stored one led to may
    have been a mistake."""
    new = photo is None or photo.sha256 not in wines.latest(lake, PHOTOS)
    return purpose == "ordered" and new and not any(said_too)


def _to_add_order(role: str, found: Reading | None) -> dict[str, Any]:
    """The answer for a wine that is on order: what came may be a picture of the order, so nothing of it is kept, and it
    is told as for one that is named as that."""
    return {
        "question": None,
        "recorded": False,
        "photo_role": role,
        "read": found.data if found else None,
        "messages": [settings.config("extraction")["papers"]["refused"]],
    }


def _producers(
    producer: str | None, by_label: Mapping[int, str] | None, bottle_id: str | None
) -> tuple[str | None, dict[int, str]]:
    stated = split({"producer": producer})[0].get("producer")
    each = {n: split({"producer": p})[0].get("producer") for n, p in (by_label or {}).items()}
    if bottle_id and (stated or each):
        raise ValueError(
            "The bottle is named by its bottle_id. Its producer is corrected with update_bottle."
        )
    if blank := [str(n)[:20] for n, p in each.items() if not p]:
        raise ValueError(f"producer_by_label names no producer for label {', '.join(blank)}.")
    return stated, {n: p for n, p in each.items() if p}


def _refuse_what_a_purpose_rules_out(role: str, said: _Said, drunk: bool) -> None:
    choices = settings.config("extraction")["purpose"]["choices"]
    stated = [*([said.purpose] if said.purpose else []), *said.by_label.values()]
    if wrong := [str(p)[:60] for p in stated if p not in [*choices]]:
        raise ValueError(f"purpose must be one of {', '.join(choices)}, not {', '.join(wrong)}")
    purposes = {*stated} or ({"cellar"} if said.bottle_id else set())
    drinks = purposes & {*_DRUNK}
    if said.by_label and role in _ONE_BOTTLE:
        raise ValueError(f"purpose_by_label is for a photo of several bottles, not for a {role} photo.")
    if role == "shelf_scan" and drinks:
        raise ValueError(
            "A shelf_scan is only looked at: send wines that were drunk as haul_group or front_label."
        )
    if said.bottle_id is not None and purposes & {"elsewhere", *_NOT_FROM_A_PHOTO}:
        raise ValueError(
            f"bottle_id is for a bottle of the cellar, whose purpose is cellar, drinking or past, not {said.purpose}."
        )
    if said.purpose or said.bottle_id:  # else what they said of it before may take it
        _refuse_what_goes_with_another_purpose(said, purposes, drunk)


def _refuse_what_goes_with_another_purpose(said: _Said, purposes: set[str], drunk: bool) -> None:
    if said.details and "cellar" not in purposes:
        given_too = ", ".join(sorted(said.details))
        raise ValueError(
            f"{given_too}: these are for a bottle that goes into the cellar. What a wine cost elsewhere is menu_price"
            " in tasting, and where it was drunk is venue."
        )
    if said.tasting.served and "elsewhere" not in purposes:
        raise ValueError(drinking.ONLY_ELSEWHERE)
    if drunk and not purposes & {*_DRUNK}:
        raise ValueError(f"tasting is for a wine that was drunk: its purpose is one of {', '.join(_DRUNK)}.")


def _refuse_what_does_not_go_together(
    role: str,
    bottle_id: str | None,
    answers: Mapping[int, str] | None,
    reading: Mapping[str, Any] | None,
    extractor: Extractor | None,
    dry_run: bool,
) -> None:
    papers = settings.config("extraction")["papers"]
    if role in papers["roles"]:
        raise ValueError(papers["refused"])
    roles = contracts.enum(PHOTOS, "photo_role")
    if role not in roles:
        raise ValueError(f"photo_role must be one of {', '.join(roles)}, not {str(role)[:60]!r}")
    if bottle_id is not None and answers:
        raise ValueError("Give bottle_id for a photo of one bottle, or answers for its labels, not both.")
    if bottle_id is not None and role not in _ONE_BOTTLE:
        raise ValueError(f"A {role} photo is not of one bottle: leave bottle_id out.")
    if reading is not None and extractor:
        raise ValueError("A photo is read by the assistant or by a model asked through the API, not by both.")
    if dry_run and extractor:
        raise ValueError(
            "A dry run does not ask the API: each photo it reads is paid for, and could be read"
            " otherwise the next time."
        )


def _sent(
    lake: Lake,
    source: Path | bytes | str | None,
    role: str,
    reading: Mapping[str, Any] | None,
    prompt_version: str | None,
    photo_sha256: str | None,
    replaces: bool = False,
) -> _Sent:
    """The photo and the reading that came, checked against each other. `photo_sha256` names the photo that was read."""
    if reading is None and (prompt_version is not None or replaces):
        raise ValueError("prompt_version and replace_reading are about a reading, and none was handed in.")
    found = handed_in(reading, role, prompt_version) if reading is not None else None
    if source is None:
        source = photo_sha256
    photo = photos.find(lake, source) if source is not None else None
    if photo and photo_sha256 not in (None, photo.sha256):
        raise ValueError(
            f"The reading is of another photo: {str(photo_sha256)[:64]!r} was read, and this one is {photo.sha256}."
            " Look at this photo and read it, or send the one that was read."
        )
    if photo and photo.problem and found:
        raise ValueError(
            f"The file cannot be what was read: {photo.problem}. Send the photo again, or hand the reading in without"
            " it."
        )
    named = photo_sha256 is not None or isinstance(source, str)
    return _Sent(photo, found, checked=named or not (photo and found), replaces=replaces)


def _say_when_unchecked(change: Change, sent: _Sent) -> None:
    if change.lines[PHOTOS] and not sent.checked:
        change.say(
            "Whether the reading is of this very photo could not be checked, since no photo_sha256 came with it."
        )


def _say_what_is_not_kept(
    change: Change, photo: Photo | None, role: str, said: _Said, outcome: _Outcome
) -> None:
    if said.only_looking():
        kept = change.lines[PURPOSES] and not change.dry_run
        change.say(
            "Only looked at: that was noted for the photo, which is here since before, and nothing else was recorded."
            if kept
            else "Only looked at: nothing was recorded."
        )
        return
    if (said.tasting.taste or said.tasting.served) and not (change.lines[NOTES] or outcome.told):
        ids = [n["note_id"] for n in change.notes() if n["bottle_id"] in outcome.bottle_ids]
        ids += [t["note_id"] for t in outcome.tastings]
        how = f" add_to_tasting adds it to one on record: {', '.join(ids)}." if ids else ""
        change.say(f"What was said of the tasting was not recorded.{how}")
    if said.details and not (change.lines[EVENTS] or outcome.open_labels or outcome.changes):
        change.say("No bottle was added, so the place, price and shop were not recorded.")
    if not photo:
        _say_that_no_photo_came(change, role, outcome)


def _say_that_no_photo_came(change: Change, role: str, outcome: _Outcome) -> None:
    if change.lines[NOTES] and not change.lines[EVENTS]:
        change.say("No photo is stored with this, only what was read.")
    elif change.lines[WINES] or change.lines[EVENTS]:
        how = "Send the file with the bottle_id to add it."
        if role not in _ONE_BOTTLE:
            of = (f"label {e['label']} is {e['bottle_id']}" for e in outcome.labels if e["bottle_id"])
            how = f"To add it, send the file with the same reading and with answers: {', '.join(of)}."
        change.say(f"No photo is stored with this, only what was read. {how}")
    else:
        change.say(
            "Nothing was recorded, and what was read is not kept, since the photo itself did not come."
        )


def _without_new_ids(answer: dict[str, Any], change: Change) -> dict[str, Any]:
    """The answer of a dry run without the ids it made up: the change that is written will make others."""
    new = {line["wine_id"] for line in change.lines[WINES] if not _on_record(change, line["wine_id"])}
    bottles_new = {e["bottle_id"] for e in change.lines[EVENTS] if e["event_type"] == "acquired"}
    for entry in (*answer["labels"], *answer["wines"]):
        entry |= {k: None for k in ("wine_id", "bottle_id") if entry.get(k) in new | bottles_new}
    answer["bottle_ids"] = [b for b in answer["bottle_ids"] if b not in bottles_new]
    answer["note_ids"] = []
    for bottle_id in bottles_new:
        answer["messages"] = [
            re.sub(rf"(the new )?(bottle )?{bottle_id}", "the new bottle", m) for m in answer["messages"]
        ]
    return answer


def _on_record(change: Change, wine_id: str) -> bool:
    return any(line["wine_id"] == wine_id for line in wines.latest(change.lake, WINES).values())


def _refuse_another_role_without_a_reading(change: Change, sent: _Sent, role: str) -> None:
    """What a shelf, a group and a neck label are read for differs, so a reading does not serve for another role."""
    before = _before(change, sent.photo)
    if before and not sent.reading and before["photo_role"] != role and before["extracted_json"]:
        raise ValueError(
            f"This photo is on record as {before['photo_role']}. To use it as {role}, look at it again and hand in what"
            " you read for that."
        )


def _refuse_answers_to_another_reading(change: Change, sent: _Sent, role: str) -> None:
    """Answers go by the numbers of one reading. When the one on record stays, they must not be for another."""
    before = _before(change, sent.photo)
    if not sent.reading and not (before and before["extracted_json"]):
        raise ValueError("There is no reading to answer for: hand it in with the answers.")
    another = before and sent.reading and sent.reading.data != before["extracted_json"]
    if before and another and _why_it_stays(before, role, sent):
        raise ValueError(
            "This photo is on record with another reading, whose labels may have other numbers. Send it without a"
            " reading and without answers to see the labels that are open, then answer for those. If this reading"
            " is the right one, hand it in with replace_reading."
        )


def _before(change: Change, photo: Photo | None) -> dict[str, Any] | None:
    return wines.latest(change.lake, PHOTOS).get(photo.sha256) if photo else None


def _why_it_stays(before: Mapping[str, Any], role: str, sent: _Sent) -> str | None:
    """Why the reading on record is not replaced by the one that came, in words, or None when it is.

    A line of the lake stays for good, but the tables show the last one. So a reading that names a wine only makes way
    for one that is said to be right, or for one of another role that is no poorer.
    """
    new, same_role = sent.reading, before["photo_role"] == role
    if new is None:
        return "it was not read again." if same_role or before["extracted_json"] else None
    if before["extraction_status"] in _READ_AGAIN:
        return None
    if same_role and new.data == before["extracted_json"]:
        return "the reading on record says the same."
    return None if sent.replaces else _why_it_is_kept(before, new, role)


def _why_it_is_kept(before: Mapping[str, Any], new: Reading, role: str) -> str | None:
    """Why a reading on record stays when another one comes and nobody says which is right."""
    same_role = before["photo_role"] == role
    old_worth = _worth(before["extraction_status"], before["extracted_json"])
    worth = _worth(new.status, new.data)
    if role == "pour_color" and not same_role and old_worth[2]:
        return "the reading on record was kept, for its labels. The colour in the glass was not recorded."
    why = f"less could be read this time ({new.detail or 'fewer wines'})" if worth < old_worth else None
    if why or (same_role and (old_worth[1] or worth == old_worth)):
        kept = "the reading on record was kept" + (f", since {why}." if why else ".")
        return kept + (" If the new one is right, hand it in with replace_reading." if new.data else "")
    return None


def _worth(status: str, data: Mapping[str, Any] | None) -> tuple[int, int, int]:
    """To compare two readings of one photo: whether it could be read, how many wines are named, how many labels."""
    labels = data["labels"] if data else []
    named = [label for label in labels if label.get("producer") and not label.get("not_wine")]
    return {"read": 2, "illegible": 1}.get(status, 0), len(named), len(labels)


def _was_read(before: Mapping[str, Any] | None, role: str) -> bool:
    """The same bytes are read again only when the earlier reading failed or was skipped, or when they are now said to
    show something else."""
    return (
        before is not None and before["photo_role"] == role and before["extraction_status"] not in _READ_AGAIN
    )


def _read(lake: Lake, photo: Photo, role: str, extractor: Extractor | None) -> Reading | None:
    """A new reading, or None when nobody can read or one is on record. Made before the change begins: it can take a
    minute, and other writers need not wait for it."""
    if extractor is None or _was_read(wines.latest(lake, PHOTOS).get(photo.sha256), role):
        return None
    return extractor.read(photo, role)


def _row(change: Change, sent: _Sent, role: str, said: _Said) -> tuple[Mapping[str, Any], bool]:
    """The photo's row, and whether it was here already. For a photo that did not come, what its row would hold, for
    this change only: raw_bottle_photos holds photos. `call` then tells this call, with what was `said`, from others."""
    reading = sent.reading
    if sent.photo:
        return _photo_row(change, sent, role)
    if reading is None:
        raise ValueError("Send the photo, or what can be read on it.")
    return {
        "call": json.dumps([role, reading.data, asdict(said)], sort_keys=True, default=str),
        "photo_sha256": None,
        "photo_role": role,
        "extraction_status": reading.status,
        "extracted_json": reading.data,
        "extraction_model": reading.model,
        "near_duplicate_of": None,
        "captured_at": change.now,
    }, False


def _photo_row(change: Change, sent: _Sent, role: str) -> tuple[Mapping[str, Any], bool]:
    """The row of a photo that came, and whether it was here already."""
    photo = sent.photo
    assert photo is not None
    earlier = wines.latest(change.lake, PHOTOS)
    before = earlier.get(photo.sha256)
    if before and (stays := _why_it_stays(before, role, sent)):
        change.say(f"This photo was already here, as {before['photo_role']}; {stays}")
        return before, True
    unread = (
        Reading("failed", None, None, photo.problem)
        if photo.problem
        else Reading("skipped", None, None, "no reading was handed in")
    )
    reading = sent.reading or unread
    if reading.status != "read":
        change.say(f"The photo was not read ({reading.status}: {reading.detail}).")
    taken, taken_source = photo.captured_at, photo.captured_at_source
    if before:
        taken, taken_source = datetime.fromisoformat(before["captured_at"]), before["captured_at_source"]
    alike = photos.near_duplicate(
        photo.dhash,
        [(sha, row["photo_dhash"]) for sha, row in earlier.items() if sha != photo.sha256],
        settings.config("extraction")["photo"]["near_duplicate_distance"],
    )
    if alike and role in _ADDS_BOTTLES:
        change.say("It looks like an earlier photo (near_duplicate_of).")
    row = change.add(
        PHOTOS,
        photo_sha256=photo.sha256,
        photo_dhash=photo.dhash,
        media_type=photo.media_type,
        photo_role=role,
        extraction_status=reading.status,
        extracted_json=reading.data,
        extraction_model=reading.model,
        near_duplicate_of=alike,
        captured_at=taken,
        captured_at_source=taken_source,
    )
    return row, False


def _linked(change: Change, photo_sha256: str | None) -> list[dict[str, Any]]:
    """The events on record that came with this photo, but for those of a bottle entered by mistake."""
    return [
        e
        for e in change.events.values()
        if photo_sha256 and e["photo_sha256"] == photo_sha256 and e["bottle_id"] in change.bottles
    ]


def _follow(
    change: Change,
    role: str,
    row: Mapping[str, Any],
    was_here: bool,
    said: _Said,
    found: dict[int, OnRecord],
) -> _Outcome:
    """Link the photo to the bottle it is of, add the bottles it shows, record what was drunk, or ask. `found` is what
    its labels led to before."""
    outcome = _Outcome(sorted({e["bottle_id"] for e in _linked(change, row["photo_sha256"])}))
    labels = _wines_on(change, row, outcome, said.only)
    _refuse_exceptions_for_no_label(row, said)
    read = (row["extracted_json"] or {}).get("labels")
    numbers = [*labels] or ([1] if role in _ONE_BOTTLE and not read else [])
    said = _said_of_its_labels(said, numbers, found)
    _add_who_made_them(change, outcome, labels, said, found)
    if said.bottle_id is not None:
        _of_one_bottle(change, outcome, said.bottle_id, labels, row, was_here, said)
        _say_what_else_it_led_to(change, found, said.bottle_id)
        _keep_their_word(change, row, [] if said.before and not said.purpose else numbers, said)
        return outcome
    left = _left_to_settle(change, outcome, row, labels or dict.fromkeys(numbers, {}), found, was_here, said)
    # What was a mistake is taken back by now, and what is on record has no answer left to wait for.
    open_yet = {n: a for n, a in said.answers.items() if a != INSTEAD and (n in left or n not in numbers)}
    rest = {n: labels[n] for n in left if n in labels}
    _go_on(
        change,
        outcome,
        role,
        row,
        rest,
        found,
        was_here,
        replace(said, answers=open_yet, answered=[*said.answers]),
    )
    _keep_their_word(change, row, left, said)
    return outcome


def _said_of_its_labels(said: _Said, numbers: list[int], found: Mapping[int, OnRecord]) -> _Said:
    """With what they said of the labels before. Of a photo that shows one wine, what is said is said of that wine."""
    since = {n: datetime.fromisoformat(record.said_at) for n, record in found.items() if record.said_at}
    said = replace(said, before={n: record.said for n, record in found.items() if record.said}, since=since)
    purpose = said.purpose or ("cellar" if said.bottle_id else None)
    return replace(said, by_label={numbers[0]: purpose}) if purpose and len(numbers) == 1 else said


def _add_who_made_them(
    change: Change, outcome: _Outcome, labels: dict[int, Facts], said: _Said, found: dict[int, OnRecord]
) -> None:
    """The producer they stated, for each label that shows none. One that led to a wine of another producer stays as it
    is."""
    for number, label in labels.items():
        stated = said.producer_by_label.get(number, said.producer)
        if not stated or label.get("producer"):
            continue
        record = found.get(number, OnRecord())
        of = change.wines.get(next((e["wine_id"] for e in (*record.bottles, *record.tastings)), ""), {})
        if number not in said.answers and wines.unlike("producer", of, {"producer": stated}):
            change.say(
                f"Label {number} is on record as {wines.name(of)} already, so it was left as it is. If {stated!r} is right,"
                " take back what said that first."
            )
            continue
        if not record.counts and _is_like_new(change, record, stated, said.only):
            found[number] = OnRecord(record.said, said_at=record.said_at)
        outcome.producers[number] = stated
        labels[number] = label | {"producer": stated}


def _is_like_new(change: Change, record: OnRecord, producer: str, only: int | None) -> bool:
    """Of a label whose entry was taken back: is it one that nobody asks about, since somebody else made the wine? The same
    producer brings the entry back only when they speak of this very label (`only`), and hear that it was taken back."""
    undone = {t["wine_id"] for t in record.undone}
    undone |= {e["wine_id"] for e in change.events.values() if e["bottle_id"] in record.mistaken}
    before = [line for line in change.lake.rows(WINES) if line["wine_id"] in undone and line["producer"]]
    if not any(not wines.unlike("producer", line, {"producer": producer}) for line in before):
        return True
    if only:
        change.say("It was on record like this before, and was taken back as entered by mistake.")
    return only is not None


def _keep_their_word(change: Change, row: Mapping[str, Any], labels: Iterable[int], said: _Said) -> None:
    """What the wine is to them holds when the photo comes again. Without the photo there is nothing to tell it by."""
    for number in labels:
        purpose = said.of(number)
        if row["photo_sha256"] and purpose and purpose != said.before.get(number):
            change.add(PURPOSES, photo_sha256=row["photo_sha256"], photo_label=number, purpose=purpose)


def _go_on(
    change: Change,
    outcome: _Outcome,
    role: str,
    row: Mapping[str, Any],
    labels: dict[int, Facts],
    found: Mapping[int, OnRecord],
    was_here: bool,
    said: _Said,
) -> None:
    """What follows for the labels that did not lead to anything yet, or to something else."""
    for number in [n for n in labels if said.of(n) in _NOT_FROM_A_PHOTO]:
        outcome.note(number, labels.pop(number), _NOT_FROM_A_PHOTO[str(said.of(number))])
    if ordered := [str(entry["label"]) for entry in outcome.labels if entry["result"] == "ordered"]:
        change.say(
            f"Nothing was recorded for label {', '.join(ordered)}: add_order takes a wine that is on order."
        )
    drunk = {said.of(n) for n in labels or [1]} & {*_DRUNK}
    by_label = row["extracted_json"] and (drunk or role in _ADDS_BOTTLES)
    if said.answers and not found and not by_label:
        raise ValueError(f"A {role} photo has no labels to answer for: send it with bottle_id.")
    if by_label:
        settled = {n: r.bottles[0]["bottle_id"] for n, r in found.items() if r.bottles and n not in labels}
        _label_by_label(change, outcome, role, row, labels, settled, was_here, said)
    elif role in _OF_A_BOTTLE_HERE and (labels or (1 not in found and said.of(1) != "looking")):
        _find_its_bottle(change, outcome, labels, row, was_here, said)
    elif role in _ADDS_NOTHING and not any(record.counts for record in found.values()):
        change.say(_ADDS_NOTHING[role])


def _left_to_settle(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    labels: Mapping[int, Facts],
    found: dict[int, OnRecord],
    was_here: bool,
    said: _Said,
) -> dict[int, Facts]:
    """The labels for which something is to be done. What is on record for another stays, or they are asked about it."""
    _place_what_an_earlier_reading_led_to(change, row, labels, found)
    left = {}
    for number, label in labels.items():
        record, now = found.get(number, OnRecord()), said.by_label.get(number)
        verdict = record.verdict(now, said.answers.get(number))
        if verdict == "stays" and not _is_another_time(change, row, number, record, said):
            _leave(change, outcome, row, number, label, record, was_here, said)
        elif verdict == "ask":
            _ask_whether_it_changed(change, outcome, number, label, record, now)
        elif not _is_the_bottle_on_record(change, outcome, row, number, label, record, said):
            left[number] = label
            if now not in (None, "looking") and record.taken_back() and not record.counts:
                change.say(f"What label {number} led to before stays taken back: {record.taken_back()}.")
    for number in [n for n in left if said.of(n) is None]:
        outcome.unsaid.append(number)
        outcome.note(number, left.pop(number), "not_said")
    return left


def _place_what_an_earlier_reading_led_to(
    change: Change, row: Mapping[str, Any], labels: Mapping[int, Facts], found: dict[int, OnRecord]
) -> None:
    """The tastings of a photo that was read again have the numbers of the earlier reading. A label that names such a
    wine is of it; when none does, any may be, and they are asked."""
    sha, placed = row["photo_sha256"], [t["note_id"] for record in found.values() for t in record.tastings]
    of_it = [n for n in change.notes() if sha and n["photo_sha256"] == sha and n["wine_id"]]
    drunk = {n["wine_id"]: n for n in of_it if n["note_id"] not in placed}
    if not drunk:
        return
    for number, label in labels.items():
        identity = wines.identify(label, change.wines, change.names_before) if label.get("producer") else None
        if identity and identity.wine_id in drunk:
            found.setdefault(number, OnRecord()).tastings.append(drunk.pop(identity.wine_id))
    for number in labels:
        if drunk and not found.setdefault(number, OnRecord()).counts:
            found[number].maybe = [*drunk.values()]


def _is_the_bottle_on_record(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    record: OnRecord,
    said: _Said,
) -> bool:
    """Was that the answer to what was asked? If it was that what is on record was a mistake, that is taken back, and
    the label is like one of a new photo."""
    answer, bottles = said.answers.get(number), [b["bottle_id"] for b in record.bottles]
    if answer == INSTEAD:
        record.refuse_unless_one_is_wrong(number)
        take_back(change, row["photo_sha256"], record)
        outcome.bottle_ids[:] = [b for b in outcome.bottle_ids if b not in bottles]
    if answer in (None, ANOTHER, INSTEAD) or not bottles:
        return False
    if answer not in bottles:
        raise ValueError(f"Label {number} already is bottle {', '.join(bottles)}.")
    tasting = said.drunk(number)
    if not tasting or tasting.own_bottle is False:
        raise ValueError(_NO_BOTTLE_OF_THEIRS.format(number=number))
    _note_as_here(change, outcome, number, label, str(answer))
    _open(change, outcome, str(answer), row, number, tasting)
    _keep_their_word(change, row, [number], said)
    return True


def _refuse_exceptions_for_no_label(row: Mapping[str, Any], said: _Said) -> None:
    """An exception that no label carries would let the answer for the whole photo hold where it was not meant to."""
    count = len((row["extracted_json"] or {}).get("labels", []))
    for name, by_label in {
        "purpose_by_label": said.by_label,
        "producer_by_label": said.producer_by_label,
    }.items():
        if wrong := [str(n)[:20] for n in by_label if n not in range(1, count + 1)]:
            raise ValueError(f"{name} names label {', '.join(wrong)}, and {count} were read.")


def _of_one_bottle(
    change: Change,
    outcome: _Outcome,
    bottle_id: str,
    labels: Mapping[int, Facts],
    row: Mapping[str, Any],
    was_here: bool,
    said: _Said,
) -> None:
    refuse_unless_it_arrived(change.bottles[bottle_id])
    linked = list(outcome.bottle_ids)
    labels = {n: outcome.read_on(n, label) for n, label in labels.items()}
    if bottle_id not in linked or not was_here:
        _attach(change, outcome, bottle_id, labels, row, bottle_id not in linked)
    elif len(labels) == 1:
        [(number, label)] = labels.items()
        _note_as_here(change, outcome, number, label, bottle_id)
        _offer_what_it_reads(change, outcome, change.bottles[bottle_id], label, row)
    _ask_to_change(change, outcome, bottle_id, said.details)
    if (tasting := said.drunk(1)) and not _done_by_this_call(change, outcome, row, 1, labels.get(1, {})):
        _open(change, outcome, bottle_id, row, 1, tasting)


def _leave(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    record: OnRecord,
    was_here: bool,
    said: _Said,
) -> None:
    """Nothing new was said of a label, so what is on record for it stays: the answer says what that is."""
    which, answer = _numbered(number, label), said.answers.get(number)
    bottles, notes = [b["bottle_id"] for b in record.bottles], [t["note_id"] for t in record.tastings]
    if answer not in (None, *bottles, *notes) and not (answer == INSTEAD and number in said.by_label):
        raise ValueError(
            f"Label {number} is on record already, as {record.in_words() or record.taken_back()}. If something else is"
            " true of it, say with purpose, or purpose_by_label, what its wine is to them."
        )
    if not record.counts:
        change.say(
            f"Label {which} led to {record.taken_back()}, taken back as entered by mistake: nothing was added."
        )
        outcome.note(number, label, "taken_back")
        return
    for bottle_id in bottles:
        if was_here:
            _note_as_here(change, outcome, number, label, bottle_id)
            _offer_what_it_reads(
                change, outcome, change.bottles[bottle_id], outcome.read_on(number, label), row
            )
        else:  # it was read again
            _attach(change, outcome, bottle_id, {number: outcome.read_on(number, label)}, row, link=False)
        _ask_to_change(change, outcome, bottle_id, said.details)
        if said.by_label.get(number) == "drinking" and change.bottles[bottle_id]["status"] == "opened":
            _say_more_of_an_open_one(change, outcome, row, number, bottle_id, said)
    _leave_what_was_drunk(change, outcome, row, number, label, record, said)
    now = said.by_label.get(number)
    if now == "looking":
        change.say(
            f"Label {which} stays on record as {record.in_words()}. If that was a mistake, take_back_bottle or"
            " take_back_tasting takes it back."
        )
    elif now is None and said.purpose and not record.agrees(said.purpose):
        change.say(
            f"Label {which} stays on record as {record.in_words()}, whatever holds for the rest of the photo. If"
            " something else is true of it, say so in purpose_by_label."
        )


def _ask_whether_it_changed(
    change: Change, outcome: _Outcome, number: int, label: Facts, record: OnRecord, now: str | None
) -> None:
    here = [b for b in record.bottles if b["status"] in HERE and now in ("drinking", "past")]
    outcome.ask(number, label, _candidates(change, label, here), on_record=record.listed())
    change.say(f"Label {_numbered(number, label)}: {record.question(number, now)}")


def _say_what_else_it_led_to(change: Change, found: Mapping[int, OnRecord], bottle_id: str) -> None:
    """The person named the bottle, so the photo is linked to it. What else it led to stays on record, too."""
    for record in found.values():
        others = replace(record, bottles=[b for b in record.bottles if b["bottle_id"] != bottle_id])
        if others.counts:
            change.say(
                f"The photo is on record as {others.in_words()} too, and stays so. If that was a mistake,"
                " take_back_bottle or take_back_tasting takes it back."
            )


def _shows_several(row: Mapping[str, Any]) -> bool:
    """Whose taste they speak of is not known then."""
    return len(row["extracted_json"]["labels"]) > 1


def _say_more_of_an_open_one(
    change: Change, outcome: _Outcome, row: Mapping[str, Any], number: int, bottle_id: str, said: _Said
) -> None:
    """The same photo again of a bottle that is open: with a word on its taste, but never to finish it."""
    if _shows_several(row):
        return
    _open(change, outcome, bottle_id, row, number, replace(said.tasting, finished=False))
    if said.tasting.finished:
        change.say(f"To record that it is empty, use log_tasting with {bottle_id} and consumed.")


def _drunk_before(change: Change, record: OnRecord) -> list[Occasion]:
    """The times of drinking that a label led to: its tastings, and its bottles that are gone."""
    of_it = {b["bottle_id"] for b in record.bottles} | {t["note_id"] for t in record.tastings}
    wine_ids = {of["wine_id"] for of in (*record.bottles, *record.tastings)}
    return [o for wine_id in wine_ids for o in occasions.on_record(change, wine_id) if of_it & {*o.ids}]


def _said_now(row: Mapping[str, Any], number: int, said: _Said) -> drinking.Tasting | None:
    """What the same photo comes with that is said of a tasting. It is of the time it was of before, not of today."""
    now = said.by_label.get(number)
    if now not in _DRUNK or _shows_several(row) or not (said.tasting.says_something or said.tasting.again):
        return None
    return replace(said.tasting, own_bottle=now != "elsewhere")


def _is_another_time(
    change: Change, row: Mapping[str, Any], number: int, record: OnRecord, said: _Said
) -> bool:
    """Does the same photo come with words that speak of another time than the one it led to?"""
    tasting, before = _said_now(row, number, said), _drunk_before(change, record)
    answer = said.answers.get(number)
    if tasting is None or not before or answer not in (None, ANOTHER):
        return False
    return (
        answer == ANOTHER
        or not occasions.meant(change, before, tasting, photo_sha256=row["photo_sha256"]).times
    )


def _leave_what_was_drunk(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    record: OnRecord,
    said: _Said,
) -> None:
    """The same photo again of a wine that is drunk: what is on record stays, and a word on it goes there."""
    outcome.tastings += record.tastings
    if record.tastings:
        change.say(
            f"The wine on label {_numbered(number, label)} is on record as drunk from this photo already:"
            f" {record.in_words()}."
        )
    adds = False
    if tasting := _said_now(row, number, said):
        sha, answer = row["photo_sha256"], said.answers.get(number)
        found = occasions.meant(change, _drunk_before(change, record), tasting, answer, sha)
        if found.asks:
            _ask_which_time(change, outcome, row, number, label, found, tasting)
        elif found.times:
            adds = _say_it_there(change, outcome, _numbered(number, label), found, tasting, sha)
    if record.tastings and not record.bottles:
        about = {"wine_id": record.tastings[0]["wine_id"], "on_record_before": True}
        outcome.note(number, label, "drunk" if adds else "already_drunk", **about)


def _find_its_bottle(
    change: Change,
    outcome: _Outcome,
    labels: Mapping[int, Facts],
    row: Mapping[str, Any],
    was_here: bool,
    said: _Said,
) -> None:
    """The bottle a back label or a close-up is of: the one they named, or the only one it can be."""
    answer = said.answers.get(1)
    bottle_id, outcome.candidates = (
        (answer, []) if answer not in (None, ANOTHER) else _bottle_of(change, labels, row)
    )
    if bottle_id is not None:
        change.bottle(bottle_id)
        _of_one_bottle(change, outcome, bottle_id, labels, row, was_here, said)


def _wines_on(
    change: Change, row: Mapping[str, Any], outcome: _Outcome, only: int | None = None
) -> dict[int, Facts]:
    """What each label says that a wine record can hold, by its number on the photo. Or the one label that is meant."""
    found = {}
    for number, label in enumerate((row["extracted_json"] or {}).get("labels", []), 1):
        if only not in (None, number):
            continue
        if drink := label.get("not_wine"):
            name = " ".join(filter(None, (label.get("producer"), label.get("cuvee")))) or "no name"
            change.say(f"Label {number} ({name}) is {drink}, not wine: nothing was recorded for it.")
            outcome.note(number, label, "not_wine")
            continue
        found[number] = _facts_on(label, change)
    return found


def _facts_on(label: Mapping[str, Any], change: Change) -> Facts:
    """What a label says that a wine record can hold. A year no record may hold is a misreading, not a vintage."""
    facts = _within_limits(label)
    year = label.get("vintage")
    if year is not None and (facts["vintage"] is None or year > change.now.year):
        change.say(f"The label reads {year}, which cannot be the vintage; it was left out.")
        facts["vintage"] = None
    facts["is_nv"] = False if facts["vintage"] else (label.get("is_nv") or None)
    facts["grapes"], shares, said = blend.read_label(facts["grapes"] or [])
    change.messages += said
    try:
        facts = blend.apart(facts | {"grape_shares": shares})
    except ValueError as e:
        change.say(f"How much there is of each grape was left out: {e}")
    return {k: v for k, v in facts.items() if v not in (None, [])}


def _within_limits(stated: Mapping[str, Any]) -> Facts:
    """The fields of a wine record in what was stated, with each number outside the contract's limits set to null."""
    held = [p for p in contracts.load(WINES).properties if p["name"] in wines.FIELDS]
    return contracts.null_out_of_range({"logicalType": "object", "properties": held}, stated)


def _label_by_label(
    change: Change,
    outcome: _Outcome,
    role: str,
    row: Mapping[str, Any],
    labels: Mapping[int, Facts],
    settled: Mapping[int, str],
    was_here: bool,
    said: _Said,
) -> None:
    """A new bottle for each label of a wine that is not here, or the wine that was drunk; what may be here is for the
    person to say."""
    linked, seen, answers = list(outcome.bottle_ids), row["extracted_json"], said.answers
    done = {n for n, label in labels.items() if _done_by_this_call(change, outcome, row, n, label)}
    labels = {n: label for n, label in labels.items() if n not in done}
    answers = {n: answer for n, answer in answers.items() if n not in done}
    said = replace(said, answers=answers)
    if role == "front_label" and not answers and sum("producer" in label for label in labels.values()) > 1:
        change.say("Several labels were read, so nothing was recorded: send the photo as haul_group.")
        return
    if not seen["labels"]:
        change.say("No producer could be read on a label, so nothing was recorded: send a clearer photo.")
    _refuse_wrong_answers(change, answers, labels, settled, said)
    if role == "haul_group":
        said = _for_each(change, said, labels, seen, bool(was_here and answers))
    taken = {*settled.values(), *answers.values()}
    meant = {n: _meant_by(change, row, n, label, said) for n, label in labels.items()}
    maybe = {n: _may_be_of(change, row, n, label, linked, taken, said) for n, label in labels.items()}
    drunk = {
        n: _may_have_been(change, label, said.of(n), _wine_of(change, row, n, label), said.drunk(n))
        for n, label in labels.items()
    }
    disputed = _ask_who_made_it(change, outcome, row, labels, said)
    sure = _the_only_ones(change, said, labels, maybe)
    asked = {
        n: label
        for n, label in labels.items()
        if n not in {*answers, *disputed, *sure, *_told_before(said, meant)}
        and (maybe[n] or drunk[n] or _was_passed_over(n, said, was_here))
    }
    adds = {n: label for n, label in labels.items() if n not in {*asked, *disputed}}
    _ask_about_a_repeated_call(change, outcome, row, adds, said)
    if asked:
        _ask(change, outcome, row, asked, maybe, meant, drunk, said)
    _ask_which_times(change, outcome, row, adds, {n: m for n, m in meant.items() if n not in sure}, said)
    said = replace(said, details=_kept_with(row) | said.details)
    if was_here:
        _ask_again_unless_spoken_of(outcome, adds, said)
    for number in sorted(labels.keys() - {entry["label"] for entry in outcome.labels}):
        _settle(change, outcome, row, number, labels[number], answers.get(number, sure.get(number)), said)
    if nameless := outcome.nameless():
        change.say(
            f"No producer could be read on label {', '.join(_numbered(n, labels[n]) for n in nameless)}, so nothing was"
            f" recorded for it. {_SAY_WHO_MADE_IT}" + _until_answered(change, row, said.details)
        )
    if not outcome.open_labels and linked and not change.lines[EVENTS]:
        change.say("The bottles in this photo are already here, so none was added.")


def _ask_who_made_it(
    change: Change, outcome: _Outcome, row: Mapping[str, Any], labels: Mapping[int, Facts], said: _Said
) -> list[int]:
    """The labels that name another producer than the person did. Neither is taken over the other unasked."""
    disputed = {}
    for number, label in labels.items():
        stated = {"producer": said.producer_by_label.get(number, said.producer)}
        if number not in outcome.producers and wines.unlike("producer", label, stated):
            disputed[number] = f"{_numbered(number, label)}, for which {stated['producer']!r} was stated"
            outcome.ask(
                number, label, [], producer={"read": label["producer"]} | {"stated": stated["producer"]}
            )
    if disputed:
        change.say(
            f"Nothing was added for label {'; '.join(disputed.values())}. Ask who made it. If the label is right, send"
            " the photo again with that name in producer_by_label. If it was misread, look at the photo again and send"
            " what it reads with replace_reading, without a producer where none can be read."
            + _until_answered(change, row, said.details)
        )
    return list(disputed)


def _ask_again_unless_spoken_of(outcome: _Outcome, labels: Mapping[int, Facts], said: _Said) -> None:
    """What kept a label open can be gone since, such as the bottle it may have been. It is recorded when they say so,
    not because the photo came again."""
    for number in labels.keys() - {entry["label"] for entry in outcome.labels}:
        if labels[number].get("producer") and not said.spoken_of(number):
            outcome.unsaid.append(number)
            outcome.note(number, labels[number], "not_said")


def _was_passed_over(number: int, said: _Said, was_here: bool) -> bool:
    """They answer for other labels of a photo that was here, and not for this one: it is asked about, not added."""
    return was_here and bool(said.answered) and number not in said.answered and said.of(number) != "elsewhere"


def _drunk_at(change: Change, said: _Said, number: int) -> datetime:
    """When they drank the wine of a label, as far as they said: the day they named, or the evening on which they said that
    they were drinking it."""
    tasting = said.drunk(number)
    return (tasting and tasting.at(change.now)) or change.now


def _may_have_been(
    change: Change, label: Facts, purpose: str | None, wine_id: str, tasting: drinking.Tasting | None
) -> list[dict[str, Any]]:
    """Those that they drank in such a way, tastings and bottles that are gone, that a label may be of, as the back of a
    bottle is that gives the firm in full, or no year. Of a `tasting` whose day is known, what can be of that day. None
    when the wine it is of, `wine_id`, is one that they drank."""
    if not purpose or not tasting or occasions.on_record(change, wine_id):
        return []
    drunk = [Occasion(n) for n in change.notes() if n["wine_id"] and led_to(purpose, n)]
    if purpose == "past":
        drunk += [Occasion(None, b) for b in change.bottles.values() if b["status"] in LEAVES]
    may_be = (time.note or time.bottle or {} for time in drunk if time.can_be_on_the_day_of(tasting, change))
    return [dict(of) for of in may_be if may_hold(change, label, of)]


def _the_only_ones(
    change: Change, said: _Said, labels: Mapping[int, Facts], maybe: Mapping[int, list[dict[str, Any]]]
) -> dict[int, str]:
    """The bottles that nobody need be asked about, by label: a wine they are drinking, of which there is one that fits,
    was here that evening and still is, and no other label that it can be of."""
    only = {
        n: maybe[n][0]["bottle_id"]
        for n, label in labels.items()
        if n not in said.answers
        and said.of(n) == "drinking"
        and [bottle["status"] in HERE for bottle in maybe[n]] == [True]
        and _fits(change, label, maybe[n][0])
        and drinking.was_here(maybe[n][0], _drunk_at(change, said, n))
    }
    return {n: bottle_id for n, bottle_id in only.items() if [*only.values()].count(bottle_id) == 1}


def _may_be_of(
    change: Change,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    linked: list[str],
    taken: set[str],
    said: _Said,
) -> list[dict[str, Any]]:
    """The bottles a label may be of: those that fit it, those the photo was linked to without saying which label, and
    those on order, which may have come. One that they had once is none that is gone: that one is a time on record."""
    purpose = said.of(number)
    if purpose == "elsewhere":
        return []
    if purpose == "past":
        times = occasions.on_record(change, _wine_of(change, row, number, label))
        taken = taken | {time.bottle["bottle_id"] for time in times if time.bottle}
    then = min(_taken_at(row), _drunk_at(change, said, number))
    fitting = [b for b in _maybe_here(change, label, as_kept(then)) if b["bottle_id"] not in taken]
    known = {b["bottle_id"] for b in fitting} | taken
    fitting += [change.bottles[b] for b in linked if b not in known]
    return fitting + (_maybe_ordered(change, label) if purpose in ("cellar", "drinking") else [])


def _wine_of(
    change: Change, row: Mapping[str, Any], number: int, label: Facts, answer: str | None = None
) -> str:
    """The wine that a label is of, or "" when it names none: the one it was said to be of, else the one it names. A year
    that may be a price on a sticker tells no wine from another."""
    if said := _was_said_to_be(change, row, number, label, answer):
        return said
    if not label.get("producer"):
        return ""
    if _year_in_doubt(change, label):
        label = {k: v for k, v in label.items() if k not in wines.OF_THE_YEAR}
    return wines.identify(label, change.wines, change.names_before).wine_id


def _was_said_to_be(
    change: Change, row: Mapping[str, Any], number: int, label: Facts, answer: str | None = None
) -> str | None:
    """The wine they drank that a label was said to be of: with the note_id in the `answer`, whatever it names, or when
    this photo came before, unless it was read again since and names another."""
    if note := next((n for n in change.notes() if n["wine_id"] and n["note_id"] == answer), None):
        return str(note["wine_id"])
    if not row["photo_sha256"]:
        return None
    lines = lines_by_label(change.said, row, row["photo_role"] in _ONE_BOTTLE)
    of_it = [line["wine_id"] for of, line in lines if of == number and may_hold(change, label, line)]
    return next((wine_id for wine_id in reversed(of_it) if occasions.on_record(change, wine_id)), None)


def _meant_by(change: Change, row: Mapping[str, Any], number: int, label: Facts, said: _Said) -> Meant:
    """Which time on record they speak of, for a wine that was drunk. The label decides that, not what the picture looks
    like: an app that sends a photo on makes another file of it."""
    tasting, answer = said.drunk(number), said.answers.get(number)
    if tasting is None:
        return Meant()
    tasting = replace(tasting, again=tasting.again or answer == ANOTHER)
    named = answer if answer != ANOTHER else None
    times = occasions.on_record(change, _wine_of(change, row, number, label, answer))
    return occasions.meant(change, times, tasting, named, row["photo_sha256"])


def _told_before(said: _Said, meant: Mapping[int, Meant]) -> list[int]:
    """The labels of which nothing new is said, so that a bottle of the wine that is here raises no question again."""
    return [
        n
        for n, found in meant.items()
        if said.of(n) == "past" and found.known and (said.tasting.taste or said.before.get(n) == "past")
    ]


def _send_again(change: Change, row: Mapping[str, Any]) -> str:
    if row["photo_sha256"] is None:
        return "Hand the same reading in again"
    return "Send the photo and its reading again" if change.dry_run else "Send the photo or its SHA-256 again"


def _ask(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    asked: Mapping[int, Facts],
    maybe: Mapping[int, list[dict[str, Any]]],
    meant: Mapping[int, Meant],
    drunk: Mapping[int, list[dict[str, Any]]],
    said: _Said,
) -> None:
    """Which bottle is it? For the labels that may be of a bottle here, or of one that they drank."""
    for number, label in asked.items():
        times, here = meant[number].times, {b["bottle_id"] for b in maybe[number]}
        gone = [of for of in drunk[number] if "note_id" not in of and of["bottle_id"] not in here]
        tastings = [*times, *(Occasion(of) for of in drunk[number] if "note_id" in of)]
        candidates = _candidates(change, label, [*maybe[number], *gone])
        outcome.ask(number, label, candidates, **_as_tastings(change, tastings))
        if times:
            _say_that_both_are_there(change, outcome, _numbered(number, label), times[0], maybe[number])
        if drunk[number]:
            change.say(
                f"Label {_numbered(number, label)} may be of a wine that is on record as drunk:"
                f" {_drunk_in_words(change, drunk[number])}. It can be the other side of the same bottle: ask."
            )
        if _year_in_doubt(change, label):
            change.say(
                f"Label {number} reads {label['vintage']}, and the owner said that the label of this wine states no year."
                " Ask too whether that is the vintage, or something else such as a price on a sticker."
            )
    which = ", ".join(_numbered(n, label) for n, label in asked.items())
    nothing = f"Nothing was added for label {which}"
    if row["photo_sha256"] is None:
        # Nothing remembers what was settled for a photo that is not stored, so its labels are settled together.
        nothing = f"No label is recorded until label {which} is settled"
    listed = [entry for entry in outcome.open_labels if entry["label"] in asked and entry.get("tastings")]
    note_id = ", with the note_id of the tasting" if listed else ""
    change.say(
        f"{nothing}, because it may be on record already (open_labels). Is it one of those named there, or another bottle?"
        f" {_send_again(change, row)} with the same purpose{' and producer' if outcome.producers else ''}, and with"
        f" answers: the label's number with the bottle_id{note_id}, or with {ANOTHER!r}."
        + _until_answered(change, row, said.details)
    )
    if ordered := {b["bottle_id"] for n in asked for b in maybe[n] if b["status"] == "on_order"}:
        change.say(
            f"{len(ordered)} of the candidates are on order. If it is one of those, it has arrived: record that with"
            " record_arrival first, for all that came, then send the photo again and answer with one of them."
        )


def _as_tastings(change: Change, times: Iterable[Occasion]) -> dict[str, Any]:
    """For open_labels, the likeliest first."""
    shown = [
        {"name": wines.name(change.wines.get(time.wine_id, {})) or None} | time.listed() for time in times
    ]
    return {"tastings": shown} if shown else {}


def _drunk_in_words(change: Change, drunk: Iterable[Mapping[str, Any]]) -> str:
    return " and ".join(
        f"{wines.name(change.wines.get(of['wine_id'], {}))}"
        + (f" (note {of['note_id']})" if "note_id" in of else f" (bottle {of['bottle_id']}, {ended(of)})")
        for of in drunk
    )


def _say_that_both_are_there(
    change: Change, outcome: _Outcome, which: str, time: Occasion, here: Iterable[Mapping[str, Any]]
) -> None:
    """A wine they had once, of which a bottle stands in the cellar too."""
    outcome.told = True
    at_home = " and ".join(f"bottle {b['bottle_id']}, {_stands(b)}" for b in here)
    change.say(
        f"Label {which} is on record as {time.in_words()}, and there is {at_home}. Unless their words say that they opened"
        f" one just now, propose the first, and say that what is in the cellar stays as it is: with answer"
        f" {time.ids[0]!r}, what they said goes there."
    )


def _stands(bottle: Mapping[str, Any]) -> str:
    place = ", ".join(str(bottle[k]) for k in ("storage_unit", "rack_slot") if bottle[k])
    return ("open" if bottle["status"] == "opened" else "in the cellar") + (f" ({place})" if place else "")


def _ask_which_times(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    labels: Mapping[int, Facts],
    meant: Mapping[int, Meant],
    said: _Said,
) -> None:
    for number, label in labels.items():
        tasting, found = said.drunk(number), meant.get(number, Meant())
        if tasting and found.asks and number not in said.answers:
            _ask_which_time(change, outcome, row, number, label, found, tasting)


def _ask_which_time(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    found: Meant,
    tasting: drinking.Tasting,
) -> None:
    """Which of the times on record do they mean, or was it another? Said before anything is written."""
    outcome.told = True
    outcome.ask(number, label, [], **_as_tastings(change, found.times))
    change.say(
        f"Label {_numbered(number, label)}: {_which_time(found, tasting)} {_send_again(change, row)} with the same purpose"
        f" and words, and with answers: the label's number with the note_id, or with {ANOTHER!r} for another time."
    )


def _which_time(found: Meant, tasting: drinking.Tasting) -> str:
    first, *others = found.times
    if others:
        times = "; ".join(time.in_words() for time in found.times)
        return (
            f"it is on record {len(found.times)} times: {times}. Nothing was recorded. Propose the first, the"
            " latest that is known, and ask whether they mean that one, another of these, or another time."
        )
    if tasting.own_bottle and first.elsewhere:
        return (
            f"it is on record as {first.in_words()}, and now it is said {NOW['past']}. Nothing was recorded. Ask whether"
            " they mean that time, or a bottle of their own."
        )
    named = {column: name for name, column in (drinking.TASTE | drinking.SERVED).items()}
    differs = ", ".join(
        f"{named[c]} {was!r}, and now {now!r}" for c, (was, now) in first.differs(tasting).items()
    )
    if not differs:
        return (
            f"it is on record as {first.in_words()}, and nothing else was said now. Nothing was recorded. Ask whether"
            " they mean that time, or had it once more."
        )
    return (
        f"it is on record as {first.in_words()}, with {differs}. Nothing was recorded. Ask whether what they say now takes"
        " its place, or whether it was another time."
    )


def _say_it_there(
    change: Change,
    outcome: _Outcome,
    which: str,
    found: Meant,
    tasting: drinking.Tasting,
    photo_sha256: str | None,
) -> bool:
    """What is said now is said of a time on record. Did that add anything?"""
    time, outcome.told = found.times[0], True
    if found.known:
        change.say(f"Label {which} is on record already, as {time.in_words()}{_KNOWN[bool(tasting.taste)]}.")
        if tasting.again:
            change.say(
                "The same came a few minutes ago, so this is taken for one call that came twice. If they had it once"
                " more, say on which day, with occurred_at in tasting."
            )
        else:
            change.say(f"If it was another time, {_ONCE_MORE}.")
        return False
    outcome.note_ids.append(occasions.add(change, time, tasting, photo_sha256))
    change.say(
        f"Label {which} is on record as {time.in_words()}: what was said was added there, and no second tasting"
        f" was noted. If it was another time, take_back this change first, then {_ONCE_MORE}."
    )
    return True


_KNOWN = (
    ": no second tasting was noted",
    " and with these words, so nothing was added",
)  # with a word on its taste
_ONCE_MORE = f"send the same with answers: the label's number with {ANOTHER!r}"


def _until_answered(change: Change, row: Mapping[str, Any], details: Mapping[str, Any]) -> str:
    """Keep what was said about place and purchase with a photo that is new. What becomes of it, in words."""
    if not details:
        return ""
    stated = {k: as_kept(v) for k, v in details.items()}
    if change.lines[PHOTOS] and not change.dry_run:
        change.lines[PHOTOS][0]["bottle_details"] = stated
    elif not stated.items() <= (row.get("bottle_details") or {}).items():
        return " Say the place, price, shop and date again with them: they are not kept until then."
    return " The place, price, shop and date given are kept for a bottle that is added then."


def _kept_with(row: Mapping[str, Any]) -> dict[str, Any]:
    """What was said about place and purchase when the photo came, for the labels that were asked about."""
    kept = {k: v for k, v in (row.get("bottle_details") or {}).items() if v is not None}
    if "purchase_date" in kept:
        kept["purchase_date"] = date.fromisoformat(kept["purchase_date"])
    return kept


def _id_of_this_call(row: Mapping[str, Any], number: int) -> str | None:
    """The bottle_id that this call gives to a label, for a reading without a photo: the same call, the same id."""
    return str(uuid.uuid5(_CALL_IDS, f"{row['call']}/{number}")) if "call" in row else None


def _ids_of_this_call(change: Change, row: Mapping[str, Any], number: int) -> list[str]:
    """The ids that it gives to what was drunk. Those on record come first, and the last is free: another evening the same
    label can come with the same words."""
    found: list[str] = []
    first = _id_of_this_call(row, number)
    while first and (not found or found[-1] in change.events or found[-1] in change.noted):
        found.append(str(uuid.uuid5(uuid.UUID(first), str(len(found)))) if found else first)
    return found


def _done_by_this_call(
    change: Change, outcome: _Outcome, row: Mapping[str, Any], number: int, label: Facts
) -> bool:
    """Did the same call come minutes ago, and record what was drunk? With no photo, only that tells it from a second
    time."""
    same = "".join(_ids_of_this_call(change, row, number)[-2:-1])
    line = {n["note_id"]: n for n in change.notes()}.get(same) or change.events.get(same)
    if line and not occasions.just_written(line, change.now):
        return False
    bottle = change.bottles.get(line["bottle_id"] or "") if line else None
    if line is None or not (bottle or line["wine_id"]):
        return False
    wine_id = bottle["wine_id"] if bottle else line["wine_id"]
    about = {"wine_id": wine_id, "on_record_before": True, "bottle_id": bottle and bottle["bottle_id"]}
    outcome.note(number, label, _as_it_stands(bottle) if bottle else "already_drunk", **about)
    other = "another bottle, send the same with answers: the label's number with its bottle_id"
    change.say(
        f"Label {_numbered(number, label)} was recorded by the same call before, as"
        f" {'bottle ' + bottle['bottle_id'] if bottle else 'note ' + same}: nothing was added. If it was"
        f" {other if bottle else f'another time, {_ONCE_MORE}'}."
    )
    return True


def _ask_about_a_repeated_call(
    change: Change, outcome: _Outcome, row: Mapping[str, Any], labels: Mapping[int, Facts], said: _Said
) -> None:
    """A label whose bottle the same call added before, or whose entry was taken back. With no photo, only that tells a
    call that came twice from one more bottle."""
    undone = change.mistakes() | {note["note_id"] for note in change.notes(taken_back=True)}
    for number, label in labels.items():
        same = "".join(_ids_of_this_call(change, row, number)[-2:][:1])
        bottle, which = change.bottles.get(same), _numbered(number, label)
        if same in undone:
            outcome.ask(number, label, [])
            change.say(
                f"Label {which} was recorded by the same call before, and taken back as entered by mistake ({same}),"
                f" so nothing was added. If there is one after all, send the same with answers {{{number}: {ANOTHER!r}}}."
            )
        elif bottle and said.of(number) == "cellar":
            here = bottle["status"] in HERE
            outcome.ask(number, label, _candidates(change, label, [bottle] if here else []))
            change.say(
                f"Label {which} was recorded by the same call before, as {same}"
                + ("" if here else f", which is gone ({ended(bottle)})")
                + ", so nothing was added. If it is one more bottle of this wine, send its photo or use add_bottle."
            )


def _settle(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    answer: str | None,
    said: _Said,
) -> None:
    """The bottle one label is of: the one it was said to be, or a new one. A wine that was drunk adds none."""
    if outcome.open_labels and row["photo_sha256"] is None:
        outcome.note(number, label, "waits")
        return
    tasting = said.drunk(number)
    if tasting and _is_of_a_time(change, row, number, label, answer):
        _drunk(change, outcome, row, number, label, said, tasting)
        return
    if answer not in (None, ANOTHER):
        if producer := outcome.producers.get(number):
            _record_who_made_it(change, str(answer), producer)
        _attach(change, outcome, str(answer), {number: outcome.read_on(number, label)}, row, link=True)
        if tasting:
            _open(change, outcome, str(answer), row, number, tasting)
        else:
            _ask_to_change(change, outcome, str(answer), said.details)
        return
    if not label.get("producer"):
        if answer:
            raise ValueError(
                f"No producer could be read on label {_numbered(number, label)}. {_SAY_WHO_MADE_IT}"
            )
        outcome.note(number, label, "no_producer")
        return
    label = _without_a_year_in_doubt(change, number, label)
    if tasting:
        _drunk(change, outcome, row, number, label, said, tasting)
        return
    _add_what_it_shows(change, outcome, row, number, label, said)


def _is_of_a_time(
    change: Change, row: Mapping[str, Any], number: int, label: Facts, answer: str | None
) -> bool:
    """Was the label said to be of a wine they drank, now or when this photo came before?"""
    if answer in (None, ANOTHER):
        return _was_said_to_be(change, row, number, label) is not None
    return _is_a_tasting(change, answer)


def _add_what_it_shows(
    change: Change, outcome: _Outcome, row: Mapping[str, Any], number: int, label: Facts, said: _Said
) -> None:
    """A bottle that is not here yet."""
    details = _without_a_date_too_early(change, said.details, label.get("vintage"))
    bottle_id = _id_of_this_call(row, number)
    ids = None
    if bottle_id and not any(e["bottle_id"] == bottle_id for e in change.events.values()):
        ids = str(uuid.uuid4()), bottle_id, str(uuid.uuid4())
    read, producer = outcome.read_on(number, label), outcome.producers.get(number)
    bottle_id, identity = _acquire(change, read, "extraction", details, _photo_of(row, number), ids, producer)
    outcome.wines.append(identity)
    outcome.bottle_ids.append(bottle_id)
    new = {"wine_id": identity.wine_id, "on_record_before": identity.known}
    outcome.note(number, label, "new_bottle", bottle_id=bottle_id, **new)
    _from_barcode(change, identity.wine_id, label)
    if wines.lacks_a_year(change.wines[identity.wine_id]):
        change.say(
            f"No vintage could be read for the new bottle {bottle_id} ({wines.name(label)}). While it is in your hand,"
            " photograph its neck label or its back label and send that with its bottle_id, or say that the wine is"
            " non-vintage, or that its label states no year."
        )


def _record_who_made_it(change: Change, bottle_id: str, producer: str) -> None:
    """Who made the wine of a bottle that is here, in their own words: as with update_bottle."""
    bottle = change.bottles[bottle_id]
    if _producer_is_known(change, bottle["wine_id"], producer):
        return
    wine_id = _correct_wine(change, bottle, {"producer": producer})
    if wine_id != bottle["wine_id"]:
        change.event(bottle_id, "corrected", wine_id=wine_id)
        change.replay()


def _year_in_doubt(change: Change, label: Facts) -> bool:
    """Is a number read as the vintage of a wine whose label, as the owner said, states no year? It can be a price on a
    sticker."""
    if not label.get("vintage") or wines.identify(label, change.wines, change.names_before).known:
        return False
    without = {k: v for k, v in label.items() if k not in wines.OF_THE_YEAR}
    alike = wines.identify(without, change.wines, change.names_before)
    return bool(change.wines.get(alike.wine_id, {}).get("no_year_on_label"))


def _without_a_year_in_doubt(change: Change, number: int, label: Facts) -> Facts:
    if not _year_in_doubt(change, label):
        return label
    change.say(
        f"Label {number} reads {label['vintage']}, and the owner said that the label of this wine states no year, so it was"
        " left out. Ask whether that is the vintage, or something else such as a price on a sticker. Only if it is,"
        " record it: with update_bottle, or for a wine that adds no bottle by noting it again with its vintage."
    )
    return {k: v for k, v in label.items() if k not in wines.OF_THE_YEAR}


def _open(
    change: Change,
    outcome: _Outcome,
    bottle_id: str,
    row: Mapping[str, Any],
    number: int,
    tasting: drinking.Tasting,
) -> None:
    """A bottle of the cellar is being drunk: opened, or consumed when they said that it is empty."""
    bottle, sha = change.bottles[bottle_id], row["photo_sha256"]
    status = _status_of(change, bottle, tasting)
    noted = any(sha and n["photo_sha256"] == sha and n["bottle_id"] == bottle_id for n in change.notes())
    found = occasions.meant(change, occasions.on_record(change, bottle["wine_id"]), tasting, bottle_id, sha)
    result = status
    if tasting.finished and tasting.says_something and found.times:
        which = _numbered(number, change.wines[bottle["wine_id"]])
        adds = _say_it_there(change, outcome, which, found, tasting, sha)
        result = status if adds else _as_it_stands(bottle)
    elif bottle["status"] == status and (noted or not drinking.says_more(change, bottle, status, tasting)):
        change.say(f"The bottle {bottle_id} was {status} already.")
        result = _as_it_stands(bottle)
    else:
        # Its event links the photo to the bottle; a note only for the photo would say nothing.
        of, call = sha if tasting.taste else None, _ids_of_this_call(change, row, number)[-1:]
        _, note_id = drinking.of_a_bottle(change, bottle, status, tasting, of, *call)
        outcome.note_ids += filter(None, [note_id])
    outcome.came_to(bottle_id, result)


def _status_of(change: Change, bottle: Mapping[str, Any], tasting: drinking.Tasting) -> str:
    """Of a bottle they drink from. One that they were drinking from on an evening before today can have left since, and
    then stays as it is."""
    if tasting.finished:
        return "consumed"
    evening = tasting.at(change.now)
    has_left = bottle["status"] in LEAVES and evening and drinking.was_here(bottle, evening)
    return str(bottle["status"]) if has_left else "opened"


def _as_it_stands(bottle: Mapping[str, Any]) -> str:
    return "already_gone" if bottle["status"] in LEAVES else "bottle_here"


def _note_as_here(change: Change, outcome: _Outcome, number: int, label: Facts, bottle_id: str) -> None:
    bottle = change.bottles[bottle_id]
    about = {"wine_id": bottle["wine_id"], "on_record_before": True, "bottle_id": bottle_id}
    outcome.note(number, label, _as_it_stands(bottle), **about)


def _drunk(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    said: _Said,
    tasting: drinking.Tasting,
) -> None:
    """A wine that was drunk and is no bottle of the cellar: its record and the tasting, or what is said now of the one
    on record."""
    of, answer = _photo_of(row, number), said.answers.get(number)
    if wine_id := _was_said_to_be(change, row, number, label, answer):
        identity = _say_of_its_wine(change, outcome, row, number, label, wine_id, answer)
    else:
        # Also of a wine that is known: the back of a bottle says more than its front.
        read, producer = outcome.read_on(number, label), outcome.producers.get(number)
        identity = _state(change, read, "extraction", str(uuid.uuid4()), of, producer)
    _keep_which_wine(change, identity.wine_id, row, number)
    _from_barcode(change, identity.wine_id, label)
    found, adds = _meant_by(change, row, number, label, said), True
    if found.times:
        adds = _say_it_there(change, outcome, _numbered(number, label), found, tasting, row["photo_sha256"])
    else:
        tasting = replace(tasting, again=tasting.again or answer == ANOTHER)
        call = _ids_of_this_call(change, row, number)[-1:]
        note_id = drinking.of_a_wine(change, identity.wine_id, tasting, of, *call)
        outcome.note_ids.append(note_id)
        _say_when_nobody_said(change, row, tasting, note_id)
    outcome.wines.append(identity)
    result = "drunk" if adds else "already_drunk"
    outcome.note(number, label, result, wine_id=identity.wine_id, on_record_before=identity.known)


def _say_of_its_wine(
    change: Change,
    outcome: _Outcome,
    row: Mapping[str, Any],
    number: int,
    label: Facts,
    wine_id: str,
    answer: str | None,
) -> Identity:
    """What a label says goes to the wine that it was said to be of. A year that the wine did not have makes it another
    one on record, and the tasting goes along."""
    wine = change.wines.get(wine_id, {})
    problem = wines.contradiction(label, wine)
    if problem and not may_hold(change, label, {"wine_id": wine_id}):
        raise ValueError(f"Label {_numbered(number, label)} is not of the wine of note {answer}: {problem}.")
    if problem:
        change.say(f"Nothing about the wine was taken from the photo: {problem}.")
    new = {} if problem else _new_in(change, outcome.read_on(number, label), wine_id)
    identity = _reidentify(change, {"wine_id": wine_id}, new, "extraction", _photo_of(row, number))
    note = next((n for n in change.notes() if n["note_id"] == answer), None)
    if note and identity.wine_id != wine_id:
        change.again(NOTES, note, wine_id=identity.wine_id)
    return identity


def _say_when_nobody_said(
    change: Change, row: Mapping[str, Any], tasting: drinking.Tasting, note_id: str
) -> None:
    """A past wine has no day unless one was given. Of one drunk elsewhere they may know it, or its photo may tell."""
    if tasting.occurred_at or tasting.own_bottle or change.dry_run:
        return
    day = settings.day_of(_taken_at(row))
    photo = (
        f" The photo was taken on {day}: was it that day?" if row.get("captured_at_source") == "exif" else ""
    )
    change.say(
        f"Nobody said when it was drunk, so no day is on record.{photo} add_to_tasting adds it, to {note_id}."
    )


def _photo_of(row: Mapping[str, Any], number: int | None) -> dict[str, Any]:
    """Which photo a line comes from, and which of its labels. Nothing when the photo is not stored."""
    sha = row["photo_sha256"]
    return {"photo_sha256": sha, "photo_label": number} if sha else {}


def _is_a_tasting(change: Change, answer: str | None) -> bool:
    return any(note["note_id"] == answer for note in change.notes())


def _refuse_wrong_answers(
    change: Change,
    answers: Mapping[int, str],
    labels: Mapping[int, Facts],
    settled: Mapping[int, str],
    said: _Said,
) -> None:
    for number, answer in answers.items():
        if number not in labels:
            known = ", ".join(map(str, sorted(labels))) or "none"
            raise ValueError(f"There is no wine on label {number}. Labels to answer for: {known}.")
        _refuse_a_wrong_answer(change, number, labels[number], answer, said)
    named = [*settled.values(), *(a for a in answers.values() if a in change.bottles)]
    if twice := {b for b in named if named.count(b) > 1}:
        raise ValueError(f"Two labels of this photo cannot both be bottle {', '.join(twice)}.")


def _refuse_a_wrong_answer(change: Change, number: int, label: Facts, answer: str, said: _Said) -> None:
    if answer == ANOTHER:
        return
    if _is_a_tasting(change, answer):
        if said.of(number) not in _DRUNK:
            raise ValueError(
                f"Label {number} is said to be no wine that was drunk, so it is not of note {answer}."
            )
        if not _meant_by(change, {"photo_sha256": None}, number, label, said).times:
            raise ValueError(f"Label {number} is not of the wine of note {answer}.")
        return
    if said.of(number) == "elsewhere":
        raise ValueError(_NO_BOTTLE_OF_THEIRS.format(number=number))
    refuse_unless_it_arrived(change.bottle(answer))


def _for_each(
    change: Change, said: _Said, labels: Mapping[int, Facts], seen: Mapping[str, Any], answered: bool
) -> _Said:
    """What was said, less what cannot hold for each of the several bottles in a group photo."""
    kept = [n for n in range(1, len(seen["labels"]) + 1) if said.of(n) == "cellar"]
    shown = (len(said.answers), 0) if answered else (len(kept), seen["unread_bottles"])
    details = _shared_details(change, said.details, *shown)
    tasting = said.tasting
    if (tasting.taste or "menu_price_usd" in tasting.served) and len(
        [n for n in labels if said.of(n) in _DRUNK]
    ) > 1:
        change.say(_SEVERAL_WERE_DRUNK)
        tasting = tasting.as_one_of_several()
    return replace(said, details=details, tasting=tasting)


def _shared_details(change: Change, details: dict[str, Any], labels: int, unread: int) -> dict[str, Any]:
    """What holds for every bottle of a group photo: not a price or a slot, unless it shows one bottle."""
    if unread:
        change.say(f"Bottles whose label could not be read: {unread}. Send a photo of each.")
    if labels + unread <= 1:
        return details
    for column in (column for column in _PER_BOTTLE if column in details):
        name = _SHORT.get(column, column)
        change.say(f"{name} was not recorded, since it is for several bottles: set it per bottle.")
    return {k: v for k, v in details.items() if k not in _PER_BOTTLE}


def _without_a_date_too_early(
    change: Change, details: Mapping[str, Any], vintage: int | None
) -> dict[str, Any]:
    """Without a purchase date before the vintage: one of the two is wrong, and the label can be looked at again."""
    if not bought_before_the_vintage(vintage, details.get("purchase_date")):
        return dict(details)
    change.say(
        f"The purchase date {details['purchase_date']} is before the vintage {vintage}: it was left out."
    )
    return {k: v for k, v in details.items() if k != "purchase_date"}


def _attach(
    change: Change,
    outcome: _Outcome,
    bottle_id: str,
    labels: Mapping[int, Facts],
    row: Mapping[str, Any],
    link: bool,
) -> None:
    """Link a photo to a bottle and take from its label what the wine's record does not say yet."""
    bottle = change.bottles[bottle_id]
    wine_id, wine, known = bottle["wine_id"], change.wines.get(bottle["wine_id"], {}), True
    if len(labels) > 1:
        change.say("Several labels were read, so nothing about the wine was taken from the photo.")
    [(number, label)] = labels.items() if len(labels) == 1 else [(None, {})]
    _offer_what_it_reads(change, outcome, bottle, label, row)
    problem = _speaks_against(label, wine, bottle)
    if problem:
        change.say(
            f"Nothing about the wine was taken from the photo: {problem}. If the bottle's record is wrong, correct"
            " it with update_bottle."
        )
    elif label:
        new = _new_in(change, label, wine_id)
        identity = _reidentify(change, bottle, new, "extraction", _photo_of(row, number))
        wine_id, wine, known = identity.wine_id, change.wines[identity.wine_id], identity.known
        outcome.wines += [identity] if wine_id not in {w.wine_id for w in outcome.wines} else []
        _from_barcode(change, wine_id, label)
    read = row["extracted_json"] is not None and row["photo_role"] != "pour_color"
    if read and not problem and len(labels) < 2 and wines.lacks_a_year(wine):
        change.say(
            f"No vintage can be read on this photo either, and the bottle {bottle_id} has none on record. Photograph"
            " the neck label, the back label, the capsule or the cork, or say that the wine is non-vintage, or that its label states"
            " no year."
        )
    corrected = {"wine_id": wine_id} if wine_id != bottle["wine_id"] else {}
    of = _photo_of(row, number)
    if corrected or (link and of):
        change.event(bottle_id, "corrected", **of, **corrected)
    outcome.bottle_ids.append(bottle_id)
    if number:
        about = {"wine_id": wine_id, "on_record_before": known, "bottle_id": bottle_id}
        outcome.note(number, label, "bottle_here", **about)


def _offer_what_it_reads(
    change: Change, outcome: _Outcome, bottle: Mapping[str, Any], label: Facts, row: Mapping[str, Any]
) -> None:
    """Where the photo reads otherwise than an earlier one. Which of the two is right is for the person to say.
    What the owner stated counts more than any photo, and a label of another vintage is of another bottle."""
    wine_id, sha = bottle["wine_id"], row["photo_sha256"]
    wine, before = change.wines.get(wine_id, {}), change.names_before.get(wine_id, [])
    if _of_another_year(label, wine):
        return
    fields = {
        f: {"now": wine[f], "new": label[f]}
        for f in label
        if f not in _OWNERS_ONLY
        and wines.unlike(f, label, wine)
        and change.said_by(wine_id, f) not in _THE_OWNER
        and label[f] not in [names.get(f) for names in before]
    }
    year = {}
    if wine.get("no_year_on_label") and label.get("vintage"):
        year = {"vintage": {"now": None, "new": label["vintage"]}}
        change.say(
            f"The photo reads {label['vintage']}, and the owner said that the label states no year. Ask whether that is"
            " the vintage, or something else such as a price on a sticker. Only if it is, record it with update_bottle."
        )
    if (fields or year) and sha:
        about = {"bottle_id": bottle["bottle_id"], "photo_sha256": sha}
        outcome.differs.append(about | {"fields": fields | year})
    if fields and sha:
        said = ", ".join(f"{f} {wines.worded(f, v['new'])}" for f, v in fields.items())
        change.say(
            f"The photo reads {said}, otherwise than an earlier one (read_otherwise). Ask which is right. If this one"
            " is, record it with correct_from_photo."
        )


def _of_another_year(label: Facts, wine: Facts) -> bool:
    return len({wines.when(label), wines.when(wine)} - {"undated"}) == 2


def _ask_to_change(change: Change, outcome: _Outcome, bottle_id: str, details: Mapping[str, Any]) -> None:
    """What was said with a photo holds for the bottles it adds. For one that is here it may not, so it is asked."""
    bottle = change.bottles[bottle_id]
    has_no = PLACE if bottle["status"] in LEAVES else ()
    new = {k: as_kept(v) for k, v in details.items() if k not in has_no and as_kept(v) != bottle[k]}
    if new:
        fields = {_SHORT.get(k, k): {"now": bottle[k], "new": v} for k, v in new.items()}
        outcome.changes.append({"bottle_id": bottle_id, "fields": fields})


def _say_what_to_confirm(change: Change, outcome: _Outcome) -> None:
    said = [
        f"{entry['bottle_id']}: "
        + ", ".join(
            f"{name} {v['new']}" + (f" (on record: {v['now']})" if v["now"] is not None else "")
            for name, v in entry["fields"].items()
        )
        for entry in outcome.changes
    ]
    if said:
        change.say(
            "What was said with the photo is not recorded for a bottle that was here before (changes_to_confirm)."
            f" Ask whether it holds for it too, and record it with update_bottle. {'; '.join(said)}."
        )


def _speaks_against(label: Facts, wine: Facts, bottle: Mapping[str, Any]) -> str | None:
    if bought_before_the_vintage(label.get("vintage"), _bought(bottle)):
        return f"the label reads {label['vintage']}, and the bottle was bought on {bottle['purchase_date']}"
    return wines.contradiction(label, wine)


def _bought(bottle: Mapping[str, Any]) -> date | None:
    """The day a bottle was bought, when that tells something of its vintage. What was ordered can come as a later one."""
    known = bottle["purchase_date"] and not bottle["order_id"]
    return date.fromisoformat(bottle["purchase_date"]) if known else None


def _bottle_of(
    change: Change, labels: Mapping[int, Facts], row: Mapping[str, Any]
) -> tuple[str | None, list[dict[str, Any]]]:
    """The one bottle in the cellar whose producer and vintage the photo states, else the bottles it may be of."""
    [label] = labels.values() if len(labels) == 1 else [{}]
    fitting = [b for b in change.bottles.values() if b["status"] in HERE and _fits(change, label, b)]
    if len(fitting) == 1:
        change.say("Linked to the only bottle in the cellar with this producer and vintage.")
        return fitting[0]["bottle_id"], []
    if not label.get("producer"):
        change.say(
            "No producer could be read, so say which bottle this is: send the photo again with its bottle_id."
        )
        return None, []
    fitting = fitting or _maybe_here(change, label)
    said = f"{len(fitting)} in the cellar could be the one. Send it again with bottle_id to link it"
    if not fitting:
        said = "none in the cellar fits it"
        if row["photo_sha256"]:
            said += ". If its front label comes later and fits, the two are put together"
    change.say(f"The photo belongs to no bottle yet: {said}.")
    return None, _candidates(change, label, fitting)


def _pick_up_loose_photos(change: Change, row: Mapping[str, Any], outcome: _Outcome) -> None:
    """A back label or a close-up may have come first and found no bottle. Now that this photo led to one, it is looked
    at again."""
    before = {e["bottle_id"] for e in _linked(change, row["photo_sha256"])}
    new = [b for b in outcome.bottle_ids if b not in before]
    if not new:
        return
    change.replay()
    for sha, loose in wines.latest(change.lake, PHOTOS).items():
        # Only one that they said is of a bottle to keep, and that led to nothing yet.
        if loose["photo_role"] not in _OF_A_BOTTLE_HERE or sha == row["photo_sha256"]:
            continue
        if on_record(change, loose, of_one_bottle=True).get(1) == OnRecord(said="cellar"):
            _pick_up(change, loose, new, outcome)


def _pick_up(change: Change, loose: Mapping[str, Any], new: list[str], outcome: _Outcome) -> None:
    said, other = list(change.messages), _Outcome([])
    labels = _wines_on(change, loose, other)
    change.messages[:] = said  # what there was to say about its reading was said when it came
    [label] = labels.values() if len(labels) == 1 else [{}]
    which = f"A {_OF_A_BOTTLE_HERE[loose['photo_role']]} photographed on {settings.day_of(_taken_at(loose))}"
    fitting = [b for b in change.bottles.values() if b["status"] in HERE and _fits(change, label, b)]
    if len(fitting) == 1 and fitting[0]["bottle_id"] in new:
        [bottle] = fitting
        change.say(f"{which} had no bottle yet: it was linked to {bottle['bottle_id']}.")
        _attach(change, other, bottle["bottle_id"], labels, loose, link=True)
        outcome.wines += [i for i in other.wines if i.wine_id not in {w.wine_id for w in outcome.wines}]
    elif label.get("producer"):
        maybe = [b["bottle_id"] for b in _maybe_here(change, label) if b["bottle_id"] in new]
        if maybe:
            change.say(
                f"{which} has no bottle yet and may be of {' or '.join(maybe)}: send it again with bottle_id to link it."
            )


def _fits(change: Change, label: Facts, bottle: Mapping[str, Any]) -> bool:
    return wines.fits(label, change.wines.get(bottle["wine_id"], {}))


def _candidates(change: Change, label: Facts, maybe: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The bottles a label may be of, the likeliest first, each with what tells it from the others: its wine in full,
    and where it stands."""

    def order(bottle: Mapping[str, Any]) -> tuple[Any, ...]:
        wine = change.wines.get(bottle["wine_id"], {})
        place = (bottle[k] or "" for k in ("storage_unit", "rack_slot"))
        return *wines.unmatched(label, wine), wines.when(wine), *place

    return [
        {k: bottle[k] for k in ("bottle_id", "wine_id", "status", "storage_unit", "rack_slot")}
        | {"name": wines.name(change.wines.get(bottle["wine_id"], {})) or None}
        | {f: change.wines.get(bottle["wine_id"], {}).get(f) for f in _TELLS_APART}
        for bottle in sorted(maybe, key=order)
    ]


def _numbered(number: int, label: Facts) -> str:
    return f"{number} ({wines.name(label) or 'no name on it'})"


def _from_barcode(change: Change, wine_id: str, label: Facts) -> None:
    """What Open Food Facts says about the barcode, once per wine. Without it the bottle is recorded all the same."""
    code = label.get("barcode")
    looked_up = (
        line["barcode"]
        for line in change.said
        if line["source"] == "openfoodfacts" and line["wine_id"] == wine_id
    )
    if not code or code in looked_up:
        return
    if change.dry_run:
        change.say(
            f"The barcode {code} will be looked up at Open Food Facts, which gets the number and nothing else."
        )
        return
    try:
        found = openfoodfacts.lookup(code)
    except openfoodfacts.OpenFoodFactsError as e:
        change.say(f"The barcode was not looked up: {e}.")
        return
    if not found:
        change.say(f"Open Food Facts knows no wine with the barcode {code}.")
        return
    change.state(wine_id, "openfoodfacts", **_within_limits(found) | {"barcode": code})


def _shown(identity: Identity) -> dict[str, Any]:
    return {"wine_id": identity.wine_id, "on_record_before": identity.known, "why": identity.why}


# --- by hand --------------------------------------------------------------------------------------------------------


def add_bottle(
    lake: Lake,
    *,
    quantity: int = 1,
    was_read: bool = False,
    unless_within: timedelta | None = None,
    check: bool = False,
    **fields: Any,
) -> dict[str, Any]:
    """Add bottles of one wine from what the owner states: fields of raw_wine_records, place, price, merchant, date, note.

    `was_read` says that the wine's name and details were read on a label or a photo of one. They are then recorded as
    that, and never go before what the owner said. What each bottle has holds for all of them.

    `unless_within`: a bottle that was added with the same words that short a time ago is taken for this very call, which
    came twice. Nothing is added then, and `already_recorded` names it. `check` writes nothing.
    """
    if quantity < 1:
        raise ValueError("Say how many bottles, at least one.")
    facts, details = split(fields)
    if not facts.get("producer"):
        raise ValueError("A bottle needs at least a producer.")
    with changing(lake, dry_run=check) as change:
        if unless_within and (before := _added_since(change, facts, details, change.now - unless_within)):
            return {"already_recorded": before}
        _say_what_is_here(change, facts)
        bottle_id, identity = _acquire(change, facts, "extraction" if was_read else "owner", details)
        more = [str(uuid.uuid4()) for _ in range(quantity - 1)]
        for another in more:
            _arrive(change, another, str(uuid.uuid4()), identity.wine_id, details, {})
        change.write()
    return {
        "bottle_id": bottle_id,
        "bottle_ids": [bottle_id, *more],
        "wines": [_shown(identity)],
        "fills_in": _stated(change).get(identity.wine_id, {}),
        "messages": change.messages,
    }


def _added_since(change: Change, facts: Facts, details: Mapping[str, Any], since: datetime) -> str | None:
    """A bottle that is here, of this wine and with the same place, price, shop and day, added since then. One that came
    with an order is none: nobody added it, and it can be there beside a new one."""
    wine_id = wines.identify(facts, change.wines).wine_id
    said = {k: as_kept(v) for k, v in details.items() if k != "note"} | {"wine_id": wine_id}
    for event in change.events.values():
        added = event["event_type"] == "acquired" and event["order_id"] is None
        if added and event["recorded_at"] >= as_kept(since):
            bottle = change.bottles.get(event["bottle_id"])  # none when it was taken back since
            if bottle and all(as_kept(bottle.get(k)) == v for k, v in said.items()):
                return str(event["bottle_id"])
    return None


def update_bottle(lake: Lake, bottle_id: str, *, check: bool = False, **fields: Any) -> dict[str, Any]:
    """Record where a bottle is, what it cost, or a detail that was wrong or missing. Only what is given changes.

    Another vintage is another wine: the bottle moves to it, and the wine it was taken for stays as it was. A name is
    corrected on the wine itself, for all its bottles, unless the corrected names are those of a wine on record. For a
    bottle that is another wine than the rest, use move_to_wine. `check` only says what it would touch.
    """
    facts, details = split(fields)
    if not facts and not details:
        raise ValueError("Say what to change.")
    with changing(lake) as change:
        bottle = change.bottle(bottle_id)
        _refuse_to_place_a_gone_bottle(bottle, details)
        wine_id = _correct_wine(change, bottle, facts) if facts else bottle["wine_id"]
        vintage = change.wines.get(wine_id, {}).get("vintage")
        refuse_bought_before_the_vintage(vintage, details.get("purchase_date") or _bought(bottle))

        note = {"note": details.pop("note")} if "note" in details else {}
        place = {k: v for k, v in details.items() if k in PLACE}
        corrected = {k: v for k, v in details.items() if k not in PLACE}
        if wine_id != bottle["wine_id"]:
            corrected["wine_id"] = wine_id
        if place:
            change.event(bottle_id, "moved", **place, **({} if corrected else note))
        if corrected or (note and not place):
            change.event(bottle_id, "corrected", **corrected, **note)
        change.check() if check else change.write()
    return _updated(change, bottle, wine_id)


def state_no_year(lake: Lake, bottle_ids: Iterable[str]) -> dict[str, Any]:
    """Record the owner's word that the labels of these bottles state no year. It holds for their wines, so nobody is
    asked for it again, until they state one with update_bottle. A year that was read there counts no longer."""
    with changing(lake) as change:
        bottles = [change.bottle(bottle_id) for bottle_id in dict.fromkeys(bottle_ids)]
        if not bottles:
            raise ValueError("Say of which bottles the labels state no year.")
        now = {}
        for bottle in bottles:
            wine_id = bottle["wine_id"]
            if not change.wines.get(wine_id, {}).get("no_year_on_label"):
                wine_id = _reidentify(change, bottle, {"no_year_on_label": True}, "owner").wine_id
            if wine_id != bottle["wine_id"]:
                change.event(bottle["bottle_id"], "corrected", wine_id=wine_id)
                change.say(f"The bottle {bottle['bottle_id']} is now recorded as {wine_id}.")
            now[bottle["bottle_id"]] = wine_id
        others = [
            b for b in change.bottles.values() if b["wine_id"] in now.values() and b["bottle_id"] not in now
        ]
        if more := _more(others, "bottles of the same wines"):
            change.say(f"This holds for {more} too.")
        left = {b["wine_id"] for b in bottles} - {*now.values()}
        keep = [
            b["bottle_id"]
            for b in change.bottles.values()
            if b["wine_id"] in left and b["bottle_id"] not in now and b["status"] not in NEVER_HERE
        ]
        if keep:
            change.say(
                f"{len(keep)} more bottles of the wine they were taken for keep the year that was read on them:"
                f" {', '.join(keep)}. Ask whether their labels state none either, and name them too if so."
            )
        change.write()
    return {"bottles": now, "messages": change.messages}


def correct_from_photo(
    lake: Lake, bottle_id: str, photo_sha256: str, fields: Iterable[str]
) -> dict[str, Any]:
    """Record what one photo of a bottle reads in place of what an earlier one read, such as the name in full, after
    the person said that it is right. It stays the word of a photo, so what the owner states still counts more."""
    fields = list(fields)
    with changing(lake) as change:
        bottle = change.bottle(bottle_id)
        label = _label_of(change, bottle_id, photo_sha256)
        wine = change.wines.get(bottle["wine_id"], {})
        if _of_another_year(label, wine):
            raise ValueError(
                f"The photo reads {wines.when(label)}, and the bottle is recorded as {wines.when(wine)}: that is another"
                " wine. If the bottle's year is wrong, correct it with update_bottle first."
            )
        if not fields or (unread := [f for f in fields if f not in label or f in _OWNERS_ONLY]):
            raise ValueError(
                f"The photo cannot correct {', '.join(str(f)[:40] for f in unread) if fields else 'nothing'}. It reads"
                f" {', '.join(f for f in label if f not in _OWNERS_ONLY) or 'no name'}."
            )
        if owners := [f for f in fields if change.said_by(bottle["wine_id"], f) in _THE_OWNER]:
            raise ValueError(
                f"{', '.join(owners)}: the owner stated this, which counts more than a photo. If the photo is right,"
                " they correct it with update_bottle."
            )
        wine_id = _correct_wine(
            change, bottle, {f: label[f] for f in fields}, "extraction", {"photo_sha256": photo_sha256}
        )
        if wine_id != bottle["wine_id"]:
            change.event(bottle_id, "corrected", wine_id=wine_id)
        change.write()
    return _updated(change, bottle, wine_id)


def _label_of(change: Change, bottle_id: str, photo_sha256: str) -> Facts:
    """What a photo reads on the label of this bottle."""
    numbers = [e["photo_label"] for e in _linked(change, photo_sha256) if e["bottle_id"] == bottle_id]
    if not numbers:
        raise ValueError(
            f"This photo is not linked to the bottle {bottle_id}: send it with its bottle_id first."
        )
    said = list(change.messages)
    labels = _wines_on(change, wines.latest(change.lake, PHOTOS)[photo_sha256], _Outcome([]))
    change.messages[:] = said  # what there was to say about its reading was said when it came
    number = next((n for n in reversed(numbers) if n), None) or (min(labels) if len(labels) == 1 else None)
    return labels.get(number or 0, {})


def move_to_wine(lake: Lake, bottle_id: str, wine_id: str | None = None, **fields: Any) -> dict[str, Any]:
    """Record one bottle as another wine, and leave the wine it was taken for, with its other bottles, as it is.

    Give the `wine_id` of a wine on record, or in `fields` what sets this bottle's wine apart: a name, the
    classification, the vintage, the colour, the sweetness, sparkling or the grapes. A new wine takes the other names,
    the vintage, the colour and the origin along, unless the producer is another; the rest was said of the old wine.
    """
    facts, details = split(fields)
    if details:
        raise ValueError(f"{', '.join(details)} is about the bottle: use update_bottle for it.")
    if (wine_id is None) == (not facts):
        raise ValueError(
            "Give the wine_id of a wine on record, or what sets this bottle's wine apart: one of the two."
        )
    with changing(lake) as change:
        bottle = change.bottle(bottle_id)
        if wine_id is None:
            wine_id = _wine_of_its_own(change, bottle["wine_id"], facts)
        elif wine_id not in change.wines:
            raise ValueError(f"There is no wine {wine_id[:120]!r} on record.")
        elif wine_id == bottle["wine_id"]:
            raise ValueError("The bottle is recorded as this wine already.")
        refuse_bought_before_the_vintage(change.wines[wine_id].get("vintage"), _bought(bottle))
        change.event(bottle_id, "corrected", wine_id=wine_id)
        change.write()
    return _updated(change, bottle, wine_id)


def _wine_of_its_own(change: Change, old_id: str, facts: Facts) -> str:
    """The wine that the old one becomes with these facts: one on record, or a new one."""
    old = change.wines.get(old_id, {})
    sets_apart = (*wines.NAMES, "vintage", "is_nv", *wines.TRAITS)
    if not any(f in sets_apart and (old.get(f) in (None, []) or wines.unlike(f, facts, old)) for f in facts):
        raise ValueError(
            f"This does not set the bottle's wine apart from {old_id}. Say what does: {', '.join(sets_apart)}."
        )
    along = () if wines.unlike("producer", facts, old) else _TAKEN_ALONG
    new = {k: v for k, v in old.items() if k in along}
    wines.overlay(new, facts)
    if not new.get("producer"):
        raise ValueError("A wine needs at least a producer.")
    identity = wines.identify(new, {i: w for i, w in change.wines.items() if i != old_id})
    wine_id = identity.wine_id
    if identity.known:
        change.say(f"The bottle is now recorded as a wine on record: {identity.why}.")
    else:
        wine_id = wines.new_id(new, change.wines)
        _carry_over(change, old_id, wine_id, {*wines.FIELDS} - {*along} | {*facts, *_excluded_by(facts)})
        change.say(
            f"The bottle is now recorded as {wine_id}, a wine of its own. What else was on record of {old_id} was not"
            " taken along: state with update_bottle what holds for this one too."
        )
    change.state(wine_id, "owner", **facts)
    return wine_id


def another_wine(change: Change, bottle: Mapping[str, Any], facts: Facts) -> str:
    """The wine that came in place of the one in the record of a bottle: of another year it is the same but for that,
    and by another name one of its own."""
    if facts.keys() <= {*wines.OF_THE_YEAR}:
        return _reidentify(change, bottle, facts, "owner").wine_id
    return _wine_of_its_own(change, bottle["wine_id"], facts)


def _excluded_by(facts: Facts) -> tuple[str, ...]:
    """What is said of the year excludes what was said of it before."""
    return wines.OF_THE_YEAR if {*wines.OF_THE_YEAR} & facts.keys() else ()


def _updated(change: Change, bottle: Mapping[str, Any], wine_id: str) -> dict[str, Any]:
    bottle_id, before = bottle["bottle_id"], bottle["wine_id"]
    return {
        "bottle_id": bottle_id,
        "wine_id": wine_id,
        "previous_wine_id": before if wine_id != before else None,
        "state": bottle_state(change.lake, bottle_id),
        "messages": change.messages,
    }


def _correct_wine(
    change: Change,
    bottle: Mapping[str, Any],
    facts: Facts,
    source: str = "owner",
    of: Mapping[str, Any] | None = None,
) -> str:
    """Record what is right about the wine in a bottle, and say which bottles that touches."""
    identity = _reidentify(change, bottle, facts, source, of)
    twins = [b for b in change.bottles.values() if b["wine_id"] == bottle["wine_id"] and b is not bottle]
    if identity.wine_id != bottle["wine_id"]:
        change.say(f"The bottle is now recorded as another wine: {identity.why}.")
    elif more := _more(twins, "of its bottles"):
        change.say(
            f"The wine was corrected, so this holds for {more} too. If it is true of this"
            " bottle only, it is another wine: undo this correction, and use move_to_wine."
        )
    return identity.wine_id


def _more(others: Iterable[Mapping[str, Any]], what: str) -> str:
    """How many more bottles something holds for, and how many of them are on order and not here."""
    statuses = [b["status"] for b in others if b["status"] == "on_order" or b["status"] not in NEVER_HERE]
    ordered = statuses.count("on_order")
    said = f" ({ordered} of them on order)" if ordered else ""
    return f"{len(statuses)} more {what}{said}" if statuses else ""


def _refuse_to_place_a_gone_bottle(bottle: Mapping[str, Any], details: Mapping[str, Any]) -> None:
    if not any(k in details for k in PLACE):
        return
    refuse_unless_it_arrived(bottle)
    if bottle["status"] in LEAVES:
        raise ValueError(f"The bottle is gone ({bottle['status']}), so it has no place in the cellar.")


def _reidentify(
    change: Change,
    bottle: Mapping[str, Any],
    stated: Facts,
    source: str,
    of: Mapping[str, Any] | None = None,
) -> Identity:
    """Record what is newly stated about the wine in a bottle, on the wine it then is. `of` names photo and label."""
    old_id = bottle["wine_id"]
    old = change.wines.get(old_id, {})
    new = dict(old)
    wines.overlay(new, stated)
    identity = Identity(old_id, True, "the wine the bottle is recorded as")
    if wines.when(new) != wines.when(old):
        identity = wines.identify(new, change.wines)
        if not identity.known:
            known_vintage = wines.when(old) != "undated"
            left_behind = {*stated, *wines.OF_THE_YEAR, *(_OF_ONE_VINTAGE if known_vintage else ())}
            if "grape_shares" not in stated and wines.same_grapes(stated, old):
                left_behind.remove("grapes")  # named again, which takes nothing away from their shares
            _carry_over(change, old_id, identity.wine_id, left_behind)
    elif any(stated.get(n, old.get(n)) != old.get(n) for n in wines.NAMES):
        found = wines.identify(new, {i: w for i, w in change.wines.items() if i != old_id})
        identity = found if found.known else identity
    if stated:
        change.state(identity.wine_id, source, **(of or {}), **stated)
    return identity


def _carry_over(change: Change, old_id: str, new_id: str, without: Iterable[str]) -> None:
    """State again for the new wine what each source said about the old one, each under its own name. Grapes with shares
    that no longer count stay behind: as new lines they would come after the ones that took their place."""
    said, counted = change.about(old_id), change.wines.get(old_id, {}).get("grape_shares")
    for source in contracts.enum(WINES, "source"):
        own = [line for line in said if line["source"] == source]
        facts = {k: v for k, v in wines.merged(own).get(old_id, {}).items() if k not in without}
        if "grapes" not in facts or facts.get("grape_shares") not in (None, counted):
            facts = {k: v for k, v in facts.items() if k not in ("grapes", "grape_shares")}
        if facts:
            photo: Mapping[str, Any] = next((line for line in reversed(own) if line["photo_sha256"]), {})
            of = {k: photo.get(k) for k in ("photo_sha256", "photo_label")}
            change.state(new_id, source, **of, **facts)


# --- opened and drunk -----------------------------------------------------------------------------------------------


def log_tasting(
    lake: Lake,
    bottle_id: str,
    status: str,
    *,
    score: float | None = None,
    notes: str | None = None,
    paired_dish: str | None = None,
    would_rebuy: bool | None = None,
    acidity: float | None = None,
    minerality: float | None = None,
    tannin: float | None = None,
    oak_perception: float | None = None,
    finish_length: float | None = None,
    photo: Path | bytes | str | None = None,
    reading: Mapping[str, Any] | None = None,
    prompt_version: str | None = None,
    photo_sha256: str | None = None,
    occurred_at: datetime | date | None = None,
    instead: bool = False,
    check: bool = False,
) -> dict[str, Any]:
    """Record that a bottle was opened, drunk, given away or found faulty, and what the owner thought of it.

    For a bottle that is open or gone already, the same `status` adds the day, when none is on record. `instead`: they
    say of a bottle that is on record as drunk that it was faulty, or the other way round; its entry is changed.

    `photo` is of the wine in the glass, `reading` what the assistant read on it, as in `ingest_photo`. `check` writes
    nothing, and raises what would be refused.
    """
    if status not in TASTINGS:
        raise ValueError(f"status must be one of {', '.join(TASTINGS)}, not {str(status)[:60]!r}")
    tasting = drinking.said(
        {
            "score": score,
            "notes": notes,
            "paired_dish": paired_dish,
            "would_rebuy": would_rebuy,
            "acidity": acidity,
            "minerality": minerality,
            "tannin": tannin,
            "oak_perception": oak_perception,
            "finish_length": finish_length,
            "occurred_at": occurred_at,
        }
    )
    sent = _sent(lake, photo, "pour_color", reading, prompt_version, photo_sha256)
    image = sent.photo
    with changing(lake, dry_run=check) as change:
        bottle = change.bottle(bottle_id)
        if bottle["status"] == status == "opened":
            if image is None and not drinking.says_more(change, bottle, status, tasting):
                since = (
                    f"since {settings.day_of(bottle['opened_at'])}"
                    if bottle["opened_at"]
                    else "nobody said since when"
                )
                raise ValueError(f"The bottle is already open, {since}.")
            if tasting.taste or image:
                change.say("The bottle was already open: only the note was added.")
        if image:
            _photo_row(change, sent, "pour_color")
            _say_when_unchecked(change, sent)
        elif sent.reading:
            change.say(
                "What was read was not recorded: the colour in the glass is kept with its photo, and none came."
            )
        event_id, note_id = drinking.of_a_bottle(
            change, bottle, status, tasting, image.sha256 if image else None, instead=instead
        )
        change.write(image)
    return {
        "bottle_id": bottle_id,
        "wine_id": bottle["wine_id"],
        "status": status,
        "event_id": event_id,
        "note_id": note_id,
        "messages": change.messages,
    }


def log_drunk_elsewhere(lake: Lake, **fields: Any) -> dict[str, Any]:
    """Record a wine that was drunk and never was in the cellar, from what the owner states: fields of raw_wine_records,
    and those of ingest_photo's `tasting`. As there, what is said of a wine that is on record as drunk goes to that
    tasting, and where several can be meant nothing is recorded, and `tastings` lists them."""
    return _log_drunk(lake, [fields], own_bottle=False)["wines"][0]


def add_past_wines(lake: Lake, stated: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Note wines the owner had once and that are gone, from what they state of each: fields of raw_wine_records, and
    those of ingest_photo's `tasting` where they know more. All are recorded, or none."""
    return _log_drunk(lake, stated, own_bottle=True)


def _log_drunk(lake: Lake, stated: Iterable[Mapping[str, Any]], own_bottle: bool) -> dict[str, Any]:
    found = []
    with changing(lake) as change:
        for number, fields in enumerate(stated, 1):
            said = len(change.messages)
            try:
                found.append(_one_drunk(change, fields, own_bottle))
            except ValueError as e:
                raise ValueError(f"Wine {number}: {e}") from e
            found[-1]["messages"] = change.messages[said:]
        change.write()
    return {"wines": found, "messages": change.messages}


def _one_drunk(change: Change, fields: Mapping[str, Any], own_bottle: bool) -> dict[str, Any]:
    about_wine = {k: v for k, v in fields.items() if k in wines.FIELDS}
    facts, _ = split(about_wine)
    if not facts.get("producer"):
        raise ValueError("A wine needs at least a producer.")
    tasting = replace(
        drinking.said({k: v for k, v in fields.items() if k not in about_wine}), own_bottle=own_bottle
    )
    if own_bottle and tasting.served:
        raise ValueError(drinking.ONLY_ELSEWHERE)
    identity, note_id = wines.identify(facts, change.wines, change.names_before), None
    purpose = "past" if own_bottle else "elsewhere"
    here = _maybe_here(change, facts) if own_bottle else []
    found = occasions.meant(change, occasions.on_record(change, identity.wine_id), tasting)
    if found.times:
        note_id = _say_it_by_hand(change, wines.name(facts), found, tasting, here)
    elif alike := [] if tasting.again else _may_have_been(change, facts, purpose, identity.wine_id, tasting):
        change.say(
            f"{wines.name(facts)} may be a wine that is on record as drunk: {_drunk_in_words(change, alike)}. Nothing was"
            " recorded. Ask whether it is that one. If it is, add_to_tasting adds what they said, by its note_id, and"
            " log_tasting to a bottle without a note. If it is another wine, note it once more with `again`."
        )
        times = [Occasion(of) if "note_id" in of else Occasion(None, of) for of in alike]
        return {"note_id": None, "wine": _shown(identity) | {"wine_id": None}} | _as_tastings(change, times)
    else:
        identity = _state(change, facts, "owner", str(uuid.uuid4()), {})
        note_id = drinking.of_a_wine(change, identity.wine_id, tasting)
        if here:
            of_it = ", ".join(b["bottle_id"] for b in here)
            change.say(
                f"{wines.name(facts)} was noted as a past wine, and {len(here)} in the cellar may be of it ({of_it})."
                " If that is the one they had, log it with log_tasting as consumed."
            )
    asked = found.times if note_id is None and not found.known else []
    return {"note_id": note_id, "wine": _shown(identity)} | _as_tastings(change, asked)


def _say_it_by_hand(
    change: Change, name: str, found: Meant, tasting: drinking.Tasting, here: Iterable[Mapping[str, Any]]
) -> str | None:
    """What is said of a wine that is on record as drunk. The id of the tasting it went to, if it is clear which."""
    time, other = found.times[0], " If it was another time, note it once more with `again`."
    if found.known:
        if tasting.again:
            other = (
                " The same came a few minutes ago, so this is taken for one call that came twice. If they had it once"
                " more, say on which day, with occurred_at."
            )
        change.say(f"{name} is on record already, as {time.in_words()}: nothing was added.{other}")
        return None
    if found.asks or here:
        why = (
            _which_time(found, tasting)
            if found.asks
            else f"it is on record as {time.in_words()}, and there is "
        )
        if not found.asks:
            why += " and ".join(f"bottle {b['bottle_id']}, {_stands(b)}" for b in here)
            why += (
                ". Nothing was recorded. Unless their words say that they opened that one, propose the first."
            )
        change.say(
            f"{name}: {why} add_to_tasting adds it to the one they mean, by its note_id, and log_tasting to a bottle without a note.{other}"
        )
        return None
    note_id = occasions.add(change, time, tasting, None)
    change.say(
        f"{name} is on record as {time.in_words()}: what was said was added there. If it was another time, take_back this"
        " change first, then note it once more with `again`."
    )
    return note_id


def add_to_tasting(lake: Lake, note_id: str, **fields: Any) -> dict[str, Any]:
    """Add what the owner says later about a tasting on record. Words go after those that are there; a score, a day or a
    place takes the place of the one on record."""
    tasting = drinking.said(fields)
    if tasting.finished:
        raise ValueError("That a bottle is empty is logged with log_tasting, as consumed.")
    with changing(lake) as change:
        note = drinking.completed(change, note_id, tasting)
        change.write()
    return {k: note.get(k) for k in ("note_id", "bottle_id", "wine_id")} | {"messages": change.messages}


# --- the seed file --------------------------------------------------------------------------------------------------


def seed(lake: Lake, path: Path, *, check: bool = False) -> dict[str, Any]:
    """Add the bottles of a file like seeds/example.yaml that are not in the lake yet. `check` only says what would be.

    Ids follow from each entry's key, so running it again, or on another computer, adds nothing twice, and completes
    what a run that was cut off left out. An entry that was changed after it was loaded changes nothing: it is named.
    """
    entries = seeds.read(Path(path))
    found, there, changed = [], [], []
    with changing(lake) as change:
        records, events = {r["record_id"]: r for r in change.said}, wines.latest(lake, EVENTS)
        for entry in entries:
            ids = _seed_ids(entry.key)
            record, event, said = records.get(ids[0]), events.get(ids[2]), len(change.messages)
            found.append(ids[1])
            if differs := _changed_since(entry, record, event):
                changed.append(entry.key)
                change.say(
                    f"The entry was changed after it was loaded, which changes nothing here: {differs}. To correct the"
                    f" bottle: wine-registry correct {ids[1]} <field>=<value>"
                )
            try:
                if event:
                    there.append(entry.key)
                else:
                    _load(change, entry, record, ids)
            except ValueError as e:
                raise ValueError(f"{entry.key}: {e}") from e
            change.messages[said:] = [f"{entry.key}: {message}" for message in change.messages[said:]]
        if there:
            change.say(f"Here already, so not added again: {', '.join(there)}.")
        change.replay()
        listed = [_listed(change, *of) for of in zip(entries, found, strict=True)]
        change.check() if check else change.write()
    return {
        "entries": len(entries),
        "added": len(entries) - len(there),
        "already_there": len(there),
        "changed": changed,
        "bottles": listed,
        "bottle_ids": found,
        "messages": change.messages,
    }


def _listed(change: Change, entry: seeds.Entry, bottle_id: str) -> dict[str, Any]:
    """One bottle of the file as it is recorded, its wine by name first, and what its owner may want to look at."""
    # What a unit is taken to have is not on record: only a temperature that was stated is shown.
    stated = {f: entry.details.get(f) for f in ("storage_temp_c", "note")}
    bottle = change.bottles[bottle_id] | stated
    wine = change.wines.get(bottle["wine_id"] or "", {})
    label = wine.get("appellation_label")
    look_at = [
        f"{name} is no grape on record" for name in wine.get("grapes") or [] if not ontology.grape_id(name)
    ]
    if label and not ontology.resolve(label, wine.get("cuvee")):
        look_at.insert(0, f"{label} is no place on record")
    if wines.lacks_a_year(wine):
        look_at.insert(0, "no vintage, and not said to have none (is_nv, or no_year_on_label)")
    return {
        "key": entry.key,
        "name": wines.name(wine),
        "bottle_id": bottle_id,
        "wine": {f: wine[f] for f in wines.FIELDS if wine.get(f) not in (None, [])},
        "bottle": {f: bottle[f] for f in OF_A_BOTTLE if bottle.get(f) is not None},
        "look_at": look_at,
    }


def _seed_ids(key: str) -> tuple[str, str, str]:
    """The ids of the statement about the wine, of the bottle, and of the event by which it came."""
    record, bottle, event = (
        str(uuid.uuid5(_SEED_IDS, f"{key}/{part}")) for part in ("wine", "bottle", "acquired")
    )
    return record, bottle, event


def _load(
    change: Change, entry: seeds.Entry, record: Mapping[str, Any] | None, ids: tuple[str, str, str]
) -> None:
    if record is None:
        _say_what_is_here(change, entry.facts)
        _, identity = _acquire(change, entry.facts, "seed", entry.details, ids=ids)
        refuse_what_cannot_be(change.wines[identity.wine_id])
        return
    # A run was cut off between the wine and its bottle. The statement stands; to write it again could only spoil it.
    _arrive(change, ids[1], ids[2], record["wine_id"], entry.details, {})
    change.say("An earlier run was cut off before this bottle was written; it is here now.")


def _changed_since(
    entry: seeds.Entry, record: Mapping[str, Any] | None, event: Mapping[str, Any] | None
) -> str:
    """Where the entry no longer says what was written when it was loaded."""
    said = []
    for line, stated, columns in ((record, entry.facts, wines.FIELDS), (event, entry.details, OF_A_BOTTLE)):
        for column in columns if line else ():
            now, then = stated.get(column), (line or {})[column]
            now = now.isoformat() if isinstance(now, date) else now
            if now != then:
                said.append(f"{column} is {now} in the file and {then} on record")
    return "; ".join(said)
