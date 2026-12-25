"""How bottles came to the person: by subscription, as a gift, to try, or because they like the wine."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from .. import contracts, settings
from ..lake import Lake
from .remarks import subject

ORIGINS = "raw_bottle_origins"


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

    What is said of a bottle goes before what is said of its wine, and that before its winery. Raises ValueError, with
    nothing written, for a bottle or a wine that is not on record.
    """
    kind, about = subject(lake, bottle_ids, wine_ids, winery)
    if kind is None:
        raise ValueError("Nothing was written: say which bottles, wines or winery.")
    if came_by not in contracts.enum(ORIGINS, "came_by"):
        raise ValueError(
            f"Nothing was written: came_by is one of {', '.join(contracts.enum(ORIGINS, 'came_by'))}."
        )
    if not words.strip():
        raise ValueError("Nothing was written: how did they say it?")
    now = settings.utcnow()
    lines = [
        {
            "origin_id": str(uuid.uuid4()),
            "recorded_at": now + timedelta(microseconds=n),
            "about_kind": kind,
            "about": one,
            "came_by": came_by,
            "words": words.strip(),
        }
        for n, one in enumerate(about)
    ]
    lake.append(ORIGINS, lines)
    return {"origin_ids": [line["origin_id"] for line in lines], "came_by": came_by, "about": about}
