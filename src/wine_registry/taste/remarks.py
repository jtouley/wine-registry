"""What the person says about wine, kept word for word, with the reading of it beside.

Lines are only ever added: a remark is taken back, replaced or read again by a later line. None of this changes the
cellar.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from .. import contracts, ontology, settings
from ..ingest import change, wines
from ..lake import Lake
from . import names, phrases, vocabulary
from .vocabulary import READINGS, REMARKS

_CONTENT = (
    "words",
    "said_on",
    "kind",
    "about_kind",
    "about",
    "about_name",
    "any_vintage",
    "occasion",
    "meant_for",
    "said_by",
    "corrects",
    "replaces",
)

Aspects = Sequence[Mapping[str, Any]]


def remember(
    lake: Lake,
    words: str,
    aspects: Aspects = (),
    *,
    instructions: str | None = None,
    kind: str = "opinion",
    bottle_ids: Sequence[str] = (),
    wine_ids: Sequence[str] = (),
    winery: str | None = None,
    about_name: str | None = None,
    any_vintage: bool | None = None,
    occasion: str | None = None,
    meant_for: str = "themselves",
    said_on: date | None = None,
    said_by: str | None = None,
    corrects: Sequence[str] = (),
    replaces: str | None = None,
    fault_ruled_out: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Keep what they said, and how it was read (config/taste_prompt.md). No aspects: the words hold no feeling about wine,
    and nothing is kept.

    What it is about: bottles, wines or a winery on record, or `about_name`, what they called a wine that is not. `replaces`
    is the remark this one takes the place of; `corrects` are earlier ones on the same wine that stand, except that the
    reason given now counts for it. `said_by` is who put it in these words, when they pass on what somebody else wrote of
    their taste, "another assistant" say and never a person's name: one remark for each statement, and `vouch` takes their
    yes to all that are right. `fault_ruled_out`: they speak of a corked bottle, or of a sparkling wine that was flat, and
    what they disliked is not that. `noted` in the answer is the line to say back to them; when it asks whether they meant a name, their answer
    goes to `confirm`, which also settles a plain slip without asking. With `dry_run` nothing is written. Raises ValueError, with nothing written, for a reading their words
    don't bear out.
    """
    words = words.strip()
    _refuse_words(words, occasion, said_on)
    with change.alone(lake):
        about_kind, about = subject(lake, bottle_ids, wine_ids, winery)
        if any_vintage and about_kind != "wine":
            raise ValueError("Nothing was written: any_vintage goes with wine_ids.")
        remark = {
            "said_on": said_on or settings.today(),
            "kind": kind,
            "words": words,
            "about_kind": about_kind,
            "about": about,
            "about_name": (about_name or "").strip() or None,
            "any_vintage": any_vintage,
            "occasion": (occasion or "").strip() or None,
            "meant_for": meant_for,
            "said_by": (said_by or "").strip() or None,
            "corrects": list(dict.fromkeys(corrects)) or None,
            "replaces": replaces,
            "taken_back": False,
        }
        earlier = _said_already(lake, remark)
        if replaces is not None and not earlier:
            _refuse_to_replace(_standing(lake, replaces), remark)
        corrected = _corrected(lake, remark)
        rows = _checked(lake, remark, aspects, fault_ruled_out)
        if not aspects:
            return {"remark_id": None, "noted": "Nothing noted.", "aspects": [], "messages": []}
        if earlier and earlier in latest_readings(lake):
            again = (
                "To read the words another way, use read_again. To change what they are about, use replaces."
            )
            return {
                "remark_id": earlier,
                "noted": "This was noted before.",
                "aspects": [],
                "messages": [again],
            }
        remark_id = _keep(lake, remark, rows, instructions, earlier, dry_run)
        noted, messages = _noted(lake, remark, rows), [*_slips(rows), *_by_name_only(rows), *corrected]
        return {"remark_id": remark_id, "noted": noted, "aspects": rows, "messages": messages}


