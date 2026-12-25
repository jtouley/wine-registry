"""Wine that was bought and is not here yet: the order, what became of it, and what was wrong on record.

An order is what its bottles have in common: an `order_id` of our own, on the `ordered` event of each. What is kept of it
is the wines, the shop, the day and the money. There is no field for the shop's order number, an address or a payment
detail, and a name that is no field is refused. The arrival is the `acquired` event of a bottle, a cancellation its
`cancelled` event. Nothing is edited: what was wrong is written again under its event_id, as one that states nothing.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .. import settings
from ..lake import Lake
from . import cellar, wines
from .change import EVENTS, MISTAKE, NEVER_HERE, TASTINGS, Change, bottles, changing
from .fields import given, refuse_bought_before_the_vintage, split
from .wines import Facts

_ORDER_IDS = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/jtouley/wine-registry/orders")
_OF_A_WINE = ("bottles", "price", "price_for_all")
_OF_AN_ORDER = ("merchant", "ordered_on", "shipping", "duties", "expected_arrival")
_NOT_KEPT = "An order number, an address and payment details are not kept, and there is no field for them."
_ARRIVED = "acquired"
_ENDS = (_ARRIVED, "arrived_broken", "cancelled")  # what can become of an order
_OTHERWISE = "came_otherwise"  # the step by which another wine came than was ordered
# What is asked before a step is taken back, and what it is called.
_TAKEN_BACK = {
    "ordered": "Was this never ordered? It would no longer be listed. An order that was cancelled is recorded with cancel_order.",
    _ARRIVED: "Did this not arrive after all? It would no longer be in the cellar.",
    "arrived_broken": "Did this not come broken after all? It would be on order again, until its arrival is recorded.",
    "cancelled": "Was this not cancelled after all? It would be on order again.",
}


# --- an order --------------------------------------------------------------------------------------------------------


def add_order(
    lake: Lake,
    ordered: Iterable[Mapping[str, Any]],
    *,
    another: bool = False,
    dry_run: bool = False,
    **about: Any,
) -> dict[str, Any]:
    """Record wine that was ordered and is not here yet, from what the order says and the person confirmed.

    Each of `ordered` is one wine: fields of raw_wine_records, `bottles` (how many), and the price in US dollars, as
    `price` of one bottle or `price_for_all` of them, such as of a case. `about` holds for the whole order: the merchant,
    ordered_on (a date), shipping and duties, which are shared out evenly, and expected_arrival, which is a year, a
    month or a day, as it was said. What the order does not say is left out: no day, vintage or place is made up.

    When the order may be on record already, nothing is written and the answer holds the `question`; `another` says that
    it is one more. A `dry_run` returns the same answer with nothing written.
    """
    lines = [_one_wine(number, fields) for number, fields in enumerate(ordered, 1)]
    if not lines:
        raise ValueError("Say which wines were ordered.")
    common, costs = _about(about)
    ordered_on = common.get("purchase_date")
    for facts, _, _ in lines:
        refuse_bought_before_the_vintage(facts.get("vintage"), ordered_on)
    bottle_count = sum(count for _, count, _ in lines)
    shared = {column: _shares(column, total, bottle_count) for column, total in costs.items()}
    with changing(lake, dry_run) as change:
        order_id = _id_of(lines, common | costs)
        if not another and (same := _may_be_the_same(change, order_id, lines, ordered_on)):
            return _ask_whether_it_is_another(same)
        if any(event["order_id"] == order_id for event in change.events.values()):
            order_id = str(uuid.uuid4())
        if ordered_on is None:
            change.say("Nobody said when it was ordered, so no day is on record.")
        added, first = [], 0
        for number, (facts, count, prices) in enumerate(lines, 1):
            _say_what_stands_here(change, facts)
            wine_id, known = _wine(change, facts, f"{order_id}/{number}")
            ids = [str(uuid.uuid5(uuid.UUID(order_id), f"{number}/{n}")) for n in range(count)]
            for n, bottle_id in enumerate(ids):
                own = {column: shares[first + n] for column, shares in shared.items()} | common
                own |= {"purchase_price_usd": prices[n]} if prices else {}
                at = _begin(change, ordered_on)
                _event(change, bottle_id, "ordered", at, wine_id=wine_id, order_id=order_id, **own)
            first += count
            added.append(_listed(change, wine_id, ids) | {"on_record_before": known})
        change.write()
    return {
        "question": None,
        "recorded": not dry_run,
        "order_id": order_id,
        "wines": added,
        "messages": change.messages,
    }


def _one_wine(number: int, fields: Mapping[str, Any]) -> tuple[Facts, int, list[float]]:
    """What an order says of one wine: the wine, how many bottles, and the price of each, or none."""
    stated = _known(fields, (*_OF_A_WINE, *wines.FIELDS), f"Wine {number}: ")
    count, price, for_all = (stated.pop(k, None) for k in _OF_A_WINE)
    if type(count) is not int or count < 1:
        raise ValueError(f"Wine {number}: bottles must say how many were ordered.")
    if price is not None and for_all is not None:
        raise ValueError(f"Wine {number}: give price for one bottle, or price_for_all, not both.")
    try:
        facts, _ = split(stated | {"price": price})
        prices = [price] * count if price is not None else _shares("price_for_all", for_all, count)
    except ValueError as e:
        raise ValueError(f"Wine {number}: {e}") from e
    if not facts.get("producer"):
        raise ValueError(f"Wine {number}: a wine needs at least a producer.")
    return facts, count, prices


def _about(fields: Mapping[str, Any], since: date | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """What was said of a whole order: what holds for each of its bottles, and what is shared out among them. `since` is
    the day of the order that is on record."""
    stated = _known(fields, _OF_AN_ORDER)
    _, common = split({"merchant": stated.get("merchant"), "purchase_date": stated.get("ordered_on")})
    common |= _expected(stated.get("expected_arrival"), common.get("purchase_date") or since)
    return common, {f"{name}_usd": stated[name] for name in ("shipping", "duties") if name in stated}


def _known(fields: Mapping[str, Any], names: Collection[str], where: str = "") -> dict[str, Any]:
    """The fields that say something, when each is one that an order has here. A value that is not kept is not repeated."""
    stated = given(fields)
    if unknown := [str(k)[:40] for k in stated if k not in names]:
        raise ValueError(f"{where}unknown: {', '.join(unknown)}. It can be {', '.join(names)}. {_NOT_KEPT}")
    return stated


def _shares(name: str, total: float | None, count: int) -> list[float]:
    """An amount shared out evenly, in whole cents. The cents left over go one each to the first bottles, so that the
    shares add up to the amount."""
    if total is None:
        return []
    try:
        cents = Decimal(str(total)) * 100
        whole = cents == cents.to_integral_value() and cents >= 0
    except InvalidOperation:
        whole = False
    if isinstance(total, bool) or not whole:
        raise ValueError(f"{name.removesuffix('_usd')} must be an amount in US dollars and whole cents.")
    each, left = divmod(int(cents), count)
    return [(each + (n < left)) / 100 for n in range(count)]


def _expected(said: str | None, ordered_on: date | None) -> dict[str, str]:
    """When an order is to arrive, checked as far as it was said."""
    if said is None:
        return {}
    try:
        date.fromisoformat(f"{said}-01-01"[:10])  # the first day it can be
    except (ValueError, TypeError):
        raise ValueError(
            "expected_arrival is a year, a month or a day: YYYY, YYYY-MM or YYYY-MM-DD."
        ) from None
    if ordered_on and said < ordered_on.isoformat()[: len(said)]:
        raise ValueError(f"expected_arrival is {said}, before the order of {ordered_on}.")
    return {"expected_arrival": said}


def _id_of(lines: Sequence[tuple[Facts, int, list[float]]], common: Mapping[str, Any]) -> str:
    """The id that this order gets: the same for the same order, also when two computers record it."""
    return str(uuid.uuid5(_ORDER_IDS, json.dumps([lines, common], sort_keys=True, default=str)))


def _may_be_the_same(
    change: Change, order_id: str, lines: Sequence[tuple[Facts, int, list[float]]], ordered_on: date | None
) -> list[dict[str, Any]]:
    """The orders on record that this may be: of one of its wines, and not known to be of another day."""
    day = ordered_on and ordered_on.isoformat()
    found = {
        bottle["order_id"]
        for bottle in change.bottles.values()
        if bottle["order_id"]
        and (None in (day, bottle["purchase_date"]) or day == bottle["purchase_date"])
        and (
            bottle["order_id"] == order_id
            or any(cellar.may_hold(change, facts, bottle) for facts, _, _ in lines)
        )
    }
    return [order for order in _orders(change, change.bottles.values()) if order["order_id"] in found]


def _ask_whether_it_is_another(same: list[dict[str, Any]]) -> dict[str, Any]:
    which = "; ".join(
        f"{sum(len(wine['bottle_ids']) for wine in order['wines'])} bottles"
        f" from {order['merchant'] or 'a shop nobody named'}, {order['ordered_on'] or 'on a day nobody named'}"
        for order in same
    )
    return {
        "question": f"An order of this wine is on record already ({which}). Is this the same one, or another?",
        "recorded": False,
        "order_id": None,
        "orders": same,
        "messages": [
            "Nothing was recorded: ask the person. If it is one more order, send it again with another."
        ],
    }


def _say_what_stands_here(change: Change, facts: Facts) -> None:
    """Before there were orders, what was ordered had to be entered as if it were here."""
    here = [
        b["bottle_id"]
        for b in change.bottles.values()
        if b["status"] == "in_cellar" and not b["order_id"] and cellar.may_hold(change, facts, b)
    ]
    if here:
        change.say(
            f"{len(here)} in the cellar may be of {wines.name(facts)} too ({', '.join(here)}). If they were entered for this"
            " order and have not come, take them back with take_back_bottle."
        )


def _wine(change: Change, facts: Facts, line: str) -> tuple[str, bool]:
    """The wine on record that was ordered, or a new one. An order adds what nobody stated, and changes nothing."""
    identity = wines.identify(facts, change.wines, change.names_before)
    before = change.wines.get(identity.wine_id, {})
    new = {k: v for k, v in facts.items() if before.get(k) in (None, [])}
    if other := [f for f in facts if f not in new and wines.unlike(f, facts, before)]:
        said = ", ".join(f"{f} {wines.worded(f, facts[f])}" for f in other)
        change.say(f"The order says {said}, otherwise than the record, which was left as it is.")
    if new:
        record_id = str(uuid.uuid5(_ORDER_IDS, line))
        change.state(identity.wine_id, "order", record_id=record_id, **new)
    if wines.lacks_a_year(change.wines[identity.wine_id]):
        change.say(f"The order names no vintage of {wines.name(facts)}, so none is on record.")
    return identity.wine_id, identity.known


# --- what became of it ----------------------------------------------------------------------------------------------


def record_arrival(
    lake: Lake,
    bottle_ids: Collection[str],
    *,
    arrived_on: date | None = None,
    broken: Collection[str] = (),
    instead: Mapping[str, Any] | None = None,
    storage_unit: str | None = None,
    rack_slot: str | None = None,
    storage_temp_c: float | None = None,
) -> dict[str, Any]:
    """Record that bottles on order arrived. Those that are not named stay on order.

    `bottle_ids` came whole and are in the cellar now, `broken` came broken and never are. `arrived_on` is the day the
    person named, if any. `instead` says what came in place of what was ordered, such as {"vintage": 2021}, for all of
    `bottle_ids`: where only some differ, record those by themselves. The place is null until somebody says it.
    """
    _, place = split({"storage_unit": storage_unit, "rack_slot": rack_slot, "storage_temp_c": storage_temp_c})
    facts, details = split(instead or {})
    if details:
        raise ValueError(f"instead is about the wine that came, not {', '.join(details)}.")
    if not bottle_ids and (facts or place):
        raise ValueError("Say which bottles came whole: a place and another wine are for those.")
    if "rack_slot" in place and len(bottle_ids) > 1:
        raise ValueError("rack_slot is for one bottle: set it per bottle with update_bottle.")
    with changing(lake) as change:
        came = _on_order(change, [*bottle_ids, *broken], arrived_on, "arrived_on")
        if facts and len({bottle["wine_id"] for bottle in came[: len(bottle_ids)]}) > 1:
            raise ValueError(
                "instead holds for bottles of one wine: record the arrival of each wine by itself."
            )
        at = _begin(change, arrived_on)
        for bottle in came[: len(bottle_ids)]:
            about = {k: bottle[k] for k in ("wine_id", "order_id")}
            _event(change, bottle["bottle_id"], _ARRIVED, at, **about, **place)
        for bottle in came[len(bottle_ids) :]:
            _event(change, bottle["bottle_id"], "arrived_broken", at, order_id=bottle["order_id"])
        if facts:
            _record_what_came(change, came[: len(bottle_ids)], facts)
        if at is None:
            change.say("Nobody said when it arrived, so no day is on record.")
        change.replay()
        _say_what_is_still_to_come(change, {bottle["order_id"] for bottle in came})
        change.write()
    return _now(change, [bottle["bottle_id"] for bottle in came])


def _record_what_came(change: Change, came: Sequence[Mapping[str, Any]], facts: Facts) -> None:
    """Another wine than was ordered is a line beside the arrival, written now: so it holds over what was corrected while
    the bottle was on order, whatever day the arrival has."""
    was = came[0]["wine_id"]
    wine_id = cellar.another_wine(change, came[0], facts)
    if wine_id == was:
        raise ValueError("instead says what was ordered: leave it out when that is what came.")
    for bottle in came:
        event_id = _event_id(bottle["bottle_id"], _OTHERWISE)
        change.event(bottle["bottle_id"], "corrected", event_id=event_id, wine_id=wine_id)
    change.say(f"Recorded as {wine_id}, in place of {was}, which was ordered.")


def _say_what_is_still_to_come(change: Change, order_ids: Collection[str]) -> None:
    if left := [b for b in change.bottles.values() if _is_on_order(b) and b["order_id"] in order_ids]:
        change.say(
            f"{len(left)} more of the order are still on order. If they will not come, record that with cancel_order."
        )


def cancel_order(
    lake: Lake, order_id: str, *, bottle_ids: Collection[str] | None = None, cancelled_on: date | None = None
) -> dict[str, Any]:
    """Record that an order was cancelled: the `bottle_ids` named, or all that is still on order of it. Their shares of
    shipping and duties stay on record; what the shop settled otherwise is for correct_order."""
    with changing(lake) as change:
        still = [b["bottle_id"] for b in _of(change, order_id) if _is_on_order(b)]
        if other := set(bottle_ids or ()) - set(still):
            raise ValueError(f"Not on order with {order_id}: {', '.join(sorted(other))}.")
        named = still if bottle_ids is None else bottle_ids
        at = _begin(change, cancelled_on)
        for bottle in _on_order(change, named, cancelled_on, "cancelled_on"):
            _event(change, bottle["bottle_id"], "cancelled", at, order_id=order_id)
        if at is None:
            change.say("Nobody said when it was cancelled, so no day is on record.")
        change.replay()
        _say_what_is_still_to_come(change, [order_id])
        change.write()
    return _now(change, list(named))


def correct_order(lake: Lake, order_id: str, **about: Any) -> dict[str, Any]:
    """Record what was wrong or missing about an order, for all its bottles, such as duties that were billed later:
    `about` is that of add_order. Only what is given changes. A cost is shared out anew, among the bottles that were not
    cancelled."""
    with changing(lake) as change:
        order = _of(change, order_id)
        known = min((b["purchase_date"] for b in order if b["purchase_date"]), default=None)
        common, costs = _about(about, date.fromisoformat(known) if known else None)
        paid = [b["bottle_id"] for b in order if b["status"] != "cancelled"] or [
            b["bottle_id"] for b in order
        ]
        shared = {
            column: dict(zip(paid, _shares(column, total, len(paid)), strict=True))
            for column, total in costs.items()
        }
        if not common and not shared:
            raise ValueError("Say what to correct.")
        for bottle in order:
            own = {column: shares.get(bottle["bottle_id"], 0.0) for column, shares in shared.items()}
            change.event(bottle["bottle_id"], "corrected", **common, **own)
        if ordered_on := common.get("purchase_date"):
            for event in _events(change, [b["bottle_id"] for b in order], "ordered"):
                _refuse_after_it_ended(change, event["bottle_id"], ordered_on)
                change.again(EVENTS, event, occurred_at=_begin(change, ordered_on), purchase_date=ordered_on)
        change.write()
    return _now(change, [bottle["bottle_id"] for bottle in order])


def _refuse_after_it_ended(change: Change, bottle_id: str, ordered_on: date) -> None:
    ends = [e["occurred_at"] for kind in _ENDS for e in _events(change, [bottle_id], kind)]
    if any(at and datetime.fromisoformat(at) < settings.start_of(ordered_on) for at in ends):
        raise ValueError(f"ordered_on is {ordered_on}, after the day it arrived or was cancelled.")


# --- what was wrong --------------------------------------------------------------------------------------------------


def take_back(
    lake: Lake, bottle_ids: Collection[str], what: str, *, confirmed: bool = False
) -> dict[str, Any]:
    """Record that a step was entered by mistake: `what` is "ordered", "acquired" for the arrival, "arrived_broken" or
    "cancelled". The bottles are then as they were without it. Until the person `confirmed` it, nothing is written, and
    the answer is what to ask them.

    An arrival or a cancellation can be recorded again. A bottle that was never "ordered" leaves the record, and
    mistakes.bring_back_bottle undoes that.
    """
    if what not in _TAKEN_BACK:
        raise ValueError(f"what must be one of {', '.join(_TAKEN_BACK)}, not {str(what)[:60]!r}")
    named = list(dict.fromkeys(bottle_ids))
    if not named:
        raise ValueError("Say which bottles.")
    with changing(lake, dry_run=not confirmed) as change:
        for bottle in map(change.bottle, named):
            _refuse_to_take_back(change, bottle, what)
        if not confirmed:
            asked = _TAKEN_BACK[what]
            change.say("Nothing was recorded: ask the person, then send it again with confirmed.")
            return _now(change, named) | {"question": asked, "recorded": False}
        for bottle_id in named:
            if what == "ordered":
                change.event(bottle_id, MISTAKE)
                continue
            for event in _what_goes_with(change, bottle_id, what):
                at = datetime.fromisoformat(event["occurred_at"]) if event["occurred_at"] else change.now
                change.event(bottle_id, "corrected", event_id=event["event_id"], occurred_at=at)
        change.write()
    return _now(change, named)


def _refuse_to_take_back(change: Change, bottle: Mapping[str, Any], what: str) -> None:
    bottle_id = bottle["bottle_id"]
    if not bottle["order_id"] or not _events(change, [bottle_id], what):
        raise ValueError(
            f"The bottle {bottle_id} is not on record as {what.replace('_', ' ')} with an order."
        )
    if what == "ordered" and bottle["status"] not in NEVER_HERE:
        raise ValueError(
            f"The bottle {bottle_id} arrived. If it never did, take back that it was acquired; if there never was such a"
            " bottle, use take_back_bottle."
        )
    if what == _ARRIVED and any(_events(change, [bottle_id], kind) for kind in TASTINGS):
        raise ValueError(
            f"The bottle {bottle_id} is on record as opened or gone, so it did arrive. If there never was such a bottle,"
            " use take_back_bottle."
        )


def _what_goes_with(change: Change, bottle_id: str, what: str) -> list[dict[str, Any]]:
    """The events of a step. An arrival takes along what came otherwise than ordered, and where the bottle was put."""
    found = _events(change, [bottle_id], what)
    if what == _ARRIVED:
        otherwise = change.events.get(_event_id(bottle_id, _OTHERWISE))
        found += [*([otherwise] if otherwise else []), *_events(change, [bottle_id], "moved")]
    return found


# --- what is on order -----------------------------------------------------------------------------------------------


def on_order(lake: Lake) -> list[dict[str, Any]]:
    """What was ordered and is not here yet, order by order, the oldest first, with the bottle_ids by wine."""
    change = Change(lake, dry_run=True)
    return _orders(change, filter(_is_on_order, change.bottles.values()))


def _orders(change: Change, found: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    orders: dict[str, dict[str, Any]] = {}
    for bottle in sorted(
        found, key=lambda b: (b["purchase_date"] or "", b["order_id"] or "", b["bottle_id"])
    ):
        if bottle["order_id"]:
            about = {"order_id": bottle["order_id"], "ordered_on": bottle["purchase_date"]}
            about |= {k: bottle[k] for k in ("merchant", "expected_arrival")}
            order = orders.setdefault(bottle["order_id"], about | {"wines": {}})
            order["wines"].setdefault(bottle["wine_id"], []).append(bottle["bottle_id"])
    return [
        order | {"wines": [_listed(change, wine_id, ids) for wine_id, ids in order["wines"].items()]}
        for order in orders.values()
    ]


def _listed(change: Change, wine_id: str, bottle_ids: list[str]) -> dict[str, Any]:
    name = wines.name(change.wines.get(wine_id, {}), wine_id)
    return {"wine_id": wine_id, "name": name, "bottles": len(bottle_ids), "bottle_ids": bottle_ids}


# --- shared ---------------------------------------------------------------------------------------------------------


def _event_id(bottle_id: str, step: str) -> str:
    """One step of one bottle has one id, so that two computers that record the same arrival record one."""
    return str(uuid.uuid5(uuid.UUID(bottle_id), step))


def _event(change: Change, bottle_id: str, kind: str, at: datetime | None, **fields: Any) -> None:
    change.event(bottle_id, kind, event_id=_event_id(bottle_id, kind), occurred_at=at, **fields)


def _events(change: Change, bottle_ids: Collection[str], kind: str) -> list[dict[str, Any]]:
    return [e for e in change.events.values() if e["bottle_id"] in bottle_ids and e["event_type"] == kind]


def _is_on_order(bottle: Mapping[str, Any]) -> bool:
    return bottle["status"] == "on_order"


def _of(change: Change, order_id: str) -> list[dict[str, Any]]:
    found = [bottle for bottle in change.bottles.values() if order_id and bottle["order_id"] == order_id]
    if not found:
        raise ValueError(f"There is no order {str(order_id)[:60]!r} on record.")
    return found


def _on_order(
    change: Change, bottle_ids: Collection[str], day: date | None, name: str
) -> list[dict[str, Any]]:
    """The bottles named, each once and on order, and the `day` not before they were ordered nor still to come."""
    if not bottle_ids or len(set(bottle_ids)) < len(bottle_ids):
        raise ValueError("Name the bottles, each of them once.")
    found = [change.bottle(bottle_id) for bottle_id in bottle_ids]
    if other := [f"{b['bottle_id']} ({b['status'].replace('_', ' ')})" for b in found if not _is_on_order(b)]:
        raise ValueError(f"Not on order: {', '.join(other)}.")
    # Where the owner is, the day may already be the next one.
    if day and day > change.now.date() + timedelta(days=1):
        raise ValueError(f"{name} is in the future")
    since = min((b["purchase_date"] for b in found if b["purchase_date"]), default=None)
    if day and since and day.isoformat() < since:
        raise ValueError(f"{name} is {day}, before the order of {since}.")
    return found


def _begin(change: Change, day: date | None) -> datetime | None:
    """A day as the time of an event: where it begins, and nobody's guess when there is none."""
    return min(settings.start_of(day), change.now) if day else None


def _now(change: Change, bottle_ids: Sequence[str]) -> dict[str, Any]:
    """What to answer: how the bottles are on record now."""
    now = bottles(change.lake)
    return {
        "question": None,
        "recorded": True,
        "bottles": {i: now[i]["status"] if i in now else None for i in bottle_ids},
        "messages": change.messages,
    }
