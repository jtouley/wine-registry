"""Wine shops near a place, from the stored listing. Whether one has a wine is not known here: whoever asked looks that up.

No request leaves this computer, and nothing is written: the place is looked up among the shops' own addresses.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from functools import cache, lru_cache
from typing import Any, Literal, NamedTuple, TypedDict

import duckdb
from rapidfuzz import fuzz, process

from .. import settings
from ..queries import check_limit, rows
from . import clean, plain_words, quoted
from .liking import Named, Places
from .liking import read as read_liking
from .wishes import Wishes

_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
_HOST = re.compile(r"https?://(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?=[:/?#]|$)", re.IGNORECASE)
_BRANCH = re.compile(r"#\s*(\d+)")
_WHICH = "Which town, with its state, or which ZIP code?"
Bought = Literal["yes", "maybe", "no name like it on record"]
Row = Mapping[str, Any]
_FIRST: dict[Bought, int] = {"yes": 0, "maybe": 1, "no name like it on record": 2}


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
    call_first: bool  # it may be gone: the listing is doubtful, or nobody states that it is open
    bought_there_before: Bought
    stock: Literal["unknown"]
    search_words: str  # for a web search
    search_its_page: str | None  # for one of its own page, when it has one


class MaybeBought(TypedDict):
    """A shop of the person's own records that may be one of the list, or a shop of the same name elsewhere."""

    shop: str
    on_record_as: str


class NearbyShops(TypedDict):
    question: str | None  # to ask the person first; then there are no shops
    place: str | None
    radius_miles: float
    kind: str | None  # the kind of wine the search words name
    about_the_shop: str | None  # what is known of the one they named, and what to ask
    search_words: str | None  # for shops that are not listed here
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
    shop: str | None = None,
) -> NearbyShops:
    """Shops near `place`, a town with its state or a ZIP code, with what is needed to ask them for `looking_for`. When
    they named a `shop`, those that can be it come first; when none can, there are no shops.

    A place that is not known, or could be two, comes back as a `question`. Of `looking_for` only the sweetness, bubbles,
    colour, places and grapes go into the search words: never a maker's whole name, a vintage, a price or anything else.
    """
    check_limit(limit)
    if not 0 < radius_miles <= config()["most_miles"]:
        raise ValueError(f"radius_miles must be more than 0 and at most {config()['most_miles']}")
    answer = NearbyShops(
        question=None,
        place=None,
        radius_miles=radius_miles,
        kind=None,
        about_the_shop=None,
        search_words=None,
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
    answer["kind"], remarks = _kind(con, looking_for)
    named = f'"{_unquoted(shop)}"' if shop and _telling(shop, None) else "wine shop"
    answer["search_words"] = " ".join(
        [named, *middle.name.replace(",", "").split(), answer["kind"] or ""]
    ).strip()
    answer["check"] = list(config()["check"])
    answer["ask_the_shop"] = config()["ask_the_shop"].format(kind=answer["kind"] or config()["any_wine"])
    near = rows(
        con,
        f"SELECT * FROM (SELECT *, {_miles('$lat', '$lon')} AS miles FROM dim_wine_shops)"
        " WHERE miles <= $radius ORDER BY miles, shop_id",
        {
            "lat": middle.latitude,
            "lon": middle.longitude,
            "radius": max(radius_miles, config()["named_within"]) if shop else radius_miles,
        },
    )
    if not near:  # no listing is stored: the shop in the middle of a place is at 0 miles from it
        answer["remarks"] = [*middle.remarks, *remarks]
        return answer
    how, fits = _named(shop, near, middle) if shop else (None, [])
    if how:
        answer["about_the_shop"] = _about(how, fits, quoted(shop or ""), middle, answer["kind"] or "wine")
    first = {fit["shop_id"] for fit in fits}
    near = [s for s in near if s["shop_id"] in first or s["miles"] <= radius_miles]
    bought = _bought(con, near)
    # A stable sort: within each group the nearest stay first.
    near.sort(
        key=lambda s: (s["shop_id"] not in first, _FIRST[bought[s["shop_id"]][0]], not _says_wine(s["name"]))
    )
    shown = [] if how == "none" else near[:limit]
    answer["shops"] = [_shop(s, bought[s["shop_id"]][0], answer["kind"]) for s in shown]
    answer["more_shops"] = len(near) - len(shown)
    answer["to_confirm"] = [
        {"shop": _where(s), "on_record_as": name}
        for s in shown
        for said, name in [bought[s["shop_id"]]]
        if said == "maybe" and name
    ]
    answer["remarks"] = [*middle.remarks, *remarks, *_remarks(answer, shown, near[0]["release"][:10])]
    return answer


def _remarks(answer: NearbyShops, shown: Iterable[Row], day: str) -> list[str]:
    """How to read the list, which is never more than a listing."""
    known = any(shop["bought_there_before"] == "yes" for shop in answer["shops"])
    first = "Shops you bought from come first, then those" if known else "Those"
    order = (
        f"{first} with wine in their name, then the nearest."
        f" Miles are in a straight line from a shop in the middle of {answer['place']}."
    )
    not_stated = sum(not shop["is_open_stated"] for shop in shown)
    many = config()["many"]
    is_many = answer["more_shops"] > many["over"] and not _ZIP.search(answer["place"] or "")
    return [
        *([order] if answer["shops"] else []),
        *([config()["not_stated"].format(count=not_stated)] if not_stated else []),
        *([many["remark"].format(over=many["over"], miles=f"{answer['radius_miles']:g}")] if is_many else []),
        config()["listing"].format(day=day),
    ]


def _shop(shop: Row, bought: Bought, kind: str | None) -> Shop:
    name = _unquoted(shop["name"])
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
        call_first=not shop["is_open_stated"]
        or (confidence is not None and confidence < config()["doubtful_below"]),
        bought_there_before=bought,
        stock="unknown",
        search_words=" ".join(w for w in (f'"{name}"', town, state, kind or "wine") if w),
        search_its_page=_on_its_page(shop["website"], kind or "wine"),
    )


