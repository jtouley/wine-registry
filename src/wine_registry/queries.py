"""Read-only questions about the cellar, over the marts of `warehouse.connect`."""

from __future__ import annotations

import re
import threading
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any

import duckdb

from . import contracts, ontology

FILTER_SECONDS = 5.0
_PLACES = "country, region, appellation, hierarchy"
_MOST = 10_000  # bottles in one answer
WINDOW = ("drink_from", "peak_start", "peak_end", "drink_by")
# What a list of bottles needs; the rest is there on request.
_BRIEF = (
    *("bottle_id", "display_name", "colour", "region", "status", "storage_unit", "storage_name", "rack_slot"),
    *("drink_status", *WINDOW, "purchase_price_usd", "no_year_on_record"),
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
    *("glass", "serving_warning", "no_year_on_record"),
)
_OUTSIDE = (
    *("title", "producer", "vintage", "variety", "colour", "country", "region", "appellation_label"),
    *("price_usd", "rating", "abv", "note_text", "corpus"),
)
# A wine that has no vintage says so in its name, and dim_wines, which would say it too, lacks wines of unknown places.
_NO_YEAR = "(vintage IS NULL AND NOT starts_with(display_name, 'NV '))"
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
        con,
        f"SELECT *, {_NO_YEAR} AS no_year_on_record FROM mart_cellar_current WHERE {' AND '.join(where)}"
        " ORDER BY display_name, bottle_id",
        params,
    )
    if words and words.strip():
        asked = _words(words)
        found = [r for r in found if _has(r, asked)]
    if sql_filter and sql_filter.strip():
        keep = _bottles_matching(con, sql_filter)
        found = [r for r in found if r["bottle_id"] in keep]
    return found


def for_people(bottle: Mapping[str, Any], *, full: bool = False) -> dict[str, Any]:
    """A bottle without what is not known about it, in short or in full; and which years of its window are estimates."""
    known = {**bottle, "no_year_on_record": bottle.get("no_year_on_record") or None}
    shown = {k: v for k, v in known.items() if v is not None and (full or k in _BRIEF)}
    flags = [f"{year}_is_estimate" for year in WINDOW]
    kept = {k: v for k, v in shown.items() if k not in flags}
    estimated = [year for year, flag in zip(WINDOW, flags, strict=True) if bottle.get(flag)]
    return kept | ({"estimated_years": estimated} if estimated else {})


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

    Case and accents do not count, and a word may be a part of one. An outside wine of the year asked for comes first,
    then the one whose name says the least beside the words.
    """
    _known("dim_wines", "colour", colour)
    asked = _words(words)
    mine = [for_people(b) for b in query_cellar(con, words=words) if colour in (None, b["colour"])]
    text = (
        "strip_accents(lower(concat_ws(' ', title, producer, variety, country, region, appellation_label)))"
    )
    where = [*(f"contains({text}, ?)" for _ in asked), *(["colour = ?"] if colour else [])]
    params = [*asked, *([colour] if colour else [])]
    found = rows(
        con,
        f"SELECT {', '.join(_OUTSIDE)}, count(*) OVER () AS of FROM dim_reference_wines WHERE {' AND '.join(where)}"
        " ORDER BY coalesce(vintage = ?, false) DESC, length(title), title, vintage DESC LIMIT ?",
        [*params, vintage, limit],
    )
    outside = [{k: v for k, v in wine.items() if k != "of" and v is not None} for wine in found]
    for wine in outside:
        if "note_text" in wine:
            wine["note_text"] = wine["note_text"][:_NOTE_SHOWN]
    return {
        "in_the_cellar": mine,
        "outside_wines": outside,
        "outside_wines_found": found[0]["of"] if found else 0,
    }


def _words(text: str) -> list[str]:
    if not (words := re.findall(r"[^\W_]+", _folded(text))):
        raise FilterError("Give at least one word of the wine's name.")
    return words


def _has(bottle: Mapping[str, Any], words: Sequence[str]) -> bool:
    named = filter(None, (bottle["display_name"], bottle["hierarchy"], *(bottle["grapes"] or ())))
    text = _folded(" ".join(named))
    return all(word in text for word in words)


def _folded(text: str) -> str:
    """As DuckDB's strip_accents(lower()) has it."""
    apart = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in apart if not unicodedata.combining(c))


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


def drink_now(
    con: duckdb.DuckDBPyConnection, *, limit: int = 10, style: str | None = None, by_date: bool = False
) -> list[dict[str, Any]]:
    """The queue, most urgent first. `style` is a colour, 'sparkling', a grape or a place. `by_date` goes by the last
    year to drink it alone, whatever else speaks for a bottle, such as being open or badly stored.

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
        "SELECT q.*, c.storage_name, c.no_year_on_record FROM mart_drink_now AS q"
        f" JOIN (SELECT *, {_NO_YEAR} AS no_year_on_record FROM mart_cellar_current) AS c USING (bottle_id)"
        f" WHERE {where} ORDER BY {'q.drink_by NULLS LAST, ' if by_date else ''}q.queue_position LIMIT ?",
        [*params, limit],
    )


def queue_for_people(queue: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The queue without what is not known, nor what only a program needs."""
    return [{k: b[k] for k in _QUEUED if b.get(k) not in (None, False)} for b in queue]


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
