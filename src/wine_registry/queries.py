"""Read-only questions about the cellar, over the marts of `warehouse.connect`."""

from __future__ import annotations

import tempfile
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date, datetime
from functools import partial
from pathlib import Path
from typing import Any

import duckdb

from . import asked as asked_for
from . import contracts, portrait, settings, upstream
from .asked import likely_grapes as likely_grapes

_CELLAR = "mart_cellar_current"
MOST = 10_000  # bottles in one answer
WINDOW = ("drink_from", "peak_start", "peak_end", "drink_by")
# What an answer about a bottle carries: what it is like, whose and where it is, and what was stated of it.
_BRIEF = (
    *(
        "bottle_id",
        "display_name",
        "colour",
        "colour_rests_on",
        "region",
        "status",
        "storage_unit",
        "storage_name",
    ),
    *(
        "rack_slot",
        "grapes",
        "usual_grapes",
        "unknown_grapes",
        "sweetness",
        "is_sparkling",
        "abv",
        "classification",
    ),
    *(
        "portrait",
        "stands",
        "note",
        "purchase_price_usd",
        "no_year_on_record",
        "serving_warning",
        "facts_from_the_web",
    ),
)
# And what it carries only when they ask how long it keeps, when to open it or how warm to serve it.
_TIMING = ("drink_status", *WINDOW, "serve_temp_min_c", "serve_temp_max_c", "decant_minutes")
_QUEUED = (
    *(
        "bottle_id",
        "display_name",
        "colour",
        "storage_unit",
        "storage_name",
        "rack_slot",
        "drink_by",
        "reason",
    ),
    *("serving_warning", "no_year_on_record", "facts_from_the_web"),
)
# Where a wine stands, said only when it says something, and the flag that makes it an estimate.
_STANDS = {
    "HOLD": ("still young", "drink_from_is_estimate"),
    "DRINK_SOON": ("to drink soon", "peak_end_is_estimate"),
    "PAST_PEAK": ("past its best", "drink_by_is_estimate"),
}
# What a likely colour is a guess from. It needs no yes of theirs.
RESTS_ON = {
    "likely_wine": "a guess from other wines of this maker and name; a label photo or a web page would settle it",
    "likely_place": "a guess from most wines of its appellation; a label photo or a web page would settle it",
}
_SHARED = ("shipping_usd", "duties_usd")  # costs of a whole order, which each bottle has a share of
# A wine that has no vintage says so in its name, and dim_wines, which would say it too, lacks wines of unknown places.
_NO_YEAR = "(vintage IS NULL AND NOT starts_with(display_name, 'NV '))"
ONE_BY_ONE = 10  # bottles an answer shows one by one; more come as a short list
_MOST_LINES = 200  # of a short list: chat apps cut a long answer off, or refuse it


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
    """Bottles in the cellar or open that meet every filter given. `words` are those of a wine: its name, place or grape."""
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


# It goes with the words, since the person may have named all of this in the same chat.
_HOW_TO_SEARCH = (
    "Search for these words, with at most the name of the wanted fact beside them. A search tells its words to strangers, so"
    " nothing else from the chat or the cellar goes into one, nor into the next: no shop, price, place it is kept in, or person."
)


def to_look_up(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, Any]]:
    """For each wine here that lacks a fact a web page may have: which, and the words to search for. These are the wine's name and
    year alone, never what was paid, a shop, a place it is kept in or a note. Reads the whole cellar, for it is small."""
    facts = settings.config("web_facts")["looked_up"]
    here = rows(
        con,
        """
        SELECT wine_id, display_name, producer IS NULL AS lacks_producer, appellation IS NOT NULL AS has_place,
            list(DISTINCT q.kind ORDER BY q.kind) AS questions
        FROM mart_cellar_current LEFT JOIN mart_review_queue AS q USING (wine_id)
        WHERE coalesce(producer, cuvee, appellation) IS NOT NULL
        GROUP BY ALL
        """,
    )
    asked = {}
    for wine in here:
        wanted = [fact for kind, fact in facts.items() if kind in wine["questions"]]
        # A place that is on record, and that the ontology doesn't know, is none to look up.
        wanted = [fact for fact in wanted if fact != "place" or not wine["has_place"]]
        if wanted := ["producer"] * wine["lacks_producer"] + wanted:
            asked[wine["wine_id"]] = {
                "wanted": wanted,
                "search_words": wine["display_name"],
                "how": _HOW_TO_SEARCH,
            }
    return asked


_CALLED = {"region": "place", "storage_unit": "kept in"}


