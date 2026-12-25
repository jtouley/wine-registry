"""The case to buy, in words: how many of each and why, what to search for, how the numbers came about, and what is not
known. The bottles that were found for it take the place of the kinds, and the numbers stay."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

import duckdb

from .. import contracts, ontology, settings
from ..queries import rows
from . import clean, config, dollars, quoted
from .amounts import counted
from .asked import Asked, read_request, to_ask_before
from .buyer import Candidate, is_one_of
from .found import Checked, best, check, described_on_record
from .in_the_way import in_the_way
from .liking import Places, may_name_maker, soft_year
from .plan import Number, Outcome, plan
from .reviewed import best_years
from .said_before import Before, said_before
from .shelf import QUESTION
from .stock import NONE
from .usual import tastes_of
from .wanted import Found, found_bottle

_NEXT = (
    "Search the web for a bottle for each line, with its search_for, and hand what you find back in `found`, with these lines"
    " in `keep`. The numbers stay as they are."
)
_NO_WINES = (
    "The tables hold no wines from outside the cellar, and without them no kind of wine can be suggested. Say so. They come with"
    " `make fetch` on the owner's computer."
)
_NOT_KNOWN = "What a shop has, and at what price, is not known here."
# Why one offer goes before another, in the order in which found.Checked compares them.
_WHY_BETTER = (
    "is by a maker you like",
    "is by a maker who did not let you down",
    "is described more the way you like it",
    "leaves less open",
    "costs less",
)
_OF_A_BOTTLE = ("bottle", "bottle_price_usd", "sold_by", "bottle_notes")
_NO_TASTE = (
    "Nothing is known of what you like, so this goes by the kinds you buy and by what you have none of."
)


def suggest(con: duckdb.DuckDBPyConnection, **asked: Any) -> dict[str, Any]:
    """The arguments are those of `_suggest`. Thousands of names are looked up for one answer, in one and the same ontology."""
    with ontology.held():
        return _suggest(con, **asked)


def _suggest(
    con: duckdb.DuckDBPyConnection,
    *,
    bottles: int | None = None,
    only_from: Sequence[str] = (),
    likes: str | None = None,
    liked_less: str | None = None,
    max_price_usd: float | None = None,
    budget_usd: float | None = None,
    numbers: Sequence[str] = (),
    only_new: bool = False,
    keep: Sequence[str] = (),
    found: Sequence[str] = (),
    without_rules: bool = False,
    before: Before | None = None,
) -> dict[str, Any]:
    """A case of `bottles`; see contracts/mixed_case for a line of it. Every number and every limit is met, or there is no case
    and one question that names what is in the way.

    `only_from` are the kinds they buy, a short name for each, and each gets a place. `likes` and `liked_less` are what the
    person says of wine now, in their words; what they said `before` is looked up. `numbers` are totals they gave: "8 white",
    "at least 3 Chablis", "0 sparkling", "at most 1 of each". With `only_new` nothing that they ever had. `keep` are the lines
    of the last answer, as "2 Chablis, white, Chardonnay": they stay as far as the numbers and limits allow. `found` are
    bottles for them (wanted.found_bottle). What is asked for this time goes before their rules for buying, and
    `without_rules` leaves those aside altogether. What they say and the case doesn't go by stands in `not_followed`.
    Raises ValueError for what is no request: a line of `keep` or `found` that is none, or a size that no case has.
    """
    kept = {name: n for n, name in map(counted, keep)}
    size = (sum(kept.values()) or config()["case"]["bottles"]) if bottles is None else bottles
    _check(size, [p for p in (max_price_usd, budget_usd) if p is not None])
    if not rows(con, "SELECT 1 FROM dim_reference_wines LIMIT 1"):
        return _asks(None, _NO_WINES)
    handed_in = Asked(
        size,
        only_from,
        likes,
        liked_less,
        max_price_usd,
        budget_usd,
        keep=kept,
        only_new=only_new,
        without_rules=without_rules,
    )
    places = Places(con)
    request = read_request(places, handed_in, numbers)
    asked = request.asked
    if questions := [*request.questions, *to_ask_before(places, asked)]:
        return _asks(" ".join(questions), "Ask them, and call again with what they say, in clear words.")
    outcome = plan(con, asked, before or said_before(con))
    not_followed = [*request.not_followed, *outcome.not_followed]
    if not outcome.case.is_whole:
        stop = in_the_way(outcome, asked)
        return _asks(stop.question, stop.then) | {
            "left_out": list(_left_out(outcome)),
            "not_followed": not_followed,
            "remarks": list(outcome.remarks),
        }
    lines = [_line(name, n, outcome) for name, n in outcome.case.bottles.items()]
    not_taken = _put_in(lines, [described_on_record(con, found_bottle(f)) for f in found], outcome)
    return {
        "question": " ".join(outcome.asks) or (None if outcome.has_taste else QUESTION),
        "bottles": outcome.case.total,
        "case": [_shown(line, with_bottle=bool(found)) for line in lines],
        "cost": _cost(lines, asked.budget),
        "left_out": list(_left_out(outcome)),
        "not_followed": not_followed,
        "how_it_was_made": list(_how(outcome, asked)),
        "next_step": _next_step(lines, outcome),
        "remarks": [*not_taken, *outcome.remarks, *_remarks(outcome)],
    }


def _check(size: int, most: Sequence[float]) -> None:
    longest = contracts.load("mixed_case").spec("bottles")["logicalTypeOptions"]
    if not longest["minimum"] <= size <= longest["maximum"]:
        raise ValueError(f"a case has {longest['minimum']} to {longest['maximum']} bottles")
    if any(price <= 0 for price in most):
        raise ValueError("a price is above 0")


def _asks(question: str | None, then: str) -> dict[str, Any]:
    """An answer without a case."""
    return {
        "question": question,
        "bottles": 0,
        "case": [],
        "cost": None,
        "left_out": [],
        "not_followed": [],
        "how_it_was_made": [],
        "next_step": then,
        "remarks": [],
    }


# --- a line ---------------------------------------------------------------------------------------------------------


def _line(name: str, bottles: int, outcome: Outcome) -> dict[str, Any]:
    candidate = outcome.candidates[name]
    price, basis = _price(candidate, outcome.most)
    # Beside the name of a maker a price only narrows the search.
    limit = f" under {dollars(outcome.most)}" if outcome.most is not None and not _maker_of(candidate) else ""
    return {
        "bottles": bottles,
        "kind": name,
        "from": ", ".join(outcome.places.nodes[p]["name"] for p in candidate.kind.path[1:]) or None,
        "part": _part(candidate, outcome),
        "why": " ".join(_why(candidate, outcome)) or "It fits what you asked for.",
        "makers_to_look_for": _makers(candidate, outcome),
        "usual_price_usd": price,
        "price_basis": basis,
        "search_for": f"{name.replace(',', '')} wine{limit}",
    }


def _maker_of(candidate: Candidate) -> str | None:
    return candidate.wine.maker if candidate.wine else None


def _shown(line: dict[str, Any], *, with_bottle: bool) -> dict[str, Any]:
    """Checked, and without the fields for a bottle as long as nobody has looked for one."""
    full = contracts.complete_row("mixed_case", line)
    return full if with_bottle else {k: v for k, v in full.items() if k not in _OF_A_BOTTLE}


def _part(candidate: Candidate, outcome: Outcome) -> str:
    option = outcome.case.options[candidate.name]
    if candidate.wine:
        return "again"
    if any(candidate.name in n.names and n.bottles.least and _is_narrow(n, outcome) for n in outcome.numbers):
        return "asked"
    if candidate.comes_and_goes:
        return "used_up"
    if candidate.is_new:
        return "new"
    return "like" if option.is_near and candidate.fit and candidate.fit.reasons else "allowed"


def _is_narrow(number: Number, outcome: Outcome) -> bool:
    """Whether it counts the wines of one place only, and not a whole colour."""
    return len({outcome.candidates[name].kind.place for name in number.names}) == 1


def _why(candidate: Candidate, outcome: Outcome) -> Iterator[str]:
    part, count = _part(candidate, outcome), candidate.count
    if first := _what_for(part, candidate, outcome):
        yield first
    if candidate.fit:
        yield from candidate.fit.reasons
        yield from candidate.fit.cautions
    if count.said != NONE and part not in ("new", "used_up"):
        yield f"{'Of such wines you' if candidate.wine else 'You'} have {count.said}."
    if candidate.let_down:
        yield f"It is near to {candidate.let_down}, which let you down."
    if candidate.may_hold:
        yield f"Whether {candidate.may_hold} is in it can't be told: nobody named its grapes."
    for rule, unknown in candidate.not_known:
        yield f"Probably within your rule {quoted(rule.words, 300)}, but {unknown}."
    yield from _when(candidate, outcome)


def _what_for(part: str, candidate: Candidate, outcome: Outcome) -> str | None:
    """What it does in the case. For one that is near to what they like, that is reason enough."""
    if candidate.wine:
        return candidate.wine.said
    if part == "asked":
        return "You asked for it."
    if part == "new":
        return "Nothing is on record about it: no bottle from there or of that grape, and no word of yours."
    if part == "allowed" and (of := sorted(outcome.case.options[candidate.name].of)):
        return f"For {' and '.join(outcome.buys[i].called for i in of)}, which you buy."
    return candidate.comes_and_goes


def _when(candidate: Candidate, outcome: Outcome) -> Iterator[str]:
    """Its best years, which vintages are in them now, and which of those was a soft one."""
    kind, now, years = candidate.kind, settings.today().year, best_years(candidate.kind)
    if years is None:
        return
    first, last = years
    if first <= 1:
        yield f"Drink it young, by the estimate within {last} years of its vintage: from {now - last} on."
    else:
        yield f"At its best {first} to {last} years after its vintage, by the estimate: now that is {now - last} to {now - first}."
    for year in range(now - last, now - first + 1):
        if soft := soft_year(replace(kind.as_wine(), vintage=year), tastes_of(outcome.wishes)):
            yield soft


def _how_dry() -> str:
    """The law's terms with the least sugar, for whoever stands before the shelf."""
    most = config()["case"]["very_dry"]
    driest = [d for d in settings.ontology("reference_words")["dosage"] if (d["sugar"][1] or 99) <= most]
    terms = " or ".join(d["term"] for d in driest)
    return f"The driest sparkling wines say {terms} on the label, at most {max(d['sugar'][1] for d in driest)} g of sugar a litre."


