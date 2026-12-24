"""The write side of the cellar: photos taken in, bottles added, placed, corrected, opened and drunk.

Everything is an added line; nothing is ever edited. A bottle's state is its events replayed, a wine's facts are the
statements about it merged (wines.py). Each function checks everything it is about to write before it writes the
first line, so a call that is refused leaves the lake as it was.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from .. import contracts, settings
from ..enrichment import openfoodfacts
from ..lake import Lake
from . import photos, wines
from .extract import Extractor, Reading
from .photos import Photo
from .wines import Facts, Identity, wine_id_for

__all__ = [
    "add_bottle",
    "bottle_state",
    "bottles",
    "ingest_photo",
    "log_tasting",
    "seed",
    "update_bottle",
    "wine_id_for",
]

PHOTOS, WINES, EVENTS, NOTES = (
    "raw_bottle_photos",
    "raw_wine_records",
    "raw_bottle_events",
    "raw_tasting_notes",
)
_SEED_IDS = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/jtouley/wine-registry/seeds")

_ONE_BOTTLE = ("front_label", "back_label", "pour_color")  # roles of a photo that is of one bottle
_ADDS_BOTTLES = ("front_label", "haul_group")
_READ_AGAIN = ("failed", "skipped")
_PLACE = ("storage_unit", "rack_slot", "storage_temp_c")
_BOUGHT = ("merchant", "purchase_price_usd", "purchase_date", "provenance_risk")
_LEAVES = ("consumed", "gifted", "flawed_premox")  # events after which the bottle is gone
_TASTINGS = ("opened", *_LEAVES)
# The peak years were stated for one vintage and do not follow a bottle to another.
_OF_ONE_VINTAGE = ("peak_start", "peak_end", "window_override_reason")


# --- reading the state ----------------------------------------------------------------------------------------------


def bottles(lake: Lake) -> dict[str, dict[str, Any]]:
    """Every bottle the lake knows, gone ones included, by bottle_id: its state after its last event."""
    found: dict[str, dict[str, Any]] = {}
    for event in sorted(_latest(lake, EVENTS).values(), key=_event_order):
        state = found.setdefault(event["bottle_id"], {"bottle_id": event["bottle_id"], "status": None})
        _apply(state, event)
    return found


def bottle_state(lake: Lake, bottle_id: str) -> dict[str, Any] | None:
    return bottles(lake).get(bottle_id)


def _event_order(event: Mapping[str, Any]) -> tuple[Any, ...]:
    """In time; at the same time a bottle is acquired first and drunk last. dbt's int_bottle_states orders alike."""
    rank = {"acquired": 0, "moved": 1, "corrected": 1, "opened": 2}.get(event["event_type"], 3)
    return event["occurred_at"], rank, event["recorded_at"], event["event_id"]


def _apply(state: dict[str, Any], event: Mapping[str, Any]) -> None:
    kind, unit = event["event_type"], state.get("storage_unit")
    if unit and event["storage_unit"] not in (None, unit):
        # The slot and the temperature are those of the unit the bottle leaves.
        state |= {"rack_slot": None, "storage_temp_c": None}
    for column in ("wine_id", "photo_sha256", *_PLACE, *_BOUGHT):
        state[column] = event[column] if event[column] is not None else state.get(column)
    if state["storage_temp_c"] is None:
        state["storage_temp_c"] = contracts.load(EVENTS).custom("default", "storage_temp_c")
    if kind in ("acquired", *_TASTINGS):
        state["status"] = "in_cellar" if kind == "acquired" else kind
        state["status_since"] = event["occurred_at"]
    state["acquired_at"] = event["occurred_at"] if kind == "acquired" else state.get("acquired_at")
    state["opened_at"] = event["occurred_at"] if kind == "opened" else state.get("opened_at")


