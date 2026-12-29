"""The portrait of a wine: what stored reviews say of it, counted, never quoted. Every review here is invented."""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import duckdb
import pytest
from conftest import FakeHub, Tables, made
from covenant.ask import Query

from wine_registry import (
    builds,
    contracts,
    finished,
    mcp_server,
    ontology,
    portrait,
    queries,
    search,
    settings,
    warehouse,
)
from wine_registry.enrichment import corpora, embeddings
from wine_registry.lake import HubError, Lake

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
    # The maker's own two reviews are not among the kind's.
    assert (row["level"], row["reviews"]) == ("kind", len(REVIEWS) - 2)
    said = portrait.of_wines(on_record, ["later"])["later"]
    assert said["of"] == portrait.OF["kind"]
    assert said["typical_of_its_kind"].startswith("high acidity, ")
    assert "lemon" in said["typical_of_its_kind"] and "(" not in said["typical_of_its_kind"]
    # One review alone says vanilla: a rare single mention is left out. So is the other side of an axis.
    assert "vanilla" not in said["typical_of_its_kind"] and "soft acidity" not in said["typical_of_its_kind"]
    assert (said["reviews"], said["years"]) == (5, "2012-2016")
    counted = portrait.of_wines(on_record, ["later"], counts=True)["later"]
    assert counted["typical_of_its_kind"].startswith("high acidity (")


@pytest.mark.usefixtures("no_text_model")
def test_a_wine_with_nothing_has_no_portrait(on_record: duckdb.DuckDBPyConnection):
    assert _row(on_record, "mart_wine_summaries", "wine_id", "unknown")["level"] is None
    assert portrait.of_wines(on_record, ["unknown"]) == {}


