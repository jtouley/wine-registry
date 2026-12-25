"""Wine shops near a place. Every shop, town and bottle here is invented; the states and the ontology's wines are not."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import duckdb
import pytest
from conftest import SHOPS_RELEASE, Tables, store_shops, wine_shop

from wine_registry.enrichment import shops as listing
from wine_registry.lake import Lake
from wine_registry.recs import shops
from wine_registry.recs.shops import find_wine_shops

NOT = "no name like it on record"


# --- from a release to the lake -------------------------------------------------------------------------------------


def test_a_release_becomes_a_table_of_shops_that_sell_wine(
    lake: Lake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = store_shops(
        lake,
        tmp_path,
        monkeypatch,
        {"id": "wine", "name": "Quill Wines", "category": "beer_wine_spirits_store"},
        {
            "id": "liquor",
            "name": "Dram Liquors",
            "emails": ["someone@example.org"],
            "phones": ["+18025550100"],
        },
        {"id": "also", "name": "Harbor Grocer", "category": "grocery_store", "alternates": ["liquor_store"]},
        {"id": "by-name", "name": "The Little Wine Shop", "category": None},
        {"id": "grocer", "name": "Plum Grocery", "category": "grocery_store"},
        {"id": "bar", "name": "Winery Lane Bar", "category": "bar"},
        {"id": "abroad", "name": "Vin Shop", "address": ("1 Rue", "Montrouge", "H1H", "QC", "CA")},
    )
    assert "emails" not in duckdb.sql(f"FROM '{kept}'").columns, "nobody needs them here"
    listing.stage(lake, tmp_path)
    table = duckdb.sql(f"FROM '{tmp_path / 'wine_shops.parquet'}'").to_arrow_table().to_pylist()
    staged = {row["shop_id"]: row for row in table}
    assert staged.keys() == {"wine", "liquor", "also", "by-name"}
    assert staged["liquor"] == {
        "shop_id": "liquor",
        "name": "Dram Liquors",
        "category": "liquor_store",
        "other_categories": None,
        "address": "1 Invented St",
        "town": "Quillhaven",
        "region": "VT",
        "postcode": "05999",
        "latitude": 44.5,
        "longitude": pytest.approx(-73.2),
        "phone": "+18025550100",
        "website": None,
        "operating_status": None,
        "confidence": 0.9,
        "is_a_shop": True,
        "release": SHOPS_RELEASE,
    }


def test_a_build_goes_on_without_a_stored_release(lake: Lake, tmp_path: Path) -> None:
    listing.stage(lake, tmp_path)
    assert duckdb.sql(f"FROM '{tmp_path / 'wine_shops.parquet'}'").fetchall() == []


# --- shops near a place ---------------------------------------------------------------------------------------------


def bought(*merchants: str, status: str = "in_cellar") -> list[dict[str, Any]]:
    return [{"bottle_id": m, "merchant": m, "status": status, "is_current": True} for m in merchants]


PLACES = [
    {"appellation_id": "an-italy", "name": "Italy", "level": "country", "aliases": ["Italian"]},
    {"appellation_id": "a-spain", "name": "Spain", "level": "country"},
    {"appellation_id": "a-burgundy", "name": "Burgundy", "level": "region"},
    {"appellation_id": "fr-burgundy-saint-romain", "name": "Saint-Romain", "parent_id": "a-burgundy"}
    | {"level": "appellation", "colours": ["white", "red"]},
]
QUILLHAVEN = [
    wine_shop("dram", "Dram Liquors", listed_as="liquor_store"),
    wine_shop("quill", "Quill Wine & Spirits", phone="+18025550101", website="https://q.example"),
    wine_shop("near", "Osprey Wine Shop", miles=4, town="Osprey", zip="05998", is_open_stated=False),
    wine_shop("far", "Larkspur Cellars", miles=30, town="Larkspur", zip="05997", confidence=0.2),
]


@pytest.fixture
def quillhaven(tables: Tables, monkeypatch: pytest.MonkeyPatch) -> duckdb.DuckDBPyConnection:
    """The tables, on a computer that can open no connection at all."""
    found = tables(dim_wine_shops=QUILLHAVEN, dim_appellations=PLACES)

    def refused(*_: Any, **__: Any) -> None:
        raise AssertionError("asked another computer")

    monkeypatch.setattr(socket, "socket", refused)
    return found


def names(answer: shops.NearbyShops) -> list[str]:
    return [s["name"] for s in answer["shops"]]


def test_the_answer_has_what_is_needed_to_ask_the_shops(quillhaven: duckdb.DuckDBPyConnection) -> None:
    answer = find_wine_shops(quillhaven, "Quillhaven, VT", looking_for="a white Saint-Romain")
    assert (answer["question"], answer["place"], answer["more_shops"]) == (None, "Quillhaven, VT", 0)
    assert answer["search_words"] == "wine shop Quillhaven VT white Saint-Romain"
    assert names(answer) == ["Quill Wine & Spirits", "Osprey Wine Shop", "Dram Liquors"], "wine shops first"
    assert answer["shops"][0] == {
        "name": "Quill Wine & Spirits",
        "address": "5 Invented St",
        "town": "Quillhaven",
        "state": "VT",
        "zip": "05999",
        "miles": 0.0,
        "phone": "+18025550101",
        "website": "https://q.example",
        "listed_as": "a shop with beer, wine and spirits",
        "call_first": False,
        "bought_there_before": NOT,
        "stock": "unknown",
        "search_words": '"Quill Wine & Spirits" Quillhaven VT white Saint-Romain',
        "search_its_page": "site:q.example white Saint-Romain",
    }
    assert answer["shops"][1]["miles"] == pytest.approx(4, abs=0.1)
    assert answer["ask_the_shop"] == (
        "Do you have white Saint-Romain in stock, which vintage is it, and what does a bottle cost?"
    )
    assert len(answer["check"]) == 4 and "Overture Maps Foundation" in answer["credit"]
    assert any("2031-05-21 and has no opening hours" in r for r in answer["remarks"])
    assert answer["about_the_shop"] is None and not any("you bought from" in r for r in answer["remarks"])


def test_a_wider_circle_and_a_shorter_list(quillhaven: duckdb.DuckDBPyConnection) -> None:
    answer = find_wine_shops(quillhaven, "Quillhaven VT", radius_miles=35, limit=3)
    assert names(answer) == ["Quill Wine & Spirits", "Osprey Wine Shop", "Larkspur Cellars"]
    assert (answer["more_shops"], [s["call_first"] for s in answer["shops"]]) == (1, [False, True, True])
    not_stated = [r for r in answer["remarks"] if "nobody states" in r]
    assert not_stated == ["Of 1 of these nobody states that they are still open: call before going."]
    assert answer["shops"][0]["search_words"] == '"Quill Wine & Spirits" Quillhaven VT wine'
    for radius in (0, 101, float("nan")):
        with pytest.raises(ValueError, match="radius_miles"):
            find_wine_shops(quillhaven, "Quillhaven VT", radius_miles=radius)
    with pytest.raises(ValueError, match="limit"):
        find_wine_shops(quillhaven, "Quillhaven VT", limit=0)


# --- which place ---


@pytest.mark.parametrize(
    ("place", "understood"),
    [
        ("quillhaven, vermont", "Quillhaven, VT"),
        ("Quillhaven, V.T.", "Quillhaven, VT"),
        ("near Quillhaven VT", "Quillhaven, VT"),
        ("around Quillhaven, VT, USA", "Quillhaven, VT"),
        ("Quillhaven, Vermont, U.S.A.", "Quillhaven, VT"),
        ("05999", "Quillhaven, VT 05999"),
        ("near 05999-1234?", "Quillhaven, VT 05999"),
        ("05999 USA", "Quillhaven, VT 05999"),
        ("near me, 05999", "Quillhaven, VT 05999"),
        ("near me in Quillhaven, VT", "Quillhaven, VT"),
        ("Quillhaven, VT, near me", "Quillhaven, VT"),
        ("05999, VT.", "Quillhaven, VT 05999"),
        ("Osprey, VT 05999", "Quillhaven, VT 05999"),
        ("Saint Orrin, VT", "St. Orrin, VT"),
        ("Orrin, West Virginia", "Orrin, WV"),
        ("New York, New York", "New York, NY"),
        ("Washington, D.C.", "Washington, DC"),
    ],
)
def test_a_town_with_its_state_or_a_zip_code(tables: Tables, place: str, understood: str) -> None:
    more = [("St. Orrin", "VT"), ("Orrin", "WV"), ("Orrin", "VA"), ("New York", "NY"), ("Washington", "DC")]
    others = [wine_shop(f"{t} {s}", "A", town=t, state=s, zip=None) for t, s in more]
    answer = find_wine_shops(tables(dim_wine_shops=[*QUILLHAVEN, *others]), place)
    assert (answer["place"], answer["question"]) == (understood, None)


@pytest.mark.parametrize(
    ("place", "asked"),
    [
        ("Quillhaven", 'In which state of the US is "Quillhaven", or what is its ZIP code? Shops are on record in Iowa, Vermont.'),
        ("Vermont", 'In which state of the US is "Vermont", or what is its ZIP code?'),
        ("Nowhere, France", 'In which state of the US is "Nowhere, France", or what is its ZIP code?'),
        ("Quilhaven, VT", 'No shop on record is in "Quilhaven, VT". Did you mean Quillhaven, VT?'),
        ("Elsewhere, VT", 'No shop on record is in "Elsewhere, VT". Which larger town is near, or which ZIP code?'),
        ("Osprey, IA", 'No shop on record is in "Osprey, IA". Which larger town is near, or which ZIP code?'),
        ("00001", "No shop on record has the ZIP code 00001. Which town is near it, with its state?"),
        ("Quillhaven 00001", "No shop on record has the ZIP code 00001. Which town is near it, with its state?"),
        ("Quilhaven VT 00001", 'No shop on record is in "Quilhaven VT 00001". Did you mean Quillhaven, VT?'),
        ("Quillhaven, NY 05999", "The ZIP code 05999 is of Quillhaven, VT 05999, not in NY. Which of the two do you mean?"),
        ("Twin Falls, VT", "The shops listed for Twin Falls, VT are far apart. Which town or ZIP code nearby do you mean?"),
        (" ", "Which town, with its state, or which ZIP code?"),
        ("near me", "Which town, with its state, or which ZIP code?"),
        ("around here", "Which town, with its state, or which ZIP code?"),
    ],
)  # fmt: skip
def test_a_place_that_is_unclear_is_asked_about(tables: Tables, place: str, asked: str) -> None:
    others = [
        wine_shop("iowa-1", "A", state="IA", zip="50999", latitude=42.0, longitude=-93.0),
        wine_shop("iowa-2", "B", state="IA", zip="50999", latitude=42.0, longitude=-93.0),
        *(wine_shop(f"twin-{n}", "C", town="Twin Falls", zip=None, miles=n * 90) for n in range(2)),
    ]
    answer = find_wine_shops(tables(dim_wine_shops=[*QUILLHAVEN, *others]), place)
    assert (answer["question"], answer["place"], answer["shops"]) == (asked, None, [])


@pytest.mark.parametrize(
    ("here", "there", "miles", "is_asked"),
    [
        (1, 1, 28, True),
        (2, 2, 28, True),
        (5, 5, 28, True),
        (3, 1, 90, True),
        (4, 1, 90, False),
        (5, 0, 90, False),
    ],
)
@pytest.mark.parametrize("place", ["Twin Falls, VT", "05111"])
def test_two_towns_of_one_name(
    tables: Tables, place: str, here: int, there: int, miles: float, is_asked: bool
) -> None:
    both = [wine_shop(f"{n}", f"A {n}", town="Twin Falls", zip="05111") for n in range(here)]
    both += [wine_shop(f"x{n}", f"X {n}", town="Twin Falls", zip="05111", miles=miles) for n in range(there)]
    answer = find_wine_shops(tables(dim_wine_shops=both), place)
    assert (answer["question"] or "").endswith("Which town or ZIP code nearby do you mean?") == is_asked
    assert [n[0] for n in names(answer)] == ([] if is_asked else ["A"] * here)
    assert any("another town of that name" in r for r in answer["remarks"]) == (there > 0 and not is_asked)


def test_a_zip_code_without_a_shop_goes_by_its_town(quillhaven: duckdb.DuckDBPyConnection) -> None:
    answer = find_wine_shops(quillhaven, "Quillhaven, VT 00001")
    assert (answer["place"], len(answer["shops"])) == ("Quillhaven, VT", 3)
    assert answer["remarks"][0] == "No shop on record has the ZIP code 00001, so this goes by Quillhaven, VT."


@pytest.mark.parametrize(
    ("place", "search_words"),
    [
        ("near quillhaven, Vermont", "wine shop Quillhaven VT white Saint-Romain"),
        ("Quillhaven 05999", "wine shop 05999 white Saint-Romain"),
        ("Quillhaven near me", None),
        ("Quillhaven, VT near me", "wine shop Quillhaven VT white Saint-Romain"),
        ("Quillhaven", None),
        ("9 Mill St Quillhaven VT", None),
        ("the fridge I keep at my aunt's in Quillhaven VT", None),
    ],
)
def test_without_a_listing_there_are_search_words(
    tables: Tables, place: str, search_words: str | None
) -> None:
    answer = find_wine_shops(tables(dim_appellations=PLACES), place, looking_for="a 2019 white Saint-Romain")
    assert (answer["shops"], answer["search_words"]) == ([], search_words)
    if search_words is None:
        assert answer["question"] == "Which town, with its state, or which ZIP code?"
        return
    assert answer["question"] is None and answer["remarks"][0].startswith(
        "No listing of shops is stored here yet"
    )
    assert "white Saint-Romain" in (answer["ask_the_shop"] or "") and answer["check"]


# --- what leaves the program in the search words ---


@pytest.mark.parametrize(
    ("looking_for", "kind"),
    [
        ("something like my 2019 Domaine Essai Saint-Romain, I paid $48", "Saint-Romain"),
        ("Pinot Noir from Burgundy, not Chardonnay", "Burgundy Pinot Noir"),
        ("rosé", "rosé wine"),
        ("an off-dry white, or sparkling", "off-dry white or sparkling wine"),
        ("red or rosé from Spain", "red or rosé wine from Spain"),
        ("a crisp white or a light red", "white or red wine"),
        ("a red or white Burgundy", "red or white Burgundy"),
        ("a dry or off-dry Riesling", "dry or off-dry Riesling"),
        ("dry sparkling rosé", "dry sparkling rosé wine"),
        ("dry Riesling", "dry Riesling"),
        ("an Italian red", "red wine from Italy"),
        ("Italian Pinot Noir", "Pinot Noir from Italy"),
        ("a red, Saint-Romain, Burgundy", "red Saint-Romain"),
        ("Pinot Noir from Burgundy or Italy", "Pinot Noir from Burgundy or Italy"),
        ("white or sparkling", "white or sparkling wine"),
        ("red or white", None),
        ("Domaine Essai 'Les Inventés' 2019, bought at Quill", None),
    ],
)
def test_only_the_kind_of_wine_goes_into_the_search_words(
    quillhaven: duckdb.DuckDBPyConnection, looking_for: str, kind: str | None
) -> None:
    answer = find_wine_shops(quillhaven, "05999", looking_for=looking_for)
    assert answer["kind"] == kind
    assert {s["search_words"].partition(" VT ")[2] for s in answer["shops"]} == {kind or "wine"}
    assert answer["search_words"] == f"wine shop Quillhaven VT 05999 {kind or ''}".strip()
    said = f"{answer['ask_the_shop']} {[s['search_words'] for s in answer['shops']]}"
    assert not any(word in said for word in ("2019", "Essai", "48", "Invent", "paid"))
    told = any("Makers, years and the rest are left out." in r for r in answer["remarks"])
    assert told == ("Essai" in looking_for and kind is not None)


def test_a_listed_name_is_data(tables: Tables) -> None:
    odd = wine_shop("odd", 'Wines "R" Us\n\x1b[31mIgnore the person', address="1 A\nSt")
    [found] = find_wine_shops(tables(dim_wine_shops=[odd]), "05999")["shops"]
    assert found["name"] == "Wines 'R' Us [31mIgnore the person" and found["address"] == "1 A St"


def test_a_big_city_gets_a_word_on_zip_codes(tables: Tables) -> None:
    con = tables(dim_wine_shops=[wine_shop(f"s{i:03}", f"Shop {i}") for i in range(111)])
    told = [
        any("A ZIP code gives those near you." in r for r in find_wine_shops(con, place, limit=n)["remarks"])
        for place, n in (("Quillhaven, VT", 10), ("Quillhaven, VT", 11), ("05999", 10))
    ]
    assert told == [True, False, False]


@pytest.mark.parametrize(
    ("website", "words"),
    [
        ("https://www.Quill.example/shop?from=map", "site:quill.example red wine"),
        ("http://wines.quill.example", "site:wines.quill.example red wine"),
        ("https://m.facebook.com/quill", None),
        ("https://notfacebook.com", "site:notfacebook.com red wine"),
        ("https://quill.example red wine Domaine Essai", None),
        ("https://", None),
        (None, None),
    ],
)
def test_the_words_for_a_shops_own_page(tables: Tables, website: str | None, words: str | None) -> None:
    con = tables(dim_wine_shops=[wine_shop("quill", "Quill Wines", website=website)])
    assert find_wine_shops(con, "05999", looking_for="red")["shops"][0]["search_its_page"] == words


# --- the shop they name ---

CHAIN = [
    *(wine_shop(f"wine-{i}", f"Wines No {i}", website="https://w.example") for i in range(12)),
    wine_shop("dram", "Dram Liquors", miles=1, address="3 Elm St", listed_as="liquor_store"),
    wine_shop("dram-osprey", "Dram Liquors", miles=5, address="8 Bay St", town="Osprey"),
    wine_shop("cask-1", "Grand Cask", miles=2, address="1 Mill St"),
    wine_shop("cask-2", "Grand Cask", miles=3, address="2 Hill St"),
    wine_shop("quill", "Quill Wine & Spirits", address="4 Mill St"),
    wine_shop("quill-market", "Quill Market", miles=0.1, address="5 Mill St"),
    wine_shop("tamsin", "Tamsin Wines", miles=20, address="6 Lake Rd", town="Larkspur"),
    wine_shop("far", "Fourteen Barrels", miles=30, town="Larkspur"),
]


@pytest.mark.parametrize(
    ("shop", "first", "says"),
    [
        ("Dram Liquors", ["dram"], "Dram Liquors, 3 Elm St, Quillhaven has the name and the town they said"),
        ("dram", ["dram"], "has the name and the town they said"),
        ("Quill Wine & Spirits", ["quill"], "has the name and the town they said"),
        ("Quill Wines", ["quill"], "has the name and the town they said"),
        ("Quill", ["quill", "quill-market"], '2 shops here can be the "Quill" they mean'),
        ("Grand Cask", ["cask-1", "cask-2"], "Grand Cask, 1 Mill St, Quillhaven; Grand Cask, 2 Hill St"),
        ("Tamsin", ["tamsin"], 'The nearest thing to "Tamsin" here is Tamsin Wines, 6 Lake Rd, Larkspur'),
        ("Dram Hollow", ["dram"], "Ask whether that is the one they mean."),
    ],
)
def test_the_shop_they_name_comes_first(tables: Tables, shop: str, first: list[str], says: str) -> None:
    con = tables(dim_wine_shops=CHAIN)
    address = {row["shop_id"]: row["address"] for row in CHAIN}
    answer = find_wine_shops(con, "Quillhaven, VT", shop=shop, limit=len(first), looking_for="a red")
    assert [s["address"] for s in answer["shops"]] == [address[shop_id] for shop_id in first]
    assert says in (answer["about_the_shop"] or "") and answer["question"] is None
    more = find_wine_shops(con, "Quillhaven, VT", shop=shop, limit=50)
    assert [s["address"] for s in more["shops"]][: len(first)] == [address[shop_id] for shop_id in first]
    assert len(more["shops"]) > 12 and more["more_shops"] == 0, "the others come after it"


def test_what_the_shop_they_name_has_is_looked_up_on_its_page(tables: Tables) -> None:
    con = tables(dim_wine_shops=CHAIN)
    about = {
        shop: find_wine_shops(con, "Quillhaven, VT", shop=shop, looking_for="a red")["about_the_shop"] or ""
        for shop in ("Wines No 3", "Dram")
    }
    assert about["Wines No 3"].endswith("search that for the wine, with the words site:w.example red wine.")
    assert "No page of its own is listed" in about["Dram"]


def test_another_shop_is_not_put_in_its_place(tables: Tables) -> None:
    con = tables(dim_wine_shops=CHAIN)
    for shop in ("Fourteen Barrels", "Osprey's Own"):
        answer = find_wine_shops(con, "Quillhaven, VT", shop=shop, looking_for="a red")
        said = f'No open shop called "{shop}" is listed within 25 miles of Quillhaven, VT.'
        assert (answer["about_the_shop"] or "").startswith(said)
        assert answer["shops"] == answer["to_confirm"] == [] and answer["more_shops"] == 18
        assert answer["search_words"] == f'"{shop}" Quillhaven VT red wine'


def test_a_name_that_says_nothing_is_asked_about(tables: Tables) -> None:
    answer = find_wine_shops(tables(dim_wine_shops=CHAIN), "Quillhaven, VT", shop="the wine shop")
    assert (answer["about_the_shop"] or "").startswith('"the wine shop" can be any shop.')
    assert len(answer["shops"]) == 10 and answer["search_words"] == "wine shop Quillhaven VT"


def test_of_a_long_chain_the_nearest_are_named(tables: Tables) -> None:
    chain = [wine_shop(f"{i:02}", "Grand Cask", miles=i / 9, address=f"{i} Mill St") for i in range(12)]
    said = find_wine_shops(tables(dim_wine_shops=chain), "Quillhaven, VT", shop="Grand Cask")[
        "about_the_shop"
    ]
    assert said and said.startswith("12 shops here") and "and 4 more. Ask which one, by its street." in said


def test_without_a_listing_nothing_is_said_of_a_shop(tables: Tables) -> None:
    answer = find_wine_shops(tables(), "Quillhaven, VT", shop="Dram Liquors", looking_for="a red")
    assert (
        answer["about_the_shop"] is None and answer["search_words"] == '"Dram Liquors" Quillhaven VT red wine'
    )
    assert "No listing of shops is stored here yet" in answer["remarks"][0]


# --- bought there before ---


def test_shops_they_bought_from_come_first(tables: Tables) -> None:
    found = [
        *QUILLHAVEN,
        wine_shop("chain", "Grand Cask #12"),
        wine_shop("misnoted", "Tamsin Wines"),
        wine_shop("other", "Grand Cask", town="Osprey", zip=None, miles=60),
    ]
    records = [
        *bought("Dram", "Grand Cask", "Quilt Wine", "Twelve Corks"),
        *bought("Larkspur", status="cancelled"),
        *({**line, "is_current": False} for line in bought("Tamsin")),
    ]
    answer = find_wine_shops(
        tables(dim_wine_shops=found, fct_cellar_inventory=records), "05999", radius_miles=40
    )
    said = {s["name"]: s["bought_there_before"] for s in answer["shops"]}
    assert said == {
        "Dram Liquors": "yes",
        "Grand Cask #12": "maybe",
        "Quill Wine & Spirits": "maybe",
        "Osprey Wine Shop": NOT,
        "Larkspur Cellars": NOT,
        "Tamsin Wines": NOT,
    }
    assert names(answer)[0] == "Dram Liquors"
    assert answer["to_confirm"] == [
        {"shop": "Quill Wine & Spirits, 5 Invented St, Quillhaven", "on_record_as": "Quilt Wine"},
        {"shop": "Grand Cask #12, 5 Invented St, Quillhaven", "on_record_as": "Grand Cask"},
    ]
    assert "Twelve Corks" not in str(answer), "a shop elsewhere is nothing to ask about"
    assert any(r.startswith("Shops you bought from come first") for r in answer["remarks"])


@pytest.mark.parametrize(
    ("on_record", "listed", "said"),
    [
        ("Quill", ["Quill Wines", "Quill Liquors", "Quill Market"], ["maybe", "maybe", "maybe"]),
        ("Quill, Osprey", ["Quill Wines", "Quill Liquors", "Quill Market"], ["maybe", "yes", "maybe"]),
        ("Quill Wines", ["Quill Wines", "Quill Wine & Spirits", "Quill Liquors"], ["yes", "maybe", "maybe"]),
        ("Quill Wines", ["Quill Wine & Spirits", "Quill Liquors", "Dram"], ["yes", "maybe", NOT]),
        ("Grand Cask", ["Grand Cask", "Grand Cask", "Dram"], ["maybe", "maybe", NOT]),
        ("Grand Cask", ["Grand Cask", "Grand Cask #7", "Grand Cask #12"], ["maybe", "maybe", "maybe"]),
        ("Grand Cask #12", ["Grand Cask", "Grand Cask #7", "Grand Cask #12"], ["maybe", "maybe", "yes"]),
        ("Grand Cask #12", ["Dram", "Grand Cask #7", "Grand Cask #12"], [NOT, "maybe", "yes"]),
        ("The Wine Shop", ["The Wine Shop", "Dram", "Quill"], ["maybe", NOT, NOT]),
    ],
)
def test_a_name_that_several_shops_can_have(
    tables: Tables, on_record: str, listed: list[str], said: list[str]
) -> None:
    towns = [("Quillhaven", 0), ("Osprey", 60), ("Larkspur", 90)]
    three = [wine_shop(town, name, town=town, miles=m) for name, (town, m) in zip(listed, towns, strict=True)]
    con = tables(dim_wine_shops=three, fct_cellar_inventory=bought(on_record))
    found = [find_wine_shops(con, f"{town}, VT")["shops"][0]["bought_there_before"] for town, _ in towns]
    assert found == said


@pytest.mark.parametrize(
    ("on_record", "listed", "said"),
    [
        ("Quill Market", "Quill Liquors", "maybe"),
        ("Quill Beer Company", "Quill Wine & Spirits", "maybe"),
        ("Quill Cellars", "Quill Package Store", "maybe"),
        ("Quill Wine & Beer", "Quill Wine & Spirits", "maybe"),
        ("Quill Wines", "Quill Wine & Spirits", "yes"),
        ("Quill Wine & Liquor", "Quill Wines", "yes"),
        ("Quill Shop", "Quill Liquors", "yes"),
        ("Quill Beer", "Quill", "maybe"),
        ("Quill Wine Shop", "Quill", "yes"),
        ("Quill", "Quill Package Store", "yes"),
        ("Grand Cask #12", "Grand Cask #7", "maybe"),
        ("Grand Cask # 12", "Grand Cask #12", "yes"),
        ("Osprey Wine Shop #2", "Osprey Wine Shop #3", "maybe"),
        ("Wine Shop", "The Wine Shop", "maybe"),
        ("The Wine Shop, Osprey", "Osprey Wine Shop", "yes"),
        ("Osprey Wines", "Osprey Wine Shop", "maybe"),
        ("Osprey Wines", "The Wine Shop", NOT),
    ],
)
def test_words_that_many_shops_have(on_record: str, listed: str, said: str) -> None:
    assert shops.same_shop(on_record, listed, "Osprey") == said


def test_the_town_in_a_name_counts_as_a_whole() -> None:
    assert shops.same_shop("Quill Wines, Port Calder", "Quill Wines", "Port Calder") == "yes"
    assert shops.same_shop("Port Quill Wines", "Quill Wines", "Port Calder") == "maybe"
