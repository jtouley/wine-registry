"""Why there is no case: the one thing that is in the way, as a question. No short case, no broken rule and no higher price."""

from __future__ import annotations

from collections.abc import Iterator, Sequence, Set
from dataclasses import dataclass, replace

from . import clean, dollars, quoted
from .asked import Asked
from .case import Case
from .plan import Number, Outcome

_ASK = "Ask them, and call again with what they say."
_WITHOUT = "Ask them. When they say so, call again with without_rules: that changes nothing in what is saved."


@dataclass(frozen=True)
class InTheWay:
    question: str
    then: str = _ASK


def in_the_way(outcome: Outcome, asked: Asked) -> InTheWay:
    """The narrowest thing that explains it goes first: a number by itself, then all of them, then the limits."""
    reasons = (
        _of_one_number(outcome, asked),
        _of_the_sum(outcome.numbers, asked.size),
        _of_the_rest(outcome, asked),
        _of_a_limit(outcome, asked),
        _of_a_rule(outcome, asked),
        _of_the_kinds(outcome, asked),
    )
    return next(filter(None, reasons), InTheWay(f"{_together(outcome.numbers, asked)}. What may give way?"))


def _of_one_number(outcome: Outcome, asked: Asked) -> InTheWay | None:
    """No wine that it counts can go in, or too few with what may be taken of each."""
    there = {o.name for o in outcome.options}
    for number in outcome.numbers:
        if not number.bottles.least or number.names & there:
            continue
        said = quoted(number.said, 80)
        if not number.names:
            return InTheWay(f"{said} can't be met: no such wine is on record here. What shall it be instead?")
        best = next(name for name in outcome.candidates if name in number.names)
        against = outcome.against[best]
        if against.rule:
            return InTheWay(f"{said} can't be met: {against.why}. {_LEAVE_IT}", _WITHOUT)
        return InTheWay(f"{said} can't be met: {against.why}. {_OTHERWISE}")
    return None


_LEAVE_IT = "Shall I leave that rule aside for this case, or shall it be something else?"
_OTHERWISE = "What shall I change, the number or that?"


def _of_the_sum(numbers: Sequence[Number], size: int) -> InTheWay | None:
    """ "6 red" and "3 rosé" of six. Only numbers that share no wine can be added up."""
    apart: list[Number] = []
    for number in sorted(numbers, key=lambda n: -n.bottles.least):
        if number.bottles.least and not any(number.names & other.names for other in apart):
            apart.append(number)
    if (wanted := sum(n.bottles.least for n in apart)) <= size:
        return None
    are = "is" if len(apart) == 1 else "are"
    least = "" if all(n.bottles.least == n.bottles.most for n in apart) else "at least "
    return InTheWay(
        f"{_listed(apart)} {are} {least}{wanted} bottles, and the case has {size}. Shall the case be larger, or which number"
        " smaller?"
    )


def _of_the_rest(outcome: Outcome, asked: Asked) -> InTheWay | None:
    """Every wine that is left counts for a number, and all of them together are too few."""
    numbers = [n for n in outcome.numbers if n.bottles.most is not None]
    counted: Set[str] = {name for n in numbers for name in n.names}
    most = sum(n.bottles.most or 0 for n in numbers)
    if not numbers or most >= asked.size or any(o.name not in counted for o in outcome.options):
        return None
    left = asked.size - most
    return InTheWay(
        f"{_listed(numbers)} {'is' if len(numbers) == 1 else 'are'} {most} of {asked.size} bottles, and by your words nothing"
        f" else may go in. What shall the other {left} be?"
    )


def _of_a_limit(outcome: Outcome, asked: Asked) -> InTheWay | None:
    """One that would do if it were given up: how many of one wine, or what they may cost together."""
    names = " and ".join(filter(None, (_listed(outcome.numbers), _kinds(asked))))
    of_these = f" of {names}" if names else ""
    if asked.most_of_one and _can_be_made(outcome, replace(asked, most_of_one=None)):
        kinds = f"{len(outcome.options)} kind{'' if len(outcome.options) == 1 else 's'}"
        return InTheWay(
            f"With at most {asked.most_of_one} of any one wine I can't fill {asked.size} bottles{of_these}: {kinds} fit what"
            " you asked for. May there be more of one, or fewer bottles in all?"
        )
    if asked.budget is not None and _can_be_made(outcome, replace(asked, budget=None)):
        return InTheWay(
            f"{asked.size} bottles{of_these} cost more than {dollars(asked.budget)} together, by the prices on record. May it"
            " be more, or fewer bottles?"
        )
    return None


def _of_a_rule(outcome: Outcome, asked: Asked) -> InTheWay | None:
    if not outcome.left_out_by:
        return None
    rules = " and ".join(quoted(rule.words, 300) for rule in outcome.left_out_by)
    return InTheWay(
        f"With your rule {rules}, too little is left for {asked.size} bottles of what you asked for. {_LEAVE_IT}",
        _WITHOUT,
    )


def _of_the_kinds(outcome: Outcome, asked: Asked) -> InTheWay | None:
    if outcome.most is not None:
        return InTheWay(
            f"Too few kinds of what you asked for cost {dollars(outcome.most)} a bottle or less. May a bottle cost more, or may"
            " it be something else?"
        )
    if outcome.options:
        return None
    why = "; ".join(f"{clean(name, 80)}: {why}" for name, why in outcome.missing.items())
    return InTheWay(
        f"Nothing on record fits all you asked for{f' ({why})' if why else ''}. What may give way, or what else shall it be?"
    )


def _can_be_made(outcome: Outcome, asked: Asked) -> bool:
    numbers = [n.bottles for n in outcome.numbers]
    options = {o.name: o for o in outcome.options}
    return Case(asked.size, options, numbers, asked.budget, asked.most_of_one).room is not None


def _together(numbers: Sequence[Number], asked: Asked) -> str:
    return f"{_listed(numbers) or 'What you asked for'} can't all be met in a case of {asked.size}"


def _kinds(asked: Asked) -> str:
    return " or ".join(clean(name, 60) for name in asked.only_from)


def _listed(numbers: Sequence[Number]) -> str:
    *first, last = list(_quoted(numbers)) or [""]
    return f"{', '.join(first)} and {last}" if first else last


def _quoted(numbers: Sequence[Number]) -> Iterator[str]:
    yield from (quoted(n.said, 80) for n in numbers)
