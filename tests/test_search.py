"""Finding a wine by its words. Every house, place and wine is invented; the measuring is done by scripts/measure_search.py."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from types import ModuleType
from typing import Any

import duckdb
import pytest
from conftest import made

from wine_registry import ontology, search

Row = dict[str, Any]
Find = Callable[..., Row]

HOUSE = "Rodell Stone"


def outside(producer: str, year: int, name: str, place: str, grape: str, colour: str, **more: Any) -> Row:
    """A wine as the reviews have it, with its title "<producer> <year> <name> (<place>)"."""
    title = f"{producer} {year} {name} ({place})"
    row = {
        "corpus": "winemag",
        "title": title,
        "producer": producer,
        "vintage": year,
        "appellation_label": place,
    }
    return (
        row
        | {"variety": grape, "grape_id": ontology.grape_id(grape), "colour": colour, "country": "Testland"}
        | more
    )


OUTSIDE = [
    # One wine under three headings, in two sources.
    outside(HOUSE, 2011, "Parallax Red Meritage", "Alder Valley", "Meritage", "red", price_usd=55.0),
    outside(HOUSE, 2012, "Parallax Meritage Red", "Alder Valley", "Meritage", "red", price_usd=60.0),
    {"corpus": "xwines", "title": "Parallax Meritage", "producer": HOUSE, "vintages": [2014, 2015, 2016]}
    | {"appellation_label": "Alder Valley", "grapes": ["Merlot", "Malbec"], "colour": "red", "abv": 14.5},
    outside(HOUSE, 2012, "Chardonnay", "Alder Valley", "Chardonnay", "white"),
    # The vineyard that a white was bought from: in red from a house of nearly the same name, in white from another.
    outside("Domaine Arsène Quillon", 2012, "Val-Tessin 'Sous la Tour'", "Côte de Vey", "Pinot Noir", "red"),
    outside("Maison Brastel", 2013, "Val-Tessin 'Sous la Tour'", "Côte de Vey", "Chardonnay", "white"),
    # One wine whose name has the grape in one heading and not in the other, and another of the same place.
    outside("Tarn Hollow", 2014, "Sorrel Valley", "Sorrel Valley", "Cabernet Sauvignon", "red"),
    outside("Tarn Hollow", 2015, "Cabernet Sauvignon", "Sorrel Valley", "Cabernet Sauvignon", "red"),
    outside("Tarn Hollow", 2015, "Merlot", "Sorrel Valley", "Merlot", "red"),
    outside("Newt's Rest", 2014, "Merlot", "Sorrel Valley", "Merlot", "red"),
    outside("Château Bélisse", 2010, "Blanc-Marais", "Vey", "Bordeaux-style Red Blend", "red"),
]
OUTSIDE += [
    outside(house, 2013, "Cabernet Sauvignon", "Alder Valley", "Cabernet Sauvignon", "red")
    for house in ("Ashdown", "Birchall", "Corvane", "Dunmarsh", "Eskrigg", "Fenwold", "Garrowby")
]
OUTSIDE += [
    outside("Eskrigg", 2013, "Cabernet Sauvignon", "Sorrel Valley", "Cabernet Sauvignon", "red"),
    outside("Garrowby Cellars", 2013, "Cabernet Sauvignon", "Upper Osmond", "Cabernet Sauvignon", "red"),
]
# Wines that are nearly another one: by a number, a letter, a colour, a grape, or by having no name of their own.
OUTSIDE += [
    outside("Corvane", 2012, "Bin 7 Shiraz", "Alder Valley", "Shiraz", "red", price_usd=12.0),
    outside("Corvane", 2013, "Bin 9 Shiraz", "Alder Valley", "Shiraz", "red", price_usd=300.0),
    outside("Corvane", 2013, "Cuvée A Shiraz", "Alder Valley", "Shiraz", "red"),
    outside("Fenwold", 2014, "Grenache Blanc", "Alder Valley", "Grenache Blanc", "white"),
    outside("Garrowby", 2014, "White Zinfandel", "Alder Valley", "Zinfandel", "rose"),
    outside("Ilmarsh", 2014, "Red", "Sorrel Valley", "Red Blend", "red"),
    outside("Ilmarsh", 2015, "Osterley Hill Red", "Sorrel Valley", "Merlot", "red"),
    outside("Ilmarsh", 2016, "Osterley Hill White", "Sorrel Valley", "Chardonnay", "white"),
    outside("Jorvane", 2014, "Sorrel", "Sorrel", "Merlot", "red"),
    outside("Mendro", 2015, "Halvard", "Alder Valley", "Merlot", "red"),
    outside("Mendro", 2015, "Halvard", "Alder Valley", "Syrah", "red"),
    outside("Norbeck Valley", 2015, "Merlot", "Osmond", "Merlot", "red"),
    {
        "corpus": "xwines",
        "title": "Mendro Estate Malbec (Upper Terrace)",
        "producer": "Mendro",
        "vintages": [2016],
    },
    {"corpus": "xwines", "title": "Mendro Estate Malbec", "producer": "Mendro", "vintages": [2016]},
    outside("Pravdin", 2015, "Красный", "Osmond", "Merlot", "red"),
    outside("Pravdin", 2015, "Чёрный", "Osmond", "Merlot", "red"),
    outside("Oxter 7", 2015, "Reserve 7", "Osmond", "Merlot", "red"),
    outside("Oxter 7", 2015, "Block 4-2", "Osmond", "Merlot", "red"),
    outside("J. Lunmere", 2014, "Merlot Reserve", "Osmond", "Merlot", "red"),
    {"corpus": "xwines", "title": "Kestwick Solera", "producer": "Kestwick", "vintages": [2014]},
]
# Words that so many houses use that they tell little; in these few wines they would tell much.
COMMON = [
    "blend",
    "red",
    "valley",
    "cabernet",
    "sauvignon",
    "merlot",
    "chardonnay",
    "riesling",
    "vineyard",
    "sous",
    "la",
]
OWN: Row = {"producer": "Bodega Tolmes", "cuvee": "Altozano", "colour": "red", "grapes": ["tempranillo"]}


@pytest.fixture
def names(
    tables: Callable[..., duckdb.DuckDBPyConnection], rendered: Callable[[str], str]
) -> duckdb.DuckDBPyConnection:
    """The outside wines with the two search tables, made as the models make them, and one bottle left of a wine that was
    bought in two vintages."""
    con = tables(
        dim_reference_wines=[w | {"reference_id": f"{w['corpus']}:{i}"} for i, w in enumerate(OUTSIDE)],
        dim_appellations=[{"appellation_id": "alder", "hierarchy": "Testland → Upper Osmond → Alder Valley"}],
        dim_wines=[
            OWN | {"wine_id": f"tolm-{year}", "vintage": year, "appellation_id": "alder"}
            for year in (2019, 2020)
        ]
        + [
            {"wine_id": "unread", "producer": "Unknown producer", "cuvee": "Nº 5", "is_nv": True},
            {"wine_id": "block-2", "producer": "Bodega Ferrol", "cuvee": "Block 2", "vintage": 2018},
            {"wine_id": "no-name", "producer": "Bodega Ferrol", "vintage": 2017},
            {"wine_id": "usual", "producer": "Bodega Ferrol", "cuvee": "Solana", "vintage": 2016}
            | {"usual_grapes": ["tempranillo", "garnacha"]},
        ],
        mart_cellar_current=[OWN | {"wine_id": "nowhere", "cuvee": "Risco", "appellation": "Peña Alta"}] * 2,
        fct_cellar_inventory=[
            {"bottle_id": "a", "wine_id": "tolm-2019", "status": "consumed", "is_current": True},
            {"bottle_id": "b", "wine_id": "tolm-2020", "status": "in_cellar", "is_current": True},
        ],
    )
    con.execute(
        "CREATE TABLE ontology_names AS SELECT 'alder valley' AS name_norm, 'alder' AS appellation_id"
    )
    con.execute(
        "CREATE TABLE ontology_appellations AS SELECT 'alder' AS appellation_id, 'Testland' AS country,"
        " 'Testland → Upper Osmond → Alder Valley' AS hierarchy, ['red', 'white'] AS colours"
    )
    con.execute("CREATE TABLE int_appellation_bases AS SELECT 'alder' AS appellation_id, 'alder' AS base_id")
    con.execute(
        "CREATE TABLE int_variety_grapes AS SELECT DISTINCT variety, false AS is_blend, [variety] AS words"
        " FROM dim_reference_wines"
    )
    con.execute("CREATE TABLE corpus AS FROM dim_reference_wines")
    con.execute(
        "CREATE TABLE int_outside_wines AS SELECT reference_id, colour AS wine_colour, grape_id FROM dim_reference_wines"
    )
    made(
        con,
        rendered,
        *("int_named_places", "int_outside_labels", "int_outside_titles"),
        *("int_outside_names", "mart_wine_names", "int_outside_name_words", "mart_wine_words"),
    )
    con.execute("UPDATE mart_wine_words SET producers = 10000 WHERE list_contains(?, word)", [COMMON])
    return con


@pytest.mark.parametrize(
    ("title", "vintage", "name"),
    [
        ("Rodell Stone 2015 Estate Merlot (Alder Valley)", 2015, "Estate Merlot"),
        ("Rodell Stone Estate 2015 Merlot 2015 (Alder Valley)", 2015, "Estate  Merlot 2015"),  # the first
        ("Rodell Stone 2015", 2015, None),
        ("Rodell Stone 20155 Lot 12015", 2015, "20155 Lot 12015"),  # no year
        ("Rodell Stone 2015-16 Merlot", 2015, "-16 Merlot"),
        ("Rodell Stone NV Brut", None, "Brut"),
        ("Rodell Stone NV  Brut 2015", 2015, "Brut 2015"),
        ("Rodell Stone Brut NV", None, "Brut"),
        ("Rodell Stone NVidia Brut", None, "NVidia Brut"),
        ("Rodell Stone Block 1910", None, "Block 1910"),
        ("Brut", 2015, "Brut"),
    ],
)
def test_the_year_is_taken_off_a_title_once_and_only_where_it_is_one(
    rendered: Callable[..., str], title: str, vintage: int | None, name: str | None
):
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE corpus AS SELECT 'x' AS reference_id, $title AS title, $producer AS producer, NULL AS note_text,"
        " $vintage::INTEGER AS vintage, NULL::INTEGER[] AS vintages, 'Merlot' AS variety, 'Testland' AS country,"
        " NULL::VARCHAR AS region, 'Alder Valley' AS appellation_label",
        {"title": title, "vintage": vintage, "producer": HOUSE},
    )
    [row] = made(con, rendered, "int_outside_labels")
    assert row["wine_name"] == name


@pytest.fixture
def find(names: duckdb.DuckDBPyConnection) -> Find:
    return partial(search.find, names)


def found(answer: Row) -> list[tuple[str, str]]:
    return [(w["producer"], w["name"]) for w in answer["wines"]]


# --- the tables -----------------------------------------------------------------------------------------------------


def test_the_years_and_sources_of_one_wine_are_one_row(names: duckdb.DuckDBPyConnection):
    rows = (
        names.sql("FROM mart_wine_names WHERE list_contains(name_words, 'parallax')")
        .to_arrow_table()
        .to_pylist()
    )
    by_place = {row["place"]: (row["vintages"], len(row["reference_ids"])) for row in rows}
    assert by_place == {"Alder Valley": ([2011, 2012, 2014, 2015, 2016], 3)}
    assert rows[0]["name"] == "Parallax Red Meritage"


def test_a_word_with_an_apostrophe_is_there_with_and_without_it(names: duckdb.DuckDBPyConnection):
    words = dict(names.sql("SELECT word, producers FROM mart_wine_words").fetchall())
    assert {"newt", "newts", "rest"} <= words.keys()
    assert (words["ashdown"], words["alder"]) == (1, 9)
    # The letters that the mark sets apart, as in "l'Orme", are no words; a number and a letter alone are.
    assert {"7", "9", "a", "j"} <= words.keys() and "s" not in words


# --- finding --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "parallax blend 2016",  # a brand without its house
        "Rodell Stone Parallax",
        "rodel stone paralax",  # misspelt
        "RodellStone parallax",  # run together
        "paral lax rodell stone",  # apart
        "Rodell Stone Paralla",  # cut off
        "parallax upper osmond",  # the region its valley lies in
        "2016 PARALLAX red wine Alder Valley 750 ml Alc. 14.5% by vol. Contains sulfites",
    ],
)
def test_a_wine_is_found_however_it_is_written(find: Find, text: str):
    assert found(find(text))[0] == (HOUSE, "Parallax Red Meritage")


def test_accents_and_apostrophes_do_not_matter(find: Find):
    assert found(find("chateau belisse blanc marais")) == [("Château Bélisse", "Blanc-Marais")]
    assert (
        found(find("newts rest merlot")) == found(find("Newt’s Rest Merlot")) == [("Newt's Rest", "Merlot")]
    )


def test_the_answer_says_what_each_source_knows_and_how_old_it_is(find: Find):
    answer = find("parallax 2016")
    [wine] = answer["wines"]
    assert answer["asked"]["vintage"] == 2016
    assert (wine["vintages"], wine["fit"]) == ("2011-2012, 2014-2016", 1.0)
    reviews, ratings = wine["sources"]
    assert (reviews["source"], reviews["collected"], reviews["price_usd_then"]) == (
        "winemag",
        2017,
        "55 to 60",
    )
    assert (ratings["source"], ratings["grapes"], ratings["abv"]) == ("xwines", ["Merlot", "Malbec"], "14.5")
    assert reviews["price_usd_then_of_this_vintage"] is None
    assert find("parallax", vintage=2012)["wines"][0]["sources"][0]["price_usd_then_of_this_vintage"] == "60"


@pytest.mark.parametrize(
    "text, sure",
    [
        ("rodell stone parallax meritage 2016", "same wine and year"),
        ("rodell stone parallax meritage 2009", "same wine, other years"),
        ("rodell stone parallax meritage", "same wine, no year asked"),
    ],
)
def test_the_answer_says_whether_it_is_the_same_wine_and_year(find: Find, text: str, sure: str):
    answer = find(text)
    assert (answer["wines"][0]["how_sure"], answer["wines"][0]["check"]) == (sure, None)
    assert answer["said"].startswith("A wine here has the maker and the name asked for")


@pytest.mark.parametrize(
    "text, check",
    [
        ("parallax meritage 2016", "its producer is Rodell Stone, which the question does not say in full"),
        (
            "rodell stone parallax 2016",
            "its name is Parallax Red Meritage, which the question does not say in full",
        ),
        ("rodel stone parallax meritage 2016", "rodel was read as rodell"),
        ("rodell stone parallax meritage dry 2016", "it does not have dry in its name"),
    ],
)
def test_a_wine_that_is_only_alike_comes_with_what_to_ask(find: Find, text: str, check: str):
    answer = find(text)
    assert answer["wines"][0]["how_sure"] == "only alike"
    assert answer["wines"][0]["check"] == check
    assert answer["said"].startswith("Only wines that are alike")


def test_the_grape_may_be_cut_short_and_the_place_left_out_of_the_same_wine(find: Find):
    [wine] = find("fenwold cab 2013")["wines"]
    assert (wine["producer"], wine["how_sure"]) == ("Fenwold", "same wine and year")
    assert find("chateau belisse blanc-marais 2010")["wines"][0]["how_sure"] == "same wine and year"


def test_one_wine_under_a_wider_and_a_narrower_place_is_no_doubt(find: Find):
    answer = find("Garrowby Cabernet Sauvignon 2013")
    assert {(w["place"], w["how_sure"]) for w in answer["wines"]} == {
        ("Alder Valley", "same wine and year"),
        ("Upper Osmond", "same wine and year"),
    }


def test_a_heading_without_the_grape_is_no_other_wine(find: Find):
    answer = find("tarn hollow cabernet sauvignon sorrel valley 2015")
    assert {(w["name"], w["check"]) for w in answer["wines"]} == {
        ("Sorrel Valley", None),
        ("Cabernet Sauvignon", None),
    }
    [merlot] = find("tarn hollow merlot 2015")["wines"]
    assert (merlot["name"], merlot["how_sure"]) == ("Merlot", "same wine and year")


def test_two_wines_of_one_name_are_told_apart_by_the_person(find: Find):
    answer = find("Eskrigg Cabernet Sauvignon 2013")
    assert {(w["place"], w["how_sure"]) for w in answer["wines"]} == {
        ("Alder Valley", "only alike"),
        ("Sorrel Valley", "only alike"),
    }
    assert "from another place or in another colour" in answer["wines"][0]["check"]
    first = find("Eskrigg Cabernet Sauvignon Sorrel Valley 2013")["wines"][0]
    assert (first["place"], first["how_sure"]) == ("Sorrel Valley", "same wine and year")


def test_the_labels_of_a_shelf_are_answered_each_as_if_alone(names: duckdb.DuckDBPyConnection, find: Find):
    labels: list[Row] = [
        {"text": "rodell stone parallax meritage 2016"},
        {"text": "newts rest merlot", "vintage": 2014},
        {"text": "750 ml"},
        {"text": "Domaine Quillon Val-Tessin Sous la Tour", "colour": "white"},
    ]
    together = search.find_each(names, labels, limit=2)
    assert together == [find(**label, limit=2) for label in labels]
    assert [len(answer["wines"]) for answer in together] == [1, 1, 0, 0]
    assert search.find_each(names, []) == []


# --- nearly the same wine -------------------------------------------------------------------------------------------


def test_wines_that_differ_by_a_number_or_a_letter_are_never_one(find: Find):
    [nine] = find("Corvane Bin 9 Shiraz")["wines"]
    assert (nine["name"], nine["how_sure"]) == ("Bin 9 Shiraz", "same wine, no year asked")
    assert (nine["vintages"], nine["sources"][0]["price_usd_then"]) == ("2013", "300")
    for text in ("Corvane Bin 8 Shiraz", "Corvane Cuvée C Shiraz 2013", "Corvane Bin 79 Shiraz 2013"):
        assert find(text)["wines"] == []
    assert {w["how_sure"] for w in find("corvane shiraz 2013")["wines"]} == {"only alike"}


@pytest.mark.parametrize(
    "asked, how_sure, check",
    [
        ("Oxter 7 Reserve 7 2015", "same wine and year", None),
        ("Reserve 7, Oxter 7 2015", "same wine and year", None),
        ("Oxter 7 Reserve 2015", "only alike", "its numbers and letters are 7 7, and the question's 7"),
        ("Oxter 7 Block 4-2 2015", "same wine and year", None),
        (
            "Oxter 7 Block 2-4 2015",
            "only alike",
            "its numbers and letters are 7 4 2, and the question's 7 2 4",
        ),
    ],
)
def test_a_number_that_is_there_twice_or_in_another_order_is_another_number(
    find: Find, asked: str, how_sure: str, check: str | None
):
    [wine] = find(asked)["wines"]
    assert (wine["how_sure"], wine["check"]) == (how_sure, check)


def test_what_stands_in_brackets_and_is_no_place_is_part_of_the_name(find: Find):
    wines = {w["name"]: w["check"] for w in find("Mendro Estate Malbec 2016")["wines"]}
    assert wines == {
        "Estate Malbec": None,
        "Estate Malbec (Upper Terrace)": "its name is Estate Malbec (Upper Terrace), which the question does not say in full",
    }


def test_names_in_letters_that_are_not_compared_stay_two_wines_and_say_so(find: Find):
    wines = find("Pravdin Merlot 2015")["wines"]
    assert {(w["name"], w["check"]) for w in wines} == {
        (name, f"its name is {name}, and only Latin letters were compared") for name in ("Красный", "Чёрный")
    }


def test_a_number_of_the_cellars_own_wines_counts_too(find: Find):
    [own] = find("bodega ferrol block 2 2018")["in_the_cellar"]
    assert (own["wine_id"], own["how_sure"]) == ("block-2", "same wine and year")
    assert find("bodega ferrol block 4 2018")["in_the_cellar"] == []


def test_the_usual_grape_of_a_place_helps_to_find_a_wine_and_never_settles_it(find: Find):
    answer = find("bodega ferrol solana tempranillo 2016")
    [own] = answer["in_the_cellar"]
    assert "take it for that one and say so" in answer["said"], "theirs, so nobody goes to a shop to find out"
    assert (own["wine_id"], own["how_sure"]) == ("usual", "only alike")
    assert own["check"] == "nobody stated its grape, and Tempranillo is only usual in its place"
    [own] = find("bodega ferrol solana 2016")["in_the_cellar"]
    assert (own["how_sure"], own["check"]) == ("same wine and year", None)
    stated = find("bodega tolmes altozano tempranillo 2020")["in_the_cellar"][0]
    assert (stated["wine_id"], stated["how_sure"]) == ("tolm-2020", "same wine and year")


@pytest.mark.parametrize(
    "text, check",
    [
        ("Fenwold Grenache 2014", "its name is Grenache Blanc, which the question does not say in full"),
        ("Garrowby Zinfandel 2014", "it is rose, which the question does not say"),
        (
            "Ilmarsh Osterley Hill 2015",
            "its name is Osterley Hill Red, which the question does not say in full",
        ),
        ("Ilmarsh 2014", "the question names only the producer"),
        ("Jorvane 2014", "the question names only the producer"),
        ("Kestwick Solera blanco 2014", "its colour is not known here"),
        ("Mendro Halvard Merlot 2015", "the sources give it different grapes: Merlot, Syrah"),
        ("Norbeck Merlot 2015", "its producer is Norbeck Valley, which the question does not say in full"),
        (
            "Lunmere Merlot Reserve 2014",
            "its producer is J. Lunmere, which the question does not say in full",
        ),
        ("Fenwold Grenache Blanc 2012 2014", "it does not have 2012 2014 in its name"),
    ],
)
def test_what_may_be_another_wine_is_only_alike(find: Find, text: str, check: str):
    wine = find(text)["wines"][0]
    assert wine["how_sure"] == "only alike" and check in wine["check"]


@pytest.mark.parametrize(
    "text, more",
    [
        ("Fenwold Grenache Blanc 2014", {}),
        ("Garrowby White Zinfandel 2014", {}),
        ("Ilmarsh Red 2014", {}),
        ("Jorvane Merlot Sorrel 2014", {}),
        ("Kestwick Solera 2014", {}),
        ("J. Lunmere Merlot Reserve 2014", {}),
        ("Ilmarsh Osterley Hill 2016", {"colour": "white"}),
    ],
)
def test_what_is_said_in_full_is_the_same_wine(find: Find, text: str, more: Row):
    assert find(text, **more)["wines"][0]["how_sure"] == "same wine and year"


def test_a_colour_asked_for_beside_the_words_must_be_known(find: Find):
    [wine] = find("Kestwick Solera 2014", colour="white")["wines"]
    assert (wine["how_sure"], wine["check"]) == ("only alike", "its colour is not known here")


def test_a_red_and_a_white_of_one_name_are_two_wines(find: Find):
    [red], [white] = (find("Ilmarsh Osterley Hill", colour=c)["wines"] for c in ("red", "white"))
    assert [(w["colour"], w["vintages"]) for w in (red, white)] == [("red", "2015"), ("white", "2016")]


def test_two_colours_in_the_words_speak_against_every_wine(find: Find):
    assert find("Ilmarsh Halt rouge blanc")["wines"] == []
    assert find("Fenwold Cabernet Sauvignon rouge blanc")["wines"] == []


def test_of_two_years_none_is_taken_for_the_vintage(find: Find):
    assert find("Fenwold Grenache Blanc 2012 2014")["asked"]["vintage"] is None
    assert find("Since 1978. Fenwold Grenache Blanc 2014")["wines"][0]["how_sure"] == "same wine and year"
    assert find("Fenwold Grenache Blanc 2012", vintage=2014)["asked"]["vintage"] == 2014


def test_a_word_with_a_number_is_never_misspelt(find: Find):
    assert find("Kvist 20147", vintage=2014)["asked"]["words"] == ["kvist", "20147"]
    known = {"lot12": 1, "20146": 1, "kvist": 1}
    asked = search.understood("lot11 20147 kvists", known)
    assert [dict(w.readings) for w in asked.words][:2] == [{}, {}]
    assert "kvist" in asked.words[2].readings


@pytest.mark.parametrize(
    "text",
    [
        "Alc. 14,5% vol 2014 J. Lunmere Merlot Reserve",
        "J. Lunmere Merlot Reserve Alc. 14,5% vol 2014",
        "ABV 14.5% 2014 J. Lunmere Merlot Reserve",
        "J. Lunmere Merlot Reserve 2014 14.5% Alc./Vol. 750ml",
        "J. Lunmere Merlot Reserve 2014 Alc. by Vol. 13 %",
        "2 bottles of J. Lunmere Merlot Reserve 2014 $24.99",
    ],
)
def test_the_strength_the_price_and_the_size_are_no_words_of_the_name(find: Find, text: str):
    answer = find(text)
    assert answer["wines"][0]["how_sure"] == "same wine and year"
    assert (
        answer["asked"]["words"] == ["j", "lunmere", "merlot", "reserve"]
        and answer["asked"]["vintage"] == 2014
    )


# --- what is asked --------------------------------------------------------------------------------------------------


def test_too_much_at_once_is_refused_in_a_sentence(names: duckdb.DuckDBPyConnection):
    with pytest.raises(ValueError, match="At most 40 labels can be looked up at once, and these are 41"):
        search.find_each(names, [{"text": "kvist"}] * 41)
    with pytest.raises(ValueError, match="The text of label 2 is longer than 300 letters"):
        search.find_each(names, [{"text": "kvist"}, {"text": "kvist " * 60}])
    assert search.find_each(names, [{"text": "k" * 300}])[0]["wines"] == []


def test_what_is_typed_never_becomes_part_of_a_statement(names: duckdb.DuckDBPyConnection):
    class Listening:
        def __init__(self) -> None:
            self.said: list[str] = []

        def execute(self, sql: str, *more: Any) -> Any:
            self.said.append(sql)
            return names.execute(sql, *more)

    con = Listening()
    text = "rodell stone parallax meritage'); DROP TABLE mart_wine_names; --"
    [answer] = search.find_each(con, [{"text": text, "colour": "red' OR 'a' = 'a"}])  # type: ignore[arg-type]
    assert answer["asked"]["words"][:3] == ["rodell", "stone", "parallax"]
    assert con.said and not any("parallax" in sql.lower() or "drop" in sql.lower() for sql in con.said)
    assert not any("red'" in sql for sql in con.said)


def test_a_name_in_another_script_is_asked_for_in_latin_letters(find: Find):
    answer = find("Квист Мерло 2014")
    assert answer["wines"] == [] and answer["said"].startswith("Names are compared in Latin letters only.")


# --- not finding ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Ostrander Kvist Bacchus", "Weingut Pfalzhof Kirchberg Riesling 2019"])
def test_nothing_is_said_to_be_found_when_nothing_fits(find: Find, text: str):
    answer = find(text)
    assert (answer["wines"], answer["in_the_cellar"], answer["other_wines_like_it"]) == ([], [], [])
    assert answer["said"].startswith("No stored wine fits.")
    assert (
        "Search the web yourself next, by the wine's name and year only, and ask the person last."
        in answer["said"]
    )
    assert "that shop's own site goes first" in answer["said"]


@pytest.mark.parametrize("text", ["", "750 ml", "2016"])
def test_words_that_name_no_wine_are_no_reason_to_search_the_web(find: Find, text: str):
    answer = find(text)
    assert (answer["wines"], answer["in_the_cellar"], answer["other_wines_like_it"]) == ([], [], [])
    assert answer["said"].startswith("These words name no wine.")


@pytest.mark.parametrize(
    "text, more",
    [
        ("Domaine Quillon Père & Fils Val-Tessin Sous la Tour 2023", {"colour": "white"}),
        ("Domaine Quillon Père & Fils Val-Tessin Sous la Tour blanc", {}),
    ],
)
def test_the_same_vineyard_in_another_colour_is_named_but_its_facts_are_not_given(
    find: Find, text: str, more: Row
):
    answer = find(text, **more)
    assert answer["wines"] == [] and answer["said"].startswith("No stored wine fits.")
    red = answer["other_wines_like_it"][0]
    assert red.keys() == {"producer", "name", "place", "colour", "why_not"}
    assert (red["producer"], red["colour"]) == ("Domaine Arsène Quillon", "red")
    assert "It is red, and the wine asked for is not." in red["why_not"]
    assert "ask whether that is one house" in red["why_not"]


def test_a_house_of_nearly_the_same_name_is_asked_about_and_not_taken_for_it(find: Find):
    answer = find("Domaine Quillon Père & Fils Val-Tessin Sous la Tour rouge")
    assert answer["wines"] == []
    assert "ask whether that is one house" in answer["other_wines_like_it"][0]["why_not"]
    # Said without the rest of the name it may be the house, and the answer says what to compare.
    [red] = find("quillon val-tessin sous la tour rouge")["wines"]
    assert red["how_sure"] == "only alike" and "its producer is Domaine Arsène Quillon" in red["check"]


def test_another_wine_of_the_house_is_not_the_wine(find: Find):
    answer = find("Newt's Rest Osterley Vineyard Merlot")
    assert answer["wines"] == []
    assert (
        answer["other_wines_like_it"][0]["why_not"] == "Newt's Rest is known, but not with osterley vineyard."
    )


def test_a_grape_the_wine_is_not_made_of_speaks_against_it(find: Find):
    answer = find("newts rest syrah")
    assert answer["wines"] == [] and "another grape" in answer["other_wines_like_it"][0]["why_not"]


def test_a_grape_may_be_cut_short(find: Find):
    assert found(find("rodell stone chard")) == [(HOUSE, "Chardonnay")]


def test_a_colour_in_the_name_of_a_wine_is_no_colour(find: Find):
    assert found(find("belisse blanc-marais", colour="red")) == [("Château Bélisse", "Blanc-Marais")]
    assert find("belisse blanc-marais", colour="white")["wines"] == []


def test_words_that_fit_many_houses_name_no_wine(find: Find):
    answer = find("alder valley cabernet")
    assert answer["said"].startswith("These words fit wines of many producers")
    assert answer["wines"] == answer["other_wines_like_it"] == []


# --- the cellar -----------------------------------------------------------------------------------------------------


def test_the_wines_of_the_cellar_are_found_with_what_is_left_of_them(find: Find):
    answer = find("bodega tolmes altozano 2020")
    assert [(w["wine_id"], w["how_sure"], w["bottles_here"]) for w in answer["in_the_cellar"]] == [
        ("tolm-2020", "same wine and year", 1),
        ("tolm-2019", "same wine, other years", 0),
    ]
    assert answer["wines"] == []


def test_of_equally_good_wines_the_one_that_is_still_there_goes_first(find: Find):
    answer = find("bodega tolmes altozano")
    assert [(w["wine_id"], w["bottles_here"]) for w in answer["in_the_cellar"]] == [
        ("tolm-2020", 1),
        ("tolm-2019", 0),
    ]


def test_the_same_question_has_the_same_answer_every_time(names: duckdb.DuckDBPyConnection, find: Find):
    questions = (
        "tolmes altozano",
        "ferrol",
        "corvane shiraz",
        "mendro estate malbec",
        "ilmarsh osterley hill",
    )
    first = [find(question) for question in questions]
    assert all(len(a["in_the_cellar"]) > 1 or len(a["wines"]) > 1 for a in first)
    assert [find(question) for question in questions] == first
    for table in (
        "dim_wines",
        "mart_wine_names",
        "mart_wine_words",
    ):  # nor does it hang on how a build wrote them
        names.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM {table} ORDER BY rowid DESC")
    assert [find(question) for question in questions] == first


def test_a_wine_of_the_cellar_is_found_once_also_when_its_place_is_unknown(find: Find):
    [wine] = find("tolmes risco peña alta")["in_the_cellar"]
    assert (wine["wine_id"], wine["place"], wine["vintage"]) == ("nowhere", "Peña Alta", "undated")


def test_a_wine_whose_producer_nobody_knows_has_none(find: Find):
    assert find("unknown producer")["in_the_cellar"] == []
    [wine] = find("nº 5")["in_the_cellar"]
    assert (wine["wine_id"], wine["check"]) == ("unread", "its producer is not known here")


def test_a_wine_recorded_without_a_name_is_not_what_the_house_alone_asks_for(find: Find):
    of_that_year = next(w for w in find("Ferrol 2017")["in_the_cellar"] if w["wine_id"] == "no-name")
    assert (of_that_year["how_sure"], of_that_year["check"]) == (
        "only alike",
        "the question names only the producer",
    )


# --- the measuring --------------------------------------------------------------------------------------------------


def test_what_is_measured_leaves_out_the_wines_that_are_taken_away(
    names: duckdb.DuckDBPyConnection,
    script: Callable[[str], ModuleType],
    monkeypatch: pytest.MonkeyPatch,
):
    measure = script("measure_search")
    for name in ("mart_wine_names", "mart_wine_words"):
        names.execute(f"ALTER TABLE {name} RENAME TO {name}_all")
        names.execute(f"CREATE VIEW {name} AS FROM {name}_all")
    monkeypatch.setattr(measure.warehouse, "connect", lambda _: names)
    gone = [
        i
        for (i,) in names.sql(
            "SELECT reference_id FROM dim_reference_wines WHERE producer = 'Ashdown'"
        ).fetchall()
    ]
    asked = {"query": "ashdown cabernet", "form": "producer, grape", "ids": gone}
    parallax = ["winemag:0", "winemag:1", "xwines:2"]
    there = {"query": "parallax", "form": "name", "ids": parallax}
    con = measure.without(None, gone)
    assert "ashdown" not in search.known_words(con)
    absent, present = measure.measured(con, {"absent_producer": [asked], "present": [there]})
    assert (absent["found"], present["first"], present["among the first five"]) == (False, True, True)
    assert (present["as the same wine"], present["wrongly as the same wine"]) == (False, False)
    # A row with the years of another wine as well is no right answer.
    [merged] = measure.measured(con, {"present": [there | {"ids": parallax[:2]}]})
    assert (merged["first"], merged["first, with another wine in its row"]) == (False, True)


def test_the_interval_of_a_share(script: Callable[[str], ModuleType]):
    wilson = script("measure_search").wilson
    assert wilson(50, 100) == pytest.approx((0.404, 0.596), abs=0.001)
    assert wilson(0, 100) == pytest.approx((0.0, 0.037), abs=0.001)
