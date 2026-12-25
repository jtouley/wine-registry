"""Read-only questions about the cellar, over the marts of `warehouse.connect`."""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
from datetime import date, datetime
from typing import Any

import duckdb
import pyarrow as pa

from . import contracts, ontology, sandbox, settings
from .lake import Lake

# All that the process of a condition gets to know of this one's environment, which holds keys.
_PASSED_ON = ("TZ", "PYTHONPATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
_SANDBOX = [sys.executable, "-P", "-m", sandbox.__name__]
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


def build_warnings(lake: Lake) -> list[str]:
    """What is in the lake but was left out of its tables, and why: `warnings` of the last build's manifest."""
    return json.loads((lake.root / "manifest.json").read_text(encoding="utf-8"))["warnings"]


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
    """Bottle ids for which a caller's own SQL condition holds.

    The condition runs in a process of its own (sandbox.py), which gets a copy of the cellar table and nothing else, and
    is ended at the limits of config/queries.yaml. The answer is whole, or an error that says why there is none.
    """
    limits = settings.config("queries")["sql_filter"]
    copy = io.BytesIO()
    copy.write(json.dumps({"condition": condition, **limits}).encode() + b"\n")
    cellar = con.sql(f"SELECT * FROM {sandbox.TABLE}").to_arrow_table()
    with pa.ipc.new_stream(copy, cellar.schema) as stream:
        stream.write_table(cellar)
    try:
        done = subprocess.run(
            _SANDBOX,
            input=copy.getbuffer(),
            capture_output=True,
            timeout=limits["start_seconds"] + limits["seconds"],
            env={k: v for k, v in os.environ.items() if k in _PASSED_ON},
        )
    except subprocess.TimeoutExpired as e:
        raise FilterError(
            "sql_filter could not be tried: its process did not start in time. Try again."
        ) from e
    except OSError as e:
        raise FilterError(f"sql_filter could not be tried: its process could not be started ({e})") from e
    if done.returncode == -signal.SIGALRM:
        raise FilterError(f"sql_filter took longer than {limits['seconds']:g} seconds, and was stopped")
    if done.returncode == sandbox.TOO_MUCH_MEMORY:
        raise FilterError(f"sql_filter needed more than {limits['memory_mb']} MB of memory, and was stopped")
    if done.returncode:
        last = done.stderr.decode(errors="replace").strip().splitlines()[-1:]
        why = " ".join([f"its process ended with code {done.returncode}", *last])
        raise FilterError(f"sql_filter was stopped before it had an answer: {why[:300]}")
    answer = json.loads(done.stdout)
    if "failed" in answer:
        columns = ", ".join(contracts.load(sandbox.TABLE).columns)
        raise FilterError(f"sql_filter failed: {answer['failed'][:300]}. Columns: {columns}")
    return set(answer["bottle_ids"])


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