def _makers(candidate: Candidate, outcome: Outcome) -> list[str]:
    """Without those that let them down or that they don't want."""
    bad = {w.maker for w in outcome.let_down.values()}
    return [
        m
        for m in candidate.kind.makers
        if m not in bad and not may_name_maker(outcome.not_by, m) and not is_one_of(m, outcome.never_by)
    ]


def _price(candidate: Candidate, most: float | None) -> tuple[float | None, str]:
    wine, price = candidate.wine, candidate.kind.price
    if wine and wine.paid:
        bought = wine.paid["bought"]
        return candidate.usd, f"What you paid for it{f' in {bought.year}' if bought else ''}."
    if price is None:
        limit = (
            f": whether it is within {dollars(most)} is not known" if candidate.price_is_open and most else ""
        )
        return None, f"Too few prices are on record{limit}."
    those = f", of those within {dollars(most)}" if most is not None and price.affordable < 1 else ""
    few = f", from only {price.count} prices" if price.count < config()["case"]["few_prices"] else ""
    return candidate.usd, f"Usual price{those}{few}: an estimate."


# --- the bottles that were found ------------------------------------------------------------------------------------


def _put_in(lines: list[dict[str, Any]], found: Sequence[Found], outcome: Outcome) -> list[str]:
    """The best bottle for each line into it, and why the others are not taken."""
    if strange := next((f.line for f in found if f.line not in {x["kind"] for x in lines}), None):
        raise ValueError(f"{quoted(strange, 80)} is no line of this case: write it as the answer has it")
    said = []
    for line in lines:
        checked = [
            check(f, outcome.candidates[line["kind"]], outcome) for f in found if f.line == line["kind"]
        ]
        chosen = best(checked)
        if chosen:
            line |= _as_bottle(chosen)
        said += [_not_taken(c, chosen) for c in checked if c is not chosen]
    return said


