"""What somebody likes, buys and has, held against every kind of wine there is: what speaks for a kind and what against
it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import median

import duckdb

from .. import contracts, ontology
from ..taste import buying
from . import FAIR, GOOD, VERY_GOOD, clean, config, dollars, fit_of, plain_words, quoted
from .asked import Asked, but_for, let_in, names_of, nothing_else, one_colour, one_kind, together
from .case import Option
from .colour import colour_name
from .left_over import left_over
from .liked import Liked, Namer, Target, liked
from .liking import Fit, Liking, Named, Places, Said, clauses, likeness, may_name_maker, names_maker
from .liking import read as read_liking
from .refusals import REFUSED
from .reviewed import Kind, kinds
from .said_before import Before, Habit
from .stock import Count, Stock, is_another_grape
from .usual import Usual, Wish, wished_before, wishes_in
from .wanted import Wanted, wanted
from .wishes import Limits

_TIERS = (VERY_GOOD, GOOD, FAIR)  # what is worse comes after them
# What speaks a little against a kind, in the order in which it gives way before a case is short; and what never does.
_ENOUGH, NOT_KNOWN, _LITTLE_KNOWN, LAST_RESORT = 1, 2, 3, 4
_KEPT = "It was in the case before."


@dataclass(frozen=True)
class Candidate:
    name: str
    kind: Kind
    count: Count
    wine: Liked | None = None  # it is a wine they like
    fit: Fit | None = None
    let_down: str | None = None  # the wine that let them down, when this one is like it
    comes_and_goes: str | None = None  # how that is known, as a sentence
    is_new: bool = False  # neither a bottle nor a word of theirs is on record about it
    not_known: Sequence[tuple[buying.Rule, str]] = ()  # why nobody can tell whether a rule allows it
    may_hold: str | None = (
        None  # a grape they don't want today, which a blend of nobody knows what may be made with
    )
    price_is_open: bool = False  # they gave a highest price or a budget, and what it costs is not known

    @property
    def usd(self) -> float | None:
        """What a bottle costs: what they last paid for it, else its usual price."""
        if self.wine and self.wine.paid:
            return round(self.wine.paid["usd"], 2)
        return round(self.kind.price.usd) if self.kind.price else None


@dataclass(frozen=True)
class Against:
    """What speaks against taking a kind, as the end of a sentence, and the rule when it is one."""

    why: str
    rule: buying.Rule | None = None
    level: int = LAST_RESORT


class Buyer:
    """What they like, buy and have, and the kinds of wine there are."""

    taste: Liking  # by the names of wines alone; how wine should taste is in `wishes`
    wishes: list[Wish]
    limits: Limits
    nothing_else: list[Wanted]  # any of these colours, and no other
    refused: list[Named]  # places and grapes they don't want this time
    refused_makers: frozenset[str]  # words among which are the names of makers they don't want
    not_by: frozenset[str]  # with those of the makers they complain of
    never_by: dict[str, str]  # makers they said earlier they want nothing from, to how that is known
    favourites: list[str]  # makers they love
    asks: list[str]  # how wine should taste, where their words may mean either
    most: float | None  # what a bottle may cost
    buys: list[Wanted]
    let_down: dict[str, Liked]
    not_followed: list[str]  # what they said and nothing here goes by
    said_now: Sequence[Named]

    def __init__(self, con: duckdb.DuckDBPyConnection, asked: Asked, before: Before) -> None:
        self.asked, self.before, self.places = asked, before, Places(con)
        self.stock = Stock(con, self.places)
        self.rules = [] if asked.without_rules else before.rules
        self.requests = [wanted(name, self.places) for name in asked.only_from]
        self.numbers = _still_beside_bubbles([one_kind(n.what, self.places) for n in asked.numbers])
        wished = [w for w, n in zip(self.numbers, asked.numbers, strict=True) if w and n.most != 0]
        self._asked_for = [*self.requests, *wished]
        self._read_their_words(Namer(con, self.places, self.stock))
        named = {t.place for t in (*self._mine, *self._less, *self._kept.values())}
        self.found = kinds(
            con,
            self.places,
            named=named,
            asked_for=self._asked_for,
            described_as={x for w in self.wishes for x in w.in_descriptions},
            told_by=[w.word for w in self.wishes if not (w.says or w.is_of_one_bottle)],
            max_price=self.most,
        )
        self.likes = self._with_kinds(self._mine)
        self._liked_earlier = self._with_kinds(self._earlier).keys()
        self.let_down = self._with_kinds(self._less)
        single = [w.as_named() for w in self.likes.values()]
        self.taste = Liking(replace(Liking().likes, named=(*single, *self._regions)))
        self.usual = Usual(self.found, self.wishes)
        self._set_aside = {
            (request, rule)
            for request in self._asked_for
            for rule in self.rules
            if (of_it := [k for k in self.found if request.holds(k)])
            and all(_answer(rule, k).allowed is False for k in of_it)
        }
        self._usual_looks = [
            (w, *_usual_look([k for k in self.found if w.holds(k)])) for w in self._asked_for
        ]
        self.dear_from = self._dear_from()
        self._colours = {w.colour for w in self.wishes if w.colour}  # "crisp whites and earthy reds"
        self.buys = self._groups()

    def _read_their_words(self, namer: Namer) -> None:
        """What they say now goes before what they said earlier."""
        asked, before = self.asked, self.before
        liking, remarks = read_liking(self.places, asked.likes, asked.liked_less)
        self.nothing_else = nothing_else(liking.likes, self.places)
        self._says_only = bool(self.nothing_else)  # "just whites", and not "white wine please"
        self.nothing_else = self.nothing_else or self._one_colour(liking.likes)
        self.requests = self.requests or self.nothing_else
        self.asks = [u.question for u in liking.unclear if not u.is_a_must]
        self.asks += [r for r in remarks if r.endswith("?") and r not in {u.question for u in liking.unclear}]
        self.not_followed = [
            *(r.rstrip(".") for r in remarks if not r.endswith("?")),
            *left_over(self.places, asked.likes or "", self._makers_in(namer)),
            *left_over(self.places, asked.liked_less or "", self._makers_in(namer), is_complaint=True),
        ]
        self.limits, self.refused_makers, self.not_by = (
            liking.limits,
            liking.likes.not_by,
            liking.less.words,
        )
        self.never_by = {
            m.name: f"y{m.told_of(m.name)[1:-1]}"
            for m in before.makers_less
            if not names_maker(liking.likes.words, m.name)
        }
        self._makers_out = [
            m for m in namer.makers_named(asked.likes or "") if may_name_maker(self.refused_makers, m)
        ]
        self.favourites = [*namer.makers_named(asked.likes or ""), *(m.name for m in before.makers)]
        self.refused = [n for name in liking.likes.refused for n in names_of(name, self.places)]
        self._pairs = [w for u in liking.unclear for w in together(u, self.places)]
        self._let_in = [w for u in liking.unclear if (w := let_in(u, self.places))]
        if self.refused or self.limits.not_colours:
            self._let_in += but_for(asked.likes or "", liking.likes, self.places)
        self._let_in = list(dict.fromkeys(self._let_in))
        self._only_makers_less = not liking.less.named
        self.most = asked.most
        self._refused_colours = _refused_colours(liking)
        now = [
            *wishes_in(asked.likes, self.places),
            *wishes_in(asked.liked_less, self.places, is_unwanted=True),
        ]
        self.wishes = [*now, *(w for w in wished_before(before) if w.word not in {n.word for n in now})]
        self._unwanted_now = [w for w in now if w.is_unwanted]
        names = [n for text in before.names for n in names_of(text, self.places)]
        self._mine, self._regions = namer.of_text(asked.likes or "")
        earlier, regions = namer.of_before(before.liked)
        self._regions += [*regions, *names]
        self._less, unliked = namer.of_text(asked.liked_less or "", is_complaint=True)
        self._unliked = [
            *unliked,
            *(n for text in before.names_less for n in names_of(text, self.places)),
        ]
        self._less += namer.of_before(before.let_down)[0]
        self._unliked_now = unliked
        self._mine = _narrowest(self._mine)
        less = {_key(t) for t in self._less}
        mine = {_key(t) for t in self._mine}
        self._earlier = [t for t in earlier if _key(t) not in mine | less]
        by_others = [t for t in self._earlier if not self._is_by_a_refused(t)]
        self._mine = [
            *_narrowest([*self._mine, *by_others]),
            *(t for t in self._earlier if t not in by_others),
        ]
        self._less = [t for t in self._less if _key(t) not in mine]
        self._kept = {
            name: found[0] for name in asked.keep if (found := namer.of_text(_unlisted(name), _KEPT)[0])
        }
        told = [
            n
            for text, is_complaint in ((asked.likes, False), (asked.liked_less, True))
            for c in clauses(text or "", self.places, is_complaint=is_complaint)
            for n in c.named
        ]
        self.said_now = liking.likes.named
        self._spoken_of = {n.place or n.grape for n in (*told, *self._regions)}
        self._spoken_of |= {t.place for t in (*self._mine, *self._less)}

    def _one_colour(self, likes: Said) -> list[Wanted]:
        """Unless the kinds they ask for say another one, or a number leaves room for others: "crisp whites" and "2 white"."""
        found = one_colour(likes, self.asked.size)
        colours = {w.colour for w in self.requests if w.colour}
        counted = [n for w, n in zip(self.numbers, self.asked.numbers, strict=True) if w and w in found]
        if any(n.most is not None and n.most < self.asked.size for n in counted):
            return []
        return [] if any({w.colour} != colours for w in found if colours) else found

    def _makers_in(self, namer: Namer) -> Callable[[str], list[str]]:
        earlier = [m.name for m in (*self.before.makers, *self.before.makers_less)]
        return lambda text: [*namer.makers_named(text), *(m for m in earlier if is_one_of(text, [m]))]

    def _with_kinds(self, some: Iterable[Target]) -> dict[str, Liked]:
        return {w.name: w for t in some if (w := liked(t, self.found, self.places))}

    def _dear_from(self) -> float | None:
        """So many times what they usually pay, or what a kind of wine costs when no price is on record."""
        paid = [w["paid"]["usd"] for w in self.stock.wines if w["paid"]]
        usual = (
            paid
            if len(paid) >= config()["case"]["few_prices"]
            else [k.price.usd for k in self.found if k.price and k.is_well_known]
        )
        return median(usual) * float(config()["case"]["dear_from"]) if usual else None

    @property
    def has_taste(self) -> bool:
        """That they buy from Italy says nothing of how they like it: of a country no style is known."""
        return bool(self.wishes) or any(n.styles for n in self.taste.likes.named)

    # --- what there is ----------------------------------------------------------------------------------------------

    def candidates(self) -> list[Candidate]:
        """The wines they like, then every other kind."""
        mine = [self._candidate(name, w.kind, wine=w) for name, w in self.likes.items()]
        stand = [
            w.kind for w in self.likes.values() if not self._is_by_a_refused(w) and not self._is_too_dear(w)
        ]
        others = [k for k in self.found if not any(_is_same(k, kind) for kind in stand)]
        listed = [*mine, *map(self._judged, others)]
        names = {c.name for c in listed}
        for name in self.asked.keep:
            if name in names:
                continue
            wine = liked(self._kept[name], self.found, self.places) if name in self._kept else None
            if wine is None:
                raise ValueError(
                    f"{quoted(name, 80)} is no line of a case: write it as the last answer has it"
                )
            listed.append(replace(self._judged(wine.kind), name=name))
        return listed

    def _candidate(self, name: str, kind: Kind, wine: Liked | None = None) -> Candidate:
        answers = [(rule, _answer(rule, kind)) for rule in self.rules]
        count = self.stock.of(kind)
        return Candidate(
            name,
            kind,
            count,
            wine,
            comes_and_goes=None if wine else self._comes_and_goes(kind, count),
            is_new=not wine and not self._is_known(kind),
            not_known=[(rule, why) for rule, a in answers if a.allowed is None for why in a.unknown],
            may_hold=next((n.name for n in self.refused if _may_hold(kind, n)), None),
            price_is_open=self._price_is_open(kind, wine),
        )

    def _is_known(self, kind: Kind) -> bool:
        """Whether a bottle or a word of theirs is on record about it. That they buy from the country is no such word. When no
        bottle is on record at all, nothing can be told to be new to them."""
        if (
            not self.stock.wines
            or self.stock.has_record_of(kind)
            or not self._spoken_of.isdisjoint((kind.place, kind.grape))
        ):
            return True
        of_rules = [_as_wanted(k) for r in self.before.rules for k in (*r.only, *r.never, *r.unless)]
        return any(
            (w.grape or w.place not in (None, kind.path[-1])) and w.holds(kind)
            for w in (*self.requests, *of_rules)
        )

    def _comes_and_goes(self, kind: Kind, count: Count) -> str | None:
        """What is drunk up and bought again comes first when it is out, or soon will be."""
        habit = _habit_of(kind, self.before.comes_and_goes)
        if count.in_reach:
            lasts = f"You drank {count.drunk_lately} of it in the last 12 months, and have {count.said}."
            return lasts if count.in_reach < _wanted_of(count) and _is_often_drunk(count) else None
        if count.drunk and habit:
            return f"You drank up what you had of it, and it comes and goes with you: “{clean(habit.words, 160)}”."
        if count.drunk >= config()["case"]["drunk_up"]:
            return f"You drank {count.drunk} of it, and none is left."
        return None

    def _judged(self, kind: Kind) -> Candidate:
        wine, by_name = kind.as_wine(), None if self._is_named(kind) else self._by_name(kind)
        fit = both(by_name, self.usual.fit(kind))
        near = [
            (100.0 if _is_same(kind, less.kind) else points, name)
            for name, less in self.let_down.items()
            if (points := likeness(wine, less.as_named().styles[0])) is not None
        ]
        points, let_down = max((p for p in near if fit_of(p[0]) in (VERY_GOOD, GOOD)), default=(0.0, None))
        if fit and points < fit.points or any(n.holds(wine) for n in self.said_now):
            let_down = None  # it is nearer to what they like, or they ask for it all the same
        return replace(self._candidate(kind.called, kind), fit=fit, let_down=let_down)

    def _is_named(self, kind: Kind) -> bool:
        """Whether it is the very wine they buy, and not one that lies in the same place."""
        return any((w.place, w.grape) == (kind.place, kind.grape) for w in self.buys)

    def _by_name(self, kind: Kind) -> Fit | None:
        """A white they love says nothing of reds, nor a still wine of a sparkling one."""
        wine = kind.as_wine()
        named = [
            n
            for n in self.taste.likes.named
            if n.holds(wine)
            or any((s["colour"], s["is_sparkling"]) == (kind.colour, kind.is_sparkling) for s in n.styles)
        ]
        return (
            replace(self.taste, likes=replace(self.taste.likes, named=tuple(named))).fit(wine)
            if named
            else None
        )

    # --- what speaks against one ------------------------------------------------------------------------------------

    def against(self, candidate: Candidate, *, is_kept: bool, is_a_line: bool) -> Against | None:
        """`is_kept`: it was in the case before, and `is_a_line`: they gave a number for this very kind. A rule comes behind
        everything else that rules a kind out, so that it is named only for what it alone leaves out."""
        is_named = is_kept or is_a_line
        why = self._beyond_a_limit(candidate) or (None if is_named else self._why_not_by_itself(candidate))
        if why:
            return Against(why)
        broken = next((r for r in self.rules if self._breaks(candidate.kind, r)), None)
        if broken:
            return Against(f"your rule {quoted(broken.words, 300)} leaves it out", broken)
        return self._unpriced(candidate) or (None if is_kept else self._little(candidate))

    def _beyond_a_limit(self, candidate: Candidate) -> str | None:
        """Their words of today and the price hold for all, also for what they gave a number of or had in the case."""
        kind = candidate.kind
        if self._is_outside_the_requests(kind):
            return f"it is not among the kinds you asked for: {' or '.join(r.called for r in self.requests)}"
        numbered = [w for w in self.numbers if w and (w.colour or w.sparkling or not self._says_only)]
        if self.nothing_else and not any(w.holds(kind) for w in (*self.nothing_else, *numbered)):
            return f"you want {' or '.join(w.described for w in self.nothing_else)} this time"
        if self._is_refused(candidate):
            return "you said you don't want it"
        if grape := self._refused_in_it(kind):
            return f"it is usually made with {grape}, which you don't want"
        if candidate.name in self._liked_earlier and (now := self._goes_against(candidate)):
            return now
        if self.asked.only_new and self.stock.has_record_of(kind):
            return "you have had it, or a wine of its grape or place"
        return self._beyond_the_price(candidate) or (
            None if candidate.wine else self._not_as_sweet_as_asked(kind)
        )

    def _is_outside_the_requests(self, kind: Kind) -> bool:
        """What only their words say, the colours they want this time, is looked at by itself."""
        return bool(self.asked.only_from) and not any(r.holds(kind) for r in self.requests)

    def _beyond_the_price(self, candidate: Candidate) -> str | None:
        if self.most is None:
            return None
        if candidate.wine and self._is_too_dear(candidate.wine):
            return (
                f"you paid {dollars(candidate.usd or 0)} for it, and a bottle may cost {dollars(self.most)}"
            )
        if not _is_within(candidate.kind):
            return f"few of them cost {dollars(self.most)} or less"
        return None

    def _is_too_dear(self, wine: Liked) -> bool:
        return bool(self.most is not None and wine.paid and wine.paid["usd"] > self.most)

    def _why_not_by_itself(self, candidate: Candidate) -> str | None:
        """What speaks against a kind as long as they don't ask for that very one."""
        kind, habit = candidate.kind, _habit_of(candidate.kind, self.before.stays)
        issaid_now = candidate.wine and candidate.name not in self._liked_earlier
        if habit and not issaid_now and not self._asks_for(kind, habit.kind.place, habit.kind.grape):
            return f"it stays put with you: “{clean(habit.words, 160)}”"
        if candidate.wine:
            return None
        if self._is_unasked(candidate):
            return f"you didn't ask for {'bubbles' if kind.is_sparkling else f'a {colour_name(kind.colour)}'}"
        if kind.place in config()["case"]["says_nothing"]:
            return "such a label says nothing of where it comes from"
        if not kind.is_well_known and not any(w.holds(kind) for w in self._asked_for):
            return "too little is on record of it"
        return self._unwanted(kind)

    def _little(self, candidate: Candidate) -> Against | None:
        """What gives way before a case is short."""
        kind, count = candidate.kind, candidate.count
        if count.in_reach >= _wanted_of(count) and not self._is_narrow(kind):
            return Against(f"you have {count.said}", level=_ENOUGH)
        if candidate.not_known:
            return Against(
                f"nobody can tell whether your rule {quoted(candidate.not_known[0][0].words, 300)} allows it",
                level=NOT_KNOWN,
            )
        if candidate.may_hold:
            return Against(f"nobody can tell whether {candidate.may_hold} is in it", level=NOT_KNOWN)
        if candidate.wine or kind.is_well_known:
            return None
        return Against("too little is on record of it", level=_LITTLE_KNOWN)

    def _price_is_open(self, kind: Kind, wine: Liked | None) -> bool:
        has_a_limit = self.most is not None or self.asked.budget is not None
        return has_a_limit and kind.price is None and not (wine and wine.paid)

    def _unpriced(self, candidate: Candidate) -> Against | None:
        """A limit that nobody can check is only met by what they ask for by name, and not where others like it cost more."""
        if not candidate.price_is_open:
            return None
        kind = candidate.kind
        if not candidate.wine and not self._asks_for(kind, kind.place, kind.grape):
            return Against("what it costs is not known")
        others = [k for k in self.found if k.price and k.look_there == kind.look_there]
        if self.most is not None and others and not any(_is_within(k) for k in others):
            return Against(
                f"what it costs is not known, and others from there cost more than {dollars(self.most)}"
            )
        return Against("what it costs is not known", level=_LITTLE_KNOWN)

    def _is_narrow(self, kind: Kind) -> bool:
        """Whether a number asks for such a wine, and not for all that comes from a country."""
        return any(
            w.holds(kind) and (w.grape or w.place and self.places.nodes[w.place]["level"] != "country")
            for w in self._asked_for[len(self.requests) :]
        )

    def _asks_for(self, kind: Kind, place: str | None, grape: str | None) -> bool:
        """Whether they ask for wines from there, or of that grape, and not only for a wider kind."""
        return any(
            w.holds(kind) and (place and place in self.places.above(w.place) or grape and grape == w.grape)
            for w in self._asked_for
        )

    def _breaks(self, kind: Kind, rule: buying.Rule) -> bool:
        """What is asked for this time goes before a rule."""
        if _answer(rule, kind).allowed is not False:
            return False
        return not any(r.holds(kind) for r, aside in self._set_aside if aside == rule)

    def _is_refused(self, candidate: Candidate) -> bool:
        """By what they said for this time. That goes before every liking of theirs, and before one in the same sentence."""
        kind, wine = candidate.kind, candidate.wine
        if any(w.holds(kind) for w in self._let_in):
            return False
        if kind.colour in self.limits.not_colours or self.limits.sparkling is False and kind.is_sparkling:
            return True
        if wine and self._is_by_a_refused(wine):
            return True
        it = kind.as_wine()  # who wants no Chianti wants no Chianti Classico
        by_name = any(n.holds(it) or not n.akin.isdisjoint(it.places) for n in self.refused)
        return by_name or any(w.holds(kind) for w in self._pairs)

    def _refused_in_it(self, kind: Kind) -> str | None:
        """The Merlot of a Bordeaux blend."""
        if kind.grape in config()["case"]["unnamed_grapes"] or any(w.holds(kind) for w in self._let_in):
            return None
        inside = ontology.grapes_in(kind.grape) if kind.grape else ()
        return next((n.name for n in self.refused if n.grape and not n.place and n.grape in inside), None)

    def _is_by_a_refused(self, wine: Liked | Target) -> bool:
        """Then others may still make a wine of that kind for them."""
        if not wine.maker:
            return False
        return may_name_maker(self.refused_makers, wine.maker) or is_one_of(wine.maker, self.never_by)

    def _goes_against(self, candidate: Candidate) -> str | None:
        """What they say now against a wine of this kind, whatever they said of it earlier."""
        kind, maker = candidate.kind, candidate.wine and candidate.wine.maker
        if maker and self._only_makers_less and may_name_maker(self.not_by, maker):
            return "you said you like its maker less"
        if less := next((_called(n) for n in self._unliked_now if n.holds(kind.as_wine())), None):
            return f"you said you don't like {less}"
        for wish in self._unwanted_now:
            if wish.colour in (None, kind.colour) and self.usual.is_much(kind, wish):
                return f"such wines are usually {wish.word}, which you don't want this time"
        return None

    def _not_as_sweet_as_asked(self, kind: Kind) -> str | None:
        """Dry, unless they say otherwise or ask for a wine that usually isn't."""
        out = self.limits.not_sweetness
        is_as_asked = kind.sweetness not in out if out else kind.sweetness == "dry"
        if self.limits.sweetness:
            is_as_asked = kind.sweetness == self.limits.sweetness
        elif not out and not is_as_asked:
            is_as_asked = any(
                w.holds(kind) and kind.sweetness in (w.sweetness, sweetness)
                for w, _, sweetness in self._usual_looks
            )
        return None if is_as_asked else f"it is {kind.sweetness.replace('_', '-')}, which was not asked for"

    def _unwanted(self, kind: Kind) -> str | None:
        """By their own words, now or before."""
        less = [x.replace("_", "-") + " wine" for x in _looks(kind) if x in self.before.looks_less]
        less += [
            _called(n)
            for n in self._unliked
            if n.holds(kind.as_wine())
            and (n in self._unliked_now or not self._asks_for(kind, n.place, n.grape))
        ]
        return f"you said you don't like {less[0]}" if less else None

    def _is_unasked(self, candidate: Candidate) -> bool:
        """Bubbles and rosé are for those who speak of them or had some, or who ask for a wine that usually is one."""
        kind = candidate.kind
        if candidate.count.in_reach or candidate.count.drunk or _looks(kind)[0] in self.before.looks:
            return False
        if any(
            w.holds(kind) and look == (kind.colour, kind.is_sparkling) for w, look, _ in self._usual_looks
        ):
            return False
        if kind.is_sparkling:
            asks = [self.limits.sparkling, *(r.sparkling for r in (*self._asked_for, *self.nothing_else))]
            return not (any(asks) or any(w.kind.is_sparkling for w in self.likes.values()))
        if kind.colour not in config()["case"]["on_request"]:
            return False
        named = {self.limits.colour, *(r.colour for r in (*self._asked_for, *self.nothing_else))}
        named |= {w.colour for w in self.wishes}
        named |= {n.colour for n in self._regions} | {w.kind.colour for w in self.likes.values()}
        return kind.colour not in named

    # --- for the case -----------------------------------------------------------------------------------------------

    def option(self, candidate: Candidate, counted: frozenset[int], wished: int) -> Option:
        kind, fit = candidate.kind, candidate.fit
        tier, is_near = self._tier(candidate)
        near = -round(fit.points / config()["case"]["as_near"]) if fit else 0
        missing = max(0, _wanted_of(candidate.count) - candidate.count.in_reach)
        return Option(
            name=candidate.name,
            places=kind.path,
            region=self._region(kind),
            look=kind.look,
            order=(
                -2 if candidate.wine else tier,
                candidate.count.in_reach,
                candidate.count.alike,
                kind.price is None,
                near,
                -kind.made_by,
            ),
            again=(wished or missing) if candidate.wine else 0,
            is_liked=candidate.wine is not None,
            usd=candidate.usd,
            is_named=self._is_named(kind),
            is_new=candidate.is_new,
            is_near=is_near and not candidate.let_down,
            is_poor=tier > _TIERS.index(FAIR),
            near_to=fit.near_to if fit else None,
            of=frozenset(i for i, w in enumerate(self.buys) if w.holds(kind)),
            counted=counted,
            mix=None if self.has_taste else (kind.colour, kind.is_sparkling),
        )

    def _tier(self, candidate: Candidate) -> tuple[int, bool]:
        """How early it goes in, the first of all before 0, and whether it is near to what they like."""
        kind, fit = candidate.kind, candidate.fit
        said = fit.said if fit else FAIR if self.has_taste and kind.colour not in self._colours else GOOD
        if candidate.comes_and_goes and not candidate.let_down and said in _TIERS:
            return -1, True
        tier = _TIERS.index(said) if said in _TIERS else len(_TIERS)
        tier += bool(candidate.let_down) + (candidate.count.alike >= config()["case"]["enough"])
        tier += bool(self.dear_from and (candidate.usd or 0) > self.dear_from and self.most is None)
        return tier, said in (VERY_GOOD, GOOD)

    def _region(self, kind: Kind) -> str:
        return next((p for p in kind.path if self.places.nodes[p]["level"] == "region"), kind.path[-1])

    def _groups(self) -> list[Wanted]:
        """The kinds they buy, each of which gets a place: those asked for, and those their rules speak of. A rule for a part
        of the world only, "of German wine only Riesling", asks for no Riesling, unless the same words say what they buy
        elsewhere."""
        of_rules = [
            _as_wanted(kind)
            for rule in self.rules
            for kind in rule.only
            if not rule.within or any(rule.words == other.words and other.outside for other in self.rules)
        ]
        inside = [
            w
            for w in of_rules
            if not self.requests or any(w.holds(k) and r.holds(k) for k in self.found for r in self.requests)
        ]
        colours = [Wanted(colour=c) for c in sorted(self._colours) if len(self._colours) > 1]
        return list(dict.fromkeys((*self.requests, *inside, *(colours if not self.requests else ()))))

    # --- what they asked for ----------------------------------------------------------------------------------------

    def counting(self, number: int, candidates: Mapping[str, Candidate]) -> set[str]:
        """The candidates that a number counts: the line of that name, else all of that kind."""
        name, kind = self.asked.numbers[number].what, self.numbers[number]
        if name in candidates:
            return {name}
        return {c.name for c in candidates.values() if kind and kind.holds(c.kind)}

    def kept_from_them(
        self, against: Mapping[str, Against], candidates: Mapping[str, Candidate]
    ) -> dict[str, str]:
        """What they speak of today and a rule leaves out altogether, each with the best known kind of it."""
        found = {}
        for named in self.said_now:
            of_it = [c.name for c in candidates.values() if named.holds(c.kind.as_wine())]
            if of_it and all(name in against and against[name].rule for name in of_it):
                found[named.name] = of_it[0]
        return found

    def wishes_against_a_rule(
        self, against: Mapping[str, Against], candidates: Mapping[str, Candidate]
    ) -> list[str]:
        """A saved rule goes before a wish only until they say so."""
        by_rule: dict[str, list[str]] = {}
        for wish, name in self.kept_from_them(against, candidates).items():
            by_rule.setdefault(against[name].rule.words, []).append(wish)  # type: ignore[union-attr]
        return [
            f"You spoke of {' and '.join(names)}, and your rule {quoted(words, 300)} leaves it out: shall I leave that rule"
            " aside for this case?"
            for words, names in by_rule.items()
        ]

    def understood(self) -> str | None:
        """What was taken for a refusal, so that they can put it right."""
        colours = [f"{colour_name(c)} wine" for c in self._refused_colours]
        bubbles = ["sparkling wine"] if self.limits.sparkling is False else []
        out = [*colours, *bubbles, *(n.name for n in self.refused), *(w.described for w in self._pairs)]
        out += [f"wine by {clean(m, 60)}" for m in self._makers_out]
        if out:
            let_in = " and ".join(w.described for w in self._let_in)
            return f"Left out by your words: {', '.join(dict.fromkeys(out))}{f', but not {let_in}' if let_in else ''}."
        kept = [w.described for w in self.nothing_else]
        if not kept and self.limits.not_colours:  # "crisp whites and earthy reds"
            every = contracts.enum("dim_wines", "colour")
            kept = [f"{colour_name(c)} wine" for c in every if c not in self.limits.not_colours]
        return f"Kept to {' and '.join(kept)}, by your words." if kept else None

    def beyond_their_rules(self) -> list[str]:
        of_rule: dict[str, set[str]] = {}
        for request, rule in self._set_aside:
            of_rule.setdefault(rule.words, set()).add(request.called)
        return [
            f"This goes beyond your rule {quoted(words, 300)} for this once, since you asked for"
            f" {' and '.join(sorted(names))}."
            for words, names in sorted(of_rule.items())
        ]