def _latest(lake: Lake, table: str) -> dict[str, dict[str, Any]]:
    """The rows of a raw table by key: of several lines with one key, the latest."""
    contract = contracts.load(table)
    [key], latest = contract.primary_key, contract.custom("latestBy")
    rows: dict[str, dict[str, Any]] = {}
    for line in lake.rows(table):
        if line[key] not in rows or line[latest] >= rows[line[key]][latest]:
            rows[line[key]] = line
    return rows


# --- writing --------------------------------------------------------------------------------------------------------


class _Change:
    """One change to the cellar: what is on record, the lines to add, and what the caller should be told.

    The lines are gathered, checked together, then written, photos before what points at them.
    """

    def __init__(self, lake: Lake):
        self.lake, self.now, self.count = lake, settings.utcnow(), 0
        self.wines, self.bottles = wines.on_record(lake), bottles(lake)
        self.lines: dict[str, list[dict[str, Any]]] = {PHOTOS: [], WINES: [], EVENTS: [], NOTES: []}
        self.messages: list[str] = []

    def bottle(self, bottle_id: str) -> dict[str, Any]:
        if bottle_id not in self.bottles:
            raise ValueError(f"There is no bottle {str(bottle_id)[:60]!r} in this cellar.")
        return self.bottles[bottle_id]

    def say(self, message: str) -> None:
        self.messages.append(message)

    def add(self, table: str, **fields: Any) -> dict[str, Any]:
        """One line. Its key is a new UUID unless given; each line of a change is a microsecond after the last."""
        contract = contracts.load(table)
        self.count += 1
        line = {contract.primary_key[0]: str(uuid.uuid4())} | fields
        line[contract.custom("latestBy")] = self.now + timedelta(microseconds=self.count)
        self.lines[table].append(line)
        return line

    def event(self, bottle_id: str, event_type: str, **fields: Any) -> dict[str, Any]:
        return self.add(
            EVENTS, **{"bottle_id": bottle_id, "event_type": event_type, "occurred_at": self.now} | fields
        )

    def write(self, photo: Photo | None = None) -> None:
        checked = {
            t: [contracts.complete_row(t, line) for line in self.lines[t]] for t in (WINES, EVENTS, NOTES)
        }
        # As the lake keeps a time, so that these lines can be put in order with those on record.
        said = [
            line | {"recorded_at": line["recorded_at"].isoformat(timespec="microseconds")}
            for line in checked[WINES]
        ]
        then = wines.merged([*self.lake.rows(WINES), *said]) if said else {}
        for wine_id in {line["wine_id"] for line in said}:
            _refuse_a_peak_that_ends_first(then[wine_id])
        if photo and self.lines[PHOTOS]:
            _, path = self.lake.put_blob(photo.data, photo.extension)
            for line in self.lines[PHOTOS]:
                line["hf_blob_uri"] = self.lake.blob_uri(path)
        for table, lines in self.lines.items():
            self.lake.append(table, lines)


def _text(value: Any) -> Any:
    """A blank string says nothing."""
    return (value.strip() or None) if isinstance(value, str) else value


def _given(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in ((k, _text(v)) for k, v in fields.items()) if v is not None}


def _refuse_a_peak_that_ends_first(wine: Mapping[str, Any]) -> None:
    """Such a line could not be taken back, and no table could be built until another one put it right."""
    start, end = wine.get("peak_start"), wine.get("peak_end")
    if start is not None and end is not None and start > end:
        raise ValueError(
            f"The peak cannot start in {start} and end in {end}: give both peak_start and peak_end."
        )


