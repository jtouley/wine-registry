"""Which of the bottles in a shop to take, from photos or a typed list: how near each comes to what the person says they like,
whether the tag is fair, when to drink it, and which of them they have at home."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from statistics import median
from typing import Any

import duckdb
from rapidfuzz import fuzz, process

from .. import contracts, ontology, settings
from ..queries import check_limit, rows
from . import FAIR, POOR, clean, config, explain, known_producers, plain_words, quoted
from .choice import Judged, best_buy, in_order, the_few, to_skip
from .colour import colour_name, colours_named
from .labels import Bottle, bottles, left_by_the_place, made_in, same_grapes, same_words
from .liking import Fit, Liking, Places
from .liking import read as read_liking
from .reference import allows_sweetness
from .said_before import Before
from .suits import Yardstick, occasion, yardstick
from .wishes import VINTAGE, Limits, checked, to_ask_first

_NO_PRICE = "No price in US dollars is known."
_NOT_COMPARED = "None of these wines can be compared with that: name a wine, a place, a grape or a taste."
_NO_COMPARISON = "There is no fair price to compare it with here: look it up."
# The one question that helps most, when nothing is known of what they like. It asks for a wine, never for a rating.
QUESTION = "Which wine did you love lately, and what may a bottle cost?"
_WHICH_WINE = "Which wine did you love lately?"  # when the price is settled
_THEIR_WINE = "Which wine does the person it is for like to drink?"


def judge(
    con: duckdb.DuckDBPyConnection,
    labels: Sequence[Mapping[str, Any]],
    *,
    likes: str | None = None,
    liked_less: str | None = None,
    asked: Limits | None = None,
    dish: str | None = None,
    before: Before | None = None,
    is_for_another: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """The best few of the wines on `labels` (contracts/shelf_labels), read from photos or typed, each with a verdict; see
    contracts/shelf_verdicts. Beside them, in a line each: those that are at home already, those to skip and,
    in `look_at_the_label`, those that may be of a colour they don't want. The rest is counted; with a `limit` that many are
    given, whatever is known of them.

    `likes` is what the person says they like, in their words: wines, places, grapes, how it should taste, a colour, a
    highest price. `liked_less` is the same for what they liked less. Without either the tag alone decides, where there is a
    fair price to compare it with, and `question` is what to ask them first. `asked` has limits that every wine must keep.
    `dish` is what the wine is for, to be opened now. What they said `before` (said_before.said_before) counts where the words of
    now leave it open, and their rules for buying hold unless they ask for such a wine by name. A wine that `is_for_another` goes by
    that person's taste, so what is said now is theirs and nothing else is known of it.
    A wine that is there twice is judged once, at its lowest price. Raises ValueError for a colour or a sweetness that
    dim_wines doesn't have.
    """
    if limit is not None:
        check_limit(limit)
    places, given = Places(con), checked(asked or Limits())
    liking, remarks = read_liking(places, likes, liked_less, given.colour)
    meal = occasion(dish)
    limits = _both(given, _both(liking.limits, meal.limits))
    found = bottles(con, labels, places)
    first = to_ask_first(liking.unclear, given)
    if not first and _is_said_in_vain(likes or liked_less, liking, found):
        if limits == Limits():
            remarks.append(_NOT_COMPARED)
        liking = Liking()
    held = yardstick(places, liking, limits, meal.dishes, None if is_for_another else before)
    at_home = _at_home(con, found)
    ranked = in_order(_judge_one(b, held, known) for b, known in zip(found, at_home, strict=True))
    judged, to_look_at = ([j for j in ranked if j.is_undecided is so] for so in (False, True))
    picked = judged[:limit] if limit else the_few(judged)
    most = limit or config()["shelf"]["few"]
    verdicts, shared = _said_once([j.verdict for j in picked])
    return {
        "question": " ".join(first) or _question(held, is_for_another=is_for_another),
        "verdicts": [
            contracts.complete_row("shelf_verdicts", {"rank": i, **v}) for i, v in enumerate(verdicts, 1)
        ],
        "best_buy": None if first else best_buy(judged),
        "already_yours": [
            f"{quoted(b.line)}: {known}" for b, known in zip(found, at_home, strict=True) if known
        ],
        "to_skip": to_skip(judged, picked),
        "look_at_the_label": [_look_at(j) for j in to_look_at[:most]],
        "remarks": [
            *_what_it_goes_by(judged, held),
            # A place that makes wine of several colours is no reason to ask: here one sees which there are.
            *(r for r in (*remarks, *meal.remarks) if r not in first and not r.endswith("?")),
            *shared,
            *_left_out_by_a_rule(found, held),
            *_the_rest(judged, picked),
            *_more_to_look_at(len(to_look_at) - most),
            *_not_judged(labels),
        ],
    }


def _is_said_in_vain(words: str | None, liking: Liking, found: Iterable[Bottle]) -> bool:
    return bool(words) and not any(liking.fit(b.as_wine()) for b in found)


def _both(asked: Limits, said: Limits) -> Limits:
    """What was given as an option wins over the words."""
    return Limits(
        colour=asked.colour or said.colour,
        sparkling=said.sparkling if asked.sparkling is None else asked.sparkling,
        sweetness=asked.sweetness or said.sweetness,
        not_sweetness=() if asked.sweetness else said.not_sweetness,
        only=asked.only,
        leave_out=(*asked.leave_out, *said.leave_out),
        max_price_usd=said.max_price_usd if asked.max_price_usd is None else asked.max_price_usd,
        not_colours=asked.not_colours or (() if asked.colour else said.not_colours),
    )


def _question(held: Yardstick, *, is_for_another: bool) -> str | None:
    """One, and only when nothing of the taste is known."""
    if held.is_known:
        return None
    if is_for_another:
        return _THEIR_WINE
    return QUESTION if held.limits.max_price_usd is None else _WHICH_WINE


def _judge_one(bottle: Bottle, held: Yardstick, at_home: str | None) -> Judged:
    usual, basis, words = _usual_price(bottle)
    verdict: dict[str, Any] = {
        "label": bottle.line,
        "shelf_price_usd": bottle.tag,
        "typical_price_usd": None if usual is None else round(usual, 2),
        "price_basis": basis,
        "fit": None,
    }
    if not bottle.is_readable:
        return Judged(verdict | {"verdict": "UNSURE", "reasons": ["The label could not be read."]})
    again = held.let_down(bottle)
    if against := _against_the_limits(bottle, held.limits, held.places) or again or held.rule_against(bottle):
        let_down = again if against == again else None
        return Judged(verdict | {"verdict": "PASS", "reasons": [against]}, let_down=let_down)
    return _weighed(verdict, bottle, held, usual, _by_price(bottle, usual, basis, words), at_home)


def _weighed(
    verdict: dict[str, Any],
    bottle: Bottle,
    held: Yardstick,
    usual: float | None,
    by_price: tuple[str, str],
    at_home: str | None,
) -> Judged:
    """What nothing rules out: by how well it suits, its price, and how ready it is."""
    fit, times = held.fit(bottle), bottle.tag / usual if bottle.tag and usual else None
    age, sweetness = _by_its_age(bottle, held), _dry_or_sweet(bottle, held.limits)
    points = None if fit is None else fit.points - (config()["liking"]["by_age"] if age else 0)
    answer, price = by_price
    of_the_place, is_far_above = _beside_its_place(bottle) if usual is None else ([], False)
    verdict |= {
        "fit": fit.said if fit else None,
        "verdict": _verdict(
            "DEAR" if is_far_above else answer,
            fit,
            is_in_doubt=bool(sweetness) or _is_faded(bottle) or (bool(held.dishes) and _is_too_young(bottle)),
            nothing_said=not held.is_known,
        ),
        "reasons": [
            *((*fit.reasons, *fit.cautions) if fit else ()),
            price,
            *of_the_place,
            *(() if fit else _how_it_tastes(bottle)),
            *_when_to_drink(bottle),
            *age,
            *([at_home] if at_home else []),
            *held.open_rules(bottle),
            *bottle.remarks,
            *sweetness,
            *_not_known(bottle, held.places),
        ],
    }
    return Judged(
        verdict,
        points,
        times,
        is_far_above,
        is_undecided=_may_be_of_another_colour(bottle, held.limits, verdict),
        price_for_750=bottle.price_for_750,
    )


def _verdict(by_price: str, fit: Fit | None, *, is_in_doubt: bool, nothing_said: bool) -> str:
    """The tag can speak against a wine that suits; with nothing against it, what they said they like decides. When they said
    nothing, only a tag below the usual price speaks for a wine."""
    if by_price == "OVERPRICED":
        return by_price
    if fit and fit.said == POOR:
        return "PASS"
    if by_price == "DEAR" or is_in_doubt or (fit and fit.said == FAIR):
        return "UNSURE"
    return "BUY" if fit or (nothing_said and by_price == "CHEAP") else "UNSURE"


# --- the limits -----------------------------------------------------------------------------------------------------


def _against_the_limits(bottle: Bottle, limits: Limits, places: Places) -> str | None:
    """Why it is not what was asked for; what is not known of it speaks against nothing."""
    most, colour = limits.max_price_usd, bottle.colour
    if most is not None and bottle.tag is not None and bottle.tag > most:
        return f"Over your budget: ${bottle.tag:.2f} against ${most:.2f}."
    if colour and _breaks_the_limit(colour, limits):
        return f"It is {colours_named([colour])}, not the colour you asked for."
    is_sparkling = bottle.is_sparkling
    if limits.sparkling not in (None, is_sparkling):
        return (
            "It is sparkling, which you didn't want."
            if is_sparkling
            else "It is not sparkling, as far as the label says."
        )
    if not bottle.is_dry_or_sweet and not allows_sweetness(limits, bottle.sweetness):
        found = (bottle.sweetness or "dry, as far as the label says").replace("_", "-")
        return f"It is {found}, which is not what you asked for."
    if limits.only and not any(_is_a(bottle, name, places) for name in limits.only):
        return "It is none of those you wanted to keep to."
    if left_out := next((n for n in limits.leave_out if _is_a(bottle, n, places)), None):
        return f"You wanted no {quoted(left_out, 40)}."
    return None


def _dry_or_sweet(bottle: Bottle, limits: Limits) -> list[str]:
    """The doubt about a wine that may not be as sweet, or as dry, as they want."""
    if not bottle.is_dry_or_sweet or not (limits.sweetness or limits.not_sweetness):
        return []
    return ["Such wines are made dry and sweet, and the label doesn't say which this is."]


def _may_be_of_another_colour(bottle: Bottle, limits: Limits, verdict: Mapping[str, Any]) -> bool:
    """Than they want, since nobody knows its colour. What speaks against the wine anyway goes before that. A grape of a colour
    that the place doesn't make tells that one of the two was misread."""
    if bottle.colour or verdict["verdict"] not in ("BUY", "UNSURE"):
        return False
    made, grapes = made_in(bottle.path), [ontology.style(None, [g], None) for g in bottle.grapes]
    possible = {*made, *(s["colour"] for s in grapes if s)} if made else contracts.enum("dim_wines", "colour")
    return any(_breaks_the_limit(colour, limits) for colour in possible)


