"""Read-only questions about the cellar, over the marts of `warehouse.connect`."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

import duckdb

from . import contracts, ontology

FILTER_SECONDS = 5.0
_PLACES = "country, region, appellation, hierarchy"
# With the EU register in the lake a Chablis is found under Chardonnay, though nobody stated it.
_GRAPES = "list_concat(grapes, usual_grapes)"
MOST = 10_000  # bottles in one answer


class FilterError(ValueError):
    """A filter that cannot be applied, with what to write instead."""


def likely_grapes(wine: Mapping[str, Any]) -> list[str]:
    """The stated grapes, else those usual in its place: to find a wine or to know it again, never to say what it is
    made of."""
    return [*(wine["grapes"] or []), *(wine["usual_grapes"] or [])]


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
    sql_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Bottles in the cellar or open that meet every filter given."""
    _known("mart_cellar_current", "drink_status", drink_status)
    _known("fct_cellar_inventory", "storage_unit", storage_unit)
    where, params = ["TRUE"], []
    if region:
        where.append(f"contains(strip_accents(lower(concat_ws(' ', {_PLACES}))), strip_accents(lower(?)))")
        params.append(region.strip())
    if grape:
        where.append(f"list_contains({_GRAPES}, ?)")
        params.append(ontology.grape_id(grape) or grape.strip().lower())
    for column, value in (("storage_unit", storage_unit), ("drink_status", drink_status)):
        if value:
            where.append(f"{column} = ?")
            params.append(value)
    found = rows(
        con,
        f"SELECT * FROM mart_cellar_current WHERE {' AND '.join(where)} ORDER BY display_name",  # noqa: S608 - fixed conditions, values bound
        params,
    )
    if sql_filter and sql_filter.strip():
        keep = _bottles_matching(con, sql_filter)
        found = [r for r in found if r["bottle_id"] in keep]
    return found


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
        sql = f"SELECT bottle_id FROM mart_cellar_current WHERE ({condition}\n)"  # noqa: S608 - the caller's own SQL, in the sandbox above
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
    con: duckdb.DuckDBPyConnection, *, limit: int = 10, style: str | None = None
) -> list[dict[str, Any]]:
    """The queue, most urgent first. `style` is a colour, 'sparkling', a grape or a place.

    Beside drink_by it says whether that year is an estimate: it can be one when the owner stated the peak.
    """
    check_limit(limit)
    where, params = "TRUE", []
    if style and style.strip():
        wanted, colour = style.strip().lower(), ontology.normalise(style)
        if colour == "sparkling":
            where = "c.is_sparkling"
        elif colour in contracts.enum("dim_wines", "colour"):
            where, params = "c.colour = ?", [colour]
        else:
            places = ", ".join(f"c.{p}" for p in _PLACES.split(", "))
            where = (
                f"(list_contains({_GRAPES}, ?) OR contains(strip_accents(lower(concat_ws(' ', {places}))),"
                " strip_accents(?)))"
            )
            params = [ontology.grape_id(wanted) or wanted, wanted]
    return rows(
        con,
        "SELECT q.*, c.drink_by_is_estimate FROM mart_drink_now AS q JOIN mart_cellar_current AS c USING (bottle_id)"  # noqa: S608 - fixed conditions, values bound
        f" WHERE {where} ORDER BY q.queue_position LIMIT ?",
        [*params, limit],
    )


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
