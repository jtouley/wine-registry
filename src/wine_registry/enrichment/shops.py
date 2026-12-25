"""The wine shops that find_wine_shops searches: one release of Overture Maps places, stored once like every outside source.

config/shops.yaml says how the stored file is made from a release, and which columns are read from it.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from .. import contracts, settings
from ..lake import Lake
from . import outside


def stage(lake: Lake, staged: Path) -> None:
    """Write wine_shops.parquet: the columns of config/shops.yaml from the stored release, or none of its rows."""
    config = settings.config("shops")
    source = config["source"]
    path = outside.table(lake, source) if source in outside.sources() else None
    values = ", ".join(
        f"CAST({expression if path else 'NULL'} AS {type_}) AS {name}"
        for name, (type_, expression) in config["columns"].items()
    )
    release = contracts.literal(outside.entry(source)["version"] if path else "")
    read = f"FROM read_parquet({contracts.literal(str(path))})" if path else "WHERE false"
    out = contracts.literal(str(staged / "wine_shops.parquet"))
    with duckdb.connect() as con:
        con.execute(f"COPY (SELECT {values}, {release} AS release {read}) TO {out} (FORMAT parquet)")
