"""Buy it or leave it: the bottles read from a photo of a shop shelf, against the owner's palate and usual prices."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import Any

import duckdb
from rapidfuzz import fuzz

from .. import contracts, ontology
from ..queries import rows
from . import (
    AXES,
    Embed,
    clean,
    config,
    cosine,
    default_embed,
    explain,
    mean_vector,
    plain_words,
    price_today_sql,
    same_producers,
    stored_vectors,
    structure_vector,
)

_VINTAGE = re.compile(r"(19|20)\d\d")


@dataclass
class _Bottle:
    """One label, with what the ontology and the reference wines add to it."""

    label: Mapping[str, Any]
    line: str
    appellation_id: str | None
    path: list[dict[str, Any]]  # its node and those above it, up to the appellation
    grapes: list[str]
    colour: str | None
    reviews: list[dict[str, Any]] = field(
        default_factory=list
    )  # the same wine in dim_reference_wines, any vintage
    offers: list[dict[str, Any]] = field(
        default_factory=list
    )  # the same wine in dim_vivino_wines, any vintage
    axes: dict[str, float | None] = field(default_factory=dict)
    texts: list[tuple[str, str]] = field(default_factory=list)
    basis: str = ""


@dataclass
class _Usual:
    """What a wine like this usually costs."""

    price: float | None = None
    basis: str = "none"
    reason: str = "There is no price to compare it with."
    comparable: bool = (
        True  # False when the comparison takes in simpler wines, so that it can't prove a bad price
    )


def judge(
    con: duckdb.DuckDBPyConnection,
    labels: Sequence[Mapping[str, Any]],
    *,
    budget_max: float | None = None,
    embed: Embed | None = None,
) -> dict[str, Any]:
    """A verdict on every label (raw_bottle_photos.extracted_json.labels), best first; see contracts/shelf_verdicts.

    Says UNSURE when the label can't be read, nothing is known about the wine's structure, there is no palate profile
    or no price was read. A bottle over the budget is a PASS whatever else is known. A drink that is not wine gets no
    verdict, only a remark.
    """
    palate = next(iter(rows(con, "SELECT * FROM mart_palate")), None)
    names = [
        n["producer"]
        for n in rows(
            con,
            "SELECT producer FROM dim_reference_wines WHERE producer IS NOT NULL"
            " UNION SELECT producer FROM dim_vivino_wines WHERE producer IS NOT NULL",
        )
    ]
    judged = [
        _judge_one(con, label, palate, names, budget_max, embed or default_embed)
        for label in labels
        if not label.get("not_wine")
    ]
    order = config()["shelf"]["order"]

    def merit(verdict: Mapping[str, Any]) -> tuple[int, float, float]:
        tag, usual = verdict["shelf_price_usd"], verdict["typical_price_usd"]
        return order.index(verdict["verdict"]), -(verdict["fit"] or 0), tag / usual if tag and usual else 1.0

    judged.sort(key=merit)
    return {
        "verdicts": [
            contracts.complete_row("shelf_verdicts", {"rank": i, **v}) for i, v in enumerate(judged, 1)
        ],
        "budget_max_usd": budget_max,
        "palate_basis": palate and palate["basis"],
        "remarks": [*_remarks(palate), *_not_judged(labels)],
    }


def _remarks(palate: Mapping[str, Any] | None) -> list[str]:
    remarks = [
        "Usual prices from reviews are old ones brought to today's price level: an estimate, not an offer."
    ]
    if palate is None:
        remarks.insert(0, "There is no palate profile yet, so nothing can be said about fit.")
    elif palate["basis"] == "cold_start":
        remarks.insert(
            0,
            f"No tasting has been scored above the liking threshold yet: fit is against the {palate['wines_used']} wines"
            " you bought, not against what you liked.",
        )
    return remarks


def _not_judged(labels: Sequence[Mapping[str, Any]]) -> list[str]:
    """One line for the drinks on the shelf that are not wine."""
    drinks = dict.fromkeys(clean(label["not_wine"], 40) for label in labels if label.get("not_wine"))
    return [f"Not wine, so not judged: {', '.join(drinks)}."] if drinks else []


def _judge_one(
    con: duckdb.DuckDBPyConnection,
    label: Mapping[str, Any],
    palate: Mapping[str, Any] | None,
    names: Sequence[str],
    budget_max: float | None,
    embed: Embed,
) -> dict[str, Any]:
    bottle = _identified(con, label)
    verdict: dict[str, Any] = {
        "label": bottle.line,
        "fit": None,
        "shelf_price_usd": label.get("shelf_price_usd"),
        "typical_price_usd": None,
        "price_basis": "none",
    }
    if not (label.get("producer") or label.get("appellation_label") or label.get("grapes")):
        return verdict | {"verdict": "UNSURE", "reasons": ["The label could not be read."]}

    _find_same_wine(con, bottle, names)
    _find_structure(bottle)
    usual = _usual_price(con, bottle)
    fit = _fit(con, bottle, palate, embed)
    answer, reasons = _decided(bottle, palate, fit, usual, budget_max)
    if usual.price is not None or answer == "BUY":
        reasons.append(usual.reason)
    if bottle.basis:
        reasons.append(bottle.basis)
    if label.get("legibility") == "poor":
        reasons.append("The label was hard to read: check it is this wine.")
    return verdict | {
        "verdict": answer,
        "fit": None if fit is None else round(fit, 2),
        "typical_price_usd": None if usual.price is None else round(usual.price, 2),
        "price_basis": usual.basis,
        "reasons": reasons + _owned(con, bottle),
    }


def _decided(
    bottle: _Bottle,
    palate: Mapping[str, Any] | None,
    fit: float | None,
    usual: _Usual,
    budget_max: float | None,
) -> tuple[str, list[str]]:
    """The verdict and what decided it: budget and filters first, then what is not known, then fit and price."""
    tag = bottle.label.get("shelf_price_usd")
    alike, differs = explain(palate or {}, bottle.axes)
    fits = fit is not None and fit >= config()["shelf"]["fit_good"]
    taste = ["Fits your palate" + (f": {', '.join(alike)}." if alike else ".")] if fits else []
    if tag is not None and budget_max is not None and tag > budget_max:
        return "PASS", [f"Over your budget: ${tag:.2f} against ${budget_max:.2f}.", *taste]
    if broken := _broken_filter(bottle):
        return "PASS", [broken]
    if palate is None:
        return "UNSURE", ["There is no palate profile to compare it with."]
    if fit is None:
        return "UNSURE", ["Nothing is known about how this wine tastes: neither it nor its style was found."]
    if not fits:
        return "PASS", ["Not close to what you like" + (f": {differs}." if differs else ".")]
    if tag is None:
        return "UNSURE", [*taste, "No price could be read, so it can't be judged."]
    if times := _overpriced(tag, usual):
        return "OVERPRICED", [f"${tag:.2f} is {times:.1f} times the usual price.", *taste]
    return "BUY", taste


def _overpriced(tag: float, usual: _Usual) -> float | None:
    """How many times the usual price it costs, when that is too many."""
    if usual.price is None or not usual.comparable:
        return None
    limit = config()["shelf"]["overpriced_factor"][usual.basis]
    return tag / usual.price if tag > usual.price * limit else None


# --- what the label says --------------------------------------------------------------------------------------------


def _identified(con: duckdb.DuckDBPyConnection, label: Mapping[str, Any]) -> _Bottle:
    parts = [label.get(k) for k in ("vintage", "producer", "appellation_label", "cuvee")]
    line = clean(" ".join(str(p) for p in parts if p)) or clean(" ".join(label.get("grapes") or []))
    name = label.get("appellation_label")
    appellation_id = ontology.resolve(name, label.get("cuvee")) if name else None
    path = _path(con, appellation_id)
    grapes = [g for g in map(ontology.grape_id, label.get("grapes") or []) if g]
    if not grapes and path:
        # Only when the appellation leaves no choice: its list of authorised grapes is not this wine's blend.
        own: list[str] = next((n["grapes"] for n in path if n["grapes"]), [])
        grapes = list(own) if len(own) == 1 else []
    colours: list[str] = next((n["colours"] for n in path if n["colours"]), [])
    colour = label.get("colour") or (colours[0] if len(colours) == 1 else None)
    return _Bottle(label, line or "Unreadable label", appellation_id, path, grapes, colour)


def _path(con: duckdb.DuckDBPyConnection, appellation_id: str | None) -> list[dict[str, Any]]:
    """The node and those above it, as far as the appellation it belongs to."""
    path: list[dict[str, Any]] = []
    while appellation_id:
        found = rows(con, "SELECT * FROM dim_appellations WHERE appellation_id = ?", [appellation_id])
        if not found:
            break
        path.append(found[0])
        above = found[0]["parent_id"]
        appellation_id = above if found[0]["level"] in ("climat", "cru_tier") else None
    return path


# --- the same wine elsewhere ----------------------------------------------------------------------------------------


def _find_same_wine(con: duckdb.DuckDBPyConnection, bottle: _Bottle, names: Sequence[str]) -> None:
    """Fill in the reviews and offers of this wine, whatever their vintage."""
    producer = bottle.label.get("producer")
    theirs = same_producers(producer, names) if producer else []
    if not theirs:
        return
    wanted = " ".join(str(bottle.label.get(k) or "") for k in ("appellation_label", "cuvee"))
    reviews = rows(
        con,
        f"SELECT *, {price_today_sql()} AS price_today FROM dim_reference_wines"
        " WHERE list_contains(?::VARCHAR[], producer) ORDER BY reference_id",
        [theirs],
    )
    bottle.reviews = [
        r
        for r in reviews
        if _agrees(bottle, r["colour"], r["grape_id"], r["variety"])
        and _same_name(
            wanted,
            f"{r['title']} {r['appellation_label'] or ''}",
            [producer, r["producer"]],
            bottle,
            r["variety"],
        )
    ]
    offers = rows(
        con,
        "SELECT * FROM dim_vivino_wines WHERE list_contains(?::VARCHAR[], producer)"
        " ORDER BY vintage IS DISTINCT FROM ?, fetched_at DESC, vivino_key",
        [theirs, bottle.label.get("vintage")],
    )
    bottle.offers = [
        o
        for o in offers
        if _same_name(
            wanted, f"{o['name']} {o['region'] or ''}", [producer, o["producer"]], bottle, *o["grapes"]
        )
    ]
    if bottle.colour is None:
        _settle_colour(bottle)


def _settle_colour(bottle: _Bottle) -> None:
    """Take the colour of nearly all reviews; when the producer makes it in several, the reviews are of no use."""
    colours = Counter(r["colour"] for r in bottle.reviews if r["colour"])
    if not colours:
        return
    colour, count = colours.most_common(1)[0]
    if count >= config()["matching"]["colour_majority"] * colours.total():
        bottle.colour = colour
        bottle.reviews = [r for r in bottle.reviews if r["colour"] in (colour, None)]
    else:
        bottle.reviews, bottle.offers = [], []
        bottle.basis = f"It is made in {', '.join(sorted(colours))}, and the label doesn't say which this is."


def _agrees(bottle: _Bottle, colour: str | None, grape_id: str | None, variety: str | None) -> bool:
    """False when both sides give a colour, or a single grape, and they differ."""
    if colour and bottle.colour and colour != bottle.colour:
        return False
    if len(bottle.grapes) != 1 or not variety:
        return True
    if grape_id:
        return grape_id == bottle.grapes[0]
    # A grape the ontology doesn't have, or a blend: the same only if the label names all of it.
    named = {w for g in bottle.label.get("grapes") or [] for w in plain_words(g)}
    return not named or named >= set(plain_words(variety)) - set(config()["matching"]["wine_words"])


def _same_name(
    wanted: str, other: str, producers: Iterable[str | None], bottle: _Bottle, *grapes: str | None
) -> bool:
    """Whether two names are one wine once producer, vintage, grape and colour are taken out of both."""
    matching = config()["matching"]
    taken = {*matching["generic_words"], *matching["wine_words"]}
    for text in (*producers, *(bottle.label.get("grapes") or []), *grapes):
        taken.update(ontology.normalise(text or "").split(), plain_words(text or ""))

    def rest(text: str) -> set[str]:
        return {w for w in ontology.normalise(text).split() if w not in taken and not _VINTAGE.fullmatch(w)}

    def is_rose(text: str) -> bool:
        return not set(matching["rose_words"]).isdisjoint(plain_words(text))

    if is_rose(other) != (bottle.colour == "rose" or is_rose(wanted)):
        return False
    return _same_words(rest(wanted), rest(other))


def _same_words(a: set[str], b: set[str]) -> bool:
    """One word more or less ("Gran Reserva", "Reserva") makes another wine; a slip of spelling doesn't."""
    likeness = config()["matching"]["word"]
    return len(a) == len(b) and all(
        any(fuzz.ratio(x, y) >= likeness for y in others) for some, others in ((a, b), (b, a)) for x in some
    )


