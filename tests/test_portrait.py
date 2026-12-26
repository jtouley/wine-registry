"""The portrait of a wine: what stored reviews say of it, counted, never quoted. Every review here is invented."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from wine_registry import contracts, mcp_server, portrait, queries, search, settings, warehouse
from wine_registry.enrichment import corpora, embeddings
from wine_registry.lake import Lake

Row = dict[str, Any]
HOUSE, CHABLIS = "Domaine Quillon", "France → Burgundy → Chablis"
NOW = datetime(2026, 6, 1)
# Producer, year, name, text.
REVIEWS = [
    (HOUSE, 2019, "Chablis", "Racy acidity with lemon and wet stones, no oak at all. Aged on the lees."),
    (HOUSE, 2015, "Chablis", "Rich and full bodied with vanilla."),
    ("Brevet", 2012, "Chablis", "Crisp and tart, lemon and green apple, not oaky."),
    ("Ambler", 2013, "Chablis", "High acidity, a lemon edge, chalky."),
    ("Corriveau", 2014, "Chablis", "Crisp, lemons and flint."),
    ("Delorme", 2016, "Chablis", "Lively, with green apple."),
    ("Eaubonne", 2016, "Chablis", "Crisp apple fruit, unoaked."),
]


def _corpus(lake: Lake, staged: Path) -> None:
    types = contracts.load("dim_reference_wines").columns
    columns = {c: types[c] for c in settings.config("corpora")["staged_columns"]}
    rows = [
        {
            "reference_id": f"winemag:{i}",
            "corpus": "winemag",
            "title": f"{house} {year} {name} (Chablis)",
            "producer": house,
            "vintage": year,
            "variety": "Chardonnay",
            "grapes": ["Chardonnay"],
            "country": "France",
            "region": "Burgundy",
            "appellation_label": "Chablis",
            "note_text": text,
            "text_sha": warehouse._sha256(text.encode()),
        }
        for i, (house, year, name, text) in enumerate(REVIEWS)
    ]
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE corpus ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        for row in rows:
            marks = ", ".join(f"CAST(? AS {columns[c]})" for c in row)
            con.execute(f"INSERT INTO corpus ({', '.join(row)}) VALUES ({marks})", list(row.values()))
        con.execute(f"COPY corpus TO '{staged / 'corpus.parquet'}' (FORMAT parquet)")


def _id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_OID, name))


def _wine(wine: str, producer: str, **said: Any) -> tuple[Row, Row]:
    record = {"record_id": _id(f"r{wine}"), "wine_id": wine, "source": "owner", "recorded_at": NOW}
    stated = {
        "producer": producer,
        "appellation_label": "Chablis",
        "grapes": ["Chardonnay"],
        "colour": "white",
    }
    event = {"event_id": _id(f"e{wine}"), "bottle_id": _id(wine), "event_type": "acquired", "wine_id": wine}
    return record | stated | said, event | {"occurred_at": NOW, "recorded_at": NOW}


@pytest.fixture(scope="module")
def portrait_lake(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Lake]:
    lake = Lake(tmp_path_factory.mktemp("portrait"))
    wines = [_wine("of-the-year", HOUSE, vintage=2019), _wine("later", HOUSE, vintage=2021)]
    wines.append(_wine("unknown", "Nobody", appellation_label="Nowhere At All", grapes=[], vintage=2020))
    lake.append("raw_wine_records", [record for record, _ in wines])
    lake.append("raw_bottle_events", [event for _, event in wines])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(corpora, "stage", _corpus)
        patch.setattr(embeddings, "stage", _no_vectors)
        warehouse.build(lake)
        yield lake


def _no_vectors(lake: Lake, staged: Path, download: bool = False) -> None:
    columns = contracts.load("mart_wine_embeddings").columns
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE e ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        con.execute(f"COPY e TO '{staged / 'embeddings.parquet'}' (FORMAT parquet)")


@pytest.fixture
def on_record(portrait_lake: Lake) -> Iterator[duckdb.DuckDBPyConnection]:
    with warehouse.connect(portrait_lake) as con:
        yield con


def _row(con: duckdb.DuckDBPyConnection, table: str, column: str, value: str) -> Row:
    [row] = queries.rows(con, f"SELECT * FROM {table} WHERE {column} = ?", [value])  # noqa: S608
    return row


@pytest.mark.usefixtures("no_text_model")
def test_a_review_is_kept_as_codes_and_the_keys_it_is_found_by(on_record: duckdb.DuckDBPyConnection):
    row = _row(on_record, "mart_review_words", "reference_id", "winemag:0")
    assert (row["maker_key"], row["core"], row["place_key"]) == ("quillon", ["chablis"], CHABLIS)
    assert {"acidity+", "minerality+", "oak_level-", "taste:lemon", "made:lees"} <= set(row["codes"])


@pytest.mark.usefixtures("no_text_model")
def test_a_wine_of_the_reviewed_year_has_its_own_portrait(on_record: duckdb.DuckDBPyConnection):
    row = _row(on_record, "mart_wine_summaries", "wine_id", "of-the-year")
    assert (row["level"], row["reviews"], row["year_from"], row["year_to"]) == ("year", 1, 2019, 2019)
    assert "made:lees 1" in row["said"] and "taste:vanilla 1" not in row["said"]


@pytest.mark.usefixtures("no_text_model")
def test_another_year_gets_the_kind_and_says_so_and_never_the_other_years(
    on_record: duckdb.DuckDBPyConnection,
):
    row = _row(on_record, "mart_wine_summaries", "wine_id", "later")
    assert (row["level"], row["reviews"]) == ("kind", len(REVIEWS))
    said = portrait.of_wines(on_record, ["later"], rests=True)["later"]
    assert said["of"] == portrait.OF["kind"]
    assert said["typical_of_its_kind"].startswith("high acidity (")
    assert "lemon (" in said["typical_of_its_kind"]
    # One review alone says vanilla: a rare single mention is left out. So is the other side of an axis.
    assert "vanilla" not in said["typical_of_its_kind"] and "soft acidity" not in said["typical_of_its_kind"]
    assert said["rests_on"] == {"level": "kind", "reviews": 7, "years_of_them": "2012-2019"}


@pytest.mark.usefixtures("no_text_model")
def test_a_wine_with_nothing_has_no_portrait(on_record: duckdb.DuckDBPyConnection):
    assert _row(on_record, "mart_wine_summaries", "wine_id", "unknown")["level"] is None
    assert portrait.of_wines(on_record, ["unknown"]) == {}


@pytest.mark.usefixtures("no_text_model")
def test_the_tools_carry_the_portrait(portrait_lake: Lake, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WINE_REGISTRY_LAKE", str(portrait_lake.root))
    found = mcp_server.query_cellar(words="Quillon")
    assert len(found["portraits"]) == 2
    looked = mcp_server.look_up_wine([f"{HOUSE} Chablis 2019"])["labels"][0]
    assert {w["portrait"]["of"] for w in looked["in_the_cellar"]} == {
        portrait.OF["year"],
        portrait.OF["kind"],
    }
    assert looked["wines"][0]["portrait"]["of"] == portrait.OF["year"]
    explained = mcp_server.explain_bottle(_id("later"))
    assert explained["worked_out"]["portrait"]["rests_on"]["level"] == "kind"


@pytest.mark.usefixtures("no_text_model")
def test_many_wines_are_listed_without_portraits(on_record: duckdb.DuckDBPyConnection):
    bottles = [{"wine_id": str(n), "display_name": str(n)} for n in range(portrait.FEW + 1)]
    assert portrait.of_bottles(on_record, bottles) == {}
    answers = [search.find(on_record, f"{HOUSE} Chablis")] * (portrait.FEW + 1)
    for answer in answers:
        for entry in answer["wines"] + answer["in_the_cellar"]:
            entry.pop("portrait", None)
    portrait.add(on_record, answers, [[] for _ in answers])
    assert not any("portrait" in e for a in answers for e in a["in_the_cellar"])


# --- the macro, over rows as mart_review_words holds them -----------------------------------------------------------


def _review(n: int, codes: list[str], **more: Any) -> Row:
    row = {"reference_id": f"winemag:{n}", "maker_key": "quillon", "core": ["vale"], "place_words": ["vale"]}
    row |= {
        "place_key": "Vale",
        "vintage": 2020,
        "colour": "white",
        "grape_id": "chardonnay",
        "has_text": True,
    }
    return row | {"codes": codes} | more


def _subject(**more: Any) -> Row:
    subject = {"subject_id": 1, "maker_key": "quillon", "name": [], "core": ["vale"], "place_words": ["vale"]}
    subject |= {"place_key": "Vale", "at_place": "Vale", "at_country": False, "colour": "white"}
    return subject | {"grapes": ["chardonnay"], "kind_grape": "chardonnay", "vintage": 2020} | more


def _portraits(reviews: list[Row], subject: Row, **enough: int) -> Row:
    rules = settings.config("search")["portrait"]
    if enough:
        rules = rules | {"enough": enough}
    types = contracts.load("mart_review_words").columns
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE reviews ({', '.join(f'{c} {t}' for c, t in types.items())})")
        for row in reviews:
            con.execute(
                f"INSERT INTO reviews ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                list(row.values()),
            )
        con.execute(
            "CREATE TABLE subjects (subject_id INTEGER, maker_key VARCHAR, name VARCHAR[], core VARCHAR[],"
            " place_words VARCHAR[], place_key VARCHAR, at_place VARCHAR, at_country BOOLEAN, colour VARCHAR,"
            " grapes VARCHAR[], kind_grape VARCHAR, vintage INTEGER)"
        )
        con.execute(f"INSERT INTO subjects VALUES ({', '.join('?' * len(subject))})", list(subject.values()))
        [row] = queries.rows(con, portrait.sql("reviews", "subjects", rules))
    return row


def test_a_name_of_maker_and_place_alone_is_the_wine_only_with_its_grape():
    named_after_the_place = [_review(1, ["acidity+"], grape_id="pinot_noir")]
    assert _portraits(named_after_the_place, _subject())["level"] is None
    assert _portraits([_review(1, ["acidity+"])], _subject())["level"] == "year"
    # Nobody stated the grape: then all of the maker's wines there have to agree.
    mixed = [_review(1, ["acidity+"]), _review(2, ["acidity-"], grape_id="pinot_noir", vintage=2018)]
    unsaid = _subject(grapes=[], kind_grape=None)
    assert _portraits(mixed, unsaid)["level"] is None
    assert _portraits(mixed[:1], unsaid)["level"] == "year"


def test_of_a_maker_with_two_colours_only_the_wines_own_counts_and_none_when_it_is_not_known():
    both = [_review(1, ["acidity+"]), _review(2, ["tannin+"], colour="red")]
    assert _portraits(both, _subject())["said"] == ["acidity+ 1"]
    assert _portraits(both, _subject(colour=None))["level"] is None


def test_the_closest_level_with_enough_is_used_alone():
    reviews = [_review(1, ["body+"])]
    others = [_review(n, ["body-"], maker_key="brevet", vintage=2018) for n in range(2, 7)]
    assert _portraits(reviews + others, _subject())["said"] == ["body+ 1"]
    later = _portraits(reviews + others, _subject(vintage=2022))
    assert (later["level"], later["reviews"], later["said"]) == ("kind", 6, ["body- 5"])
    assert _portraits(reviews + others, _subject(vintage=2022), wine=2, kind=99)["level"] is None


def test_what_reviews_disagree_on_is_named():
    reviews = [_review(n, ["body+"]) for n in range(3)] + [_review(n, ["body-"]) for n in range(3, 5)]
    row = _portraits(reviews, _subject())
    assert row["disagrees"] == ["body"]
    said = portrait.worded(row | {"pages": 0}, 2020)
    assert said == {"of": portrait.OF["year"], "reviews": 5, "they_say": "full body (3), light body (2)",
                    "years": "2020", "they_disagree_on": "body"}  # fmt: skip


def test_a_white_is_not_asked_for_its_tannin():
    reviews = [_review(1, ["tannin+", "acidity+"])]
    assert _portraits(reviews, _subject())["said"] == ["acidity+ 1"]
    assert _portraits([_review(1, ["tannin+"], colour="red")], _subject(colour="red"))["said"] == [
        "tannin+ 1"
    ]


def _years_and_kind(taste_of_the_wine: list[str], **more: Any) -> list[Row]:
    """Two reviews of the wine in other years, and eight of others of its kind, one of which says peach."""
    own = [_review(n, taste_of_the_wine, vintage=2014 + n, **more) for n in range(2)]
    others = [_review(n, ["acidity+"], maker_key="brevet") for n in range(2, 10)]
    others[0]["codes"] = ["taste:peach"]
    return own + others


def test_what_other_years_said_more_than_their_kind_sets_the_wine_apart():
    row = _portraits(_years_and_kind(["taste:peach", "made:lees"]), _subject(vintage=2022))
    assert (row["level"], row["apart_level"], row["apart_reviews"]) == ("kind", "wine", 2)
    assert (row["apart_year_from"], row["apart_year_to"]) == (2014, 2015)
    assert row["sets_apart"] == ["made:lees", "taste:peach"]
    said = portrait.worded(row, 2022)
    assert said is not None
    assert said["sets_it_apart"] == {
        "of": portrait.OF["wine"],
        "reviews": 2,
        "years": "2014-2015",
        "words": "lees, peach",
    }
    # What the kind says as often is no mark of the wine, and one review is too few.
    alike = [r | {"codes": ["acidity+"]} for r in _years_and_kind([])]
    assert _portraits(alike, _subject(vintage=2022))["sets_apart"] == []
    assert _portraits(_years_and_kind(["made:lees"])[1:], _subject(vintage=2022))["apart_level"] is None


def test_the_makers_other_wines_speak_only_where_nothing_is_stored_of_the_wine():
    others = _years_and_kind(["made:lees"], core=["vigne"])
    row = _portraits(others, _subject(vintage=2022))
    assert (row["apart_level"], row["sets_apart"]) == ("maker", ["made:lees"])
    said = portrait.worded(row, 2022)
    assert (
        said is not None
        and said["sets_it_apart"]["of"] == "reviews of the maker's other wines there, not of this wine"
    )
    assert _portraits([*others, _review(20, [], vintage=2015)], _subject(vintage=2022))["apart_level"] is None


def test_without_reviews_the_axes_are_said_as_what_they_rest_on():
    wine = {
        "structure_basis": "grape",
        "colour": "white",
        "stated_axes": [],
        "acidity": 4.5,
        "oak_level": 0.0,
    }
    wine |= {"tannin": 0.0, "body": 2.5}
    assert portrait.of_axes(wine) == {
        "of": "typical of its grape, nobody's words on this wine",
        "typical_of_its_kind": "high acidity, little or no oak",
    }
    assert portrait.of_axes(wine | {"stated_axes": ["acidity"]})["on_record"] == "high acidity"
    assert portrait.of_axes(wine | {"structure_basis": "unknown"}) is None
    assert portrait.of_axes({"structure_basis": "grape", "body": 2.5}) is None


def test_tables_of_an_older_version_give_no_portrait_and_no_error():
    with duckdb.connect() as con:
        con.execute("SELECT 1")
        assert portrait.of_wines(_Without(con), ["a"]) == {}
        assert portrait.of_found(_Without(con), [(["winemag:1"], 2020)]) == [None]


class _Without:
    """A connection to tables that lack the two marts, as finished.tables raises it."""

    def __init__(self, con: duckdb.DuckDBPyConnection):
        self.con = con

    def execute(self, *_: object) -> None:
        raise warehouse.WarehouseError("made by another version")
