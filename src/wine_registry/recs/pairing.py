"""Which bottle suits a dish: the traits of the dish against the rules of ontology/food_pairing_rules.yaml, and the wishes for
the wine that came with it. No model is called."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import duckdb

from ..queries import check_limit, rows
from . import (
    AXES,
    POOR,
    clean,
    config,
    fit_of,
    price_today_sql,
    quoted,
    reminders,
    why_no_style,
)
from .advice import advice, as_read, past_it, which_dish
from .cellar import Choice, choose, is_open_too_long, is_over, kinds_said, names_of, said_open, words_in_names
from .dear import leave_out_the_dearest
from .dish import Dish, Reading, nothing
from .dish import read as read_dish
from .likely import Likely, by_colour_and_place
from .liking import Fit, Liking, Places, Wine
from .liking import read as read_liking
from .reference import may_be_sweet
from .rules import Score, for_all, score_of, tells_nothing
from .serving import fahrenheit, lead_time, serving_text, stored_at
from .theirs import NOTHING_SAID, Theirs
from .wishes import Limits, Taste, both, checked, split_price, to_ask_first

# --- the cellar -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Question:
    """What was asked: what there is to eat, and what the wine should be."""

    reading: Reading
    limits: Limits
    given: Limits  # beside the words
    tastes: tuple[Taste, ...]
    liking: Liking  # what they named, which decides between two that suit about equally
    remarks: tuple[str, ...]
    is_a_mood: bool = False  # they named a place, a grape or a maker that they feel like

    @property
    def has_a_wish(self) -> bool:
        return bool(self.tastes or self.is_a_mood or self.limits != Limits())


@dataclass(frozen=True)
class Judged:
    """The bottles that were asked for, one for each wine, the best first, or what to `ask` before any is named."""

    question: Question
    choice: Choice
    ask: str | None = None
    ranked: Sequence[dict[str, Any]] = ()
    not_judged: Sequence[dict[str, Any]] = ()

    @property
    def sound(self) -> list[dict[str, Any]]:
        return [b for b in self.ranked if not b["_is_over"]]

    @property
    def over(self) -> list[dict[str, Any]]:
        """One that suits, but might be over already."""
        return [b for b in self.ranked if b["_is_over"] and b["fit"] != POOR]


def read_question(
    dishes: Sequence[str],
    given: Limits,
    names: Collection[str],
    places: Places,
    *,
    feel_like: str | None = None,
    likes: str | None = None,
    liked_less: str | None = None,
) -> Question:
    """The words of the question, with one entry for each dish. A trait that was `given` besides them wins over the same one in
    the words. What they `feel_like` is all about the wine, so there "crisp" needs nothing around it."""
    rest, price, remarks = split_price(", ".join(dishes))
    reading = read_dish(rest, names)
    if len(dishes) > 1:
        reading = replace(reading, dishes=tuple(d for text in dishes for d in _one_by_one(text, names)))
    if any(tells_nothing(dish) for dish in reading.dishes):
        reading = replace(reading, dishes=())
    mood, asks = read_liking(places, feel_like)
    said = both(reading.wishes.limits, mood.limits)
    limits = both(given, replace(said, max_price_usd=said.max_price_usd if price is None else price))
    liking, _ = read_liking(places, ", ".join(filter(None, (feel_like, likes))), liked_less, limits.colour)
    if mood.tastes:  # they count among the wishes, and once is enough
        wishes = replace(liking.likes.wishes, tastes=())
        liking = replace(liking, likes=replace(liking.likes, wishes=wishes))
    left_open = [r for r in asks if not r.endswith("?")]
    tastes = (*reading.wishes.tastes, *mood.tastes)
    return Question(reading, limits, given, tastes, liking, (*remarks, *left_open), bool(mood.likes.named))


def _one_by_one(text: str, names: Collection[str]) -> list[Dish]:
    """The dish by the name that they gave it, or the dishes, when it is more than one after all."""
    dishes = read_dish(text, names).dishes
    return [replace(dishes[0], name=clean(text, 40))] if len(dishes) == 1 else list(dishes)


def judge(
    con: duckdb.DuckDBPyConnection,
    question: Question,
    places: Places,
    theirs: Theirs | None = None,
    *,
    not_the_dearest: bool = False,
) -> Judged:
    """Every bottle that is what was asked for, held against the dishes, or without any against the wishes."""
    reading = question.reading
    first = to_ask_first((*reading.wishes.unclear, *question.liking.unclear), question.given)
    unknown = [" ".join(run) for run in reading.unknown]
    choice = choose(
        con,
        question.limits,
        [run for i, run in enumerate(unknown) if i not in reading.refused],
        [*(run for i, run in enumerate(unknown) if i in reading.refused), *reading.wishes.refused_names],
        reading.wishes.names,
    )
    if not_the_dearest:
        leave_out_the_dearest(con, choice, places)
    if choice.unknown and not reading.has_a_main:
        reading = replace(reading, dishes=())
        question = replace(question, reading=reading)
    if first:
        return Judged(question, choice, " ".join([*as_read(reading), *choice.limits, *first]))
    no_food = [] if reading.dishes else [w for w in reading.understood]
    if not reading.dishes and (no_food or not _is_about_wine_alone(question, choice)):
        return Judged(question, choice, which_dish(reading, no_food, choice.unknown))
    judged, unjudged = _bottles(con, choice, question, places, theirs)
    return Judged(question, choice, None, _one_per_wine(judged), unjudged)


def pair(
    con: duckdb.DuckDBPyConnection,
    description: str,
    *,
    asked: Limits | None = None,
    likes: str | None = None,
    liked_less: str | None = None,
    in_cellar_only: bool = True,
    limit: int = 3,
) -> dict[str, Any]:
    """The bottles of the cellar that suit a dish best, with the reasons, the place and how to serve them.

    What the words ask of the wine is kept to ("no red", "something sparkling", "under $30", "not too heavy", "a Chablis"),
    and `limits` says so; `asked` gives the same as options and wins over the words. Two dishes at once get a wine that does
    for both. With wishes and no dish, the bottles come in the order of what to drink first. What the person says they like
    (`likes`, `liked_less`, in their words) decides between bottles that suit the dish about equally.
    A bottle that might be over already never competes with the others: `past_their_window` has it. `reminders` asks for a
    photo of a bottle without a known vintage. Raises ValueError for a colour or a sweetness that dim_wines doesn't have.
    """
    check_limit(limit)
    places = Places(con)
    question = read_question(
        [description],
        checked(asked or Limits()),
        words_in_names(con),
        places,
        likes=likes,
        liked_less=liked_less,
    )
    found = judge(con, question, places)
    question, choice, reading = found.question, found.choice, found.question.reading
    unclear = (*reading.wishes.unclear, *question.liking.unclear)
    answer: dict[str, Any] = {
        "dish": {
            "description": clean(description, 500),
            "for_both": [d.name for d in reading.dishes if d.name],
            "understood": list(reading.understood),
            "left_out": list(reading.left_out),
            "ignored": [clean(w, 40) for w in choice.unknown],
        },
        "limits": choice.limits,
        "pairings": [],
        "past_their_window": [],
        "not_judged": [],
        "remarks": [
            *question.remarks,
            *choice.remarks,
            *(u.question for u in unclear if not u.is_a_must),
        ],
        "reminders": [],
        "advice": "",
    } | ({} if in_cellar_only else {"to_buy": []})
    if found.ask:
        return answer | {"advice": found.ask}

    sound, over, unjudged = found.sound, found.over[:limit], found.not_judged
    answer["pairings"] = _shown(sound[:limit])
    answer["past_their_window"] = _shown(over)
    answer["not_judged"] = unjudged[:limit]
    answer["remarks"] += past_it(over)
    answer["reminders"] = reminders.for_picks(con, [*sound[:limit], *over, *unjudged[:limit]])
    is_in_vain = choice.limits and all(b["fit"] == POOR for b in sound)
    anyway = _without_the_wishes(con, question, places, sound) if is_in_vain else []
    answer["advice"] = " ".join([*advice(sound, over, unjudged, reading, choice), *anyway])
    if not in_cellar_only:
        answer["to_buy"] = _to_buy(con, question, limit)
        answer["remarks"] += _not_kept_to_in_a_shop(question.limits)
    return answer


def _without_the_wishes(
    con: duckdb.DuckDBPyConnection, question: Question, places: Places, named: Sequence[Mapping[str, Any]]
) -> list[str]:
    """The best bottle there is, when none is what was asked for."""
    plain = replace(question, limits=Limits(), tastes=(), liking=Liking())
    judged, _ = _bottles(con, choose(con, Limits()), plain, places)
    best = next((b for b in _one_per_wine(judged) if not b["_is_over"] and b["fit"] != POOR), None)
    if best is None or best["wine_id"] in (b["wine_id"] for b in named[:1]):
        return []
    return [f"Without that wish: {quoted(best['display_name'])}{f', {best["fit"]}' if best['fit'] else ''}."]


def _is_about_wine_alone(question: Question, choice: Choice) -> bool:
    """Whether a question without a dish asks for a bottle all the same: with a wish, or with no word that isn't known."""
    wishes = question.reading.wishes or question.has_a_wish or choice.limits
    return bool(wishes) or bool(question.reading.words and not choice.unknown)


