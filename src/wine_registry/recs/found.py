"""The bottles that somebody found in a shop for the lines of a case: whether they are what the line asks for, and what is
known of the very bottle and not of its kind."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

import duckdb

from .. import ontology, settings
from ..queries import rows
from ..taste import buying
from . import MIDDLE, clean, config, dollars, plain_words, quoted, typical_style
from .buyer import Candidate, is_one_of
from .colour import colour_name
from .liking import Said, Wine, may_name_maker, names_maker, soft_year
from .liking import read as read_liking
from .plan import Outcome
from .reference import said_sweetness, says_sparkling
from .refusals import REFUSED, WANTED, Item, stances
from .reviewed import Kind, best_years
from .usual import Wish, tastes_of
from .wanted import Found
from .wishes import VINTAGE, words_of

# The newest words first. A page that names the year goes before one that is about the wine whatever the year.
_PAGES = """
SELECT wine_name, vintage, taste_words, publisher FROM mart_wine_descriptions
ORDER BY vintage IS NULL, read_on DESC, finding_id
"""


@dataclass(frozen=True)
class Checked:
    found: Found
    against: str | None  # why it can't stand for the line, as the end of a sentence
    calls_it: Sequence[str] = ()  # what they want that its description speaks of
    denies: Sequence[str] = ()  # and what it speaks against
    notes: Sequence[str] = ()
    is_by_a_favourite: bool = False
    is_by_one_that_let_down: bool = False

    @property
    def order(self) -> tuple[float, ...]:
        """The maker they love goes first. A bottle whose description says what they want goes before one of which only its
        kind is known, and of two like ones the cheaper."""
        price = self.found.price
        return (
            not self.is_by_a_favourite,
            self.is_by_one_that_let_down,
            len(self.denies) - len(self.calls_it),
            len(self.notes),
            float("inf") if price is None else price,
        )

    @property
    def is_told(self) -> str:
        """As a sentence names it: two shops may have the same wine."""
        found = self.found
        price = f"at {dollars(found.price)}" if found.price is not None else ""
        shop = f"from {clean(found.sold_by, 60)}" if found.sold_by else ""
        return " ".join(filter(None, (quoted(found.bottle, 120), price, shop)))


def described_on_record(con: duckdb.DuckDBPyConnection, bottle: Found) -> Found:
    """With the words of a page about that very wine and year that was kept, when nobody brought a description. It goes by the
    whole name, since "Vieilles Vignes" behind it is another wine."""
    if bottle.description:
        return bottle
    words, year = _name_and_year(bottle.bottle)
    for page in rows(con, _PAGES):
        if page["vintage"] in (None, year) and _name_and_year(page["wine_name"])[0] == words:
            return replace(bottle, description=page["taste_words"], page_of=page["publisher"])
    return bottle


def _name_and_year(name: str) -> tuple[set[str], int | None]:
    words = plain_words(name)
    year = next((w for w in words if VINTAGE.fullmatch(w)), None)
    return {*words} - {year}, int(year) if year else None


def check(bottle: Found, candidate: Candidate, outcome: Outcome) -> Checked:
    kind, said = candidate.kind, read_liking(outcome.places, bottle.bottle)[0].likes
    wine, words = _as_wine(bottle.bottle, said, kind, outcome), plain_words(bottle.bottle)
    calls_it, denies = _described(bottle.description, outcome.wishes)
    of_theirs = [w for w in outcome.let_down.values() if w.maker and names_maker(words, w.maker)]
    against = (
        bottle.against or _another_wine(bottle, said, wine, kind) or _unwanted(bottle, wine, kind, outcome)
    )
    if same := next(
        (w for w in of_theirs if (w.kind.place, w.kind.colour) == (kind.place, kind.colour)), None
    ):
        against = against or f"{same.name} let you down"
    return Checked(
        bottle,
        against,
        calls_it,
        denies,
        [
            *_not_shown(wine, said, kind),
            *_notes(bottle, wine, calls_it, denies, outcome),
            *(f"It is by {w.maker}, and {w.name} let you down." for w in of_theirs),
        ],
        is_one_of(bottle.bottle, outcome.favourites),
        bool(of_theirs),
    )


def _as_wine(name: str, said: Said, kind: Kind, outcome: Outcome) -> Wine:
    """By its name, and what that doesn't say by the line it was found for, but for the grape: that stays open."""
    inside = [n.place for n in said.named if n.place and kind.place in outcome.places.above(n.place)]
    path = outcome.places.above(inside[0]) if inside else kind.path
    grapes = [n.grape for n in said.named if n.grape]
    made_of = outcome.places.nodes[path[0]]["grapes"] or []
    return Wine(
        name,
        max(said.years, default=None),
        path,
        grapes or (made_of if len(made_of) == 1 else []),
        _colour_behind(name) or said.wishes.limits.colour or kind.colour,
        kind.is_sparkling,
        kind.axes,
    )