def _split(fields: Mapping[str, Any]) -> tuple[Facts, dict[str, Any]]:
    """What the caller stated about the wine, and about the bottle; raises for a name that is neither."""
    given = _given(fields)
    if "price" in given:
        given["purchase_price_usd"] = given.pop("price")
    about_bottle = (*_PLACE, *_BOUGHT, "note")
    unknown = [k for k in given if k not in (*wines.FIELDS, *about_bottle)]
    if unknown:
        raise ValueError(
            f"Unknown: {', '.join(unknown)}. It can be {', '.join((*wines.FIELDS, *about_bottle))}."
        )
    facts = {k: v for k, v in given.items() if k in wines.FIELDS}
    details = {k: v for k, v in given.items() if k in about_bottle}
    this_year = settings.utcnow().year
    if isinstance(facts.get("vintage"), int) and facts["vintage"] > this_year:
        raise ValueError(f"vintage must not be later than {this_year}")
    if facts.get("vintage") is not None and facts.get("is_nv"):
        raise ValueError("A wine has a vintage or is non-vintage, not both.")
    if isinstance(details.get("purchase_date"), date) and details["purchase_date"] > _tomorrow():
        raise ValueError("purchase_date is in the future")
    # Checked now, so that a wrong value is refused before a photo is sent off to be read.
    probe = {"event_id": "-", "bottle_id": str(uuid.UUID(int=0)), "event_type": "acquired"}
    now = settings.utcnow()
    contracts.complete_row(EVENTS, probe | {"occurred_at": now, "recorded_at": now} | details)
    contracts.complete_row(
        WINES, {"record_id": "-", "wine_id": "x", "source": "owner", "recorded_at": now} | facts
    )
    _refuse_a_peak_that_ends_first(facts)
    return facts, details


def _tomorrow() -> date:
    """Where the owner is, the day may already be the next one."""
    return settings.utcnow().date() + timedelta(days=1)


def _acquire(
    change: _Change,
    facts: Facts,
    source: str,
    details: Mapping[str, Any],
    photo_sha256: str | None = None,
    ids: tuple[str, str, str] | None = None,
) -> tuple[str, Identity]:
    """One new bottle of the wine described, which is a wine on record or becomes one."""
    record_id, bottle_id, event_id = ids or (str(uuid.uuid4()) for _ in range(3))
    identity = wines.identify(facts, change.wines)
    wine = change.wines.setdefault(identity.wine_id, {})
    statement = _statement(facts, wine)
    wines.overlay(wine, statement)
    of = {"wine_id": identity.wine_id, "photo_sha256": photo_sha256}
    change.add(WINES, record_id=record_id, source=source, **of, **statement)
    bought = details.get("purchase_date")
    occurred = min(datetime.combine(bought, time()), change.now) if bought else change.now
    change.event(bottle_id, "acquired", event_id=event_id, occurred_at=occurred, **of, **details)
    return bottle_id, identity


def _statement(facts: Facts, wine: Facts) -> Facts:
    """What a label adds to a wine on record. The names it already has stay: another label only spells them its way."""
    return {k: v for k, v in facts.items() if k not in wines.NAMES or wine.get(k) is None}


# --- photos ---------------------------------------------------------------------------------------------------------


def ingest_photo(
    lake: Lake,
    source: Path | bytes,
    role: str,
    *,
    storage_unit: str | None = None,
    price: float | None = None,
    merchant: str | None = None,
    purchase_date: date | None = None,
    rack_slot: str | None = None,
    bottle_id: str | None = None,
    extractor: Extractor | None = None,
) -> dict[str, Any]:
    """Store a photo, have it read, and record what follows: new bottles, or facts about `bottle_id`."""
    roles = contracts.enum(PHOTOS, "photo_role")
    if role not in roles:
        raise ValueError(f"photo_role must be one of {', '.join(roles)}, not {str(role)[:60]!r}")
    _, details = _split(
        {
            "storage_unit": storage_unit,
            "price": price,
            "merchant": merchant,
            "purchase_date": purchase_date,
            "rack_slot": rack_slot,
        }
    )
    change = _Change(lake)
    if bottle_id is not None:
        if role not in _ONE_BOTTLE:
            raise ValueError(f"A {role} photo is not of one bottle: leave bottle_id out.")
        _refuse_to_place_a_gone_bottle(change.bottle(bottle_id), details)
    photo = photos.read_image(source)
    row, was_here = _photo_row(change, photo, role, extractor)
    outcome = _follow(change, role, bottle_id, row, was_here, details)
    if details and not change.lines[EVENTS]:
        change.say("No bottle was added or changed, so the place, price and shop were not recorded.")

    change.write(photo)
    return {
        "photo_sha256": photo.sha256,
        "photo_role": row["photo_role"],
        "already_here": was_here,
        "extraction_status": row["extraction_status"],
        "extraction_model": row["extraction_model"],
        "near_duplicate_of": row["near_duplicate_of"],
        "read": row["extracted_json"],
        "wines": [_shown(i) for i in outcome.wines],
        "candidates": outcome.candidates,
        "bottle_ids": outcome.bottle_ids,
        "messages": change.messages,
    }