# --- how it tastes --------------------------------------------------------------------------------------------------


def _find_structure(bottle: _Bottle) -> None:
    """The axes and tasting words: reviews of the wine, else its style, with Vivino's profile of the wine over it."""
    # A row without words has the structure of its grape and nothing of its own.
    described = [r for r in bottle.reviews if r["note_text"] and r["structure_vector"] is not None]
    if described:
        bottle.axes = {a: sum(r[a] for r in described) / len(described) for a in AXES}
        bottle.texts = [(r["text_sha"], r["note_text"]) for r in described if r["text_sha"]]
        count = "1 tasting note" if len(described) == 1 else f"{len(described)} tasting notes"
        bottle.basis = f"Structure from {count} on this wine."
        return
    style = ontology.style(bottle.appellation_id, bottle.grapes, bottle.colour)
    if not style:
        return
    bottle.axes = {a: style[a] for a in AXES}
    if style["style_text"]:
        bottle.texts = [(style["text_sha"], style["style_text"])]
    where = bottle.path[0]["name"] if style["scope"] == "appellation" and bottle.path else "its grape"
    bottle.basis = f"Structure is what is typical of {where}, not measured on this wine."
    profile = next((o for o in bottle.offers if o["acidity"] is not None), None)
    if profile:
        bottle.axes |= {a: profile[a] for a in ("acidity", "body", "tannin") if profile[a] is not None}
        bottle.basis = f"Acidity, body and tannin from Vivino's users; the rest is typical of {where}."


