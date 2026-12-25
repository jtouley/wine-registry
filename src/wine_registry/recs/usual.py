"""How the person wants wine to taste, and which kinds of wine usually do, beside the other kinds of their colour.

It says what a kind is usually like and never what a bottle is like: within one place nothing on record tells a fresh wine
from a flat one. For a word that no axis holds the reviews of a kind are
counted that use it.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from .. import settings
from ..taste import vocabulary
from . import MIDDLE, config
from .colour import colour_name
from .liking import Fit, Places, clauses
from .refusals import REFUSED, WANTED
from .reviewed import Kind
from .rules import how_met
from .said_before import Before
from .wishes import Taste, plain

_FOR_SURE = (WANTED, REFUSED)


@dataclass(frozen=True)
class Wish:
    """A quality they want in a wine, or one they don't want."""

    word: str
    says: Mapping[str, float]  # of the axes, from -1 to 1; empty for a word that is of none, as "earthy"
    is_unwanted: bool = False
    colour: str | None = None  # of the wines it was said of: "crisp whites"
    is_a_fault: bool = False  # they found it in a wine: that wines without it are what they like, nobody said

    @property
    def said(self) -> str:
        return f"not {self.word}" if self.is_unwanted else self.word

    @property
    def is_of_one_bottle(self) -> bool:
        """A light wine need not be thin: nothing says which kinds usually are."""
        return self.word in settings.ontology("wine_wishes")["of_one_bottle"]

    @property
    def in_descriptions(self) -> set[str]:
        """The words that say it of a wine: its own, and for a quality of an axis the others for the same end."""
        taste = self.taste
        others = (
            settings.ontology("wine_wishes")["tastes"].get(taste.axis, {}).get(taste.end, ()) if taste else ()
        )
        return {plain(w) for w in (*others, *(() if self.is_unwanted else (self.word,)))}

    @property
    def taste(self) -> Taste | None:
        """The same by the axis that tells most of it."""
        if not self.says:
            return None
        axis = max(self.says, key=lambda a: abs(self.says[a]))
        return Taste(axis, "high" if (self.says[axis] > 0) != self.is_unwanted else "low", self.said)


def of_word(
    word: str, *, is_unwanted: bool, colour: str | None = None, of_axis: str | None = None
) -> Wish | None:
    """None for a word that says nothing of how a wine tastes. `of_axis`: the axis itself was named."""
    if of_axis:
        return Wish(_word_for(of_axis), {of_axis: 1.0}, is_unwanted, colour)
    if word in settings.ontology("wine_wishes")["of_one_bottle"]:
        return Wish(word, {}, is_unwanted, colour)
    is_known = vocabulary.term_id("word", word) is not None
    return Wish(word, vocabulary.effects("word", word), is_unwanted, colour) if is_known else None


def wished_before(before: Before) -> list[Wish]:
    """What they said earlier of how wine should taste. Of what they found in a wine and didn't like, nobody said that wines
    without it are what they want."""
    found = [
        (of_word(term, is_unwanted=not is_wanted, of_axis=term if kind == "axis" else None), is_wanted)
        for kind, term, is_wanted in before.tastes
    ]
    first: dict[str, Wish] = {}
    for wish, is_wanted in found:
        if wish:
            first.setdefault(wish.word, replace(wish, is_a_fault=not is_wanted))
    return list(first.values())


def _word_for(axis: str) -> str:
    """What a wine with much of it is called: "tannic"."""
    file = settings.ontology("wine_wishes")
    return str(next(w for w in file["tastes"][axis]["high"] if w not in file["refusals"]["things"]))


def wishes_in(text: str | None, places: Places, *, is_unwanted: bool = False) -> list[Wish]:
    """How the wines that a text speaks of taste. With `is_unwanted` they were a disappointment, so "too oaky" asks for less
    oak and "not crisp enough" for more freshness."""
    found: dict[str, Wish] = {}
    for part in clauses(text or "", places, is_complaint=is_unwanted):
        colour = part.wishes.speaks_of
        for taste in part.wishes.tastes:
            of_it = _wish_of(taste, is_unwanted=is_unwanted, colour=colour)
            found.setdefault(of_it.word, of_it)
        for word, meaning in part.qualities:
            is_refused = (meaning == REFUSED) != is_unwanted
            wish = of_word(word, is_unwanted=is_refused, colour=colour) if meaning in _FOR_SURE else None
            if wish:
                found.setdefault(word, wish)
    return [replace(w, is_a_fault=is_unwanted and w.is_unwanted) for w in found.values()]


def _wish_of(taste: Taste, *, is_unwanted: bool, colour: str | None) -> Wish:
    word, is_not = taste.said.split()[-1], taste.said.startswith(("not ", "no "))
    if word in settings.ontology("wine_wishes")["refusals"]["things"]:
        word = _word_for(taste.axis)  # "less oak" asks for a wine that is not oaky
    is_high = (taste.end == "high") != is_not  # the end that the word itself stands for
    return of_word(word, is_unwanted=is_not != is_unwanted, colour=colour) or Wish(
        word, {taste.axis: 1.0 if is_high else -1.0}, is_not != is_unwanted, colour
    )


def tastes_of(wishes: Iterable[Wish]) -> list[Taste]:
    return [w.taste for w in wishes if w.taste]


_WHAT = ("as wanted", "too little", "too much")


