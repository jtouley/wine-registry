"""What the person says of how they buy, in their own words: rules ("only this", "never that") and habits ("this comes and
goes"). Neither is a liking. A rule limits what is suggested for buying (taste.buying), a habit limits nothing.

Every answer names the rules that hold afterwards and what they leave out: a limit that they did not mean would otherwise
go unnoticed. How fast a kind of wine leaves the cellar and comes back would say something too, but can't be worked out
from the events while the day of recording stands for the day of buying.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime
from typing import Any

from .. import contracts, ontology, settings
from ..ingest import change, wines
from ..lake import Lake
from . import buying, names, vocabulary
from .remarks import after

HABITS = "raw_buying_habits"
_KIND = ("place", "grape", "colour", "is_sparkling")
_GIVEN = ("place", "place_heard", "grape", "grape_heard", "colour", "is_sparkling")
_KEPT = ("part", "habit", *_KIND, "not_known")
_SAID = {
    "usually": "you often buy {}",
    "seldom": "you seldom buy {}",
    "comes_and_goes": "{} is drunk up and bought anew",
    "stays": "{} is mostly left lying",
}

Statement = Sequence[Mapping[str, Any]]  # its lines


def say(
    lake: Lake,
    words: str,
    parts: Sequence[Mapping[str, Sequence[Mapping[str, Any]]]],
    *,
    said_on: date | None = None,
    until: date | None = None,
    said_by: str | None = None,
    replaces: Sequence[str] = (),
) -> dict[str, Any]:
    """Keep rules and habits in their words.

    One of `parts` for each limit: kinds of wine under `only`, or under `never` and `except`, and under `within` where the
    limit applies. "Of German wine only Riesling, everything else from Italy" is [{"within": [Germany], "only": [Riesling]},
    {"only": [Italy]}]; "nothing from Spain except Priorat" is [{"never": [Spain], "except": [Priorat]}]. Habits go under
    `usually`, `seldom`, `comes_and_goes` or `stays`. A kind has a `place`, a `grape`, a `colour` or `is_sparkling`, or
    several that hold together; `place_heard` and `grape_heard` are the words for a name that was misheard. A name that the
    ontology lacks belongs in it too, as they said it. "I would never buy Rioja" is no `only`, and "I don't usually" is
    `seldom`: the line said back is how they notice.

    `until` is the last day of what they mean for a time. `said_by` is who said it, when that is somebody else, another
    assistant say. `replaces` are the statements that this one takes the place of: a longer list, or a change of mind.
    When `ask` is there, it doesn't count until their answer goes to `confirm`. Raises ValueError, with nothing written, for
    what their words don't bear out.
    """
    words, said_on, said_by = words.strip(), said_on or settings.today(), (said_by or "").strip() or None
    if not words:
        raise ValueError("Nothing was written: what did they say?")
    if said_on > settings.today():
        raise ValueError(f"Nothing was written: {said_on} is still to come.")
    rows, asked = _checked(words, parts)
    _refuse_an_end(until, said_on)
    with change.alone(lake):
        held = standing(lake)
        for statement_id in replaces:
            _held(held, statement_id)
        same = [i for i, at in held.items() if _content(at) == _content(rows) and at[0]["words"] == words]
        if known := next((i for i in same if _is_kept_so(held, i, until, said_by, replaces)), None):
            return _answer(held, held, known, "Noted before.")
        line: dict[str, Any] = {
            "statement_id": str(uuid.uuid4()),
            "said_on": said_on,
            "until": until,
            "words": words,
        }
        line |= {"said_by": said_by, "replaces": list(dict.fromkeys([*replaces, *same])), "taken_back": False}
        others = {i: at for i, at in held.items() if i not in line["replaces"]}
        questions = [*_questions(words, rows, asked, until, said_by), *_clashes(rows, others)]
        line["to_confirm"] = " ".join(questions) or None
        line["recorded_at"] = line["noted_at"] = settings.utcnow()
        each = ({"habit_id": str(uuid.uuid4()), "position": number} for number in range(1, len(rows) + 1))
        lake.append(HABITS, [{**row, **line, **own} for row, own in zip(rows, each, strict=True)])
        noted = f"Kept, and not counted yet: {_said(rows)}." if questions else _noted(rows)
        return _answer(held, standing(lake), line["statement_id"], noted)


def confirm(
    lake: Lake,
    statement_id: str,
    *,
    said_on: date | None = None,
    until: date | None = None,
    replaces: Sequence[str] = (),
) -> dict[str, Any]:
    """They said yes to all that was asked about it: it counts from the day they said so. `until` is their answer to until when, and
    `replaces` the statements that no longer hold beside it. For a no, take it back."""
    with change.alone(lake):
        held = standing(lake)
        lines = _held(held, statement_id)
        if lines[0]["to_confirm"] is None:
            raise ValueError("Nothing was written: that counts already.")
        # What it was to replace may be gone since, by a later word of theirs that stays.
        gone = [i for i in lines[0]["replaces"] or [] if i in held]
        gone += [i for i in replaces if _held(held, i) and i not in gone]
        until = until or _day(lines[0]["until"])
        _refuse_an_end(until, settings.today())
        own, others = buying.rules_of(lines), {i: at for i, at in held.items() if i not in gone}
        if own and buying.leave_nothing([*own, *_in_force(others)]):
            raise ValueError(
                f"Nothing was written: beside {_quoted(_counting(others).values())} that would leave nothing to buy. Ask"
                " which of them still holds: give the one that doesn't in `replaces`, or take this one back."
            )
        _again(lake, lines, to_confirm=None, confirmed_on=_since(lines, said_on), until=until, replaces=gone)
        return _answer(held, standing(lake), statement_id, _noted(lines))


def take_back(
    lake: Lake, statement_id: str, *, words: str | None = None, said_on: date | None = None
) -> dict[str, Any]:
    """It no longer counts. What it took the place of holds again, and is named. `words` is how they said it."""
    with change.alone(lake):
        held = standing(lake)
        lines = _held(held, statement_id)
        for at in held.values():  # on another computer the same may have been said as well: they mean both
            if at is lines or (at[0]["words"], _content(at)) == (lines[0]["words"], _content(lines)):
                gone = {
                    "taken_back_on": _since(at, said_on),
                    "taken_back_words": (words or "").strip() or None,
                }
                _again(lake, at, taken_back=True, **gone)
        return _answer(held, standing(lake), statement_id, f"Taken back: “{lines[0]['words']}”.")


def standing(lake: Lake) -> dict[str, list[dict[str, Any]]]:
    """The lines of every statement that holds or waits for a yes, by statement_id, the oldest first.

    One that counts ends those it replaces. When two computers replaced the same one, or went on from there, the latest
    counts. fct_buying_habits has the same rule."""
    said: dict[str, list[dict[str, Any]]] = {}
    for line in sorted(
        wines.latest(lake, HABITS).values(), key=lambda one: (one["noted_at"], one["position"])
    ):
        if not line["taken_back"]:
            said.setdefault(line["statement_id"], []).append(line)
    links = [
        (later, earlier)
        for later, lines in said.items()
        if lines[0]["to_confirm"] is None
        for earlier in lines[0]["replaces"] or []
        if earlier in said
    ]
    family = {statement_id: statement_id for statement_id in said}
    for later, earlier in links:
        one, other = family[later], family[earlier]
        family = {i: one if head == other else head for i, head in family.items()}
    ended = {earlier for _, earlier in links}
    order = sorted(said, key=lambda i: (max(line["recorded_at"] for line in said[i]), i))
    latest = {family[i]: i for i in order if i not in ended}
    return {i: said[i] for i in order if latest.get(family[i]) == i}


# --- the checks -------------------------------------------------------------------------------------------------------


def _checked(words: str, parts: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """The rows, and what in them is not surely what they said."""
    rows: list[dict[str, Any]] = []
    asked: list[str] = []
    wrong: list[str] = []
    allowed = contracts.enum(HABITS, "habit")
    for number, part in enumerate(parts, 1):
        found = [
            f"there is no {habit!r}: it is {', '.join(allowed)}" for habit in part if habit not in allowed
        ]
        found += _incomplete(part)
        for habit, kinds in part.items():
            for kind in kinds:
                row = dict.fromkeys(_KEPT) | {"part": number, "habit": habit}
                found += _problems(row, kind, words, asked)
                rows.append(row)
        wrong += [f"part {number}: {problem}" for problem in found]
    if wrong:
        raise ValueError(f"Nothing was written. {'; '.join(wrong)}. Put it right and send all of it again.")
    if not rows:
        raise ValueError("Nothing was written: it names no kind of wine.")
    if buying.leave_nothing(buying.rules_of([row | {"words": words} for row in rows])):
        raise ValueError("Nothing was written: no wine at all is left by that. Is it what they said?")
    return rows, list(dict.fromkeys(asked))


def _incomplete(part: Mapping[str, Any]) -> Iterator[str]:
    if part.get("within") and not (part.get("only") or part.get("never")):
        yield "`within` says where an `only` or a `never` applies, and there is none"
    if part.get("except") and not part.get("never"):
        yield "`except` goes with `never`; what an `only` leaves out is a `never` of its own"


def _problems(row: dict[str, Any], given: Mapping[str, Any], words: str, asked: list[str]) -> Iterator[str]:
    """What is wrong with one kind of wine, which goes into `row`. What isn't sure is added to `asked`."""
    yield from (f"there is no field {name!r}" for name in given if name not in _GIVEN)
    colours = contracts.enum(HABITS, "colour")
    row["colour"], row["is_sparkling"] = given.get("colour"), given.get("is_sparkling")
    if row["colour"] not in (None, *colours):
        yield f"colour is one of {', '.join(colours)}"
    elif row["colour"] and not _is_told(words, *_colour_words(row["colour"])):
        asked.append(buying.Kind(colour=row["colour"]).called)
    if row["is_sparkling"] not in (None, True, False):
        yield "is_sparkling is true, false or left out"
    elif row["is_sparkling"] is not None and not _is_told(words, *_sparkling_words()):
        asked.append(buying.Kind(sparkling=row["is_sparkling"]).called)
    if all(given.get(part) is None for part in _KIND):
        yield "it names no place, grape or colour"
    for kind in ("place", "grape"):
        if given.get(kind) is not None:
            yield from _name_problems(row, kind, str(given[kind]), given.get(f"{kind}_heard"), words, asked)


