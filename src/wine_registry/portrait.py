"""What a wine is like, put together from what stored reviews say (dbt/macros/portrait.sql), and said in words.

The cellar's own wines have their row in mart_wine_summaries. For a wine that look_up_wine found, the same steps are run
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
# What each level rests on; that of the very wine and year is put together by _of_the_year.
OF = {
    "year": "this very wine, of this year",
    "wine": "reviews of this wine in other years, not in this one",
    "maker": "reviews of the maker's other wines there, not of this wine",
    "kind": "other makers' wines of this grape at its appellation, not this wine",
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
def _steps() -> Any:
    """The portrait macros of the dbt project, so that the tables and an answer put reviews together in one way."""
    folder = jinja2.FileSystemLoader(settings.DBT / "macros")
    # An HTML file would be escaped. This is SQL, in which a < has to stay one.
    escaped = jinja2.select_autoescape(
        enabled_extensions=("html", "xml"), default=False, default_for_string=False
    )
    return jinja2.Environment(loader=folder, autoescape=escaped).get_template("portrait.sql").module


def sql(
    reviews: str, subjects: str, rules: Mapping[str, Any] | None = None, *, only_evidence: bool = False
) -> str:
    """The steps of the int_portrait_* models in one query; only_evidence stops at what each review can say."""
    rules, step = rules or settings.config("search")["portrait"], _steps()
    house = step.portrait_house(reviews, subjects)
    evidence = step.portrait_evidence("house", reviews, subjects)
    if only_evidence:
        return f"WITH house AS ({house}), evidence AS ({evidence}) SELECT * FROM evidence"  # noqa: S608
    return f"""
        WITH house AS ({house}),
        evidence AS ({evidence}),
        chosen AS ({step.portrait_level("evidence", rules)}),
        said AS ({step.portrait_said("evidence", "chosen", subjects, rules)}),
        sides AS ({step.portrait_sides("evidence", rules)}),
        apart AS ({step.portrait_apart("sides", rules)})
        {step.portrait_whole(subjects, "chosen", "said", "apart")}
        """  # noqa: S608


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
                r.core, r.house_name, r.house_kind, r.place_words, r.place_key, r.place_key AS at_place, false AS at_country, r.colour,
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
    con: duckdb.DuckDBPyConnection, wine_ids: Sequence[str], *, counts: bool = False
) -> dict[str, dict[str, Any]]:
    """The portrait of each of these wines of the cellar that has one, by wine_id; with `counts`, how many say each."""
    try:
        rows = queries.rows(
            con,
            "SELECT * FROM mart_wine_summaries WHERE wine_id IN (SELECT unnest(?::VARCHAR[]))",
            [list(wine_ids)],
        )
    except WarehouseError:  # tables of an older version have no such mart
        return {}
    held = queries.rows(
        con, "SELECT * FROM dim_wines WHERE wine_id IN (SELECT unnest(?::VARCHAR[]))", [list(wine_ids)]
    )
    axes = {wine["wine_id"]: of_axes(wine) or {} for wine in held}
    found = {}
    for row in rows:
        alone = axes.get(row["wine_id"], {})
        # Where reviews speak, of the axes alone only what is on record for this wine is left to say.
        if row["level"]:
            alone = {key: value for key, value in alone.items() if key == "on_record"}
        if said := alone | (worded(row, row["vintage"], counts=counts) or {}):
            found[row["wine_id"]] = said
    return found


def on_bottles(con: duckdb.DuckDBPyConnection, bottles: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """These bottles, each with what reviews and pages say of its wine as its `portrait`, when the wines are only a few.
    A bottle without it gets the one of its axes (queries.for_people)."""
    wines = {b["wine_id"] for b in bottles}
    said = of_wines(con, [*wines]) if 0 < len(wines) <= FEW else {}
    return [{**b, "portrait": said[b["wine_id"]]} if b["wine_id"] in said else dict(b) for b in bottles]


def add(
    con: duckdb.DuckDBPyConnection,
    answers: Sequence[dict[str, Any]],
    found: Sequence[Sequence[tuple[Sequence[str], int | None]]],
) -> None:
    """Give the wines of look_up_wine's answers their portraits, when only a few would get one. `found` has for each
    answer the reference_ids and the year asked for of its outside wines. A wine that is only alike gets none: it may be
    another."""
    own = of_wines(con, [w["wine_id"] for a in answers for w in a["in_the_cellar"]])
    pairs = [
        (entry, rows)
        for answer, of_answer in zip(answers, found, strict=True)
        for entry, rows in zip(answer["wines"], of_answer, strict=True)
        if entry["how_sure"] != "only alike"
    ]
    of_them = zip(pairs, of_found(con, [rows for _, rows in pairs]), strict=True)
    given = [(entry, said) for (entry, _), said in of_them if said]
    given += [(e, own[e["wine_id"]]) for a in answers for e in a["in_the_cellar"] if e["wine_id"] in own]
    if len(given) > FEW:
        return
    for entry, said in given:
        entry["portrait"] = said


def worded(row: Mapping[str, Any], vintage: int | None, *, counts: bool = False) -> dict[str, Any] | None:
    """A row of the macro in words; None when there is nothing to say. Its two parts never mix: what is said of the wine
    or of its kind, and what set other years apart from that kind. With `counts`, each word with how many say it."""
    portrait = _of_the_level(row, vintage, counts) if row["level"] else {}
    if apart := _set_apart(row, vintage):
        portrait["sets_it_apart"] = apart
    return portrait or None


def _of_the_level(row: Mapping[str, Any], vintage: int | None, counts: bool) -> dict[str, Any]:
    level = row["level"]
    said = [code.rsplit(" ", 1) for code in row["said"]]
    of = _of_the_year(row, vintage) if level == "year" else OF[level]
    key = "typical_of_its_kind" if level == "kind" else "they_say"
    found = {"of": of} | {what: row[what] for what in ("reviews", "pages") if row.get(what)}
    if heard := _sentence(said, counts) or ("" if row["disagrees"] else _UNCOUNTED):
        found[key] = heard
    if years := _years(row.get("year_from"), row.get("year_to")):
        found["years"] = years
    if row["disagrees"]:
        found["they_disagree_on"] = ", ".join(_axis_name(axis) for axis in row["disagrees"])
    return found


def _of_the_year(row: Mapping[str, Any], vintage: int | None) -> str:
    """What the reviews and pages of the very wine are of: a page need not name a year, and a wine need not have one."""
    reviews, pages, unyeared = row.get("reviews"), row.get("pages"), row.get("pages_without_year") or 0
    what = "reviews and pages" if reviews and pages else "pages" if pages else "reviews"
    if not reviews and pages == unyeared:
        return "pages of this wine that name no year"
    if vintage is None:
        return f"{what} of this wine that name no year"
    of = f"{what} of {OF['year']}"
    return f"{of}; pages that name no year among them: {unyeared}" if unyeared else of


def _set_apart(row: Mapping[str, Any], vintage: int | None) -> dict[str, Any] | None:
    if not (codes := row.get("sets_apart")):
        return None
    found = {
        "of": _WHATEVER_THE_YEAR
        if row["apart_level"] == "wine" and vintage is None
        else OF[row["apart_level"]],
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


def _sentence(said: Sequence[Sequence[str]], counts: bool) -> str:
    """ "high acidity, lemon", or with `counts` "high acidity (7), lemon (5)", the tastes and the making cut short."""
    groups: dict[str, list[str]] = {"": [], "taste": [], "sweet": [], "made": []}
    for code, times in said:
        kind, _, word = code.rpartition(":")
        said_as = word if kind else _axis_word(code)
        groups[kind].append(f"{said_as} ({times})" if counts else said_as)
    parts = groups[""] + groups["taste"][:_TASTES] + groups["sweet"][:_FEW_WORDS]
    if made := groups["made"][:_FEW_WORDS]:
        parts.append(f"made: {', '.join(made)}")
    return ", ".join(parts)


def _axis_word(code: str) -> str:
    axis, end = code[:-1], "high" if code.endswith("+") else "low"
    return str(settings.config("recommendations")["explain"]["words"][axis][end])


def _axis_name(axis: str) -> str:
    return axis.replace("_level", "").replace("_", " ")
