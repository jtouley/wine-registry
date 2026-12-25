"""What a case still has room for: whether its other bottles can be found among the options, so that every number is met, and
what they cost at least."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import accumulate, chain, repeat
from typing import Protocol


class Option(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def usd(self) -> float | None: ...
    @property
    def counted(self) -> frozenset[int]: ...


@dataclass(frozen=True)
class Range:
    """So many bottles in all of what a number counts. `most` None: there is no end to it."""

    least: int
    most: int | None

    def holds(self, count: int) -> bool:
        return self.least <= count and (self.most is None or count <= self.most)


type _State = tuple[int, tuple[int, ...]]  # bottles still to find, and how many each number has


class Room:
    """`most` is how many of one option may be taken, and `even` stands for a price that nobody knows."""

    def __init__(
        self, options: Iterable[Option], size: int, numbers: Sequence[Range], most: int, even: float = 0
    ) -> None:
        self.size, self.numbers, self.most, self.even = size, numbers, most, even
        groups: dict[frozenset[int], list[Option]] = {}
        for option in options:
            groups.setdefault(option.counted, []).append(option)
        for of_it in groups.values():
            of_it.sort(key=self.price)
        # What counts for no number comes last, so that few ways are left to look at.
        self._groups = sorted(groups.items(), key=lambda g: (not g[0], sorted(g[0])))
        # A number is settled behind the last group that counts for it.
        self._last = {i: k for k, (counted, _) in enumerate(self._groups) for i in counted}

    def price(self, option: Option) -> float:
        return self.even if option.usd is None else option.usd

    def least(self, bottles: Mapping[str, int], counts: Sequence[int]) -> float | None:
        """What the bottles that are missing cost at least, or None when no choice of them meets every number. `counts` are
        those that each number has already."""
        left = self.size - sum(bottles.values())
        if left < 0 or any(
            n.most is not None and has > n.most for n, has in zip(self.numbers, counts, strict=True)
        ):
            return None
        ways: dict[_State, float] = {(left, tuple(counts)): 0.0}
        self._settle(ways, -1)
        for k, (counted, options) in enumerate(self._groups):
            room = (repeat(self.price(o), max(0, self.most - bottles.get(o.name, 0))) for o in options)
            cost = [0.0, *accumulate(sorted(chain.from_iterable(room))[:left])]
            ways = self._further(ways, counted, cost)
            self._settle(ways, k)
        return min((spent for (missing, _), spent in ways.items() if not missing), default=None)

    def _further(
        self, ways: Mapping[_State, float], counted: frozenset[int], cost: Sequence[float]
    ) -> dict[_State, float]:
        """Each way with so many bottles more of one group, by the cheapest of it."""
        found: dict[_State, float] = {}
        for (left, counts), spent in ways.items():
            for more in range(min(left, len(cost) - 1) + 1):
                has = tuple(self._up_to(i, n + more) if i in counted else n for i, n in enumerate(counts))
                if any((most := self.numbers[i].most) is not None and has[i] > most for i in counted):
                    break
                state = (left - more, has)
                found[state] = min(found.get(state, float("inf")), spent + cost[more])
        return found

    def _up_to(self, number: int, count: int) -> int:
        """Of "at least four" a fifth changes nothing."""
        wanted = self.numbers[number]
        return min(count, wanted.least) if wanted.most is None else count

    def _settle(self, ways: dict[_State, float], k: int) -> None:
        """Drops the ways that miss a number to which no later group adds."""
        done = [i for i in range(len(self.numbers)) if self._last.get(i, -1) == k]
        for state in [s for s in ways if any(not self.numbers[i].holds(s[1][i]) for i in done)]:
            del ways[state]