@dataclass(frozen=True)
class _Outcome:
    """What a photo came to: the bottles it is of, their wines, and else the bottles it may be of."""

    bottle_ids: list[str]
    wines: list[Identity] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)


def _follow(
    change: _Change,
    role: str,
    bottle_id: str | None,
    row: Mapping[str, Any],
    was_here: bool,
    details: dict[str, Any],
) -> _Outcome:
    """Link the photo to the bottle it is of, or add the bottles it shows."""
    sha = row["photo_sha256"]
    labels = [_facts_on(label, change) for label in (row["extracted_json"] or {}).get("labels", [])]
    linked = sorted({e["bottle_id"] for e in change.lake.rows(EVENTS) if e["photo_sha256"] == sha})
    candidates: list[dict[str, Any]] = []
    if bottle_id is None:
        bottle_id, candidates = _bottle_shown(change, role, labels, linked)
    if bottle_id is not None:
        new = bottle_id not in linked
        identified = _attach(change, bottle_id, labels, sha, details, new) if new or not was_here else []
        if others := [b for b in linked if b != bottle_id]:
            change.say(f"The photo is linked to another bottle too: {', '.join(others)}.")
        return _Outcome(sorted({*linked, bottle_id}), identified)
    if role in _ADDS_BOTTLES and not linked and row["extracted_json"]:
        return _bottles_from(change, role, row, labels, details)
    if role in _ADDS_BOTTLES and linked:
        change.say("The bottles in this photo are already here, so none was added.")
    elif role == "pour_color":
        change.say("The photo belongs to no bottle: send it again with bottle_id to link it.")
    elif role == "shelf_scan":
        change.say("A shelf_scan adds no bottle. For bottles you bought, send the photo as haul_group.")
    return _Outcome(linked, candidates=candidates)


def _bottle_shown(
    change: _Change, role: str, labels: list[Facts], linked: list[str]
) -> tuple[str | None, list[dict[str, Any]]]:
    """The bottle a photo is of when nobody said, else the bottles it may be of."""
    if role in _ONE_BOTTLE and len(linked) == 1:
        return linked[0], []
    return _bottle_of(change, labels) if role == "back_label" else (None, [])


def _photo_row(
    change: _Change, photo: Photo, role: str, extractor: Extractor | None
) -> tuple[Mapping[str, Any], bool]:
    """The photo's row, and whether it was here already. The same bytes are read again only when the earlier reading
    failed or was skipped, or when they are now said to show something else."""
    earlier = _latest(change.lake, PHOTOS)
    before = earlier.get(photo.sha256)
    if before and (
        extractor is None or (before["photo_role"] == role and before["extraction_status"] not in _READ_AGAIN)
    ):
        change.say(f"This photo was already here, as {before['photo_role']}; it was not read again.")
        return before, True
    reading = Reading("skipped", None, None, "no reading was asked for")
    if extractor:
        reading = extractor.read(photo, role)
    if reading.status != "read":
        change.say(f"The photo is stored but was not read ({reading.status}: {reading.detail}).")
    taken, taken_source = photo.captured_at, photo.captured_at_source
    if before:
        taken, taken_source = datetime.fromisoformat(before["captured_at"]), before["captured_at_source"]
    alike = photos.near_duplicate(
        photo.dhash,
        [(sha, row["photo_dhash"]) for sha, row in earlier.items() if sha != photo.sha256],
        settings.config("extraction")["photo"]["near_duplicate_distance"],
    )
    if alike and role in _ADDS_BOTTLES:
        change.say("It looks like an earlier photo (near_duplicate_of). Is it the same bottle again?")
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


