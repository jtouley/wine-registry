"""What somebody has at home of a wine they stand before in a shop. That says nothing about whether they liked it.

"Of it" is said only of what is surely the wine on the label. What may be it is told with the reason why that isn't sure,
or, when it is several wines, with what tells each from the others."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import duckdb

from ..queries import rows
from . import quoted
from .liking import Places
from .one_wine import NV, Doubt, Kind, Traits, compare, differ_in, in_words, traits

# Every wine on record, the ones that are gone too. One that was only ordered was never theirs.
_MINE = """
SELECT w.*, coalesce(c.here, 0) AS here, coalesce(b.on_order, 0) AS on_order,
    coalesce(b.was_here, true) OR w.wine_id IN (SELECT wine_id FROM fct_tasting_notes) AS had,
    coalesce(c.unknown_grapes, []) AS unknown_grapes,
    w.wine_id IN (SELECT wine_id FROM mart_review_queue WHERE kind = 'unknown_grape') AS has_unknown_grape
FROM dim_wines AS w
LEFT JOIN (
    SELECT wine_id, count(*) AS here, any_value(unknown_grapes) AS unknown_grapes
    FROM mart_cellar_current GROUP BY wine_id
) AS c USING (wine_id)
LEFT JOIN (
    SELECT wine_id, count(*) FILTER (status = 'on_order') AS on_order,
        bool_or(status NOT IN ('on_order', 'cancelled', 'arrived_broken')) AS was_here
    FROM fct_cellar_inventory WHERE is_current GROUP BY wine_id
) AS b USING (wine_id)
WHERE w.producer IS NOT NULL
ORDER BY w.vintage DESC NULLS LAST, w.producer, w.cuvee, w.wine_id
"""


@dataclass(frozen=True, eq=False)
class Mine:
    """A wine on record, and how many bottles there are of it."""

    wine: Traits
    name: str
    here: int
    on_order: int
    had: bool


@dataclass(frozen=True, eq=False)
class AtHome:
    said: str
    is_it: bool  # surely or probably, and not only a wine that it may be


@dataclass(frozen=True, eq=False)
class _Fit:
    """One that may be the wine on the label."""

    mine: Mine
    doubts: Sequence[Doubt]

    @property
    def wine(self) -> Traits:
        return self.mine.wine

    def of(self, stage: str) -> int:
        return int(self.mine.had if stage == "had" else getattr(self.mine, stage))


_IT = ("it", "probably")  # of _how_sure


def on_record(con: duckdb.DuckDBPyConnection, places: Places) -> list[Mine]:
    return [
        Mine(_traits(row, places), row["display_name"] or "", row["here"], row["on_order"], row["had"])
        for row in rows(con, _MINE)
    ]


def _traits(row: Mapping[str, Any], places: Places) -> Traits:
    return traits(
        places,
        row,
        colour=row["colour"],
        is_colour_stated=row["colour_basis"] != "grape",
        is_sparkling=bool(row["is_sparkling"]),
        year=NV if row["is_nv"] else row["vintage"],
        grapes=row["grapes"] or [],
        grape_names=row["unknown_grapes"],
        has_unknown_grape=bool(row["unknown_grapes"] or row["has_unknown_grape"]),
    )


def have(label: Traits, mine: Sequence[Mine]) -> AtHome | None:
    """Whether they have the wine on the label, are waiting for it or had it, of its year or another."""
    fits = _spelt_so([_Fit(m, doubts) for m in mine if (doubts := compare(label, m.wine)) is not None])
    stocked = [f for f in fits if f.mine.here or f.mine.on_order]
    of_the_year = [f for f in stocked if label.year in (None, f.wine.year)]
    parts = _stages(of_the_year)
    if not parts or not all(_how_sure(part, fits) in _IT for part in parts.values()):
        # Bottles of other years are told as well when it isn't clear that those of the wanted one are this wine.
        parts = _stages(stocked)
    gone = [f for f in fits if f.mine.had and f not in stocked]
    if parts:
        is_told = any(_how_sure(part, fits) == "it" for part in parts.values())
        gone = [] if is_told else [f for f in gone if not f.doubts]
    if gone:
        parts["had"] = gone
    said = " ".join(_told(label, part, fits, stage) for stage, part in parts.items())
    return AtHome(said, any(_how_sure(part, fits) in _IT for part in parts.values())) if said else None


def _spelt_so(fits: Sequence[_Fit]) -> list[_Fit]:
    """Where a name is there as the label spells it, one that is spelt a little differently is another."""
    exact = [
        f for f in fits if not any(d.kind == Kind.SPELLING and d.about in ("maker", "name") for d in f.doubts)
    ]
    return exact or [*fits]


def _stages(some: Sequence[_Fit]) -> dict[str, list[_Fit]]:
    parts = {stage: [f for f in some if f.of(stage)] for stage in ("here", "on_order")}
    return {stage: part for stage, part in parts.items() if part}


def _wines(part: Sequence[_Fit]) -> list[list[_Fit]]:
    """Those that are surely one wine together: often the years of it."""
    wines: list[list[_Fit]] = []
    for fit in part:
        same = next((w for w in wines if all(compare(f.wine, fit.wine) == [] for f in w)), None)
        if same is None:
            wines.append([fit])
        else:
            same.append(fit)
    return wines


def _how_sure(part: Sequence[_Fit], fits: Sequence[_Fit]) -> str:
    """Whether these are the wine on the label: "it", "probably", "maybe", or "several" wines that may be."""
    if len(_wines(part)) > 1:
        return "several"
    if not any(f.doubts for f in part):
        return "it"
    others = [compare(part[0].wine, f.wine) for f in fits]
    open_doubts = [d for doubts in (*others, *(f.doubts for f in part)) for d in doubts or ()]
    is_open = None in others or any(d.kind == Kind.MAYBE_ANOTHER for d in open_doubts)
    return "maybe" if is_open else "probably"


def _told(label: Traits, part: Sequence[_Fit], fits: Sequence[_Fit], stage: str) -> str:
    """One sentence on what is at home, on order or gone (`stage`)."""
    by_them = "by them from here" if _are_from_here(label, part) else "by them"
    years = _listed(part) if stage == "had" else _years(label, part)
    why = "; ".join(dict.fromkeys(d.why for f in part for d in f.doubts))
    what, had, more = {
        "it": (f"of it{years}", f"it before{years}", ""),
        "probably": (
            f"of what is probably this wine{years}",
            f"what is probably this wine{years}",
            f": {why}",
        ),
        "maybe": (f"{by_them}{years}", f"wine {by_them}{years}", f", maybe another wine: {why}"),
        "several": (by_them, f"wine {by_them}", f": {_each(label, part, stage)}"),
    }[_how_sure(part, fits)]
    count = sum(f.of(stage) for f in part)
    bottles = "1 bottle" if count == 1 else f"{count} bottles"
    start = {
        "here": f"You have {bottles} {what}",
        "on_order": f"{bottles} {what} {'is' if count == 1 else 'are'} on order",
        "had": f"You have had {had}",
    }[stage]
    return f"{start}{more}."


def _are_from_here(label: Traits, part: Sequence[_Fit]) -> bool:
    return (
        label.place is not None and label.is_appellation and all(label.place in f.wine.within for f in part)
    )


def _each(label: Traits, part: Sequence[_Fit], stage: str) -> str:
    """The wines by what tells them apart, how many there are of each, and the years unless it is the wanted one. Then what
    keeps all of them from being surely the one on the label."""
    wines = _wines(part)
    fullest = [max((f.wine for f in fits), key=_how_much_is_known) for fits in wines]
    about = differ_in(fullest)
    said = [
        f"{in_words(w, about)}{_of_years(label, fits)}".strip()
        for w, fits in zip(fullest, wines, strict=True)
    ]
    if "" in said or len(set(said)) < len(said):
        said = [quoted(fits[0].mine.name) for fits in wines]
    counts = [sum(f.of(stage) for f in fits) for fits in wines]
    each = [text if stage == "had" else f"{n} {text}" for n, text in zip(counts, said, strict=True)]
    all_doubt = [
        d.why
        for d in part[0].doubts
        if d.about not in about and all(any(x.about == d.about for x in f.doubts) for f in part)
    ]
    worked_out = {"colour"} if not label.is_colour_stated else set()
    stated = in_words(label, {*about} - worked_out, unknown=False).removeprefix("from ")
    return "; ".join([", ".join(each), *([f"the label says {stated}"] if stated else []), *all_doubt])


def _of_years(label: Traits, fits: Sequence[_Fit]) -> str:
    if all(f.wine.year == label.year for f in fits):
        return ""
    return f" ({', '.join(sorted({str(f.wine.year or 'year not known') for f in fits}))})"


def _how_much_is_known(wine: Traits) -> int:
    return sum(map(bool, (wine.colour, wine.names_a_grape, wine.place, wine.sweetness, wine.names)))


def _years(label: Traits, part: Sequence[_Fit]) -> str:
    """Nothing when they are of the wanted year."""
    if all(f.wine.year == label.year for f in part):
        return ""
    if label.year is None or any(f.wine.year == label.year for f in part):
        return _listed(part)
    return f" of another year{listed}" if (listed := _listed(part)) else " whose year is not known"


def _listed(part: Sequence[_Fit]) -> str:
    known = sorted({str(f.wine.year) for f in part if f.wine.year})
    return f" ({', '.join(known)})" if known else ""
