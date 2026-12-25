"""Read-only questions about the cellar, over the marts of `warehouse.connect`."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from functools import partial, reduce
from typing import Any

import duckdb

from . import asked as asked_for
from . import contracts, settings
from .asked import likely_grapes as likely_grapes

FILTER_SECONDS = 5.0
MOST = 10_000  # bottles in one answer
WINDOW = ("drink_from", "peak_start", "peak_end", "drink_by")
# What a list of bottles needs; the rest is there on request.
_BRIEF = (
    *("bottle_id", "display_name", "colour", "region", "status", "storage_unit", "storage_name", "rack_slot"),
    *("grapes", "usual_grapes", "drink_status", *WINDOW, "purchase_price_usd", "no_year_on_record"),
)
_QUEUED = (
    *(
        "bottle_id",
        "display_name",
        "colour",
        "storage_unit",
        "storage_name",
        "rack_slot",
        "drink_status",
        "drink_by",
    ),
    *(
        "drink_by_is_estimate",
        "years_left",
        "reason",
        "serve_temp_min_c",
        "serve_temp_max_c",
        "decant_minutes",
    ),
    *("serve_temp_basis", "glass", "serving_warning", "no_year_on_record"),
)
_OUTSIDE = (
    *("title", "producer", "vintage", "variety", "colour", "country", "region", "appellation_label"),
    *("price_usd", "rating", "abv", "note_text", "corpus"),
)
_SHARED = ("shipping_usd", "duties_usd")  # costs of a whole order, which each bottle has a share of
# What asked.folded does to a name, near enough: all of its steps on every outside wine would take seconds.
_SPELLED = {
    "-": " ",
    ".": " ",
    "/": " ",
    ",": " ",
    "''": "",
    "’": "",
    "saint": "st",
    "premier cru": "1er cru",
}
_OUTSIDE_NAMES = reduce(
    lambda sql, step: f"replace({sql}, '{step[0]}', '{step[1]}')",
    _SPELLED.items(),
    "strip_accents(lower(concat_ws(' ', '', title, producer, variety, country, region, appellation_label, '')))",
)
# A wine that has no vintage says so in its name, and dim_wines, which would say it too, lacks wines of unknown places.
_NO_YEAR = "(vintage IS NULL AND NOT starts_with(display_name, 'NV '))"
ONE_BY_ONE = 10  # bottles an answer shows one by one; more come as a short list
_MOST_LINES = 200  # of a short list: chat apps cut a long answer off, or refuse it
_NOTE_SHOWN = 300  # characters of an outside review


class FilterError(ValueError):
    """A filter that cannot be applied, with what to write instead."""


def rows(
    con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The result as dicts ready for JSON."""
    cursor = con.execute(sql, params or [])
    names = [d[0] for d in cursor.description or []]
    return [dict(zip(names, map(_plain, row), strict=True)) for row in cursor.fetchall()]


