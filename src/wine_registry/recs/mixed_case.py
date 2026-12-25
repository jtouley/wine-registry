"""The case to buy, in words: how many of each and why, what to search for, how the numbers came about, and what is not
known. The bottles that were found for it take the place of the kinds, and the numbers stay."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

import duckdb

from .. import contracts, ontology, settings
from ..queries import rows
from . import clean, config, dollars, quoted, typical_style
from .asked import Asked, to_ask_before
from .buyer import Candidate
from .found import Checked, best, check, described_on_record
from .liking import Places, may_name_maker, soft_year
from .plan import Outcome, plan
from .said_before import Before, said_before
from .shelf import QUESTION
from .usual import tastes_of
from .wanted import Found, counted, found_bottle

_NEXT = (
    "Search the web for a bottle for each line, with its search_for, and hand what you find back in `found`, with these lines"
    " in `keep`. The numbers stay as they are."
)
_NO_WINES = (
    "The tables hold no wines from outside the cellar, and without them no kind of wine can be suggested. Say so. They come with"
    " `make fetch` on the owner's computer."
)
_NOT_KNOWN = "What a shop has, and at what price, is not known here."
_OF_A_BOTTLE = ("bottle", "bottle_price_usd", "sold_by", "bottle_notes")
_NO_TASTE = (
    "Nothing is known of what you like, so this goes by the kinds you buy and by what you have none of."
)


def suggest(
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
    """A case of `bottles`; see contracts/mixed_case for a line of it.

    `only_from` are the kinds they buy, a short name for each, and each gets a place. `likes` and `liked_less` are what the
    person says of wine now, in their words; what they said `before` is looked up. `numbers` are totals they gave: "8 white",
    "3 Chablis", "0 sparkling". With `only_new` nothing that they ever had. `keep` are the lines of the last answer, as "2
    Chablis, white, Chardonnay": they stay as far as the numbers allow. `found` are bottles for them (wanted.found_bottle).
    What is asked for this time goes before their rules for buying, and `without_rules` leaves those aside altogether.
    Raises ValueError for a name that is not known and for numbers that contradict each other.
    """
    kept = {name: n for n, name in map(counted, keep)}
    totals = [counted(line) for line in numbers]
    size = (sum(kept.values()) or config()["case"]["bottles"]) if bottles is None else bottles
    _check(size, totals, [p for p in (max_price_usd, budget_usd) if p is not None])
    if not rows(con, "SELECT 1 FROM dim_reference_wines LIMIT 1"):
        return _asks(None, _NO_WINES)
    asked = Asked(
        size, only_from, likes, liked_less, max_price_usd, budget_usd, totals, kept, only_new, without_rules
    )
    if questions := to_ask_before(Places(con), asked):
        return _asks(" ".join(questions), "Ask them, and call again with what they say, in clear words.")
    outcome = plan(con, asked, before or said_before(con))
    if outcome.case.total < size and (asks := _in_the_way(outcome, asked)):
        return asks
    lines = [_line(name, n, outcome, asked) for name, n in outcome.case.bottles.items()]
    not_taken = _put_in(lines, [described_on_record(con, found_bottle(f)) for f in found], outcome)
    return {
        "question": " ".join(outcome.asks) or (None if outcome.has_taste else QUESTION),
        "bottles": outcome.case.total,
        "case": [_shown(line, with_bottle=bool(found)) for line in lines],
        "cost": _cost(lines, budget_usd),
        "left_out": list(_left_out(outcome)),
        "how_it_was_made": list(_how(outcome, asked)),
        "next_step": _next_step(lines, outcome),
        "remarks": [*_shortcomings(outcome, asked), *not_taken, *outcome.remarks, _NOT_KNOWN],
    }


def _check(size: int, totals: Sequence[tuple[int, str]], most: Sequence[float]) -> None:
    longest = contracts.load("mixed_case").spec("bottles")["logicalTypeOptions"]
    if not longest["minimum"] <= size <= longest["maximum"]:
        raise ValueError(f"a case has {longest['minimum']} to {longest['maximum']} bottles")
    if any(price <= 0 for price in most):
        raise ValueError("a price is above 0")
    if over := next((f"{n} {what}" for n, what in totals if n > size), None):
        raise ValueError(f"{quoted(over, 80)} is more than the {size} bottles of the case")


def _in_the_way(outcome: Outcome, asked: Asked) -> dict[str, Any] | None:
    """No short case, no broken rule and no higher price: they are asked."""
    if outcome.left_out_by:
        rules = " and ".join(quoted(rule.words, 300) for rule in outcome.left_out_by)
        question = (
            f"With your rule {rules}, too little is left for {asked.size} bottles of what you asked for. Shall I leave that rule"
            " aside for this case, or do you want to ask for something else?"
        )
        then = "Ask them. When they say so, call again with without_rules: that changes nothing in what is saved."
    elif outcome.most is not None:
        question = (
            f"Too few kinds of what you asked for cost {dollars(outcome.most)} a bottle or less. May a bottle cost more, or may"
            " it be something else?"
        )
        then = "Ask them, and call again with what they say."
    else:
        return None
    return _asks(question, then) | {
        "left_out": list(_left_out(outcome)),
        "remarks": list(outcome.remarks),
    }


def _asks(question: str | None, then: str) -> dict[str, Any]:
    """An answer without a case."""
    return {
        "question": question,
        "bottles": 0,
        "case": [],
        "cost": None,
        "left_out": [],
        "how_it_was_made": [],
        "next_step": then,
        "remarks": [],
    }


# --- a line ---------------------------------------------------------------------------------------------------------


def _line(name: str, bottles: int, outcome: Outcome, asked: Asked) -> dict[str, Any]:
    candidate = outcome.candidates[name]
    price, basis = _price(candidate, outcome.most)
    return {
        "bottles": bottles,
        "kind": name,
        "from": ", ".join(ontology.name("place", p) for p in candidate.kind.path[1:]) or None,
        "part": _part(candidate, outcome, asked),
        "why": " ".join(_why(candidate, outcome, asked)),
        "makers_to_look_for": _makers(candidate, outcome),
        "usual_price_usd": price,
        "price_basis": basis,
        "search_for": f"{name.replace(',', '')} wine"
        + (f" under {dollars(outcome.most)}" if outcome.most is not None else ""),
    }


def _shown(line: dict[str, Any], *, with_bottle: bool) -> dict[str, Any]:
    """Checked, and without the fields for a bottle as long as nobody has looked for one."""
    full = contracts.complete_row("mixed_case", line)
    return full if with_bottle else {k: v for k, v in full.items() if k not in _OF_A_BOTTLE}


def _part(candidate: Candidate, outcome: Outcome, asked: Asked) -> str:
    option = outcome.case.options[candidate.name]
    if candidate.wine:
        return "again"
    if candidate.name in asked.keep or option.counted & _wines_asked_for(outcome, asked):
        return "asked"
    if candidate.comes_and_goes:
        return "used_up"
    if candidate.is_new:
        return "new"
    return "like" if option.is_near and candidate.fit and candidate.fit.reasons else "allowed"


def _wines_asked_for(outcome: Outcome, asked: Asked) -> set[int]:
    """The numbers that count a few kinds only, and not a whole colour."""
    options = outcome.case.options.values()
    return {
        i for i, _ in enumerate(asked.numbers) if len({o.places[0] for o in options if i in o.counted}) == 1
    }


def _why(candidate: Candidate, outcome: Outcome, asked: Asked) -> Iterator[str]:
    part = _part(candidate, outcome, asked)
    if first := _what_for(part, candidate, outcome, asked):
        yield first
    if candidate.fit:
        yield from candidate.fit.reasons
        yield from candidate.fit.cautions
    if part != "new":
        yield f"{'Of such wines you' if candidate.wine else 'You'} have {candidate.count.said}."
    if candidate.let_down:
        yield f"It is near to {candidate.let_down}, which let you down."
    for rule, unknown in candidate.not_known:
        yield f"Probably within your rule {quoted(rule.words, 300)}, but {unknown}."
    yield from _when(candidate, outcome)
    if candidate.kind.is_sparkling:
        yield _how_dry()


def _what_for(part: str, candidate: Candidate, outcome: Outcome, asked: Asked) -> str | None:
    """What it does in the case. For one that is near to what they like, that is reason enough."""
    if candidate.wine:
        return candidate.wine.said
    if part == "asked":
        return "It was in the case before." if candidate.name in asked.keep else "You asked for it."
    if part == "new":
        return "Nothing is on record about it: no bottle from there or of that grape, and no word of yours."
    if part == "allowed" and (of := sorted(outcome.case.options[candidate.name].of)):
        names = " and ".join(outcome.buys[i].called for i in of)
        return f"For {names}, {'as you asked' if asked.only_from else 'which you buy'}."
    return candidate.comes_and_goes


def _when(candidate: Candidate, outcome: Outcome) -> Iterator[str]:
    """Its best years, which vintages are in them now, and which of those was a soft one."""
    kind, now = candidate.kind, settings.today().year
    if kind.is_sparkling:
        return  # most of it has no vintage
    style = typical_style(kind.place, [kind.grape] if kind.grape else [], kind.colour, kind.is_sparkling)
    window = ontology.window(style, None, now) if style else None
    if window is None:
        return
    _, first, last, _ = (year - now for year in window)
    if first <= 1:
        yield f"Drink it young, by the estimate within {last} years of its vintage: from {now - last} on."
    else:
        yield f"At its best {first} to {last} years after its vintage, by the estimate: now that is {now - last} to {now - first}."
    for year in range(now - last, now - first + 1):
        if soft := soft_year(replace(kind.as_wine(), vintage=year), tastes_of(outcome.wishes)):
            yield soft


def _how_dry() -> str:
    """The law's terms with the least sugar, for whoever stands before the shelf."""
    driest = [d for d in settings.ontology("reference_words")["dosage"] if (d["sugar"][1] or 99) <= 6]
    terms = " or ".join(d["term"] for d in driest)
    return f"The driest say {terms} on the label, at most {max(d['sugar'][1] for d in driest)} g of sugar a litre."


