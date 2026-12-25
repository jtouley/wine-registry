"""What was asked for this time, and what their words leave open about it."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .. import settings
from .liking import Named, Places, Said
from .liking import read as read_liking
from .refusals import Item
from .wanted import Wanted, wanted
from .wishes import Unclear


@dataclass(frozen=True)
class Asked:
    """What was asked for this time."""

    size: int
    only_from: Sequence[str] = ()  # the kinds they buy, a short name for each
    likes: str | None = None
    liked_less: str | None = None
    most: float | None = None  # what a bottle may cost
    budget: float | None = None  # and all of them together
    numbers: Sequence[tuple[int, str]] = ()  # totals they gave, each with what it counts
    keep: Mapping[str, int] = field(default_factory=dict)  # the lines of the last answer
    only_new: bool = False
    without_rules: bool = False


def to_ask_before(places: Places, asked: Asked) -> list[str]:
    """What may be a wish or the very thing they don't want, but for what is given by itself. No case is made before that is
    known."""
    liking, _ = read_liking(places, asked.likes, asked.liked_less)
    unclear = [
        u for u in liking.unclear if u.is_a_must and not u.or_else
    ]  # of two that will do both have a place
    if not unclear:
        return []
    given = [one_kind(name, places) for name in (*asked.only_from, *(what for _, what in asked.numbers))]
    settled = {
        t for w in given if w for t in ("colour", "sparkling", "sweetness") if getattr(w, t) is not None
    }
    settled |= {x for w in given if w for x in (w.place, w.grape) if x}
    return [
        u.question
        for u in unclear
        if not (list(together(u, places)) or let_in(u, places))
        and settled.isdisjoint((u.trait, *(n.place or n.grape for n in names_of(u.word, places))))
    ]


def nothing_else(said: Said, places: Places) -> list[Wanted]:
    """The colours of "only whites", and of "a white, or sparkling": any of them will do, so several have a place. Of a place or
    a grape beside an "only" nobody can tell how far it goes: "only reds from Spain, and whites from France"."""
    words, known = said.text.split(), settings.ontology("wine_wishes")
    looks = [
        i
        for i in said.wishes.items
        if i.trait in ("colour", "sparkling") and i.start not in said.wishes.not_wanted
    ]
    is_said = not said.named and any(_is_all_they_want(words, i, known) for i in looks)
    if not (is_said or any(u.or_else for u in said.wishes.unclear)):
        return []
    return [w for i in looks if (w := one_kind(" ".join(words[i.start : i.end]), places))]


def _is_all_they_want(words: Sequence[str], look: Item, known: Mapping[str, Any]) -> bool:
    """One of the words for it is right behind the colour, or before it with at most two others between them."""
    near, then = range(max(look.start - 3, 0), look.start), "".join(words[look.end : look.end + 1])
    if any(words[i].isdigit() or words[i] in known["a_few"] for i in near):
        return False
    phrases = [phrase.split() for phrase in known["nothing_else"]]
    said = any(list(words[i + 1 - len(p) : i + 1]) == p for i in near for p in phrases if i + 1 >= len(p))
    right_before, all_of_it = "".join(words[look.start - 1 : look.start]), known["nothing_else_all"]
    return (
        said
        or [then] in phrases
        or right_before in known["nothing_else_right_before"]
        or (right_before in all_of_it["before"] and then in ("", *all_of_it["then"]))
    )


def let_in(unclear: Unclear, places: Places) -> Wanted | None:
    """What an "except" takes out of a refusal: "no reds but Pinot Noir". Among the bottles of a case both have a place."""
    return one_kind(" ".join([*unclear.only_with, unclear.word]), places) if unclear.is_a_way_out else None


def together(unclear: Unclear, places: Places) -> Iterator[Wanted]:
    """The kinds that are refused by two words: "no Italian or Spanish reds"."""
    for other in () if unclear.is_a_way_out else unclear.only_with:
        if kind := one_kind(f"{other} {unclear.word}", places) or one_kind(f"{unclear.word} {other}", places):
            yield kind


def names_of(text: str, places: Places) -> Sequence[Named]:
    return read_liking(places, text)[0].likes.named


def one_kind(name: str, places: Places) -> Wanted | None:
    try:
        return wanted(name, places)
    except ValueError:
        return None  # it may be the name of a line
