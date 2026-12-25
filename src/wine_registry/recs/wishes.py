"""What a person asks of the wine in their own words: a colour or none of it, bubbles, sweetness, a taste, a highest price.

The words are in ontology/wine_wishes.yaml. Nothing is guessed: a word counts only where it is said of the wine.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from itertools import pairwise
from typing import Any

from .. import contracts, ontology, settings
from .refusals import (
    BREAK,
    IN_PASSING,
    OPEN,
    REFUSED,
    UNCLEAR,
    WANTED,
    Item,
    Stance,
    goes_on_about_it,
    is_negated_at,
    says_how_much,
    stances,
)

_LONGEST_NAME = 6  # words
VINTAGE = re.compile(r"(19|20)\d\d")
_WORD = re.compile(r"[a-z0-9]+|,")
_AMOUNT = r"(?P<sign>[$€£])?\s?(?P<amount>\d{1,4}(?:\.\d+)?)(?!\d)\s?(?P<sign_after>[$€£])?"


@dataclass(frozen=True)
class Limits:
    """What a wine must be to be recommended. None or empty: it may be anything."""

    colour: str | None = None
    sparkling: bool | None = None
    sweetness: str | None = None
    only: tuple[str, ...] = ()  # names of countries, regions, appellations and grapes
    leave_out: tuple[str, ...] = ()
    max_price_usd: float | None = None
    not_colours: tuple[str, ...] = ()
    not_sweetness: tuple[str, ...] = ()

    @property
    def said_of_sweetness(self) -> str:
        """What `not_sweetness` leaves, in words: "off-dry and sweet"."""
        left = [s for s in contracts.enum("dim_wines", "sweetness") if s not in self.not_sweetness]
        return " and ".join(s.replace("_", "-") for s in left)


def checked(limits: Limits) -> Limits:
    """The same limits, or a ValueError for a colour or a sweetness that dim_wines doesn't have."""
    for trait, value in (("colour", limits.colour), ("sweetness", limits.sweetness)):
        if value is not None and value not in contracts.enum("dim_wines", trait):
            raise ValueError(f"{trait} is one of {', '.join(contracts.enum('dim_wines', trait))}")
    return limits


@dataclass(frozen=True)
class Taste:
    """An axis of the structure and the end of it that is wanted, with the words that say so."""

    axis: str
    end: str  # high or low
    said: str


@dataclass(frozen=True)
class Unclear:
    """A wish that may be a refusal: the word, the words around it, and whether it stands behind an "except" that takes back
    a part of a refusal. `or_else` is the other of two that no one wine need be: "a red or something sparkling". `only_with`
    are the words with which together it is refused: "no Italian reds"."""

    trait: str
    word: str
    said: str
    is_a_way_out: bool = False
    or_else: str | None = None
    only_with: tuple[str, ...] = ()

    @property
    def is_a_must(self) -> bool:
        """Whether nothing can be named before it is answered: a red may be all they want or the one thing they don't. How
        a wine tastes only puts one before the other."""
        return self.trait not in ("taste", "quality")

    @property
    def question(self) -> str:
        if self.or_else:
            return f'You said "{self.said}": which shall it be, {self.word} or {self.or_else}?'
        if self.is_a_way_out:
            what = " ".join([*self.only_with, self.word])
            return (
                f'You said "{self.said}": is it {what} that you want, or any wine but the ones you refused?'
            )
        return f'I can\'t tell from "{self.said}" whether you want {self.word} or not: which is it?'


def to_ask_first(unclear: Iterable[Unclear], given: Limits) -> list[str]:
    """What to ask before any wine is named, but for what was given beside the words."""
    settled = {t for t in ("colour", "sparkling", "sweetness") if getattr(given, t) is not None}
    speaks_of = {u: {"colour", "sparkling"} if u.or_else else {u.trait} for u in unclear}
    return [u.question for u, traits in speaks_of.items() if u.is_a_must and not traits & settled]


