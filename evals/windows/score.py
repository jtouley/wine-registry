"""How often a window is right when nobody stated the grape:  uv run python evals/windows/score.py

Hides the grape a reviewer named and compares the ageing curve a wine gets without it with the curve of that grape. Prints
the tables of README.md: shares and counts, no wine. Needs the open datasets and the tables made of them, in the lake that
WINE_REGISTRY_LAKE names: `make fetch`, then `make dbt-build`.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass

import duckdb

from wine_registry import ontology, settings
from wine_registry.ontology import normalise

YEARS = ("drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years")
AXES = ontology.axes()
Curve = tuple[int, ...]
GRAPH = ontology._current()
BLENDS = {
    (normalise(name), blend)
    for blend, called in settings.ontology("grapes")["blends_on_labels"].items()
    for name in called
}
MAY_FOLLOW = {w["word"] for w in ontology._telling_words() if w["role"] == "after_a_blend"}
GRAPE_NAMES = {n for n, g in GRAPH.grape_names.items() if not GRAPH.grapes[g].get("is_blend")}


@dataclass(frozen=True)
class Wine:
    house: str
    name: str  # normalised, without the house, the place, the grape and the year
    place: str | None
    colour: str
    grape: str

    @property
    def half(self) -> int:
        return int(hashlib.sha256(f"guess-half:{self.house}".encode()).hexdigest(), 16) % 2


def curve(grape: str | None, colour: str) -> Curve | None:
    """Of a still wine."""
    style = GRAPH.styles.get(("grape", grape or "", colour))
    known = style and not style["is_sparkling"] and style[YEARS[0]] is not None
    return tuple(style[y] for y in YEARS) if style and known else None


def _rest(title: str, *said: str | None) -> str:
    """What the title says besides the house, the place and the grape, as a label's cuvée would."""
    name = f" {normalise(title.rsplit('(', 1)[0])} "
    for part in said:
        name = name.replace(f" {normalise(part or '')} ", " ", 1)
    return " ".join(w for w in name.split() if not (len(w) == 4 and w.isdigit()))


def wines() -> list[Wine]:
    """The reviewed still reds and whites whose grape has a curve."""
    rows = duckdb.execute(
        "SELECT producer, coalesce(title, ''), appellation_label, variety, colour, grape_id FROM read_parquet("  # noqa: S608 - a fixed query, on the lake's own table
        f"'{settings.lake_dir()}/warehouse/dim_reference_wines.parquet')"
        " WHERE colour IN ('red', 'white') AND grape_id IS NOT NULL"
    ).fetchall()
    places = {label: ontology.resolve(label) for label in {row[2] for row in rows}}
    return [
        Wine(house or "", _rest(title, house, label, variety), places[label], colour, grape)
        for house, title, label, variety, colour, grape in rows
        if curve(grape, colour)
    ]


# --- the rules ------------------------------------------------------------------------------------------------------


def _usual(wine: Wine) -> list[Curve]:
    grapes = GRAPH.nodes[wine.place or ""]["grapes"]
    return [found for g in grapes if (found := curve(g, wine.colour))]


def first_usual(wine: Wine) -> Curve | None:
    return next(iter(_usual(wine)), None)


def alike(wine: Wine) -> Curve | None:
    usual = _usual(wine)
    apart = [max(years) - min(years) for years in zip(*usual, strict=True)]
    within = settings.ontology("grapes")["implied_within_years"]
    return usual[0] if usual and max(apart) <= within else None


def as_built(wine: Wine) -> Curve | None:
    return curve(GRAPH.implied.get((wine.place or "", wine.colour)), wine.colour)


def named_blend(wine: Wine) -> str | None:
    """As int_wine_traits.sql reads it from the name."""
    words = f" {wine.name} "
    if any(f" {grape} " in words for grape in GRAPE_NAMES):
        return None
    found = [
        blend
        for name, blend in BLENDS
        if f" {name} " in words and {*words.split(f" {name} ", 1)[1].split()} <= MAY_FOLLOW
    ]
    return min(found, key=lambda blend: (curve(blend, wine.colour) is None, blend), default=None)


# --- the tables -----------------------------------------------------------------------------------------------------


def _off(told: Curve | None, wine: Wine) -> int | None:
    """Years between the curves at the start of the peak or later, the most of them."""
    stated = curve(wine.grape, wine.colour)
    return max(abs(a - b) for a, b in zip(told[1:], stated[1:], strict=True)) if told and stated else None


def _structure_apart(wine: Wine) -> float:
    grapes = (GRAPH.implied[wine.place or "", wine.colour], wine.grape)
    told, stated = (GRAPH.styles["grape", grape, wine.colour] for grape in grapes)
    return max(abs(told[axis] - stated[axis]) for axis in AXES)


