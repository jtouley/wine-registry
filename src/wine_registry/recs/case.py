"""How many bottles of what go into a case, by the rules in config `case`. The same options always give the same case."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from . import config


@dataclass(frozen=True)
class Option:
    """A kind of wine that may go in."""

    name: str
    places: Sequence[str]  # its place and those above it
    region: str
    look: tuple[
        object, ...
    ]  # its colour and grape: two kinds with the same, one inside the other's place, are one
    order: tuple[float, ...]  # smaller goes first: how well it suits, then what else counts
    again: int = (
        0  # bottles still wanted of a wine they like; 0 for any other kind, and for one they have enough of
    )
    is_liked: bool = False  # it is a wine they like, whether they need more of it or not
    usd: float | None = None  # what a bottle usually costs
    is_named: bool = False  # it is the very wine they say they buy
    is_new: bool = False
    is_near: bool = False  # near to what they like
    is_poor: bool = False  # far from it
    near_to: str | None = None
    of: frozenset[int] = frozenset()  # the kinds they buy that it belongs to
    counted: frozenset[int] = frozenset()  # the numbers they gave that count it
    may_be_dear: bool = False  # nobody knows whether it keeps to the price they named


@dataclass
class Case:
    """`numbers` are totals they gave: so many bottles of whatever Option.counted says belongs to each. `budget` is for all
    bottles together."""

    size: int
    options: Mapping[str, Option]
    numbers: Sequence[int] = ()
    budget: float | None = None
    bottles: dict[str, int] = field(default_factory=dict)
    is_over_the_most: bool = False  # a kind had to be taken more often than the rules want

    @property
    def total(self) -> int:
        return sum(self.bottles.values())

    def _is_affordable(self, option: Option) -> bool:
        """Whether one more leaves enough money for the bottles still to come, at the price of the cheaper kinds."""
        if self.budget is None:
            return True
        even = self.budget / self.size
        spent = sum(n * (self.options[name].usd or even) for name, n in self.bottles.items())
        prices = sorted(o.usd for o in self.options.values() if o.usd and o.is_near)
        cheap = min(prices[min(len(prices), self.size) // 2 - 1] if len(prices) > 1 else 0, 0.75 * even)
        return spent + (option.usd or even) + (self.size - self.total - 1) * cheap <= self.budget

    def _counted(self, number: int, wanted: bool = True) -> int:
        return sum(n for name, n in self.bottles.items() if (number in self.options[name].counted) is wanted)

    def has_room(self, option: Option) -> bool:
        """Whether one more keeps every number they gave within reach."""
        return (
            self.total < self.size
            and self._is_affordable(option)
            and all(
                self._counted(i) < n if i in option.counted else self._counted(i, False) < self.size - n
                for i, n in enumerate(self.numbers)
            )
        )

    def of_group(self, group: int) -> int:
        return sum(n for name, n in self.bottles.items() if group in self.options[name].of)

    def add(self, option: Option) -> bool:
        if not self.has_room(option):
            return False
        self.bottles[option.name] = self.bottles.get(option.name, 0) + 1
        return True

    def raise_to(self, most: Callable[[Option], int]) -> None:
        """One more of each line in turn, the first lines first, up to so many of each."""
        grows = True
        while grows:
            grows = False
            for name in list(self.bottles):
                if self.bottles[name] < most(self.options[name]):
                    grows |= self.add(self.options[name])

    def best_of(self, options: Iterable[Option], *, is_any: bool = False) -> Option | None:
        """The one to take next: first what suits best, among those what brings variety, then what is easiest to find."""
        lines = [self.options[name] for name in self.bottles]
        rules = config()["case"]

        def is_open(o: Option) -> bool:
            """Two kinds of one region and two of one grape do, and from one place one of a colour."""
            others = [x for x in lines if not x.is_liked]
            is_varied = (
                sum(x.region == o.region for x in others) < rules["per_region"]
                and sum(x.look == o.look for x in others) < rules["per_look"]
                and not any((x.places[0], x.look[0]) == (o.places[0], o.look[0]) for x in others)
            )
            return o.name not in self.bottles and self.has_room(o) and (is_any or is_varied)

        def key(o: Option) -> tuple[float, ...]:
            alike = sum(o.near_to is not None and x.near_to == o.near_to for x in lines)
            alike += sum(x.look == o.look for x in lines)
            there = min((self.of_group(g) for g in o.of), default=0)
            return (o.order[0], alike, there, sum(x.region == o.region for x in lines), *o.order[1:])

        free = [o for o in options if is_open(o) and not any(_is_part_of(o, x) for x in lines)]
        return min(free, key=key, default=None)

    def keep(self, former: Mapping[str, int]) -> None:
        """The case as it was, less what their numbers and the size leave no room for."""
        self.bottles = {name: n for name, n in former.items() if n}
        for i, number in enumerate(self.numbers):
            while self._counted(i) > number:
                self._take_one([n for n in self.bottles if i in self.options[n].counted])
            while self._counted(i, False) > self.size - number:
                self._take_one([n for n in self.bottles if i not in self.options[n].counted])
        while self.total > self.size:
            self._take_one(list(self.bottles))

    def _take_one(self, lines: Sequence[str]) -> None:
        """One bottle less, from where it is missed least: never the last from a place they buy from, if it can be helped."""

        def key(name: str) -> tuple[int, ...]:
            option, last = self.options[name], self.bottles[name] == 1
            alone = last and any(
                all(x == name or group not in self.options[x].of for x in self.bottles) for group in option.of
            )
            return (alone, last, option.is_liked, -self.bottles[name], -lines.index(name))

        name = min(lines, key=key)
        self.bottles[name] -= 1
        if not self.bottles[name]:
            del self.bottles[name]


def _is_part_of(one: Option, other: Option) -> bool:
    """Whether they are the same wine by a wider and a narrower place, as Chablis and its Premier Cru."""
    return one.look == other.look and (one.places[0] in other.places or other.places[0] in one.places)


def compose(
    options: Sequence[Option],
    size: int,
    *,
    groups: int = 0,
    numbers: Sequence[int] = (),
    former: Mapping[str, int] | None = None,
    budget: float | None = None,
) -> Case:
    """A case of `size` bottles, fewer only when the options don't give more. `groups` are the kinds they buy, each of
    which gets a line where there is one for it, before a wine they like gets a second bottle. What stood in the `former`
    case stays as far as the numbers allow."""
    rules = config()["case"]
    case = Case(size, {o.name: o for o in options}, numbers, budget)
    if former:
        case.keep(former)
    liked = [o for o in options if o.again]
    others = [o for o in options if not o.is_liked]
    share = max(1, round(rules["again_share"] * size))
    if size >= groups:  # else there is no place for each, and what they like goes first
        share_of_each = max(1, round(rules["share_of_even"] * size / groups)) if groups > 1 else 1
        _add_groups(case, groups, [*liked, *others], share_of_each)
    for turn in range(1, rules["enough"] + 1):
        for option in liked:
            had = case.bottles.get(option.name, 0)
            if had < min(turn, option.again) and _of(case, liked) < share:
                case.add(option)
    _add_new(case, others)
    _fill(case, others, rules)
    return case


def _of(case: Case, options: Iterable[Option]) -> int:
    return sum(case.bottles.get(o.name, 0) for o in options)


def _add(case: Case, option: Option | None) -> bool:
    return option is not None and case.add(option)


def _add_groups(case: Case, groups: int, options: Sequence[Option], share: int) -> None:
    """The first of each may be new to them. After that what is near and known, else another bottle of what is there."""
    for turn in range(1, share + 1):
        for group in range(groups):
            if case.of_group(group) >= turn:
                continue
            of_it = [o for o in options if group in o.of]
            known = [o for o in of_it if o.is_near and not o.is_new]
            named = [o for o in of_it if o.is_named]
            if not _add(case, case.best_of(named or of_it if turn == 1 else known)):
                lines = [
                    o
                    for o in of_it
                    if 0 < case.bottles.get(o.name, 0) < (o.again or config()["case"]["others"])
                ]
                _add(case, min(lines, key=lambda o: case.bottles[o.name], default=None))


def _add_new(case: Case, others: Sequence[Option]) -> None:
    rules = config()["case"]
    wanted = min(rules["most_new"], max(1, case.size // rules["one_new_in"]))
    new = [o for o in others if o.is_new and o.is_near]
    while sum(case.options[name].is_new for name in case.bottles) < wanted and _add(case, case.best_of(new)):
        pass


def _fill(case: Case, others: Sequence[Option], rules: Mapping[str, int]) -> None:
    """The rest, from what they would mind least to what bends the rules."""

    def usual(o: Option) -> int:
        return 0 if o.is_liked else 1 if o.is_new else rules["others"]

    case.raise_to(usual)
    near = [o for o in others if o.is_near]
    known = [o for o in near if not o.is_new]
    not_poor = [o for o in others if not o.is_poor]
    for options, is_any in ((known, False), (near, False), (near, True), (not_poor, False)):
        while _add(case, case.best_of(options, is_any=is_any)):
            case.raise_to(usual)
    case.raise_to(lambda o: o.again)
    case.raise_to(lambda o: 0 if o.is_liked or o.is_new else rules["most"])
    case.raise_to(lambda o: rules["most"] if o.again else 0)
    while _add(case, case.best_of(case.options.values(), is_any=True)):
        case.raise_to(lambda o: o.again or usual(o))
    _go_over(case, rules["most"])


def _go_over(case: Case, most: int) -> None:
    """More of each than the rules want, one after the other, when nothing else is left."""
    while case.total < case.size and case.bottles and most <= case.size:
        before = case.total
        case.raise_to(_up_to(most))
        case.is_over_the_most |= most > config()["case"]["most"] and case.total > before
        most += 1


def _up_to(most: int) -> Callable[[Option], int]:
    return lambda option: min(most, config()["case"]["most"]) if option.may_be_dear else most
