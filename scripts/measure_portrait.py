#!/usr/bin/env python3
"""Measure whether the portrait of a wine agrees with a review of it that was held out, and better than its kind does.

Targets are stored reviews with a year, picked by a seeded hash. The evidence of a level is found by the portrait macro
itself: for `wine` the same wine in other years, for `maker` the maker's other wines at the place, for `kind` the grape at
the place without the target's maker. Each is compared with its baseline on the targets where both have enough:
kind for wine and maker, all reviews of the grape and colour for kind. A: direction of the axes the target speaks of.
B: distance of the axes of dim_reference_wines. C: share of the five most said taste words that the target says.
`year` can't be measured so: a source has one review of a wine and year.

That compares a few reviews with the average of many, which the many win by less noise alone. So `--apart` asks another
question, on a sample that leaves out those targets: does what sets a wine apart from its kind in other years come back in
the year held out? Words: those of the evidence said at a clearly higher rate than by the kind (smoothed towards it), their
hit rate in the target against the kind's rate of the same words (lift). Axes: the kind's mean moved towards the wine's by
n/(n+k), k chosen on a part of the sample that is not reported, against the kind's mean alone.

Usage: measure_portrait.py <lake folder> [--targets N] [--apart]
"""

from __future__ import annotations

import argparse
import random
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import duckdb

from wine_registry import portrait, queries, settings, warehouse
from wine_registry.lake import Lake

AXES = ("acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice")
LEVELS = ("wine", "maker", "kind")
TOGETHER = 500
COUNTS = (1, 2, 3, 5, 10)


_TARGETS = "has_text AND vintage IS NOT NULL AND len(codes) > 0 AND colour IS NOT NULL"


def targets(con: duckdb.DuckDBPyConnection, count: int, seed: str = "20261225", left_out: int = 0) -> None:
    """The first `count` reviews by the seeded hash, without the first `left_out` of the first measurement."""
    con.execute(
        f"""
        CREATE TEMP TABLE targets AS
        WITH used AS (
            SELECT reference_id FROM mart_review_words WHERE {_TARGETS}
            ORDER BY md5('20261225' || reference_id) LIMIT {left_out}
        )
        SELECT row_number() OVER (ORDER BY md5('{seed}' || reference_id))::INTEGER AS subject_id, *
        FROM mart_review_words ANTI JOIN used USING (reference_id)
        WHERE {_TARGETS}
        QUALIFY subject_id <= {count}
        """  # noqa: S608
    )


def evidence(con: duckdb.DuckDBPyConnection, first: int) -> list[dict[str, Any]]:
    """The reviews of every level for one batch of targets, the target itself and its year left out."""
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE batch AS
        SELECT subject_id, maker_key, list_filter(core, lambda w: NOT list_contains(place_words, w)) AS name, core,
            place_words, place_key, place_key AS at_place, false AS at_country, colour,
            CASE WHEN grape_id IS NULL THEN []::VARCHAR[] ELSE [grape_id] END AS grapes, grape_id AS kind_grape, vintage
        FROM targets WHERE subject_id > ? AND subject_id <= ?
        """,
        [first, first + TOGETHER],
    )
    query = portrait.sql("mart_review_words", "batch", only_evidence=True)
    return queries.rows(
        con,
        f"""
        WITH found AS ({query})
        SELECT f.subject_id, f.level, f.source_id, f.codes, w.acidity, w.minerality, w.body, w.tannin, w.oak_level,
            w.fruit_ripeness, w.aromatic_spice
        FROM found AS f
        INNER JOIN targets AS t USING (subject_id)
        INNER JOIN mart_review_words AS r ON r.reference_id = f.source_id
        INNER JOIN dim_reference_wines AS w ON w.reference_id = f.source_id
        WHERE f.source_id <> t.reference_id
            AND CASE f.level WHEN 'wine' THEN r.vintage IS DISTINCT FROM t.vintage
                WHEN 'kind' THEN r.maker_key <> t.maker_key ELSE true END
        """,  # noqa: S608
    )


class Summary:
    """What a set of reviews says, as the measures need it."""

    def __init__(self) -> None:
        self.codes: Counter[str] = Counter()
        self.axes: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        self.reviews = 0

    def add(self, codes: Iterable[str], axes: Mapping[str, float | None], times: int = 1) -> None:
        self.codes.update({code: times for code in codes})
        self.reviews += times
        for axis, value in axes.items():
            if value is not None:
                self.axes[axis][0] += value * times
                self.axes[axis][1] += times

    def tastes(self) -> list[str]:
        said = [(c, n) for c, n in self.codes.items() if c.startswith("taste:")]
        return [c for c, _ in sorted(said, key=lambda x: (-x[1], x[0]))[:5]]


def _direction(codes: Sequence[str], of: Summary) -> float | None:
    """On the axes the target speaks of, the share where the evidence's majority says the same; silent is half."""
    found = []
    for code in (c for c in codes if c[-1] in "+-"):
        other = code[:-1] + ("-" if code[-1] == "+" else "+")
        same, against = of.codes[code], of.codes[other]
        found.append(0.5 if same == against else float(same > against))
    return _mean(found)


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def measures(target: Mapping[str, Any], of: Summary) -> tuple[float | None, float | None, float | None]:
    apart = [
        abs(target[a] - of.axes[a][0] / of.axes[a][1])
        for a in AXES
        if target[a] is not None and of.axes[a][1]
    ]
    words, said = of.tastes(), {c for c in target["codes"] if c.startswith("taste:")}
    share = len(said & set(words)) / len(words) if words else 0.0
    return _direction(target["codes"], of), _mean(apart), share if said else None