def _breaks_the_limit(colour: str, limits: Limits) -> bool:
    return colour in limits.not_colours or limits.colour not in (None, colour)


def _is_a(bottle: Bottle, name: str, places: Places) -> bool:
    place, grape = places.called(name), ontology.grape_meant(name)
    return place in bottle.places if place else grape is not None and grape in bottle.grapes


# --- the price ------------------------------------------------------------------------------------------------------


def _usual_price(bottle: Bottle) -> tuple[float | None, str, str]:
    """What this wine costs elsewhere, or its maker's other wines of the same place, level and colour: with its basis, and in
    words. Only prices that are about the same make one. The median of a place says nothing about one wine of it."""
    if bottle.other_size:
        return None, "none", ""
    offer = next((o for o in bottle.offers if o["price_usd"] is not None), None)
    if offer:
        words = f"the cheapest US offer on Vivino on {settings.day_of(offer['fetched_at'])}"
        of_the_year = offer["vintage"] == bottle.vintage
        return (
            offer["price_usd"],
            "vivino_offer",
            words if of_the_year else f"{words}, for no or another vintage",
        )
    prices, others = _prices(bottle.reviews), _prices(bottle.kin)
    if _is_one_price(prices, wines=len(prices)):
        return median(prices), "same_wine", f"{len(prices)} old reviews of it at today's price level"
    wines = len({_without_the_year(r["title"]) for r in bottle.kin if r["price_today"] is not None})
    if _is_one_price(others, wines=wines):
        words = f"{wines} other wines of this maker, place and level in old reviews at today's price level"
        return median(others), "same_producer", words
    return None, "none", ""


