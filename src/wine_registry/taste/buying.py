"""The rules somebody buys by: "of German wine only Riesling", "nothing from Spain except Priorat".

A rule limits what is suggested for buying, and nothing that is suggested from their own cellar. It is no liking and no
dislike. Whether a wine passes has three answers, because often nobody knows its grapes: yes, no, and can't tell with
the reason, which has to be said. taste.habits keeps what they say.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby, product
from typing import Any

import duckdb

from .. import contracts, ontology, queries, settings

ROLES = ("within", "only", "never", "except")  # what a kind of wine does in a rule
_ELSEWHERE, _ANOTHER = "elsewhere", "another"  # a place and a grape that no rule names
_WIDE = (
    "country",
    "region",
    "subregion",
)  # a wine with only such a place on record can be from any part of it


@dataclass(frozen=True)
class Answer:
    """Whether a wine passes: True, False, or None when nobody can tell, with what isn't known of it. To be read from
    `allowed`: it has no truth value of its own, so that can't tell is never taken for a yes or a no."""

    allowed: bool | None
    unknown: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        raise TypeError("an Answer is yes, no or can't tell: look at `allowed`")


_YES, _NO = Answer(True), Answer(False)


def _not(answer: Answer) -> Answer:
    return answer if answer.allowed is None else Answer(not answer.allowed)


def _all(answers: Iterable[Answer]) -> Answer:
    unknown: list[str] = []
    for answer in answers:
        if answer.allowed is False:
            return _NO
        unknown += answer.unknown
    return Answer(None, tuple(dict.fromkeys(unknown))) if unknown else _YES


def _any(answers: Iterable[Answer]) -> Answer:
    return _not(_all(map(_not, answers)))


@dataclass(frozen=True)
class Wine:
    """What is on record of a wine: its place and all that this lies in, its grapes, its colour, whether it sparkles."""

    places: Collection[str] = ()
    grapes: Collection[str] = ()
    colour: str | None = None
    is_sparkling: bool | None = None


@dataclass(frozen=True)
class Kind:
    """A kind of wine. Every part that is given has to hold."""

    place: str | None = None  # an appellation_id, of a country or a region too
    grape: str | None = None
    colour: str | None = None
    sparkling: bool | None = None

    def holds(self, wine: Wine) -> Answer:
        parts = (
            self._colour,
            self._sparkling,
            self._place,
            self._grape,
        )  # what is quickly settled comes first
        return _all(part(wine) for part in parts)

    def _place(self, wine: Wine) -> Answer:
        if self.place is None or self.place in wine.places:
            return _YES
        if not wine.places:
            return Answer(None, ("its place isn't on record",))
        # A wine that is known only by a wider place, France for Chablis, can be from there.
        around = [place for place in ontology.path(self.place) if place in wine.places]
        if len(around) < len(set(wine.places)) or ontology.entry("place", around[-1])["level"] not in _WIDE:
            return _NO
        return Answer(None, (f"its place is on record only as {ontology.name('place', around[-1])}",))

    def _grape(self, wine: Wine) -> Answer:
        if self.grape is None or self.grape in wine.grapes:
            return _YES
        is_blend = any(ontology.entry("grape", grape).get("is_blend") for grape in wine.grapes)
        colour = ontology.entry("grape", self.grape).get("colour")
        is_of_another_colour = (colour, wine.colour) == ("white", "red") or (
            (colour, wine.colour, wine.is_sparkling) == ("red", "white", False)
        )
        if is_of_another_colour or (wine.grapes and not is_blend):
            return _NO
        why = "it is on record as a blend, without its grapes" if is_blend else "its grapes aren't on record"
        return Answer(None, (why + self._usually(wine),))

    def _usually(self, wine: Wine) -> str:
        """That the grape is a usual one where the wine comes from: said beside the answer, and no answer."""
        known = [place for place in wine.places if place != _ELSEWHERE]
        place = max(known, key=lambda one: len(ontology.path(one)), default=None)
        if place is None or self.grape not in ontology.entry("place", place).get("grapes", ()):
            return ""
        return f" ({ontology.name('grape', str(self.grape))} is usual in {ontology.name('place', place)})"

    def _colour(self, wine: Wine) -> Answer:
        if self.colour is None or self.colour == wine.colour:
            return _YES
        return _NO if wine.colour else Answer(None, ("its colour isn't on record",))

    def _sparkling(self, wine: Wine) -> Answer:
        if self.sparkling is None or self.sparkling == wine.is_sparkling:
            return _YES
        return _NO if wine.is_sparkling is not None else Answer(None, ("nobody says whether it sparkles",))

    @property
    def called(self) -> str:
        sparkling = {True: "sparkling", False: "still", None: None}[self.sparkling]
        colour = {"rose": "rosé"}.get(self.colour or "", self.colour)
        what = ontology.name("grape", self.grape) if self.grape else "wine"
        where = f"from {ontology.name('place', self.place)}" if self.place else None
        return " ".join(filter(None, (sparkling, colour, what, where)))