def _makers(candidate: Candidate, outcome: Outcome) -> list[str]:
    """Without those that let them down or that they don't want."""
    bad = {w.maker for w in outcome.let_down.values()}
    return [m for m in candidate.kind.makers if m not in bad and not may_name_maker(outcome.not_by, m)]


def _price(candidate: Candidate, most: float | None) -> tuple[float | None, str]:
    wine, price = candidate.wine, candidate.kind.price
    if wine and wine.paid:
        bought = wine.paid["bought"]
        return candidate.usd, f"What you paid for it{f' in {bought.year}' if bought else ''}."
    if price is None:
        return None, "Too few prices are on record."
    ages = "; ".join(config()["prices"][c]["age"] for c in price.corpora)
    those = f"those within {dollars(most)}, of " if most is not None and price.affordable else ""
    few = "only " if price.count < config()["case"]["few_prices"] else ""
    return (
        candidate.usd,
        f"Median of {those}{few}{price.count} prices ({ages}), brought to today's level: an estimate.",
    )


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
    better = quoted(chosen.found.bottle, 120) if chosen else "another"
    return f"{quoted(other.found.bottle, 120)} is not taken: {other.against or f'{better} suits you better'}."


# --- the case as a whole --------------------------------------------------------------------------------------------


def _cost(lines: Sequence[Mapping[str, Any]], budget: float | None) -> str:
    found = [x.get("bottle_price_usd") for x in lines]
    prices = [(x["bottles"], real or x["usual_price_usd"]) for x, real in zip(lines, found, strict=True)]
    known = sum(n * price for n, price in prices if price is not None)
    missing = sum(n for n, price in prices if price is None)
    if not known:
        return "No price is known for any of them" + (f"; the budget is ${budget:,.0f}." if budget else ".")
    is_exact = all(real or price is None for real, (_, price) in zip(found, prices, strict=True))
    said = (
        f"${known:,.0f} by the prices found"
        if is_exact
        else f"About ${known:,.0f} by the prices of the lines"
    )
    if missing:
        said += f", without {missing} bottle{'' if missing == 1 else 's'} whose price is not known"
    return said + (f"; the budget is ${budget:,.0f}." if budget else ".")


