#!/usr/bin/env python3
"""Measure how often the search is right, on the questions of scripts/search_questions.py.

Of the questions whose wine is in the data: how often it comes first, and among the first five. Of those whose wine or whole
producer was taken out of the data: how often a wine is given as found all the same. And how often the first is given as the
same wine, not as one that is only alike, and is another. Each with its Wilson interval at 95%.
Choose settings with `tune` only; `test` is for the numbers that are reported.

Usage: measure_search.py <lake folder> <questions.json> <tune|test> [--show N]
"""

from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import duckdb

from wine_registry import search, warehouse
from wine_registry.lake import Lake

FIRST = 5


def wilson(hits: int, of: int, z: float = 1.96) -> tuple[float, float]:
    """The interval a share lies in, given `hits` out of `of`."""
    share, spread = hits / of, z * z / of
    middle = (share + spread / 2) / (1 + spread)
    half = z * math.sqrt(share * (1 - share) / of + spread / (4 * of)) / (1 + spread)
    return max(middle - half, 0.0), min(middle + half, 1.0)


def without(lake: Lake, reference_ids: Iterable[str]) -> duckdb.DuckDBPyConnection:
    """The lake's search tables without the wines of these rows, nor the words that only they have."""
    con = warehouse.connect(lake)
    con.execute(
        "CREATE TEMP TABLE gone AS SELECT DISTINCT unnest(?::VARCHAR[]) AS reference_id",
        [list(reference_ids)],
    )
    con.execute(
        """
        CREATE TEMP TABLE kept_names AS SELECT * FROM mart_wine_names WHERE wine_number NOT IN (
            SELECT wine_number FROM (SELECT wine_number, unnest(reference_ids) AS reference_id FROM mart_wine_names)
            SEMI JOIN gone USING (reference_id))
        """
    )
    con.execute(
        """
        CREATE TEMP TABLE kept_words AS SELECT word, producers, list(n ORDER BY n) AS wine_numbers
        FROM (SELECT word, producers, unnest(wine_numbers) AS n FROM mart_wine_words)
        WHERE n IN (SELECT wine_number FROM kept_names) GROUP BY word, producers
        """
    )
    for kind in ("names", "words"):
        con.execute(f"DROP VIEW mart_wine_{kind}")
        con.execute(f"ALTER TABLE kept_{kind} RENAME TO mart_wine_{kind}")
    return con


def measured(
    con: duckdb.DuckDBPyConnection, questions: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    known, rows = search.known_words(con), []
    for kind, asked in questions.items():
        for question in asked:
            start = time.perf_counter()
            [near] = search.outside(con, [search.understood(question["query"], known)], known)
            found = search.hits(near)
            right = [bool(set(f.wine["reference_ids"]) & set(question["ids"])) for f in found]
            sure = bool(found) and not search.doubts(found[0], found)
            rows.append(
                {
                    "kind": kind,
                    "seconds": time.perf_counter() - start,
                    "found": bool(found),
                    "first": right[:1] == [True],
                    "among the first five": any(right[:FIRST]),
                    "as the same wine": sure,
                    "wrongly as the same wine": sure and not right[0],
                    "best": f"{found[0].wine['producer']} | {found[0].wine['name']}" if found else None,
                }
                | question
            )
    return rows


def share(rows: Sequence[dict[str, Any]], what: str) -> str:
    hits = sum(row[what] for row in rows)
    low, high = wilson(hits, len(rows))
    return f"{hits / len(rows):6.1%} ({low:.1%} to {high:.1%}, {hits} of {len(rows)})"


def report(rows: Sequence[dict[str, Any]]) -> None:
    by_kind, by_form = defaultdict(list), defaultdict(list)
    for row in rows:
        by_kind[row["kind"]].append(row)
        by_form[row["kind"], row["form"]].append(row)
    for what in ("first", "among the first five", "found", "as the same wine", "wrongly as the same wine"):
        print(f"{'present, ' + what:42}", share(by_kind["present"], what))
    for kind in ("absent_producer", "absent_wine"):
        for what in ("found", "wrongly as the same wine"):
            print(f"{kind + ', ' + what:42}", share(by_kind[kind], what))
    for (kind, form), some in sorted(by_form.items()):
        print(f"  {kind}, {form}: {share(some, 'first' if kind == 'present' else 'found')}")
    seconds = sorted(row["seconds"] for row in rows)
    print(
        f"seconds: half under {seconds[len(rows) // 2]:.2f}, 95% under {seconds[int(len(rows) * 0.95)]:.2f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("lake", type=Path)
    parser.add_argument("questions", type=Path)
    parser.add_argument("side", choices=("tune", "test"))
    parser.add_argument("--show", type=int, default=0, help="print so many of the wrong answers of each kind")
    args = parser.parse_args()
    questions = json.loads(args.questions.read_text(encoding="utf-8"))[args.side]
    gone = [i for kind in ("absent_producer", "absent_wine") for q in questions[kind] for i in q["ids"]]
    rows = measured(without(Lake(args.lake), gone), questions)
    report(rows)
    for kind in questions:
        wrong = [
            r for r in rows if r["kind"] == kind and not r["first"] and (kind == "present" or r["found"])
        ]
        for row in wrong[: args.show]:
            print(f"{kind}: {row['query']!r} gave {row['best']}")


if __name__ == "__main__":
    main()
