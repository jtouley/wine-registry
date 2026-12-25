import json
import re
import tempfile
from datetime import date

import pytest

from wine_registry import contracts, queries, settings


def bottle(n: int, **fields):
    base = {
        "bottle_id": f"bottle-{n}",
        "wine_id": f"wine-{n}",
        "display_name": f"Wine {n}",
        "status": "in_cellar",
    }
    return (
        base
        | {
            "grapes": [],
            "usual_grapes": [],
            "is_sparkling": False,
            "provenance_risk": None,
            "needs_review": False,
        }
        | fields
    )


CELLAR = [
    bottle(
        1,
        region="Burgundy",
        country="France",
        appellation="Chablis",
        colour="white",
        usual_grapes=["chardonnay"],
    )
    | {
        "purchase_price_usd": 40.0,
        "storage_unit": "basement_fridge_1",
        "drink_status": "PEAK",
        "vintage": 2020,
        "drink_by_is_estimate": False,
    },
    bottle(2, region="Piedmont", country="Italy", appellation="Barolo", colour="red", grapes=["nebbiolo"])
    | {"purchase_price_usd": 60.0, "drink_status": "HOLD", "vintage": 2021, "drink_by_is_estimate": True},
    bottle(3, region="Rhône", country="France", colour="red", grapes=["syrah"], drink_status="DRINK_SOON"),
]


@pytest.fixture
def con(tables):
    queue = [
        {"bottle_id": b["bottle_id"], "queue_position": n, "urgency_tier": "HOLD", "reason": "because"}
        | {"drink_by_is_estimate": b.get("drink_by_is_estimate")}
        for n, b in enumerate(reversed(CELLAR), 1)
    ]
    return tables(mart_cellar_current=CELLAR, mart_drink_now=queue)


def ids(found):
    return [r["bottle_id"] for r in found]


def test_no_filter_returns_every_bottle(con):
    assert ids(queries.query_cellar(con)) == ["bottle-1", "bottle-2", "bottle-3"]


def test_filters_combine_and_ignore_case_and_accents(con):
    assert ids(queries.query_cellar(con, region="rhone")) == ["bottle-3"]
    assert ids(queries.query_cellar(con, region="FRANCE", drink_status="PEAK")) == ["bottle-1"]
    assert ids(queries.query_cellar(con, grape="Shiraz")) == ["bottle-3"], "a synonym finds the grape"
    assert ids(queries.query_cellar(con, storage_unit="basement_fridge_1", sql_filter="vintage < 2021")) == [
        "bottle-1"
    ]
    assert queries.query_cellar(con, region="Mosel") == []


def test_a_usual_grape_finds_a_wine_and_is_never_called_its_own(con):
    for asked in ({"grape": "Chardonnay"}, {"words": "chardonnay"}, {"words": "white chardonnay"}):
        [found] = queries.query_cellar(con, **asked)
        shown = queries.for_people(found)
        assert shown["usual_grapes"] == ["chardonnay"] and "grapes" not in shown, asked
    [syrah] = queries.query_cellar(con, grape="Syrah")
    assert queries.for_people(syrah)["grapes"] == ["syrah"] and "usual_grapes" not in queries.for_people(
        syrah
    )


def test_an_unknown_value_names_the_allowed_ones(con):
    with pytest.raises(queries.FilterError, match="walk_in_cellar"):
        queries.query_cellar(con, storage_unit="garage")


def test_a_condition_may_be_any_expression_over_the_cellar(con):
    assert ids(
        queries.query_cellar(con, sql_filter="purchase_price_usd > 50 OR drink_status = 'PEAK' -- mine")
    ) == [
        "bottle-1",
        "bottle-2",
    ]