def _as_bottle(chosen: Checked) -> dict[str, Any]:
    found = chosen.found
    return {
        "bottle": clean(found.bottle, 160),
        "bottle_price_usd": found.price,
        "sold_by": found.sold_by and clean(found.sold_by, 120),
        "bottle_notes": " ".join(chosen.notes) or None,
    }


def _not_taken(other: Checked, chosen: Checked | None) -> str:
    if other.against or chosen is None:
        return f"{other.is_told} is not taken: {other.against}."
    differ = (why for why, a, b in zip(_WHY_BETTER, other.order, chosen.order, strict=True) if a != b)
    return f"{other.is_told} is not taken: {chosen.is_told} {next(differ, 'is the same')}."


# --- the case as a whole --------------------------------------------------------------------------------------------


def _cost(lines: Sequence[Mapping[str, Any]], budget: float | None) -> str:
    found = [x.get("bottle_price_usd") for x in lines]
    prices = [(x["bottles"], real or x["usual_price_usd"]) for x, real in zip(lines, found, strict=True)]
    known = sum(n * price for n, price in prices if price is not None)
    missing = sum(n for n, price in prices if price is None)
    if not known:
        return "No price is known for any of them" + (
            f"; the budget is {dollars(budget)}." if budget else "."
        )
    is_exact = all(real or price is None for real, (_, price) in zip(found, prices, strict=True))
    said = (
        f"{dollars(round(known))} by the prices found"
        if is_exact
        else f"About {dollars(round(known))} by the prices of the lines"
    )
    if missing:
        said += f", without {missing} bottle{'' if missing == 1 else 's'} whose price is not known"
    if budget is None:
        return f"{said}."
    if known <= budget:
        return f"{said}; the budget is {dollars(budget)}."
    over = max((x for x in lines if x.get("bottle_price_usd")), key=_above_the_usual)
    return (
        f"{said}: {dollars(round(known - budget))} more than the budget of {dollars(budget)}, most of it for"
        f" {quoted(over['bottle'], 120)} at {dollars(over['bottle_price_usd'])}. Look for a cheaper one."
    )


