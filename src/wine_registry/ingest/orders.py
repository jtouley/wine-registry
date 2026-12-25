"""Wine that was bought and is not here yet: the order, what became of it, and what was wrong on record.

An order is what its bottles have in common: an `order_id` of our own, on the `ordered` event of each. What is kept of it
is the wines, the shop, the day and the money. There is no field for the shop's order number, an address or a payment
detail, and a name that is no field is refused. The arrival is the `acquired` event of a bottle, a cancellation its
`cancelled` event. Nothing is edited: what was wrong is written again under its event_id, as one that states nothing.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .. import settings
from ..lake import Lake
from . import cellar, naming, wines
from .change import EVENTS, HERE, MISTAKE, NEVER_HERE, TASTINGS, Change, as_kept, changing
from .fields import given, refuse_bought_before_the_vintage, split
from .wines import Facts

_ORDER_IDS = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/jtouley/wine-registry/orders")
_OF_A_WINE = ("bottles", "price", "price_for_all")
_OF_AN_ORDER = ("merchant", "ordered_on", "shipping", "duties", "expected_arrival")
_NOT_KEPT = "An order number, an address and payment details are not kept, and there is no field for them."
_ARRIVED = "acquired"
_CAME = (_ARRIVED, "arrived_broken")
_ENDS = (*_CAME, "cancelled")  # what can become of an order
_WHERE = "Where were the bottles put? Give place_bottles their bottle_ids and the storage unit."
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
    besides: int | None = None,
    dry_run: bool = False,
    **about: Any,
) -> dict[str, Any]:
    """Record wine that was ordered and is not here yet, from what the order says and the person confirmed.

    Each of `ordered` is one wine: fields of raw_wine_records, `bottles` (how many), and the price in US dollars, as
    `price` of one bottle or `price_for_all` of them, such as of a case. `about` holds for the whole order: the merchant,
    ordered_on (a date), shipping and duties, which are shared out evenly, and expected_arrival, which is a year, a
    month or a day, as it was said. What the order does not say is left out: no day, vintage or place is made up.

    When the order may be on record already, nothing is written and the answer holds the `question`. That it is one more is
    said with `besides`: how many of them are `on_record`, as the answer has it. So the same call sent again adds nothing:
    there is one more by then. A `dry_run` returns the same answer with nothing written.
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
        same = _may_be_the_same(change, order_id, lines, ordered_on)
        if same and not _are_known(besides, same):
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
                at = _begin(ordered_on)
                _event(change, bottle_id, "ordered", at, wine_id=wine_id, order_id=order_id, **own)
            first += count
            added.append(_listed(change, wine_id, ids) | {"on_record_before": known})
        change.write()
    return {
        "question": None,
        "recorded": not dry_run,
        "is_new": True,
        "order_id": order_id,
        "wines": added,
        "messages": change.messages,
    }


def _one_wine(number: int, fields: Mapping[str, Any]) -> tuple[Facts, int, list[float]]:
    """What an order says of one wine: the wine, how many bottles, and the price of each, or none."""
    stated = known_fields(fields, (*_OF_A_WINE, *wines.FIELDS), f"Wine {number}: ")
    count, price, for_all = (stated.pop(k, None) for k in _OF_A_WINE)
    if type(count) is not int or count < 1:
        raise ValueError(f"Wine {number}: bottles must say how many were ordered.")
    if price is not None and for_all is not None:
        raise ValueError(f"Wine {number}: give price for one bottle, or price_for_all, not both.")
    try:
        facts, _ = split(stated | {"price": price})
        prices = _shares("price", price, 1) * count or _shares("price_for_all", for_all, count)
    except ValueError as e:
        raise ValueError(f"Wine {number}: {e}") from e
    if not facts.get("producer"):
        raise ValueError(f"Wine {number}: a wine needs at least a producer.")
    return facts, count, prices