@dataclass(frozen=True)
class Wishes:
    limits: Limits = Limits()
    tastes: tuple[Taste, ...] = ()
    names: tuple[str, ...] = ()  # of sparkling wines: a Champagne asked for may do for any of them, or not
    refused_names: tuple[str, ...] = ()
    wines: tuple[str, ...] = ()  # places and grapes, when they were looked for
    refused_wines: tuple[str, ...] = ()
    unclear: tuple[Unclear, ...] = ()
    used: frozenset[int] = frozenset()  # the words that are said of the wine, by their place in the text
    places: Mapping[int, str] = field(
        default_factory=dict
    )  # of the words of such a name, to whether it is wanted
    not_wanted: Mapping[int, str] = field(
        default_factory=dict
    )  # the places of refused, open and unclear words
    items: tuple[Item, ...] = ()
    # Each colour, bubbles and sweetness they want, also those of an "or".
    looks: tuple[tuple[str, Any], ...] = ()
    colours: tuple[tuple[str, Stance], ...] = ()  # each that is named, with what is said of it
    qualities: Mapping[int, str] = field(
        default_factory=dict
    )  # of the words for a taste that no axis stands for, when they were looked for, to whether it is wanted
    disliked: tuple[str, ...] = ()  # places and grapes that they turn down altogether, in a complaint
    said_at: frozenset[int] = frozenset()  # the places of the words that name a wish, without those around it

    def __bool__(self) -> bool:
        return bool(self.tastes) or self.limits != Limits()

    @property
    def speaks_of(self) -> str | None:
        """The one colour whose wines the words are about: that of "crisp whites" and of "no big reds"."""
        named = {colour for colour, stance in self.colours if stance.meaning in (WANTED, IN_PASSING)}
        return named.pop() if len(named) == 1 else None


def plain(text: str) -> str:
    """Lower case without accents and apostrophes."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    bare = re.sub(r"\b(d|l|all|dell|dall|sant)['’`](?=[a-z])", r"\1 ", bare)  # "Barbera d'Alba", but "I'd"
    return re.sub(r"['’`]", "", bare)


def words_of(text: str) -> list[str]:
    """Its plain words, with a comma for whatever ends a clause."""
    line = re.sub(r"\bw/o\b", "without", plain(text))
    line = re.sub(r"\bw/\s?", "with ", line).replace("&", " and ")
    return _WORD.findall(re.sub(r"[,.;:!?()/\n]+|\s[-–—]+\s", " , ", line))


# --- the price ------------------------------------------------------------------------------------------------------


def split_price(text: str) -> tuple[str, float | None, list[str]]:
    """The text without a price it asks for, that highest price in US dollars, and what can't be followed."""
    line, words = plain(text), settings.ontology("wine_wishes")["price"]
    under, over, or_less = (_any_of(words[k]) for k in ("under", "over", "or_less"))
    found = re.search(rf"\b{under}\s*{_AMOUNT}(?P<after>\s*[a-z%°]*)", line) or re.search(
        rf"{_AMOUNT}(?P<after>\s*(?:{_any_of(words['dollars'])})?)\s*{or_less}\b", line
    )
    lowest = None if found else re.search(rf"\b{over}\s*{_AMOUNT}(?P<after>\s*[a-z%°]*)", line)
    match = found or lowest
    vague = re.search(rf"\b{_any_of(words['vague'])}\b", line)
    if match is None or match["after"].strip() in {*words["not_money"], "%", "°"}:
        asks = 'How much "cheap" may cost is not known: give a highest price in dollars.'
        return text, None, [asks] if vague else []
    if lowest and not (match["sign"] or match["sign_after"] or match["after"].strip() in words["dollars"]):
        return text, None, []  # "over 12 hours", "more than 2 of us"
    after = (
        match["after"] if match["after"].strip() in (*words["dollars"], *words["other_currencies"]) else ""
    )
    rest = f"{line[: match.start()]} , {match['after'] if not after else ''} {line[match.end() :]}"
    signs = {match["sign"], match["sign_after"]}
    if signs & {"€", "£"} or after.strip() in words["other_currencies"]:
        return (
            rest,
            None,
            ["The prices on record are in US dollars, so a price in another currency can't be followed."],
        )
    if lowest:
        return rest, None, ["Only a highest price can be followed, not a lowest one."]
    return rest, float(match["amount"]), []


def _any_of(words: Iterable[str]) -> str:
    return f"(?:{'|'.join(sorted(words, key=len, reverse=True))})"


# --- the other wishes -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Words:
    meaning: Mapping[
        tuple[str, ...], tuple[str, Any]
    ]  # a phrase, to the trait it speaks of and what it says of it
    longest: int
    file: Mapping[str, Any]