def _above_the_usual(line: Mapping[str, Any]) -> float:
    more: float = line["bottles"] * (line["bottle_price_usd"] - (line["usual_price_usd"] or 0))
    return more


def _left_out(outcome: Outcome) -> Iterator[str]:
    """What they like or buy and will miss, with the reason."""
    yield from (f"{name}: {why}." for name, why in outcome.not_taken.items())
    yield from (f"{name}: {why}." for name, why in outcome.missing.items())


def _how(outcome: Outcome, asked: Asked) -> Iterator[str]:
    """The rules it was made by, so that they can change one."""
    drawn = [outcome.candidates[n] for n in outcome.case.bottles]
    if outcome.understood:
        yield outcome.understood
    if by := sorted({m for c in drawn for m in c.kind.makers if m not in _makers(c, outcome)}):
        yield f"Not named to you, by your words: {', '.join(clean(m, 60) for m in by)}."
    for words in dict.fromkeys(rule.words for rule in outcome.left_out_by):
        yield f"Your rule for buying was kept to: {quoted(words, 300)}."
    yield from _how_many(outcome, asked)
    yield from _how_dear(outcome, asked)
    yield from _why_these(drawn, outcome)


def _how_many(outcome: Outcome, asked: Asked) -> Iterator[str]:
    if asked.keep:
        yield "The lines you had stay as they were, as far as your numbers and limits allow."
    if told := [_number_told(n, outcome) for n in outcome.numbers]:
        yield f"As you asked: {'; '.join(told)}."
    if asked.most_of_one:
        yield f"As you asked: at most {asked.most_of_one} of any one wine."
    if asked.only_new:
        yield "Nothing is in it of which you ever had a bottle, by the records."


