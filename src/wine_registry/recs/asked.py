"""What was asked for this time: the numbers, limits and kinds in what was handed in and in their words, and what those words
leave open."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .. import ontology, settings
from ..taste import vocabulary
from . import dollars, quoted
from .amounts import Total, of_any_one, said_in, total
from .liking import Named, Places, Said
from .liking import read as read_liking
from .refusals import BREAK, Item
from .wanted import UnknownName, Wanted, wanted
from .wishes import Unclear, plain, split_price, words_of

_SUM = re.compile(r"\$\s*(\d[\d,]*(?:\.\d\d)?)|(\d[\d,]*)\s*(?:\$|dollars|bucks|usd)")


@dataclass(frozen=True)
class Asked:
    """What was asked for this time."""

    size: int
    only_from: Sequence[str] = ()  # the kinds they buy, a short name for each
    likes: str | None = None
    liked_less: str | None = None
    most: float | None = None  # what a bottle may cost
    budget: float | None = None  # and all of them together
    numbers: Sequence[Total] = ()  # totals they gave
    most_of_one: int | None = None  # of any one kind
    keep: Mapping[str, int] = field(default_factory=dict)  # the lines of the last answer
    only_new: bool = False
    without_rules: bool = False


@dataclass(frozen=True)
class Request:
    """What was handed in, and what of it is a question or can't be followed."""

    asked: Asked
    questions: Sequence[str]
    not_followed: Sequence[str]


def read_request(places: Places, asked: Asked, numbers: Sequence[str]) -> Request:
    """`asked` as it was handed in, with the numbers and the prices that stand in their words, and without the names that
    nobody knows. What is given by itself goes before the same in their words. Raises ValueError for a number that is none."""
    asked = _by_country(asked, places)
    totals, tastes = _handed_in(places, numbers, asked)
    kinds = [_without_taste(places, name) for name in asked.only_from]
    tastes += [name for name, kind in zip(asked.only_from, kinds, strict=True) if name != kind]
    likes, of_words, late = _out_of_words(places, asked)
    if not asked.keep:
        late += _too_early(totals)
        # Without a case "2 more Muscadet" is two of it.
        totals = [_as_a_number(t) for t in totals if t.change >= 0]
    late += [x for text in (asked.likes, *numbers) for x in _better_ones(text or "")]
    given = {one_kind(t.what, places) for t in totals}
    totals += [t for t in of_words if one_kind(t.what, places) not in given - {None}]
    most_of_one = of_any_one(totals)
    totals = [t for t in totals if not (t.most == most_of_one and t.is_of_any_one)]
    prices, budget = sums(likes)
    most = asked.most or max(prices, default=None)
    known, unknown = _known_names(places, kinds)
    of_prices = [
        f"“{dollars(p)}”: every bottle goes by one highest price, {dollars(most)}"
        for p in prices
        if most and p != most and p != asked.budget
    ]
    return Request(
        replace(
            asked,
            only_from=known,
            likes=" , ".join(filter(None, (likes, *tastes))) or None,
            most=most,
            budget=asked.budget or budget,
            numbers=totals,
            most_of_one=most_of_one,
        ),
        [] if known or not unknown else [_what_is_it(unknown)],
        [*late, *of_prices, *([_not_known(unknown)] if known and unknown else [])],
    )


def _by_country(asked: Asked, places: Places) -> Asked:
    """With the names of the countries where they said "the New World"."""
    kinds = [name for given in asked.only_from for name in _each_country(given, places)]
    likes, less = (
        text and _several_countries().sub(lambda m: " or ".join(_names_of(m, places)), text)
        for text in (asked.likes, asked.liked_less)
    )
    return replace(asked, only_from=kinds, likes=likes, liked_less=less)


def _each_country(name: str, places: Places) -> list[str]:
    """ "European white" is a white of each."""
    several = _several_countries().search(name)
    if not several:
        return [name]
    return [f"{name[: several.start()]}{c}{name[several.end() :]}" for c in _names_of(several, places)]


def _several_countries() -> re.Pattern[str]:
    names = [n for of_it in settings.ontology("wine_wishes")["countries_called"] for n in of_it["names"]]
    return re.compile(rf"\b(?:the\s+)?({'|'.join(names)})\b", re.IGNORECASE)


def _names_of(said: re.Match[str], places: Places) -> list[str]:
    """Those with wine on record. Without any it stays as they said it."""
    listed = settings.ontology("wine_wishes")["countries_called"]
    meant = [c for g in listed if said[1].lower() in g["names"] for c in g["are"]]
    return [ontology.name("place", c) for c in meant if c in places.nodes] or [said[0]]


def _handed_in(places: Places, numbers: Sequence[str], asked: Asked) -> tuple[list[Total], list[str]]:
    """Each number, and how its wines should taste: "6 crisp whites"."""
    totals, tastes = [], []
    for line in numbers:
        one = total(line, asked.size)
        what = one.what if one.is_of_any_one or one.what in asked.keep else _without_taste(places, one.what)
        tastes += [one.what] if what != one.what else []
        totals.append(replace(one, what=what))
    return totals, tastes


def _without_taste(places: Places, name: str) -> str:
    """ "Light reds" names a kind and says how its wines should taste."""
    words = name.split()
    better = {w for phrase in settings.ontology("wine_wishes")["a_better_one"] for w in phrase.split()}
    start = next((i for i, w in enumerate(words) if not (is_a_taste(w) or w.lower() in better)), 0)
    rest = " ".join(words[start:])
    return rest if one_kind(name, places) is None and one_kind(rest, places) else name