def _still_beside_bubbles(numbers: Sequence[Wanted | None]) -> list[Wanted | None]:
    """ "8 white, 4 sparkling": then the whites are still."""
    if not any(w and w.sparkling for w in numbers):
        return list(numbers)
    return [
        replace(w, sparkling=False) if w and w.colour and w.sparkling is None and not w.names_a_wine else w
        for w in numbers
    ]


def _usual_look(there: Sequence[Kind]) -> tuple[tuple[str, bool] | None, str | None]:
    """The colour, with or without bubbles, that most of these wines have, and how sweet they usually are."""
    looks, sweetness = Counter[tuple[str, bool]](), Counter[str]()
    for kind in there:
        looks[kind.colour, kind.is_sparkling] += kind.wines
        sweetness[kind.sweetness] += kind.wines
    if not looks:
        return None, None
    how_sweet, wines = sweetness.most_common(1)[0]
    is_usual = wines >= config()["case"]["usually_from"] * sweetness.total()
    return looks.most_common(1)[0][0], how_sweet if is_usual else None


def _refused_colours(liking: Liking) -> list[str]:
    said = [c for c, stance in liking.likes.wishes.colours if stance.meaning == REFUSED]
    return [c for c in dict.fromkeys((*said, *liking.less.turned_down)) if c in liking.limits.not_colours]