def _on_its_page(website: str | None, kind: str) -> str | None:
    host = _HOST.match(website or "")
    if not host:
        return None
    site = host[1].lower()
    is_of_others = any(f".{site}".endswith(f".{other}") for other in config()["not_its_own_page"])
    return None if is_of_others else f"site:{site} {kind}"


def _unquoted(name: str) -> str:
    return clean(name, 90).replace('"', "'")


def _where(shop: Row) -> str:
    """A shop with what tells it from another of its chain."""
    return ", ".join(clean(part) for part in (shop["name"], shop["address"], shop["town"]) if part)


def _shown(shop: Row, column: str) -> str | None:
    return clean(shop[column]) if shop[column] else None


def _says_wine(name: str) -> bool:
    return not set(config()["wine_words"]).isdisjoint(plain_words(name))


# --- the place ------------------------------------------------------------------------------------------------------


class _Place(NamedTuple):
    """A place as somebody wrote it."""

    town: str
    state: str | None
    zip: str | None


class _Middle(NamedTuple):
    """Where to measure from: a shop in the middle of the place. Without a listing only the name is known."""

    name: str
    town: str | None = None
    state: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    remarks: tuple[str, ...] = ()


def _miles(latitude: str, longitude: str) -> str:
    """SQL for the great-circle distance of a shop from a point. Rounding may bring the root a hair over 1."""
    return (
        f"3958.8 * 2 * asin(least(1, sqrt(sin(radians(latitude - {latitude}) / 2) ** 2 + cos(radians({latitude}))"
        f" * cos(radians(latitude)) * sin(radians(longitude - {longitude}) / 2) ** 2)))"
    )


def _middle(con: duckdb.DuckDBPyConnection, place: str) -> _Middle | str:
    """The middle of the shops of a town or a ZIP code, or what to ask when that is not one place."""
    said = _read(place)
    towns = rows(
        con,
        "SELECT town, state, count(*) AS shops FROM dim_wine_shops GROUP BY ALL ORDER BY shops DESC, town, state",
    )
    if not towns:
        return _without_a_listing(said)
    if said.zip is None:
        return _middle_of_town(con, towns, said, quoted(place))
    if found := _middle_of(con, None, "zip = ?", [said.zip]):
        if isinstance(found, str) or None in (said.state, found.state) or said.state == found.state:
            return found
        return (
            f"The ZIP code {said.zip} is of {found.name}, not in {said.state}. Which of the two do you mean?"
        )
    unknown = f"No shop on record has the ZIP code {said.zip}"
    if not said.town or not said.state:
        return f"{unknown}. Which town is near it, with its state?"
    town = _middle_of_town(con, towns, said, quoted(place))
    if isinstance(town, str):
        return town
    return town._replace(remarks=(f"{unknown}, so this goes by {town.name}.", *town.remarks))


