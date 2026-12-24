"""The French and Italian wines of the EU register, as a snapshot in the lake; `stored_snapshot` finds it."""

from __future__ import annotations

from ..lake import Lake
from . import fetch_snapshot

SNAPSHOT = "eambrosia_pdo"


def fetch(lake: Lake) -> int:
    """Store the pinned register snapshot, every column as text; returns its row count."""
    return fetch_snapshot(lake, SNAPSHOT)
