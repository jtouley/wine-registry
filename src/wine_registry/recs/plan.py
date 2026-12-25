"""Which kinds of wine to buy for this person, and how many bottles of each. Kinds and not bottles, since nothing on record
says what a shop has."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace

import duckdb

from ..taste import buying
from .asked import Asked
from .buyer import Against, Buyer, Candidate
from .case import Case, Option, compose
from .liked import Liked
from .liking import Places
from .said_before import Before
from .stock import Stock
from .usual import Wish
from .wanted import Wanted

_NO_ROOM = "no room beside the others"


@dataclass(frozen=True)
class Outcome:
    case: Case
    candidates: Mapping[str, Candidate]
    buys: Sequence[Wanted]
    rules: Sequence[buying.Rule]  # those that are kept to
    left_out_by: Sequence[buying.Rule]  # those of them that left out something they would else have had
    most: float | None
    dear_from: float | None  # what costs more came last, since they named no price
    has_taste: bool
    wishes: Sequence[Wish]
    let_down: Mapping[str, Liked]
    not_taken: Mapping[str, str]  # a wine they like that is not in the case, to why
    missing: Mapping[Wanted, str]  # a kind they buy that is not in it, to why
    stock: Stock
    places: Places
    refused_makers: Set[str]  # words of their names
    not_by: Set[str]  # those, and the words of makers they complained of
    asks: Sequence[str]
    understood: str | None  # what was left out by their words
    remarks: Sequence[str]


def plan(con: duckdb.DuckDBPyConnection, asked: Asked, before: Before) -> Outcome:
    """Each kind they buy gets a place, the wines they like come next, and the rest is near to what they like."""
    outcome = _outcome(Buyer(con, asked, before), asked, before)
    if asked.budget is None or outcome.case.total == asked.size:
        return outcome
    # By the usual prices the budget is too small, so it goes by the cheaper bottles of each kind.
    even = asked.budget / asked.size
    lower = replace(asked, budget=None, most=min(even, asked.most or even))
    return _outcome(Buyer(con, lower, before), lower, before)


def _outcome(buyer: Buyer, asked: Asked, before: Before) -> Outcome:
    candidates = {c.name: c for c in buyer.candidates()}
    counts = [buyer.counting(name, candidates) for _, name in asked.numbers]
    options, against = _sorted_out(buyer, asked, candidates, counts)

    def made_of(some: Sequence[Option]) -> Case:
        numbers = [n for n, _ in asked.numbers]
        return compose(
            some, asked.size, groups=len(buyer.buys), numbers=numbers, former=asked.keep, budget=asked.budget
        )

    sure = [o for o in options if not candidates[o.name].not_known]
    case = made_of(sure)
    if len(sure) < len(options) and (case.total < asked.size or case.is_over_the_most):
        case = made_of(options)
    none_of = {name for (n, _), names in zip(asked.numbers, counts, strict=True) if not n for name in names}
    return Outcome(
        case=case,
        candidates=candidates,
        buys=buyer.buys,
        rules=buyer.rules,
        left_out_by=list(dict.fromkeys(a.rule for a in against.values() if a.rule)),
        most=buyer.most,
        dear_from=None if buyer.most or asked.budget else buyer.dear_from,
        has_taste=buyer.has_taste,
        wishes=buyer.wishes,
        let_down=buyer.let_down,
        not_taken={
            name: against[name].why if name in against else _why_no_room(c, asked, none_of)
            for name, c in candidates.items()
            if c.wine and name not in case.bottles
        },
        missing=_missing(buyer.buys, case, options, candidates, against),
        stock=buyer.stock,
        places=buyer.places,
        refused_makers=buyer.refused_makers,
        not_by=buyer.not_by,
        asks=buyer.asks,
        understood=buyer.understood(),
        remarks=[*buyer.remarks, *buyer.beyond_their_rules()],
    )


def _sorted_out(
    buyer: Buyer, asked: Asked, candidates: Mapping[str, Candidate], counts: Sequence[set[str]]
) -> tuple[list[Option], dict[str, Against]]:
    """What may go in, and what speaks against the others."""
    options: list[Option] = []
    against: dict[str, Against] = {}
    for name, candidate in candidates.items():
        counted = frozenset(i for i, names in enumerate(counts) if name in names)
        wished = max((asked.numbers[i][0] for i in counted if buyer.names_a_wine(i, candidates)), default=0)
        if reason := buyer.against(candidate, is_wished=bool(wished) or name in asked.keep):
            against[name] = reason
        else:
            options.append(buyer.option(candidate, counted, wished))
    return options, against


def _why_no_room(candidate: Candidate, asked: Asked, none_of: set[str]) -> str:
    if candidate.name in none_of:
        return "you asked for none"
    if asked.budget and (candidate.usd or 0) > asked.budget / asked.size:
        return "it takes too much of the budget"
    return _NO_ROOM


def _missing(
    buys: Sequence[Wanted],
    case: Case,
    options: Sequence[Option],
    candidates: Mapping[str, Candidate],
    against: Mapping[str, Against],
) -> dict[Wanted, str]:
    """The kinds they buy that are not in the case, to why."""
    found = {}
    for i, kind in enumerate(buys):
        if any(i in case.options[name].of for name in case.bottles):
            continue
        reasons = (a.why for name, a in against.items() if kind.holds(candidates[name].kind))
        found[kind] = _NO_ROOM if any(i in o.of for o in options) else _most_often(reasons)
    return found


def _most_often(reasons: Iterable[str]) -> str:
    said = Counter(reasons).most_common(1)
    return said[0][0] if said else "no kind of it is on record"
