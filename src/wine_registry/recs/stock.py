"""What of a wine is at home, on order and drunk up, for whoever advises what to buy."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import duckdb

from .. import ontology, settings
from ..queries import likely_grapes, rows
from . import AXES
from .cellar import bottles as bottles_here
from .cellar import is_over
from .liking import Places
from .reviewed import Kind

NONE = "none at home at the moment"
# One row for each wine that ever was in the cellar, was tasted, or is on order.
_WINES = """
SELECT
    w.*,
    (SELECT count(*) FROM mart_on_order AS o WHERE o.wine_id = w.wine_id) AS coming,
    (SELECT count(*) FROM fct_cellar_inventory AS f WHERE f.wine_id = w.wine_id AND f.is_current AND f.status = 'consumed')
        AS drunk,
    (
        SELECT count(*) FROM fct_cellar_inventory AS f
        WHERE f.wine_id = w.wine_id AND f.is_current AND f.status = 'consumed' AND f.occurred_at >= ?
    ) AS drunk_lately,
    (SELECT count(DISTINCT bottle_id) FROM fct_cellar_inventory AS f WHERE f.wine_id = w.wine_id) AS ever,
    (
        SELECT struct_pack(usd := f.purchase_price_usd, bought := f.purchase_date) FROM fct_cellar_inventory AS f
        WHERE f.wine_id = w.wine_id AND f.is_current AND f.purchase_price_usd IS NOT NULL
        ORDER BY f.purchase_date DESC NULLS LAST, f.purchase_price_usd LIMIT 1
    ) AS paid
FROM dim_wines AS w
ORDER BY ever DESC, w.vintage DESC NULLS LAST, w.wine_id
"""


@dataclass(frozen=True)
class Count:
    here: int = 0  # but for those that may be over
    over: int = 0
    coming: int = 0
    opened: int = 0
    drunk: int = 0
    drunk_lately: int = 0  # in the last 12 months
    others: int = 0  # at home, of the same place and colour but of another kind
    alike: int = 0  # of the same grape and colour from anywhere, at home and on order

    @property
    def in_reach(self) -> int:
        return self.here + self.coming

    @property
    def said(self) -> str:
        """As the end of a sentence that starts with "you have"."""
        its = "its" if self.over == 1 else "their"
        parts = [
            f"{self.here} at home" if self.here else "",
            f"{self.coming} on order" if self.coming else "",
            f"{self.over} that may be past {its} best" if self.over else "",
            f"{self.opened} opened at home" if self.opened else "",
        ]
        nothing = (
            f"none of just that at home, but {self.others} of another kind from there"
            if self.others
            else NONE
        )
        *first, last = [p for p in parts if p] or [nothing]
        return f"{', '.join(first)} and {last}" if first else last


class Stock:
    def __init__(self, con: duckdb.DuckDBPyConnection, places: Places) -> None:
        self.wines = rows(con, _WINES, [settings.today() - timedelta(days=365)])
        for wine in self.wines:
            wine["path"] = places.above(wine["appellation_id"])
            wine["axes"] = {a: wine[a] for a in AXES}
        self.by_id = {w["wine_id"]: w for w in self.wines}
        here = [b | {"path": places.above(b["appellation_id"])} for b in bottles_here(con)]
        self.bottles = [b for b in here if b["status"] != "opened"]
        self._opened = [b for b in here if b["status"] == "opened"]
        self.unplaced = sum(not b["path"] for b in self.bottles)
        self._places = {p for w in self.wines for p in w["path"]}
        self._grapes = {g for w in self.wines for g in likely_grapes(w)}

    @property
    def on_order(self) -> list[tuple[str, int]]:
        return [(w["display_name"], w["coming"]) for w in self.wines if w["coming"]]

    def of(self, kind: Kind) -> Count:
        """The bottles of the same look and grape from that place, whoever made them. In a place wider than an appellation, one
        of a smaller place counts only for its grape: a Barolo is no Langhe Rosso."""
        mine = [b for b in self.bottles if _is_of(b, kind)]
        over = sum(map(is_over, mine))
        others = [w for w in self.wines if (w["coming"] or w["drunk"]) and _is_of(w, kind)]
        alike = sum(_is_alike(b, kind) and not is_over(b) for b in self.bottles)
        return Count(
            here=len(mine) - over,
            over=over,
            coming=sum(w["coming"] for w in others),
            opened=sum(_is_of(b, kind) for b in self._opened),
            drunk=sum(w["drunk"] for w in others),
            drunk_lately=sum(w["drunk_lately"] for w in others),
            others=sum(_looks_the_same(b, kind) for b in self.bottles) - len(mine),
            alike=alike + sum(w["coming"] for w in self.wines if w["coming"] and _is_alike(w, kind)),
        )

    def has_record_of(self, kind: Kind) -> bool:
        """Whether a bottle from there or of that grape ever was here, was tasted or is on its way."""
        return kind.place in self._places or kind.grape in self._grapes


def _is_alike(wine: Mapping[str, Any], kind: Kind) -> bool:
    return wine["colour"] == kind.colour and kind.grape is not None and likely_grapes(wine) == [kind.grape]


def _looks_the_same(wine: Mapping[str, Any], kind: Kind) -> bool:
    """And is from there."""
    look = (wine["colour"], bool(wine["is_sparkling"]))
    return kind.place in wine["path"] and look == (kind.colour, kind.is_sparkling)


def _is_of(wine: Mapping[str, Any], kind: Kind) -> bool:
    path: Sequence[str] = wine["path"]
    if not _looks_the_same(wine, kind):
        return False
    if kind.grape in likely_grapes(wine):
        return True
    return (kind.is_an_appellation or path[0] == kind.place) and not is_another_grape(wine["grapes"], kind)


def is_another_grape(grapes: Sequence[str] | None, kind: Kind) -> bool:
    """Whether a wine of these stated grapes is another wine than the kind: a Merlot than a Cabernet of the same place. A
    blend is told from none."""
    named = [*(grapes or ()), *([kind.grape] if kind.grape else ())]
    if not grapes or not kind.grape or any(ontology.entry("grape", g).get("is_blend") for g in named):
        return False
    return kind.grape not in grapes
