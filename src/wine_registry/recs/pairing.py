"""Which bottle suits a dish: the words of the dish against ontology/food_pairing_rules.yaml. No model is called."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from typing import Any

import duckdb

from .. import contracts, settings
from ..queries import rows
from . import AXES, clean, config, price_today_sql, reminders, why_no_style
from .colour import colour_name, colours_wished
from .likely import Likely, by_colour_and_place
from .serving import fahrenheit, lead_time, serving_text, stored_at

CATEGORIES = ("protein", "cooking_method", "sauce_base")
_BREAK = ","  # stands for any punctuation that ends a phrase
_WORD = re.compile(r"[a-z0-9]+|,")


# --- reading the dish -----------------------------------------------------------------------------------------------


type _Phrase = tuple[str, Mapping[str, Any]]  # the words as written, and their entry in the lexicon


@dataclass(frozen=True)
class _Lexicon:
    phrases: Mapping[tuple[str, ...], Mapping[str, Any]]
    ignored: frozenset[tuple[str, ...]]
    before: Mapping[tuple[str, ...], frozenset[str]]  # a negation, to the words that carry it on
    after: frozenset[tuple[str, ...]]
    forms: Mapping[str, str]  # a word as people write it, in the plural too, to the word of the lexicon
    longest: int


@dataclass
class _Dish:
    attributes: dict[str, float | None]
    categories: dict[str, str | None]
    sources: dict[str, str] = field(default_factory=dict)  # trait to the words that brought it


def _words(text: str) -> tuple[str, ...]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    plain = re.sub(r"['’`]", "", plain).replace("&", " and ")
    return tuple(_WORD.findall(re.sub(r"[,.;:!?()/\n]+", " , ", plain)))


@cache
def _lexicon() -> _Lexicon:
    rules = settings.ontology("food_pairing_rules")
    phrases: dict[tuple[str, ...], Mapping[str, Any]] = {}
    for group in rules["lexicon"].values():
        for name, entry in group.items():
            for spelling in (name, *entry.get("also", [])):
                key = _words(spelling)
                if key in phrases:
                    raise ValueError(f"food_pairing_rules.yaml: {spelling!r} is there twice")
                phrases[key] = entry
    ignored = frozenset(_words(p) for p in rules["ignored"])
    before = {_words(p): frozenset(joining) for p, joining in rules["negations"]["before"].items()}
    after = frozenset(_words(p) for p in rules["negations"]["after"])
    every = [*phrases, *ignored, *before, *after]
    known = {w for p in every for w in p}
    forms: dict[str, str] = {}
    for word in known:
        plurals = [word + "s", word + "es"] + ([word[:-1] + "ies"] if word.endswith("y") else [])
        forms |= {p: word for p in plurals if p not in known}
    return _Lexicon(phrases, ignored, before, after, forms, longest=max(map(len, every)))


def parse_dish(description: str) -> dict[str, Any]:
    """The traits of a dish described in words.

    Each trait is the strongest contribution among the phrases found. `status` is understood, partly (some words
    were not known: `ignored`) or unknown, in which case there is a `question` and no traits.
    """
    parsed, _ = _read(description)
    return parsed


def _read(description: str) -> tuple[dict[str, Any], _Dish]:
    found, left_out, unknown = _phrases(description)
    dish = _combine(found, left_out)
    status = "unknown" if not found else "partly" if unknown else "understood"
    parsed: dict[str, Any] = {
        "description": clean(description, 500),
        "status": status,
        "attributes": dish.attributes if found else None,
        **dish.categories,
        "understood": [w for w, _ in found],
        "left_out": [w for w, _ in left_out],
        "ignored": [clean(w, 40) for w in unknown],
        "question": None,
    }
    if not found:
        about = f" ({', '.join(parsed['ignored'])})" if unknown else ""
        parsed["question"] = (
            f"I don't know this dish{about}. What is the main ingredient, how is it cooked, and is there a sauce or heat?"
        )
    return parsed, dish


def _phrases(description: str) -> tuple[list[_Phrase], list[_Phrase], list[str]]:
    """What the dish has, what it is said to be without, and the words that are not known."""
    lexicon = _lexicon()
    written = _words(description)
    words = [lexicon.forms.get(w, w) for w in written]
    found: list[_Phrase] = []
    left_out: list[_Phrase] = []
    unknown: list[str] = []
    negation: tuple[str, ...] | None = None  # the one that still waits for the phrase it leaves out
    for start, end in _split(words, lexicon):
        phrase = tuple(words[start:end])
        if phrase in lexicon.phrases:
            unwanted = negation or tuple(words[end : end + 1]) in lexicon.after
            (left_out if unwanted else found).append((" ".join(written[start:end]), lexicon.phrases[phrase]))
            # "without cream or chilli": the negation reaches the second only through a joining word.
            if negation and not lexicon.before[negation].intersection(words[end : end + 1]):
                negation = None
        elif phrase in lexicon.before:
            negation = phrase
        elif phrase == (_BREAK,):
            negation = None
        elif phrase not in lexicon.ignored and phrase not in lexicon.after and not phrase[0].isdigit():
            unknown.append(written[start])
    return found, left_out, unknown


def _split(words: Sequence[str], lexicon: _Lexicon) -> Iterator[tuple[int, int]]:
    """Where each phrase starts and ends: the longest known one at every point, or a single word."""
    start = 0
    while start < len(words):
        ends = range(min(start + lexicon.longest, len(words)), start, -1)
        end = next((e for e in ends if _known(tuple(words[start:e]), lexicon)), start + 1)
        yield start, end
        start = end


def _known(phrase: tuple[str, ...], lexicon: _Lexicon) -> bool:
    return any(phrase in g for g in (lexicon.phrases, lexicon.ignored, lexicon.before, lexicon.after))


def _combine(found: list[_Phrase], left_out: list[_Phrase]) -> _Dish:
    names = settings.ontology("food_pairing_rules")["attributes"]
    dish = _Dish({n: 0.0 for n in names} | {"weight": None}, dict.fromkeys(CATEGORIES))
    _add_attributes(dish, found)
    _add_categories(dish, found, unwanted={e.get("sauce_base") for _, e in left_out})
    caps = [e["at_most"] for _, e in found if "at_most" in e]
    caps += [e["without"] for _, e in left_out if "without" in e]
    for name, limit in (item for cap in caps for item in cap.items()):
        dish.attributes[name] = min(dish.attributes[name] or 0.0, float(limit))
    return dish


def _add_attributes(dish: _Dish, found: list[_Phrase]) -> None:
    """Each attribute from the phrase that has most of it."""
    # Ingredients before words such as "spicy", so that of two equal contributions the reasons name the ingredient.
    for shown, entry in sorted(found, key=lambda f: "noun" in f[1]):
        for name in dish.attributes.keys() & entry.keys():
            if entry[name] > (dish.attributes[name] or 0.0):
                dish.attributes[name] = float(entry[name])
                dish.sources[name] = entry.get("noun", shown)


def _add_categories(dish: _Dish, found: list[_Phrase], unwanted: set[str | None]) -> None:
    """Each category from the first phrase that has one."""
    # The heaviest ingredient is what the dish is about: steak with anchovy butter is a steak.
    by_weight = sorted(found, key=lambda f: -f[1].get("weight", 0))
    for category, phrases in (("protein", by_weight), ("cooking_method", found), ("sauce_base", found)):
        barred = unwanted if category == "sauce_base" else set()
        first = next((p for p in phrases if p[1].get(category) and p[1][category] not in barred), None)
        if first:
            shown, entry = first
            dish.categories[category] = entry[category]
            dish.sources[category] = entry.get("noun", shown)


# --- scoring --------------------------------------------------------------------------------------------------------


@dataclass
class _Score:
    points: float  # 0 to 100, before the bottle's own adjustments
    reasons: list[str]
    cautions: list[str]


def _strength(when: Mapping[str, Any], dish: _Dish) -> tuple[float, str]:
    """How much a rule applies, 0 to 1, and the word of the dish that makes it apply."""
    best, source = 0.0, ""
    for trait, wanted in when.items():
        if trait in CATEGORIES:
            strength = 1.0 if dish.categories[trait] in wanted else 0.0
        else:
            value = dish.attributes[trait]
            start, full = wanted
            strength = 0.0 if value is None else min(max((value - start) / (full - start), 0.0), 1.0)
        if strength > best:
            best, source = strength, dish.sources.get(trait, "dish")
    return best, source


def _match(rule: Mapping[str, Any], wine: Mapping[str, Any], dish: _Dish) -> float | None:
    """From +1, what the rule hopes for, to -1; None when the wine's value is not known."""
    value = wine[rule["wine"]]
    if value is None:
        return None
    if "one_of" in rule:
        return 1.0 if value in rule["one_of"] else -1.0
    if "than" in rule:
        value -= dish.attributes[rule["than"]] or 0.0
    elif "near" in rule:
        near = rule["near"]
        value = abs(value - ((dish.attributes[near] or 0.0) if isinstance(near, str) else near))
    share = (value - rule["best"]) / (rule["worst"] - rule["best"])
    return 1 - 2 * min(max(share, 0.0), 1.0)