def _name_problems(
    row: dict[str, Any], kind: str, given: str, heard: str | None, words: str, asked: list[str]
) -> Iterator[str]:
    named = {"aspect_kind": kind, "term": vocabulary.term_id(kind, given), "heard": heard}
    if named["term"] is None:
        called = heard or given
        if not vocabulary.stands_in(called, words):
            yield f"they did not say {called[:60]!r}"
        row["not_known"] = called
        return
    yield from vocabulary.name_problems(named, words)
    row[kind] = named["term"]
    if named.get("name_is") == names.TO_CONFIRM:
        asked.append(ontology.name(kind, named["term"]))


def _colour_words(colour: str) -> Iterator[str]:
    file = settings.ontology("colour_words")
    yield from (*file["words"].get(colour, ()), *file["phrases"].get(colour, ()), file["names"][colour])
    yield from {"rose": ("pink",)}.get(colour, ())


def _sparkling_words() -> Iterator[str]:
    yield from settings.ontology("name_normalisation")["sparkling_words"]
    yield from (*settings.ontology("taste_words")["bubbles"], "still")


def _is_told(words: str, *by: str) -> bool:
    said = f" {ontology.normalise(words)} "
    return any(f" {ontology.normalise(word)} " in said for word in by)


def _refuse_an_end(until: date | None, first: date) -> None:
    if until and until < first:
        raise ValueError(f"Nothing was written: {until} is over already.")


