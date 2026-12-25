"""The parts of a wine's name that are from pages an assistant read, so that an answer calls the wine as the tables do.

The tables alone decide which pages count and what is taken from them (facts_from_the_web); here is only what that adds to a name.
So a page that was brought or taken back since the tables were worked out changes no name yet.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .. import finished, ontology, settings
from ..lake import HubError, Lake
from ..warehouse import WarehouseError
from . import wines
from .page_rules import TABLE
from .wines import Facts

_NAMES = ("producer", "cuvee", "appellation_label")
_TAKEN = """
SELECT wine_id, facts_from_the_web, producer, cuvee, appellation_label FROM dim_wines
UNION ALL
SELECT wine_id, facts_from_the_web, producer, cuvee, appellation FROM mart_cellar_current
WHERE wine_id NOT IN (SELECT wine_id FROM dim_wines)  -- its place is not in the ontology, so it stands as it was stated
"""


def in_names(lake: Lake) -> dict[str, Facts]:
    """What the tables take from pages for the name of each wine, by wine_id: nothing while there are no tables."""
    if not lake.files(TABLE):
        return {}
    try:
        with finished.tables(lake, build=False) as reading:
            rows = reading.con.execute(_TAKEN).fetchall()
    except (WarehouseError, HubError):
        return {}
    return {wine_id: parts for wine_id, taken, *names in rows if (parts := _parts(taken, names))}


def _parts(taken: Iterable[str], names: Sequence[str]) -> Facts:
    """`taken` has entries such as "producer: Mas Essai (who publishes it, address)"."""
    said = dict(fact.split(": ", 1) for fact in taken)
    parts: Facts = {field: name for field, name in zip(_NAMES, names, strict=True) if field in said}
    grapes = said.get("grapes", "").partition(" (")[0].split(", ")
    # A page can write anything there, and a name is no place for it. int_wine_enriched has the same rule.
    return parts | {"grapes": grapes} if all(map(ontology.grape_id, grapes)) else parts


def whole(wine: Facts, parts: Facts, said: Iterable[Mapping[str, Any]]) -> Facts:
    """A wine with these parts of its name. What the owner, a label or an order states goes first, also what they said since
    the tables were worked out. `said` are the statements about it."""
    weaker = settings.config("web_facts")["weaker_than_a_page"]
    stated = {field for line in said if line["source"] not in weaker for field in parts if line[field]}
    begins = ontology.normalise(wine.get("cuvee") or "")
    if begins and ontology.normalise(parts.get("cuvee") or "").startswith(begins):
        stated.discard("cuvee")  # the label showed only its first letters
    return wine | {field: value for field, value in parts.items() if field not in stated}


def on_record(lake: Lake) -> dict[str, Facts]:
    """Every wine on record as it is called, also by what only a page says of it."""
    return _called(lake, [*wines.latest(lake, wines.RECORDS).values()])


def named(lake: Lake) -> dict[str, Facts]:
    """The same for an answer that only names them: a line of a newer version is passed over, and stops nothing."""
    return _called(lake, wines.understood(lake))


def _called(lake: Lake, said: Sequence[Mapping[str, Any]]) -> dict[str, Facts]:
    known = wines.merged(said)
    for wine_id, parts in in_names(lake).items():
        if wine_id in known:
            known[wine_id] = whole(
                known[wine_id], parts, [line for line in said if line["wine_id"] == wine_id]
            )
    return known