def _score(
    wine: Mapping[str, Any], dish: _Dish, limits: Mapping[str, Any], *, is_likely: bool = False
) -> _Score | None:
    """The weighted mean of the rules' matches; None when too little is known about the wine. The reasons give no numbers
    when the structure is only what is likely."""
    rules = settings.ontology("food_pairing_rules")
    scale = rules["sweetness_scale"]
    wine = {**wine, "sweetness": scale[wine.get("sweetness") or "dry"]}
    total = weight = missing = 0.0
    effects: list[tuple[float, float, str, str]] = []
    for rule in rules["rules"]:
        strength, source = _strength(rule["when"], dish)
        if not strength:
            continue
        match, share = _match(rule, wine, dish), rule["weight"] * strength
        if match is None:
            missing += share
            continue
        if rule.get("bonus") and match <= 0:
            continue
        total, weight = total + share * match, weight + share
        text = rule["for"] if match > 0 else rule["against"]
        measured = {} if is_likely else wine
        effects.append((share * match, match, rule["wine"], _sentence(text, source, rule["wine"], measured)))
    if weight == 0 or weight < limits["min_known"] * (weight + missing):
        return None
    return _Score(
        50 + 50 * total / (weight + limits["prior_weight"]),
        _strongest(effects, limits["reason_from"], sign=1)[:3],
        _strongest(effects, limits["reason_from"], sign=-1)[:2],
    )


