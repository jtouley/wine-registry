"""Wine shops near a place, from the stored listing. Whether one has a wine is not known here: whoever asked looks that up.

No request leaves this computer, and nothing is written: the place is looked up among the shops' own addresses.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import cache, lru_cache
from typing import Any, Literal, NamedTuple, TypedDict

import duckdb
from rapidfuzz import fuzz, process

from .. import settings
from ..queries import check_limit, rows
from . import clean, plain_words, quoted
from .liking import Places
from .liking import read as read_liking

_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\s*$")
_BRANCH = re.compile(r"#\s*\d+")
_NAME = r"trim(regexp_replace(lower(name), '#\s*[0-9]+', '', 'g'))"  # without the number of a branch
Bought = Literal["yes", "maybe", "not on record"]
_FIRST: dict[Bought, int] = {"yes": 0, "maybe": 1, "not on record": 2}


class Shop(TypedDict):
    name: str
    address: str | None
    town: str | None
    state: str | None
    zip: str | None
    miles: float
    phone: str | None
    website: str | None
    listed_as: str
    call_first: bool  # the listing is doubtful: it may be gone
    bought_there_before: Bought
    stock: Literal["unknown"]
    search_words: str  # for a web search


class MaybeBought(TypedDict):
    """A shop of the person's own records that may be one of the list, or a shop of the same name elsewhere."""

    shop: str
    on_record_as: str


class NearbyShops(TypedDict):
    question: str | None  # to ask the person first; then there are no shops
    place: str | None
    radius_miles: float
    kind: str | None  # the kind of wine the search words name
    shops: list[Shop]
    more_shops: int
    to_confirm: list[MaybeBought]
    check: list[str]  # on the page of a shop
    ask_the_shop: str | None
    remarks: list[str]
    credit: str


@cache  # asked for every pair of a noted name and a listed one
def config() -> dict[str, Any]:
    return settings.config("shops")


def find_wine_shops(
    con: duckdb.DuckDBPyConnection,
    place: str,
    radius_miles: float = 10,
    looking_for: str | None = None,
    limit: int = 10,
) -> NearbyShops:
    """Shops near `place`, a town with its state or a ZIP code, with what is needed to ask them for `looking_for`.

    A place that is not known, or could be two, comes back as a `question`. Of `looking_for` only the colour, the places
    and the grapes go into the search words: never a maker, a vintage, a price or anything else.
    """
    check_limit(limit)
    if not 0 < radius_miles <= config()["most_miles"]:
        raise ValueError(f"radius_miles must be more than 0 and at most {config()['most_miles']}")
    answer = NearbyShops(
        question=None,
        place=None,
        radius_miles=radius_miles,
        kind=None,
        shops=[],
        more_shops=0,
        to_confirm=[],
        check=[],
        ask_the_shop=None,
        remarks=[],
        credit=config()["credit"],
    )
    middle = _middle(con, place)
    if isinstance(middle, str):
        answer["question"] = middle
        return answer
    answer["place"] = middle.name
    near = rows(
        con,
        f"SELECT * FROM (SELECT *, {_miles('$lat', '$lon')} AS miles, {_NAME} AS plain_name FROM dim_wine_shops)"
        " WHERE miles <= $radius ORDER BY miles, shop_id",
        {"lat": middle.latitude, "lon": middle.longitude, "radius": radius_miles},
    )
    if not near:
        answer["remarks"] = [
            f"No shop is listed within {radius_miles:g} miles of {middle.name}. Try more miles."
        ]
        return answer
    answer["kind"], remarks = _kind(con, looking_for)
    bought = _bought(con, near)
    # A stable sort: within each group the nearest stay first.
    near.sort(key=lambda shop: (_FIRST[bought[shop["shop_id"]][0]], not _says_wine(shop["name"])))
    shown = near[:limit]
    answer["shops"] = [_shop(shop, bought[shop["shop_id"]][0], answer["kind"]) for shop in shown]
    answer["more_shops"] = len(near) - len(shown)
    answer["to_confirm"] = [
        {
            "shop": f"{clean(shop['name'])}, {clean(shop['address'] or shop['town'] or '')}",
            "on_record_as": name,
        }
        for shop in shown
        for said, name in [bought[shop["shop_id"]]]
        if said == "maybe" and name
    ]
    answer["check"] = list(config()["check"])
    answer["ask_the_shop"] = config()["ask_the_shop"].format(kind=answer["kind"] or config()["any_wine"])
    answer["remarks"] = [
        *remarks,
        "Shops you bought from come first, then those with wine in their name, then the nearest."
        f" Miles are in a straight line from the middle of the shops of {middle.name}.",
        f"The listing is of {shown[0]['release'][:10]}. No shop was asked what it has.",
    ]
    return answer