def _colour_behind(name: str) -> str | None:
    """The colour that the last word of a name gives, but for the year: "Rioja Blanco 2022", "Chablis Rouge"."""
    words = [w for w in plain_words(name) if not VINTAGE.fullmatch(w)]
    by_language = settings.ontology("name_normalisation")["colour_words"].values()
    return next(
        (
            colour
            for by_colour in by_language
            for colour, written in by_colour.items()
            if words and words[-1] in {w for x in written for w in plain_words(x)}
        ),
        None,
    )


def _another_wine(bottle: Found, said: Said, wine: Wine, kind: Kind) -> str | None:
    """What its name says that the line doesn't."""
    around = {*kind.path, *wine.places}
    if other := next((n for n in said.named if n.place and n.place not in around), None):
        return f"its name says {other.name}, and the line is {kind.called}"
    if wine.colour != kind.colour:
        return f"its name says {colour_name(wine.colour or '')}, and the line is {kind.called}"
    named = [n for n in said.named if n.grape]
    if (
        kind.grape
        and named
        and not ontology.is_blend(kind.grape)
        and kind.grape not in {n.grape for n in named}
    ):
        return f"its name says {' and '.join(n.name for n in named)}, and the line is {kind.called}"
    if bubbles := _other_bubbles(bottle, said, kind):
        return bubbles
    sweetness = said_sweetness(bottle.bottle, kind.is_sparkling)
    if sweetness and sweetness != kind.sweetness:
        said_so, asked = (s.replace("_", "-") for s in (sweetness, kind.sweetness))
        return f"its name says {said_so}, and the line is {asked}"
    return None


def _other_bubbles(bottle: Found, said: Said, kind: Kind) -> str | None:
    """The name of a place whose wines are all sparkling says it as well."""
    if not kind.is_sparkling:
        is_so = says_sparkling(bottle.bottle)
        return f"its name says it is sparkling, and the line is {kind.called}" if is_so else None
    usual = typical_style(kind.place, [], kind.colour, None)
    is_always_so = kind.is_an_appellation and usual and usual["is_sparkling"]
    if (
        is_always_so
        and any(n.place == kind.place for n in said.named)
        or says_sparkling(f"{bottle.bottle} {bottle.description}")
    ):
        return None
    return f"nothing says that it is sparkling, and the line is {kind.called}"


def _unwanted(bottle: Found, wine: Wine, kind: Kind, outcome: Outcome) -> str | None:
    """What they refuse, what a bottle may cost, and their rules."""
    if may_name_maker(outcome.refused_makers, bottle.bottle):
        return "you said you don't want its maker"
    if never := next((w for m, w in outcome.never_by.items() if is_one_of(bottle.bottle, [m])), None):
        return never
    if outcome.most is not None and bottle.price is not None and bottle.price > outcome.most:
        return f"{dollars(bottle.price)} is more than the {dollars(outcome.most)} a bottle may cost"
    broken = [r for r in outcome.rules if not _is_set_aside(r, kind) and _allowed(r, wine).allowed is False]
    return f"your rule {quoted(broken[0].words, 300)} leaves it out" if broken else None