def _all_bottles(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    return rows(
        con,
        "SELECT c.*, q.serve_temp_min_c, q.serve_temp_max_c, q.decant_minutes, q.serving_warning"
        f" FROM (SELECT *, {_NO_YEAR} AS no_year_on_record FROM mart_cellar_current) AS c"
        " LEFT JOIN mart_drink_now AS q USING (bottle_id)"
        " ORDER BY c.display_name, c.bottle_id",
    )


def told_colour(bottle: Mapping[str, Any]) -> str | None:
    """The colour as it is said: one that is only likely is never said as if somebody had stated it."""
    colour = bottle.get("colour")
    likely = str(bottle.get("colour_basis") or "").startswith("likely")
    return f"most likely {colour}" if colour and likely else colour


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


def stands(bottle: Mapping[str, Any]) -> str | None:
    """Where the wine stands in its life, when that is worth saying: nothing of one that is simply fine to open."""
    said = _STANDS.get(str(bottle.get("drink_status")))
    if not said:
        return None
    return said[0] + (", estimated" if bottle.get(said[1]) else "")


def for_people(bottle: Mapping[str, Any], *, timing: bool = False) -> dict[str, Any]:
    """A bottle without what is not known about it. `timing`: also its years, which of them are estimates, and how to
    serve it."""
    known = {
        **bottle,
        "no_year_on_record": bottle.get("no_year_on_record") or None,
        "colour": told_colour(bottle),
        "colour_rests_on": RESTS_ON.get(str(bottle.get("colour_basis"))),
        "portrait": bottle.get("portrait") or portrait.of_axes(bottle),
        "stands": stands(bottle),
        # That a wine is still says nothing that needs saying.
        "is_sparkling": bottle.get("is_sparkling") or None,
    }
    fields = _BRIEF + (_TIMING if timing else ())
    shown = {k: v for k, v in known.items() if k in fields and v not in (None, [])}
    estimated = [year for year in WINDOW if timing and bottle.get(f"{year}_is_estimate")]
    return shown | ({"estimated_years": estimated} if estimated else {})


def listed(found: Sequence[Mapping[str, Any]], *, timing: bool = False) -> dict[str, Any]:
    """Bottles for an answer: a few one by one, more of them as a short list by place, which ends somewhere."""
    if len(found) <= ONE_BY_ONE:
        return {"count": len(found), "bottles": [for_people(b, timing=timing) for b in found]}
    lines, room, left = in_short(found, timing=timing), _MOST_LINES, 0
    of_one_wine = len({b["wine_id"] for b in found}) == 1 and len(found) <= _MOST_LINES
    for place, about in lines.items():
        lines[place], left = about[:room], left + len(about[room:])
        room -= len(lines[place])
    narrow = "narrow it down by words, place or grape"
    return {
        "count": len(found),
        "bottles_with_no_year_on_record": sum(b["no_year_on_record"] for b in found),
        "wines": {place: about for place, about in lines.items() if about},
        **({"bottle_ids": _by_place(found)} if of_one_wine else {}),
        **({"lines_left_out": f"{left}: {narrow}"} if left else {}),
    }


def _by_place(bottles: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """The ids of bottles that are alike, so that some of a case can be drunk or put away."""
    ids: dict[str, list[str]] = {}
    for b in bottles:
        place = f"{_place(b)}{', open' if b['status'] == 'opened' else ''}"
        ids.setdefault(place, []).append(b["bottle_id"])
    return ids


def _place(bottle: Mapping[str, Any]) -> str:
    return str(bottle["storage_name"] or bottle["storage_unit"] or "no place on record")


def in_short(bottles: Sequence[Mapping[str, Any]], *, timing: bool = False) -> dict[str, list[str]]:
    """The wines in each place, one line each: name and year, colour, where it stands or with `timing` the last year to
    drink it, how many bottles."""
    lines: dict[str, list[str]] = {}
    alike = Counter(
        (
            _place(b),
            b["display_name"],
            told_colour(b) or "colour unknown",
            str(b.get("sweetness") or "").replace("_", " "),
            _until(b) if timing else stands(b) or "",
            "no year on record" if b["no_year_on_record"] else "",
            "open" if b["status"] == "opened" else "",
        )
        for b in bottles
    )
    for (place, *about), count in sorted(alike.items()):
        line = " | ".join(filter(None, [*about, f"{count} bottles" if count > 1 else ""]))
        lines.setdefault(str(place), []).append(line)
    return lines


def _until(bottle: Mapping[str, Any]) -> str:
    if not bottle["drink_by"]:
        return "no drinking window"
    return f"drink by {bottle['drink_by']}{' (estimate)' if bottle['drink_by_is_estimate'] else ''}"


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


def check_limit(limit: int) -> None:
    if not 1 <= limit <= MOST:
        raise FilterError(f"limit must be from 1 to {MOST}")


def drink_now(
    con: duckdb.DuckDBPyConnection,
    *,
    limit: int = 10,
    style: str | None = None,
    by_date: bool = False,
    but: Collection[str] = (),
) -> list[dict[str, Any]]:
    """The queue, most urgent first. `style` is a colour, 'sparkling', a grape, a place, or words of a wine. `by_date` goes by the last
    year to drink it alone, whatever else speaks for a bottle, such as being open or badly stored.

    `but` are bottle_ids to leave out, such as those that have stood open too long.

    Beside drink_by it says whether that year is an estimate: it can be one when the owner stated the peak.
    """
    check_limit(limit)
    tests = _tests(style=style).values()
    bottles = {b["bottle_id"]: b for b in _all_bottles(con)}
    kept = [i for i, b in bottles.items() if i not in but and all(test(b) for test in tests)]
    queued = rows(
        con,
        "SELECT q.*, c.storage_name, c.no_year_on_record, c.facts_from_the_web FROM mart_drink_now AS q"
        f" JOIN (SELECT *, {_NO_YEAR} AS no_year_on_record FROM mart_cellar_current) AS c USING (bottle_id)"
        " WHERE list_contains(?, bottle_id)"
        f" ORDER BY {'q.drink_by NULLS LAST, ' if by_date else ''}q.queue_position LIMIT ?",
        [kept, limit],
    )
    return queued


def queue_for_people(queue: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The queue without what is not known, nor what only a program needs. `drink_by` says the time of each bottle; the
    `reason` is left for one that is open or has no last year."""
    shown = []
    for bottle in queue:
        said = {**bottle, "colour": told_colour(bottle), "drink_by": None}
        if year := bottle.get("drink_by"):
            said["drink_by"] = f"{year}, estimated" if bottle.get("drink_by_is_estimate") else str(year)
            if not str(bottle.get("reason")).startswith("Open"):
                said["reason"] = None
        shown.append({k: said[k] for k in _QUEUED if _is_known(said.get(k))})
    return shown


def _is_known(value: Any) -> bool:
    """False says nothing that needs saying here; 0 does, such as the last year of a window."""
    return value is not None and value is not False and value != []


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


def also_on_order(con: duckdb.DuckDBPyConnection, **asked: str | None) -> dict[str, list[str]]:
    """What fits and is not here yet, so that nobody takes it for theirs to open or buys it again. Asked only where a
    bottle is kept or how far it is, there is nothing to say: that is known of one that is here."""
    of_the_wine = {k: v for k, v in asked.items() if k in ("words", "region", "grape", "style")}
    tests = _tests(**of_the_wine).values()
    if not tests and any(asked.values()):
        return {}
    waiting = rows(
        con,
        "SELECT o.*, a.hierarchy, w.is_sparkling, w.usual_grapes FROM mart_on_order AS o"
        " LEFT JOIN dim_wines AS w USING (wine_id) LEFT JOIN dim_appellations AS a USING (appellation_id)"
        " ORDER BY o.display_name",
    )
    count = Counter(b["display_name"] for b in waiting if all(test(b) for test in tests))
    lines = [f"{name} | {n} bottle{'' if n == 1 else 's'}" for name, n in count.items()]
    return {"on_order": lines[:_MOST_LINES]} if lines else {}


def orders(con: duckdb.DuckDBPyConnection, *, with_costs: bool = False) -> list[dict[str, Any]]:
    """The orders with bottles that are still to come, the oldest first. What nobody said is left out; `is_late` is there
    when the time by which one was to come has passed. The costs are those of the bottles still to come."""
    found = rows(
        con,
        "SELECT order_id, wine_id, any_value(merchant) AS merchant, min(ordered_on) AS ordered_on,"
        " any_value(expected_arrival) AS expected_arrival, any_value(display_name) AS name, count(*) AS bottles,"
        " round(sum(purchase_price_usd), 2) AS price_of_these_usd, round(sum(shipping_usd), 2) AS shipping_usd,"
        " round(sum(duties_usd), 2) AS duties_usd,"
        " order_id IN (SELECT order_id FROM mart_review_queue WHERE kind = 'overdue_order') AS is_late"
        " FROM mart_on_order GROUP BY order_id, wine_id ORDER BY ordered_on NULLS LAST, order_id, name",
    )
    of_the_order = ("order_id", "merchant", "ordered_on", "expected_arrival", "is_late")
    of_a_wine = ("wine_id", "name", "bottles", *(("price_of_these_usd", *_SHARED) if with_costs else ()))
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