def _is_often_drunk(count: Count) -> bool:
    return count.drunk_lately >= int(config()["case"]["drunk_up"])


def _wanted_of(count: Count) -> int:
    """How many of a kind are enough: more of what they drink all the time."""
    rules = config()["case"]
    lasts = round(count.drunk_lately * rules["lasts_months"] / 12) if _is_often_drunk(count) else 0
    return max(int(rules["enough"]), lasts)


def is_one_of(maker: str, makers: Iterable[str]) -> bool:
    """Whether the words hold the whole name of one of these makers."""
    words = plain_words(maker)
    return any(names_maker(words, m) for m in makers)


def both(by_name: Fit | None, by_taste: Fit | None) -> Fit | None:
    """How near a kind comes to the wines they named and to how they want wine to taste."""
    if by_name is None or by_taste is None:
        return by_name or by_taste
    return Fit(
        (by_name.points + by_taste.points) / 2,
        [*by_name.reasons, *by_taste.reasons],
        [*by_name.cautions, *by_taste.cautions],
        by_name.near_to,
    )


def _answer(rule: buying.Rule, kind: Kind) -> buying.Answer:
    """The only place where a rule is asked."""
    grapes = [kind.grape] if kind.grape else []
    return rule.allows(kind.path, grapes, kind.colour, kind.is_sparkling)