def _about(fields: Mapping[str, Any], since: date | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """What was said of a whole order: what holds for each of its bottles, and what is shared out among them. `since` is
    the day of the order that is on record."""
    stated = known_fields(fields, _OF_AN_ORDER)
    ordered_on = _day(stated.get("ordered_on"), "ordered_on")
    _, common = split({"merchant": stated.get("merchant"), "purchase_date": ordered_on})
    common |= _expected(stated.get("expected_arrival"), common.get("purchase_date") or since)
    return common, {f"{name}_usd": stated[name] for name in ("shipping", "duties") if name in stated}


def known_fields(fields: Mapping[str, Any], names: Collection[str], where: str = "") -> dict[str, Any]:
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


def _expected(stated: date | str | int | None, ordered_on: date | None) -> dict[str, str]:
    """When an order is to arrive, checked as far as it was said."""
    if stated is None:
        return {}
    said = str(stated)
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
        "is_new": False,
        "order_id": None,
        "orders": same,
        "on_record": len(same),
        "messages": [
            f"Nothing was recorded: ask the person. If it is one more order, send it again with besides={len(same)}."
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
    new = wines.not_on_record(facts, before, change.about(identity.wine_id))
    if left_out := wines.shares_left_out(facts, new, before):
        change.say(left_out)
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


@dataclass(frozen=True)
class _Meant:
    """Which bottles are meant, as a person says it: of an order or a wine, so many or all that is still on order, and
    the day, if any was named. `besides` says that they are more than those that may be the same: how many these are.
    `shown` are the bottles that the person said yes to, when they were asked: no others will do."""

    order_id: str | None
    wine_id: str | None
    bottles: int | None
    day: date | None
    besides: int | None
    shown: Collection[str] | None

    def fits(self, bottle: Mapping[str, Any], ends: Iterable[Mapping[str, Any]]) -> bool:
        """Also by the wine that was ordered, when another one came."""
        same_wine = self.wine_id in (None, bottle["wine_id"], *(event["wine_id"] for event in ends))
        return bool(bottle["order_id"]) and self.order_id in (None, bottle["order_id"]) and same_wine


def record_arrival(
    lake: Lake,
    *,
    order_id: str | None = None,
    wine_id: str | None = None,
    bottles: int | None = None,
    broken: int = 0,
    arrived_on: date | str | None = None,
    instead: Mapping[str, Any] | None = None,
    storage_unit: str | None = None,
    rack_slot: str | None = None,
    storage_temp_c: float | str | None = None,
    besides: int | None = None,
    shown: Collection[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Record that wine on order arrived. What did not come stays on order.

    `bottles` is how many came, or None for all that is on order: of the `order_id`, of the `wine_id`, or of the only
    order there is. When two orders fit, nothing is written and the answer holds the `question`. `broken` of them came
    broken and never are in the cellar. `arrived_on` is the day the person named, if any. `instead` says what came in
    place of what was ordered, such as {"vintage": 2021}; where only some differ, record those by themselves.

    When as many are on record already, for that day or where one of the two has no day, this may be the same arrival told
    again: it adds nothing and is asked about. `besides` says that these are more, as in add_order. The answer asks where
    the bottles were put, when nobody said: place_bottles takes that. A `dry_run` returns the same answer with nothing
    written; with its bottles as `shown`, no others are recorded in their place.
    """
    _, place = split({"storage_unit": storage_unit, "rack_slot": rack_slot, "storage_temp_c": storage_temp_c})
    facts, details = split(instead or {})
    if details:
        raise ValueError(f"instead is about the wine that came, not {', '.join(details)}.")
    day = _day(arrived_on, "arrived_on")
    with changing(lake, dry_run) as change:
        at = _begin(day)
        meant = _Meant(order_id, wine_id, bottles, day, besides, shown)
        came, answer = _those(change, meant, _CAME)
        if answer:
            return _say_what_differs(change, answer, broken, place, facts)
        before = _of_the_same_orders(change, came, _CAME)
        whole = _those_that_came_whole(came, broken, place, facts)
        _refuse_before_the_order(came, day, "arrived_on")
        for bottle in whole:
            about = {k: bottle[k] for k in ("wine_id", "order_id")}
            _event(change, bottle["bottle_id"], _ARRIVED, at, **about, **place)
        for bottle in came[len(whole) :]:
            _event(change, bottle["bottle_id"], "arrived_broken", at, order_id=bottle["order_id"])
        if facts:
            _record_what_came(change, whole, facts)
        if at is None:
            change.say("Nobody said when it arrived, so no day is on record.")
        change.replay()
        _say_what_is_still_to_come(change, {bottle["order_id"] for bottle in came})
        change.write()
    question = f"{_WHERE} {naming.listed(lake)}" if whole and "storage_unit" not in place else None
    answer = _now(change, [bottle["bottle_id"] for bottle in came])
    return answer | {"question": question, "came_before": before}


def _those_that_came_whole(
    came: Sequence[dict[str, Any]], broken: int, place: Mapping[str, Any], facts: Facts
) -> Sequence[dict[str, Any]]:
    """The bottles that go into the cellar, when what was said of them can hold for them."""
    if type(broken) is not int or not 0 <= broken <= len(came):
        raise ValueError(f"broken says how many of the {len(came)} that came were broken.")
    whole = came[: len(came) - broken]
    if not whole and (facts or place):
        raise ValueError("All came broken: a place and another wine are for bottles that came whole.")
    if "rack_slot" in place and len(whole) > 1:
        raise ValueError("rack_slot is for one bottle: set it per bottle with update_bottle.")
    if facts and len({bottle["wine_id"] for bottle in whole}) > 1:
        raise ValueError("instead holds for bottles of one wine: record the arrival of each wine by itself.")
    return whole


def _those(
    change: Change, meant: _Meant, kinds: Collection[str]
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The bottles on order that are meant, or else what to answer: that this is on record already, or which it is."""
    if meant.bottles is not None and (type(meant.bottles) is not int or meant.bottles < 1):
        raise ValueError("bottles must say how many.")
    ends = _ends(change)
    known = [bottle for i, bottle in change.bottles.items() if meant.fits(bottle, ends[i])]
    if not known:
        raise ValueError("Nothing is on record as ordered under that order_id or wine_id.")
    waiting = [bottle for bottle in known if _is_on_order(bottle)]
    ended = {b["bottle_id"]: [e for e in ends[b["bottle_id"]] if e["event_type"] in kinds] for b in known}
    same = _told_before(change, ended, waiting, meant.day)
    if same and len(same) >= (meant.bottles or 1) and not _are_known(meant.besides, same):
        return [], _already(change, same, meant.day, len(waiting))
    if not waiting:
        said = ", ".join(sorted({bottle["status"].replace("_", " ") for bottle in known}))
        then = "If there is more, it was not on that order." if same else "If that is wrong, use take_back."
        raise ValueError(f"None of it is on order any more ({said}). {then}")
    picked, answer = _pick(change, waiting, meant.bottles, len(same), last="cancelled" in kinds)
    if meant.shown is not None and {bottle["bottle_id"] for bottle in picked} != {*meant.shown}:
        raise ValueError(
            "Nothing was written: something else was recorded meanwhile, so these are not the bottles that were shown."
        )
    return picked, answer


def _ends(change: Change) -> dict[str, list[dict[str, Any]]]:
    """What became of each bottle that was ordered: that it came, came broken or was cancelled."""
    ends: dict[str, list[dict[str, Any]]] = {bottle_id: [] for bottle_id in change.bottles}
    for event in change.events.values():
        if event["event_type"] in _ENDS and event["bottle_id"] in ends:
            ends[event["bottle_id"]].append(event)
    return ends


def _told_before(
    change: Change,
    ended: Mapping[str, Sequence[dict[str, Any]]],
    waiting: Iterable[Mapping[str, Any]],
    day: date | None,
) -> list[dict[str, Any]]:
    """The events on record, one for each bottle, that this may be told again of. While something is still to come, an
    order that is done with is one of them only on the day on which that was recorded: later "it came" is said of what
    is still to come. When nothing is, it is said of the last order there was."""
    each = {i: events for i, events in ended.items() if events}
    of = {i: change.bottles[i]["order_id"] for i in each}
    if to_come := {bottle["order_id"] for bottle in waiting}:
        today = settings.day_of(settings.utcnow())
        each = {
            i: [e for e in events if of[i] in to_come or settings.day_of(_recorded(e)) == today]
            for i, events in each.items()
        }
    found = [next((e for e in events if _may_be_of(e, day)), None) for events in each.values()]
    same = [event for event in found if event]
    if to_come or not each or (day and same):
        return same
    last = max((e for events in each.values() for e in events), key=lambda e: str(e["recorded_at"]))
    return [events[0] for i, events in each.items() if of[i] == of[last["bottle_id"]]]


def _may_be_of(event: Mapping[str, Any], day: date | None) -> bool:
    """Whether an event may be what happened on that day, or on one that nobody named. What was on record before the day
    is something else."""
    if day is None:
        return True
    if event["occurred_at"] is None:
        return day <= settings.day_of(_recorded(event))
    # On a computer that goes by another zone the day began at another time, within half a day of when it does in UTC.
    at, midnight = datetime.fromisoformat(event["occurred_at"]), datetime.combine(day, time())
    return at == _begin(day) or abs(at - midnight) <= timedelta(hours=12)


def _recorded(event: Mapping[str, Any]) -> datetime:
    return datetime.fromisoformat(event["recorded_at"])


def _of_the_same_orders(change: Change, bottles: Iterable[Mapping[str, Any]], kinds: Collection[str]) -> int:
    """How many bottles of these orders had that happen to them before."""
    order_ids = {bottle["order_id"] for bottle in bottles}
    its = {i for i, bottle in change.bottles.items() if bottle["order_id"] in order_ids}
    return len({event["bottle_id"] for kind in kinds for event in _events(change, its, kind)})


def _are_known(besides: int | None, same: Collection[Any]) -> bool:
    """Does the caller know what is on record, and mean more than that? A call that is sent again counts too few."""
    return type(besides) is int and besides == len(same)


def _pick(
    change: Change, waiting: Sequence[dict[str, Any]], number: int | None, before: int, last: bool
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """So many of the bottles on order, or the question which order or wine it is.

    Any will do: they are alike, but for their shares of the costs, which each of them keeps. What arrives is taken from
    one end and what is cancelled from the other, so that two computers that record one each do not name the same."""
    left = Counter(bottle["order_id"] for bottle in waiting)
    if number and number > max(left.values()):
        there = f" {before} are on record already: say how many it is besides those." if before else ""
        raise ValueError(
            f"It is said of {number} bottles, and no order has more than {max(left.values())} to come.{there} Record each"
            " order by itself."
        )
    enough = [bottle for bottle in waiting if left[bottle["order_id"]] >= (number or 1)]
    if len({bottle["order_id"] for bottle in enough}) > 1:
        return [], _which(change, enough, "order_id", "More than one order fits. Which one is it?")
    if number not in (None, len(enough)) and len({bottle["wine_id"] for bottle in enough}) > 1:
        return [], _which(change, enough, "wine_id", "The order is of more than one wine. Which one is it?")
    enough.sort(key=lambda bottle: bottle["bottle_id"], reverse=last)
    return enough[:number], None


def _which(change: Change, fitting: Iterable[Mapping[str, Any]], name: str, question: str) -> dict[str, Any]:
    change.say(f"Nothing was recorded: ask the person, then send it again with the {name}.")
    return _now(change, []) | {"question": question, "orders": _orders(change, fitting)}


def _already(
    change: Change, same: Sequence[Mapping[str, Any]], day: date | None, to_come: int
) -> dict[str, Any]:
    """The same said twice adds nothing. It is asked about while there are bottles that it could be said of anew."""
    count, was = len(same), "cancelled" if same[0]["event_type"] == "cancelled" else "arrived"
    known = f"{'1 bottle is' if count == 1 else f'{count} bottles are'} already on record as {was}, {_days_of(same)}"
    change.say(f"{known}, so nothing was added.")
    answer = _now(change, [event["bottle_id"] for event in same]) | {"on_record": count, "not_recorded": []}
    if day and not any(_may_be_of(event, day) for event in same if event["occurred_at"]):
        answer["not_recorded"] = [
            f"The day {day} was not recorded for them: one can't be added or changed yet."
        ]
    if to_come:
        change.say(f"If the person says that it is about more, send it again with besides={count}.")
        more = "were more cancelled" if was == "cancelled" else "did more come"
        answer["question"] = (
            f"{known}, and {to_come} {'is' if to_come == 1 else 'are'} still on order. Is this about"
            f" {'that one' if count == 1 else f'those {count}'}, or {more}?"
        )
    change.messages += answer["not_recorded"]
    return answer


def _days_of(events: Iterable[Mapping[str, Any]]) -> str:
    said = {
        f"on {settings.day_of(datetime.fromisoformat(at))}" if at else "without a day"
        for at in (event["occurred_at"] for event in events)
    }
    return " and ".join(sorted(said))


def _say_what_differs(
    change: Change, answer: dict[str, Any], broken: int, place: Mapping[str, Any], facts: Facts
) -> dict[str, Any]:
    """What was said with an arrival that is on record already, and is not on record: nothing is dropped in silence."""
    if "on_record" not in answer:
        return answer
    here = [change.bottles[i] for i, status in answer["bottles"].items() if status in HERE]
    of = [change.wines.get(bottle["wine_id"], {}) for bottle in here]
    differs = []
    if broken > list(answer["bottles"].values()).count("arrived_broken"):
        differs.append(
            f"That {broken} came broken was not recorded: take the arrival back, and record it again."
        )
    if any(bottle[k] != v for bottle in here for k, v in place.items()):
        differs.append("The place was not recorded for them: place_bottles does that, with their bottle_ids.")
    if any(wine.get(f) in (None, []) or wines.unlike(f, facts, wine) for wine in of for f in facts):
        differs.append("Another wine was not recorded for them: take the arrival back, and record it again.")
    change.messages += differs
    return answer | {"not_recorded": answer["not_recorded"] + differs}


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


def place_bottles(
    lake: Lake,
    bottle_ids: Collection[str],
    *,
    storage_unit: str,
    storage_temp_c: float | str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Record where several bottles of the cellar were put, such as a case that arrived. A `dry_run` returns the same
    answer with nothing written."""
    _, place = split({"storage_unit": storage_unit, "storage_temp_c": storage_temp_c})
    if "storage_unit" not in place or not bottle_ids:
        raise ValueError("Say which bottles, and in which storage_unit they are.")
    with changing(lake, dry_run) as change:
        found = [change.bottle(bottle_id) for bottle_id in dict.fromkeys(bottle_ids)]
        gone = [
            f"{b['bottle_id']} ({b['status'].replace('_', ' ')})" for b in found if b["status"] not in HERE
        ]
        if gone:
            raise ValueError(f"Not in the cellar: {', '.join(gone)}.")
        elsewhere = [bottle for bottle in found if any(bottle[k] != v for k, v in place.items())]
        for bottle in elsewhere:
            change.event(bottle["bottle_id"], "moved", **place)
        if there := len(found) - len(elsewhere):
            change.say(f"{there} of the {len(found)} are on record there already.")
        change.write()
    return _now(change, [bottle["bottle_id"] for bottle in found])


def cancel_order(
    lake: Lake,
    *,
    order_id: str | None = None,
    wine_id: str | None = None,
    bottles: int | None = None,
    shown: Collection[str] | None = None,
    cancelled_on: date | str | None = None,
    besides: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Record that an order was cancelled, or so many `bottles` of it, told as in record_arrival. Their shares of
    shipping and duties stay on record; what the shop settled otherwise is for correct_order."""
    day = _day(cancelled_on, "cancelled_on")
    with changing(lake, dry_run) as change:
        at = _begin(day)
        meant = _Meant(order_id, wine_id, bottles, day, besides, shown)
        named, answer = _those(change, meant, ("cancelled",))
        if answer:
            return answer
        _refuse_before_the_order(named, day, "cancelled_on")
        for bottle in named:
            _event(change, bottle["bottle_id"], "cancelled", at, order_id=bottle["order_id"])
        if at is None:
            change.say("Nobody said when it was cancelled, so no day is on record.")
        change.replay()
        _say_what_is_still_to_come(change, {bottle["order_id"] for bottle in named})
        change.write()
    return _now(change, [bottle["bottle_id"] for bottle in named])


def correct_order(lake: Lake, order_id: str, *, dry_run: bool = False, **about: Any) -> dict[str, Any]:
    """Record what was wrong or missing about an order, for all its bottles, such as duties that were billed later:
    `about` is that of add_order. Only what is given changes. A cost is shared out anew, among the bottles that were not
    cancelled. A `dry_run` returns the same answer with nothing written."""
    with changing(lake, dry_run) as change:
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
        for column, total in costs.items():
            change.say(
                f"{total} US dollars of {column.removesuffix('_usd')} are shared by {len(paid)} bottles."
            )
        for bottle in order:
            own = {column: shares.get(bottle["bottle_id"], 0.0) for column, shares in shared.items()}
            change.event(bottle["bottle_id"], "corrected", **common, **own)
        if ordered_on := common.get("purchase_date"):
            for event in _events(change, [b["bottle_id"] for b in order], "ordered"):
                _refuse_after_it_ended(change, event["bottle_id"], ordered_on)
                change.again(EVENTS, event, occurred_at=_begin(ordered_on), purchase_date=ordered_on)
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
            return _now(change, named) | {"question": asked}
        for bottle_id in named:
            if what == "ordered":
                change.event(bottle_id, MISTAKE)
                continue
            for event in _what_goes_with(change, bottle_id, what):
                at = datetime.fromisoformat(event["occurred_at"]) if event["occurred_at"] else change.now
                change.event(bottle_id, "corrected", event_id=event["event_id"], occurred_at=at)
            if what == _ARRIVED:
                _unlink_photos(change, bottle_id)
        if what == _ARRIVED:
            _say_what_stays_corrected(change, named)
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


def _say_what_stays_corrected(change: Change, bottle_ids: Collection[str]) -> None:
    """A wine that was put right by itself may have been wrong on the order, so that is kept, and said."""
    change.replay()
    now = {
        e["wine_id"]: change.bottles[e["bottle_id"]]["wine_id"]
        for e in _events(change, bottle_ids, "ordered")
    }
    for ordered, corrected in now.items():
        if corrected != ordered:
            change.say(
                f"Ordered as {ordered}, and on order as {corrected} now, as it was corrected. If that was said of what came,"
                " correct it again with update_bottle."
            )


def _unlink_photos(change: Change, bottle_id: str) -> None:
    """A bottle that has not come is on no photo. When the photo of its label comes again, it is asked which one it is."""
    done = {line["event_id"] for line in change.lines[EVENTS]}
    for event in [*change.events.values()]:
        if event["bottle_id"] == bottle_id and event["photo_sha256"] and event["event_id"] not in done:
            change.again(EVENTS, event, photo_sha256=None, photo_label=None)


# --- what is on order -----------------------------------------------------------------------------------------------


def on_order(lake: Lake) -> dict[str, Any]:
    """What was ordered and is not here yet: a line for each wine to tell the person, in `messages`, and the `orders`,
    the oldest first, with the bottle_ids by wine. None of these bottles is in the cellar."""
    change = Change(lake, dry_run=True)
    orders = _orders(change, filter(_is_on_order, change.bottles.values()))
    by_wine: dict[str, list[tuple[dict[str, Any], str | None]]] = {}
    for order in orders:
        for wine in order["wines"]:
            by_wine.setdefault(wine["wine_id"], []).append((wine, order["ordered_on"]))
    said = []
    for found in by_wine.values():
        count = sum(wine["bottles"] for wine, _ in found)
        since = " and ".join(
            sorted({f"since {day}" if day else "since a day nobody named" for _, day in found})
        )
        said.append(f"{count} bottle{'' if count == 1 else 's'} of {found[0][0]['name']} on order {since}.")
    return {"orders": orders, "messages": said or ["Nothing is on order."]}


def that_may_be_meant(lake: Lake, about: Collection[str]) -> list[dict[str, Any]]:
    """The orders that a change of these details can be about when nobody said which, the newest first. When it is to come
    is said of what is still to come; anything else also of an order that came, such as duties that were billed later."""
    change = Change(lake, dry_run=True)
    every = [bottle for bottle in change.bottles.values() if bottle["order_id"]]
    waiting = [bottle for bottle in every if _is_on_order(bottle)]
    if not every:
        raise ValueError("Nothing is on record as ordered.")
    return _orders(change, waiting if waiting and {*about} == {"expected_arrival"} else every)[::-1]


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
    return str(uuid.uuid5(uuid.UUID(bottle_id), step))


def _event(change: Change, bottle_id: str, kind: str, at: datetime | None, **fields: Any) -> None:
    """One step of a bottle on one day has one id, so that two computers that record the same arrival record one. With
    different days they contradict each other, and the queue asks."""
    event_id = _event_id(bottle_id, f"{kind}/{as_kept(at)}")
    change.event(bottle_id, kind, event_id=event_id, occurred_at=at, **fields)


def _events(change: Change, bottle_ids: Collection[str], kind: str) -> list[dict[str, Any]]:
    return [e for e in change.events.values() if e["bottle_id"] in bottle_ids and e["event_type"] == kind]


def _is_on_order(bottle: Mapping[str, Any]) -> bool:
    return bottle["status"] == "on_order"


def _of(change: Change, order_id: str) -> list[dict[str, Any]]:
    found = [bottle for bottle in change.bottles.values() if order_id and bottle["order_id"] == order_id]
    if not found:
        raise ValueError(f"There is no order {str(order_id)[:60]!r} on record.")
    return found


def _refuse_before_the_order(found: Iterable[Mapping[str, Any]], day: date | None, name: str) -> None:
    since = min((b["purchase_date"] for b in found if b["purchase_date"]), default=None)
    if day and since and day.isoformat() < since:
        raise ValueError(f"{name} is {day}, before the order of {since}.")


def _day(said: date | str | None, name: str) -> date | None:
    """A day that has come for the owner, or the text of one. A time is none: it would have to be of some place."""
    if isinstance(said, str):
        try:
            said = date.fromisoformat(said.strip()) if said.strip() else None
        except ValueError:
            raise ValueError(f"{name} is a day: YYYY-MM-DD.") from None
    if said is None:
        return None
    if type(said) is not date:
        raise ValueError(f"{name} is a day: YYYY-MM-DD.")
    # When nobody said where the owner is, their day may already be the next one.
    if said > settings.day_of(settings.utcnow()) + timedelta(days=0 if settings.time_zone() else 1):
        raise ValueError(f"{name} is in the future")
    return said


def _begin(day: date | None) -> datetime | None:
    """A day as the time of an event: where it begins for the owner, and nobody's guess when there is none."""
    return settings.start_of(min(day, settings.day_of(settings.utcnow()))) if day else None


def _now(change: Change, bottle_ids: Sequence[str]) -> dict[str, Any]:
    """What to answer: how the bottles are on record now, or would be, of which orders they are, and whether any of it is
    new."""
    change.replay()
    found = {i: change.bottles.get(i) for i in bottle_ids}
    return {
        "question": None,
        "recorded": not change.dry_run and any(change.lines.values()),
        "is_new": any(change.lines.values()),
        "bottles": {i: bottle and bottle["status"] for i, bottle in found.items()},
        "orders": _orders(change, filter(None, found.values())),
        "messages": change.messages,
    }