def _questions(
    words: str, rows: Statement, asked: Sequence[str], until: date | None, said_by: str | None
) -> Iterator[str]:
    """What they have to answer before the statement counts."""
    is_rule = any(row["habit"] in buying.ROLES for row in rows)
    if asked:
        yield f"Did you mean {buying.listed(asked)}?"
    if missing := [f"“{row['not_known']}”" for row in rows if row["not_known"]]:
        yield f"{buying.listed(missing)} is not in my list of places and grapes: should the rest count without it?"
    if is_rule and until is None and _is_told(words, *settings.ontology("taste_words")["for_a_time"]):
        yield "Until when?"
    if said_by:
        yield "Do you want that as a rule of yours?" if is_rule else "Is that so?"


def _clashes(rows: Statement, others: Mapping[str, Statement]) -> Iterator[str]:
    """Rules in force that shut out what this one says they buy, or the other way round."""
    own = buying.rules_of([{**row, "words": ""} for row in rows])
    against = [
        at for at in _counting(others).values() if buying.shut_each_other_out(own, buying.rules_of(at))
    ]
    if against:
        yield f"That doesn't go with {_quoted(against)}: does the new one take its place, or do both hold?"
    elif own and buying.leave_nothing([*own, *_in_force(others)]):
        yield f"With {_quoted(_counting(others).values())} that leaves nothing to buy: which of them still holds?"


# --- what is in force, and how it is said -----------------------------------------------------------------------------


def _held(held: Mapping[str, list[dict[str, Any]]], statement_id: str) -> list[dict[str, Any]]:
    if statement_id in held:
        return held[statement_id]
    raise ValueError(f"Nothing was written: no statement {str(statement_id)[:60]!r} holds.")


def _content(lines: Statement) -> list[tuple[Any, ...]]:
    return sorted((tuple(line[name] for name in _KEPT) for line in lines), key=repr)


