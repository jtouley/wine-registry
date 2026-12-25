"""What the person says of how they buy: rules ("only this", "never that") and habits ("this comes and goes").

Neither is a liking. A rule limits what is suggested for buying, and nothing that is suggested from their own cellar; a
habit limits nothing. It is all by their words: how fast a kind of wine leaves the cellar and comes back would say
something too, but can't be worked out from the events while the day of recording stands for the day of buying.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import groupby
from typing import Any

import duckdb

from .. import contracts, ontology, queries, settings
from ..ingest import change, wines
from ..lake import Lake
from . import names, vocabulary
from .remarks import after

HABITS = "raw_buying_habits"
RULES = ("only", "never")
_KIND = ("place", "grape", "colour", "is_sparkling")
_FIELDS = ("habit", "place", "place_heard", "grape", "grape_heard", "colour", "is_sparkling")
_SAID = {
    "only": "you buy only {}",
    "never": "you never buy {}",
    "usually": "you often buy {}",
    "comes_and_goes": "{} is drunk up and bought anew",
    "stays": "{} is mostly left lying",
}


@dataclass(frozen=True)
class Kind:
    """A kind of wine. Every part that is given has to hold."""

    place: str | None = None  # an appellation_id, of a country or a region too
    grape: str | None = None
    colour: str | None = None
    sparkling: bool | None = None

    def holds(
        self, places: Collection[str], grapes: Collection[str], colour: str | None, is_sparkling: bool | None
    ) -> bool:
        """Whether a wine is of this kind. `places` are its own and all that this lies in. A grape or a colour that
        nobody knows is not the one they named; a wine that nobody calls sparkling is still."""
        return (
            (self.place is None or self.place in places)
            and (self.grape is None or self.grape in grapes)
            and (self.colour is None or self.colour == colour)
            and (self.sparkling is None or self.sparkling == bool(is_sparkling))
        )


@dataclass(frozen=True)
class Rule:
    words: str
    only: tuple[Kind, ...]
    never: tuple[Kind, ...]

    def allows(
        self,
        places: Collection[str],
        grapes: Collection[str],
        colour: str | None,
        is_sparkling: bool | None = None,
    ) -> bool:
        """Whether they would buy it: one of the kinds that they keep to, and none that they never buy."""
        wine = (places, grapes, colour, is_sparkling)
        return (not self.only or any(k.holds(*wine) for k in self.only)) and not any(
            k.holds(*wine) for k in self.never
        )


def rules(con: duckdb.DuckDBPyConnection) -> list[Rule]:
    """The rules in force, which all have to hold. None in tables that were built before there were any."""
    sql = f"FROM fct_buying_habits WHERE to_confirm IS NULL AND habit IN {RULES} ORDER BY said_on, statement_id, habit_id"
    try:
        held = queries.rows(con, sql)
    except duckdb.CatalogException:
        return []
    return [_rule(list(lines)) for _, lines in groupby(held, key=lambda line: line["statement_id"])]


def _rule(lines: Sequence[Mapping[str, Any]]) -> Rule:
    only, never = (
        tuple(Kind(*(line[part] for part in _KIND)) for line in lines if line["habit"] == habit)
        for habit in RULES
    )
    return Rule(lines[0]["words"], only, never)


def say(
    lake: Lake,
    words: str,
    kinds: Sequence[Mapping[str, Any]],
    *,
    said_on: date | None = None,
    said_by: str | None = None,
    replaces: str | None = None,
) -> dict[str, Any]:
    """Keep a rule or a habit in their words. Each of `kinds` has a `habit` and what kind of wine it is of: `place`,
    `grape`, `colour`, `is_sparkling`; `place_heard` and `grape_heard` are the words for a name that was misheard.

    It doesn't count yet when a name only sounds like their words, or when it is `said_by` somebody else, another assistant
    say: the answer then asks, and `confirm` takes their yes. A longer or a shorter list `replaces` the one before. Raises
    ValueError, with nothing written, for what their words don't bear out.
    """
    if not (words := words.strip()):
        raise ValueError("Nothing was written: what did they say?")
    rows, asked = _checked(words, kinds)
    said_by = (said_by or "").strip() or None
    question = _question(rows, asked, said_by)
    with change.alone(lake):
        held = standing(lake)
        if known := _noted_before(held, words, rows):
            return {
                "statement_id": known["statement_id"],
                "noted": "Noted before.",
                "ask": known["to_confirm"],
            }
        earlier = _held(held, replaces) if replaces else []
        statement = {"statement_id": str(uuid.uuid4()), "said_on": said_on or settings.today()}
        statement |= {"words": words, "said_by": said_by, "to_confirm": question}
        statement |= {"replaces": replaces, "taken_back": False, "recorded_at": after(earlier)}
        lake.append(HABITS, [{**row, **statement, "habit_id": str(uuid.uuid4())} for row in rows])
    noted = _noted(rows, question is None)
    return {"statement_id": statement["statement_id"], "noted": noted, "ask": question}


def _question(rows: Sequence[Mapping[str, Any]], asked: Sequence[str], said_by: str | None) -> str | None:
    """What they have to say yes to before the statement counts."""
    questions = [f"Did you mean {_listed(asked)}?"] if asked else []
    if said_by:
        is_rule = any(row["habit"] in RULES for row in rows)
        questions.append("Do you want that as a rule of yours?" if is_rule else "Is that so?")
    return " ".join(questions) or None


def _noted_before(
    held: Mapping[str, Sequence[Mapping[str, Any]]], words: str, rows: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """The statement that says the same in the same words: a call can be sent twice."""
    kinds = [_kind_of(row) for row in rows]
    same = (
        at[0] for at in held.values() if at[0]["words"] == words and [_kind_of(line) for line in at] == kinds
    )
    return next(same, None)


def confirm(lake: Lake, statement_id: str) -> dict[str, Any]:
    """They said yes: it counts from now on, and what it replaces no longer does. For a no, take it back."""
    with change.alone(lake):
        lines = _held(standing(lake), statement_id)
        if lines[0]["to_confirm"] is None:
            raise ValueError("Nothing was written: that counts already.")
        _again(lake, lines, to_confirm=None)
        return {"statement_id": statement_id, "noted": _noted(lines, True), "ask": None}


def take_back(lake: Lake, statement_id: str) -> dict[str, Any]:
    """It no longer counts. What it replaced holds again."""
    with change.alone(lake):
        lines = _held(standing(lake), statement_id)
        _again(lake, lines, taken_back=True)
        return {"statement_id": statement_id, "noted": f"Taken back: “{lines[0]['words']}”.", "ask": None}


def standing(lake: Lake) -> dict[str, list[dict[str, Any]]]:
    """The lines of every statement that holds, by statement_id, the oldest first; fct_buying_habits has the same rule."""
    by_statement: dict[str, list[dict[str, Any]]] = {}
    for line in sorted(wines.latest(lake, HABITS).values(), key=lambda line: line["recorded_at"]):
        if not line["taken_back"]:
            by_statement.setdefault(line["statement_id"], []).append(line)
    counts = {key: lines[0] for key, lines in by_statement.items() if lines[0]["to_confirm"] is None}
    replaced = {line["replaces"] for line in counts.values()}
    latest = {line["replaces"] or key: key for key, line in counts.items()}.values()
    return {
        key: lines
        for key, lines in by_statement.items()
        if key not in replaced and (key not in counts or key in latest)
    }


def _held(held: Mapping[str, list[dict[str, Any]]], statement_id: str) -> list[dict[str, Any]]:
    if statement_id in held:
        return held[statement_id]
    raise ValueError(f"Nothing was written: no statement {str(statement_id)[:60]!r} holds.")


def _again(lake: Lake, lines: Sequence[Mapping[str, Any]], **changed: Any) -> None:
    same = {"said_on": date.fromisoformat(lines[0]["said_on"]), "recorded_at": after(lines)}
    lake.append(HABITS, [{**line, **same, **changed} for line in lines])


def _checked(words: str, kinds: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """The rows, and the names in them that only sound like the words."""
    if not kinds:
        raise ValueError("Nothing was written: it names no kind of wine.")
    rows: list[dict[str, Any]] = []
    asked: list[str] = []
    wrong: list[str] = []
    for number, kind in enumerate(kinds, 1):
        row = {name: kind.get(name) for name in _FIELDS}
        wrong += [f"kind {number}: {problem}" for problem in _problems(row, kind, words, asked)]
        rows.append({name: row[name] for name in ("habit", *_KIND)})
    if wrong:
        raise ValueError(f"Nothing was written. {'; '.join(wrong)}. Put it right and send all of it again.")
    return rows, list(dict.fromkeys(asked))


def _problems(row: dict[str, Any], given: Mapping[str, Any], words: str, asked: list[str]) -> Iterator[str]:
    """What is wrong with one kind of wine. A name is replaced by its id, and added to `asked` when it isn't sure."""
    yield from (f"there is no field {name!r}" for name in given if name not in _FIELDS)
    for name in ("habit", "colour"):
        allowed = contracts.enum(HABITS, name)
        if row[name] not in allowed and not (name == "colour" and row[name] is None):
            yield f"{name} is one of {', '.join(allowed)}"
    if row["is_sparkling"] not in (None, True, False):
        yield "is_sparkling is true, false or left out"
    if all(row[part] is None for part in _KIND):
        yield "it names no place, grape or colour"
    for kind in ("place", "grape"):
        if row[kind] is None:
            continue
        named = {
            "aspect_kind": kind,
            "term": vocabulary.term_id(kind, str(row[kind])),
            "heard": row[f"{kind}_heard"],
        }
        if named["term"] is None:
            yield f"the ontology has no {kind} {str(row[kind])[:60]!r}"
            continue
        yield from vocabulary.name_problems(named, words)
        row[kind] = named["term"]
        if named.get("name_is") == names.TO_CONFIRM:
            asked.append(ontology.name(kind, named["term"]))


def _kind_of(row: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(row[name] for name in ("habit", *_KIND))


def _noted(rows: Sequence[Mapping[str, Any]], counts: bool) -> str:
    """The line to say back, so that they can object."""
    said = [
        _SAID[habit].format(_listed([_called(row) for row in rows if row["habit"] == habit]))
        for habit in dict.fromkeys(row["habit"] for row in rows)
    ]
    is_rule = any(row["habit"] in RULES for row in rows)
    what = "a rule for buying" if is_rule else "a habit, not as a taste"
    return f"{f'Noted as {what}' if counts else 'Kept, and not counted yet'}: {'; '.join(said)}."


def _called(row: Mapping[str, Any]) -> str:
    sparkling = {True: "sparkling", False: "still", None: None}[row["is_sparkling"]]
    colour = {"rose": "rosé"}.get(row["colour"], row["colour"])
    what = ontology.name("grape", row["grape"]) if row["grape"] else "wine"
    where = f"from {ontology.name('place', row['place'])}" if row["place"] else None
    return " ".join(filter(None, (sparkling, colour, what, where)))


def _listed(parts: Sequence[str]) -> str:
    return " and ".join(filter(None, (", ".join(parts[:-1]), parts[-1])))
