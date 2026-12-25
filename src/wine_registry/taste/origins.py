"""How bottles came to the person: by subscription, as a gift, to try, or because they like the wine."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from .. import contracts
from ..ingest import change, wines
from ..lake import Lake
from .remarks import after, subject

ORIGINS = "raw_bottle_origins"
_SAID = {
    "subscription": "came by subscription",
    "gift": "a gift",
    "to_try": "bought to try",
    "chosen": "bought because you like it",
    "bought_again": "bought again",
    "unknown": "you don't know how it came",
}


def say(
    lake: Lake,
    came_by: str,
    words: str,
    *,
    bottle_ids: Sequence[str] = (),
    wine_ids: Sequence[str] = (),
    winery: str | None = None,
) -> dict[str, Any]:
    """Keep how bottles, wines or everything of a winery came to them, with the words they said it in.

    What is said of a bottle goes before what is said of its wine, and that before its winery: `unknown` hides both, so a
    wrong statement is taken back and not overwritten with it. Raises ValueError, with nothing written, for a bottle or a
    wine that is not on record.
    """
    if came_by not in contracts.enum(ORIGINS, "came_by"):
        raise ValueError(
            f"Nothing was written: came_by is one of {', '.join(contracts.enum(ORIGINS, 'came_by'))}."
        )
    if not (words := words.strip()):
        raise ValueError("Nothing was written: how did they say it?")
    with change.alone(lake):
        kind, about = subject(lake, bottle_ids, wine_ids, winery)
        if kind is None:
            raise ValueError("Nothing was written: say which bottles, wines or winery.")
        stated = {one["about"]: one for one in standing(lake) if one["about_kind"] == kind}
        ids, new = [], []
        for one in about:
            before = stated.get(one)
            if before and (before["came_by"], before["words"]) == (came_by, words):
                ids.append(before["origin_id"])  # sent twice
                continue
            ids.append(str(uuid.uuid4()))
            line = {"about_kind": kind, "about": one, "came_by": came_by, "words": words, "taken_back": False}
            new.append(line | {"origin_id": ids[-1], "recorded_at": after([before] if before else [])})
        lake.append(ORIGINS, new)
        what = f"all of {about[0]}" if kind == "winery" else f"{len(about)} {kind}{'s' * (len(about) > 1)}"
        noted = f"Noted for {what}: {_SAID[came_by]}." if new else "This was noted before."
        return {"origin_ids": ids, "came_by": came_by, "about": about, "noted": noted}


def take_back(lake: Lake, origin_ids: Sequence[str]) -> dict[str, Any]:
    """The statements no longer count. What was said before of the same bottles, or of their winery, does again."""
    with change.alone(lake):
        known = {one["origin_id"]: one for one in _statements(lake)}
        if missing := [i for i in origin_ids if i not in known]:
            raise ValueError(
                f"Nothing was written: there is no statement {str(missing[0])[:60]!r} that counts."
            )
        lines = [
            known[i] | {"words": None, "taken_back": True, "recorded_at": after([known[i]])}
            for i in dict.fromkeys(origin_ids)
        ]
        lake.append(ORIGINS, lines)
        said = dict.fromkeys(f"“{known[i]['words']}”" for i in origin_ids)
        return {"origin_ids": list(origin_ids), "noted": f"Taken back: {', '.join(said)}."}


def standing(lake: Lake) -> list[dict[str, Any]]:
    """What counts for each bottle, wine and winery: the latest statement about it that was not taken back."""
    latest = {(one["about_kind"], one["about"]): one for one in _statements(lake)}
    return list(latest.values())


def _statements(lake: Lake) -> list[dict[str, Any]]:
    held = [one for one in wines.latest(lake, ORIGINS).values() if not one["taken_back"]]
    return sorted(held, key=lambda one: one["recorded_at"])