def _left_out(outcome: Outcome) -> Iterator[str]:
    """What they like or buy and will miss, with the reason."""
    yield from (f"{name}: {why}." for name, why in outcome.not_taken.items())
    yield from (f"{kind.called}: {why}." for kind, why in outcome.missing.items())


def _how(outcome: Outcome, asked: Asked) -> Iterator[str]:
    """The rules it was made by, so that they can change one."""
    rules = config()["case"]
    parts = {_part(outcome.candidates[n], outcome, asked) for n in outcome.case.bottles}
    if outcome.understood:
        yield outcome.understood
    kinds = [outcome.candidates[n].kind for n in outcome.case.bottles]
    if by := sorted({m for k in kinds for m in k.makers if may_name_maker(outcome.refused_makers, m)}):
        yield f"Not named to you, by your words: {', '.join(clean(m, 60) for m in by)}."
    for words in dict.fromkeys(rule.words for rule in outcome.left_out_by):
        yield f"Your rule for buying was kept to: {quoted(words, 300)}."
    if asked.keep:
        yield "The lines you had stay as they were, as far as your numbers allow."
    for n, what in asked.numbers:
        yield f"As you asked: {n} {clean(what, 80)}."
    if asked.only_new:
        yield "Nothing is in it of which you ever had a bottle, by the records."
    if outcome.most is not None:
        yield f"A kind is in it when a good part of its bottles costs {dollars(outcome.most)} or less."
    if outcome.dear_from:
        yield f"You named no price, so what usually costs more than {dollars(round(outcome.dear_from))} a bottle comes last."
    if "again" in parts:
        yield (
            f"What you like is filled up to {rules['enough']} bottles, with those at home and on order counted, and takes"
            f" about {rules['again_share']:.0%} of the case."
        )
    if outcome.buys:
        yield "Each kind you buy has at least one bottle, or is named under left_out with the reason."
    if "used_up" in parts:
        yield "What you drink up and buy again comes before anything else, once it is out."
    if "new" in parts:
        yield "One bottle each of what nothing is on record about."
    if "like" in parts:
        yield f"The rest is near to what you like, at most {rules['most']} bottles of a kind."
    if outcome.wishes:
        yield "The makers named first are those whose wines of that kind reviews on record describe the way you like it."
    if not outcome.has_taste:
        yield _NO_TASTE