def _sentence(text: str, source: str, column: str, wine: Mapping[str, Any]) -> str:
    text = text.replace("{source}", source)
    if column in AXES and column in wine:
        text += f" ({column.replace('_', ' ')} {wine[column]:.1f} of 5)"
    return text[0].upper() + text[1:]


def _strongest(effects: list[tuple[float, float, str, str]], least: float, sign: int) -> list[str]:
    """The sentences that weighed most, one per property of the wine."""
    kept: dict[str, str] = {}
    for effect, match, column, text in sorted(effects, key=lambda e: -sign * e[0]):
        if effect * sign > 0 and abs(match) >= least:
            kept.setdefault(column, text)
    return list(kept.values())


# --- the cellar -----------------------------------------------------------------------------------------------------


def pair(
    con: duckdb.DuckDBPyConnection,
    description: str,
    *,
    colour: str | None = None,
    in_cellar_only: bool = True,
    limit: int = 3,
) -> dict[str, Any]:
    """The bottles of the cellar that suit a dish best, with the reasons, the place and how to serve them.

    A bottle whose window has ended never competes with the others: `past_their_window` offers it beside them, to open
    first and with a second bottle ready. `reminders` asks for a photo of a bottle picked without a known vintage.
    With a `colour`, only wines known to be of it. One in the description is not applied, since wine is also cooked
    with, but `remarks` then names the option. Raises ValueError for a colour that dim_wines doesn't have.
    """
    if colour is not None and colour not in contracts.enum("dim_wines", "colour"):
        raise ValueError(f"colour is one of {', '.join(contracts.enum('dim_wines', 'colour'))}")
    parsed, dish = _read(description)
    answer: dict[str, Any] = {"dish": parsed, "pairings": [], "not_scored": [], "advice": parsed["question"]}
    answer |= {
        "past_their_window": [],
        "remarks": [] if colour else _colour_wished(description),
        "reminders": [],
    }
    if parsed["status"] == "unknown":
        return answer if in_cellar_only else answer | {"to_buy": []}

    limits = config()["pairing"]
    scored, answer["not_scored"] = _bottles(con, dish, limits, colour)
    ranked = _one_per_wine(scored)
    sound = [b for b in ranked if not b["_is_over"]]
    over = [b for b in ranked if b["_is_over"] and b["fit"] != "poor"][:limit]
    answer["pairings"] = _shown(sound[:limit])
    answer["past_their_window"] = _shown(over)
    answer["reminders"] = reminders.for_picks(con, [*sound[:limit], *over])
    answer["advice"] = " ".join(
        [_advice(sound, [*ranked, *answer["not_scored"]], colour), *_curiosity(over, sound)]
    )
    if parsed["ignored"]:
        answer["advice"] += f" Not understood and left out: {', '.join(parsed['ignored'])}."
    if not in_cellar_only:
        answer["to_buy"] = _to_buy(con, dish, limits, limit, colour)
    return answer


