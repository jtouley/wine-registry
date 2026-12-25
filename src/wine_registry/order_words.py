"""An order in words, for the server: what the person is asked before something is saved, and what a chat gets to choose
from. ingest/orders.py says what would be saved, in a dry run; here that becomes lines for a person."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import contracts
from .ingest import cellar, orders, pages, wines
from .ingest.change import HERE
from .lake import Lake

_OF_THE_WINE = (
    *("producer", "cuvee", "vintage", "is_nv", "appellation_label", "classification", "colour", "sweetness"),
    *("is_sparkling", "grapes", "abv"),
)
_ORDERED: dict[str, dict[str, Any]] = {
    "bottles": {"type": "integer", "minimum": 1, "description": "How many of it, counted in single bottles."},
    "price": {"type": "number", "minimum": 0, "description": "Price of one bottle, US dollars, if stated."},
    "price_for_all": {
        "type": "number",
        "minimum": 0,
        "description": "In place of price: what all of them cost together, such as a case.",
    },
}

_IN_A_CHAT = {"grapes": "Its grapes, the main one first, each with its share if stated: '60 % Merlot'."}

# --- what the tools take --------------------------------------------------------------------------------------------


def wine_schema(about: str = "", *, ordered: bool) -> dict[str, Any]:
    """One wine as a parameter, written out plainly, with the limits of its contract; and how many of it at what price."""
    of = contracts.load(wines.RECORDS)
    properties = {column: _parameter(of.spec(column)) for column in _OF_THE_WINE} | (
        _ORDERED if ordered else {}
    )
    schema = {"type": "object", "properties": properties, "additionalProperties": False}
    schema |= {"description": about} if about else {}
    return schema | ({"required": ["producer", "bottles"]} if ordered else {})


def _parameter(spec: Mapping[str, Any]) -> dict[str, Any]:
    limits = spec.get("logicalTypeOptions", {})
    text = _IN_A_CHAT.get(spec["name"], spec["description"])
    about = {"type": spec["logicalType"], "description": text}
    about |= {name: limits[name] for name in ("minimum", "maximum") if name in limits}
    if allowed := contracts.enum(wines.RECORDS, spec["name"]):
        about["enum"] = [*allowed]
    if spec["logicalType"] == "array":
        about["items"] = {"type": "string"}
    return about


def as_said(fields: Mapping[str, Any], *, ordered: bool, where: str) -> dict[str, Any]:
    """What was said of one wine, when the question shows all of it: any other field is refused, since nobody would have
    said yes to it. A number may be written as text."""
    kinds = {name: about["type"] for name, about in wine_schema(ordered=ordered)["properties"].items()}
    return {
        name: _number(value, kinds[name], f"{where}{name}") if isinstance(value, str) else value
        for name, value in orders.known_fields(fields, [*kinds], where).items()
    }


def _number(said: str, kind: str, name: str) -> str | float:
    if kind not in ("integer", "number"):
        return said
    try:
        return int(said) if kind == "integer" else float(said)
    except ValueError:
        raise ValueError(f"{name} must be a {'whole ' if kind == 'integer' else ''}number.") from None


# --- before it is saved ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    """What the person is asked: the question, what would be saved line by line, and what was done once they said yes. That
    last one names the commit in their dataset, so it has no price."""

    question: str
    lines: Mapping[str, Any]
    done: str


def to_ask(plan: Mapping[str, Any]) -> dict[str, Any] | None:
    """The answer when a dry run leaves something open, or finds all of it on record. None when it can be saved."""
    if plan["is_new"]:
        return None
    if plan["question"] is None:
        there = " ".join(plan["messages"]) or "All of it is on record."
        then = "Nothing was written. Tell the person what is on record."
        return _known({"already_recorded": there, "bottle_ids": _here(plan), "next": then})
    if "bottles" in plan and plan.get("on_record"):
        then = (
            "Ask the person. If it is about those on record, nothing is to be done. If it is about more, call this again with the"
            f" same values and besides={plan['on_record']}."
        )
    elif known := plan.get("on_record"):
        then = (
            "Ask the person whether it is that one. If it is, nothing is to be done. If they say that it is one more, call this"
            f" again with the same values and besides={known}."
        )
    else:
        then = (
            "Ask the person which it is, then call this again with the order_id or the wine_id of that one."
        )
    asked = {
        "ask": plan["question"],
        "orders": in_short(plan["orders"]),
        "on_record": plan.get("on_record"),
        "if_it_is_about_those": plan.get("not_recorded"),
        "bottle_ids": _here(plan),
    }
    return _known(asked) | {"next": f"Nothing was written. {then}"}


def _here(plan: Mapping[str, Any]) -> list[str]:
    """The bottles of an arrival that are in the cellar: to put them away, it takes their ids."""
    return [bottle_id for bottle_id, status in plan.get("bottles", {}).items() if status in HERE]


def of_an_order(
    plan: Mapping[str, Any], stated: Sequence[Mapping[str, Any]], about: Mapping[str, Any]
) -> Asked:
    """The question before an order is saved, and its lines: each wine with all that was said of it, then the rest."""
    count = sum(wine["bottles"] for wine in plan["wines"])
    lines = {
        f"wine {number}": _one_wine(wine, fields)
        for number, (wine, fields) in enumerate(zip(plan["wines"], stated, strict=True), 1)
    }
    question = f"Save this order of {bottles(count)}? They count as on order, not as in your cellar."
    return Asked(question, lines | {**about}, f"Ordered: {_all_of(plan['wines'])}")


def _one_wine(wine: Mapping[str, Any], fields: Mapping[str, Any]) -> str:
    prices = {"price": "{:.2f} US dollars each", "price_for_all": "{:.2f} US dollars for all"}
    said = [f"{bottles(wine['bottles'])} of {wine['name']}"]
    said += [how.format(fields[name]) for name, how in prices.items() if fields.get(name) is not None]
    return ", ".join([*said, *_traits(fields)])


def _traits(fields: Mapping[str, Any]) -> list[str]:
    """What was said of a wine that its name does not show."""
    in_its_name = (*wines.NAMES, "vintage")
    said = {field: fields.get(field) for field in _OF_THE_WINE if field not in in_its_name}
    return [_trait(field, value) for field, value in said.items() if value not in (None, [])]


def _trait(field: str, value: Any) -> str:
    words = {
        "is_nv": "without a year" if value else "of one year",
        "is_sparkling": wines.worded(field, value),
        "abv": f"alcohol {value} percent",
    }
    return words.get(field, f"{field} {wines.worded(field, value)}")


def of_what_became(plan: Mapping[str, Any], what: str, said: Mapping[str, Any]) -> Asked:
    """The question before an arrival or a cancellation is saved."""
    count = len(plan["bottles"])
    broken = [*plan["bottles"].values()].count("arrived_broken")
    was = "was" if count == 1 else "were"
    question = f"Record that {bottles(count)} {'arrived' if what == 'arrived' else f'{was} cancelled'}?"
    named = _all_of(wine for order in plan["orders"] for wine in order["wines"])
    lines = {
        "wine": named,
        "what came": ", ".join(_traits(said.get("came_instead") or {})) or None,
        "order": "; ".join(map(_which_order, plan["orders"])),
        "came before": f"{bottles(plan['came_before'])} of it" if plan.get("came_before") else None,
        "came broken": f"{broken}, not added to your cellar" if broken else None,
        "day": said.get("day") or "you did not say",
    }
    return Asked(question, lines, f"{what.capitalize()}: {named}")


def of_a_change(plan: Mapping[str, Any], before: Mapping[str, Any], said: Mapping[str, Any]) -> Asked:
    """The question before something about a whole order is changed: each line with what was on record until now."""
    lines = {
        name: value if before.get(name) is None else f"{value} (until now: {before[name]})"
        for name, value in said.items()
    }
    question = f"Change this for the whole order of {bottles(len(plan['bottles']))}?"
    named = before["called"]
    return Asked(question, {"wine": named, "order": _which_order(before)} | lines, f"Order changed: {named}")


def of_a_place(wine_names: Sequence[str], place: str) -> Asked:
    """The question before several bottles are put in one place."""
    named = _all_of({"name": name, "bottles": n} for name, n in Counter(wine_names).items())
    question = "Record that these bottles were put there?"
    return Asked(question, {"wine": named, "storage_unit": place}, f"Put in {place}: {named}")


def _all_of(named: Iterable[Mapping[str, Any]]) -> str:
    return "; ".join(f"{bottles(wine['bottles'])} of {wine['name']}" for wine in named)


def before(lake: Lake, order_id: str) -> dict[str, Any]:
    """What is on record about a whole order, by the names that a change of it takes."""
    of_it = [bottle for bottle in cellar.bottles(lake).values() if bottle["order_id"] == order_id]
    known = pages.on_record(lake)
    about = {
        "merchant": "merchant",
        "ordered_on": "purchase_date",
        "expected_arrival": "expected_arrival",
    }
    found: dict[str, Any] = {
        name: next((bottle[column] for bottle in of_it if bottle[column]), None)
        for name, column in about.items()
    }
    for name in ("shipping", "duties"):
        shares = [bottle[f"{name}_usd"] for bottle in of_it if bottle[f"{name}_usd"] is not None]
        found[name] = round(sum(shares), 2) if shares else None
    named = Counter(wines.name(known.get(bottle["wine_id"], {}), bottle["wine_id"]) for bottle in of_it)
    return found | {"called": _all_of({"name": name, "bottles": count} for name, count in named.items())}


def _which_order(order: Mapping[str, Any]) -> str:
    day = f"of {order['ordered_on']}" if order["ordered_on"] else "of a day nobody named"
    return f"{order['merchant'] or 'a shop nobody named'}, {day}"


# --- the answer -----------------------------------------------------------------------------------------------------


def in_short(orders: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Orders to choose from: enough to tell them apart, and the ids to name one by."""
    return [
        _known(
            {
                **{name: order[name] for name in ("order_id", "merchant", "ordered_on", "expected_arrival")},
                "wines": [{k: wine[k] for k in ("wine_id", "name", "bottles")} for wine in order["wines"]],
            }
        )
        for order in orders
    ]


def by_name(plan: Mapping[str, Any]) -> list[str]:
    """The messages of a dry run, with the wines called by their names: one that is new has none on record yet. That
    nobody said when something came is a line of the question already."""
    named = {
        wine["wine_id"]: wine["name"]
        for order in (*plan.get("orders", ()), {"wines": plan.get("wines", ())})
        for wine in order["wines"]
    }
    texts = [
        text for text in plan["messages"] if not (plan.get("bottles") and text.startswith("Nobody said when"))
    ]
    for wine_id in sorted(named, key=len, reverse=True):
        texts = [text.replace(wine_id, named[wine_id]) for text in texts]
    return texts


def bottles(count: int) -> str:
    return "1 bottle" if count == 1 else f"{count} bottles"


def _known(answer: Mapping[str, Any]) -> dict[str, Any]:
    """Without what there is nothing to say of."""
    return {name: value for name, value in answer.items() if value not in (None, [], "")}