def _looks(kind: Kind) -> list[str]:
    """In the words of the ontology's styles. Every bubbly is white or rosé as well, so that is not said of it."""
    return ["sparkling" if kind.is_sparkling else kind.colour, kind.sweetness]


def _called(named: Named) -> str:
    return f"{colour_name(named.colour)} {named.name}" if named.colour else named.name


def _habit_of(kind: Kind, habits: Iterable[Habit]) -> Habit | None:
    return next(
        (h for h in habits if _as_wanted(h.kind).holds(kind) or _is_the_wider_name(kind, h.kind)), None
    )


def _is_the_wider_name(kind: Kind, of: buying.Kind) -> bool:
    """Whether a label with this place may well mean that one: Barossa, for the Barossa Valley."""
    if not of.place or kind.place not in ontology.path(of.place)[:-1]:
        return False
    is_part = f"{ontology.name('place', of.place)} ".startswith(f"{kind.place_name} ")
    return is_part and replace(_as_wanted(of), place=kind.place).holds(kind)


def _is_within(kind: Kind) -> bool:
    """Whether enough of its bottles cost no more than the highest price."""
    return kind.price is None or kind.price.affordable >= config()["case"]["affordable_from"]


def _may_hold(kind: Kind, refused: Named) -> bool:
    """Whether a blend whose grapes nobody named can be made with that one."""
    if not refused.grape or refused.place or kind.grape not in config()["case"]["unnamed_grapes"]:
        return False
    return kind.is_sparkling or ontology.entry("grape", refused.grape).get("colour") == kind.colour