def _is_set_aside(rule: buying.Rule, kind: Kind) -> bool:
    """The line is there although the rule leaves such wines out: they asked for it."""
    grapes = [kind.grape] if kind.grape else []
    return rule.allows(kind.path, grapes, kind.colour, kind.is_sparkling).allowed is False


def _allowed(rule: buying.Rule, wine: Wine) -> buying.Answer:
    return rule.allows(wine.places, wine.grapes, wine.colour, wine.is_sparkling)


def _described(text: str, wishes: Sequence[Wish]) -> tuple[list[str], list[str]]:
    """What they want that a description speaks of, and what it speaks against: by the word itself, else by the quality it
    stands for."""
    words, says = words_of(text), ontology.text_axes(text, mentions=False)
    clearly = config()["case"]["clearly"]
    calls_it: list[str] = []
    denies: list[str] = []
    for wish in wishes:
        is_so = _is_said(wish.word, words)
        if is_so is None and wish.taste and wish.taste.axis in says:
            apart = says[wish.taste.axis] - MIDDLE
            is_high = (
                wish.taste.end == "high"
            ) != wish.is_unwanted  # the end that the word itself stands for
            is_so = None if abs(apart) < clearly else (apart > 0) == is_high
        if is_so is not None:
            (denies if is_so == wish.is_unwanted else calls_it).append(wish.said)
    return calls_it, denies


def _is_said(word: str, words: Sequence[str]) -> bool | None:
    """Whether a text calls the wine that; None when it doesn't speak of it, or not for sure."""
    if word not in words:
        return None
    at = words.index(word)
    return {WANTED: True, REFUSED: False}.get(stances(words, [Item(at, at + 1, "taste")])[0].meaning)


def _notes(
    bottle: Found, wine: Wine, calls_it: Sequence[str], denies: Sequence[str], outcome: Outcome
) -> Iterator[str]:
    """What is known of this very bottle."""
    yield from _as_described(bottle, calls_it, denies)
    if outcome.wishes and not calls_it and not denies:
        wanted = " or ".join(w.said for w in outcome.wishes)
        yield f"No description says that this very bottle is {wanted}: that is only usual of its kind."
    if soft := soft_year(wine, tastes_of(outcome.wishes)):
        yield soft
    words = plain_words(bottle.bottle)
    mine = [
        w
        for w in outcome.stock.bottles
        if w["producer"] and names_maker(words, w["producer"]) and wine.places[0] in w["path"]
    ]
    if mine:
        yield f"You have {len(mine)} from there by {clean(mine[0]['producer'], 60)} at home."
    for rule in outcome.rules:
        for unknown in _allowed(rule, wine).unknown:
            yield f"Whether your rule {quoted(rule.words, 300)} allows it can't be told: {unknown}."


def _not_shown(wine: Wine, said: Said, kind: Kind) -> Iterator[str]:
    """What somebody who holds the bottle should look at: where it is from, and its year."""
    if not any(n.place and kind.place in {n.place, *wine.places} for n in said.named):
        yield f"Its name doesn't say {kind.place_name}: look on the label whether it is from there."
    years, year, now = best_years(kind), wine.vintage, settings.today().year
    if year and year > now:
        yield f"{year} is no vintage that anybody can have yet."
    elif year and years and year < now - years[1]:
        yield f"{year} may be past its best: by the estimate such a wine is at its best from {now - years[1]} on."


def _as_described(bottle: Found, calls_it: Sequence[str], denies: Sequence[str]) -> Iterator[str]:
    """Whose words they are is said where it is on record: a winery praises its own wine."""
    whose = f"what {clean(bottle.page_of, 80)} says of it" if bottle.page_of else "its description"
    said = f": {quoted(bottle.description, 200)}" if bottle.page_of else ""
    if calls_it:
        yield f"By {whose} it is {', '.join(calls_it)}{said}."
    if denies:
        yield f"{whose[0].upper()}{whose[1:]} speaks against {' and '.join(denies)}{said}."


def best(checked: Sequence[Checked]) -> Checked | None:
    """Of those for one line, the one to take."""
    return min((c for c in checked if not c.against), key=lambda c: c.order, default=None)