def _without_the_year(title: str) -> str:
    return " ".join(w for w in plain_words(title) if not VINTAGE.fullmatch(w))


def _is_one_price(prices: Sequence[float], wines: int) -> bool:
    limits = config()["shelf"]
    return wines >= limits["min_prices"] and max(prices) <= limits["one_price"] * min(prices)


def _prices(reviews: Iterable[Mapping[str, Any]]) -> list[float]:
    return [r["price_today"] for r in reviews if r["price_today"] is not None and r["corpus"] != "vivino"]


def _by_price(bottle: Bottle, usual: float | None, basis: str, words: str) -> tuple[str, str]:
    """What the tag says for or against it, and why: CHEAP, FAIR, DEAR (but not beyond doubt), OVERPRICED or UNSURE."""
    if bottle.tag is None:
        return "UNSURE", _NO_PRICE
    if bottle.other_size:
        return "UNSURE", (
            f"${bottle.tag:.2f} for {bottle.other_size} ml comes to ${bottle.price_for_750:.2f} for 750 ml. Usual prices are known for"
            " bottles of 750 ml only."
        )
    if usual is None:
        return "UNSURE", _NO_COMPARISON
    limits, times = config()["shelf"], bottle.tag / usual
    if times <= limits["dearer_from"]:
        return (
            "CHEAP" if times < 1 else "FAIR",
            f"${bottle.tag:.2f} against a usual ${usual:.2f}, by {words}.",
        )
    answer = "OVERPRICED" if times > limits["overpriced_factor"][basis] else "DEAR"
    return answer, f"${bottle.tag:.2f} is {times:.1f} times the usual price, by {words}."