@pytest.mark.usefixtures("no_text_model")
def test_the_tools_carry_the_portrait(portrait_lake: Lake, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WINE_REGISTRY_LAKE", str(portrait_lake.root))
    found = mcp_server.query_cellar(words="Quillon")
    assert {b["portrait"]["of"] for b in found["bottles"]} == {
        "reviews of this very wine, of this year",
        portrait.OF["kind"],
    }
    looked = mcp_server.look_up_wine([f"{HOUSE} Chablis 2019"])["labels"][0]
    of_the_year = "reviews of this very wine, of this year"
    assert {w["portrait"]["of"] for w in looked["in_the_cellar"]} == {of_the_year, portrait.OF["kind"]}
    assert looked["wines"][0]["portrait"]["of"] == of_the_year
    explained = mcp_server.explain_bottle(_id("later"))
    assert "high acidity (" in explained["worked_out"]["portrait"]["typical_of_its_kind"]


@pytest.mark.usefixtures("no_text_model")
def test_many_wines_are_listed_without_portraits(on_record: duckdb.DuckDBPyConnection):
    bottles = [{"wine_id": str(n), "display_name": str(n)} for n in range(portrait.FEW + 1)]
    assert portrait.on_bottles(on_record, bottles) == bottles
    answers = [search.find(on_record, f"{HOUSE} Chablis")] * (portrait.FEW + 1)
    for answer in answers:
        for entry in answer["wines"] + answer["in_the_cellar"]:
            entry.pop("portrait", None)
    portrait.add(on_record, answers, [[([], None) for _ in a["wines"]] for a in answers])
    assert not any("portrait" in e for a in answers for e in a["in_the_cellar"])


@pytest.fixture
def elsewhere(portrait_lake: Lake, hub: FakeHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lake:
    """A computer that has the address of the dataset and the installed program, and no dbt files."""
    lakes = [Lake(tmp_path / name) for name in ("home", "elsewhere")]
    shutil.copytree(portrait_lake.root, lakes[0].root)
    lakes[1].root.mkdir()
    for lake in lakes:
        (lake.root / ".remote.json").write_text('{"dataset": "someone/cellar"}')
    lakes[0].push("Sync")
    monkeypatch.setattr(settings, "DBT", tmp_path / "nowhere")
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", -1.0)
    return lakes[1]


def _of_the_found(lake: Lake) -> Row | None:
    with finished.tables(lake) as reading:
        portrait_of_it: Row | None = search.find(reading.con, f"{HOUSE} Chablis 2019")["wines"][0].get(
            "portrait"
        )
    return portrait_of_it


@pytest.mark.usefixtures("no_text_model")
def test_a_computer_that_only_asks_gets_the_query_with_the_tables(elsewhere: Lake, hub: FakeHub):
    said = _of_the_found(elsewhere)
    assert said and said["of"] == "reviews of this very wine, of this year"
    name = f"warehouse/queries/{portrait.QUERY}.json"
    assert name in hub.asked
    hub.asked.clear()
    assert _of_the_found(elsewhere) == said and name not in hub.asked, "it is kept"
    shutil.rmtree(elsewhere.root / ".build")
    hub.at(hub.sha)[name] = hub.files[name] + b" "
    with pytest.raises(HubError, match="did not arrive as the dataset's manifest"):
        _of_the_found(elsewhere)


@pytest.mark.usefixtures("no_text_model")
def test_a_dataset_of_the_version_before_answers_without_the_portrait_of_a_found_wine(
    elsewhere: Lake, hub: FakeHub
):
    manifest = json.loads(hub.files["manifest.json"])
    del manifest["outputs"]
    hub.at(hub.sha)["manifest.json"] = json.dumps(manifest).encode()
    assert _of_the_found(elsewhere) is None
    with finished.tables(elsewhere) as reading:
        assert portrait.of_wines(reading.con, ["of-the-year"])["of-the-year"]["reviews"] == 1


def test_tables_that_do_not_fit_the_query_give_no_portrait_and_say_so(
    asked: Query, tables: Tables, caplog: pytest.LogCaptureFixture
):
    con = tables(mart_review_words=[_review(1, ["body+"])])
    assert asked.folder
    warehouse.add_queries(con, {portrait.QUERY: asked.folder})
    found = [(["winemag:1"], 2020)]
    assert portrait.of_found(con, found) == [
        {
            "of": "reviews of this very wine, of this year",
            "reviews": 1,
            "they_say": "full body",
            "years": "2020",
        }
    ]
    con.execute("ALTER TABLE mart_review_words ALTER vintage TYPE BIGINT")
    assert portrait.of_found(con, found) == [None]
    assert "They are of two builds" in caplog.text


# --- the build's own query, over rows as mart_review_words holds them ------------------------------------------------


def _review(n: int, codes: list[str], **more: Any) -> Row:
    row = {"reference_id": f"winemag:{n}", "maker_key": "quillon", "core": ["vale"], "place_words": ["vale"]}
    row |= {
        "place_key": "Vale",
        "vintage": 2020,
        "colour": "white",
        "grape_id": "chardonnay",
        "has_text": True,
        "house_name": "quillon",
        "house_kind": [],
    }
    return row | {"codes": codes} | more


def _subject(**more: Any) -> Row:
    subject = {"subject_id": "1", "maker_key": "quillon", "name": [], "core": ["vale"]}
    subject |= {"place_words": ["vale"], "place_key": "Vale", "at_place": "Vale", "at_country": False}
    subject |= {"colour": "white", "house_name": "quillon", "house_kind": []}
    return subject | {"grapes": ["chardonnay"], "kind_grape": "chardonnay", "vintage": 2020} | more


def _fill(con: duckdb.DuckDBPyConnection, table: str, types: Mapping[str, str], rows: list[Row]) -> None:
    con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {t}' for c, t in types.items())})")
    for row in rows:
        marks = ", ".join("?" * len(row))
        con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})", list(row.values()))


@pytest.fixture
def asked(portrait_lake: Lake) -> Query:
    """The query as the build wrote it, which the app asks with."""
    with builds.in_use(portrait_lake) as build:
        assert build
        return Query.open(build.folder, portrait.QUERY)


type Portraits = Callable[[list[Row], Row], Row]