def interval(differences: Sequence[float]) -> tuple[float, float, float]:
    """The mean difference and its paired bootstrap interval at 95 %."""
    rng = random.Random(1)  # noqa: S311
    n = len(differences)
    means = sorted(sum(rng.choices(differences, k=n)) / n for _ in range(1000))
    return sum(differences) / n, means[24], means[974]


def of_grape_and_colour(con: duckdb.DuckDBPyConnection) -> dict[tuple[str, str], Summary]:
    found: dict[tuple[str, str], Summary] = defaultdict(Summary)
    for row in queries.rows(
        con,
        f"""
        SELECT r.grape_id, r.colour, r.codes, {", ".join(f"w.{a}" for a in AXES)}
        FROM mart_review_words AS r INNER JOIN dim_reference_wines AS w USING (reference_id)
        WHERE r.has_text AND r.grape_id IS NOT NULL AND r.colour IS NOT NULL
        """,  # noqa: S608
    ):
        found[row["grape_id"], row["colour"]].add(row["codes"], {a: row[a] for a in AXES})
    return found


def _levels_of(con: duckdb.DuckDBPyConnection, first: int) -> dict[int, dict[str, Summary]]:
    found: dict[int, dict[str, Summary]] = defaultdict(lambda: defaultdict(Summary))
    for row in evidence(con, first):
        found[row["subject_id"]][row["level"]].add(row["codes"], {a: row[a] for a in AXES})
    return found


def _paired(
    target: Mapping[str, Any],
    levels: Mapping[str, Summary],
    broad: Mapping[tuple[str, str], Summary],
    needs: int,
) -> Iterator[tuple[str, int, tuple[Any, Any]]]:
    """For each level of one target with a baseline that has enough: the level, its reviews, and both measures."""
    for level in LEVELS:
        mine = levels.get(level)
        base = broad.get((target["grape_id"], target["colour"])) if level == "kind" else levels.get("kind")
        if mine and base and base.reviews >= needs:
            yield level, mine.reviews, (measures(target, mine), measures(target, base))


def _wanted(con: duckdb.DuckDBPyConnection) -> dict[int, dict[str, Any]]:
    return {
        row["subject_id"]: row
        for row in queries.rows(
            con,
            f"""
            SELECT t.subject_id, t.codes, t.grape_id, t.colour, {", ".join(f"w.{a}" for a in AXES)}
            FROM targets AS t INNER JOIN dim_reference_wines AS w USING (reference_id)
            """,  # noqa: S608
        )
    }


def compare(con: duckdb.DuckDBPyConnection, count: int) -> None:
    targets(con, count)
    wanted = _wanted(con)
    broad = of_grape_and_colour(con)
    pairs: dict[tuple[str, int], list[tuple[Any, Any]]] = defaultdict(list)
    enough = settings.config("search")["portrait"]["enough"]
    for first in range(0, len(wanted), TOGETHER):
        for subject, levels in _levels_of(con, first).items():
            for level, reviews, result in _paired(wanted[subject], levels, broad, enough["kind"]):
                for at_least in {*COUNTS, enough.get(level, 1)}:
                    if reviews >= at_least:
                        pairs[level, at_least].append(result)
    report(pairs, enough)


def _cells(found: Sequence[tuple[Any, Any]]) -> tuple[list[str], list[float]]:
    """Each measure as "level / baseline", and the paired differences of the last, the words."""
    cells, differences = [], []
    for measure in range(3):
        both = [
            (a[measure], b[measure]) for a, b in found if a[measure] is not None and b[measure] is not None
        ]
        cells.append(f"{sum(a for a, _ in both) / len(both):.3f} / {sum(b for _, b in both) / len(both):.3f}")
        differences = [a - b for a, b in both]
    return cells, differences


def report(pairs: Mapping[tuple[str, int], Sequence[tuple[Any, Any]]], enough: Mapping[str, int]) -> None:
    print(
        "level | at least | targets | A level / baseline | B level / baseline | C level / baseline | C diff (95 %)"
    )
    for level, count in sorted(pairs, key=lambda k: (LEVELS.index(k[0]), k[1])):
        found = pairs[level, count]
        cells, differences = _cells(found)
        mean, low, high = interval(differences)
        rule = " <- rule" if count == enough.get(level) else ""
        print(
            f"{level} | {count} | {len(found)} | {' | '.join(cells)} | {mean:+.3f} ({low:+.3f}, {high:+.3f}){rule}"
        )


# --- what sets a wine apart ------------------------------------------------------------------------------------------

