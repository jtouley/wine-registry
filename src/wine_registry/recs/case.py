"""How many bottles of what go into a case, by the rules in config `case`. The same options always give the same case."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from . import config
from .room import Range, Room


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
    mix: object = None  # as many of each: their colours, when nothing is known of what they like


@dataclass
class Case:
    """`numbers` are totals they gave: so many bottles of whatever Option.counted says belongs to each. `budget` is for all
    bottles together, and `most_of_one` holds for each kind."""

    size: int
    options: Mapping[str, Option]
    numbers: Sequence[Range] = ()
    budget: float | None = None
    most_of_one: int | None = None
    bottles: dict[str, int] = field(default_factory=dict)
    room: Room | None = field(init=False)  # None: no case can be made of these options
    _known: dict[Hashable, float | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.room = self._found_room({})

    def _found_room(self, bottles: Mapping[str, int], *, is_free: bool = True) -> Room | None:
        """What the bottles beside these are counted on: a few each of what is near to what they like, and more of each, or of
        anything, only when a case can't be made otherwise. When not `is_free` never more than the rules want."""
        rules, every = config()["case"], list(self.options.values())
        near = [o for o in every if o.is_near or o.is_liked]
        steps = [(near, rules["others"]), (near, rules["most"]), (every, rules["most"])]
        steps += [(every, most) for most in range(rules["most"] + 1, self.size + 1) if is_free]
        for options, most in steps:
            room = Room(options, self.size, self.numbers, min(most, self.most_of_one or most), self._even)
            if self._can_be_filled(room, bottles):
                return room
        return None

    @property
    def _even(self) -> float:
        return (self.budget or 0) / self.size

    def _can_be_filled(self, room: Room, bottles: Mapping[str, int]) -> bool:
        rest = room.least(bottles, self._counts(bottles))
        return rest is not None and (self.budget is None or self._spent(bottles) + rest <= self.budget)

    def _spent(self, bottles: Mapping[str, int]) -> float:
        prices = ((n, self.options[name].usd) for name, n in bottles.items())
        return sum(n * (self._even if usd is None else usd) for n, usd in prices)

    def _counts(self, bottles: Mapping[str, int]) -> tuple[int, ...]:
        return tuple(
            sum(n for name, n in bottles.items() if i in self.options[name].counted)
            for i in range(len(self.numbers))
        )

    @property
    def total(self) -> int:
        return sum(self.bottles.values())

    @property
    def is_whole(self) -> bool:
        """Every bottle is there, every number is met, and the budget is kept."""
        return (
            self.room is not None and self.total == self.size and self._can_be_filled(self.room, self.bottles)
        )

    @property
    def is_over_the_most(self) -> bool:
        """A kind had to be taken more often than the rules want."""
        most = config()["case"]["most"]
        return any(n > max(most, self.options[name].again) for name, n in self.bottles.items())

    def has_room(self, option: Option) -> bool:
        """Whether one more leaves every number, the size and the budget within reach."""
        has = self.bottles.get(option.name, 0)
        if not self.room or self.total >= self.size or has >= (self.most_of_one or self.size):
            return False
        if (
            self.budget is None
        ):  # then all of those that count for the same are alike, but for how many are left
            alike: Hashable = (option.counted, has < self.room.most)
            if alike not in self._known:
                self._known[alike] = float(self._can_be_filled(self.room, self._with(option)))
            return bool(self._known[alike])
        if option.counted not in self._known:
            counts = [n + (i in option.counted) for i, n in enumerate(self._counts(self.bottles))]
            self._known[option.counted] = self.room.least(self.bottles | {"": 1}, counts)
        rest = self._known[option.counted]
        is_cheap = rest is not None and self._spent(self._with(option)) + rest <= self.budget
        return is_cheap and self._can_be_filled(self.room, self._with(option))

    def _with(self, option: Option) -> dict[str, int]:
        return self.bottles | {option.name: self.bottles.get(option.name, 0) + 1}

    def of_group(self, group: int) -> int:
        return sum(n for name, n in self.bottles.items() if group in self.options[name].of)

    def add(self, option: Option) -> bool:
        if not self.has_room(option):
            return False
        self.bottles = self._with(option)
        self._known.clear()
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
            return o.name not in self.bottles and (is_any or is_varied)

        def key(o: Option) -> tuple[float, ...]:
            alike = sum(o.near_to is not None and x.near_to == o.near_to for x in lines)
            alike += sum(x.look == o.look for x in lines)
            there = min((self.of_group(g) for g in o.of), default=0)
            mixed = sum(n for name, n in self.bottles.items() if o.mix and self.options[name].mix == o.mix)
            return (o.order[0], mixed, alike, there, sum(x.region == o.region for x in lines), *o.order[1:])

        free = [o for o in options if is_open(o) and not any(_is_part_of(o, x) for x in lines)]
        return next((o for o in sorted(free, key=key) if self.has_room(o)), None)

    @property
    def new(self) -> int:
        return sum(self.options[name].is_new for name in self.bottles)

    def keep(self, former: Mapping[str, int]) -> None:
        """The case as it was, less what is no option any more, and what their numbers, the size or the budget leave no room
        for. One bottle less of a line goes before a case that is filled up with too many of another."""
        most = self.most_of_one or self.size
        had = {name: min(n, most) for name, n in former.items() if n and name in self.options}
        for is_free in (False, True):
            self.bottles, room = dict(had), None
            while self.bottles and not (room := self._found_room(self.bottles, is_free=is_free)):
                self._take_one(self._in_the_way(is_free=is_free))
            if room:
                self.room = room
                return

    def _in_the_way(self, *, is_free: bool) -> list[str]:
        """The lines one of which has to go: any that makes room at once, else what there is too much of."""
        if helps := [name for name in self.bottles if self._found_room(self._without(name), is_free=is_free)]:
            return helps
        for i, (number, has) in enumerate(zip(self.numbers, self._counts(self.bottles), strict=True)):
            of_it = [name for name in self.bottles if i in self.options[name].counted]
            others = [name for name in self.bottles if name not in of_it]
            if of_it and number.most is not None and has > number.most:
                return of_it
            if others and self.size - self.total < number.least - has:
                return others
        dearest = max(self.options[name].usd or 0 for name in self.bottles)
        return [name for name in self.bottles if (self.options[name].usd or 0) == dearest]

    def _without(self, name: str) -> dict[str, int]:
        """One bottle less of it."""
        return {k: left for k, n in self.bottles.items() if (left := n - (k == name))}

    def _take_one(self, lines: Sequence[str]) -> None:
        """One bottle less, from where it is missed least: never the last from a place they buy from, if it can be helped."""

        def key(name: str) -> tuple[int, ...]:
            option, last = self.options[name], self.bottles[name] == 1
            alone = last and any(
                all(x == name or group not in self.options[x].of for x in self.bottles) for group in option.of
            )
            return (alone, last, option.is_liked, -self.bottles[name], -lines.index(name))

        self.bottles = self._without(min(lines, key=key))