def _how_dear(outcome: Outcome, asked: Asked) -> Iterator[str]:
    if outcome.is_by_cheaper_bottles:
        yield (
            f"By their usual prices {asked.size} such bottles cost more than {dollars(asked.budget or 0)}, so of each kind it"
            f" counts on a cheaper bottle, {dollars(outcome.most or 0)} at most."
        )
    elif outcome.most is not None:
        yield f"A kind is in it when a good part of its bottles costs {dollars(outcome.most)} or less."
    if outcome.dear_from:
        yield f"You named no price, so what usually costs more than {dollars(round(outcome.dear_from))} a bottle comes last."


def _why_these(drawn: Sequence[Candidate], outcome: Outcome) -> Iterator[str]:
    rules, parts = config()["case"], {_part(c, outcome) for c in drawn}
    if "again" in parts:
        yield (
            f"What you like is filled up to {rules['enough']} bottles, with those at home and on order counted, and such wines"
            f" are at most {rules['again_share']:.0%} of the case where something else fits as well."
        )
    if outcome.buys:
        yield "Each kind you buy has at least one bottle, or is named under left_out with the reason."
    if "used_up" in parts:
        yield "What you drink up and buy again comes before anything else, once it is out or nearly so."
    if new := [c.name for c in drawn if c.is_new]:
        yield f"New to you, by the records: {'; '.join(new)}."
    yield from _by_their_taste(drawn, outcome)


def _by_their_taste(drawn: Sequence[Candidate], outcome: Outcome) -> Iterator[str]:
    if faults := [w.word for w in outcome.wishes if w.is_a_fault and not w.is_of_one_bottle]:
        yield f"What is {' or '.join(faults)} more than most of its colour, by an estimate, comes last."
    if any(w.in_descriptions for w in outcome.wishes) and any(c.kind.wines for c in drawn):
        yield "Of the makers the first are those whose wines the reviews on record describe the way you like it."
    if not outcome.has_taste:
        yield _NO_TASTE


def _number_told(number: Number, outcome: Outcome) -> str:
    said = clean(number.said, 80)
    if not number.change:
        return said
    now = sum(n for name, n in outcome.case.bottles.items() if name in number.names)
    return (
        f"{said} ({now} instead of {number.had})"
        if number.had or number.change > 0
        else f"{said} (there was none)"
    )


def _next_step(lines: Sequence[Mapping[str, Any]], outcome: Outcome) -> str | None:
    """What to look up, wine by wine: of a bottle nothing is known here, only of its kind."""
    if all(x.get("bottle") for x in lines):
        return None
    if not outcome.wishes:
        return _NEXT
    return (
        f"{_NEXT} They want wine that is {' and '.join(w.said for w in outcome.wishes)}, and the kind says nothing of a single"
        " bottle. So look up what the winery or a review says of one by the makers_to_look_for before you ask them anything,"
        " and put those words behind the bottle in `found`."
    )


def _remarks(outcome: Outcome) -> Iterator[str]:
    """What holds for several lines, once."""
    drawn = [outcome.candidates[n] for n in outcome.case.bottles]
    corpora = sorted(
        {c for x in drawn if x.kind.price and not (x.wine and x.wine.paid) for c in x.kind.price.corpora}
    )
    if corpora:
        ages = "; ".join(config()["prices"][c]["age"] for c in corpora)
        yield f"A usual price is the middle one of those on record ({ages}), brought to today's level: an estimate."
    if any(c.count.said == NONE for c in drawn) and outcome.stock.wines:
        yield "Where a line says nothing of bottles you have, there are none at home at the moment."
    if any(c.kind.is_sparkling for c in drawn):
        yield _how_dry()
    if orders := outcome.stock.on_order:
        told, more = orders[: config()["case"]["orders_told"]], len(orders) - config()["case"]["orders_told"]
        listed = "; ".join(f"{n} of {clean(name, 80)}" for name, n in told)
        yield f"Already on order, and counted as yours: {listed}{f'; and {more} more wines' if more > 0 else ''}."
    if unplaced := outcome.stock.unplaced:
        they = "1 bottle at home has" if unplaced == 1 else f"{unplaced} bottles at home have"
        yield f"{they} no place on record, and count here by their grape and colour alone."
    if outcome.case.is_over_the_most:
        yield f"There are too few kinds that fit, so some are in it more than {config()['case']['most']} times."
    yield _NOT_KNOWN