@pytest.fixture
def portraits(asked: Query) -> Portraits:
    """The portrait of a wine, from these reviews alone."""

    def ask(reviews: list[Row], subject: Row) -> Row:
        with duckdb.connect() as con:
            _fill(con, "mart_review_words", contracts.load("mart_review_words").columns, reviews)
            [row] = asked.ask({portrait.SUBJECTS: [subject]}, con=con, relations=portrait.relations(asked))
        return row

    return ask


@pytest.fixture
def by_the_models(asked: Query, rendered: Callable[..., str]) -> Callable[..., Row]:
    """The same from the models that the query is made of, for what it can't be asked: pages, and other settings."""

    def ask(reviews: list[Row], subject: Row, pages: Sequence[Row] = (), **others: Any) -> Row:
        rows = {portrait.SUBJECTS: [subject], "int_review_words": reviews, "int_page_evidence": [*pages]}
        with duckdb.connect() as con:
            for name, one in asked.inputs.items():
                _fill(con, name, one.columns, rows[name])
            settled = partial(rendered, portrait=settings.config("search")["portrait"] | others)
            [row] = made(con, settled, *asked.steps)
        return row

    return ask


def test_a_name_of_maker_and_place_alone_is_the_wine_only_with_its_grape(portraits: Portraits):
    named_after_the_place = [_review(1, ["acidity+"], grape_id="pinot_noir")]
    assert portraits(named_after_the_place, _subject())["level"] is None
    assert portraits([_review(1, ["acidity+"])], _subject())["level"] == "year"
    # Nobody stated the grape: then all of the maker's wines there have to agree.
    mixed = [_review(1, ["acidity+"]), _review(2, ["acidity-"], grape_id="pinot_noir", vintage=2018)]
    unsaid = _subject(grapes=[], kind_grape=None)
    assert portraits(mixed, unsaid)["level"] is None
    assert portraits(mixed[:1], unsaid)["level"] == "year"


def test_of_a_maker_with_two_colours_only_the_wines_own_counts_and_none_when_it_is_not_known(
    portraits: Portraits,
):
    both = [_review(1, ["acidity+"]), _review(2, ["tannin+"], colour="red")]
    assert portraits(both, _subject())["said"] == ["acidity+ 1"]
    assert portraits(both, _subject(colour=None))["level"] is None


def test_the_closest_level_with_enough_is_used_alone(portraits: Portraits, by_the_models: Callable[..., Row]):
    reviews = [_review(1, ["body+"])]
    others = [_review(n, ["body-"], maker_key="brevet", vintage=2018) for n in range(2, 7)]
    assert portraits(reviews + others, _subject())["said"] == ["body+ 1"]
    later = portraits(reviews + others, _subject(vintage=2022))
    assert (later["level"], later["reviews"], later["said"]) == ("kind", 5, ["body- 5"])
    enough = {"year": 1, "wine": 2, "maker": None, "kind": 99}
    assert by_the_models(reviews + others, _subject(vintage=2022), enough=enough)["level"] is None


def test_what_reviews_disagree_on_is_named(portraits: Portraits):
    reviews = [_review(n, ["body+"]) for n in range(3)] + [_review(n, ["body-"]) for n in range(3, 5)]
    row = portraits(reviews, _subject())
    assert row["disagrees"] == ["body"]
    assert row["said"] == []  # neither end is typical of what they disagree on
    assert portrait.worded(row, 2020) == {
        "of": "reviews of this very wine, of this year",
        "reviews": 5,
        "years": "2020",
        "they_disagree_on": "body",
    }


def test_a_white_is_not_asked_for_its_tannin(portraits: Portraits):
    reviews = [_review(1, ["tannin+", "acidity+"])]
    assert portraits(reviews, _subject())["said"] == ["acidity+ 1"]
    assert portraits([_review(1, ["tannin+"], colour="red")], _subject(colour="red"))["said"] == ["tannin+ 1"]