def _facts_on(label: Mapping[str, Any], change: _Change) -> Facts:
    """What a label says that a wine record can hold. A year no record may hold is a misreading, not a vintage."""
    facts = _within_limits(label)
    year = label.get("vintage")
    if year is not None and (facts["vintage"] is None or year > change.now.year):
        change.say(f"The label reads {year}, which cannot be the vintage; it was left out.")
        facts["vintage"] = None
    facts["is_nv"] = False if facts["vintage"] else (label.get("is_nv") or None)
    return {k: v for k, v in facts.items() if v not in (None, [])}


def _within_limits(stated: Mapping[str, Any]) -> Facts:
    """The fields of a wine record in what was stated, with each number outside the contract's limits set to null."""
    held = [p for p in contracts.load(WINES).properties if p["name"] in wines.FIELDS]
    return contracts.null_out_of_range({"logicalType": "object", "properties": held}, stated)


def _bottles_from(
    change: _Change, role: str, row: Mapping[str, Any], labels: list[Facts], details: dict[str, Any]
) -> _Outcome:
    """One new bottle for each label with a producer."""
    named = [label for label in labels if label.get("producer")]
    if role == "front_label" and len(named) > 1:
        change.say("Several labels were read, so no bottle was added: send the photo as haul_group.")
        return _Outcome([])
    if len(named) < len(labels) or not named:
        change.say("No producer could be read on a label, so it adds no bottle: send a clearer photo.")
    if role == "haul_group":
        details = _shared_details(change, details, len(labels), row["extracted_json"]["unread_bottles"])
    added = [_acquire(change, label, "extraction", details, row["photo_sha256"]) for label in named]
    for (_, identity), label in zip(added, named, strict=True):
        _from_barcode(change, identity.wine_id, label)
        _point_out_twins(change, identity.wine_id)
    return _Outcome([bottle_id for bottle_id, _ in added], [identity for _, identity in added])


def _shared_details(change: _Change, details: dict[str, Any], labels: int, unread: int) -> dict[str, Any]:
    """What holds for every bottle of a group photo: not a price or a slot, unless it shows one bottle."""
    if unread:
        change.say(f"Bottles whose label could not be read: {unread}. Send a photo of each.")
    if labels + unread <= 1:
        return details
    per_bottle = {"purchase_price_usd": "price", "rack_slot": "rack_slot"}
    for name in (name for column, name in per_bottle.items() if column in details):
        change.say(f"{name} was not recorded, since the photo shows several bottles: set it per bottle.")
    return {k: v for k, v in details.items() if k not in per_bottle}


def _point_out_twins(change: _Change, wine_id: str) -> None:
    """The new bottle may be one that was entered by hand before its photo came."""
    no_photo = ("in_cellar", None, wine_id)
    twins = [
        bottle_id
        for bottle_id, b in change.bottles.items()
        if (b["status"], b["photo_sha256"], b["wine_id"]) == no_photo
    ]
    if twins:
        change.say(
            f"A bottle was added, and the cellar already held {len(twins)} of this wine without a photo"
            f" ({', '.join(twins)}). For a photo of one of those, give its bottle_id."
        )