def _shown(ranked: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{"rank": i, **{k: v for k, v in b.items() if k[0] != "_"}} for i, b in enumerate(ranked, 1)]


def _bottles(
    con: duckdb.DuckDBPyConnection,
    choice: Choice,
    question: Question,
    places: Places,
    theirs: Theirs | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The bottles that could be judged, and the others with the reason."""
    likely = by_colour_and_place(con, choice.bottles)
    judged, not_judged = [], list(choice.not_known)
    for bottle in choice.bottles:
        one = _judged(bottle, likely.get(bottle["wine_id"]), question, places)
        if one is None:
            not_judged.append((bottle, f"Too little is known about its structure: {_missing(bottle)}."))
            continue
        if theirs:
            said = theirs.of(bottle, one["_wine"])
            near = 0.0 if one["_fit"] else _by_liking(said.fit)  # what they like by this question goes first
            one |= {"_said": said, "_order": one["_order"] + said.moves + near}
        judged.append(one)
    place = ("bottle_id", "wine_id", "storage_unit", "rack_slot")
    return judged, [
        {"display_name": clean(b["display_name"]), **{k: b[k] for k in place}, "reason": why}
        for b, why in not_judged
    ]


def _judged(
    bottle: dict[str, Any], guess: Likely | None, question: Question, places: Places
) -> dict[str, Any] | None:
    """The bottle by the dishes, or without any by the wishes. None when its structure isn't known."""
    dishes, tastes, liking = question.reading.dishes, question.tastes, question.liking
    facts = bottle | guess.axes if guess else bottle
    score = for_all(facts, dishes, tastes) if dishes else _to_drink_first(facts, tastes)
    if not score:
        return None
    wine = _as_wine(facts, places)
    fit = liking.fit(wine) if liking else None
    described = _described(bottle, _with_what_they_like(score, fit), guess, has_dish=bool(dishes))
    order = described["_points"] + _by_liking(fit) - _by_age(bottle)
    if tastes and not dishes:  # with a dish the points have it already
        order += _bonus(bottle)
    each = [s.points if (s := score_of(facts, d, tastes)) else 0.0 for d in dishes]
    return described | {"_each": each, "_order": order, "_wine": wine, "_fit": fit, "_said": NOTHING_SAID}


def _as_wine(bottle: Mapping[str, Any], places: Places) -> Wine:
    return Wine(
        bottle["producer"],
        bottle["vintage"],
        places.above(bottle["appellation_id"]),
        bottle["grapes"] or [],  # the stated ones only: a reason may say "A Merlot, which you named."
        bottle["colour"],
        bottle["is_sparkling"],
        {a: bottle[a] for a in AXES},
    )


def _with_what_they_like(score: Score, fit: Fit | None) -> Score:
    if fit is None:
        return score
    is_near = fit.points >= config()["pairing"]["good_from"]
    return Score(
        score.points,
        [*score.reasons, *(fit.reasons if is_near else [])],
        [*score.cautions, *fit.cautions[:1]],
    )


def _by_liking(fit: Fit | None) -> float:
    """What puts one of two that suit about equally first, and is no part of how well it suits."""
    return float(config()["pairing"]["liking_points"] * (fit.points - 50) / 50) if fit else 0.0


def _by_age(bottle: Mapping[str, Any]) -> float:
    """The same for one that can wait, or that nobody knows the age of."""
    limits = config()["pairing"]
    waits = bottle["drink_status"] == "EARLY_WINDOW"
    return float(limits["early_points"] * waits + limits["undated_points"] * bool(bottle["is_undated"]))


def _to_drink_first(wine: Mapping[str, Any], tastes: Sequence[Taste]) -> Score:
    """Without a dish: by the taste that was asked for, then in the order of the queue."""
    score = score_of(wine, nothing(), tastes) if tastes else None
    reasons = [wine["queue_reason"]] if wine["queue_reason"] and wine["status"] != "opened" else []
    if score is None:
        return Score(50.0, reasons, [])
    return replace(score, reasons=[*score.reasons, *reasons])


def _missing(bottle: Mapping[str, Any]) -> str:
    """What a bottle's structure would have come from. `needs_review` can be true for a vintage or a curve as well."""
    if bottle["appellation_id"] is None:
        colour = "" if bottle["colour"] else ", nor is its colour known"
        return f"its appellation is not resolved{colour}"
    if not bottle["grapes"] and bottle["colour"]:
        return "its grape is not known"
    return why_no_style(bottle["colour"], bottle["is_sparkling"])


def _described(
    bottle: Mapping[str, Any],
    score: Score,
    likely: Likely | None,
    *,
    has_dish: bool,
) -> dict[str, Any]:
    is_open, over = bottle["status"] == "opened", is_over(bottle)
    points = min(max(score.points + _bonus(bottle), 0.0), 100.0) if has_dish else score.points
    low, high = bottle["serve_temp_min_c"], bottle["serve_temp_max_c"]
    decant = 0 if is_open else None if over else bottle["decant_minutes"]
    not_known = _not_known(bottle, likely, has_dish=has_dish)
    return {
        "wine_id": bottle["wine_id"],
        "display_name": clean(bottle["display_name"]),
        "fit": fit_of(points) if has_dish else None,
        "reasons": [*score.reasons, *not_known],
        "cautions": score.cautions,
        "warnings": _warnings(bottle),
        "drink_status": bottle["drink_status"],
        "bottle_id": bottle["bottle_id"],
        "status": bottle["status"],
        "storage_unit": bottle["storage_unit"],
        "rack_slot": bottle["rack_slot"],
        "serve": serving_text(bottle),
        "serve_temp_c": None if low is None or high is None else [low, high],
        "serve_temp_f": None if low is None or high is None else [round(fahrenheit(t)) for t in (low, high)],
        "glass": bottle["glass"],
        "decant_minutes": decant,
        "lead_time": lead_time(stored_at(bottle), low, high, decant),
        "structure_basis": bottle["structure_basis"],
        **({"facts_from_the_web": said} if (said := bottle["facts_from_the_web"]) else {}),
        "_points": points,
        "_why": score.reasons,
        "_not_known": not_known,
        "_bottle": bottle,
        "_queue": bottle["queue_position"],
        "_is_a_risk": bool(bottle["serving_warning"]),
        "_is_over": over,
    }


def _bonus(bottle: Mapping[str, Any]) -> float:
    """For a bottle that should be drunk soon or finished. None for one that may be spoilt."""
    if is_open_too_long(bottle):
        return 0.0
    limits = config()["pairing"]
    points = 0.0 if bottle["serving_warning"] else limits["status_points"].get(bottle["drink_status"], 0)
    return float(points + (limits["open_bottle_points"] if bottle["status"] == "opened" else 0))


def _not_known(bottle: Mapping[str, Any], likely: Likely | None, *, has_dish: bool) -> list[str]:
    """What is not on record about it and what is made of that, in one go. A photo is asked for only of a wine
    whose year may be found on it."""
    said, age = [], "whether it is ready to drink is not counted"
    if likely:
        why = _missing(bottle)
        said.append(f"{why[0].upper()}{why[1:]}, so it is judged by {likely.said}.")
    if has_dish and not bottle["sweetness"] and may_be_sweet(names_of(bottle)):
        said.append(
            "Such wines are made dry and sweet; which this is, is not on record, so it is taken for dry."
        )
    if has_dish and bottle["drink_status"] is None and bottle["status"] != "opened":
        if bottle["is_undated"]:
            said.append(f"Its vintage is missing, so {age}.")
        elif bottle["queue_reason"] and not bottle["serving_warning"]:  # else the queue has another reason
            said.append(f"{bottle['queue_reason']} So {age}.")
    return [" ".join(said)] if said else []


def _warnings(bottle: Mapping[str, Any]) -> list[str]:
    status, warnings = bottle["drink_status"], []
    if status == "HOLD":
        source = "by the estimate " if bottle["drink_from_is_estimate"] else ""
        ready = f" before {bottle['drink_from']}" if bottle["drink_from"] else " yet"
        warnings.append(f"Better kept: {source}it is not ready{ready}.")
    elif status == "DRINK_SOON":
        warnings.append("Drink it soon.")
    if bottle["serving_warning"]:  # in the words of the queue, which ask for a second bottle
        warnings.append(f"{bottle['queue_reason']} {bottle['serving_warning']}")
    if bottle["status"] == "opened":
        warnings.append(said_open(bottle))
    elif is_over(bottle):
        warnings.append(reminders.NO_DECANTING)
    return warnings


def _one_per_wine(judged: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The best bottle of each wine, best wine first, with how many bottles of it there are. One that may be over stands for
    its wine only when no other is left."""
    wines: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for bottle in sorted(judged, key=lambda b: (b["_is_over"], -b["_order"], b["_queue"], b["bottle_id"])):
        wines.setdefault(bottle["wine_id"], bottle)
        counts[bottle["wine_id"]] = counts.get(bottle["wine_id"], 0) + 1
    return [b | {"bottles": counts[w]} for w, b in wines.items()]


# --- the shop -------------------------------------------------------------------------------------------------------


def _not_kept_to_in_a_shop(limits: Limits) -> list[str]:
    asked = kinds_said(
        replace(Limits(), **{t: getattr(limits, t) for t in ("sparkling", "sweetness", "not_sweetness")})
    )
    if limits.only or limits.leave_out:
        asked.append("The names of wines.")
    return [f"The grapes to buy are not kept to this: {' '.join(asked)}"] if asked else []


def _to_buy(
    con: duckdb.DuckDBPyConnection,
    question: Question,
    limit: int,
) -> list[dict[str, Any]]:
    """Grapes to look for in a shop: the average structure of each in the reference wines, judged like a bottle."""
    if not question.reading.dishes:
        return []
    limits = config()["pairing"]
    axes = ", ".join(f"avg({a}) AS {a}" for a in AXES)
    styles = rows(
        con,
        f"SELECT grape_id, colour, mode(variety ORDER BY variety) AS variety, {axes}, avg(abv) AS abv, count(*) AS wines,"
        " list_sort(list(DISTINCT corpus) FILTER (WHERE price_usd IS NOT NULL)) AS priced_by,"
        f" median({price_today_sql()}) AS price FROM dim_reference_wines"
        " WHERE grape_id IS NOT NULL AND acidity IS NOT NULL AND ($colour::VARCHAR IS NULL OR colour = $colour)"
        " AND NOT list_contains($not_colours::VARCHAR[], coalesce(colour, ''))"
        " GROUP BY grape_id, colour HAVING count(*) >= $least AND ($most::DOUBLE IS NULL OR price <= $most)"
        " ORDER BY grape_id, colour",
        {
            "colour": question.limits.colour,
            "not_colours": list(question.limits.not_colours),
            "least": limits["min_wines_to_buy"],
            "most": question.limits.max_price_usd,
        },
    )
    judged = [
        (score, style)
        for style in styles
        if (score := for_all(style, question.reading.dishes, question.tastes))
    ]
    suited = sorted((j for j in judged if j[0].points >= limits["poor_below"]), key=lambda j: -j[0].points)
    return [
        {
            "grape_id": style["grape_id"],
            "grape": clean(style["variety"] or style["grape_id"]),
            "colour": style["colour"],
            "fit": fit_of(score.points),
            "reasons": score.reasons,
            "cautions": score.cautions,
            "reference_wines": style["wines"],
            "median_price_usd": None if style["price"] is None else round(style["price"]),
            "price_note": _price_note(style["priced_by"]),
        }
        for score, style in suited[:limit]
    ]


def _price_note(corpora: Sequence[str] | None) -> str | None:
    if not corpora:
        return None
    ages = "; ".join(config()["prices"][c]["age"] for c in corpora)
    return f"Median, brought to today's price level: an estimate from old prices ({ages})."