def _is_part_of(one: Option, other: Option) -> bool:
    """Whether they are the same wine by a wider and a narrower place, as Chablis and its Premier Cru."""
    return one.look == other.look and (one.places[0] in other.places or other.places[0] in one.places)


def compose(
    options: Sequence[Option],
    size: int,
    *,
    groups: int = 0,
    numbers: Sequence[Range] = (),
    former: Mapping[str, int] | None = None,
    budget: float | None = None,
    most_of_one: int | None = None,
) -> Case:
    """A case of `size` bottles that meets every number and keeps the budget, or an empty one when the options don't give it.
    `groups` are the kinds they buy, each of which gets a line where there is one for it, before a wine they like gets a
    second bottle. What stood in the `former` case stays as far as the numbers and the budget allow."""
    rules = config()["case"]
    case = Case(size, {o.name: o for o in options}, numbers, budget, most_of_one)
    if case.room is None:
        return case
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
    for turn in range(1, share + 1):
        for group in range(groups):
            if case.of_group(group) < turn:
                _add_of_group(case, [o for o in options if group in o.of], is_first=turn == 1)


def _add_of_group(case: Case, of_it: Sequence[Option], *, is_first: bool) -> None:
    """The first of each may be new to them, as long as not too much is. After that what is near and known, else another
    bottle of what is there."""
    known = [o for o in of_it if not o.is_new]
    named = [o for o in of_it if o.is_named]
    some = named or (of_it if case.new < _new_wanted(case) else known)
    is_in = _add(case, case.best_of(some if is_first else [o for o in known if o.is_near]))
    if not is_in and not _add_to_a_line(case, of_it) and is_first:
        _add(case, case.best_of(of_it))


def _add_to_a_line(case: Case, of_it: Sequence[Option]) -> bool:
    others = config()["case"]["others"]
    lines = [o for o in of_it if 0 < case.bottles.get(o.name, 0) < (o.again or others)]
    return _add(case, min(lines, key=lambda o: case.bottles[o.name], default=None))


def _new_wanted(case: Case) -> int:
    rules = config()["case"]
    return min(int(rules["most_new"]), max(1, case.size // int(rules["one_new_in"])))


def _add_new(case: Case, others: Sequence[Option]) -> None:
    new = [o for o in others if o.is_new and o.is_near]
    while case.new < _new_wanted(case) and _add(case, case.best_of(new)):
        pass


def _fill(case: Case, others: Sequence[Option], rules: Mapping[str, int]) -> None:
    """The rest, from what they would mind least to what bends the rules."""
    case.raise_to(_usually)
    known = [o for o in others if o.is_near and not o.is_new]
    not_poor = [o for o in others if not o.is_poor and not o.is_new]
    near = [o for o in others if o.is_near]
    for options, is_any in ((known, False), (known, True), (not_poor, False), (near, True)):
        _add_each(case, options, _usually, is_any=is_any)
    case.raise_to(lambda o: o.again)
    case.raise_to(lambda o: 0 if o.is_liked or o.is_new else rules["most"])
    case.raise_to(lambda o: rules["most"] if o.again else 0)
    _add_each(case, list(case.options.values()), lambda o: o.again or _usually(o), is_any=True)
    _go_over(case, rules["most"])


def _usually(option: Option) -> int:
    """How many bottles of a kind that nobody gave a number for."""
    if option.is_liked:
        return 0
    return 1 if option.is_new else int(config()["case"]["others"])


def _add_each(case: Case, options: Sequence[Option], most: Callable[[Option], int], *, is_any: bool) -> None:
    while _add(case, case.best_of(options, is_any=is_any)):
        case.raise_to(most)


def _go_over(case: Case, most: int) -> None:
    """More of each than the rules want, one after the other, when nothing else is left. Last whatever there is room for: the
    same wine by a wider and a narrower place, say."""
    while case.total < case.size and most <= case.size:
        case.raise_to(lambda _, most=most: most)  # type: ignore[misc]
        most += 1
    while case.total < case.size and _add(case, next(filter(case.has_room, case.options.values()), None)):
        pass
