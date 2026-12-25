"""The outside wines in one shape, as dim_reference_wines reads them (contracts/int_reference_corpus).

dbt makes them from the raw records of each source: generated staging (types and the source's own rules, in
dbt/models/base/outside), then one model for each source that says which column goes where (dbt/models/outside). This
module gives dbt the records and takes the result.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import duckdb

from .. import contracts, upstream
from ..dbt_run import Dbt
from ..lake import Lake
from . import outside

CORPUS = "int_reference_corpus"
MODELS = ("path:models/base/outside", "path:models/outside")
_CHECKS = "outside_checks.json"


def stage(lake: Lake, staged: Path, dbt: Dbt) -> None:
    """Write corpus.parquet: the wines of every source that was fetched, and the Vivino wines not in the cellar.

    Runs after vivino.stage, whose file it reads. A failed check of a source takes no wine away: it is kept beside the
    corpus for `failed_checks`. Raises DbtFailed when the corpus breaks its own contract.
    """
    out, failed = staged / "corpus.parquet", []
    here = {c: r for source in outside.sources() for c, r in outside.records(lake, source).items()}
    with duckdb.connect() as con:
        [(seen,)] = con.execute(
            "SELECT count(*) FROM read_parquet(?)", [str(staged / "vivino_wines.parquet")]
        ).fetchall()
        if here or seen:
            work = (
                dbt.folder / "outside_work"
            )  # some hundred MB, so what a build that was stopped left goes first
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir()
            failed = _transform(work, here, dbt)
            con.execute(f"ATTACH {contracts.literal(str(work / 'outside.duckdb'))} AS made (READ_ONLY)")
            read = f"FROM made.{CORPUS}"
        else:
            columns = contracts.load(CORPUS).columns
            read = f"SELECT {', '.join(f'NULL::{t} AS {c}' for c, t in columns.items())} WHERE false"
        con.execute(
            f"COPY ({read} ORDER BY reference_id) TO {contracts.literal(str(out))} (FORMAT parquet, COMPRESSION zstd)"
        )
    shutil.rmtree(dbt.folder / "outside_work", ignore_errors=True)
    (staged / _CHECKS).write_text(json.dumps(failed), encoding="utf-8")


def failed_checks(staged: Path) -> list[str]:
    """What the sources' own rules found in the corpus as it stands."""
    path = staged / _CHECKS
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _transform(work: Path, here: Mapping[str, outside.Records], dbt: Dbt) -> list[str]:
    """Run MODELS in a database of their own; returns the checks that failed."""
    for contract, records in here.items():
        upstream.keep_records(
            work, contract, records.path, files=records.files, pin=records.pin, when=records.when
        )
    absent = [c for source in outside.sources() for c in outside.entry(source)["contracts"] if c not in here]
    # A source that is not here gives no rows, and nothing can be said of them.
    skip = [f"{layer}_{c}+1,resource_type:test" for c in absent for layer in ("stg", "int")]
    skip += [f"{c}_values_are_read" for c in absent]
    results = dbt.build(
        work / "outside.duckdb",
        *("--select", *MODELS),
        *(("--exclude", *skip) if skip else ()),
        target="outside",
        env=upstream.build_env(work),
    )
    said = json.loads((dbt.folder / "outside" / "manifest.json").read_text(encoding="utf-8"))["nodes"]
    return [_sentence(said[r["unique_id"]]) for r in results if r["status"] == "warn"]


def _sentence(test: Mapping[str, Any]) -> str:
    rule = test["config"]["meta"].get("checks") or test["description"]
    return f"a check of the outside wines failed, {test['name']}. They are used as they are. {rule}".strip()