def _keep(
    lake: Lake,
    remark: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    instructions: str | None,
    earlier: str | None,
    dry_run: bool,
) -> str | None:
    """Write a remark with its reading and return its id; in a dry run only look at the lines. One that is there `earlier`
    without its reading was cut off on its way, and gets one now."""
    remark_id = earlier or str(uuid.uuid4())
    now = settings.utcnow()
    line = {**remark, "remark_id": remark_id, "recorded_at": now, "noted_at": now}
    new = {REMARKS: [] if earlier else [line], READINGS: _lines(remark_id, rows, instructions)}
    if not dry_run:
        lake.append_together(new)
        return remark_id
    for table, lines in new.items():
        for one in lines:
            contracts.complete_row(table, one)
    return None


def _refuse_words(words: str, occasion: str | None, said_on: date | None) -> None:
    if not words:
        raise ValueError("Nothing was written: what did they say?")
    longest = settings.config("recommendations")["taste"]["longest_remark"]
    if len(words) > longest:
        raise ValueError(f"Nothing was written: over {longest} characters. Keep only what is about wine.")
    if occasion and occasion.strip() and not vocabulary.stands_in(occasion, words):
        raise ValueError(f"Nothing was written: {occasion[:60]!r} in `occasion` is not in their words.")
    if said_on and said_on > settings.today():
        raise ValueError(f"Nothing was written: {said_on} is still to come.")


def read_again(
    lake: Lake,
    remark_id: str,
    aspects: Aspects,
    *,
    instructions: str | None = None,
    fault_ruled_out: bool = False,
) -> dict[str, Any]:
    """Another reading of words that are on record. The one before stays on record and no longer counts. What they said about
    a name when they were asked still holds."""
    with change.alone(lake):
        remark = _standing(lake, remark_id)
        rows = _checked(lake, remark, aspects, fault_ruled_out)
        before = latest_readings(lake).get(remark_id, [])
        answers = {
            (r["aspect_kind"], r["term"]): r["name_is"]
            for r in before
            if r["name_is"] in (names.UNDERSTOOD, names.CONFIRMED, names.NOT_MEANT)
        }
        for row in rows:
            if row["name_is"] == names.TO_CONFIRM:
                row["name_is"] = answers.get((row["aspect_kind"], row["term"]), names.TO_CONFIRM)
        lake.append(READINGS, _lines(remark_id, rows, instructions, before))
        noted = _noted(lake, remark, rows)
        return {"remark_id": remark_id, "noted": noted, "aspects": rows, "messages": _slips(rows)}


def confirm(
    lake: Lake, remark_id: str, asked: str, meant: str | None, *, was_asked: bool = True
) -> dict[str, Any]:
    """Their answer to "Did you mean Barolo?". `asked` is that name, `meant` the grape or the place they say they meant: the
    same for a yes, None for a no. Only then does it count. When they don't know, nothing is to be done.

    A plain slip that the rest of their words leaves no doubt about is settled by the assistant, without asking: the same
    name twice, and `was_asked` False. What can mean something else is theirs to say."""
    with change.alone(lake):
        remark = _standing(lake, remark_id)
        before = latest_readings(lake).get(remark_id, [])
        rows = [{name: row[name] for name in vocabulary.KEPT} for row in before]
        open_ = [
            r
            for r in rows
            if r["name_is"] in (names.TO_CONFIRM, names.UNDERSTOOD)
            and vocabulary.term_id(r["aspect_kind"], asked) == r["term"]
        ]
        if not open_:
            raise ValueError(f"Nothing was written: they were not asked about {asked[:60]!r} in that remark.")
        for row in open_:
            if was_asked:
                row |= _as_meant(row, meant) if meant else {"name_is": names.NOT_MEANT}
            else:
                row |= _as_understood(row, meant)
        lake.append(READINGS, _lines(remark_id, rows, before[0]["instructions"], before))
        # What was noted before the question need not be said again; the next question, if any, has to be asked.
        more = [row for row in rows if row["name_is"] == names.TO_CONFIRM]
        said = [] if meant else ["Then it is left out."]
        if meant or more:
            said.append(_noted(lake, remark, [*open_, *more]))
        return {"remark_id": remark_id, "noted": " ".join(said), "aspects": rows, "messages": []}