@dataclass(frozen=True)
class _Judged:
    wish: Wish
    points: float
    what: str | None  # one of _WHAT, or the opposite; None when there is nothing to say
    much: str = "more"


class Usual:
    """Where a kind stands among the well-known kinds of its colour."""

    def __init__(self, found: Iterable[Kind], wishes: Sequence[Wish]) -> None:
        self.wishes = [w for w in wishes if not w.is_of_one_bottle]
        self._limit = float(config()["case"]["usually_from"])
        known = [k for k in found if k.is_well_known]
        self._all = {
            (wish.word, colour): sorted(
                m for k in known if k.colour == colour and (m := _much(wish, k)) is not None
            )
            for wish in self.wishes
            for colour in {k.colour for k in known}
        }

    def share_below(self, kind: Kind, wish: Wish) -> float | None:
        """The share of the kinds of its colour that have less of it."""
        every, much = self._all.get((wish.word, kind.colour)), _much(wish, kind)
        if not every or much is None:
            return None
        return (bisect_left(every, much) + bisect_right(every, much)) / 2 / len(every)

    def is_much(self, kind: Kind, wish: Wish) -> bool:
        """Whether it has more of it than most of its colour, and more than the middle: the least tannic of all whites is
        no tannic wine."""
        return (self.share_below(kind, wish) or 0) >= self._limit and (_much(wish, kind) or 0) > 0

    def _tells_nothing(self, wish: Wish, colour: str) -> bool:
        """What they don't want, and most wines of the colour are not anyway: then it speaks for none of them."""
        every = self._all.get((wish.word, colour), ())
        return wish.is_unwanted and sum(m <= 0 for m in every) >= self._limit * len(every)

    def fit(self, kind: Kind) -> Fit | None:
        """None when they said nothing that tells this kind from others."""
        judged = [one for wish in self.wishes if (one := self._judged(kind, wish))]
        if not judged:
            return None
        others = f"most {colour_name(kind.colour)} wines"
        told = {what: [(j.much, j.wish) for j in judged if j.what == what] for what in _WHAT}
        said = {what: _beside(some, others) for what, some in told.items() if some}
        against = []
        if opposite := [j.wish.said for j in judged if j.what == "opposite"]:
            against.append(f"By its kind it is rather the opposite of what you want: {', '.join(opposite)}.")
        if "too little" in said:
            against.append(f"It is {said['too little']}.")
        if "too much" in said:
            against.append(f"It is {said['too much']}, and you don't want that.")
        reasons = [f"As you like it: {said['as wanted']}."] if "as wanted" in said else []
        return Fit(sum(j.points for j in judged) / len(judged), reasons, against)

    def _judged(self, kind: Kind, wish: Wish) -> _Judged | None:
        """How a kind meets one wish."""
        share = self.share_below(kind, wish) if wish.colour in (None, kind.colour) else None
        if share is None:
            return None
        if wish.is_unwanted:
            return self._judged_by_a_dislike(kind, wish, share)
        is_little = share <= 1 - self._limit
        points = _points(share, self._limit)
        if self.is_much(kind, wish):
            return _Judged(wish, points, "as wanted")
        return _Judged(wish, points, "too little" if is_little else None, "less")

    def _judged_by_a_dislike(self, kind: Kind, wish: Wish, share: float) -> _Judged | None:
        """Little of it is as good as none."""
        if _is_opposite(wish, kind):
            return _Judged(wish, 0, "opposite")
        points = min(float(config()["pairing"]["good_from"]), _points(1 - share, self._limit))
        if self.is_much(kind, wish):
            return _Judged(wish, points, "too much")
        if self._tells_nothing(wish, kind.colour):
            return None
        is_little = share <= 1 - self._limit
        return _Judged(wish, points, "as wanted" if is_little and not wish.is_a_fault else None, "less")


def _is_opposite(wish: Wish, kind: Kind) -> bool:
    """By the rule for what to drink: whatever other wines are like, it is far from what they want."""
    axes = {a: v for a, v in kind.axes.items() if v is not None}
    return bool(wish.taste and how_met(wish.taste, axes) <= -float(config()["pairing"]["reason_from"]))


def _beside(some: Sequence[tuple[str, Wish]], others: str) -> str:
    """Always beside the other kinds, since none is "crisp" in itself: "more crisp than most white wines, by an estimate"."""
    of_axes = " and ".join(f"{much} {w.word}" for much, w in some if w.says)
    said = [f"{of_axes} than {others}, by an estimate"] if of_axes else []
    said += [f"called {w.word} {much} often than {others} in reviews" for much, w in some if not w.says]
    return ", and ".join(said)


def _points(share: float, limit: float) -> float:
    """What is usually so is a good match and what seldom is a poor one, whatever share stands for "usually"."""
    good, fair = (config()["pairing"][k] for k in ("good_from", "poor_below"))
    ends = ((0, 0), (1 - limit, fair), (limit, good), (1, 100))
    (from_, low), (to, high) = next((x, y) for x, y in pairwise(ends) if share <= y[0])
    return float(low + (high - low) * (share - from_) / (to - from_))


def _much(wish: Wish, kind: Kind) -> float | None:
    """How much of it a kind has: by its axes, and for a word that is of none by how many of its reviews use it."""
    if not wish.says:
        return kind.called_so.get(wish.word)
    if any(kind.axes[a] is None for a in wish.says):
        return None
    return sum(says * ((kind.axes[a] or 0) - MIDDLE) for a, says in wish.says.items())