def _shop(shop: Mapping[str, Any], bought: Bought, kind: str | None) -> Shop:
    name = clean(shop["name"], 90).replace('"', "'")
    town, state = _shown(shop, "town"), _shown(shop, "state")
    confidence = shop["confidence"]
    return Shop(
        name=name,
        address=_shown(shop, "address"),
        town=town,
        state=state,
        zip=_shown(shop, "zip"),
        miles=round(shop["miles"], 1),
        phone=_shown(shop, "phone"),
        website=_shown(shop, "website"),
        listed_as=config()["listed_as"][shop["listed_as"]],
        call_first=confidence is not None and confidence < config()["doubtful_below"],
        bought_there_before=bought,
        stock="unknown",
        search_words=" ".join(w for w in (f'"{name}"', town, state, kind or "wine") if w),
    )


def _shown(shop: Mapping[str, Any], column: str) -> str | None:
    return clean(shop[column]) if shop[column] else None


def _says_wine(name: str) -> bool:
    return not set(config()["wine_words"]).isdisjoint(plain_words(name))


# --- the place ------------------------------------------------------------------------------------------------------


class _Middle(NamedTuple):
    name: str
    latitude: float
    longitude: float


def _miles(latitude: str, longitude: str) -> str:
    """SQL for the great-circle distance of a shop from a point. Rounding may bring the root a hair over 1."""
    return (
        f"3958.8 * 2 * asin(least(1, sqrt(sin(radians(latitude - {latitude}) / 2) ** 2 + cos(radians({latitude}))"
        f" * cos(radians(latitude)) * sin(radians(longitude - {longitude}) / 2) ** 2)))"
    )


def _middle(con: duckdb.DuckDBPyConnection, place: str) -> _Middle | str:
    """The middle of the shops of a town or a ZIP code, or what to ask when that is not one place."""
    towns = rows(
        con,
        "SELECT town, state, count(*) AS shops FROM dim_wine_shops GROUP BY ALL ORDER BY shops DESC, town, state",
    )
    if not towns:
        raise ValueError("No shops are stored yet, so nothing can be said about shops near a place.")
    if found := _ZIP.search(place):
        code = found[1]
        return _middle_of(con, f"ZIP code {code}", "zip = ?", [code]) or (
            f"No shop on record has the ZIP code {code}. Which town is near it, with its state?"
        )
    said, (town, state) = quoted(place), _town_and_state(place)
    if not town:
        return "Which town, with its state, or which ZIP code?"
    if state is None:
        there = [config()["states"][t["state"]] for t in towns if t["state"] and _town_key(t["town"]) == town]
        known = f" Shops are on record in {', '.join(list(dict.fromkeys(there))[:5])}." if there else ""
        return f"In which state of the US is {said}, or what is its ZIP code?{known}"
    names = [t["town"] for t in towns if t["state"] == state and t["town"]]
    if spelled := [name for name in names if _town_key(name) == town]:
        name = f"{clean(spelled[0])}, {state}"
        return _middle_of(con, name, "state = ? AND list_contains(?, town)", [state, spelled]) or ""
    like = process.extractOne(
        town, names, scorer=fuzz.ratio, processor=_town_key, score_cutoff=config()["town_likeness"]
    )
    if like:
        return f"No shop on record is in {said}. Did you mean {clean(like[0])}, {state}?"
    return f"No shop on record is in {said}. Which larger town is near, or which ZIP code?"


def _middle_of(
    con: duckdb.DuckDBPyConnection, name: str, where: str, values: list[Any]
) -> _Middle | str | None:
    """None when no shop is there."""
    one = config()["one_town"]
    [found] = rows(
        con,
        f"WITH there AS (SELECT latitude, longitude FROM dim_wine_shops WHERE {where}),"
        " middle AS (SELECT median(latitude) AS lat, median(longitude) AS lon FROM there)"
        f" SELECT any_value(lat) AS lat, any_value(lon) AS lon, avg(({_miles('lat', 'lon')} <= ?)::INTEGER) AS share"
        " FROM there, middle",
        [*values, one["miles"]],
    )
    if found["lat"] is None:
        return None
    if found["share"] < one["share"]:
        return f"The shops listed for {name} are far apart. Which town or ZIP code nearby do you mean?"
    return _Middle(name, found["lat"], found["lon"])


def _town_and_state(place: str) -> tuple[str, str | None]:
    """ "St. Albans, Vermont" as "st albans" and "VT". A state alone is taken for a town: New York is one too."""
    states = config()["states"]
    by_name = {" ".join(plain_words(name)): code for code, name in states.items()}
    words = plain_words(place)
    for size in range(min(3, len(words) - 1), 0, -1):
        last = words[-size:]
        code = by_name.get(" ".join(last)) or "".join(last).upper()  # D.C. is two words
        if code in states:
            return _town_key(" ".join(words[:-size])), code
    return _town_key(place), None