def _beside_its_place(bottle: Bottle) -> tuple[list[str], bool]:
    """What wines of its place cost, for whoever can't tell whether a tag is odd, and whether this one is far above that. The
    maker may well be the reason, so it is no verdict."""
    limits, prices = config()["shelf"]["of_the_place"], bottle.of_the_place
    if bottle.other_size or len(prices) < limits["min_prices"]:
        return [], False
    low, high = (round(prices[int(share * (len(prices) - 1))]) for share in limits["usual"])
    kind = f"{colour_name(bottle.colour).capitalize()} wines" if bottle.colour else "Wines"
    said = (
        f"{kind} from {bottle.path[0]['name']} mostly cost ${low} to ${high}, by {len(prices)} old reviews at"
        " today's price level"
    )
    if bottle.tag is None:
        return [f"{said}."], False
    if bottle.tag >= limits["far_above"] * median(prices):
        return [
            f"{said}. ${bottle.tag:.2f} is far above that: the maker may be the reason, so ask or look it up."
        ], True
    where = "below" if bottle.tag < low else "above" if bottle.tag > high else "within"
    return [f"{said}: ${bottle.tag:.2f} is {where} that."], False


# --- what else is known of it ---------------------------------------------------------------------------------------


def _how_it_tastes(bottle: Bottle) -> list[str]:
    traits = explain(bottle.axes, bottle.axes, bottle.colour)[0]
    return [f"Expect {', '.join(traits)}."] if traits else []


