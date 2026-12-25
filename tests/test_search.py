"""Finding a wine by its words. Every house, place and wine is invented; the measuring is done by scripts/measure_search.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from types import ModuleType
from typing import Any

import duckdb
import pytest

from wine_registry import contracts, ontology, search, settings
from wine_registry.lake import Lake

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
    outside("Newt's Rest", 2014, "Merlot", "Sorrel Valley", "Merlot", "red"),
    outside("Château Bélisse", 2010, "Blanc-Marais", "Vey", "Bordeaux-style Red Blend", "red"),
]
OUTSIDE += [
    outside(house, 2013, "Cabernet Sauvignon", "Alder Valley", "Cabernet Sauvignon", "red")
    for house in ("Ashdown", "Birchall", "Corvane", "Dunmarsh", "Eskrigg", "Fenwold", "Garrowby")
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
NOW = datetime(2026, 6, 1, 12)
OWN: list[Row] = [
    {
        "wine_id": "tolm-2019",
        "producer": "Bodega Tolmes",
        "cuvee": "Altozano",
        "vintage": 2019,
        "colour": "red",
    },
    {
        "wine_id": "tolm-2020",
        "producer": "Bodega Tolmes",
        "cuvee": "Altozano",
        "vintage": 2020,
        "colour": "red",
    },
]


def table(con: duckdb.DuckDBPyConnection, name: str, rows: list[Row]) -> None:
    con.execute(
        f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in contracts.load(name).columns.items())})"
    )
    for row in rows:
        places = ", ".join("?" * len(row))
        con.execute(f"INSERT INTO {name} ({', '.join(row)}) VALUES ({places})", list(row.values()))


@pytest.fixture
def names(rendered: Callable[[str], str]) -> duckdb.DuckDBPyConnection:
    """The outside wines with the two search tables, made as the models make them."""
    con = duckdb.connect()
    rows = [wine | {"reference_id": f"{wine['corpus']}:{i}"} for i, wine in enumerate(OUTSIDE)]
    table(con, "dim_reference_wines", rows)
    con.execute(
        "CREATE TABLE ontology_names AS SELECT 'alder valley' AS name_norm, 'alder' AS appellation_id"
    )
    con.execute(
        "CREATE TABLE ontology_appellations AS SELECT 'alder' AS appellation_id,"
        " 'Testland → Upper Osmond → Alder Valley' AS hierarchy"
    )
    for name in ("mart_wine_names", "mart_wine_words"):
        sql = (settings.DBT / "models/marts" / f"{name}.sql").read_text()
        con.execute(f"CREATE TABLE {name} AS {rendered(sql)}")
    con.execute("UPDATE mart_wine_words SET producers = 10000 WHERE list_contains(?, word)", [COMMON])
    return con


@pytest.fixture
def find(names: duckdb.DuckDBPyConnection, lake: Lake) -> Find:
    """The search over those wines and a cellar with one bottle left of a wine that was bought in two vintages."""
    said = {"source": "owner", "recorded_at": NOW}
    lake.append("raw_wine_records", [w | said | {"record_id": f"r{i}"} for i, w in enumerate(OWN)])
    table(names, "dim_wines", [])
    table(names, "fct_cellar_inventory", [])
    names.execute(
        "INSERT INTO fct_cellar_inventory (bottle_id, wine_id, status, is_current)"
        " VALUES ('a', 'tolm-2019', 'consumed', true), ('b', 'tolm-2020', 'in_cellar', true)"
    )
    return lambda text, **more: search.find(names, lake, text, **more)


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
    assert (words["ashdown"], words["alder"]) == (1, 8)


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
    assert answer["said"].startswith("One wine fits. The question does not name its producer")
    assert answer["asked"]["vintage"] == 2016
    assert (wine["vintages"], wine["knows_this_vintage"], wine["fit"]) == ("2011-2012, 2014-2016", True, 1.0)
    reviews, ratings = wine["sources"]
    assert (reviews["source"], reviews["collected"], reviews["price_usd_then"]) == (
        "winemag",
        2017,
        "55 to 60",
    )
    assert (ratings["source"], ratings["grapes"], ratings["abv"]) == ("xwines", ["Merlot", "Malbec"], "14.5")
    assert reviews["price_usd_then_of_this_vintage"] is None
    assert find("parallax 2009")["wines"][0]["knows_this_vintage"] is False
    assert find("parallax", vintage=2012)["wines"][0]["sources"][0]["price_usd_then_of_this_vintage"] == "60"


def test_a_hit_whose_producer_was_not_asked_for_says_so(find: Find):
    [wine] = find("parallax")["wines"]
    assert (
        wine["check"]
        == "Its producer is Rodell Stone, which the question does not say in full: compare it with the label."
    )
    assert find("rodell stone parallax")["wines"][0]["check"] is None
    assert find("rodel stone paralax")["wines"][0]["read_as"] == {"rodel": "rodell", "paralax": "parallax"}


# --- not finding ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["Ostrander Kvist Bacchus", "Weingut Pfalzhof Kirchberg Riesling 2019", "", "750 ml"]
)
def test_nothing_is_said_to_be_found_when_nothing_fits(find: Find, text: str):
    answer = find(text)
    assert (answer["wines"], answer["in_the_cellar"], answer["other_wines_like_it"]) == ([], [], [])
    assert answer["said"].startswith("No stored wine fits.")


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
    assert (
        red["check"]
        == "Its producer is Domaine Arsène Quillon, which the question does not say in full: compare it with the label."
    )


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
    answer = find("tolmes altozano 2020")
    assert [(w["wine_id"], w["is_this_vintage"], w["bottles_here"]) for w in answer["in_the_cellar"]] == [
        ("tolm-2019", False, 0),
        ("tolm-2020", True, 1),
    ]
    assert answer["wines"] == [] and answer["said"] == "One wine fits."


# --- the measuring --------------------------------------------------------------------------------------------------


def test_what_is_measured_leaves_out_the_wines_that_are_taken_away(
    names: duckdb.DuckDBPyConnection,
    lake: Lake,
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
    there = {"query": "parallax", "form": "name", "ids": ["winemag:0"]}
    con = measure.without(lake, gone)
    assert "ashdown" not in search.known_words(con)
    absent, present = measure.measured(con, {"absent_producer": [asked], "present": [there]})
    assert (absent["found"], present["first"], present["among the first five"]) == (False, True, True)


def test_the_interval_of_a_share(script: Callable[[str], ModuleType]):
    wilson = script("measure_search").wilson
    assert wilson(50, 100) == pytest.approx((0.404, 0.596), abs=0.001)
    assert wilson(0, 100) == pytest.approx((0.0, 0.037), abs=0.001)