def _tell(off: Sequence[int]) -> tuple[str, str]:
    share = (sum(o <= 2 for o in off), sum(o >= 5 for o in off))
    return (f"{share[0] / len(off):.0%}", f"{share[1] / len(off):.0%}") if off else ("-", "-")


def _halves(found: Iterable[tuple[Wine, int | None]], among: Sequence[Wine]) -> list[str]:
    """How many get a window, how many of these are within 2 years and how many 5 or more off, by half."""
    kept = [(w.half, off) for w, off in found if off is not None]
    per_half = [[off for h, off in kept if h == half] for half in (0, 1)]
    told = [f"{len(off) / sum(w.half == h for w in among):.0%}" for h, off in enumerate(per_half)]
    return [f"{len(kept):,}", " / ".join(told)] + [
        " / ".join(parts) for parts in zip(*map(_tell, per_half), strict=True)
    ]


def _table(*rows: Sequence[str]) -> Iterator[str]:
    head, *body = (f"| {' | '.join(row)} |" for row in rows)
    yield from (head, "|" + "---|" * len(rows[0]), *body, "")


def _of_places(among: list[Wine]) -> Iterator[str]:
    rules: dict[str, Callable[[Wine], Curve | None]] = {
        "the first usual grape": first_usual,
        "only where the usual grapes age alike": alike,
        "and the rules name grapes, as built": as_built,
    }
    head = ("Rule", "Wines with a window", "Share", "Within 2 years", "5 or more off")
    found = {rule: [(w, _off(f(w), w)) for w in among] for rule, f in rules.items()}
    yield from _table(head, *((rule, *_halves(told, among)) for rule, told in found.items()))

    built = [(w, off) for w, off in found["and the rules name grapes, as built"] if off is not None]
    whole = {
        "name every grape allowed": True,
        "leave room for others, or name one not known here": False,
    }
    rows = []
    for title, complete in whole.items():
        some = [(w, o) for w, o in built if GRAPH.nodes[w.place or ""]["prescribed_is_complete"] == complete]
        rows.append((title, *_halves(some, among)))
    yield from _table(("The rules of the place", *head[1:]), *rows)

    by_place: dict[tuple[str | None, str], list[int]] = defaultdict(list)
    for wine, off in built:
        by_place[wine.place, wine.colour].append(off)
    sizes = sorted(by_place.values(), key=len, reverse=True)
    rows = [
        (title, f"{len(some)}", f"{sum(map(len, some)):,}", *_tell([o for offs in some for o in offs]))
        for title, some in (("all", sizes), ("the five largest", sizes[:5]), ("the others", sizes[5:]))
    ]
    yield from _table(("As built, by place and colour", "Places", "Wines", *head[3:]), *rows)
    good = sum(sum(o <= 2 for o in offs) / len(offs) for offs in sizes) / len(sizes)
    yield f"Every place counted alike, {good:.0%} are within 2 years."
    apart = [_structure_apart(w) for w, _ in built]
    near, far = (sum(o <= 1 for o in apart) / len(apart), sum(o >= 2 for o in apart) / len(apart))
    yield (
        f"The structure comes from the same grape: for {near:.0%} of the wines all seven values are within one point of"
        f" the stated grape's, for {far:.0%} one is two or more off."
    )
    yield ""


def _of_names(among: list[Wine]) -> Iterator[str]:
    named = [(w, blend) for w in among if (blend := named_blend(w))]
    alone = [(w, f"{w.colour}_blend") for w in among if not named_blend(w) and " blend " in f" {w.name} "]
    rows = []
    for title, some in (("which blend it is", named), ('"Blend" and no more', alone)):
        blends = [w for w, _ in some if GRAPH.grapes[w.grape].get("is_blend")]
        off = [o for w, blend in some if (o := _off(curve(blend, w.colour), w)) is not None]
        rows.append((title, f"{len(some):,}", f"{len(blends) / len(some):.0%}", *_tell(off)))
    yield from _table(
        ("The name says", "Wines", "Classed as a blend", "Within 2 years", "5 or more off"), *rows
    )


def tables() -> str:
    everything = wines()
    without_a_curve = [
        w for w in everything if w.place and ("appellation", w.place, w.colour) not in GRAPH.styles
    ]
    lines = [f"{len(without_a_curve):,} reviewed wines from places without a style of their own.", ""]
    lines += [*_of_places(without_a_curve), *_of_names(everything)]
    return "\n".join(lines).strip()


if __name__ == "__main__":
    print(tables())