def _years_and_kind(taste_of_the_wine: list[str], **more: Any) -> list[Row]:
    """Two reviews of the wine in other years, and eight of others of its kind, one of which says peach."""
    own = [_review(n, taste_of_the_wine, vintage=2014 + n, **more) for n in range(2)]
    others = [_review(n, ["acidity+"], maker_key="brevet") for n in range(2, 10)]
    others[0]["codes"] = ["taste:peach"]
    return own + others


def test_what_other_years_said_more_than_their_kind_sets_the_wine_apart(portraits: Portraits):
    row = portraits(_years_and_kind(["taste:peach", "made:lees"]), _subject(vintage=2022))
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
    assert portraits(alike, _subject(vintage=2022))["sets_apart"] == []
    assert portraits(_years_and_kind(["made:lees"])[1:], _subject(vintage=2022))["apart_level"] is None


def test_the_makers_other_wines_speak_only_where_nothing_is_stored_of_the_wine(
    portraits: Portraits, by_the_models: Callable[..., Row]
):
    others = _years_and_kind(["made:lees"], core=["vigne"])
    row = portraits(others, _subject(vintage=2022))
    assert (row["apart_level"], row["sets_apart"]) == ("maker", ["made:lees"])
    said = portrait.worded(row, 2022)
    assert (
        said is not None
        and said["sets_it_apart"]["of"] == "reviews of the maker's other wines there, not of this wine"
    )
    assert portraits([*others, _review(20, [], vintage=2015)], _subject(vintage=2022))["apart_level"] is None
    # Nor where a page is, though a page sets no wine apart itself.
    page = {"subject_id": "1", "source_id": "p", "level": "year", "vintage": 2022, "codes": ["made:lees"]}
    assert by_the_models(others, _subject(vintage=2022))["apart_level"] == "maker"
    told = by_the_models(others, _subject(vintage=2022), [page])
    assert (told["level"], told["pages"], told["apart_level"]) == ("year", 1, None)


def _many(*sets: tuple[int, list[str]], **more: Any) -> list[Row]:
    """So many reviews with these codes, then so many with those, all of one wine of one year."""
    codes = [codes for count, codes in sets for _ in range(count)]
    return [_review(n, c, **more) for n, c in enumerate(codes)]


def test_typical_is_often_said(portraits: Portraits):
    # An end of an axis: a third of all, and two thirds of those that speak of it.
    third = portraits(_many((3, ["body+"]), (6, [])), _subject())
    assert third["said"] == ["body+ 3"]
    assert portraits(_many((2, ["body+"]), (7, [])), _subject())["said"] == []
    # Speakers: 6 of 10 say one end; the other end is too rare among all reviews for them to disagree.
    torn = portraits(_many((6, ["body+"]), (3, ["body-"]), (31, [])), _subject())
    assert (torn["said"], torn["disagrees"]) == ([], [])
    # A word: a tenth of all reviews, and two.
    words = portraits(_many((2, ["taste:lemon"]), (18, [])), _subject())
    assert words["said"] == ["taste:lemon 2"]
    assert portraits(_many((2, ["taste:lemon"]), (19, [])), _subject())["said"] == []
    assert portraits(_many((1, ["taste:lemon"]), (4, [])), _subject())["said"] == []
    assert portraits(_many((1, ["taste:lemon", "body+"])), _subject())["said"] == [
        "body+ 1",
        "taste:lemon 1",
    ]


def test_they_disagree_only_when_both_ends_are_heard(portraits: Portraits):
    split = portraits(_many((2, ["body+"]), (2, ["body-"]), (16, [])), _subject())
    assert (split["said"], split["disagrees"]) == ([], ["body"])
    assert portraits(_many((2, ["body+"]), (2, ["body-"]), (17, [])), _subject())["disagrees"] == []
    # The smaller end is under a third of those that speak: the larger is typical, and nobody disagrees.
    lopsided = portraits(_many((7, ["body+"]), (3, ["body-"])), _subject())
    assert (lopsided["said"], lopsided["disagrees"]) == (["body+ 7"], [])