def _is_kept_so(
    held: Mapping[str, Statement],
    statement_id: str,
    until: date | None,
    said_by: str | None,
    replaces: Sequence[str],
) -> bool:
    """Whether a statement in the same words is there already in just this way: a call can be sent twice."""
    line = held[statement_id][0]
    same_end = _day(line["until"]) == until and line["said_by"] == said_by
    if line["to_confirm"] is None:
        return same_end and not replaces
    return same_end and set(replaces) <= set(line["replaces"] or [])


def _again(lake: Lake, lines: Statement, **changed: Any) -> None:
    """The same lines once more, later than they were, with what changed."""
    same = {name: _day(lines[0][name]) for name in ("said_on", "until", "confirmed_on")}
    times = {"noted_at": datetime.fromisoformat(lines[0]["noted_at"]), "recorded_at": after(lines)}
    lake.append(HABITS, [{**line, **same, **times, **changed} for line in lines])


def _since(lines: Statement, said_on: date | None) -> date:
    """The day of a later word about a statement."""
    day, first = said_on or settings.today(), date.fromisoformat(lines[0]["said_on"])
    if not first <= day <= settings.today():
        raise ValueError(f"Nothing was written: {day} is before they said it, or still to come.")
    return day


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _counting(held: Mapping[str, Statement]) -> dict[str, Statement]:
    """Those with a rule that is in force today."""
    today = settings.today().isoformat()
    return {
        i: lines
        for i, lines in held.items()
        if lines[0]["to_confirm"] is None and (lines[0]["until"] or today) >= today and buying.rules_of(lines)
    }


def _in_force(held: Mapping[str, Statement]) -> list[buying.Rule]:
    return [rule for lines in _counting(held).values() for rule in buying.rules_of(lines)]


def _quoted(statements: Iterable[Statement]) -> str:
    return buying.listed(f"“{lines[0]['words']}”" for lines in statements)


def _said(rows: Statement) -> str:
    """All of a statement in plain words, so that they can object."""
    said = [rule.said for rule in buying.rules_of([{**row, "words": ""} for row in rows])]
    for habit, line in _SAID.items():
        if kinds := [buying.kind_of(row) for row in rows if row["habit"] == habit and not row["not_known"]]:
            said.append(line.format(buying.listed(kinds)))
    return "; ".join(said) or "in your words"


def _noted(rows: Statement) -> str:
    is_rule = any(row["habit"] in buying.ROLES for row in rows)
    return f"Noted as {'a rule for buying' if is_rule else 'a habit, not as a taste'}: {_said(rows)}."


def _answer(
    before: Mapping[str, Statement], now: Mapping[str, Statement], statement_id: str, noted: str
) -> dict[str, Any]:
    """What to say back: what was noted, which rules hold now, and what they leave out together."""
    answer = {
        "statement_id": statement_id,
        "noted": noted,
        "ask": now[statement_id][0]["to_confirm"] if statement_id in now else None,
    }
    rules, earlier = _counting(now), _counting(before)
    if not buying.rules_of([*now.get(statement_id, ()), *before.get(statement_id, ())]):
        return answer | {"rules": _by_id(rules)}
    lines = [noted]
    own = {at[0]["words"] for at in (before.get(statement_id), now.get(statement_id)) if at}
    if gone := [at for i, at in earlier.items() if i not in now and at[0]["words"] not in own]:
        lines.append(f"{_quoted(gone)} no longer {_hold(gone)}.")
    if again := [at for i, at in rules.items() if i not in earlier and i != statement_id]:
        lines.append(f"{_quoted(again)} {_hold(again)} again: is that right?")
    if kept := [at for i, at in rules.items() if i in earlier and i != statement_id]:
        lines.append(f"{_quoted(kept)} {_hold(kept)} {'as well' if statement_id in rules else 'as before'}.")
    in_force = _in_force(now)
    if in_force:
        lines.append(f"Not suggested for buying now: {'; '.join(rule.leaves_out for rule in in_force)}.")
    elif earlier:
        lines.append("No rule for buying holds now.")
    if buying.leave_nothing(in_force):
        lines.append("Together that leaves nothing to buy: which of them still holds?")
    return answer | {"noted": " ".join(lines), "rules": _by_id(rules)}


def _by_id(rules: Mapping[str, Statement]) -> list[dict[str, str]]:
    return [{"statement_id": i, "words": lines[0]["words"]} for i, lines in rules.items()]


def _hold(statements: Sequence[Statement]) -> str:
    return "holds" if len(statements) == 1 else "hold"
