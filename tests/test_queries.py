import json
from datetime import date

import pytest

from wine_registry import queries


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
    "condition",
    [
        "1=1); DROP TABLE mart_cellar_current; SELECT (1",
        "1=1); COPY mart_cellar_current TO '/tmp/stolen.csv'; SELECT (1",
        "EXISTS (SELECT 1 FROM read_text('/etc/hostname'))",
        "EXISTS (SELECT 1 FROM read_csv('https://example.com/x.csv'))",
        "EXISTS (SELECT 1 FROM mart_review_queue)",
        "EXISTS (FROM enable_logging(storage_path = '/tmp/stolen', storage = 'file'))",
        "no_such_column = 1",
        "((",
    ],
)
def test_a_condition_cannot_reach_beyond_the_cellar_table(con, condition):
    with pytest.raises(queries.FilterError):
        queries.query_cellar(con, sql_filter=condition)
    assert len(queries.query_cellar(con)) == 3


def test_a_condition_that_never_ends_is_stopped(con, monkeypatch):
    monkeypatch.setattr(queries, "FILTER_SECONDS", 0.3)
    endless = "(SELECT count(*) FROM range(100000000) a, range(100000000) b) > 0"
    with pytest.raises(queries.FilterError, match="longer than"):
        queries.query_cellar(con, sql_filter=endless)


def test_a_condition_gets_a_share_of_the_memory(con):
    assert queries.query_cellar(con, sql_filter="current_setting('memory_limit') = '488.2 MiB'")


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