def _key(target: Target) -> tuple[object, ...]:
    """Two names for one wine; of another maker it is another one."""
    return target.place, target.colours[:1], target.maker


def _narrowest(some: Sequence[Target]) -> list[Target]:
    """ "Volnay, above all the one by Dupont" is one wine. Each wine once."""
    single = {(t.place, t.colours[:1]) for t in some if t.is_one}
    kept = [t for t in some if t.is_one or (t.place, t.colours[:1]) not in single]
    return list({_key(t): t for t in reversed(kept)}.values())[::-1]


def _unlisted(line: str) -> str:
    """The name of a line as words side by side: "Chablis, white, Chardonnay"."""
    return line.replace(",", "")


def _is_same(one: Kind, other: Kind) -> bool:
    """The same wine to somebody who asks for it by its name: of an appellation the colour is enough, unless it is sold by
    its grape."""
    if (one.place, one.colour, one.is_sparkling) != (other.place, other.colour, other.is_sparkling):
        return False
    is_other = not one.is_an_appellation or is_another_grape([one.grape] if one.grape else None, other)
    return one.sweetness == other.sweetness and (one.grape == other.grape or not is_other)


def _as_wanted(kind: buying.Kind) -> Wanted:
    return Wanted(kind.place, kind.grape, kind.colour, kind.sparkling)