def _without_a_listing(said: _Place) -> _Middle | str:
    """The place for a search on the web. What is long or has numbers may be more than a town, and none of it is used."""
    words = said.town.split()
    if said.zip:
        name = said.zip
    elif said.state and 0 < len(words) <= config()["longest_town"] and all(map(str.isalpha, words)):
        name = f"{said.town.title()}, {said.state}"
    else:
        return _WHICH
    return _Middle(name, remarks=(config()["no_listing"],))


def _middle_of_town(
    con: duckdb.DuckDBPyConnection, towns: Iterable[Row], place: _Place, said: str
) -> _Middle | str:
    town, state = place.town, place.state
    if not town:
        return _WHICH
    if state is None:
        there = [config()["states"][t["state"]] for t in towns if t["state"] and _town_key(t["town"]) == town]
        known = f" Shops are on record in {', '.join(list(dict.fromkeys(there))[:5])}." if there else ""
        return f"In which state of the US is {said}, or what is its ZIP code?{known}"
    names = [t["town"] for t in towns if t["state"] == state and t["town"]]
    if spelled := [name for name in names if _town_key(name) == town]:
        name = f"{clean(spelled[0])}, {state}"
        return _middle_of(con, name, "state = ? AND list_contains(?, town)", [state, spelled]) or _WHICH
    like = process.extractOne(
        town, names, scorer=fuzz.ratio, processor=_town_key, score_cutoff=config()["town_likeness"]
    )
    if like:
        return f"No shop on record is in {said}. Did you mean {clean(like[0])}, {state}?"
    return f"No shop on record is in {said}. Which larger town is near, or which ZIP code?"


def _middle_of(
    con: duckdb.DuckDBPyConnection, name: str | None, where: str, values: list[Any]
) -> _Middle | str | None:
    """The shop nearest the middle, so that it is never a point between two towns. None when no shop is there."""
    found = rows(
        con,
        f"WITH there AS (SELECT * FROM dim_wine_shops WHERE {where}),"
        " middle AS (SELECT median(latitude) AS lat, median(longitude) AS lon FROM there)"
        f" SELECT there.* FROM there, middle ORDER BY {_miles('lat', 'lon')}, shop_id LIMIT 1",
        values,
    )
    if not found:
        return None
    [shop], one = found, config()["one_town"]
    name = (
        name
        or " ".join([", ".join(filter(None, (_shown(shop, "town"), shop["state"]))), shop["zip"]]).strip()
    )
    [near] = rows(
        con,
        f"SELECT avg(({_miles('?', '?')} <= ?)::INTEGER) AS share FROM dim_wine_shops WHERE {where}",
        [shop["latitude"], shop["latitude"], shop["longitude"], one["miles"], *values],
    )
    if near["share"] < one["share"]:
        return f"The shops listed for {name} are far apart. Which town or ZIP code nearby do you mean?"
    far = config()["some_are_far"].format(place=name, miles=one["miles"])
    remarks = (far,) if near["share"] < 1 else ()
    return _Middle(name, shop["town"], shop["state"], shop["latitude"], shop["longitude"], remarks)


def _read(place: str) -> _Place:
    """ "near St. Albans, Vermont, USA" as "st albans" and "VT". A state alone is taken for a town, as New York is one too,
    unless a ZIP code goes with it."""
    states = config()["states"]
    by_name = {" ".join(plain_words(name)): code for code, name in states.items()}
    codes = _ZIP.findall(place)
    said = " ".join(plain_words(_ZIP.sub(" ", place)))
    said = re.sub(rf"^(?:(?:{'|'.join(config()['before_a_place'])})(?: |$))+", "", said)
    words = re.sub(rf"(?:(?:^| )(?:{'|'.join(config()['after_a_place'])}))+$", "", said).split()
    code = codes[-1] if codes else None
    for size in range(min(3, len(words) if code else len(words) - 1), 0, -1):
        last = words[-size:]
        state = by_name.get(" ".join(last)) or "".join(last).upper()  # D.C. is two words
        if state in states:
            return _Place(_town_key(" ".join(words[:-size])), state, code)
    return _Place(_town_key(" ".join(words)), None, code)


def _town_key(town: str | None) -> str:
    same = config()["town_words"]
    return " ".join(same.get(w, w) for w in plain_words(town or ""))


# --- the kind of wine -----------------------------------------------------------------------------------------------