@cache
def _table() -> _Words:
    file = settings.ontology("wine_wishes")
    meaning: dict[tuple[str, ...], tuple[str, Any]] = {}
    for trait, by_value in (
        ("colour", file["colours"]),
        ("sweetness", file["sweetness"]),
        ("country", file["from_country"]),
    ):
        meaning |= {_key(w): (trait, value) for value, words in by_value.items() for w in words}
    meaning |= {_key(w): ("sparkling", True) for w in file["sparkling"]}
    meaning |= {_key(w): ("sparkling", False) for w in file["not_sparkling"]}
    for axis, ends in file["tastes"].items():
        meaning |= {_key(w): ("taste", (axis, end)) for end, words in ends.items() for w in words}
    return _Words(meaning, max(map(len, meaning)), file)


def _key(phrase: str) -> tuple[str, ...]:
    return tuple(phrase.split())


@dataclass
class _Said:
    """One wish as written: its place in the text, the trait and the value, and whether they want it."""

    start: int
    end: int
    trait: str
    value: Any
    stance: Stance = Stance(WANTED, 0, 0)

    @property
    def is_wanted(self) -> bool:
        return self.stance.meaning == WANTED

    @property
    def is_refused(self) -> bool:
        return self.stance.meaning == REFUSED


def read(
    words: Sequence[str],
    food: Collection[int] = (),
    *,
    is_about_wine: bool = False,
    is_a_wine: Callable[[str], bool] | None = None,
    all_food: Collection[int] = (),
    is_complaint: bool = False,
) -> Wishes:
    """The wishes among `words` (see words_of). `food` are the places of words that belong to the longer name of a food,
    `all_food` of those that name any. When all of it is about wine, a word for a taste needs nothing around it.
    `is_a_wine` tells the name of a place or a grape. A complaint is about a wine they liked less: "too oaky", "it wasn't
    crisp" and "I hate the oak" name what was wrong with it, and a "not" only what it lacked."""
    said = _said(words, food, is_about_wine=is_about_wine)
    if is_a_wine:
        said = _with_names(words, said, is_a_wine, all_food)
    items = _judge(words, said, all_food, is_complaint=is_complaint)
    return _wishes(words, said, items, all_food)


def read_parts(
    words: Sequence[str],
    parts: Iterable[range],
    is_a_wine: Callable[[str], bool],
    is_a_quality: Callable[[str], bool],
    *,
    is_complaint: bool = False,
) -> list[Wishes]:
    """The wishes in each part of a text about wine. A "not" is looked for in all of it: "no reds, whites or bubbles"."""
    said = _with_names(words, _said(words, (), is_about_wine=True), is_a_wine)
    taken = {p for w in said for p in range(w.start, w.end)}
    said += [_Said(i, i + 1, "quality", w) for i, w in enumerate(words) if i not in taken and is_a_quality(w)]
    said.sort(key=lambda w: w.start)
    items = _judge(words, said, is_complaint=is_complaint)
    return [_wishes(words, [w for w in said if w.start in part], items) for part in parts]


def _with_names(
    words: Sequence[str], said: list[_Said], is_a_wine: Callable[[str], bool], all_food: Collection[int] = ()
) -> list[_Said]:
    for wish in said:
        if _name_in(words, wish):  # "Crémant de Loire" is one name
            ends = range(min(len(words), wish.start + _LONGEST_NAME), wish.end, -1)
            wish.end = next((end for end in ends if is_a_wine(" ".join(words[wish.start : end]))), wish.end)
    taken = {*all_food, *(p for w in said for p in range(w.start, w.end))}
    named = names_at(words, is_a_wine, taken)
    names = [_Said(at, end, "name", called(" ".join(words[at:end]))) for at, end in named]
    return sorted((*said, *names), key=lambda w: w.start)


def _judge(
    words: Sequence[str], said: Sequence[_Said], all_food: Collection[int] = (), *, is_complaint: bool
) -> tuple[Item, ...]:
    """Tells each wish whether it is wanted."""
    items = tuple(Item(w.start, w.end, w.trait) for w in said)
    for wish, stance in zip(said, stances(words, items, all_food, is_complaint=is_complaint), strict=True):
        wish.stance = stance
    return items