def _fit(
    con: duckdb.DuckDBPyConnection, bottle: _Bottle, palate: Mapping[str, Any] | None, embed: Embed
) -> float | None:
    """Similarity to the palate on 0 to 1, structure and tasting words weighed as in the recommendations."""
    if palate is None:
        return None
    structure = cosine(structure_vector(bottle.axes), palate["structure_vector"])
    if structure is None:
        return None
    weights, ranges = config()["weights"], config()["shelf"]["similarity_range"]
    halves = [(weights["structure"], _mapped(structure, ranges["structure"]))]
    if palate["note_vector"] is not None and bottle.texts:
        words = cosine(mean_vector(stored_vectors(con, bottle.texts, embed)), palate["note_vector"])
        if words is not None:
            halves.append((weights["notes"], _mapped(words, ranges["notes"])))
    total = sum(w for w, _ in halves)
    return sum(w * v for w, v in halves) / total if total else None


def _mapped(value: float, limits: Sequence[float]) -> float:
    low, high = limits
    return min(max((value - low) / (high - low), 0.0), 1.0)


def _broken_filter(bottle: _Bottle) -> str | None:
    limits, abv, oak = config()["hard_filters"], bottle.label.get("abv"), bottle.axes.get("oak_level")
    if limits["max_abv"] is not None and abv is not None and abv > limits["max_abv"]:
        return f"More alcohol than you want: {abv:g}% against {limits['max_abv']:g}%."
    if limits["max_oak_level"] is not None and oak is not None and oak > limits["max_oak_level"]:
        return f"More oak than you want: {oak:.1f} of 5 against {limits['max_oak_level']:g}."
    return None


