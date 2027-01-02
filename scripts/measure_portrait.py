#!/usr/bin/env python3
"""Measure whether what sets a wine apart from its kind in other years comes back in a year held out.

Targets are stored reviews with a year, picked by a seeded hash. The evidence is found by the portrait's own query: for
`wine` the same wine in other years, for `maker` the maker's other wines at the place, for the kind the grape at the place
without the maker. Words: those of the evidence said at a clearly higher rate than by the kind (smoothed towards it), their
hit rate in the target against the kind's rate of the same words (lift). Axes: the kind's mean moved towards the wine's by
n/(n+k), k chosen on a part of the sample that is not reported, against the kind's mean alone. A year's own reviews can't be
measured: a source has one review of a wine and year.

Usage: measure_portrait.py <lake folder>
"""

from __future__ import annotations

import argparse
import random
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import duckdb

from wine_registry import portrait, queries, settings, warehouse
from wine_registry.lake import Lake

AXES = ("acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice")
TOGETHER = 500


_TARGETS = "has_text AND vintage IS NOT NULL AND len(codes) > 0 AND colour IS NOT NULL"


def targets(con: duckdb.DuckDBPyConnection, count: int, seed: str = "20261225", left_out: int = 0) -> None:
    """The first `count` reviews by the seeded hash, without the first `left_out` of an earlier measurement's."""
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


def what_each_can_say(con: duckdb.DuckDBPyConnection) -> str:
    """The portrait's query over `batch`, up to the step that says which review speaks of what."""
    asked, last = portrait.query(con), "int_portrait_evidence"
    if asked is None:
        raise SystemExit("the tables hold no query for portraits: run `wine-registry build`")
    names = [*asked.steps]
    steps = {name: asked.steps[name] for name in names[: names.index(last) + 1]}
    # The columns that `evidence` reads.
    asked = replace(
        asked, steps=steps, gives=dict.fromkeys(("subject_id", "level", "source_id", "codes"), "")
    )
    return asked.sql(portrait.relations(asked), {portrait.SUBJECTS: "batch"})


def evidence(con: duckdb.DuckDBPyConnection, first: int) -> list[dict[str, Any]]:
    """The reviews of every level for one batch of targets, the target itself and its year left out."""
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE batch AS
        SELECT r.subject_id::VARCHAR AS subject_id, r.vintage, {portrait.AS_SUBJECT}
        FROM targets AS r WHERE r.subject_id > ? AND r.subject_id <= ?
        """,  # noqa: S608
        [first, first + TOGETHER],
    )
    query = what_each_can_say(con)
    return queries.rows(
        con,
        f"""
        WITH found AS ({query})
        SELECT t.subject_id, f.level, f.source_id, f.codes, w.acidity, w.minerality, w.body, w.tannin, w.oak_level,
            w.fruit_ripeness, w.aromatic_spice
        FROM found AS f
        INNER JOIN targets AS t ON t.subject_id::VARCHAR = f.subject_id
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


def interval(differences: Sequence[float]) -> tuple[float, float, float]:
    """The mean difference and its paired bootstrap interval at 95 %."""
    rng = random.Random(1)  # noqa: S311
    n = len(differences)
    means = sorted(sum(rng.choices(differences, k=n)) / n for _ in range(1000))
    return sum(differences) / n, means[24], means[974]


def _levels_of(con: duckdb.DuckDBPyConnection, first: int) -> dict[int, dict[str, Summary]]:
    found: dict[int, dict[str, Summary]] = defaultdict(lambda: defaultdict(Summary))
    for row in evidence(con, first):
        found[row["subject_id"]][row["level"]].add(row["codes"], {a: row[a] for a in AXES})
    return found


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


APART = ("wine", "maker")
REPORTED, TUNING = 6000, 4000  # targets of the report, then those that only choose k
KS = (1, 2, 4, 8, 16, 32)
APART_RULE = settings.config("search")["portrait"]["apart"]


def _sets_apart(evidence: Summary, kind: Summary) -> dict[str, float]:
    """The words the evidence says clearly more than the kind, each with the kind's share of it."""
    found, rule = {}, APART_RULE
    for code, said in evidence.codes.items():
        rate = kind.codes[code] / kind.reviews
        smoothed = (said + rule["prior"] * rate) / (evidence.reviews + rule["prior"])
        counted = code.startswith(("taste:", "sweet:", "made:")) and said >= rule["at_least"]
        if counted and smoothed >= max(rule["times"] * rate, rate + rule["above"]):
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
        if evidence and evidence.reviews >= APART_RULE["at_least"]:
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
    with warehouse.connect(Lake(parser.parse_args().lake)) as con:
        apart(con)


if __name__ == "__main__":
    main()