def _attach(
    change: _Change,
    bottle_id: str,
    labels: list[Facts],
    photo_sha256: str,
    details: Mapping[str, Any],
    link: bool,
) -> list[Identity]:
    """Link a photo to a bottle and take from its label what the wine's record does not say yet."""
    bottle = change.bottles[bottle_id]
    wine_id, wine = bottle["wine_id"], change.wines.get(bottle["wine_id"], {})
    if len(labels) > 1:
        change.say("Several labels were read, so nothing about the wine was taken from the photo.")
    label = labels[0] if len(labels) == 1 else {}
    identity = None
    if label and (problem := wines.contradiction(label, wine)):
        change.say(
            f"Nothing about the wine was taken from the photo: {problem}. If the bottle's record is wrong, correct"
            " it with update_bottle."
        )
    elif label:
        identity = _reidentify(change, bottle, _statement(label, wine), "extraction", photo_sha256)
        _from_barcode(change, identity.wine_id, label)
    corrected = dict(details)
    if identity and identity.wine_id != wine_id:
        corrected["wine_id"] = identity.wine_id
    if corrected or link:
        change.event(bottle_id, "corrected", photo_sha256=photo_sha256, **corrected)
    return [identity] if identity else []


def _bottle_of(change: _Change, labels: list[Facts]) -> tuple[str | None, list[dict[str, Any]]]:
    """The one bottle in the cellar whose producer and vintage a back label states, else the bottles it may be of."""
    label = labels[0] if len(labels) == 1 else {}
    in_cellar = [
        (b, change.wines.get(b["wine_id"], {}))
        for b in change.bottles.values()
        if b["status"] in ("in_cellar", "opened")
    ]
    fitting = [(b, wine) for b, wine in in_cellar if wines.fits(label, wine)]
    if len(fitting) == 1:
        change.say("Linked to the only bottle in the cellar with this producer and vintage.")
        return fitting[0][0]["bottle_id"], []
    if not fitting and label.get("producer"):
        fitting = [(b, wine) for b, wine in in_cellar if wines.contradiction(label, wine) is None]
    change.say(
        f"The photo belongs to no bottle yet; {len(fitting)} in the cellar could be the one. Send it again with"
        " bottle_id to link it."
    )
    return None, [
        {"bottle_id": b["bottle_id"], "wine_id": b["wine_id"], "storage_unit": b["storage_unit"]}
        | {f: wine.get(f) for f in (*wines.NAMES, "vintage")}
        for b, wine in fitting
    ]


def _from_barcode(change: _Change, wine_id: str, label: Facts) -> None:
    """What Open Food Facts says about the barcode, once per wine. Without it the bottle is recorded all the same."""
    code = label.get("barcode")
    looked_up = (
        line.get("barcode")
        for line in (*change.lake.rows(WINES), *change.lines[WINES])
        if line["source"] == "openfoodfacts" and line["wine_id"] == wine_id
    )
    if not code or code in looked_up:
        return
    try:
        found = openfoodfacts.lookup(code)
    except openfoodfacts.OpenFoodFactsError as e:
        change.say(f"The barcode was not looked up: {e}.")
        return
    if not found:
        change.say(f"Open Food Facts knows no wine with the barcode {code}.")
        return
    change.add(WINES, wine_id=wine_id, source="openfoodfacts", **_within_limits(found) | {"barcode": code})


def _shown(identity: Identity) -> dict[str, Any]:
    return {"wine_id": identity.wine_id, "on_record_before": identity.known, "why": identity.why}


# --- by hand --------------------------------------------------------------------------------------------------------


def add_bottle(lake: Lake, **fields: Any) -> dict[str, Any]:
    """Add one bottle from what the owner states: fields of raw_wine_records, place, price, merchant, date, note."""
    facts, details = _split(fields)
    if not facts.get("producer"):
        raise ValueError("A bottle needs at least a producer.")
    change = _Change(lake)
    bottle_id, identity = _acquire(change, facts, "owner", details)
    change.write()
    return {"bottle_id": bottle_id, "bottle_ids": [bottle_id], "wines": [_shown(identity)], "messages": []}