def _wishes(
    words: Sequence[str], said: Sequence[_Said], items: tuple[Item, ...], all_food: Collection[int] = ()
) -> Wishes:
    wines = sorted((w for w in said if w.trait == "name"), key=lambda w: (w.start - w.end, w.start))
    others = [w for w in said if w.trait != "name"]
    unwanted = [w for w in others if w.is_refused and _name_in(words, w)]
    either = _one_or_the_other(words, said)
    return Wishes(
        _limits([w for w in others if w not in unwanted and not any(w in pair for pair in either)]),
        tuple(_taste(words, w) for w in others if w.trait == "taste" and (w.is_wanted or w.is_refused)),
        tuple(n for w in others if w.is_wanted and (n := _name_in(words, w))),
        tuple(n for w in unwanted if (n := _name_in(words, w))),
        tuple(w.value for w in wines if w.is_wanted),
        tuple(w.value for w in wines if w.is_refused),
        (
            *(_unclear(words, w, items) for w in said if w.stance.meaning == UNCLEAR),
            *(_which_of_them(words, *pair) for pair in either),
        ),
        _used(said) - {*all_food},
        {p: w.stance.meaning for w in wines for p in range(w.start, w.end)},
        {p: w.stance.meaning for w in said if not w.is_wanted for p in _range(w)},
        items,
        tuple(
            (w.trait, w.value)
            for w in others
            if w.trait in ("colour", "sparkling", "sweetness") and w.is_wanted
        ),
        tuple((w.value, w.stance) for w in said if w.trait == "colour"),
        {w.start: w.stance.meaning for w in said if w.trait == "quality"},
        tuple(w.value for w in wines if w.stance.is_dislike),
        frozenset(p for w in said for p in range(w.start, w.end)),
    )


def _used(said: Iterable[_Said]) -> frozenset[int]:
    """The words of the wishes, with those that refuse them. A name that is wanted or refused is left to be looked up."""
    used: set[int] = set()
    for wish in said:
        used.update(_range(wish))
    names = [w for w in said if w.trait == "name" and w.stance.meaning not in (OPEN, UNCLEAR, IN_PASSING)]
    names += [w for w in said if w.trait == "quality"]
    return frozenset(used - {p for w in names for p in range(w.start, w.end)})


def _range(wish: _Said) -> range:
    return range(min(wish.start, wish.stance.start), max(wish.end, wish.stance.end))


def _unclear(words: Sequence[str], wish: _Said, items: Sequence[Item]) -> Unclear:
    said = " ".join(words[wish.stance.start : wish.stance.end]).replace(" ,", ",")
    word = str(wish.value) if wish.trait == "name" else " ".join(words[wish.start : wish.end])
    others = (items[k] for k in wish.stance.only_with)
    return Unclear(
        wish.trait,
        word,
        said,
        wish.stance.is_a_way_out,
        only_with=tuple(" ".join(words[one.start : one.end]) for one in others),
    )


def _one_or_the_other(words: Sequence[str], said: Sequence[_Said]) -> list[tuple[_Said, _Said]]:
    """A colour or bubbles: kept to both, "a red or something sparkling" would find red sparkling wine."""
    return [
        (one, other)
        for one, other in pairwise(said)
        if {one.trait, other.trait} == {"colour", "sparkling"}
        and one.is_wanted
        and other.is_wanted
        and "or" in words[one.end : other.start]
    ]


def _which_of_them(words: Sequence[str], one: _Said, other: _Said) -> Unclear:
    first, second = (" ".join(words[w.start : w.end]) for w in (one, other))
    return Unclear(one.trait, first, " ".join(words[one.start : other.end]), or_else=second)


def _name_in(words: Sequence[str], wish: _Said) -> str | None:
    """Prosecco: a name says more than that bubbles are wanted, and "not Prosecco" refuses only that one."""
    said = " ".join(words[wish.start : wish.end])
    return said if any(f"{said} ".startswith(f"{n} ") for n in _table().file["sparkling_names"]) else None


_OTHER_END = {"high": "low", "low": "high"}


def _taste(words: Sequence[str], wish: _Said) -> Taste:
    axis, end = wish.value
    return Taste(axis, end if wish.is_wanted else _OTHER_END[end], _as_said(words, wish))


def _as_said(words: Sequence[str], wish: _Said) -> str:
    """The word with what qualifies it: "not too heavy", and "not too heavy" for "nothing too heavy" as well; "no oak"."""
    said, before = " ".join(words[wish.start : wish.end]), words[wish.stance.start : wish.start]
    if wish.is_wanted:
        return said
    file = _table().file
    if words[wish.start] in file["refusals"]["things"]:
        return f"not much {said}" if {*before} & {*file["refusals"]["much_of"]} else f"no {said}"
    return " ".join(["not", *(w for w in before if w in file["degrees"]), said])