def test_the_kind_is_of_other_makers_and_only_of_its_grape_colour_and_place(portraits: Portraits):
    own = _many((5, ["body+"]), vintage=2015)
    assert portraits(own, _subject(vintage=2021))["level"] is None
    others = [_review(n, ["body-"], maker_key="brevet") for n in range(10, 15)]
    assert portraits(own + others, _subject(vintage=2021))["said"] == ["body- 5"]
    for wrong in ({"colour": "red"}, {"grape_id": "aligote"}, {"place_key": "Elsewhere"}):
        assert portraits([r | wrong for r in others], _subject(vintage=2021))["level"] is None


def test_a_cru_is_never_the_wine_of_the_village(portraits: Portraits):
    cru = _review(1, ["acidity+"], core=["cru", "premier", "vale"])
    village = _review(2, ["acidity-"])
    assert portraits([cru], _subject())["level"] is None
    assert portraits([village], _subject(core=["cru", "premier", "vale"]))["level"] is None
    assert portraits([cru], _subject(core=["cru", "premier", "vale"]))["level"] == "year"
    # The same when the wine has a name of its own, which one side writes without the cru.
    # The same when the wine has a name of its own and only the place says the cru.
    placed = _subject(name=["tests"], core=["cru", "premier", "tests", "vale"])
    assert portraits([_review(1, ["acidity+"], core=["tests", "vale"])], placed)["level"] is None
    assert (
        portraits([_review(1, ["acidity+"], core=["cru", "premier", "tests", "vale"])], placed)["level"]
        == "year"
    )


def test_a_name_and_a_grape_guard_each_match(portraits: Portraits):
    pinot = [_review(1, ["acidity+"], core=["tests", "vale"], grape_id="pinot_noir")]
    named = _subject(name=["tests"], core=["tests", "vale"])
    assert portraits(pinot, named)["level"] is None
    # The name alone finds it, though the source puts it at another depth of the place.
    deeper = _review(1, ["acidity+"], core=["tests"])
    assert portraits([deeper], named)["level"] == "year"
    assert portraits([deeper | {"place_key": "Elsewhere"}], named)["level"] is None
    assert portraits([deeper | {"place_key": None}], named | {"at_place": "Vale"})["level"] == "year"


def test_the_makers_other_wines_are_of_the_grape_and_the_apart_kind_is_without_the_maker(
    portraits: Portraits,
):
    others = _years_and_kind(["made:lees"], core=["vigne"], grape_id="aligote")
    assert portraits(others, _subject(vintage=2022))["apart_level"] is None
    # With the maker's own reviews in the kind, the word would be common there.
    own = _years_and_kind(["made:lees"]) + [_review(n, ["made:lees"], core=["vigne"]) for n in range(20, 40)]
    assert portraits(own, _subject(vintage=2022))["sets_apart"] == ["made:lees"]


def test_a_word_sets_a_wine_apart_only_when_clearly_more_said_than_by_the_kind(portraits: Portraits):
    own = [_review(n, ["taste:lemon"], vintage=2014 + n) for n in range(2)]
    others = [_review(n, ["taste:lemon"] if n < 7 else [], maker_key="brevet") for n in range(2, 12)]
    assert portraits(own + others, _subject(vintage=2022))["sets_apart"] == []


def test_another_house_of_one_name_is_not_the_house(portraits: Portraits):
    maison = _review(1, ["acidity+"], house_kind=["maison"])
    chateau = _review(2, ["acidity-"], house_kind=["chateau"])
    domaine = _subject(house_kind=["domaine"])
    assert portraits([maison, chateau], domaine)["level"] is None
    assert portraits([maison], domaine)["level"] is None
    assert portraits([_review(1, ["acidity+"], house_name="michel jean")], domaine)["level"] is None
    # A source that leaves the word out means the same house; the wine's own spelling goes first.
    plain = _review(3, ["body+"])
    assert portraits([maison, plain], domaine)["said"] == ["body+ 1"]
    own = _review(4, ["body-"], house_kind=["domaine"])
    assert portraits([plain, own], domaine)["said"] == ["body- 1"]
    assert portraits([maison, chateau, plain], _subject())["said"] == ["body+ 1"]
    assert portraits([maison, chateau], _subject())["level"] is None