def update_bottle(lake: Lake, bottle_id: str, **fields: Any) -> dict[str, Any]:
    """Record where a bottle is, what it cost, or a detail that was wrong or missing. Only what is given changes.

    Another vintage is another wine: the bottle moves to it, and the wine it was taken for stays as it was. A name is
    corrected on the wine itself, for all its bottles, unless the corrected names are those of a wine on record.
    """
    facts, details = _split(fields)
    if not facts and not details:
        raise ValueError("Say what to change.")
    change = _Change(lake)
    bottle = change.bottle(bottle_id)
    _refuse_to_place_a_gone_bottle(bottle, details)
    wine_id = _correct_wine(change, bottle, facts) if facts else bottle["wine_id"]

    note = {"note": details.pop("note")} if "note" in details else {}
    place = {k: v for k, v in details.items() if k in _PLACE}
    corrected = {k: v for k, v in details.items() if k not in _PLACE}
    if wine_id != bottle["wine_id"]:
        corrected["wine_id"] = wine_id
    if place:
        change.event(bottle_id, "moved", **place, **({} if corrected else note))
    if corrected or (note and not place):
        change.event(bottle_id, "corrected", **corrected, **note)
    change.write()
    return {
        "bottle_id": bottle_id,
        "wine_id": wine_id,
        "previous_wine_id": bottle["wine_id"] if wine_id != bottle["wine_id"] else None,
        "state": bottle_state(lake, bottle_id),
        "messages": change.messages,
    }


def _correct_wine(change: _Change, bottle: Mapping[str, Any], facts: Facts) -> str:
    """Record what the owner says about the wine in a bottle, and say which bottles that touches."""
    identity = _reidentify(change, bottle, facts, "owner")
    twins = [b for b in change.bottles.values() if b["wine_id"] == bottle["wine_id"] and b is not bottle]
    if identity.wine_id != bottle["wine_id"]:
        change.say(f"The bottle is now recorded as another wine: {identity.why}.")
    elif twins:
        change.say(f"The wine was corrected, so this holds for {len(twins)} more of its bottles too.")
    return identity.wine_id


def _refuse_to_place_a_gone_bottle(bottle: Mapping[str, Any], details: Mapping[str, Any]) -> None:
    if bottle["status"] in _LEAVES and any(k in details for k in _PLACE):
        raise ValueError(f"The bottle is gone ({bottle['status']}), so it has no place in the cellar.")


def _reidentify(
    change: _Change,
    bottle: Mapping[str, Any],
    stated: Facts,
    source: str,
    photo_sha256: str | None = None,
) -> Identity:
    """Record what is newly stated about the wine in a bottle, on the wine it then is."""
    old_id = bottle["wine_id"]
    old = change.wines.get(old_id, {})
    new = dict(old)
    wines.overlay(new, stated)
    identity = Identity(old_id, True, "the wine the bottle is recorded as")
    if wines.when(new) != wines.when(old):
        identity = wines.identify(new, change.wines)
        if not identity.known:
            known_vintage = wines.when(old) != "undated"
            left_behind = {*stated, "vintage", "is_nv", *(_OF_ONE_VINTAGE if known_vintage else ())}
            _carry_over(change, old_id, identity.wine_id, left_behind)
    elif any(stated.get(n, old.get(n)) != old.get(n) for n in wines.NAMES):
        found = wines.identify(new, {i: w for i, w in change.wines.items() if i != old_id})
        identity = found if found.known else identity
    change.add(WINES, wine_id=identity.wine_id, source=source, photo_sha256=photo_sha256, **stated)
    return identity