def _window(bottle: Bottle) -> list[int] | None:
    if not bottle.vintage or not bottle.style:
        return None
    return ontology.window(bottle.style, bottle.appellation_id, bottle.vintage)


def _is_faded(bottle: Bottle) -> bool:
    window = _window(bottle)
    return window is not None and _this_year() > window[-1]


def _is_too_young(bottle: Bottle) -> bool:
    window = _window(bottle)
    return window is not None and _this_year() < window[0]


def _when_to_drink(bottle: Bottle) -> list[str]:
    window, year = _window(bottle), _this_year()
    if window is None:
        return [] if bottle.vintage else ["No vintage is given, so when to drink it is not known."]
    ready, best_from, best_until, drink_by = window
    if year < ready:
        return [f"Not ready before {ready}, by the estimate: one to keep."]
    if year > drink_by:
        return [f"Its time ended in {drink_by}, by the estimate: it may have faded."]
    if year > best_until:
        return [f"Its best years ended in {best_until}, by the estimate: drink it by {drink_by}."]
    return [f"Ready to drink, by the estimate at its best from {best_from} to {best_until}."]


def _by_its_age(bottle: Bottle, held: Yardstick) -> list[str]:
    """A tendency, for someone who wants it crisp: a white rounds out with the years, before its window ends."""
    wants_crisp = any(t.axis == "acidity" and t.end == "high" for t in held.tastes)
    window, year = _window(bottle), _this_year()
    if not wants_crisp or window is None or bottle.vintage is None or bottle.colour == "red":
        return []
    _, best_from, best_until, _ = window
    if year < best_from + config()["liking"]["older_from"] * (best_until - best_from):
        return []
    return [
        f"At {year - bottle.vintage} years such a wine tends to be rounder and less crisp than a young one."
    ]


def _this_year() -> int:
    return settings.today().year


def _not_known(bottle: Bottle, places: Places) -> list[str]:
    label, said = bottle.label, []
    place = label.get("appellation_label")
    if place and bottle.appellation_id is None:
        meant = process.extractOne(
            place,
            [n["name"] for n in places.nodes.values()],
            processor=ontology.normalise,
            scorer=fuzz.ratio,
            score_cutoff=config()["shelf"]["place_from"],
        )
        said.append(
            f"{quoted(place, 60)} is not a place on record{f': perhaps {meant[0]}?' if meant else '.'}"
        )
    if bottle.colour is None and len(made := made_in(bottle.path)) > 1:
        said.append(f"Its colour is not known: {bottle.path[0]['name']} is made in {colours_named(made)}.")
    return said


# --- what is at home ------------------------------------------------------------------------------------------------

# Every wine on record, the ones that are gone too. One that was only ordered was never theirs.
_MINE = """
SELECT w.producer, w.cuvee, w.vintage, w.colour, w.appellation_id, w.grapes,
    coalesce(c.here, 0) AS here, coalesce(b.on_order, 0) AS on_order,
    coalesce(b.was_here, true) OR w.wine_id IN (SELECT wine_id FROM fct_tasting_notes) AS had
FROM dim_wines AS w
LEFT JOIN (SELECT wine_id, count(*) AS here FROM mart_cellar_current GROUP BY wine_id) AS c USING (wine_id)
LEFT JOIN (
    SELECT wine_id, count(*) FILTER (status = 'on_order') AS on_order,
        bool_or(status NOT IN ('on_order', 'cancelled', 'arrived_broken')) AS was_here
    FROM fct_cellar_inventory WHERE is_current GROUP BY wine_id
) AS b USING (wine_id)
WHERE w.producer IS NOT NULL
ORDER BY w.vintage DESC NULLS LAST, w.producer, w.cuvee
"""


def _at_home(con: duckdb.DuckDBPyConnection, found: Sequence[Bottle]) -> list[str | None]:
    """For each, whether they have it, had it or are waiting for it, this year or another. That says nothing about whether
    they liked it."""
    mine = rows(con, _MINE)
    makers = known_producers({b.producer for b in found if b.producer}, {w["producer"] for w in mine})
    return [_have(b, [w for w in mine if w["producer"] in makers.get(b.producer or "", ())]) for b in found]