def _town_key(town: str | None) -> str:
    same = config()["town_words"]
    return " ".join(same.get(w, w) for w in plain_words(town or ""))


# --- the kind of wine -----------------------------------------------------------------------------------------------


def _kind(con: duckdb.DuckDBPyConnection, looking_for: str | None) -> tuple[str | None, list[str]]:
    """The colour, places and grapes in what they are looking for, by the names of the ontology, and what to say of it.

    Everything else stays here: search words go to a search engine, and a maker or a year may be of a bottle they own.
    """
    if not looking_for:
        return None, []
    liking, remarks = read_liking(Places(con), looking_for)
    said = liking.likes
    limits = said.wishes.limits
    traits = [limits.sweetness, "sparkling" if limits.sparkling else None, limits.colour]
    parts = [config()["said_as"].get(trait, trait) for trait in traits if trait]
    places, grapes = ([n.name for n in said.named if bool(n.grape) is grape] for grape in (False, True))
    parts += [" or ".join(names) for names in (places, grapes) if names]
    kind = " ".join(parts if places or grapes or not parts else [*parts, "wine"]) or None
    if kind is None:
        return None, [*remarks, "Name a place, a grape or a colour, and the search words will name it too."]
    if said.words or said.years:
        remarks = [*remarks, f"The search words name {kind} only. Makers, years and the rest are left out."]
    return kind, remarks


# --- bought there before --------------------------------------------------------------------------------------------


def _bought(
    con: duckdb.DuckDBPyConnection, near: Iterable[Mapping[str, Any]]
) -> dict[str, tuple[Bought, str | None]]:
    """For each shop, whether the person bought there, and the name under which they noted it."""
    on_record = [
        row["merchant"]
        for row in rows(
            con,
            "SELECT DISTINCT merchant FROM fct_cellar_inventory"
            " WHERE is_current AND merchant IS NOT NULL AND status <> 'cancelled' ORDER BY merchant",
        )
    ]
    shared = _shared_names(con)
    found: dict[str, tuple[Bought, str | None]] = {}
    for shop in near:
        said: list[tuple[Bought, str | None]] = [
            (same_shop(name, shop["name"], shop["town"]), name) for name in on_record
        ]
        bought, name = min(said, key=lambda s: _FIRST[s[0]], default=("not on record", None))
        if bought == "yes" and name and shop["plain_name"] in shared and not _names_town(name, shop["town"]):
            bought = "maybe"
        found[shop["shop_id"]] = (bought, name)
    return found


def _shared_names(con: duckdb.DuckDBPyConnection) -> set[str]:
    """The names that more than one shop has: branches, or shops that have nothing to do with each other."""
    found = rows(con, f"SELECT {_NAME} AS name FROM dim_wine_shops GROUP BY 1 HAVING count(*) > 1")
    return {row["name"] for row in found}


def same_shop(on_record: str, listed: str, town: str | None = None) -> Bought:
    """Whether a shop the person noted is the listed one, by what is left of both names without the words that many
    shops share. Only the same name is a yes; one that is like it is for the person to say."""
    mine, theirs = _telling(on_record, town), _telling(listed, town)
    if not mine and not theirs:
        return _by_common_words(on_record, listed, town)
    if not mine or not theirs:
        return "not on record"
    if "".join(mine) == "".join(theirs):
        return "yes"
    if set(mine) < set(theirs) or set(theirs) < set(mine):
        return "maybe"
    alike = fuzz.ratio("".join(mine), "".join(theirs)) >= config()["name_likeness"]
    return "maybe" if alike else "not on record"


def _by_common_words(on_record: str, listed: str, town: str | None) -> Bought:
    """For "The Wine Shop", which can be anywhere, and "Stowe Wines" or "Stowe Wine Shop" in Stowe."""
    in_town = _names_town(on_record, town)
    if _all_words(on_record) == _all_words(listed):
        return "yes" if in_town else "maybe"
    return "maybe" if in_town and _names_town(listed, town) else "not on record"


@lru_cache(maxsize=2**16)  # each noted name is compared with thousands of shops around a city
def _telling(name: str, town: str | None) -> tuple[str, ...]:
    common = {*config()["generic_words"], *plain_words(town or "")}
    return tuple(w for w in plain_words(_BRANCH.sub(" ", name)) if w not in common)


def _all_words(name: str) -> set[str]:
    return set(plain_words(name)) - {"the", "and"}


def _names_town(name: str, town: str | None) -> bool:
    words = plain_words(town or "")
    return bool(words) and set(words) <= set(plain_words(name))
