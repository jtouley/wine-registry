"""How the person wants wine to taste, and which kinds of wine usually do, beside the other kinds of their colour.

It says what a kind is usually like and never what a bottle is like: within one place nothing on record tells a fresh wine
from a flat one. For a word that no axis holds the reviews of a kind are
counted that use it.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from .. import settings
from ..taste import vocabulary
from . import MIDDLE, config
from .liking import Fit, Places, clauses
from .refusals import REFUSED, WANTED
from .reviewed import Kind
from .wishes import Taste, plain

_FOR_SURE = (WANTED, REFUSED)


@dataclass(frozen=True)
class Wish:
    """A quality they want in a wine, or one they don't want."""

    word: str
    says: Mapping[str, float]  # of the axes, from -1 to 1; empty for a word that is of none, as "earthy"
    is_unwanted: bool = False
    colour: str | None = None  # of the wines it was said of: "crisp whites"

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
    return list(found.values())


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


class Usual:
    """Where a kind stands among the well-known kinds of its colour."""

    def __init__(self, found: Iterable[Kind], wishes: Sequence[Wish]) -> None:
        self.wishes = [w for w in wishes if not w.is_of_one_bottle]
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

    def fit(self, kind: Kind) -> Fit | None:
        """None when they said nothing of such wines. Of what they don't want little is as good as none."""
        limit = config()["case"]["usually_from"]
        shares = [
            (wish, share)
            for wish in self.wishes
            if wish.colour in (None, kind.colour) and (share := self.share_below(kind, wish)) is not None
        ]
        if not shares:
            return None
        good = float(config()["pairing"]["good_from"])  # of what they don't want, little is as good as none
        points = [min(good, _points(1 - s, limit)) if w.is_unwanted else _points(s, limit) for w, s in shares]
        is_so = [w.said for w, share in shares if (share <= 1 - limit if w.is_unwanted else share >= limit)]
        seldom = [w.word for w, share in shares if not w.is_unwanted and share <= 1 - limit]
        often = [w.word for w, share in shares if w.is_unwanted and share >= limit]
        return Fit(
            sum(points) / len(points),
            [f"As you like it: such wines are usually {', '.join(is_so)}."] if is_so else [],
            [
                *([f"Such wines are seldom {' or '.join(seldom)}."] if seldom else []),
                *([f"Such wines are often {' and '.join(often)}, which you don't like."] if often else []),
            ],
        )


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
