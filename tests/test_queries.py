import json
import sys
import time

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


@pytest.fixture(autouse=True)
def limits(monkeypatch):
    """The limits of config/queries.yaml, to be changed for one test, with time enough on a busy computer."""
    as_written = settings.config
    limits = as_written("queries")["sql_filter"] | {"seconds": 60}
    changed = {"queries": {"sql_filter": limits}}
    monkeypatch.setattr(settings, "config", lambda name: changed.get(name) or as_written(name))
    return limits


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
        "1=1); COPY mart_cellar_current TO 'stolen.csv'; SELECT (1",
        "EXISTS (SELECT 1 FROM read_text('/etc/hostname'))",
        "EXISTS (SELECT 1 FROM read_blob('/etc/hostname'))",
        "EXISTS (SELECT 1 FROM '/etc/hostname')",
        "EXISTS (SELECT 1 FROM glob('/etc/*'))",
        "EXISTS (SELECT 1 FROM read_csv('https://example.com/x.csv'))",
        "EXISTS (SELECT 1 FROM query('COPY (SELECT 1) TO ''stolen.csv'''))",
        "EXISTS (SELECT 1 FROM enable_logging('QueryLog', storage='file', storage_path='log'))",
        "EXISTS (SELECT 1 FROM enable_profiling(save_location='profile.json'))",
        "EXISTS (SELECT 1 FROM duckdb_secrets())",
        "EXISTS (SELECT 1 FROM mart_review_queue)",
        "EXISTS (SELECT 1 FROM cellar)",
        "getenv('HOME') IS NOT NULL",
        "no_such_column = 1",
        "\ud800 = 1",
        "((",
    ],
)
def test_a_condition_cannot_reach_beyond_the_cellar_table(con, condition, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(queries.FilterError, match=r"^sql_filter failed: .*\. Columns: bottle_id, "):
        queries.query_cellar(con, sql_filter=condition)
    assert len(queries.query_cellar(con)) == 3 and list(tmp_path.iterdir()) == []


def test_a_condition_that_adds_rows_of_its_own_finds_only_bottles_that_are_there(con):
    added = "false) UNION ALL SELECT unnest(['bottle-2', 'bottle-2', 'not here']) WHERE (true"
    assert queries._bottles_matching(con, added) == {"bottle-2"}


@pytest.fixture
def run_instead(monkeypatch):
    """Have the process of a condition run other code than its own module."""
    return lambda code: monkeypatch.setattr(queries, "_SANDBOX", [sys.executable, "-P", "-c", code])


ENDLESS = "(WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t) SELECT count(*) FROM t) > 0"
ONE_LONG_STEP = "regexp_matches(repeat('a', 3000000), '(a?){900}b')"  # a minute that DuckDB cannot interrupt


@pytest.mark.parametrize("condition", [ENDLESS, ONE_LONG_STEP])
def test_a_condition_that_takes_too_long_is_stopped(con, limits, condition):
    limits["seconds"] = 0.3
    started = time.monotonic()
    with pytest.raises(queries.FilterError, match=r"longer than 0\.3 seconds"):
        queries.query_cellar(con, sql_filter=condition)
    assert time.monotonic() - started < 20


@pytest.mark.parametrize("by", ["_limit_memory", "_end_beyond"])
@pytest.mark.parametrize(
    "condition",
    [
        "len(range(100000000)) > 0",
        "length(repeat('x', 800000000)) > 0",
        "damerau_levenshtein(repeat('a', 10000), repeat('b', 10000)) > 0",
        "(SELECT count(DISTINCT md5(range::VARCHAR)) FROM range(20000000)) > 0",  # DuckDB would use the disk for it
    ],
)
def test_a_condition_that_needs_too_much_memory_is_stopped(con, limits, run_instead, condition, by):
    """`_limit_memory` is what this system gets; `_end_beyond`, tried everywhere, is what macOS gets.

    Each condition asks for 800 MB: far over this limit, and harmless to the computer should the limit ever fail.
    """
    limits["memory_mb"] = 128
    run_instead(
        f"from wine_registry import sandbox as s; s._limit_memory = s.{by}; raise SystemExit(s.main())"
    )
    assert ids(queries.query_cellar(con, sql_filter="vintage = 2020")) == ["bottle-1"]
    with pytest.raises(queries.FilterError, match="more than 128 MB of memory"):
        queries.query_cellar(con, sql_filter=condition)


@pytest.mark.parametrize("opened", ["open('/dev/null')", "__import__('socket').socket()"])
def test_the_system_lets_the_process_open_nothing(con, run_instead, opened):
    """Also when DuckDB should fail to refuse it: this runs in the place of the condition."""
    run_instead(f"from wine_registry import sandbox as s; s._matching = lambda *_: {opened}; s.main()")
    with pytest.raises(queries.FilterError, match="Too many open files"):
        queries.query_cellar(con, sql_filter="true")


def test_the_process_of_a_condition_knows_no_key(con, monkeypatch, run_instead):
    monkeypatch.setenv("HF_TOKEN", "hf_invented")
    monkeypatch.setenv("TZ", "UTC")
    run_instead("import json, os; print(json.dumps({'bottle_ids': list(os.environ)}))")
    known = queries._bottles_matching(con, "true")
    assert "TZ" in known and "HF_TOKEN" not in known


@pytest.mark.parametrize(
    ("end", "why"), [("raise SystemExit('broken')", "1 broken"), ("os.kill(os.getpid(), 9)", "-9")]
)
def test_an_answer_of_a_process_that_broke_off_is_not_used(con, run_instead, end, why):
    run_instead(f"import json, os; print(json.dumps({{'bottle_ids': []}}), flush=True); {end}")
    with pytest.raises(queries.FilterError, match=f"before it had an answer: .* code {why}$"):
        queries.query_cellar(con, sql_filter="true")


def test_a_process_that_does_not_start_is_given_up(con, limits):
    limits.update(start_seconds=0, seconds=0.001)
    with pytest.raises(queries.FilterError, match="did not start in time"):
        queries.query_cellar(con, sql_filter="true")


def test_a_process_that_cannot_be_started_is_a_clear_error(con, monkeypatch):
    monkeypatch.setattr(queries, "_SANDBOX", ["/no/such/python"])
    with pytest.raises(queries.FilterError, match="could not be started"):
        queries.query_cellar(con, sql_filter="true")


def test_an_ordinary_condition_is_quick(con):
    def seconds() -> float:
        started = time.monotonic()
        assert ids(queries.query_cellar(con, sql_filter="purchase_price_usd > 50")) == ["bottle-2"]
        return time.monotonic() - started

    assert min(seconds() for _ in range(3)) < 2


def test_a_condition_gets_a_share_of_the_memory(con):
    assert queries.query_cellar(con, sql_filter="current_setting('memory_limit') = '488.2 MiB'")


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