def _as_meant(row: Mapping[str, Any], meant: str) -> dict[str, Any]:
    kind = row["aspect_kind"]
    for one in (kind, "place" if kind == "grape" else "grape"):
        if key := vocabulary.term_id(one, meant):
            return {"aspect_kind": one, "term": key, "name_is": names.CONFIRMED, "sureness": "clear"}
    raise ValueError(f"Nothing was written: the ontology has no grape or place {meant[:60]!r}.")


def _as_understood(row: Mapping[str, Any], meant: str | None) -> dict[str, Any]:
    kind, key = row["aspect_kind"], row["term"]
    if (
        not meant
        or vocabulary.term_id(kind, meant) != key
        or not names.may_be_a_slip(kind, key, row["heard"])
    ):
        raise ValueError(
            f"Nothing was written: {row['heard'][:60]!r} is no plain slip for {str(meant)[:60]!r}. Ask them what they meant."
        )
    return {"name_is": names.UNDERSTOOD}


def _slips(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """What the assistant can settle by itself, before it asks them."""
    return [
        f"If “{row['heard']}” is a plain slip for {ontology.name(row['aspect_kind'], row['term'])}, and the rest of what they"
        " said leaves no doubt, don't ask: call confirm with was_asked=False, and say back what that answers. Ask them only"
        " when they could have meant something else."
        for row in rows
        if row["name_is"] == names.TO_CONFIRM
        and names.may_be_a_slip(row["aspect_kind"], row["term"], row["heard"])
    ]


def vouch(lake: Lake, remark_ids: Sequence[str], *, said_on: date | None = None) -> dict[str, Any]:
    """They said that what somebody else put so is so: these remarks count as their own from now on. What isn't so is taken
    back, and what is nearly so is said in their words, with `replaces`."""
    with change.alone(lake):
        lines = [_standing(lake, remark_id) for remark_id in dict.fromkeys(remark_ids)]
        if own := [line["words"] for line in lines if line["said_by"] is None]:
            raise ValueError(f"Nothing was written: {own[0][:60]!r} is in their own words already.")
        day = _later_day(said_on)
        new = [_again(line, confirmed_on=day) for line in lines if line["confirmed_on"] is None]
        lake.append(REMARKS, new)
        said = "; ".join(f"“{line['words']}”" for line in lines)
        return {"remark_ids": [line["remark_id"] for line in lines], "noted": f"Yours now: {said}."}


def _again(line: Mapping[str, Any], **changed: Any) -> dict[str, Any]:
    """A remark's line once more, later than it was, with what changed."""
    days = {name: line[name] and date.fromisoformat(line[name]) for name in ("said_on", "confirmed_on")}
    first = datetime.fromisoformat(line["noted_at"] or line["recorded_at"])
    return {**line, **days, "noted_at": first, "recorded_at": after([line]), **changed}


def _later_day(said_on: date | None) -> date:
    if said_on and said_on > settings.today():
        raise ValueError(f"Nothing was written: {said_on} is still to come.")
    return said_on or settings.today()


def take_back(
    lake: Lake, remark_id: str, *, words: str | None = None, said_on: date | None = None
) -> dict[str, Any]:
    """The remark no longer counts. What it replaced, if anything, stands again. `words` is how they said it."""
    with change.alone(lake):
        remark, before = _standing(lake, remark_id), standing(lake)
        # On another computer the same may have been noted as well: they mean both.
        same = [line for line in _not_taken_back(lake).values() if _content(line) == _content(remark)]
        gone = {"taken_back_on": _later_day(said_on), "taken_back_words": (words or "").strip() or None}
        lake.append(REMARKS, [_again(line, taken_back=True, **gone) for line in same])
        again = [line for key, line in standing(lake).items() if key not in before]
        messages = [
            f"What they said before counts again: “{line['words']}”. If they want that gone too, take back"
            f" {line['remark_id']}."
            for line in again
        ]
        return {"remark_id": remark_id, "noted": f"Taken back: “{remark['words']}”.", "messages": messages}


def standing(lake: Lake) -> dict[str, dict[str, Any]]:
    """The remarks that count, by remark_id: not taken back, and not replaced by one that wasn't taken back.

    Two computers that did not know of each other can have noted the same words, or replaced the same remark: then the later
    line counts, once.
    """
    said = _not_taken_back(lake)
    replaced = {line["replaces"] for line in said.values()}
    latest = {
        line["replaces"] or _content(line): line
        for key, line in sorted(said.items(), key=lambda one: (one[1]["recorded_at"], one[0]))
        if key not in replaced
    }
    return {line["remark_id"]: line for line in latest.values()}


def _not_taken_back(lake: Lake) -> dict[str, dict[str, Any]]:
    return {key: line for key, line in wines.latest(lake, REMARKS).items() if not line["taken_back"]}


def _content(line: Mapping[str, Any]) -> str:
    """What makes two lines one remark: the same words, about the same, meant the same way, on one day."""
    return repr([(column, line[column]) for column in _CONTENT])


def _standing(lake: Lake, remark_id: str) -> dict[str, Any]:
    if found := standing(lake).get(remark_id):
        return found
    raise ValueError(
        f"There is no remark {str(remark_id)[:60]!r} that counts: it may be taken back or replaced."
    )


def latest_readings(lake: Lake) -> dict[str, list[dict[str, Any]]]:
    """The latest reading of every remark that has one."""
    each: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for line in sorted(wines.latest(lake, READINGS).values(), key=lambda line: line["recorded_at"]):
        each.setdefault((line["remark_id"], line["reading_id"]), []).append(line)
    latest = sorted(each.items(), key=lambda reading: reading[1][-1]["recorded_at"])
    return {remark_id: lines for (remark_id, _), lines in latest}


def _said_already(lake: Lake, remark: Mapping[str, Any]) -> str | None:
    """A call that was sent twice is one remark."""
    now = _content({column: change.as_kept(remark[column]) for column in _CONTENT})
    return next((key for key, line in standing(lake).items() if _content(line) == now), None)


def _refuse_to_replace(earlier: Mapping[str, Any], remark: Mapping[str, Any]) -> None:
    """What somebody else wrote never takes the place of the person's own words."""
    own = earlier["said_by"] is None or earlier["confirmed_on"] is not None
    if remark["said_by"] and own:
        raise ValueError(
            f"Nothing was written: “{earlier['words'][:60]}” is theirs, and only they replace it."
        )


def _corrected(lake: Lake, remark: Mapping[str, Any]) -> list[str]:
    """What to say about the remarks that this one corrects. Raises ValueError for one that is about no wine or another one,
    and for somebody else's words, which correct nothing that they said."""
    if remark["corrects"] and remark["said_by"]:
        raise ValueError("Nothing was written: only their own words correct what they said.")
    messages = []
    for remark_id in remark["corrects"] or ():
        earlier = _standing(lake, remark_id)
        if not _of_the_same_wine(lake, remark, earlier):
            raise ValueError(f"Nothing was written: “{earlier['words'][:60]}” is not about this wine.")
        messages.append(f"“{earlier['words']}” stays, but for this wine the reason they give now counts.")
    return messages


def _of_the_same_wine(lake: Lake, one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether two remarks can be about the same wine or winery. A wine that isn't on record goes by many names: there the
    line said back shows what is corrected."""
    first, second = (
        set(remark["about"] if remark["about_kind"] == "winery" else _wine_ids(lake, remark))
        for remark in (one, other)
    )
    named = all(ids or remark["about_name"] for ids, remark in ((first, one), (second, other)))
    return named and (not first or not second or bool(first & second))


def subject(
    lake: Lake, bottle_ids: Sequence[str], wine_ids: Sequence[str], winery: str | None
) -> tuple[str | None, list[str]]:
    """What the words are about: its kind and its ids. Raises ValueError for one that is not on record."""
    given = {"bottle": list(dict.fromkeys(bottle_ids)), "wine": list(dict.fromkeys(wine_ids))}
    given["winery"] = [" ".join(winery.split())] if winery and winery.strip() else []
    named = [(kind, ids) for kind, ids in given.items() if ids]
    if len(named) > 1:
        raise ValueError("Nothing was written: give bottles, wines or a winery, not several of them.")
    if not named:
        return None, []
    kind, ids = named[0]
    if kind == "winery":
        return kind, [_producer(lake, ids[0])]
    known = change.bottles(lake) if kind == "bottle" else wines.on_record(lake)
    if missing := [i for i in ids if i not in known]:
        raise ValueError(f"Nothing was written: there is no {kind} {str(missing[0])[:80]!r} on record.")
    return kind, ids


def _checked(
    lake: Lake, remark: Mapping[str, Any], aspects: Aspects, fault_ruled_out: bool
) -> list[dict[str, Any]]:
    known = wines.on_record(lake)
    called = [remark["about_name"]] if remark["about_name"] else []
    if remark["about_kind"] == "winery":
        called += remark["about"]
    else:
        called += [_named(known[wine_id]) for wine_id in _wine_ids(lake, remark)]
    is_sparkling = any(known[wine_id].get("is_sparkling") for wine_id in _wine_ids(lake, remark))
    return vocabulary.checked(
        aspects,
        remark["words"],
        called,
        on_record=known,
        is_sparkling=is_sparkling,
        fault_ruled_out=fault_ruled_out,
    )


def _wine_ids(lake: Lake, remark: Mapping[str, Any]) -> list[str]:
    """The wines on record that the words are about, each once."""
    about = list(remark["about"] or [])
    if remark["about_kind"] == "bottle":
        held = change.bottles(lake)
        about = [held[bottle_id]["wine_id"] for bottle_id in about]
    return list(dict.fromkeys(about)) if remark["about_kind"] in ("bottle", "wine") else []


def _named(wine: Mapping[str, Any]) -> str:
    return " ".join(str(wine[part]) for part in ("vintage", *wines.NAMES) if wine.get(part))


def _producer(lake: Lake, name: str) -> str:
    """The winery as the records spell it; one that is not on record keeps the name it was given."""
    wanted = ontology.normalise(name)
    known = (wine.get("producer") for wine in wines.on_record(lake).values())
    return next((p for p in known if p and ontology.normalise(p) == wanted), name)


def _noted(lake: Lake, remark: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> str:
    """The line to say back. A wine that a comparison names by its id is called what the record calls it."""
    known = wines.on_record(lake)
    shown = [{**r, "than": _named(known[r["than"]])} if r["than"] in known else r for r in rows]
    about = [_named(known[wine_id]) for wine_id in _wine_ids(lake, remark)]
    if remark["about_kind"] == "winery":
        about = [f"all of {remark['about'][0]}"]
    if remark["about_name"] and not about:
        about = [f"“{remark['about_name']}”"]
    called = about[0] if len(about) == 1 else f"{len(about)} wines" if about else None
    if called and remark["any_vintage"]:
        called += ", any year"
    passed_on_by = remark["said_by"] if remark.get("confirmed_on") is None else None
    return phrases.noted(
        shown, kind=remark["kind"], meant_for=remark["meant_for"], about=called, said_by=passed_on_by
    )


def _by_name_only(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """What to say about another wine they judged in passing: no record says which one it is."""
    others = dict.fromkeys(row["term"] for row in rows if row["aspect_kind"] == "whole" and row["term"])
    return [
        f"“{name}” is kept by that name only. If it is on record, note what they said of it with its wine_ids."
        for name in others
    ]


def _lines(
    remark_id: str,
    rows: Sequence[Mapping[str, Any]],
    instructions: str | None,
    before: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """The lines of one reading, later than those of the one before."""
    about = {
        "reading_id": str(uuid.uuid4()),
        "remark_id": remark_id,
        "instructions": instructions or "none",
    }
    now = after(before)
    return [
        {**row, **about, "aspect_id": str(uuid.uuid4()), "recorded_at": now + timedelta(microseconds=n)}
        for n, row in enumerate(rows)
    ]


def after(lines: Sequence[Mapping[str, Any]]) -> datetime:
    """Now, or just after these lines when the clock of the computer that wrote them was ahead: the latest line counts."""
    last = max((datetime.fromisoformat(line["recorded_at"]) for line in lines), default=datetime.min)
    return max(settings.utcnow(), last + timedelta(microseconds=1))