def _said(words: Sequence[str], food: Collection[int], *, is_about_wine: bool) -> list[_Said]:
    """From the right, since "crisp" is said of the wine when what follows is."""
    found: list[_Said] = []
    for start in range(len(words) - 1, -1, -1):
        others = {p for w in found for p in range(w.start, w.end)}
        wish = _wish_at(words, start, food, others, is_about_wine=is_about_wine)
        if wish:
            while found and found[-1].start < wish.end:  # "dry" of "off dry"
                found.pop()
            found.append(wish)
    return found[::-1]


def _wish_at(
    words: Sequence[str], start: int, food: Collection[int], wine: Collection[int], *, is_about_wine: bool
) -> _Said | None:
    table = _table()
    if start not in food and (colour := _colour_behind_a_place(words, start)):
        return _Said(start, start + 1, "colour", colour)
    for end in range(min(start + table.longest, len(words)), start, -1):
        meaning = table.meaning.get(tuple(words[start:end]))
        if meaning and meaning[0] == "taste" and says_how_much(words, start):  # "heavy on oak", "a big fan"
            continue
        if meaning and not any(p in food for p in range(start, end)):
            wish = _Said(start, end, *meaning)
            # "Red fruit" is no red wine.
            is_plain = is_about_wine and (wish.trait != "colour" or words[start] in ("reds", "whites"))
            if is_plain or _is_said_of_the_wine(words, wish, food, wine, may_be_cooked=not is_about_wine):
                return wish
    return None


def _colour_behind_a_place(words: Sequence[str], at: int) -> str | None:
    """The colour that "blanc" gives to "Saint-Romain blanc". In "Beaujolais Blanc" it is part of the name of a place, and
    "no Rioja blanco" asks for no colour."""
    colour = _colour_words().get(words[at])
    for start in range(max(at - _LONGEST_NAME, 0), at) if colour else ():
        place = ontology.resolve(" ".join(words[start:at]))
        if place and place == ontology.resolve(" ".join(words[start : at + 1])):
            is_refused = start and is_negated_at(words, start - 1)
            return None if is_refused else colour
    return None


@cache
def _colour_words() -> dict[str, str]:
    by_country = settings.ontology("name_normalisation")["colour_words"].values()
    return {
        plain(word): colour
        for colours in by_country
        for colour, written in colours.items()
        for word in written
    }


def _is_said_of_the_wine(
    words: Sequence[str],
    wish: _Said,
    food: Collection[int],
    wine: Collection[int],
    *,
    may_be_cooked: bool,
) -> bool:
    """Going by what stands around it. `wine` are the places of words behind it that are. "Done with white wine" is an
    ingredient only where a dish may be meant."""
    if wish.trait == "sparkling" or " ".join(words[wish.start : wish.end]) == "dessert wine":
        return True
    if may_be_cooked and wish.trait == "colour" and _is_an_ingredient(words, wish):
        return False
    if _leads_to_a_wine(words, wish.end, food, wine):
        return True
    file, behind = _table().file, words[wish.end] if wish.end < len(words) else BREAK
    if wish.trait == "country":
        return behind in ("with", "to") and _is_asked_for(words, wish.start)
    if behind in ("in", "on") and words[wish.start] in file["refusals"]["things"]:  # "no oak on it"
        return _is_asked_for(words, wish.start)
    if behind != BREAK and behind not in file["followed_by"]:
        return False
    is_first = wish.start == 0 and wish.trait == "sweetness"  # "off-dry with Thai food"
    return wish.trait == "colour" or is_first or _is_asked_for(words, wish.start)


def _leads_to_a_wine(words: Sequence[str], at: int, food: Collection[int], wine: Collection[int]) -> bool:
    """Whether the words from there on go on about a wine: "white Burgundy", "crisp and light", "red isn't for me"."""
    behind, file = words[at] if at < len(words) else BREAK, _table().file
    is_joined = behind == BREAK or behind in file["joining"]
    goes_on = (
        is_joined and behind != BREAK and " ".join(words[at + 1 : at + 2]) in file["followed_by"]
    )  # "red and not"
    return (
        at in wine
        or (is_joined and at + 1 in wine)
        or goes_on
        or behind in file["wine_words"]
        or _names_a_wine(words, at, food)
        or goes_on_about_it(words, at)
    )


def _is_an_ingredient(words: Sequence[str], wish: _Said) -> bool:
    """ "white wine" in "mussels in white wine" and in "mussels, white wine, garlic", not in "white wine for mussels"."""
    if tuple(words[wish.end + 1 : wish.end + 2]) and words[wish.end + 1] in _table().file["cooked_as"]:
        return words[wish.end] == "wine"
    if wish.start < 2 or wish.end >= len(words) or words[wish.end] not in ("wine", "wines"):
        return False
    before, after = words[wish.start - 1], words[wish.end + 1 : wish.end + 3]
    listed = before == BREAK and len(after) == 2 and after[0] in (BREAK, "and")
    return listed or before in _table().file["cooked_with"]