def _out_of_words(places: Places, asked: Asked) -> tuple[str, list[Total], list[str]]:
    """What they say without the numbers in it, those, and what asks for a change where there is no case to change."""
    if not asked.likes:
        return "", [], []
    totals, likes = said_in(
        asked.likes,
        asked.size,
        lambda what: one_kind(what, places) is not None,
        is_a_taste,
        has_a_case=bool(asked.keep),
    )
    if asked.keep:
        return likes, totals, []
    return likes, [t for t in totals if not t.change], _too_early(totals)


def _as_a_number(total: Total) -> Total:
    return replace(total, change=0, least=total.change, most=total.change) if total.change else total


def _too_early(totals: Sequence[Total]) -> list[str]:
    return [f"“{t.said}”: there is no case yet of which it could be less" for t in totals if t.change < 0]


def _better_ones(text: str) -> list[str]:
    """ "One really special red": what they want of that bottle, where there is no word for it on record."""
    better = settings.ontology("wine_wishes")["a_better_one"]
    clauses = (c.strip() for c in re.split(r"[;!?\n,]+|\.(?!\d)|\band\b", text))
    return [
        f"{quoted(c, 80)}: nothing on record tells which bottle that is"
        for c in clauses
        if any(re.search(rf"\b{p}\b", c.lower()) for p in better)
    ]


def is_a_taste(word: str) -> bool:
    return vocabulary.term_id("word", plain(word)) is not None


def sums(text: str) -> tuple[list[float], float | None]:
    """The highest prices of a bottle that a text names, and what may be spent on all."""
    together = settings.ontology("wine_wishes")["for_the_case"]
    prices: list[float] = []
    budget: float | None = None
    for part in re.split(r"[;!?\n]+|[.,](?!\d)", text):
        line = plain(part)
        if any(re.search(rf"\b{re.escape(w)}\b", line) for w in together) and (found := _SUM.search(line)):
            budget = float((found[1] or found[2]).replace(",", ""))
            continue
        price: float | None = 0.0
        while price is not None:
            line, price, _ = split_price(line)
            prices += [price] if price else []
    return prices, budget


def _known_names(places: Places, names: Sequence[str]) -> tuple[list[str], list[str]]:
    """The kinds that are on record, and what is written like none. Raises ValueError for a wish that is no name."""
    known, unknown = [], []
    for name in names:
        try:
            wanted(name, places)
            known.append(name)
        except UnknownName as error:
            unknown.append((name, error.meant))
    return known, [f"{quoted(name, 60)}{f' (meant: {meant}?)' if meant else ''}" for name, meant in unknown]


def _not_known(names: Sequence[str]) -> str:
    return f"{' and '.join(names)}: no place, grape or colour on record here has that name"


def _what_is_it(names: Sequence[str]) -> str:
    return f"{_not_known(names)}. What shall I look for instead?"


def to_ask_before(places: Places, asked: Asked) -> list[str]:
    """What may be a wish or the very thing they don't want, but for what is given by itself. No case is made before that is
    known."""
    liking, _ = read_liking(places, asked.likes, asked.liked_less)
    unclear = [
        u for u in liking.unclear if u.is_a_must and not u.or_else
    ]  # of two that will do both have a place
    if not unclear:
        return []
    given = [one_kind(name, places) for name in (*asked.only_from, *(t.what for t in asked.numbers))]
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


def one_colour(said: Said, size: int) -> list[Wanted]:
    """The colour of "whites, nothing sweet". A white they once had asks for none, nor does one white of several bottles."""
    colour, words, known = said.wishes.limits.colour, said.text.split(), settings.ontology("wine_wishes")
    looks = [i for i in said.wishes.items if i.trait == "colour" and i.start not in said.wishes.not_wanted]
    of_one = {*known["a_few"], *(known["one_of_them"] if size > 1 else ())}
    is_of_one = any(
        words[k].isdigit() or words[k] in of_one for i in looks for k in range(max(i.start - 3, 0), i.start)
    )
    return [] if said.named or colour is None or is_of_one else [Wanted(colour=colour)]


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


def but_for(text: str, likes: Said, places: Places) -> Iterator[Wanted]:
    """ "No Chardonnay but Chablis" can only take Chablis out of the refusal, while "no Burgundy but Chardonnay" asks for
    one from elsewhere."""
    refused = [n for name in likes.refused for n in names_of(name, places)]
    is_of_a_place = any(n.place for n in refused)
    for behind in _behind_a_but(text):
        kind = one_kind(behind, places)
        if kind is None or any((n.place, n.grape) == (kind.place, kind.grape) for n in refused):
            continue
        is_wide = kind.place is None or places.nodes[kind.place]["level"] == "country"
        if not is_wide or kind.place is None and kind.grape and not is_of_a_place:
            yield kind


def _behind_a_but(text: str) -> Iterator[str]:
    """What stands between an "except" or a "but" and the end of the clause."""
    for clause in " ".join(words_of(text)).split(f" {BREAK} "):
        for word in settings.ontology("wine_wishes")["refusals"]["lifts"]:
            if behind := f" {clause} ".partition(f" {word} ")[2].strip():
                yield behind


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