def _next_step(lines: Sequence[Mapping[str, Any]], outcome: Outcome) -> str | None:
    """What to look up, wine by wine: of a bottle nothing is known here, only of its kind."""
    open_lines = [x for x in lines if x.get("bottle") is None]
    if not open_lines:
        return None
    if not outcome.wishes:
        return _NEXT
    wines = "; ".join(
        f"{x['kind']} by {' or '.join(x['makers_to_look_for'])}"
        for x in open_lines
        if x["makers_to_look_for"]
    )
    return (
        f"{_NEXT} That such wines are usually {' or '.join(w.said for w in outcome.wishes)} says nothing of a single bottle."
        f" So look up what the winery or a review says of it before you ask them anything, and put those words behind the"
        f" bottle in `found`: {wines}."
    )


def _shortcomings(outcome: Outcome, asked: Asked) -> Iterator[str]:
    if unplaced := outcome.stock.unplaced:
        they = "1 bottle at home has" if unplaced == 1 else f"{unplaced} bottles at home have"
        yield f"{they} no place on record, and count here by their grape and colour alone."
    if (short := asked.size - outcome.case.total) > 0:
        yield f"Only {outcome.case.total} of {asked.size} bottles: no other kind on record fits what was asked for ({short} are missing)."
    if not outcome.case.is_over_the_most:
        return
    yield f"There are too few kinds that fit, so some are in it more than {config()['case']['most']} times."
    unsure = [c for name, c in outcome.candidates.items() if c.not_known and name not in outcome.case.bottles]
    if unsure:
        rule, unknown = unsure[0].not_known[0]
        yield f"{len(unsure)} kinds are left out since nobody can tell whether your rule {quoted(rule.words, 300)} allows them: {unknown}."
