"""What a wine is like, put together from what stored reviews say (dbt/macros/portrait.sql), and said in words.

The cellar's own wines have their row in mart_wine_summaries. For a wine that look_up_wine found, the same macro is run
when it is asked. No review is quoted and no model is asked: words are counted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from typing import Any

import duckdb
import jinja2

from . import ontology, queries, settings
from .warehouse import WarehouseError

FEW = 6  # wines shown, at most, for an answer to carry their portraits: more would be cut off by chat apps
_FEW_WORDS = 3  # of sweetness, and of how it is made
_TASTES = 5
# What each level rests on.
OF = {
    "year": "reviews or pages of this very wine, of this year",
    "wine": "reviews of this wine in other years, not in this one",
    "maker": "reviews of the maker's other wines there, not of this wine",
    "kind": "this kind of wine (the grape at that place), not this wine",
}
_WHATEVER_THE_YEAR = "reviews of this wine, whatever the year"
_UNCOUNTED = "nothing that could be counted"
_TYPICAL = {
    "grape": "typical of its grape, nobody's words on this wine",
    "appellation": "typical of its appellation, nobody's words on this wine",
    "colour": "typical of its colour, nobody's words on this wine",
    "label": "typical of the kind of blend its name gives, nobody's words on this wine",
    "vivino": "how people on Vivino find it",
    "stated": "what is on record for this wine",
}


@cache
def macro() -> Any:
    """The portrait macro of the dbt project, so that the tables and an answer put reviews together in one way."""
    folder = jinja2.FileSystemLoader(settings.DBT / "macros")
    # An HTML file would be escaped. This is SQL, in which a < has to stay one.
    escaped = jinja2.select_autoescape(
        enabled_extensions=("html", "xml"), default=False, default_for_string=False
    )
    env = jinja2.Environment(loader=folder, autoescape=escaped)
    return getattr(env.get_template("portrait.sql").module, "portrait")  # noqa: B009


def sql(reviews: str, subjects: str, rules: Mapping[str, Any] | None = None, **more: Any) -> str:
    return str(macro()(reviews, subjects, rules or settings.config("search")["portrait"], **more))


def of_found(
    con: duckdb.DuckDBPyConnection, found: Sequence[tuple[Sequence[str], int | None]]
) -> list[dict[str, Any] | None]:
    """The portrait of each found outside wine, given by its reference_ids and the year asked for; None without one."""
    asked = [(n, i, vintage) for n, (ids, vintage) in enumerate(found) for i in ids]
    if not asked:
        return [None for _ in found]
    try:
        # The wine as its own rows name it, so that it finds itself and its maker's others as a wine of the cellar does.
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE portrait_subjects AS
            WITH asked AS (
                SELECT unnest(?::INTEGER[]) AS subject_id, unnest(?::VARCHAR[]) AS reference_id,
                    unnest(?::INTEGER[]) AS vintage
            )
            SELECT a.subject_id, r.maker_key, list_filter(r.core, lambda w: NOT list_contains(r.place_words, w)) AS name,
                r.core, r.place_words, r.place_key, r.place_key AS at_place, false AS at_country, r.colour,
                CASE WHEN r.grape_id IS NULL THEN []::VARCHAR[] ELSE [r.grape_id] END AS grapes,
                r.grape_id AS kind_grape, a.vintage
            FROM asked AS a INNER JOIN mart_review_words AS r USING (reference_id)
            QUALIFY row_number() OVER (PARTITION BY a.subject_id ORDER BY r.has_text DESC, a.reference_id) = 1
            """,
            [list(column) for column in zip(*asked, strict=True)],
        )
        said = queries.rows(con, sql("mart_review_words", "portrait_subjects"))
    except WarehouseError:  # tables of an older version have no such mart
        return [None for _ in found]
    rows = {row["subject_id"]: row for row in said}
    return [worded(rows[n], vintage) if n in rows else None for n, (_, vintage) in enumerate(found)]