def test_a_wine_without_a_year_has_its_own_reviews_and_no_years(portraits: Portraits):
    own = _many((3, ["body+"]), vintage=None)
    row = portraits(own, _subject(vintage=None))
    assert row["level"] == "year"
    assert portrait.worded(row, None) == {
        "of": "reviews of this wine that name no year",
        "reviews": 3,
        "they_say": "full body",
    }
    dated = _years_and_kind(["made:lees"])
    said = portrait.worded(portraits(dated, _subject(vintage=None)), None)
    assert said is not None and said["sets_it_apart"]["of"] == "reviews of this wine, whatever the year"


@pytest.mark.parametrize(
    ("reviews", "pages", "unyeared", "vintage", "of"),
    [
        (0, 1, 1, 2020, "pages of this wine that name no year"),
        (0, 1, 1, None, "pages of this wine that name no year"),
        (0, 1, 0, 2020, "pages of this very wine, of this year"),
        (2, 1, 0, 2020, "reviews and pages of this very wine, of this year"),
        (
            2,
            1,
            1,
            2020,
            "reviews and pages of this very wine, of this year; pages that name no year among them: 1",
        ),
    ],
)
def test_pages_are_told_apart_from_reviews(
    reviews: int, pages: int, unyeared: int, vintage: int | None, of: str
):
    row = {
        "level": "year",
        "reviews": reviews,
        "pages": pages,
        "pages_without_year": unyeared,
        "said": [],
        "disagrees": [],
    }
    said = portrait.worded(row, vintage)
    assert said is not None and said["of"] == of
    assert (said.get("reviews"), said.get("pages")) == (reviews or None, pages)


@pytest.mark.usefixtures("no_text_model")
def test_wines_that_get_none_do_not_count_against_the_few(on_record: duckdb.DuckDBPyConnection):
    answer = search.find(on_record, f"{HOUSE} Chablis 2019")
    nothing = [{"how_sure": "only alike"} for _ in range(portrait.FEW)]
    wines = [dict(w) for w in answer["wines"]]
    for wine in [*wines, *answer["in_the_cellar"]]:
        wine.pop("portrait", None)
    asked = answer | {"wines": wines + nothing}
    portrait.add(on_record, [asked], [[(["winemag:0"], 2019) for _ in wines] + [([], None) for _ in nothing]])
    assert all("portrait" in w for w in [*wines, *answer["in_the_cellar"]])


def test_a_colour_or_a_place_is_not_a_taste(rendered: Callable[[str], str], tmp_path: Path):
    ontology.stage(Lake(tmp_path / "lake"), tmp_path)
    texts = [
        "This rosé is crisp.",
        "A lovely rose wine from Oak Knoll, near Clos de Tart and Chalk Hill.",
        "Scents of roses and rose petal.",
    ]
    with duckdb.connect() as con:
        for name in (
            *("taxonomy_terms", "taxonomy_words", "taxonomy_negation"),
            *("ontology_label_words", "ontology_grape_names"),
        ):
            con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{tmp_path / name}.parquet')")
        con.execute("CREATE TABLE corpus (reference_id INTEGER, note_text VARCHAR)")
        con.executemany("INSERT INTO corpus VALUES (?, ?)", list(enumerate(texts)))
        rows = made(
            con,
            rendered,
            "int_tasting_terms",
            "int_listed_words",
            "int_word_lists",
            "int_review_texts",
            "int_review_terms",
            "int_review_term_codes",
            "int_review_sayings",
            "int_review_codes",
        )
    codes = {int(row["reference_id"]): row["codes"] for row in rows}
    assert codes == {0: ["acidity+"], 2: ["aromatic_spice+", "taste:rose"]}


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
