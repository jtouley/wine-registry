"""What the person says about wine, kept word for word, with the reading of it beside.

Lines are only ever added: a remark is taken back, replaced or read again by a later line. None of this changes the
cellar.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from .. import contracts, ontology, settings
from ..ingest import change, wines
from ..lake import Lake
from . import names, phrases, telling, vocabulary
from .vocabulary import READINGS, REMARKS

# What makes two lines one remark: the same words, about the same, meant the same way, on one day.
_SAID = (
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
)

Aspects = Sequence[Mapping[str, Any]]
OF_A_FAULTY_BOTTLE = (
    "That bottle was faulty: their words are kept, and count neither against the wine nor for their taste."
)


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
    their taste: one remark for each statement, and `vouch` takes their yes to all that are right. Two wines of which they
    say different things are two remarks. `fault_ruled_out`: they speak of a corked bottle, and what they disliked is not
    that. `noted` in the answer is the line to say back to them. With `dry_run` nothing is written. Raises ValueError, with
    nothing written, for a reading their words don't bear out.

    The same words with `replaces` are another reading of that remark, as when they were asked which name they meant.
    """
    words = words.strip()
    _refuse_words(words, occasion, said_on)
    with change.alone(lake):
        about_kind, about = subject(lake, bottle_ids, wine_ids, winery)
        if any_vintage and about_kind != "wine":
            raise ValueError("Nothing was written: any_vintage goes with wine_ids.")
        remark = {
            "said_on": said_on or _the_day_of(lake, replaces, words) or settings.today(),
            "kind": kind,
            "words": words,
            "about_kind": about_kind,
            "about": about,
            "about_name": _in_one_line(about_name) or None,
            "any_vintage": any_vintage,
            "occasion": (occasion or "").strip() or None,
            "meant_for": meant_for,
            "said_by": said_by,
            "corrects": list(corrects),
            "replaces": replaces,
            "taken_back": False,
        }
        if replaces and not corrects and _is_the_same(standing(lake).get(replaces), remark):
            before = _standing(lake, replaces)
            return _read_again(lake, before, aspects, instructions, fault_ruled_out, dry_run=dry_run)
        remark["corrects"] = list(dict.fromkeys([*corrects, *_corrected_before(lake, remark)])) or None
        earlier = _said_already(lake, remark)
        if replaces is not None and not earlier:
            _refuse_to_replace(_standing(lake, replaces), remark)
        corrected = _corrected(lake, remark, corrects)
        rows = _checked(lake, remark, aspects, fault_ruled_out, asked_in=replaces)
        if not aspects:
            return _nothing_new("Nothing noted.")
        if earlier and earlier in latest_readings(lake):
            again = f"To read it another way, or say what it is about, send all of it again with `replaces` {earlier}."
            return _nothing_new("This was noted before.", earlier, again)
        remark_id = _keep(lake, remark, rows, instructions, earlier, dry_run)
        return {
            "remark_id": remark_id,
            "noted": _noted(lake, remark, rows),
            "aspects": rows,
            "messages": [
                *_to_settle(rows),
                *_by_name_only(rows),
                *corrected,
                *([OF_A_FAULTY_BOTTLE] if _is_on_a_fault(lake, remark) else []),
            ],
            "said_before": _said_before(lake, remark, rows),
        }


