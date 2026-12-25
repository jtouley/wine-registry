"""Which kinds of wine to buy for this person, and how many bottles of each. Kinds and not bottles, since nothing on record
says what a shop has."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, replace

import duckdb

from ..taste import buying
from .asked import Asked
from .buyer import LAST_RESORT, Against, Buyer, Candidate
from .case import Case, Option, compose
from .liked import Liked
from .liking import Named, Places
from .room import Range
from .said_before import Before
from .stock import Stock
from .usual import Wish
from .wanted import Wanted

_NO_ROOM = "no room beside the others"


@dataclass(frozen=True)
class Outcome:
    case: Case
    options: Sequence[Option]
    candidates: Mapping[str, Candidate]
    numbers: Sequence[Number]
    buys: Sequence[Wanted]
    rules: Sequence[buying.Rule]  # those that are kept to
    left_out_by: Sequence[buying.Rule]  # those of them that left out something they would else have had
    most: float | None
    is_by_cheaper_bottles: bool  # the usual ones cost more than the budget
    dear_from: float | None  # what costs more came last, since they named no price
    has_taste: bool
    wishes: Sequence[Wish]
    let_down: Mapping[str, Liked]
    against: Mapping[str, Against]
    not_taken: Mapping[str, str]  # a wine they like, or one that was in the case, that is not in it, to why
    missing: Mapping[str, str]  # a kind they buy or speak of that is not in it, to why
    stock: Stock
    places: Places
    refused_makers: Set[str]  # words of their names
    never_by: Mapping[str, str]  # makers they want nothing from, to how that is known
    favourites: Sequence[str]  # makers they love
    not_by: Set[str]  # words of the refused makers, and of those they complained of
    asks: Sequence[str]
    understood: str | None  # what was left out by their words
    remarks: Sequence[str]
    not_followed: Sequence[str]  # what they said and the case doesn't go by


@dataclass(frozen=True)
class Number:
    """A total they gave, the bottles it wants, the candidates it counts, and how many of those the case had."""

    said: str
    bottles: Range
    names: Set[str]
    had: int = 0
    change: int = 0


def plan(con: duckdb.DuckDBPyConnection, asked: Asked, before: Before) -> Outcome:
    """Each kind they buy gets a place, the wines they like come next, and the rest is near to what they like."""
    outcome = _outcome(Buyer(con, asked, before), asked)
    if asked.budget is None or outcome.case.is_whole:
        return outcome
    # By the usual prices the budget is too small, so it goes by the cheaper bottles of each kind.
    even = asked.budget / asked.size
    lower = replace(asked, budget=None, most=min(even, asked.most or even))
    cheaper = _outcome(Buyer(con, lower, before), lower)
    return replace(cheaper, is_by_cheaper_bottles=True) if cheaper.case.is_whole else outcome


def _outcome(buyer: Buyer, asked: Asked) -> Outcome:
    candidates = {c.name: c for c in buyer.candidates()}
    numbers = [_number(buyer, asked, i, candidates) for i in range(len(asked.numbers))]
    against = {
        name: reason
        for name, c in candidates.items()
        if (reason := buyer.against(c, is_kept=name in asked.keep, is_a_line=_is_a_line(name, numbers)))
    }
    options = [
        buyer.option(
            c, frozenset(i for i, n in enumerate(numbers) if name in n.names), _wished(name, numbers)
        )
        for name, c in candidates.items()
        if name not in against or against[name].level < LAST_RESORT
    ]
    case = _best_case(options, asked, numbers, against, len(buyer.buys))
    kept = {name: n - case.bottles.get(name, 0) for name, n in asked.keep.items()}
    return Outcome(
        case=case,
        options=options,
        candidates=candidates,
        numbers=numbers,
        buys=buyer.buys,
        rules=buyer.rules,
        left_out_by=list(dict.fromkeys(a.rule for a in against.values() if a.rule)),
        most=buyer.most,
        is_by_cheaper_bottles=False,
        dear_from=None if buyer.most or asked.budget else buyer.dear_from,
        has_taste=buyer.has_taste,
        wishes=buyer.wishes,
        let_down=buyer.let_down,
        against=against,
        not_taken={
            name: against[name].why if name in against else _why_no_room(c, asked, numbers, kept.get(name, 0))
            for name, c in candidates.items()
            if c.wine and name not in case.bottles or kept.get(name, 0) > 0 and not _is_less_of(name, numbers)
        },
        missing=_missing(buyer.buys, case, options, candidates, against)
        | _said_and_not_in_it(buyer.said_now, case, candidates, against),
        stock=buyer.stock,
        places=buyer.places,
        refused_makers=buyer.refused_makers,
        never_by=buyer.never_by,
        favourites=buyer.favourites,
        not_by=buyer.not_by,
        asks=[*buyer.asks, *buyer.wishes_against_a_rule(against, candidates)],
        understood=buyer.understood(),
        remarks=buyer.beyond_their_rules(),
        not_followed=buyer.not_followed,
    )


def _best_case(
    options: Sequence[Option],
    asked: Asked,
    numbers: Sequence[Number],
    against: Mapping[str, Against],
    groups: int,
) -> Case:
    """What speaks a little against a kind gives way only when there is no whole case without it, one step after the other."""
    found: Case | None = None
    levels = sorted({0, *(against[o.name].level for o in options if o.name in against)})
    for level in levels:
        some = [o for o in options if o.name not in against or against[o.name].level <= level]
        for read_so in _readings(some, numbers, asked.size):
            case = compose(
                read_so,
                asked.size,
                groups=groups,
                numbers=[n.bottles for n in numbers],
                former=asked.keep,
                budget=asked.budget,
                most_of_one=asked.most_of_one,
            )
            if case.is_whole and not case.is_over_the_most:
                return case
            if found is None or case.is_whole and not found.is_whole:
                found = case
    assert found is not None
    return found


def _readings(options: Sequence[Option], numbers: Sequence[Number], size: int) -> Iterator[Sequence[Option]]:
    """ "8 white, 4 sparkling" of twelve: when the numbers make up the whole case, each bottle is for one of them."""
    wanted = [n.bottles.least for n in numbers if n.bottles.least == n.bottles.most]
    if len(wanted) == len(numbers) and sum(wanted) == size:
        yield [o for o in options if len(o.counted) == 1]
        few = {i: sum(i in o.counted for o in options) for i in range(len(numbers))}
        yield [
            replace(o, counted=frozenset({min(o.counted, key=few.__getitem__)})) if o.counted else o
            for o in options
        ]
    yield options


def _number(buyer: Buyer, asked: Asked, i: int, candidates: Mapping[str, Candidate]) -> Number:
    total = asked.numbers[i]
    names = buyer.counting(i, candidates)
    had = sum(n for name, n in asked.keep.items() if name in names)
    bottles = Range(total.least, total.most)
    if total.change:
        wanted = had + total.change
        if total.least:  # "2 fewer", and not "a little less"
            return Number(total.said, Range(max(0, wanted), max(0, wanted)), names, had, total.change)
        # "A little less" of it is not none of it, and of what isn't there nothing goes.
        bottles = (
            Range(wanted, None) if total.change > 0 else Range(min(1, had), max(1, wanted) if had else None)
        )
    return Number(total.said, bottles, names, had, total.change)


def _is_a_line(name: str, numbers: Sequence[Number]) -> bool:
    """Whether a number is given for this very kind."""
    return any(n.names == {name} and n.bottles.most != 0 for n in numbers)


def _wished(name: str, numbers: Sequence[Number]) -> int:
    return max((n.bottles.least for n in numbers if n.names == {name}), default=0)


def _is_less_of(name: str, numbers: Sequence[Number]) -> bool:
    """That it went is what they asked for."""
    return any(name in n.names and n.bottles.most is not None for n in numbers)


def _why_no_room(candidate: Candidate, asked: Asked, numbers: Sequence[Number], gone: int) -> str:
    if any(n.bottles.most == 0 for n in numbers if candidate.name in n.names):
        return "you asked for none"
    if asked.budget and (candidate.usd or 0) > asked.budget / asked.size:
        fewer = f"{gone} of your {asked.keep[candidate.name]} went, since " if gone else ""
        return f"{fewer}it takes too much of the budget"
    return _NO_ROOM


def _missing(
    buys: Sequence[Wanted],
    case: Case,
    options: Sequence[Option],
    candidates: Mapping[str, Candidate],
    against: Mapping[str, Against],
) -> dict[str, str]:
    """The kinds they buy that are not in the case, to why: what speaks against the best known of each."""
    found = {}
    for i, kind in enumerate(buys):
        if any(i in case.options[name].of for name in case.bottles):
            continue
        reasons = (a.why for name, a in against.items() if kind.holds(candidates[name].kind))
        is_there = any(i in o.of and o.name not in against for o in options)
        found[kind.called] = _NO_ROOM if is_there else next(reasons, "no kind of it is on record")
    return found


def _said_and_not_in_it(
    said: Sequence[Named], case: Case, candidates: Mapping[str, Candidate], against: Mapping[str, Against]
) -> dict[str, str]:
    """The places and grapes they spoke of that are not in the case, to why."""
    found = {}
    for named in said:
        of_it = [name for name, c in candidates.items() if named.holds(c.kind.as_wine())]
        if any(name in case.bottles for name in of_it):
            continue
        is_there = any(name not in against for name in of_it)
        reasons = (against[name].why for name in of_it if name in against)
        found[named.name] = _NO_ROOM if is_there else next(reasons, "no kind of it is on record")
    return found