def _have(bottle: Bottle, theirs: Sequence[Mapping[str, Any]]) -> str | None:
    """What is surely the wine is counted. What may be one of another grape is told by its name, and never counted with it."""
    cuvee = set(plain_words(bottle.label.get("cuvee") or ""))
    alike = [
        (w, _is_of_its_grapes(bottle, w))
        for w in theirs
        if (
            w["appellation_id"] == bottle.appellation_id
            or None in (w["appellation_id"], bottle.appellation_id)
        )
        and (w["colour"] == bottle.colour or None in (w["colour"], bottle.colour))
        and same_words(cuvee, set(plain_words(w["cuvee"] or "")))
    ]
    said = (
        _have_it(bottle, [w for w, is_it in alike if is_it]),
        _have_others(bottle, [w for w, is_it in alike if is_it is None]),
    )
    return " ".join(filter(None, said)) or None


def _is_of_its_grapes(bottle: Bottle, wine: Mapping[str, Any]) -> bool | None:
    """A side that states no grape is taken for the one its place leaves for the colour, but that rules out no other."""
    on_label, on_record = bottle.stated_grapes, {*(wine["grapes"] or [])}
    if on_label and on_record:
        return same_grapes(on_label, on_record)
    usual = left_by_the_place(bottle, bottle.colour or wine["colour"])
    return True if (on_label or usual) == (on_record or usual) else None


def _have_it(bottle: Bottle, same: Sequence[Mapping[str, Any]]) -> str | None:
    of_the_year = [w for w in same if w["vintage"] == bottle.vintage or bottle.vintage is None]
    had = [w for w in same if w["had"]]
    return (
        _here_or_to_come(of_the_year, lambda wines: _years(wines) if bottle.vintage is None else "")
        or _here_or_to_come(same, _another_year)
        or (f"You have had it before{_years(had)}." if had else None)
    )


def _have_others(bottle: Bottle, wines: Sequence[Mapping[str, Any]]) -> str | None:
    """The maker's wines of the place that may be of another grape: those of the wanted year, else those of any."""
    of_the_year = [w for w in wines if w["vintage"] == bottle.vintage]
    is_from_here = bottle.appellation_id and all(w["appellation_id"] for w in wines)
    theirs = "by them from here" if is_from_here else "by them"
    for some in (of_the_year, wines):
        here, to_come = (sum(w[column] for w in some) for column in ("here", "on_order"))
        said = [f"You have {_count(here)} {theirs}: {_named(some, bottle, 'here')}."] if here else []
        if to_come:
            kinds = _named(some, bottle, "on_order")
            said.append(f"{_count(to_come)} {theirs} {_is_or_are(to_come)} on order: {kinds}.")
        if said:
            return " ".join(said)
    had = [w for w in wines if w["had"]]
    return f"You have had wine {theirs}: {_named(had, bottle)}." if had else None


def _named(wines: Iterable[Mapping[str, Any]], bottle: Bottle, column: str | None = None) -> str:
    """By their grapes: how many of each where there are several, and the years unless it is the wanted one."""
    kinds: dict[str, list[Mapping[str, Any]]] = {}
    for wine in wines:
        if column is None or wine[column]:
            kinds.setdefault(_grapes_of(wine), []).append(wine)
    said = []
    for grapes, some in kinds.items():
        count = f"{sum(w[column] for w in some)} " if column and len(kinds) > 1 else ""
        years = sorted({str(w["vintage"] or "year not known") for w in some})
        is_wanted = all(w["vintage"] == bottle.vintage for w in some)
        said.append(f"{count}{grapes}{'' if is_wanted else f' ({", ".join(years)})'}")
    return ", ".join(said)


def _grapes_of(wine: Mapping[str, Any]) -> str:
    names = [ontology.name("grape", g) for g in wine["grapes"] or []]
    return ("-".join(names) if len(names) < 4 else f"blend of {len(names)} grapes") or "of unknown grape"