def _plain(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    return round(value, 3) if isinstance(value, float) else value


def _known(table: str, column: str, value: str | None) -> None:
    allowed = contracts.enum(table, column)
    if value is not None and value not in allowed:
        raise FilterError(f"{column} must be one of {', '.join(allowed)}, not {value[:60]!r}")


def query_cellar(
    con: duckdb.DuckDBPyConnection,
    *,
    region: str | None = None,
    grape: str | None = None,
    storage_unit: str | None = None,
    drink_status: str | None = None,
    words: str | None = None,
    sql_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Bottles in the cellar or open that meet every filter given. `words` are those of a wine, as in look_up."""
    _known("mart_cellar_current", "drink_status", drink_status)
    _known("fct_cellar_inventory", "storage_unit", storage_unit)
    tests = _tests(
        region=region, grape=grape, storage_unit=storage_unit, drink_status=drink_status, words=words
    )
    found = [b for b in _all_bottles(con) if all(test(b) for test in tests.values())]
    if sql_filter and sql_filter.strip():
        keep = _bottles_matching(con, sql_filter)
        found = [r for r in found if r["bottle_id"] in keep]
    return found


def nothing_found(con: duckdb.DuckDBPyConnection, **asked: str | None) -> dict[str, Any]:
    """What to say beside a count of 0: what was searched, and what comes closest."""
    given = {k: v for k, v in asked.items() if v and v.strip()}
    said = {_CALLED.get(k, k): v for k, v in given.items()}
    tests = {_CALLED.get(k, k): test for k, test in _tests(**given).items()}
    return asked_for.nothing(_all_bottles(con), said, tests) if given else {}


_CALLED = {"region": "place", "storage_unit": "kept in"}


def _all_bottles(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    return rows(
        con,
        f"SELECT *, {_NO_YEAR} AS no_year_on_record FROM mart_cellar_current ORDER BY display_name, bottle_id",
    )


def _tests(**asked: str | None) -> dict[str, Callable[[Mapping[str, Any]], bool]]:
    """For each thing asked for, whether a bottle is that."""
    given = {name: value for name, value in asked.items() if value and value.strip()}
    if (words := given.get("words")) and not asked_for.words_of(words):
        raise FilterError("Give at least one word of the wine's name.")
    return {name: partial(_meets, name, value) for name, value in given.items()}


def _meets(name: str, value: str, bottle: Mapping[str, Any]) -> bool:
    by_name = {"region": asked_for.is_from, "grape": asked_for.is_of}
    if name in ("words", "style"):
        return asked_for.is_called(bottle, value)
    return by_name[name](bottle, value) if name in by_name else bool(bottle[name] == value)


def for_people(bottle: Mapping[str, Any], *, full: bool = False) -> dict[str, Any]:
    """A bottle without what is not known about it, in short or in full; and which years of its window are estimates."""
    known = {**bottle, "no_year_on_record": bottle.get("no_year_on_record") or None}
    shown = {k: v for k, v in known.items() if v not in (None, []) and (full or k in _BRIEF)}
    flags = [f"{year}_is_estimate" for year in WINDOW]
    kept = {k: v for k, v in shown.items() if k not in flags}
    if "vivino_rating" in kept:
        kept["vivino_rating"] = _of_scale("vivino", kept["vivino_rating"])
    estimated = [year for year, flag in zip(WINDOW, flags, strict=True) if bottle.get(flag)]
    return kept | ({"estimated_years": estimated} if estimated else {})


def _of_scale(corpus: str, rating: float) -> str:
    """A rating with its scale: 88 points and 4.1 stars stand side by side in one answer."""
    return f"{rating:g} out of {settings.config('corpora')['corpora'][corpus]['rating_out_of']}"


def listed(found: Sequence[Mapping[str, Any]], *, in_full: bool = False) -> dict[str, Any]:
    """Bottles for an answer: a few one by one, more of them as a short list by place, which ends somewhere."""
    if len(found) <= ONE_BY_ONE:
        return {"count": len(found), "bottles": [for_people(b, full=in_full) for b in found]}
    lines, room, left = in_short(found), _MOST_LINES, 0
    for place, about in lines.items():
        lines[place], left = about[:room], left + len(about[room:])
        room -= len(lines[place])
    narrow = "narrow it down by words, place or grape"
    return {
        "count": len(found),
        "bottles_with_no_year_on_record": sum(b["no_year_on_record"] for b in found),
        "wines": {place: about for place, about in lines.items() if about},
        **({"lines_left_out": f"{left}: {narrow}"} if left else {}),
        **({"not_in_full": f"only up to {ONE_BY_ONE} bottles are: {narrow}"} if in_full else {}),
    }


def in_short(bottles: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """The wines in each place, one line each: name and year, colour, the last year to drink it, how many bottles."""
    lines: dict[str, list[str]] = {}
    alike = Counter(
        (
            b["storage_name"] or b["storage_unit"] or "no place on record",
            b["display_name"],
            b["colour"] or "colour unknown",
            "drink by " + f"{b['drink_by']}{' (estimate)' if b['drink_by_is_estimate'] else ''}"
            if b["drink_by"]
            else "no drinking window",
            "no year on record" if b["no_year_on_record"] else "",
            "open" if b["status"] == "opened" else "",
        )
        for b in bottles
    )
    for (place, *about), count in sorted(alike.items()):
        line = " | ".join(filter(None, [*about, f"{count} bottles" if count > 1 else ""]))
        lines.setdefault(str(place), []).append(line)
    return lines


def look_up(
    con: duckdb.DuckDBPyConnection,
    words: str,
    *,
    vintage: int | None = None,
    colour: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Wines whose name, place or grape has every one of these words: the owner's bottles, and wines of outside data.

    Their spelling does not count (asked.py), and a word may be a part of one. An outside wine of the year asked for comes first,
    then the one whose name says the least beside the words.
    """
    _known("dim_wines", "colour", colour)
    mine = [b for b in query_cellar(con, words=words) if colour in (None, b["colour"])]
    asked = [f" {word} " if len(word) < 3 else word for word in asked_for.words_of(words)]
    where = [*("contains(names, ?)" for _ in asked), *(["colour = ?"] if colour else [])]
    params = [*asked, *([colour] if colour else [])]
    found = rows(
        con,
        f"WITH wines AS (SELECT *, {_OUTSIDE_NAMES} AS names FROM dim_reference_wines)"
        f" SELECT {', '.join(_OUTSIDE)}, count(*) OVER () AS of FROM wines WHERE {' AND '.join(where)}"
        " ORDER BY coalesce(vintage = ?, false) DESC, length(title), title, vintage DESC LIMIT ?",
        [*params, vintage, limit],
    )
    outside = [{k: v for k, v in wine.items() if k != "of" and v is not None} for wine in found]
    for wine in outside:
        if "rating" in wine:
            wine["rating"] = _of_scale(wine["corpus"], wine["rating"])
        if "note_text" in wine:
            wine["note_text"] = wine["note_text"][:_NOTE_SHOWN]
    lacks = {} if mine else {"nothing_in_the_cellar": nothing_found(con, words=words, colour=colour)}
    return {
        "in_the_cellar": [for_people(b) for b in mine] if len(mine) <= ONE_BY_ONE else listed(mine),
        **lacks,
        "outside_wines": outside,
        "outside_wines_found": found[0]["of"] if found else 0,
    }


def _bottles_matching(con: duckdb.DuckDBPyConnection, condition: str) -> set[str]:
    """Bottle ids for which a caller's own SQL condition holds.

    The condition runs in a database of its own that holds one copy of the cellar table and nothing else, and cannot
    reach files, the network or extensions. It is told to stop after a few seconds, which one long step does not heed.
    """
    cellar = con.sql("SELECT * FROM mart_cellar_current").to_arrow_table()
    sandbox = duckdb.connect(config={"memory_limit": "512MB", "threads": "2"})
    try:
        sandbox.register("incoming", cellar)
        sandbox.execute("CREATE TABLE mart_cellar_current AS SELECT * FROM incoming")
        sandbox.unregister("incoming")
        sandbox.execute("SET enable_external_access = false")
        sandbox.execute("SET lock_configuration = true")
        # The newline keeps a trailing comment from swallowing the bracket.
        sql = f"SELECT bottle_id FROM mart_cellar_current WHERE ({condition}\n)"
        statements = sandbox.extract_statements(sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise FilterError("sql_filter must be one condition, as after WHERE, not a statement")
        timer = threading.Timer(FILTER_SECONDS, sandbox.interrupt)
        timer.start()
        try:
            return {r[0] for r in sandbox.execute(sql).fetchall()}
        finally:
            timer.cancel()
    except duckdb.InterruptException as e:
        raise FilterError(f"sql_filter took longer than {FILTER_SECONDS:.0f} seconds") from e
    except duckdb.Error as e:
        columns = ", ".join(contracts.load("mart_cellar_current").columns)
        raise FilterError(f"sql_filter failed: {str(e).splitlines()[0][:300]}. Columns: {columns}") from e
    finally:
        sandbox.close()


def check_limit(limit: int) -> None:
    if not 1 <= limit <= MOST:
        raise FilterError(f"limit must be from 1 to {MOST}")


def drink_now(
    con: duckdb.DuckDBPyConnection, *, limit: int = 10, style: str | None = None, by_date: bool = False
) -> list[dict[str, Any]]:
    """The queue, most urgent first. `style` is a colour, 'sparkling', a grape, a place, or words of a wine. `by_date` goes by the last
    year to drink it alone, whatever else speaks for a bottle, such as being open or badly stored.

    Beside drink_by it says whether that year is an estimate: it can be one when the owner stated the peak.
    """
    check_limit(limit)
    tests = _tests(style=style).values()
    kept = [b["bottle_id"] for b in _all_bottles(con) if all(test(b) for test in tests)]
    return rows(
        con,
        "SELECT q.*, c.storage_name, c.no_year_on_record FROM mart_drink_now AS q"
        f" JOIN (SELECT *, {_NO_YEAR} AS no_year_on_record FROM mart_cellar_current) AS c USING (bottle_id)"
        " WHERE list_contains(?, bottle_id)"
        f" ORDER BY {'q.drink_by NULLS LAST, ' if by_date else ''}q.queue_position LIMIT ?",
        [kept, limit],
    )


def queue_for_people(queue: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The queue without what is not known, nor what only a program needs."""
    return [
        {
            k: contracts.meaning("dim_wines", k, b[k]) if k in ("glass", "serve_temp_basis") else b[k]
            for k in _QUEUED
            if _is_known(b.get(k))
        }
        for b in queue
    ]


def _is_known(value: Any) -> bool:
    """False says nothing that needs saying here; 0 does, such as the last year of a window."""
    return value is not None and value is not False


def to_review(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """What is not known or looks wrong, by kind, with the first ten of each; what most rests on comes first."""
    return rows(
        con,
        "SELECT kind, severity, count(*) AS items, list(detail ORDER BY item_id)[:10] AS first_details"
        " FROM mart_review_queue GROUP BY kind, severity"
        " ORDER BY array_position(['blocks_enrichment', 'check', 'missing_detail'], severity), items DESC, kind",
    )


def on_order(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """What was bought and is not here yet, one row for each wine. It is in no count of the cellar."""
    return rows(
        con,
        "SELECT wine_id, any_value(display_name) AS display_name, count(*) AS bottles, min(ordered_on) AS since,"
        " list_sort(list(DISTINCT expected_arrival) FILTER (expected_arrival IS NOT NULL)) AS expected"
        " FROM mart_on_order GROUP BY wine_id ORDER BY since, display_name",
    )


def orders(con: duckdb.DuckDBPyConnection, *, with_costs: bool = False) -> list[dict[str, Any]]:
    """The orders with bottles that are still to come, the oldest first. What nobody said is left out; `is_late` is there
    when the time by which one was to come has passed. The costs are those of the bottles still to come."""
    found = rows(
        con,
        "SELECT order_id, wine_id, any_value(merchant) AS merchant, min(ordered_on) AS ordered_on,"
        " any_value(expected_arrival) AS expected_arrival, any_value(display_name) AS name, count(*) AS bottles,"
        " round(sum(purchase_price_usd), 2) AS price_for_all_usd, round(sum(shipping_usd), 2) AS shipping_usd,"
        " round(sum(duties_usd), 2) AS duties_usd,"
        " order_id IN (SELECT order_id FROM mart_review_queue WHERE kind = 'overdue_order') AS is_late"
        " FROM mart_on_order GROUP BY order_id, wine_id ORDER BY ordered_on NULLS LAST, order_id, name",
    )
    of_the_order = ("order_id", "merchant", "ordered_on", "expected_arrival", "is_late")
    of_a_wine = ("wine_id", "name", "bottles", *(("price_for_all_usd", *_SHARED) if with_costs else ()))
    listed: dict[str, dict[str, Any]] = {}
    for line in found:
        about = {k: line[k] for k in of_the_order if line[k]}
        listed.setdefault(line["order_id"], about | {"wines": []})["wines"].append(
            {k: line[k] for k in of_a_wine if line[k] is not None}
        )
    return [*listed.values()]


def audit(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """The state of the cellar: how much, where, how concentrated, what is late and what is not known. What is on order
    stands beside it."""
    cellar = "FROM mart_cellar_current"
    total = rows(
        con,
        "SELECT count(*) AS bottles, count(DISTINCT wine_id) AS wines, count(*) FILTER (status = 'opened') AS open,"
        " count(purchase_price_usd) AS bottles_with_a_price, round(sum(purchase_price_usd), 2) AS paid_usd,"
        f" round(sum(market_price_usd), 2) AS market_usd, count(market_price_usd) AS bottles_with_a_market_price {cellar}",
    )[0]
    by_unit = rows(
        con,
        f"SELECT coalesce(storage_unit, 'not placed yet') AS storage_unit, count(*) AS bottles {cellar}"
        " GROUP BY ALL ORDER BY bottles DESC, storage_unit",
    )
    by_region = rows(
        con,
        "SELECT coalesce(region, country, 'unknown') AS region, count(*) AS bottles,"
        f" round(count(*) / sum(count(*)) OVER (), 3) AS share {cellar} GROUP BY 1 ORDER BY bottles DESC, region",
    )
    by_status = rows(
        con,
        f"SELECT coalesce(drink_status, 'UNKNOWN') AS drink_status, count(*) AS bottles {cellar}"
        " GROUP BY ALL ORDER BY bottles DESC, drink_status",
    )
    alerts = rows(
        con,
        "SELECT bottle_id, display_name, drink_status, storage_unit, reason, serving_warning"
        " FROM mart_drink_now"
        " WHERE urgency_tier = 'DRINK_IMMEDIATELY' ORDER BY queue_position",
    )
    palate = rows(con, "SELECT basis, wines_used FROM mart_palate")
    return {
        "totals": total,
        "by_storage_unit": by_unit,
        "by_region": by_region,
        "by_drink_status": by_status,
        "drink_immediately": alerts,
        "on_order": on_order(con),
        "to_review": to_review(con),
        "palate": palate[0] if palate else None,
    }