def _names_a_wine(words: Sequence[str], start: int, food: Collection[int]) -> bool:
    names = [called(" ".join(words[start:end])) for end in range(start + 1, min(start + 3, len(words)) + 1)]
    return start not in food and any(
        BREAK not in n and (ontology.grape_meant(n) or ontology.resolve(n)) for n in names
    )


def names_at(
    words: Sequence[str], is_a_wine: Callable[[str], bool], taken: Collection[int] = ()
) -> list[tuple[int, int]]:
    """Where the names of wines stand among words side by side, the longest first."""
    free = [w != BREAK and i not in taken for i, w in enumerate(words)]
    found = []
    for size in range(min(len(words), _LONGEST_NAME), 0, -1):
        for start in range(len(words) - size + 1):
            end = start + size
            if all(free[start:end]) and is_a_wine(called(" ".join(words[start:end]))):
                found.append((start, end))
                free[start:end] = [False] * size
    return found


def names_in(words: Sequence[str], is_a_wine: Callable[[str], bool]) -> tuple[list[str], list[str]]:
    """The names of wines among the words, the longest first, and the words that are left."""
    places = names_at(words, is_a_wine)
    taken = {p for start, end in places for p in range(start, end)}
    left = [w for i, w in enumerate(words) if i not in taken and w != BREAK]
    return [called(" ".join(words[start:end])) for start, end in places], left


def called(name: str) -> str:
    """The name of a wine in full: "cab" is Cabernet Sauvignon."""
    names = [name, *([name[:-1]] if name.endswith("s") else [])]
    known = (
        n for n in names if n in _table().file["nicknames"] or ontology.grape_meant(n) or ontology.resolve(n)
    )
    one = next(known, name)  # "Rieslings", but "Graves"
    return str(_table().file["nicknames"].get(one, one))


def _is_asked_for(words: Sequence[str], start: int) -> bool:
    """Whether "something", "not" or another cue leads up to the word at `start`, past other words of its kind."""
    table = _table()
    between = {
        *table.file["passed_over"],
        *table.file["joining"],
        *(k[0] for k in table.meaning if len(k) == 1),
    }
    for at in range(start - 1, -1, -1):
        if _ends_with(words, at, table.file["cues"]) or is_negated_at(words, at):
            return True
        if words[at] not in between:
            return False
    return False


def _ends_with(words: Sequence[str], at: int, phrases: Iterable[str]) -> int:
    """How many words up to the one at `at` make up one of the phrases; the most, or 0."""
    sizes = [len(k) for k in map(_key, phrases) if tuple(words[max(at + 1 - len(k), 0) : at + 1]) == k]
    return max(sizes, default=0)


def _limits(said: Sequence[_Said]) -> Limits:
    """What the wishes ask for, but for the tastes."""

    def values(trait: str, *, refused: bool) -> list[Any]:
        kept = (w.value for w in said if w.trait == trait and (w.is_refused if refused else w.is_wanted))
        return list(dict.fromkeys(kept))

    wanted, unwanted = values("colour", refused=False), values("colour", refused=True)
    if len(wanted) > 1:  # "red or white": anything but the others
        unwanted += [c for c in contracts.enum("dim_wines", "colour") if c not in wanted]
    sparkling = values("sparkling", refused=False) + [not v for v in values("sparkling", refused=True)]
    sweetness, not_sweet = values("sweetness", refused=False), values("sweetness", refused=True)
    if any(v != "dry" for v in not_sweet) and not sweetness:
        sweetness = ["off_dry" if "dry" in not_sweet else "dry"]  # "not too sweet but not too dry either"
    is_any = len(sweetness) < 2 or {"dry", "sweet"} <= {*sweetness}
    others = [s for s in contracts.enum("dim_wines", "sweetness") if s not in sweetness]
    return Limits(
        colour=wanted[0] if len(wanted) == 1 else None,
        sparkling=sparkling[0] if len({*sparkling}) == 1 else None,
        sweetness=sweetness[0] if len(sweetness) == 1 else None,
        only=tuple(values("country", refused=False)),
        leave_out=tuple(values("country", refused=True)),
        not_colours=tuple(unwanted),
        not_sweetness=tuple(not_sweet if not sweetness else () if is_any else others),
    )