def _here_or_to_come(
    wines: Sequence[Mapping[str, Any]], year: Callable[[Sequence[Mapping[str, Any]]], str]
) -> str | None:
    """What they have of these wines, and what is on order."""
    here, to_come = ([w for w in wines if w[column]] for column in ("here", "on_order"))
    said = []
    if here:
        said.append(f"You have {_count(sum(w['here'] for w in here))} of it{year(here)}.")
    if to_come:
        count = sum(w["on_order"] for w in to_come)
        said.append(f"{_count(count)} of it{year(to_come)} {_is_or_are(count)} on order.")
    return " ".join(said) or None


def _another_year(wines: Iterable[Mapping[str, Any]]) -> str:
    years = _years(wines)
    return f" of another year{years}" if years else " whose year is not known"


def _years(wines: Iterable[Mapping[str, Any]]) -> str:
    years = sorted({str(w["vintage"]) for w in wines if w["vintage"]})
    return f" ({', '.join(years)})" if years else ""


def _count(number: int) -> str:
    return "1 bottle" if number == 1 else f"{number} bottles"


def _is_or_are(number: int) -> str:
    return "is" if number == 1 else "are"


# --- the answer as a whole ------------------------------------------------------------------------------------------


def _said_once(verdicts: Sequence[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """The verdicts without what has to be said of many of them, and that as remarks."""
    counts = {text: sum(text in v["reasons"] for v in verdicts) for text in (_NO_PRICE, _NO_COMPARISON)}
    return (
        [v | {"reasons": [r for r in v["reasons"] if r not in counts]} for v in verdicts],
        [f"{'All' if n == len(verdicts) else n} of those listed: {text}" for text, n in counts.items() if n],
    )


def _what_it_goes_by(judged: Sequence[Judged], held: Yardstick) -> list[str]:
    if not held.is_known:
        return ["What you like is not known yet, so only the price can speak for a wine or against it."]
    said = []
    if not held.now and not held.dishes and held.before.has_likes:
        words = "; ".join(held.before.remarks[: config()["liking"]["quoted_before"]])
        said.append(f"You didn't say now what you like, so this goes by what you said before: {words}.")
    if any(j.points is not None for j in judged):
        said.append("How a wine tastes is taken from its place and grape, unless there are notes on it.")
        left = sum(j.points is None and j.verdict["verdict"] != "PASS" for j in judged)
        if left:
            said.append(
                f"{left} could not be compared with what you like: their place, grape or colour is not known."
            )
    return said


def _left_out_by_a_rule(found: Sequence[Bottle], held: Yardstick) -> list[str]:
    broken = Counter(rule for b in found if not held.let_down(b) and (rule := held.rule_against(b)))
    return [f"{said} That leaves out {count} of these wines." for said, count in broken.items()]


def _the_rest(judged: Sequence[Judged], picked: Sequence[Judged]) -> list[str]:
    rest = [j for j in judged if not any(j is p for p in picked)]
    if not rest:
        return []
    if not picked and all(j.verdict["verdict"] == "PASS" for j in rest):
        return [f"{len(rest)} of these wines are not what you asked for: ask with a limit to see why."]
    return [f"{len(rest)} of the {len(judged)} wines are not listed: ask with a limit to see that many."]


def _look_at(judged: Judged) -> str:
    """With what else is known of it, for whoever stands before the shelf."""
    known = [r for r in judged.verdict["reasons"] if r not in (_NO_PRICE, _NO_COMPARISON)]
    return " ".join(
        [f"{quoted(judged.verdict['label'])}: the colour isn't known, look at the label.", *known]
    )


def _more_to_look_at(count: int) -> list[str]:
    return (
        [f"The colour of {count} more isn't known either: ask with a limit to see them."] if count > 0 else []
    )


def _not_judged(labels: Sequence[Mapping[str, Any]]) -> list[str]:
    """One line for the drinks on the shelf that are not wine."""
    drinks = dict.fromkeys(clean(label["not_wine"], 40) for label in labels if label.get("not_wine"))
    return [f"Not wine, so left out: {', '.join(drinks)}."] if drinks else []
