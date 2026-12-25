"""Read-only questions about the cellar, over the marts of `warehouse.connect`."""

from __future__ import annotations

import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

from . import contracts, ontology, upstream

_CELLAR = "mart_cellar_current"
_PLACES = "country, region, appellation, hierarchy"
_MOST = 10_000  # bottles in one answer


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
        where.append("list_contains(grapes, ?)")
        params.append(ontology.grape_id(grape) or grape.strip().lower())
    for column, value in (("storage_unit", storage_unit), ("drink_status", drink_status)):
        if value:
            where.append(f"{column} = ?")
            params.append(value)
    found = rows(
        con, f"SELECT * FROM mart_cellar_current WHERE {' AND '.join(where)} ORDER BY display_name", params
    )
    if sql_filter and sql_filter.strip():
        keep = _bottles_matching(con, sql_filter)
        found = [r for r in found if r["bottle_id"] in keep]
    return found


def _bottles_matching(con: duckdb.DuckDBPyConnection, condition: str) -> set[str]:
    """Bottle ids for which a caller's own SQL condition holds. A condition can add rows of its own, so not each of
    them has to be a bottle that exists.

    upstream.select checks and runs it, over a file. A connection does not say from which one its table comes, so this
    makes a copy, in a folder that nobody else on this computer can read.
    """
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / f"{_CELLAR}.parquet"
        con.sql(f"SELECT * FROM {_CELLAR}").write_parquet(str(copy))
        # The newline keeps a trailing comment from swallowing the bracket.
        sql = f"SELECT bottle_id FROM {_CELLAR} WHERE ({condition}\n)"
        try:
            _, found = upstream.select(sql, {_CELLAR: copy})
        except upstream.QueryRefused as e:
            columns = f" Columns: {', '.join(contracts.load(_CELLAR).columns)}."
            more = columns if e.code == "unknown_column" else ""
            raise FilterError(f"sql_filter, one condition as after WHERE: {e}{more}") from e
    return {bottle_id for (bottle_id,) in found if isinstance(bottle_id, str)}


def drink_now(
    con: duckdb.DuckDBPyConnection, *, limit: int = 10, style: str | None = None
) -> list[dict[str, Any]]:
    """The queue, most urgent first. `style` is a colour, 'sparkling', a grape or a place.

    Beside drink_by it says whether that year is an estimate: it can be one when the owner stated the peak.
    """
    if not 1 <= limit <= _MOST:
        raise FilterError(f"limit must be from 1 to {_MOST}")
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
                f"(list_contains(c.grapes, ?) OR contains(strip_accents(lower(concat_ws(' ', {places}))),"
                " strip_accents(?)))"
            )
            params = [ontology.grape_id(wanted) or wanted, wanted]
    return rows(
        con,
        "SELECT q.*, c.drink_by_is_estimate FROM mart_drink_now AS q JOIN mart_cellar_current AS c USING (bottle_id)"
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


def audit(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """The state of the cellar: how much, where, how concentrated, what is late and what is not known."""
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
        "to_review": to_review(con),
        "palate": palate[0] if palate else None,
    }