# --- what it usually costs ------------------------------------------------------------------------------------------


def _usual_price(con: duckdb.DuckDBPyConnection, bottle: _Bottle) -> _Usual:
    offer = next((o for o in bottle.offers if o["price_usd"] is not None), None)
    if offer:
        day = str(offer["fetched_at"])[:10]
        text = f"Cheapest US offer on Vivino on {day}: ${offer['price_usd']:.2f}"
        text += (
            "."
            if offer["vintage"] == bottle.label.get("vintage")
            else ", for another vintage or none in particular."
        )
        return _Usual(offer["price_usd"], "vivino_offer", text)
    prices = [
        r["price_today"] for r in bottle.reviews if r["price_today"] is not None and r["corpus"] != "vivino"
    ]
    if prices:
        usual = median(prices)
        return _Usual(usual, "same_wine", f"About ${usual:.0f} for this wine, from {_reviews(len(prices))}.")
    return _appellation_price(con, bottle) or _grape_price(con, bottle) or _Usual()


def _appellation_price(con: duckdb.DuckDBPyConnection, bottle: _Bottle) -> _Usual | None:
    """The median of the closest level that has enough prices: the climat, its tier, then the whole appellation."""
    if not bottle.path:
        return None
    wanted = {ontology.normalise(n) for node in bottle.path for n in (node["name"], *node["aliases"])}
    labels = rows(
        con,
        "SELECT DISTINCT appellation_label AS name FROM dim_reference_wines WHERE appellation_label <> ''",
    )
    theirs = [n["name"] for n in labels if ontology.normalise(n["name"]) in wanted]
    found = rows(
        con,
        f"SELECT title, {price_today_sql()} AS price FROM dim_reference_wines WHERE price_usd IS NOT NULL"
        " AND list_contains(?::VARCHAR[], appellation_label) AND (?::VARCHAR IS NULL OR colour = ?)",
        [theirs, bottle.colour, bottle.colour],
    )
    needed = config()["shelf"]["min_prices"]
    for node in bottle.path:
        # A corpus names the appellation and leaves the cru to the title.
        words = set(ontology.normalise(node["name"]).split())
        whole = node is bottle.path[-1]
        prices = [f["price"] for f in found if whole or words <= set(ontology.normalise(f["title"]).split())]
        if len(prices) < needed:
            continue
        usual, exact = median(prices), node is bottle.path[0]
        text = f"About ${usual:.0f} is the median for {node['name']}, from {_reviews(len(prices))}"
        text += "." if exact else f"; {bottle.path[0]['name']} usually costs more than that."
        return _Usual(usual, "same_appellation", text, comparable=exact)
    return None