def _shown(ranked: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{"rank": i, **{k: v for k, v in b.items() if k[0] != "_"}} for i, b in enumerate(ranked, 1)]


def _colour_wished(description: str) -> list[str]:
    colours = colours_wished(description)
    if not colours:
        return []
    options = " or ".join(f"colour={c!r}" for c in colours)
    return [f"A colour of wine in the text of a dish is not applied. For only that colour, give {options}."]


def _bottles(
    con: duckdb.DuckDBPyConnection, dish: _Dish, limits: Mapping[str, Any], colour: str | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cellar = rows(
        con,
        # dim_wines leaves out a wine whose appellation is not resolved; the queue has every bottle. The cellar's own
        # columns come last, so that they win over one of the same name.
        "SELECT w.sweetness, w.abv, w.structure_basis, w.appellation_id, q.*, q.reason AS queue_reason, c.*,"
        f" c.wine_id IN ({reminders.UNDATED_WINES}) AS is_undated FROM mart_cellar_current AS c"
        " LEFT JOIN dim_wines AS w USING (wine_id) LEFT JOIN mart_drink_now AS q USING (bottle_id) ORDER BY c.bottle_id",
    )
    likely = by_colour_and_place(con, cellar)
    scored, not_scored = [], []
    for bottle in cellar:
        if colour and bottle["colour"] not in (colour, None):
            continue
        guess = likely.get(bottle["wine_id"])
        score = _score(bottle | guess.axes if guess else bottle, dish, limits, is_likely=guess is not None)
        if colour and bottle["colour"] is None:
            why = "Its colour is not known."
        elif score:
            scored.append(_described(bottle, score, limits, guess))
            continue
        else:
            why = f"Too little is known about its structure: {_missing(bottle)}."
        place = {k: bottle[k] for k in ("bottle_id", "wine_id", "storage_unit", "rack_slot")}
        not_scored.append({"display_name": clean(bottle["display_name"]), **place, "reason": why})
    return scored, not_scored


def _missing(bottle: Mapping[str, Any]) -> str:
    """What a bottle's structure would have come from. `needs_review` can be true for a vintage or a curve as well."""
    if bottle["appellation_id"] is None:
        colour = "" if bottle["colour"] else ", nor is its colour known"
        return f"its appellation is not resolved{colour}"
    if not bottle["grapes"] and bottle["colour"]:
        return "its grape is not known"
    return why_no_style(bottle["colour"], bottle["is_sparkling"])


def _described(
    bottle: Mapping[str, Any], score: _Score, limits: Mapping[str, Any], likely: Likely | None
) -> dict[str, Any]:
    status, is_open = bottle["drink_status"], bottle["status"] == "opened"
    is_over = reminders.is_over(bottle)
    points = score.points + limits["status_points"].get(status, 0)
    points += limits["open_bottle_points"] if is_open else 0
    reasons = [*score.reasons, *_not_known(bottle, likely)]
    points = min(max(points, 0.0), 100.0)
    low, high = bottle["serve_temp_min_c"], bottle["serve_temp_max_c"]
    decant = 0 if is_open else None if is_over else bottle["decant_minutes"]
    return {
        "wine_id": bottle["wine_id"],
        "display_name": clean(bottle["display_name"]),
        "score": round(points),
        "fit": _fit(points, limits),
        "reasons": reasons,
        "cautions": score.cautions,
        "warnings": _warnings(bottle),
        "drink_status": status,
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
        "_points": points,
        "_is_a_risk": bool(bottle["serving_warning"]),
        "_is_over": is_over,
    }


def _not_known(bottle: Mapping[str, Any], likely: Likely | None) -> list[str]:
    """What is not on record about it and how the score deals with that, in one go. A photo is asked for only of a wine
    whose year may be found on it."""
    said, age = [], "whether it is ready to drink"
    if likely:
        why = _missing(bottle)
        said.append(f"{why[0].upper()}{why[1:]}, so it is judged by {likely.said}.")
    if bottle["drink_status"] is None and bottle["status"] != "opened":
        if bottle["is_undated"]:
            said.append(f"Its vintage is missing, so the score leaves out {age}.")
        elif bottle["queue_reason"] and not bottle["serving_warning"]:  # else the queue has another reason
            said.append(f"{bottle['queue_reason']} So the score leaves out {age}.")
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
    if reminders.is_over(bottle):
        warnings.append(reminders.NO_DECANTING)
    if bottle["status"] == "opened":
        warnings.append("Already open: taste it first.")
    return warnings


def _fit(points: float, limits: Mapping[str, Any]) -> str:
    return "poor" if points < limits["poor_below"] else "good" if points >= limits["good_from"] else "fair"


def _one_per_wine(scored: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The best bottle of each wine, best wine first, with how many bottles of it there are."""
    wines: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for bottle in sorted(scored, key=lambda b: (-b["_points"], b["display_name"], b["bottle_id"])):
        wines.setdefault(bottle["wine_id"], bottle)
        counts[bottle["wine_id"]] = counts.get(bottle["wine_id"], 0) + 1
    return [b | {"bottles": counts[w]} for w, b in wines.items()]


def _advice(best: Sequence[Mapping[str, Any]], others: Sequence[Any], colour: str | None) -> str:
    if not best and colour:
        return (
            f"No wine in the cellar that is known to be {colour_name(colour)}, and within its window, could be scored for"
            " this dish."
        )
    if not best:
        return (
            "No bottle within its window could be scored." if others else "There is no bottle in the cellar."
        )
    first = best[0]
    if first["fit"] == "poor":
        return (
            f"{f'No {colour_name(colour)} wine' if colour else 'Nothing'} in the cellar really suits this dish. The least bad is {first['display_name']}"
            f" ({first['score']} of 100)."
        )
    lead = " ".join([first["lead_time"]["text"], *first["warnings"], *_backup(best)])
    return f"{first['display_name']} ({first['score']} of 100, a {first['fit']} match). {lead}"


def _backup(ranked: Sequence[Mapping[str, Any]]) -> list[str]:
    """When the best bottle may be spoilt: the next one that suits the dish and carries no such risk."""
    if not ranked[0]["_is_a_risk"]:
        return []
    second = next((b for b in ranked[1:] if not b["_is_a_risk"] and b["fit"] != "poor"), None)
    if second is None:
        return ["No other bottle suits this dish well enough to stand by."]
    return [f"The bottle to have ready: {second['display_name']} ({second['score']} of 100)."]


def _curiosity(over: Sequence[Mapping[str, Any]], sound: Sequence[Mapping[str, Any]]) -> list[str]:
    if not over:
        return []
    ready = (
        f" with {sound[0]['display_name']} ready"
        if sound
        else ", though no other bottle is there to stand by"
    )
    return [
        f"Out of curiosity, open {over[0]['display_name']} first{ready}: its window has ended, so it may be over."
    ]


# --- the shop -------------------------------------------------------------------------------------------------------


def _to_buy(
    con: duckdb.DuckDBPyConnection, dish: _Dish, limits: Mapping[str, Any], limit: int, colour: str | None
) -> list[dict[str, Any]]:
    """Grapes to look for in a shop: the average structure of each in the reference wines, scored like a bottle."""
    axes = ", ".join(f"avg({a}) AS {a}" for a in AXES)
    styles = rows(
        con,
        f"SELECT grape_id, colour, mode(variety ORDER BY variety) AS variety, {axes}, avg(abv) AS abv, count(*) AS wines,"
        " list_sort(list(DISTINCT corpus) FILTER (WHERE price_usd IS NOT NULL)) AS priced_by,"
        f" median({price_today_sql()}) AS price FROM dim_reference_wines"
        " WHERE grape_id IS NOT NULL AND acidity IS NOT NULL AND (?::VARCHAR IS NULL OR colour = ?)"
        " GROUP BY grape_id, colour HAVING count(*) >= ? ORDER BY grape_id, colour",
        [colour, colour, limits["min_wines_to_buy"]],
    )
    most_oak = config()["hard_filters"]["max_oak_level"]
    found = []
    for style in styles:
        if most_oak is not None and style["oak_level"] is not None and style["oak_level"] > most_oak:
            continue
        score = _score(style, dish, limits)
        if score and score.points >= limits["poor_below"]:
            found.append((score.points, style, score))
    found.sort(key=lambda f: -f[0])
    return [
        {
            "grape_id": style["grape_id"],
            "grape": clean(style["variety"] or style["grape_id"]),
            "colour": style["colour"],
            "score": round(points),
            "reasons": score.reasons,
            "cautions": score.cautions,
            "reference_wines": style["wines"],
            "median_price_usd": None if style["price"] is None else round(style["price"]),
            "price_note": _price_note(style["priced_by"]),
        }
        for points, style, score in found[:limit]
    ]


def _price_note(corpora: Sequence[str] | None) -> str | None:
    if not corpora:
        return None
    ages = "; ".join(config()["prices"][c]["age"] for c in corpora)
    return f"Median, brought to today's price level: an estimate from old prices ({ages})."