APART = ("wine", "maker")
REPORTED, TUNING = 6000, 4000  # targets of the report, then those that only choose k
KS = (1, 2, 4, 8, 16, 32)
AT_LEAST, PRIOR, TIMES, ABOVE = (
    2,
    5,
    1.5,
    0.05,
)  # rule2: reviews, pseudocount, rate over the kind's, and by so much


def _sets_apart(evidence: Summary, kind: Summary) -> dict[str, float]:
    """The words the evidence says clearly more than the kind, each with the kind's share of it."""
    found = {}
    for code, said in evidence.codes.items():
        rate = kind.codes[code] / kind.reviews
        smoothed = (said + PRIOR * rate) / (evidence.reviews + PRIOR)
        counted = code.startswith(("taste:", "sweet:", "made:")) and said >= AT_LEAST
        if counted and smoothed >= max(TIMES * rate, rate + ABOVE):
            found[code] = rate
    return found


def _axis_errors(
    target: Mapping[str, Any], evidence: Summary, kind: Summary
) -> dict[int, tuple[float, float]] | None:
    """For each k the mean error over the axes of the kind moved towards the evidence, and of the kind alone."""
    found: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for axis in AXES:
        if target[axis] is None or not evidence.axes[axis][1] or not kind.axes[axis][1]:
            continue
        of_kind = kind.axes[axis][0] / kind.axes[axis][1]
        total, n = evidence.axes[axis]
        for k in KS:
            moved = of_kind + n / (n + k) * (total / n - of_kind)
            found[k].append((abs(target[axis] - moved), abs(target[axis] - of_kind)))
    if not found:
        return None
    return {k: (sum(a for a, _ in v) / len(v), sum(b for _, b in v) / len(v)) for k, v in found.items()}


def _apart_of(
    con: duckdb.DuckDBPyConnection, wanted: Mapping[int, Mapping[str, Any]], needs: int
) -> Iterator[tuple[int, str, Any, Any]]:
    """For each target and level with enough evidence and kind: the words' hits and expected, and the axis errors."""
    for first in range(0, len(wanted), TOGETHER):
        for subject, levels in _levels_of(con, first).items():
            kind = levels.get("kind")
            if kind and kind.reviews >= needs:
                yield from _of_target(subject, wanted[subject], levels, kind)


def _of_target(
    subject: int, target: Mapping[str, Any], levels: Mapping[str, Summary], kind: Summary
) -> Iterator[tuple[int, str, Any, Any]]:
    for level in APART:
        evidence = levels.get(level)
        if evidence and evidence.reviews >= AT_LEAST:
            words = _sets_apart(evidence, kind)
            hits = (sum(w in target["codes"] for w in words), sum(words.values())) if words else None
            yield subject, level, hits, _axis_errors(target, evidence, kind)


def _lift(found: Sequence[tuple[float, float]]) -> tuple[float, float, float]:
    """Hits over what the kind would give, and its paired bootstrap interval at 95 %."""
    rng = random.Random(1)  # noqa: S311
    ratios = []
    for _ in range(1000):
        drawn = rng.choices(found, k=len(found))
        ratios.append(sum(h for h, _ in drawn) / sum(e for _, e in drawn))
    ratios.sort()
    return sum(h for h, _ in found) / sum(e for _, e in found), ratios[24], ratios[974]


def apart(con: duckdb.DuckDBPyConnection) -> None:
    targets(con, REPORTED + TUNING, seed="20261226", left_out=REPORTED)
    wanted = _wanted(con)
    enough = settings.config("search")["portrait"]["enough"]
    found = list(_apart_of(con, wanted, enough["kind"]))
    for level in APART:
        errors = [(subject, e) for subject, of, _, e in found if of == level and e]
        tuning = [e for subject, e in errors if subject > REPORTED]
        k = min(KS, key=lambda k: sum(e[k][0] for e in tuning) / len(tuning))
        report_axes = [e[k] for subject, e in errors if subject <= REPORTED]
        differences = [moved - alone for moved, alone in report_axes]
        mean, low, high = interval(differences)
        print(
            f"{level} axes: k {k} ({len(tuning)} tuning), {len(report_axes)} targets, error"
            f" {sum(m for m, _ in report_axes) / len(report_axes):.4f} against"
            f" {sum(a for _, a in report_axes) / len(report_axes):.4f}, difference {mean:+.4f} ({low:+.4f}, {high:+.4f})"
        )
        words = [h for subject, of, h, _ in found if of == level and h and subject <= REPORTED]
        lift, low, high = _lift(words)
        print(
            f"{level} words: {len(words)} targets with one, hit rate {sum(h for h, _ in words):.0f} hits against"
            f" {sum(e for _, e in words):.1f} expected, lift {lift:.3f} ({low:.3f}, {high:.3f})"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("lake", type=Path)
    parser.add_argument("--targets", type=int, default=6000)
    parser.add_argument("--apart", action="store_true")
    args = parser.parse_args()
    with warehouse.connect(Lake(args.lake)) as con:
        if args.apart:
            apart(con)
        else:
            compare(con, args.targets)


if __name__ == "__main__":
    main()