def _grape_price(con: duckdb.DuckDBPyConnection, bottle: _Bottle) -> _Usual | None:
    if len(bottle.grapes) != 1:
        return None
    country = bottle.path[0]["country"] if bottle.path else bottle.label.get("country_label")
    found = rows(
        con,
        f"SELECT median({price_today_sql()}) AS price, count(*) AS wines, mode(variety ORDER BY variety) AS variety"
        " FROM dim_reference_wines WHERE price_usd IS NOT NULL AND grape_id = ? AND (?::VARCHAR IS NULL OR country = ?)"
        " AND (?::VARCHAR IS NULL OR colour = ?)",
        [bottle.grapes[0], country, country, bottle.colour, bottle.colour],
    )[0]
    if found["wines"] < config()["shelf"]["min_prices"]:
        return None
    grape = clean(found["variety"] or bottle.grapes[0], 60) + (
        f" from {clean(country, 40)}" if country else ""
    )
    text = f"About ${found['price']:.0f} is the median for {grape}, from {_reviews(found['wines'])}."
    return _Usual(found["price"], "same_grape", text)


def _reviews(count: int) -> str:
    return "1 review" if count == 1 else f"{count} reviews"


# --- the cellar -----------------------------------------------------------------------------------------------------


def _owned(con: duckdb.DuckDBPyConnection, bottle: _Bottle) -> list[str]:
    """A remark when this wine is in the cellar already, whatever its vintage."""
    producer = bottle.label.get("producer")
    if not producer or not bottle.appellation_id:
        return []
    cellar = rows(
        con,
        "SELECT c.producer, c.cuvee, c.vintage, c.storage_unit, c.colour FROM mart_cellar_current AS c"
        " JOIN dim_wines AS w USING (wine_id) WHERE w.appellation_id = ? ORDER BY c.vintage, c.bottle_id",
        [bottle.appellation_id],
    )
    known = same_producers(producer, {c["producer"] for c in cellar if c["producer"]})
    cuvee = set(plain_words(bottle.label.get("cuvee") or ""))
    mine = [
        c
        for c in cellar
        if c["producer"] in known
        and not (c["colour"] and bottle.colour and c["colour"] != bottle.colour)
        and _same_words(cuvee, set(plain_words(c["cuvee"] or "")))
    ]
    if not mine:
        return []
    vintages = sorted({str(c["vintage"]) for c in mine if c["vintage"]})
    count = "1 bottle" if len(mine) == 1 else f"{len(mine)} bottles"
    return [f"You already have {count} of it" + (f" ({', '.join(vintages)})." if vintages else ".")]