@dataclass(frozen=True)
class Rule:
    """One limit: they buy `only` these, or `never` these `unless` it is one of those. It applies `within` some kinds of
    wine, else everywhere; "everything else" applies `outside` those that the same sentence speaks of apart."""

    words: str
    only: tuple[Kind, ...] = ()
    never: tuple[Kind, ...] = ()
    unless: tuple[Kind, ...] = ()
    within: tuple[Kind, ...] = ()
    outside: tuple[Kind, ...] = ()

    def allows(
        self,
        places: Collection[str],
        grapes: Collection[str],
        colour: str | None,
        is_sparkling: bool | None = None,
    ) -> Answer:
        """Whether they would buy a wine. `places` are its own and all that this lies in."""
        return self.passes(Wine(places, grapes, colour, is_sparkling))

    def passes(self, wine: Wine) -> Answer:
        def is_one_of(kinds: Sequence[Kind]) -> Answer:
            return _any(kind.holds(wine) for kind in kinds)

        def reasons_to_pass() -> Iterator[Answer]:
            if self.within:
                yield _not(is_one_of(self.within))
            yield is_one_of(self.outside)
            if self.only:
                yield is_one_of(self.only)
            else:
                yield _not(is_one_of(self.never))
                yield is_one_of(self.unless)

        return _any(reasons_to_pass())

    @property
    def said(self) -> str:
        """The rule in plain words, with where it applies."""
        where = f"of {listed(self.within)} " if self.within else "of all other wine " if self.outside else ""
        if self.only:
            return f"{where}you buy only {listed(self.only)}"
        return f"{where}you never buy {listed(self.never)}{self._except}"

    @property
    def leaves_out(self) -> str:
        """What is no longer suggested for buying."""
        where = (
            f"of {listed(self.within)}, " if self.within else "of all other wine, " if self.outside else ""
        )
        if self.only:
            return f"{where}all but {listed(self.only)}"
        return f"{where}{listed(self.never)}{self._except}"

    @property
    def _except(self) -> str:
        return f", except {listed(self.unless)}" if self.unless else ""


def rules(con: duckdb.DuckDBPyConnection) -> list[Rule]:
    """The rules in force today, which all have to hold."""
    sql = (
        "FROM fct_buying_habits WHERE to_confirm IS NULL AND (until IS NULL OR until >= ?)"
        " ORDER BY said_on, statement_id, position"
    )
    held = queries.rows(con, sql, [settings.today()])
    return [
        rule
        for _, lines in groupby(held, key=lambda line: line["statement_id"])
        for rule in rules_of(list(lines))
    ]


def allowed(every: Iterable[Rule], wine: Wine) -> Answer:
    """What all rules say of a wine together."""
    return _all(rule.passes(wine) for rule in every)


def rules_of(lines: Sequence[Mapping[str, Any]]) -> list[Rule]:
    """The rules that a statement comes to. A name that the ontology lacks can't be held against a wine, so it is left out,
    and with it a rule that has nothing else to go by."""
    parts: dict[int, dict[str, list[Kind]]] = {}
    without_scope = set()
    for line in lines:
        if line["habit"] not in ROLES:
            continue
        part = parts.setdefault(line["part"], {role: [] for role in ROLES})
        if line["not_known"] is None:
            part[line["habit"]].append(kind_of(line))
        elif line["habit"] == "within":
            without_scope.add(line["part"])
    scopes = tuple(kind for part in parts.values() if part["only"] for kind in part["within"])
    return [
        rule
        for number, part in parts.items()
        if number not in without_scope or part["within"]
        for rule in _rules_in(lines[0]["words"], part, scopes)
    ]


def _rules_in(words: str, part: Mapping[str, Sequence[Kind]], scopes: tuple[Kind, ...]) -> Iterator[Rule]:
    within = tuple(part["within"])
    if part["only"]:
        yield Rule(words, only=tuple(part["only"]), within=within, outside=() if within else scopes)
    if part["never"]:
        yield Rule(words, never=tuple(part["never"]), unless=tuple(part["except"]), within=within)


def kind_of(line: Mapping[str, Any]) -> Kind:
    return Kind(line["place"], line["grape"], line["colour"], line["is_sparkling"])


def listed(parts: Iterable[Kind | str]) -> str:
    *first, last = (part.called if isinstance(part, Kind) else part for part in parts)
    return f"{', '.join(first)} and {last}" if first else last


# --- whether rules go together ----------------------------------------------------------------------------------------


def leave_nothing(every: Sequence[Rule]) -> bool:
    """Whether no wine at all passes: two lists that were said on different days, say."""
    return bool(every) and not any(allowed(every, wine).allowed for wine in _examples(every))


def shut_each_other_out(some: Sequence[Rule], others: Sequence[Rule]) -> bool:
    """Whether something that one side says they buy can't be bought at all because of the other."""
    wines = list(_examples([*some, *others]))
    return any(
        not any(allowed(other, wine).allowed for wine in meant)
        for own, other in ((some, others), (others, some))
        for rule in own
        for kind in rule.only
        if (meant := [wine for wine in wines if _is_meant(wine, kind, rule, own)])
    )


def _is_meant(wine: Wine, kind: Kind, rule: Rule, own: Sequence[Rule]) -> bool:
    """Whether a wine is of a kind that a rule names as bought, where that rule applies."""
    scope = _any(one.holds(wine) for one in rule.within) if rule.within else _YES
    return bool(kind.holds(wine).allowed and scope.allowed and allowed(own, wine).allowed)


def _examples(every: Iterable[Rule]) -> Iterator[Wine]:
    """A wine of every sort that the rules can tell apart, with all of it known."""
    kinds = [k for r in every for k in (*r.only, *r.never, *r.unless, *r.within, *r.outside)]
    paths = {ontology.path(kind.place) for kind in kinds if kind.place}
    places = {path[:depth] for path in paths for depth in range(len(path) + 1)} | {()}
    grapes = {kind.grape for kind in kinds if kind.grape} | {_ANOTHER}
    for path, grape, colour, is_sparkling in product(
        sorted(places), sorted(grapes), contracts.enum("dim_wines", "colour"), (False, True)
    ):
        made = ontology.entry("place", path[-1]).get("colours", ()) if path else ()
        if not made or colour in made:
            yield Wine((*path, _ELSEWHERE), (grape,), colour, is_sparkling)
