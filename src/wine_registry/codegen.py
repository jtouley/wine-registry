"""Contracts to dbt: the base models, the column types dbt enforces, and a test of every quality rule.

    wine-registry codegen --write     after editing a contract
    wine-registry codegen             fails when a generated file is out of date, as `validate` does

Generated: dbt/models/base/, dbt/tests/contracts/ and every dbt/models/*/_contracts.yml. What lies in an `outside` folder
of the first two is written by health-data-registry's generator, from contracts/outside.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from . import contracts, upstream
from .enrichment import outside
from .settings import DBT

NOTE = "Generated from contracts/ by `wine-registry codegen --write`. Do not edit."


def _base_model(name: str) -> str:
    contract = contracts.load(name)
    columns = ",\n    ".join(f"cast({c} as {t}) as {c}" for c, t in contract.columns.items())
    keys = ", ".join(contract.primary_key)
    latest = contract.custom("latestBy")
    return (
        f"-- {NOTE}\n"
        "-- The lake is append-only: when several lines share the key, the latest is the row.\n"
        f"select\n    {columns}\nfrom {{{{ staged('{name}') }}}}\n"
        f"qualify row_number() over (partition by {keys} order by {latest} desc) = 1\n"
    )


def _model_yaml(names: tuple[str, ...]) -> str:
    models = []
    for name in names:
        contract = contracts.load(name)
        columns: list[dict[str, Any]] = [
            {"name": p["name"], "data_type": p["physicalType"], "description": p["description"]}
            for p in contract.properties
        ]
        models.append(
            {
                "name": name,
                "description": contract.doc["description"]["purpose"],
                "config": {"contract": {"enforced": True}},
                "columns": columns,
            }
        )
    body = yaml.safe_dump({"version": 2, "models": models}, sort_keys=False, allow_unicode=True, width=110)
    return f"# {NOTE}\n{body}"


def _test(name: str) -> str:
    """One dbt test per table. It returns the broken rules by name, with how many rows break each."""
    rules = "\nunion all\n".join(
        f"select '{c.id}' as rule, ({c.sql}) as broken_rows" for c in contracts.checks(name)
    )
    for table in contracts.names():
        rules = re.sub(rf"(\b(?:FROM|JOIN)\s+){table}\b", rf"\1{{{{ ref('{table}') }}}}", rules)
    return f"-- {NOTE}\nselect rule, broken_rows\nfrom (\n{rules}\n)\nwhere broken_rows > 0\n"


def files() -> dict[Path, str]:
    """Every generated file and what it must hold."""
    raw, between, marts = (contracts.names(layer) for layer in ("raw", "intermediate", "mart"))
    out = {DBT / "models" / "base" / f"{n}.sql": _base_model(n) for n in raw}
    out[DBT / "models" / "base" / "_contracts.yml"] = _model_yaml(raw)
    out[DBT / "models" / "outside" / "_contracts.yml"] = _model_yaml(between)
    out[DBT / "models" / "marts" / "_contracts.yml"] = _model_yaml(marts)
    tested = (*raw, *between, *marts)
    out |= {DBT / "tests" / "contracts" / f"{n}_keeps_its_contract.sql": _test(n) for n in tested}
    titles = {
        c: entry["title"] for entry in map(outside.entry, outside.sources()) for c in entry["contracts"]
    }
    return out | {DBT / path: text for path, text in upstream.dbt_files(titles).items()}


def _on_disk() -> set[Path]:
    written = (
        "models/base/*.sql",
        "models/base/outside/*",
        "tests/contracts/*.sql",
        "tests/contracts/outside/*.sql",
    )
    return {path for pattern in written for path in DBT.glob(pattern)}


def drift() -> list[str]:
    """Generated files that are missing, out of date or left over."""
    want = files()
    stale = [p for p, text in want.items() if not p.exists() or p.read_text(encoding="utf-8") != text]
    return sorted(str(p.relative_to(DBT.parent)) for p in {*stale, *(_on_disk() - set(want))})


def write() -> int:
    """Write every generated file and remove the left-over ones; returns how many changed."""
    changed = len(drift())
    want = files()
    for path in _on_disk() - set(want):
        path.unlink()
    for path, text in want.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return changed
