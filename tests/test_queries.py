import json
import re
import tempfile

import pytest

from wine_registry import queries, settings


def bottle(n: int, **fields):
    base = {
        "bottle_id": f"bottle-{n}",
        "wine_id": f"wine-{n}",
        "display_name": f"Wine {n}",
        "status": "in_cellar",
    }
    return (
        base | {"grapes": [], "is_sparkling": False, "provenance_risk": None, "needs_review": False} | fields
    )


CELLAR = [
    bottle(
        1, region="Burgundy", country="France", appellation="Chablis", colour="white", grapes=["chardonnay"]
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
    assert ids(queries.drink_now(con, style="France")) == ["bottle-3", "bottle-1"]
    assert queries.drink_now(con, style="sparkling") == []
    for limit in (0, -1, 10**20):
        with pytest.raises(queries.FilterError, match="limit must be from 1"):
            queries.drink_now(con, limit=limit)


def test_the_audit_counts_what_is_there_and_what_is_not(con):
    found = queries.audit(con)
    assert found["totals"]["bottles"] == 3 and found["totals"]["paid_usd"] == 100.0
    assert {"storage_unit": "not placed yet", "bottles": 2} in found["by_storage_unit"]
    assert sum(r["share"] for r in found["by_region"]) == pytest.approx(1, abs=0.01)
    assert found["palate"] is None and found["drink_immediately"] == [], "none of the queue is urgent"
    json.dumps(found)


def test_an_empty_cellar_answers_with_nothing(tables):
    con = tables()
    assert queries.query_cellar(con) == [] and queries.drink_now(con) == []
    assert queries.audit(con)["totals"]["bottles"] == 0