def _kind(con: duckdb.DuckDBPyConnection, looking_for: str | None) -> tuple[str | None, list[str]]:
    """The kind of wine in what they are looking for, by the names of the ontology, and what to say of it.

    Everything else stays here: search words go to a search engine, and a maker or a year may be of a bottle they own.
    """
    if not looking_for:
        return None, []
    places = Places(con)
    liking, remarks = read_liking(places, looking_for)
    said = liking.likes
    settled = {u.question for u in liking.unclear if u.or_else}  # the search words name both
    remarks = [r for r in remarks if r not in settled]
    parts = _looks(said.wishes, is_named=bool(said.named))
    parts += _places_and_grapes(places, said.named) or (["wine"] if parts else [])
    kind = " ".join(parts) or None
    if kind is None:
        return None, [*remarks, "Name a place, a grape or one colour, and the search words will name it too."]
    if said.words or said.years:
        remarks = [*remarks, f"The search words name {kind} only. Makers, years and the rest are left out."]
    return kind, remarks


def _looks(wishes: Wishes, *, is_named: bool) -> list[str]:
    """How sweet, which colour, and bubbles, with each "or" of theirs. Red or white, and nothing more, is any wine."""
    of = {t: [v for trait, v in wishes.looks if trait == t] for t in ("sweetness", "sparkling", "colour")}
    bubbles = ["sparkling"] if any(of["sparkling"]) else []
    if {"red", "white"} <= {*of["colour"]} and not (of["sweetness"] or bubbles or wishes.tastes or is_named):
        return []
    either = any(u.or_else for u in wishes.unclear)
    looks = [[*of["colour"], *bubbles]] if either else [bubbles, of["colour"]]
    names = config()["said_as"]
    return [
        " or ".join(names.get(w, w) for w in dict.fromkeys(some))
        for some in (of["sweetness"], *looks)
        if some
    ]


def _places_and_grapes(places: Places, named: Iterable[Named]) -> list[str]:
    names: dict[str, list[str]] = {"country": [], "place": [], "grape": []}
    around = {place for n in named for place in places.above(n.place)[1:]}
    for n in named:
        if n.place not in around:  # "Napa Valley, California" is one place
            level = places.nodes[n.place]["level"] if n.place else "grape"
            names[level if level in names else "place"].append(n.name)
    where, grapes = " or ".join(names["place"] + names["country"]), " or ".join(names["grape"])
    if names["country"]:  # "red wine from Italy", but "red Burgundy"
        return [grapes or "wine", "from", where]
    return [part for part in (where, grapes) if part]


# --- the shop they name ---------------------------------------------------------------------------------------------


def _named(said: str, near: Iterable[Row], middle: _Middle) -> tuple[str, list[Row]]:
    """Which of the nearby shops can be the one they mean, and how that is to be said (`named` in config/shops.yaml).

    One with the same name in the town they said is it. In doubt they are asked: a like name, another town, or a chain.
    """
    town = (_town_key(middle.town), middle.state)
    like = [
        (same_shop(said, shop["name"], shop["town"]), (_town_key(shop["town"]), shop["state"]) == town, shop)
        for shop in near
    ]
    there = [shop for bought, is_there, shop in like if bought == "yes" and is_there]
    if _kinds(said):  # "Quill Wines" is a whole name, "Quill" can be short for each of them
        there = _of_that_very_name(said, there) or there
    if len(there) == 1:
        return "one", there
    close = [shop for bought, is_there, shop in like if bought == "yes" or (bought == "maybe" and is_there)]
    fits = there or close or [shop for bought, _, shop in like if bought == "maybe"]
    if fits:
        return "like" if len(fits) == 1 else "several", fits
    return "none" if _telling(said, middle.town) else "no_name", []


def _about(how: str, fits: Sequence[Row], said: str, middle: _Middle, kind: str) -> str:
    texts, most = config()["named"], config()["named_shown"]
    shops = "; ".join(_where(shop) for shop in fits[:most])
    if len(fits) > most:
        shops += f"; and {len(fits) - most} more"
    about: str = texts[how].format(
        said=said, shops=shops, count=len(fits), place=middle.name, miles=config()["named_within"]
    )
    if how == "one":
        words = _on_its_page(fits[0]["website"], kind)
        about += " " + (texts["its_page"].format(words=words) if words else texts["no_page"])
    return about


# --- bought there before --------------------------------------------------------------------------------------------