def _carry_over(change: _Change, old_id: str, new_id: str, without: Iterable[str]) -> None:
    """State again for the new wine what each source said about the old one, each under its own name."""
    said = [line for line in change.lake.rows(WINES) if line["wine_id"] == old_id]
    for source in contracts.enum(WINES, "source"):
        own = [line for line in said if line["source"] == source]
        facts = {k: v for k, v in wines.merged(own).get(old_id, {}).items() if k not in without}
        if facts:
            photo = next((line["photo_sha256"] for line in reversed(own) if line["photo_sha256"]), None)
            change.add(WINES, wine_id=new_id, source=source, photo_sha256=photo, **facts)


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
    photo: Path | bytes | None = None,
    occurred_at: datetime | None = None,
) -> dict[str, Any]:
    """Record that a bottle was opened, drunk, given away or found faulty, and what the owner thought of it."""
    if status not in _TASTINGS:
        raise ValueError(f"status must be one of {', '.join(_TASTINGS)}, not {str(status)[:60]!r}")
    taste = _given(
        {
            "personal_score_10": score,
            "note_text": notes,
            "paired_dish": paired_dish,
            "would_rebuy": would_rebuy,
            "acidity": acidity,
            "minerality": minerality,
            "tannin": tannin,
            "oak_perception": oak_perception,
            "finish_length": finish_length,
        }
    )
    change = _Change(lake)
    bottle = change.bottle(bottle_id)
    if bottle["status"] in _LEAVES:
        raise ValueError(f"The bottle is already gone: {bottle['status']} on {bottle['status_since'][:10]}.")
    occurred = _utc(occurred_at) if occurred_at else change.now
    _refuse_a_time_that_cannot_be(change, bottle, occurred)
    image = photos.read_image(photo) if photo is not None else None
    event_id = note_id = None
    if bottle["status"] != status:
        event_id = change.event(bottle_id, status, occurred_at=occurred)["event_id"]
    elif not taste and image is None:
        raise ValueError(f"The bottle is already open, since {bottle['opened_at'][:10]}.")
    else:
        change.say("The bottle was already open: only the note was added.")
    if image:
        # Kept as it is: nobody agreed to have it read by a model.
        _photo_row(change, image, "pour_color", None)
        taste["photo_sha256"] = image.sha256
    if taste:
        opened = datetime.fromisoformat(bottle["opened_at"]) if bottle["opened_at"] else occurred
        note_id = change.add(NOTES, bottle_id=bottle_id, opened_at=opened, **taste)["note_id"]
    change.write(image)
    return {
        "bottle_id": bottle_id,
        "wine_id": bottle["wine_id"],
        "status": status,
        "event_id": event_id,
        "note_id": note_id,
        "messages": change.messages,
    }


def _refuse_a_time_that_cannot_be(change: _Change, bottle: Mapping[str, Any], occurred: datetime) -> None:
    since = datetime.fromisoformat(bottle["status_since"])
    if occurred > change.now:
        raise ValueError("occurred_at is in the future")
    if occurred < since:
        event = "acquired" if bottle["status"] == "in_cellar" else "opened"
        raise ValueError(f"occurred_at is before the bottle was {event} ({since:%Y-%m-%d %H:%M} UTC).")


def _utc(moment: datetime) -> datetime:
    """The lake holds UTC without a zone; a time without one is taken to be UTC."""
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


# --- the seed file --------------------------------------------------------------------------------------------------


def seed(lake: Lake, path: Path) -> dict[str, Any]:
    """Add the bottles of a file like seeds/example.yaml that are not in the lake yet.

    Ids follow from each entry's key, so running it again, or on another computer, adds nothing twice.
    """
    entries = settings.read_yaml(Path(path).resolve())["bottles"]
    there = set(_latest(lake, EVENTS))
    change = _Change(lake)
    found, added = [], 0
    for entry in entries:
        ids = [
            str(uuid.uuid5(_SEED_IDS, f"{entry['key']}/{part}")) for part in ("wine", "bottle", "acquired")
        ]
        found.append(ids[1])
        if ids[2] in there:
            continue
        try:
            facts, misplaced = _split(entry["wine"])
            misplaced_too, details = _split(entry.get("bottle") or {})
            if misplaced or misplaced_too:
                raise ValueError(f"{', '.join([*misplaced, *misplaced_too])} is under the wrong heading")
            if not facts.get("producer"):
                raise ValueError("a bottle needs at least a producer")
        except ValueError as e:
            raise ValueError(f"{entry['key']}: {e}") from e
        _acquire(change, facts, "seed", details, ids=(ids[0], ids[1], ids[2]))
        there.add(ids[2])
        added += 1
    change.write()
    return {"added": added, "already_there": len(entries) - added, "bottle_ids": found}