def _said_before(
    lake: Lake, remark: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """What else they said of the same wine, or the other way round of the same grape, place or style, the latest first:
    they may have changed their mind. Nothing when they said how it goes with an earlier one, or when it isn't theirs. A
    faulty bottle changes no mind, before or after."""
    if remark["replaces"] or remark["corrects"] or remark["said_by"] or _is_on_a_fault(lake, remark):
        return []
    of_it, feels = set(_wine_ids(lake, remark)), {(r["aspect_kind"], r["term"], r["feeling"]) for r in rows}
    turned = {"liked": "disliked", "disliked": "liked"}
    read, found = latest_readings(lake), []
    for key, line in standing(lake).items():
        is_other_way = any(
            row["aspect_kind"] in ("grape", "place", "style")
            and (row["aspect_kind"], row["term"], turned.get(row["feeling"])) in feels
            for row in read.get(key, ())
        )
        is_new = _said(line) == _said({column: change.as_kept(remark[column]) for column in _SAID})
        if _is_own(line) and not is_new and (is_other_way or of_it & set(_wine_ids(lake, line))):
            found += [] if _is_on_a_fault(lake, line) else [line]
    found.sort(key=lambda line: (line["said_on"], line["recorded_at"]), reverse=True)
    return [{name: line[name] for name in ("remark_id", "said_on", "words")} for line in found[:3]]


def _the_day_of(lake: Lake, remark_id: str | None, words: str) -> date | None:
    """The day of a remark that is sent again in the same words: to say which wine it was about is no new remark."""
    before = wines.latest(lake, REMARKS).get(remark_id or "")
    if before is None or not vocabulary.are_the_same(before["words"], words):
        return None
    return date.fromisoformat(before["said_on"])


def _in_one_line(name: str | None) -> str:
    """What they called a wine or a winery: a name, and no text of its own."""
    called = " ".join((name or "").split())
    longest = settings.config("recommendations")["taste"]["longest_name"]
    if len(called) > longest:
        raise ValueError(f"Nothing was written: over {longest} characters are no name of a wine.")
    return called


def _nothing_new(why: str, remark_id: str | None = None, *messages: str) -> dict[str, Any]:
    return {
        "recorded": False,
        "remark_id": remark_id,
        "noted": why,
        "aspects": [],
        "messages": [*messages],
    }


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
    alone = _said_alone(lake, remark)
    remark_id = earlier or (alone or {}).get("remark_id") or str(uuid.uuid4())
    # Of two reasons for one wine the later counts, also when the clock of the computer that noted the first was ahead.
    known = wines.latest(lake, REMARKS)
    replaced = known.get(remark["replaces"] or "")
    is_put_otherwise = replaced is not None and replaced["words"] != remark["words"]
    notes = _out_of_the_tastings(lake, [replaced]) if replaced and is_put_otherwise else []
    # And it is the last line of its change: "take that back" means the remark, not the note that was shortened for it.
    before = [known[key] for key in (remark["replaces"], *(remark["corrects"] or ())) if key]
    now = after([*before, *notes, *([alone] if alone else [])])
    line = {**remark, "remark_id": remark_id, "recorded_at": now, "noted_at": now}
    if alone:
        line = _again(alone, replaces=remark["replaces"]) | {"recorded_at": now}
    new = {
        REMARKS: [] if earlier else [line],
        READINGS: _lines(remark_id, rows, instructions, latest_readings(lake).get(remark_id, [])),
        change.NOTES: notes,
    }
    if not dry_run:
        lake.append_together(new)
        return remark_id
    for table, lines in new.items():
        for one in lines:
            contracts.complete_row(table, one)
    return None


def _refuse_a_speech(words: str) -> None:
    longest = settings.config("recommendations")["taste"]["longest_remark"]
    if len(words) > longest:
        raise ValueError(f"Nothing was written: over {longest} characters. Keep only what is about wine.")


def _refuse_words(words: str, occasion: str | None, said_on: date | None) -> None:
    if not words:
        raise ValueError("Nothing was written: what did they say?")
    _refuse_a_speech(words)
    if occasion and occasion.strip() and not vocabulary.stands_in(occasion, words):
        raise ValueError(f"Nothing was written: {occasion[:60]!r} in `occasion` is not in their words.")
    if said_on and said_on > settings.latest_day():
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
        return _read_again(lake, _standing(lake, remark_id), aspects, instructions, fault_ruled_out)


def _read_again(
    lake: Lake,
    remark: Mapping[str, Any],
    aspects: Aspects,
    instructions: str | None,
    fault_ruled_out: bool,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    remark_id = remark["remark_id"]
    rows = _checked(lake, remark, aspects, fault_ruled_out, asked_in=remark_id)
    before = latest_readings(lake).get(remark_id, [])
    settled = (names.UNDERSTOOD, names.CONFIRMED)
    answers = {(r["aspect_kind"], r["term"]): r["name_is"] for r in before if r["name_is"] in settled}
    for row in rows:
        if row["name_is"] == names.TO_CONFIRM:
            row["name_is"] = answers.get((row["aspect_kind"], row["term"]), names.TO_CONFIRM)
    if not dry_run:
        lake.append(READINGS, _lines(remark_id, rows, instructions, before))
    noted = _noted(lake, remark, rows)
    return {"remark_id": remark_id, "noted": noted, "aspects": rows, "messages": _to_settle(rows)}


def _to_settle(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """What is to be done about a name that only sounds like their words."""
    said = []
    for row in (row for row in rows if row["name_is"] == names.TO_CONFIRM):
        kind, key = row["aspect_kind"], row["term"]
        slip = "If that is a plain slip and the rest leaves no doubt, don't ask: name_is is `understood`. Else ask."
        ask = slip if names.may_be_a_slip(kind, key, row["heard"]) else "Ask which one they mean."
        said.append(
            f"“{row['heard']}” is only like {ontology.name(kind, key)} and does not count yet. {ask} After their answer send"
            " all of it again with `replaces`, the name they say as `term`, and name_is `confirmed`."
        )
    return said


def vouch(
    lake: Lake, remark_ids: Sequence[str], *, said_on: date | None = None, dry_run: bool = False
) -> dict[str, Any]:
    """They said that what somebody else put so is so: these remarks count as their own from now on. What isn't so is taken
    back, and what is nearly so is said in their words, with `replaces`."""
    with change.alone(lake):
        lines = [_standing(lake, remark_id) for remark_id in dict.fromkeys(remark_ids)]
        if own := [line["words"] for line in lines if line["said_by"] is None]:
            raise ValueError(f"Nothing was written: {own[0][:60]!r} is in their own words already.")
        day = _later_day(said_on)
        new = [_again(line, confirmed_on=day) for line in lines if line["confirmed_on"] is None]
        if not dry_run:
            lake.append(REMARKS, new)
        said = "; ".join(f"“{line['words']}”" for line in lines)
        return {"remark_ids": [line["remark_id"] for line in lines], "noted": f"Yours now: {said}."}


def _again(line: Mapping[str, Any], **changed: Any) -> dict[str, Any]:
    """A remark's line once more, later than it was, with what changed."""
    days = {name: line[name] and date.fromisoformat(line[name]) for name in ("said_on", "confirmed_on")}
    first = datetime.fromisoformat(line["noted_at"] or line["recorded_at"])
    return {**line, **days, "noted_at": first, "recorded_at": after([line]), **changed}


def _later_day(said_on: date | None) -> date:
    if said_on and said_on > settings.latest_day():
        raise ValueError(f"Nothing was written: {said_on} is still to come.")
    return said_on or settings.today()


def take_back(
    lake: Lake, remark_id: str, *, words: str | None = None, said_on: date | None = None
) -> dict[str, Any]:
    """The remark no longer counts, also as it was noted before it was sent again in the same words. What it replaced in
    other words, if anything, stands again. `words` is how they said it."""
    _refuse_a_speech(words or "")
    with change.alone(lake):
        remark, before = _standing(lake, remark_id), standing(lake)
        if was_just(lake, remark) == "confirmed":
            lake.append(REMARKS, [_again(remark, confirmed_on=None)])
            noted = f"Taken back: your yes to “{remark['words']}”. It is noted as somebody else's, as before."
            return {"remark_id": remark_id, "noted": noted, "messages": []}
        # On another computer the same may have been noted as well: they mean both.
        meant = {_said(line) for line in _in_these_words(wines.latest(lake, REMARKS), remark)}
        same = [line for line in _not_taken_back(lake).values() if _said(line) in meant]
        there_too = _out_of_the_tastings(lake, same)
        gone = {"taken_back_on": _later_day(said_on), "taken_back_words": (words or "").strip() or None}
        lines = [_again(line, taken_back=True, **gone) for line in same]
        last_of_all = after([*lines, *there_too])
        lake.append_together(
            {REMARKS: [line | {"recorded_at": last_of_all} for line in lines], change.NOTES: there_too}
        )
        again = [line for key, line in standing(lake).items() if key not in before]
        messages = [
            f"What they said before counts again: “{line['words']}”. If they want that gone too, take back"
            f" {line['remark_id']}."
            for line in again
        ]
        return {"remark_id": remark_id, "noted": f"Taken back: “{remark['words']}”.", "messages": messages}


def _in_these_words(
    lines: Mapping[str, Mapping[str, Any]], remark: Mapping[str, Any]
) -> Iterator[Mapping[str, Any]]:
    """The remark, and those it took the place of while they said the same: first by the name of a wine, say, and then
    with the wine itself."""
    line: Mapping[str, Any] | None = remark
    while line and line["words"] == remark["words"]:
        yield line
        line = lines.get(line["replaces"] or "")


def _out_of_the_tastings(lake: Lake, gone: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The notes that were made when a bottle of the wine was opened, without these remarks: the same sentence can have
    been noted there as well, and would go on standing there."""
    now = change.Change(lake)
    first: dict[str, str] = {}
    for written in lake.rows(change.NOTES):
        first[written["note_id"]] = min(
            written["recorded_at"], first.get(written["note_id"], written["recorded_at"])
        )
    for line in gone:
        of_it = _wine_ids(lake, line)
        for note in now.notes():
            wine_id = note["wine_id"] or now.bottles.get(note["bottle_id"], {}).get("wine_id")
            if wine_id not in of_it or not telling.is_of_one_day(
                line, note["opened_at"], first.get(note["note_id"])
            ):
                continue
            left = telling.beyond(note["note_text"], [line["words"]])
            if left != note["note_text"]:
                now.again(change.NOTES, note, note_text=left)
    return now.lines[change.NOTES]


def not_noted_yet(lake: Lake, bottle_id: str, note: str | None) -> str | None:
    """What a note on opening this bottle, made now, says beside the remarks on its wine: one sentence is one record. The
    same word on another day is another opinion."""
    wine_id, now = change.bottles(lake)[bottle_id]["wine_id"], settings.utcnow().isoformat()
    said = [
        line["words"]
        for line in standing(lake).values()
        if wine_id in _wine_ids(lake, line) and telling.is_of_one_day(line, now)
    ]
    return telling.beyond(note, said)


def was_just(lake: Lake, remark: Mapping[str, Any]) -> str | None:
    """ "confirmed" or "unconfirmed", when that is what the last line of this remark did."""
    lines = [line for line in lake.rows(REMARKS) if line["remark_id"] == remark["remark_id"]]
    days = [line["confirmed_on"] for line in sorted(lines, key=lambda line: line["recorded_at"])[-2:]]
    if len(days) < 2 or bool(days[0]) == bool(days[1]):
        return None
    return "confirmed" if days[1] else "unconfirmed"


def last(lake: Lake) -> dict[str, Any] | None:
    """The remark that was written last, also when that took it back."""
    return max(wines.latest(lake, REMARKS).values(), key=lambda line: line["recorded_at"], default=None)


def standing(lake: Lake) -> dict[str, dict[str, Any]]:
    """The remarks that count, by remark_id: not taken back, and not replaced by one that wasn't taken back.

    Two computers that did not know of each other can have noted the same words, or replaced the same remark. Of all that
    goes back to the same first words one counts, the latest: what they said last. Somebody else's words never count instead
    of their own, whichever came later.
    """
    lines, said = wines.latest(lake, REMARKS), _not_taken_back(lake)
    first = {key: _said(lines[_first(lines, key)]) for key in said}
    own = {first[key] for key, line in said.items() if _is_own(line)}
    said = {key: line for key, line in said.items() if _is_own(line) or first[key] not in own}
    replaced = {line["replaces"] for line in said.values()}
    latest = {
        first[key]: line
        for key, line in sorted(
            said.items(), key=lambda one: (_is_own(one[1]), one[1]["recorded_at"], one[0])
        )
        if key not in replaced
    }
    return {line["remark_id"]: line for line in latest.values()}


def _first(lines: Mapping[str, Mapping[str, Any]], remark_id: str) -> str:
    """The remark that this one took the place of, or that one's, and so on back to the first."""
    while before := lines[remark_id]["replaces"]:
        remark_id = before
    return remark_id


def _is_own(line: Mapping[str, Any]) -> bool:
    return line["said_by"] is None or line["confirmed_on"] is not None


def _not_taken_back(lake: Lake) -> dict[str, dict[str, Any]]:
    """Taken back is also what another computer had noted in the same words before that."""
    lines = wines.latest(lake, REMARKS)
    gone: dict[str, str] = {}
    for line in lines.values():
        if line["taken_back"]:
            gone[_said(line)] = max(gone.get(_said(line), ""), line["recorded_at"])
    return {key: line for key, line in lines.items() if line["recorded_at"] > gone.get(_said(line), "")}


def _said(line: Mapping[str, Any]) -> str:
    return repr([line[column] for column in _SAID])


def _is_the_same(line: Mapping[str, Any] | None, remark: Mapping[str, Any]) -> bool:
    """The same words about the same: what is new is how they are read."""
    own = [column for column in _SAID if column not in ("said_on", "corrects")]
    return line is not None and all(line[column] == change.as_kept(remark[column]) for column in own)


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
    now = _said({column: change.as_kept(remark[column]) for column in _SAID})
    return next(
        (
            key
            for key, line in standing(lake).items()
            if _said(line) == now and line["replaces"] == remark["replaces"]
        ),
        None,
    )


def _said_alone(lake: Lake, remark: Mapping[str, Any]) -> dict[str, Any] | None:
    """The same remark as it stands, when only now they say what it takes the place of: it stays one remark."""
    if not remark["replaces"]:
        return None
    now = _said({column: change.as_kept(remark[column]) for column in _SAID})
    of = standing(lake).values()
    return next((line for line in of if _said(line) == now and not line["replaces"]), None)


def _refuse_to_replace(earlier: Mapping[str, Any], remark: Mapping[str, Any]) -> None:
    """What somebody else wrote never takes the place of the person's own words."""
    if remark["said_by"] and _is_own(earlier):
        raise ValueError(
            f"Nothing was written: “{earlier['words'][:60]}” is theirs, and only they replace it."
        )


def _corrected_before(lake: Lake, remark: Mapping[str, Any]) -> list[str]:
    """What the remark that this one replaces corrects: that still holds, if this one is about the same wine."""
    lines = wines.latest(lake, REMARKS)
    before = lines.get(remark["replaces"] or "", {}).get("corrects") or ()
    return [key for key in before if _of_the_same_wine(lake, remark, lines[key])]


def _corrected(lake: Lake, remark: Mapping[str, Any], named: Sequence[str]) -> list[str]:
    """What to say about the remarks that this one corrects. Raises ValueError for one that was `named` and is about no wine
    or another one, and for somebody else's words, which correct nothing that they said."""
    if named and remark["said_by"]:
        raise ValueError("Nothing was written: only their own words correct what they said.")
    for earlier in [_standing(lake, remark_id) for remark_id in named]:
        if not _of_the_same_wine(lake, remark, earlier):
            raise ValueError(f"Nothing was written: “{earlier['words'][:60]}” is not about this wine.")
    now = standing(lake)
    return [
        f"“{now[key]['words']}” stays, but for this wine the reason they give now counts."
        for key in remark["corrects"] or ()
        if key in now
    ]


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
    given["winery"] = [_in_one_line(winery)] if winery and winery.strip() else []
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
    lake: Lake,
    remark: Mapping[str, Any],
    aspects: Aspects,
    fault_ruled_out: bool,
    *,
    asked_in: str | None,
) -> list[dict[str, Any]]:
    """The aspects as they are kept. `asked_in` is the remark whose answer may have asked which name they meant."""
    known = wines.on_record(lake)
    called = [remark["about_name"]] if remark["about_name"] else []
    if remark["about_kind"] == "winery":
        called += remark["about"]
    else:
        called += [wines.name(known[wine_id], wine_id) for wine_id in _wine_ids(lake, remark)]
    unclear = (names.TO_CONFIRM, names.CONFIRMED)
    asked = [r["heard"] for r in latest_readings(lake).get(asked_in or "", []) if r["name_is"] in unclear]
    return vocabulary.checked(
        aspects, remark["words"], called, on_record=known, asked=asked, fault_ruled_out=fault_ruled_out
    )


def _wine_ids(lake: Lake, remark: Mapping[str, Any]) -> list[str]:
    """The wines on record that the words are about, each once."""
    about = list(remark["about"] or [])
    if remark["about_kind"] == "bottle":
        # That a bottle was entered by mistake takes back nothing of what they said about its wine.
        entered = sorted(wines.latest(lake, change.EVENTS).values(), key=lambda event: event["recorded_at"])
        wine_of = {event["bottle_id"]: event["wine_id"] for event in entered if event["wine_id"]}
        wine_of |= {bottle_id: bottle["wine_id"] for bottle_id, bottle in change.bottles(lake).items()}
        about = [wine_of[bottle_id] for bottle_id in about]
    return list(dict.fromkeys(about)) if remark["about_kind"] in ("bottle", "wine") else []


def _producer(lake: Lake, name: str) -> str:
    """The winery as the records spell it; one that is not on record keeps the name it was given."""
    wanted = ontology.normalise(name)
    known = (wine.get("producer") for wine in wines.on_record(lake).values())
    return next((p for p in known if p and ontology.normalise(p) == wanted), name)


def _noted(lake: Lake, remark: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> str:
    """The line to say back. A wine that a comparison names by its id is called what the record calls it."""
    known = wines.on_record(lake)
    shown = [
        {**r, "than": wines.name(known[r["than"]], r["than"])} if r["than"] in known else r for r in rows
    ]
    about = [wines.name(known[wine_id], wine_id) for wine_id in _wine_ids(lake, remark)]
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


def _is_on_a_fault(lake: Lake, remark: Mapping[str, Any]) -> bool:
    """Whether it is about a bottle that was found faulty: the `is_faulty` of fct_taste_aspects, but for what was said on an
    earlier day."""
    known = change.bottles(lake) if remark["about_kind"] == "bottle" else {}
    return any(known.get(bottle_id, {}).get("status") in change.FAULTY for bottle_id in remark["about"] or ())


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
    last = max((datetime.fromisoformat(str(line["recorded_at"])) for line in lines), default=datetime.min)
    return max(settings.utcnow(), last + timedelta(microseconds=1))