def _bought(con: duckdb.DuckDBPyConnection, near: Iterable[Row]) -> dict[str, tuple[Bought, str | None]]:
    """For each shop, whether the person bought there, and the name under which they noted it."""
    on_record = [
        row["merchant"]
        for row in rows(
            con,
            "SELECT DISTINCT merchant FROM fct_cellar_inventory"
            " WHERE is_current AND merchant IS NOT NULL AND status <> 'cancelled' ORDER BY merchant",
        )
    ]
    said = {
        shop["shop_id"]: {name: same_shop(name, shop["name"], shop["town"]) for name in on_record}
        for shop in near
    }
    fits = {name for one in said.values() for name, bought in one.items() if _FIRST[bought] < 2}
    meant = {
        name: _the_only_one(con, name) for name in fits if any(one[name] == "yes" for one in said.values())
    }
    found: dict[str, tuple[Bought, str | None]] = {}
    for shop_id, one in said.items():
        like = sorted((_FIRST[bought], name) for name, bought in one.items() if _FIRST[bought] < 2)
        if sure := [name for name, only in meant.items() if only == shop_id]:
            found[shop_id] = ("yes", sure[0])
        else:
            found[shop_id] = ("maybe", like[0][1]) if like else ("no name like it on record", None)
    return found


def _the_only_one(con: duckdb.DuckDBPyConnection, noted: str) -> str | None:
    """The one shop in the whole country that can be the noted one. Of several, the only one with the very same name is."""
    longest = max(_telling(noted, None) or plain_words(noted), key=len)
    like = rows(  # a sieve, since comparing names is slow
        con,
        "SELECT shop_id, name, town FROM dim_wine_shops"
        " WHERE contains(regexp_replace(strip_accents(lower(concat(name, town))), '[^a-z0-9]', '', 'g'), ?)",
        [longest[:3]],
    )
    same = [s for s in like if same_shop(noted, s["name"], s["town"]) == "yes"]
    one = _of_that_very_name(noted, same) if len(same) > 1 else same
    return one[0]["shop_id"] if len(one) == 1 else None


def _of_that_very_name(noted: str, shops: Iterable[Row]) -> list[Row]:
    words, branch = _all_words(noted), _branch(noted)
    return [s for s in shops if _all_words(s["name"]) == words and branch <= _branch(s["name"])]


def same_shop(on_record: str, listed: str, town: str | None = None) -> Bought:
    """Whether a shop the person noted is the listed one, by what is left of both names without the words that many
    shops share. A yes needs the same name, and nothing in those words against it; one that is like it is for the
    person to say."""
    mine, theirs = _telling(on_record, town), _telling(listed, town)
    if not mine and not theirs:
        return _by_common_words(on_record, listed, town)
    if not mine or not theirs:
        return "no name like it on record"
    if "".join(mine) == "".join(theirs):
        return "yes" if _agree(on_record, listed) else "maybe"
    if set(mine) < set(theirs) or set(theirs) < set(mine):
        return "maybe"
    alike = fuzz.ratio("".join(mine), "".join(theirs)) >= config()["name_likeness"]
    return "maybe" if alike else "no name like it on record"


def _agree(on_record: str, listed: str) -> bool:
    """Not when what they noted says another kind of shop, or another branch: "Quill Liquors" is not "Quill Market", but it
    can be "Quill Wine & Liquor". Every listed shop sells wine, so that word says nothing against one that has no kind."""
    mine, theirs = _kinds(on_record), _kinds(listed)
    same_kind = mine <= theirs or theirs <= mine if theirs else mine <= {"wine"}
    branch, other = _branch(on_record), _branch(listed)
    return same_kind and (not branch or not other or branch == other)


def _kinds(name: str) -> set[str]:
    return {word.removesuffix("s") for word in plain_words(name)} & set(config()["kind_words"])


def _by_common_words(on_record: str, listed: str, town: str | None) -> Bought:
    """For "The Wine Shop", which can be anywhere, and "Stowe Wines" or "Stowe Wine Shop" in Stowe."""
    in_town = _names_town(on_record, town)
    if _all_words(on_record) == _all_words(listed):
        return "yes" if in_town and _agree(on_record, listed) else "maybe"
    return "maybe" if in_town and _names_town(listed, town) else "no name like it on record"


@lru_cache(maxsize=2**16)  # each noted name is compared with thousands of shops around a city
def _telling(name: str, town: str | None) -> tuple[str, ...]:
    common = {*config()["generic_words"], *(plain_words(town or "") if _names_town(name, town) else [])}
    return tuple(w for w in plain_words(_BRANCH.sub(" ", name)) if w not in common)


def _branch(name: str) -> set[str]:
    return set(_BRANCH.findall(name))


def _all_words(name: str) -> set[str]:
    return set(plain_words(_BRANCH.sub(" ", name))) - {"the", "and"}


def _names_town(name: str, town: str | None) -> bool:
    words = plain_words(town or "")
    return bool(words) and set(words) <= set(plain_words(name))