@pytest.mark.parametrize(
    ("condition", "code"),
    [
        ("1=1); DROP TABLE mart_cellar_current; SELECT (1", "multiple_statements"),
        ("1=1); COPY mart_cellar_current TO 'stolen.csv'; SELECT (1", "multiple_statements"),
        ("EXISTS (SELECT 1 FROM read_text('/etc/hostname'))", "table_function"),
        ("EXISTS (SELECT 1 FROM read_blob('/etc/hostname'))", "table_function"),
        ("EXISTS (SELECT 1 FROM '/etc/hostname')", "unknown_table"),
        ("EXISTS (SELECT 1 FROM glob('/etc/*'))", "table_function"),
        ("EXISTS (SELECT 1 FROM read_csv('https://example.com/x.csv'))", "table_function"),
        ("EXISTS (SELECT 1 FROM query('COPY (SELECT 1) TO ''stolen.csv'''))", "table_function"),
        ("EXISTS (FROM enable_logging(storage_path = 'log', storage = 'file'))", "table_function"),
        ("EXISTS (SELECT 1 FROM enable_profiling(save_location = 'profile.json'))", "table_function"),
        ("EXISTS (SELECT 1 FROM duckdb_secrets())", "table_function"),
        ("EXISTS (SELECT 1 FROM mart_review_queue)", "unknown_table"),
        ("EXISTS (SELECT 1 FROM con)", "unknown_table"),
        ("getenv('HOME') IS NOT NULL", "forbidden_function"),
        ("no_such_column = 1", "unknown_column"),
        ("\ud800 = 1", "parse_error"),
        ("((", "parse_error"),
        # Run in the server, these took 3 to 6 GB, or a minute that nothing could interrupt.
        ("len(range(500000000)) > 0", "forbidden_function"),
        ("length(repeat('x', 3000000000)) > 0", "forbidden_function"),
        ("damerau_levenshtein(repeat('a', 20000), repeat('b', 20000)) > 0", "forbidden_function"),
        ("regexp_matches(repeat('a', 3000000), '(a?){900}b')", "forbidden_function"),
    ],
)
def test_a_condition_cannot_reach_beyond_the_cellar_table(con, condition, code, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(queries.FilterError, match="^sql_filter, one condition as after WHERE: ") as refused:
        queries.query_cellar(con, sql_filter=condition)
    assert refused.value.__cause__.code == code
    assert len(queries.query_cellar(con)) == 3 and list(tmp_path.iterdir()) == []


def test_no_copy_of_the_cellar_stays_behind(con, tmp_path, monkeypatch):
    """It holds what the owner paid."""
    # On macOS, what starts the processes keeps a folder from the first condition on.
    queries.query_cellar(con, sql_filter="true")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert len(queries.query_cellar(con, sql_filter="true")) == 3
    with pytest.raises(queries.FilterError):
        queries.query_cellar(con, sql_filter="no_such_column = 1")
    assert list(tmp_path.iterdir()) == []


def test_a_condition_with_an_unknown_column_names_those_there_are(con):
    with pytest.raises(queries.FilterError, match="price_paid.* Columns: bottle_id, .*purchase_price_usd, "):
        queries.query_cellar(con, sql_filter="price_paid > 40")


@pytest.mark.parametrize(
    ("refused", "example", "works"),
    [
        (
            "wine_id IN (SELECT wine_id FROM mart_cellar_current, mart_cellar_current)",
            "FROM mart_cellar_current AS a JOIN mart_cellar_current AS b USING (wine_id)",
            "bottle_id IN (SELECT a.bottle_id {})",
        ),
        ("length(display_name, 2) > 3", "length(display_name)", "{} > 3"),
    ],
)
def test_the_example_in_a_refusal_works_on_the_cellar(con, refused, example, works):
    with pytest.raises(queries.FilterError, match=re.escape(f"as in {example}.") + "$"):
        queries.query_cellar(con, sql_filter=refused)
    assert len(queries.query_cellar(con, sql_filter=works.format(example))) == 3


def test_a_condition_that_never_ends_is_stopped(con, monkeypatch):
    limits = settings.config("sql") | {"seconds": 1}
    monkeypatch.setattr(settings, "config", lambda name: limits)
    every = ", ".join(f"mart_cellar_current AS c{n}" for n in range(25))
    with pytest.raises(queries.FilterError, match="took too long"):
        queries.query_cellar(con, sql_filter=f"(SELECT count(*) FROM {every}) > 0")


@pytest.mark.parametrize(
    ("added", "found"),
    [("'bottle-2' UNION ALL SELECT 'not here'", ["bottle-2"]), ("['bottle-2']", []), ("{'a': 1}", [])],
)
def test_a_condition_that_adds_rows_of_its_own_finds_only_bottles_that_are_there(con, added, found):
    condition = f"false) UNION ALL SELECT {added} WHERE (true"
    assert ids(queries.query_cellar(con, sql_filter=condition)) == found


def test_the_queue_keeps_its_order_and_takes_a_style(con):
    assert ids(queries.drink_now(con)) == ["bottle-3", "bottle-2", "bottle-1"]
    assert [r["drink_by_is_estimate"] for r in queries.drink_now(con)] == [None, True, False]
    assert ids(queries.drink_now(con, limit=1)) == ["bottle-3"]
    assert ids(queries.drink_now(con, style="white")) == ["bottle-1"]
    assert ids(queries.drink_now(con, style="Nebbiolo")) == ["bottle-2"]
    assert ids(queries.drink_now(con, style="Chardonnay")) == ["bottle-1"], "the usual grape of its place"
    assert ids(queries.drink_now(con, style="France")) == ["bottle-3", "bottle-1"]
    assert queries.drink_now(con, style="sparkling") == []
    for limit in (0, -1, 10**20):
        with pytest.raises(queries.FilterError, match="limit must be from 1"):
            queries.drink_now(con, limit=limit)


def test_words_narrow_the_cellar_down_whatever_their_order_and_accents(tables):
    con = tables(
        mart_cellar_current=[
            bottle(1, display_name="Domaine Imaginé Les Tests", hierarchy="France → Burgundy → Chablis"),
            bottle(2, display_name="Domaine Imaginé Nouvel Essai", grapes=["gamay"]),
        ]
    )
    for words, expected in {
        "tests imagine": ["bottle-1"],
        "IMAGINE": ["bottle-1", "bottle-2"],
        "imagine gamay": ["bottle-2"],
        "chablis": ["bottle-1"],
        "imagine barolo": [],
        "none": [],
    }.items():
        assert ids(queries.query_cellar(con, words=words)) == expected, words
    with pytest.raises(queries.FilterError, match="at least one word"):
        queries.query_cellar(con, words="% _")


def test_a_wine_is_looked_up_among_theirs_and_in_the_outside_data(tables):
    outside = [
        {"title": "Domaine Imaginé 2019 Les Tests (Chablis)", "vintage": 2019, "colour": "white"},
        {"title": "Domaine Imaginé 2020 Les Tests (Chablis)", "vintage": 2020, "colour": "white"}
        | {"note_text": "x" * 1000, "price_usd": 40.0},
        {"title": "Domaine Imaginé 2020 Les Tests Rouge", "vintage": 2020, "colour": "red"},
        {"title": "Weingut Erfunden 2020", "vintage": 2020, "colour": "white"},
    ]
    con = tables(
        mart_cellar_current=[bottle(1, display_name="Domaine Imaginé Les Tests", colour="white")],
        dim_reference_wines=outside,
    )
    found = queries.look_up(con, "imagine TESTS", vintage=2020, limit=2)
    assert [b["no_year_on_record"] for b in found["in_the_cellar"]] == [True]
    assert found["outside_wines_found"] == 3 and len(found["outside_wines"]) == 2
    assert {w["vintage"] for w in found["outside_wines"]} == {2020}, "the year asked for comes first"
    assert max(len(w.get("note_text", "")) for w in found["outside_wines"]) == 300
    white = queries.look_up(con, "imagine", colour="white")
    assert [w["vintage"] for w in white["outside_wines"]] == [2019, 2020]
    red = queries.look_up(con, "imagine", colour="red")
    assert red["in_the_cellar"] == [] and len(red["outside_wines"]) == 1


def test_a_whole_cellar_is_short_and_counts_equal_bottles(tables):
    known = {"region": "Burgundy", "vintage": 2020, "drink_by": 2030, "storage_unit": "basement_fridge_1"}
    cellar = [
        bottle(n, **known, producer="Domaine Imaginaire", cuvee=f"Les Tests {n // 2}", colour="white")
        | {
            "wine_id": f"wine-{n // 2}",
            "display_name": f"2020 Domaine Imaginaire Les Tests {n // 2:02} Chablis",
        }
        for n in range(70)
    ]
    cellar[0] |= {"status": "opened"}
    for twin in (cellar[2], cellar[3]):
        twin |= {"vintage": None, "display_name": "Domaine Imaginaire sans Année"}
    cellar[4] |= {"vintage": None, "display_name": "NV Domaine Imaginaire"}
    cellar[69] |= {"storage_unit": None}
    found = queries.query_cellar(tables(mart_cellar_current=cellar))
    short = queries.in_short(found)
    assert len(json.dumps(short)) < 5000 < len(json.dumps([queries.for_people(b) for b in found]))
    here, unplaced = short["basement_fridge_1"], short["no place on record"]
    assert len(here) == 37 and len(unplaced) == 1, "an open bottle is told apart from its twin"
    assert here[1] == "2020 Domaine Imaginaire Les Tests 00 Chablis | white | drink by 2030 | open"
    assert here[-1] == "NV Domaine Imaginaire | white | drink by 2030"
    assert here[-2] == "Domaine Imaginaire sans Année | white | drink by 2030 | no year on record | 2 bottles"


def test_the_queue_can_go_by_the_last_year_alone(tables):
    con = tables(
        mart_cellar_current=[bottle(n, colour="red", vintage=2020) for n in range(3)],
        mart_drink_now=[
            {"bottle_id": "bottle-0", "wine_id": "wine-0", "queue_position": 1, "drink_by": 2032},
            {"bottle_id": "bottle-1", "wine_id": "wine-1", "queue_position": 2},
            {"bottle_id": "bottle-2", "wine_id": "wine-2", "queue_position": 3, "drink_by": 2028},
        ],
    )
    assert ids(queries.drink_now(con)) == ["bottle-0", "bottle-1", "bottle-2"]
    by_date = queries.drink_now(con, by_date=True)
    assert ids(by_date) == ["bottle-2", "bottle-0", "bottle-1"], "a wine whose years nobody knows comes last"
    assert queries.queue_for_people(by_date)[2] == {"bottle_id": "bottle-1"}, "what is unknown is left out"


def test_the_audit_counts_what_is_there_and_what_is_not(con):
    found = queries.audit(con)
    assert found["totals"]["bottles"] == 3 and found["totals"]["paid_usd"] == 100.0
    assert {"storage_unit": "not placed yet", "bottles": 2} in found["by_storage_unit"]
    assert sum(r["share"] for r in found["by_region"]) == pytest.approx(1, abs=0.01)
    assert found["palate"] is None and found["drink_immediately"] == [], "none of the queue is urgent"
    json.dumps(found)


def test_what_is_on_order_stands_beside_the_cellar_and_in_none_of_its_counts(tables):
    ordered = {"wine_id": "w", "display_name": "2023 Domaine Imaginaire Chablis"}
    days = (date(2026, 3, 1), date(2026, 2, 1), None)
    awaited = [ordered | {"bottle_id": f"b{n}", "ordered_on": day} for n, day in enumerate(days)]
    awaited[0]["expected_arrival"] = "2027-03"
    found = queries.audit(tables(mart_on_order=awaited))
    assert (
        found["on_order"] == [ordered | {"bottles": 3, "since": "2026-02-01", "expected": ["2027-03"]}]
        and found["totals"]["bottles"] == 0
    )
    assert found["by_region"] == [] and found["palate"] is None


def test_an_empty_cellar_answers_with_nothing(tables):
    con = tables()
    assert queries.query_cellar(con) == [] and queries.drink_now(con) == []
    assert queries.audit(con)["totals"]["bottles"] == 0


# --- one spelling, places by any name, and an honest nothing ----------------------------------------------------------

SPELLED = [
    bottle(1, display_name="2019 Clos de l'Exemple", country="France", region="Burgundy", colour="white"),
    bottle(
        2, display_name="Baker’s Test Zinfandel", country="United States", grapes=["zinfandel"], colour="red"
    ),
    bottle(3, display_name="Saint-Exemple Rosé", country="France", region="Provence", colour="rose"),
    bottle(4, display_name="Cascina Inventata Langhe", region="Langhe", colour="red"),
    bottle(5, display_name="Weingut Müster", country="Germany", region="Mosel", colour="white"),
]


@pytest.fixture
def spelled(tables):
    wines = [{"title": b["display_name"], "corpus": "winemag", "rating": 88.0} for b in SPELLED]
    queue = [
        {"bottle_id": b["bottle_id"], "queue_position": n, "reason": "because"} for n, b in enumerate(SPELLED)
    ]
    return tables(mart_cellar_current=SPELLED, mart_drink_now=queue, dim_reference_wines=wines)


@pytest.mark.parametrize(
    ("words", "found"),
    [
        *((words, "bottle-2") for words in ("bakers test", "Baker's Test", "BAKER’S TEST", "baker s test")),
        *((words, "bottle-1") for words in ("clos de l'exemple", "clos l exemple", "Clos de l’Exemple")),
        *((words, "bottle-3") for words in ("saint exemple rose", "Saint-Exemple", "SAINT EXEMPLE ROSÉ")),
        *((words, "bottle-5") for words in ("muster", "Müster", "weingut-müster")),
    ],
)
def test_all_three_searches_read_a_name_alike(spelled, words, found):
    assert ids(queries.query_cellar(spelled, words=words)) == [found]
    assert ids(queries.drink_now(spelled, style=words)) == [found]
    looked_up = queries.look_up(spelled, words)
    assert ids(looked_up["in_the_cellar"]) == [found] and looked_up["outside_wines_found"] == 1


@pytest.mark.parametrize(
    ("place", "found"),
    [
        *((place, ["bottle-2"]) for place in ("USA", "U.S.A.", "America", "united states")),
        *((place, ["bottle-1"]) for place in ("Bourgogne", "burgundy")),
        *((place, ["bottle-4"]) for place in ("Piedmont", "Piemonte", "Italy")),
        ("France", ["bottle-1", "bottle-3"]),
    ],
)
def test_a_place_is_found_by_any_of_its_names_and_holds_what_lies_in_it(spelled, place, found):
    assert ids(queries.query_cellar(spelled, region=place)) == found
    assert ids(queries.drink_now(spelled, style=place)) == found
    assert {*ids(queries.look_up(spelled, place)["in_the_cellar"])} == {*found}


def test_a_colour_and_a_place_go_together(spelled):
    assert ids(queries.drink_now(spelled, style="white Burgundy")) == ["bottle-1"]
    assert ids(queries.query_cellar(spelled, words="red wine from Germany")) == []


def test_nothing_says_what_was_searched_what_is_close_and_what_is_not_known(spelled):
    about = queries.nothing_found(spelled, words="bakers tset", region="USA")
    assert about["searched"] == {
        "bottles": 5,
        "for": {"words": "bakers tset", "place": "USA (understood as United States)"},
    }
    assert about["found_without"] == {"words": 1} and about["closest"][0] == "Baker’s Test Zinfandel"
    assert about["bottles_on_record_without"]["a country"] == 1
    assert queries.nothing_found(spelled, region="Mosel", drink_status="PEAK")["found_without"] == {
        "drink_status": 1
    }
    assert queries.nothing_found(spelled) == {}


def test_a_long_list_ends_and_says_how_much_it_left_out(tables, monkeypatch):
    con = tables(mart_cellar_current=[bottle(n, storage_unit="basement_fridge_1") for n in range(450)])
    found = queries.query_cellar(con)
    for in_full in (False, True):
        shown = queries.listed(found, in_full=in_full)
        lines = [line for about in shown["wines"].values() for line in about]
        assert (shown["count"], len(lines)) == (450, queries._MOST_LINES)
        assert shown["lines_left_out"].startswith("250: narrow it down")
        assert ("not_in_full" in shown) is in_full and len(json.dumps(shown)) < 20_000
    assert queries.look_up(con, "wine")["in_the_cellar"]["count"] == 450


def test_what_is_an_estimate_is_called_one_in_the_short_list_too(tables):
    years = {"drink_by": 2028, "drink_by_is_estimate": True}
    con = tables(
        mart_cellar_current=[bottle(1, **years), bottle(2, **years | {"drink_by_is_estimate": False})]
    )
    [first, second] = queries.in_short(queries.query_cellar(con))["no place on record"]
    assert "| drink by 2028 (estimate)" in first and "(estimate)" not in second


def test_a_rating_has_its_scale_a_glass_its_words_and_a_last_year_its_nought(tables):
    con = tables(
        mart_cellar_current=[bottle(1, vivino_rating=4.1)],
        dim_reference_wines=[
            {"title": "Wine A", "corpus": "winemag", "rating": 88.0},
            {"title": "Wine B", "corpus": "xwines", "rating": 4.25},
        ],
    )
    [mine] = queries.query_cellar(con)
    assert queries.for_people(mine, full=True)["vivino_rating"] == "4.1 out of 5"
    assert [w["rating"] for w in queries.look_up(con, "wine")["outside_wines"]] == [
        "88 out of 100",
        "4.25 out of 5",
    ]
    glass = contracts.enum("dim_wines", "glass")[0]
    [last] = queries.queue_for_people(
        [{"bottle_id": "1", "years_left": 0, "glass": glass, "drink_by_is_estimate": False}]
    )
    assert last["years_left"] == 0 and "drink_by_is_estimate" not in last
    assert last["glass"] != glass and "_" not in last["glass"]