def of_wines(
    con: duckdb.DuckDBPyConnection, wine_ids: Sequence[str], *, rests: bool = False
) -> dict[str, dict[str, Any]]:
    """The portrait of each of these wines of the cellar that has one, by wine_id; with `rests`, what it was made of."""
    try:
        rows = queries.rows(
            con,
            "SELECT * FROM mart_wine_summaries WHERE wine_id IN (SELECT unnest(?::VARCHAR[]))",
            [list(wine_ids)],
        )
    except WarehouseError:  # tables of an older version have no such mart
        return {}
    silent = [row["wine_id"] for row in rows if not row["level"]]
    axes = queries.rows(
        con, "SELECT * FROM dim_wines WHERE wine_id IN (SELECT unnest(?::VARCHAR[]))", [silent]
    )
    alone = {wine["wine_id"]: of_axes(wine) for wine in axes}
    found = {}
    for row in rows:
        said = (alone.get(row["wine_id"]) or {}) if not row["level"] else {}
        if said := said | (worded(row, row["vintage"]) or {}):
            made_of = {"rests_on": rests_on(row)} if rests and row["level"] else {}
            found[row["wine_id"]] = said | made_of
    return found


def of_bottles(con: duckdb.DuckDBPyConnection, bottles: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """`portraits` of the wines of these bottles by name, when they are only a few."""
    names = {b["wine_id"]: b["display_name"] for b in bottles}
    if not names or len(names) > FEW:
        return {}
    said = {names[wine_id]: found for wine_id, found in of_wines(con, [*names]).items()}
    return {"portraits": said} if said else {}


def add(
    con: duckdb.DuckDBPyConnection,
    answers: Sequence[dict[str, Any]],
    found: Sequence[Sequence[tuple[Sequence[str], int | None]]],
) -> None:
    """Give the wines of look_up_wine's answers their portraits, when only a few are shown. `found` has for each answer
    the reference_ids and the year asked for of its outside wines. A wine that is only alike gets none: it may be another."""
    if sum(len(a["wines"]) + len(a["in_the_cellar"]) for a in answers) > FEW:
        return
    own = of_wines(con, [w["wine_id"] for a in answers for w in a["in_the_cellar"]])
    pairs = [
        (entry, rows)
        for answer, of_answer in zip(answers, found, strict=True)
        for entry, rows in zip(answer["wines"], of_answer, strict=True)
        if entry["how_sure"] != "only alike"
    ]
    for (entry, _), said in zip(pairs, of_found(con, [rows for _, rows in pairs]), strict=True):
        if said:
            entry["portrait"] = said
    for answer in answers:
        for entry in answer["in_the_cellar"]:
            if said := own.get(entry["wine_id"]):
                entry["portrait"] = said


def worded(row: Mapping[str, Any], vintage: int | None) -> dict[str, Any] | None:
    """A row of the macro in words; None when there is nothing to say. Its two parts never mix: what is said of the wine
    or of its kind, and what set other years apart from that kind."""
    portrait = _of_the_level(row, vintage) if row["level"] else {}
    if apart := _set_apart(row):
        portrait["sets_it_apart"] = apart
    return portrait or None


def _of_the_level(row: Mapping[str, Any], vintage: int | None) -> dict[str, Any]:
    level = row["level"]
    said = _one_way([code.rsplit(" ", 1) for code in row["said"]], row["disagrees"])
    of = _WHATEVER_THE_YEAR if level == "wine" and vintage is None else OF[level]
    key = "typical_of_its_kind" if level == "kind" else "they_say"
    found = {"of": of, "reviews": row["reviews"] + row["pages"], key: _sentence(said) or _UNCOUNTED}
    if years := _years(row.get("year_from"), row.get("year_to")):
        found["years"] = years
    if row["disagrees"]:
        found["they_disagree_on"] = ", ".join(_axis_name(axis) for axis in row["disagrees"])
    return found


def _set_apart(row: Mapping[str, Any]) -> dict[str, Any] | None:
    if not (codes := row.get("sets_apart")):
        return None
    found = {
        "of": OF[row["apart_level"]],
        "reviews": row["apart_reviews"],
        "years": _years(row["apart_year_from"], row["apart_year_to"]),
        "words": ", ".join([code.partition(":")[2] for code in codes][:_TASTES]),
    }
    return {key: value for key, value in found.items() if value}


def _years(first: int | None, last: int | None) -> str | None:
    if not first:
        return None
    return str(first) if first == last else f"{first}-{last}"


def axis_words(codes: Iterable[str]) -> str:
    """ "acidity+", "oak_level-" in words: "high acidity, little or no oak"."""
    return ", ".join(_axis_word(code) for code in codes)


def axis_codes(wine: Mapping[str, Any]) -> list[str]:
    """The axes of a wine that are clearly high (+) or low (-). Nobody asks a white for its tannin."""
    rule = settings.config("search")["portrait"]
    found = []
    for axis in ontology.axes():
        value = wine.get(axis)
        if value is None or (axis == "tannin" and wine.get("colour") in ("white", "rose")):
            continue
        if value >= rule["high_from"] or value <= rule["low_to"]:
            found.append(axis + ("+" if value >= rule["high_from"] else "-"))
    return found


def of_axes(wine: Mapping[str, Any]) -> dict[str, str] | None:
    """The `portrait` of a row with the axes, structure_basis, stated_axes and colour; None with nothing to say."""
    codes = axis_codes(wine)
    basis = wine.get("structure_basis")
    if not codes or basis not in _TYPICAL:
        return None
    stated = [c for c in codes if c[:-1] in (wine.get("stated_axes") or [])]
    other = [c for c in codes if c not in stated]
    said = {"of": _TYPICAL[basis] if other else _TYPICAL["stated"]}
    if stated:
        said["on_record"] = axis_words(stated)
    if other:
        said["typical_of_its_kind"] = axis_words(other)
    return said


def rests_on(row: Mapping[str, Any]) -> dict[str, Any]:
    """What a portrait was made from, for explain_bottle."""
    years = row["year_from"] and f"{row['year_from']}-{row['year_to']}"
    made_of = {
        "level": row["level"],
        "reviews": row["reviews"],
        "pages": row["pages"],
        "years_of_them": years,
    }
    return {key: value for key, value in made_of.items() if value}


def _one_way(said: Sequence[Sequence[str]], disagrees: Sequence[str]) -> list[Sequence[str]]:
    """Of an axis on which they don't disagree, only what most of them say. `said` has the most said first."""
    taken: set[str] = set()
    kept: list[Sequence[str]] = []
    for code, times in said:
        axis = code[:-1] if code.endswith(("+", "-")) else code
        if axis not in taken or axis in disagrees:
            kept.append((code, times))
        taken.add(axis)
    return kept


def _sentence(said: Sequence[Sequence[str]]) -> str:
    """ "high acidity (7), lemon (5)": each with the number that say it, the tastes and the making cut short."""
    groups: dict[str, list[str]] = {"": [], "taste": [], "sweet": [], "made": []}
    for code, times in said:
        kind, _, word = code.rpartition(":")
        groups[kind].append(f"{word if kind else _axis_word(code)} ({times})")
    parts = groups[""] + groups["taste"][:_TASTES] + groups["sweet"][:_FEW_WORDS]
    if made := groups["made"][:_FEW_WORDS]:
        parts.append(f"made: {', '.join(made)}")
    return ", ".join(parts)


def _axis_word(code: str) -> str:
    axis, end = code[:-1], "high" if code.endswith("+") else "low"
    return str(settings.config("recommendations")["explain"]["words"][axis][end])


def _axis_name(axis: str) -> str:
    return axis.replace("_level", "").replace("_", " ")
