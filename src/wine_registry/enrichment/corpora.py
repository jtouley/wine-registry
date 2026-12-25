"""The outside wines the recommendations search: pinned open datasets, brought to one shape.

What each source is, its licence and how its columns map is in config/corpora.yaml; docs/DATA_SOURCES.md explains the
choice. The text of a review is data: it is embedded and shown, never acted on.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import duckdb

from .. import contracts, settings
from ..lake import Lake
from . import EnrichmentError, fetch_snapshot, stored_snapshot

TARGET = "dim_reference_wines"


def fetch(lake: Lake, name: str | None = None) -> dict[str, int]:
    """Store the pinned files of one corpus, or of all, as snapshots in the lake; returns the rows of each."""
    pinned = [n for n, spec in settings.config("corpora")["corpora"].items() if "tables" in spec]
    if name is not None and name not in pinned:
        raise EnrichmentError(f"no corpus called {name!r}: {', '.join(pinned)}")
    return {n: fetch_snapshot(lake, n) for n in pinned if name in (None, n)}


def stage(lake: Lake, staged: Path) -> None:
    """Write corpus.parquet: every fetched corpus, and the Vivino wines that are not in the cellar.

    Runs after vivino.stage, whose file it reads. A corpus that was not fetched is left out.
    """
    config = settings.config("corpora")
    types = contracts.load(TARGET).columns
    columns = {c: types[c] for c in config["staged_columns"]}
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE corpus ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        # Control characters and runs of spaces go: the text is shown to people and models.
        con.execute(
            r"CREATE MACRO tidy(t) AS nullif(trim(regexp_replace(t, '[\x00-\x20\x7f-\x{a0}]+', ' ', 'g')), '')"
        )
        for name, spec in config["corpora"].items():
            path = staged / f"{spec['staged']}.parquet" if "staged" in spec else stored_snapshot(lake, name)
            if path and path.exists():
                con.execute(
                    f"CREATE OR REPLACE TEMP VIEW source AS SELECT * FROM read_parquet({contracts.literal(str(path))})"  # noqa: S608 - quoted path
                )
                con.execute(f"INSERT INTO corpus BY NAME {_select(name, spec, columns)}")
        out = contracts.literal(str(staged / "corpus.parquet"))
        con.execute(
            f"COPY (SELECT * FROM corpus ORDER BY reference_id) TO {out} (FORMAT parquet, COMPRESSION zstd)"  # noqa: S608 - quoted path
        )


def _select(name: str, spec: Mapping[str, Any], columns: Mapping[str, str]) -> str:
    """The query that brings `source` to the staged columns, one row per distinct wine."""
    keys = ", ".join(spec["one_per"])
    # Without an id of its own, a wine is known by a hash of what makes it distinct.
    id_ = spec.get("id") or f"md5(to_json([{', '.join(f'CAST({k} AS VARCHAR)' for k in spec['one_per'])}]))"
    wanted = [f"{expression} AS {column}" for column, expression in spec["columns"].items()]
    values = [
        f"tidy({c}) AS {c}" if columns[c] == "VARCHAR" else f"CAST({c} AS {columns[c]}) AS {c}"
        for c in spec["columns"]
    ]
    text = ", sha256(tidy(note_text)) AS text_sha" if "note_text" in spec["columns"] else ""
    return (
        f"SELECT '{name}:' || id AS reference_id, '{name}' AS corpus, {', '.join(values)}{text}"  # noqa: S608 - names and queries from config/
        f" FROM (SELECT {id_} AS id, {', '.join(wanted)} FROM source WHERE {spec.get('keep', 'true')}"
        f" QUALIFY row_number() OVER (PARTITION BY {keys} ORDER BY {spec['prefer']}) = 1)"
    )
