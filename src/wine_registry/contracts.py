"""The ODCS contracts, read at run time: they define every table, vocabulary and quality rule.

Nothing here knows a table by name. A column, an allowed value or a rule is changed in contracts/*.odcs.yaml, and
`wine-registry codegen --write` carries it into dbt.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Any, Literal, Optional

import duckdb
import jsonschema
from pydantic import BaseModel, ConfigDict, Field, create_model

from .settings import CONTRACTS, read_yaml

JSON_SCHEMA = CONTRACTS / "schemas" / "odcs-json-schema-v3.2.0.json"
_PYTHON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "timestamp": (datetime,),
    "date": (date,),
    "array": (list, tuple),
    "vector": (list, tuple),
    "object": (dict, list, str),
}
# A larger number could be written to the lake, and then no build could read it back.
_LARGEST = {"INTEGER": 2**31 - 1, "BIGINT": 2**63 - 1, "DOUBLE": sys.float_info.max}
_PYDANTIC_TYPES: dict[str, type] = {"string": str, "integer": int, "number": float, "boolean": bool}


class ContractError(ValueError):
    """A row or a file that breaks its contract."""


@dataclass(frozen=True)
class Check:
    """One executable rule: `sql` counts the rows that break it, over a table called `table`."""

    table: str
    id: str
    description: str
    sql: str


@dataclass(frozen=True)
class Contract:
    name: str
    path: Path
    doc: Mapping[str, Any]

    @property
    def object(self) -> Mapping[str, Any]:
        return self.doc["schema"][0]

    @property
    def properties(self) -> list[Mapping[str, Any]]:
        return self.object["properties"]

    @property
    def columns(self) -> dict[str, str]:
        """Column name to DuckDB type, in contract order."""
        return {p["name"]: p["physicalType"] for p in self.properties}

    @property
    def primary_key(self) -> list[str]:
        keys = [p for p in self.properties if p.get("primaryKey")]
        return [p["name"] for p in sorted(keys, key=lambda p: p["primaryKeyPosition"])]

    def spec(self, column: str) -> Mapping[str, Any]:
        for p in self.properties:
            if p["name"] == column:
                return p
        raise KeyError(f"{self.name} has no column {column}")

    def custom(self, key: str, column: str | None = None) -> Any:
        """The value of a customProperty of the table, or of one of its columns; None when it has none."""
        holder = self.spec(column) if column else self.object
        return next((c["value"] for c in holder.get("customProperties", []) if c["property"] == key), None)

    @property
    def layer(self) -> str:
        """raw (JSONL in the lake), mart (built by dbt) or interface (the shape of an answer)."""
        return self.custom("layer")

    def enum(self, column: str) -> tuple[Any, ...]:
        return enum_of(self.spec(column))


def enum_of(prop: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(e["value"] for e in prop.get("enum", []))


@cache
def load(name: str) -> Contract:
    path = CONTRACTS / f"{name}.odcs.yaml"
    if not path.exists():
        raise KeyError(f"no contract called {name}")
    return Contract(name, path, read_yaml(path))


@cache
def names(layer: str | None = None) -> tuple[str, ...]:
    found = sorted(p.name.removesuffix(".odcs.yaml") for p in CONTRACTS.glob("*.odcs.yaml"))
    return tuple(n for n in found if layer is None or load(n).layer == layer)


def enum(table: str, column: str) -> tuple[Any, ...]:
    return load(table).enum(column)


def enum_text(table: str, column: str) -> str:
    """The allowed values of a column with their descriptions, for tool and prompt text."""
    entries = load(table).spec(column).get("enum", [])
    return "; ".join(
        f"{e['value']}: {e['description']}" if e.get("description") else str(e["value"]) for e in entries
    )


# --- rows ---------------------------------------------------------------------------------------------------------


def _is_a(kind: str, value: Any) -> bool:
    """To Python a bool is an int and a datetime is a date; to a contract they are not."""
    lookalikes: dict[str, type] = {"integer": bool, "number": bool, "date": datetime}
    return isinstance(value, _PYTHON_TYPES[kind]) and not (
        kind in lookalikes and isinstance(value, lookalikes[kind])
    )


def _problems(prop: Mapping[str, Any], value: Any, where: str) -> Iterable[str]:
    if value is None:
        if prop.get("required"):
            yield f"{where} is required"
        return
    kind = prop["logicalType"]
    if not _is_a(kind, value):
        yield f"{where} must be a {kind}, not {type(value).__name__}"
        return
    if kind == "timestamp" and value.tzinfo is not None:
        yield f"{where} must be UTC without a zone: DuckDB would drop the offset"
    allowed = enum_of(prop)
    if allowed and value not in allowed:
        yield f"{where} must be one of {', '.join(map(str, allowed))}, not {str(value)[:80]!r}"
    pattern = prop.get("logicalTypeOptions", {}).get("pattern")
    if pattern and not re.fullmatch(pattern, value):
        yield f"{where} must match {pattern}"
    if kind in ("integer", "number"):
        yield from _limit_problems(prop, value, where)
    if items := prop.get("items"):
        for i, item in enumerate(value):
            yield from _problems({"required": True, **items}, item, f"{where}[{i}]")


def _limit_problems(prop: Mapping[str, Any], value: float, where: str) -> Iterable[str]:
    options = prop.get("logicalTypeOptions", {})
    largest = _LARGEST.get(prop.get("physicalType", ""), sys.float_info.max)
    if not -largest <= value <= largest:  # false for NaN too
        yield f"{where} must be a finite number its column can hold"
    if "minimum" in options and value < options["minimum"]:
        yield f"{where} must be at least {options['minimum']}"
    if "maximum" in options and value > options["maximum"]:
        yield f"{where} must be at most {options['maximum']}"


def complete_row(table: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """The row with every column of its contract, checked. Raises ContractError naming every problem."""
    contract = load(table)
    problems = [f"{table} has no column {c}" for c in row if c not in contract.columns]
    full = {column: row.get(column) for column in contract.columns}
    for prop in contract.properties:
        problems += _problems(prop, full[prop["name"]], prop["name"])
    if problems:
        raise ContractError(f"{table}: " + "; ".join(problems))
    return full


# --- structured output ----------------------------------------------------------------------------------------------


def pydantic_model(table: str, column: str) -> type[BaseModel]:
    """The Pydantic model of an object column, built from its nested properties.

    Numeric limits are left to `check_nested`: the structured-output endpoint does not take them.
    """
    return _model(load(table).spec(column), "".join(w.title() for w in column.split("_")))


def _model(prop: Mapping[str, Any], name: str) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for p in prop["properties"]:
        annotation = _annotation(p, name + p["name"].title().replace("_", ""))
        if not p.get("required"):
            annotation = Optional[annotation]  # noqa: UP045 - built at run time from a variable
        fields[p["name"]] = (annotation, Field(description=p.get("description", "")))
    return create_model(name, __config__=ConfigDict(extra="forbid"), **fields)


def _annotation(p: Mapping[str, Any], name: str) -> Any:
    allowed = enum_of(p)
    if allowed:
        return Literal[allowed]
    if p["logicalType"] == "array":
        return list[_annotation(p["items"], name + "Item")]  # type: ignore[misc]
    if p["logicalType"] == "object":
        return _model(p, name)
    return _PYDANTIC_TYPES[p["logicalType"]]


def null_out_of_range(prop: Mapping[str, Any], value: Any) -> Any:
    """`value` with every number outside its contract's limits set to null, at any depth."""
    if value is None:
        return None
    if prop["logicalType"] == "object" and prop.get("properties"):
        return {p["name"]: null_out_of_range(p, value.get(p["name"])) for p in prop["properties"]}
    if prop["logicalType"] == "array":
        return [null_out_of_range(prop["items"], v) for v in value]
    options = prop.get("logicalTypeOptions", {})
    if prop["logicalType"] in ("integer", "number") and not (
        options.get("minimum", value) <= value <= options.get("maximum", value)
    ):
        return None
    return value


# --- rules as SQL ---------------------------------------------------------------------------------------------------


def literal(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value) if isinstance(value, int | float) else "'" + str(value).replace("'", "''") + "'"


def _operator(rule: Mapping[str, Any], n: str) -> str:
    """The SQL condition under which a counted value breaks the rule."""
    simple = {
        "mustBe": "<>",
        "mustNotBe": "=",
        "mustBeGreaterThan": "<=",
        "mustBeGreaterOrEqualTo": "<",
        "mustBeLessThan": ">=",
        "mustBeLessOrEqualTo": ">",
    }
    for key, sign in simple.items():
        if key in rule:
            return f"{n} {sign} {literal(rule[key])}"
    if "mustBeBetween" in rule:
        low, high = rule["mustBeBetween"]
        return f"{n} NOT BETWEEN {low} AND {high}"
    raise ContractError(f"rule {rule.get('id')} has no operator this repository runs")


@cache
def checks(table: str) -> tuple[Check, ...]:
    """Every executable rule of a contract: keys, required, enums, patterns, limits, relationships, SQL rules."""
    contract = load(table)
    found = [_unique(table, "primary_key_unique", contract.primary_key)] if contract.primary_key else []
    for p in contract.properties:
        found += _column_checks(table, p, is_key=contract.primary_key == [p["name"]])
    found += [_sql_rule(table, rule) for rule in contract.object.get("quality", [])]
    ids = [c.id for c in found]
    if len(ids) != len(set(ids)):
        raise ContractError(f"{table}: two rules share an id")
    return tuple(found)


def _rows_where(table: str, id_: str, description: str, condition: str) -> Check:
    return Check(table, id_, description, f"SELECT COUNT(*) FROM {table} WHERE {condition}")


def _unique(table: str, id_: str, columns: list[str]) -> Check:
    cols = ", ".join(columns)
    inner = f"SELECT {cols} FROM {table} WHERE {columns[0]} IS NOT NULL GROUP BY {cols} HAVING COUNT(*) > 1"
    return Check(table, id_, f"{cols} is unique", f"SELECT COUNT(*) FROM ({inner})")


def _column_checks(table: str, p: Mapping[str, Any], *, is_key: bool) -> Iterable[Check]:
    c = p["name"]
    if p.get("required"):
        yield _rows_where(table, f"{c}_required", f"{c} is never null", f"{c} IS NULL")
    if p.get("unique") and not is_key:
        yield _unique(table, f"{c}_unique", [c])
    yield from _value_checks(table, p)
    for r in p.get("relationships", []):
        other, key = r["to"].split(".")
        condition = f"{c} IS NOT NULL AND {c} NOT IN (SELECT {key} FROM {other} WHERE {key} IS NOT NULL)"
        yield _rows_where(table, f"{c}_exists_in_{other}", f"{c} exists in {r['to']}", condition)
    for rule in p.get("quality", []):
        yield _sql_rule(table, rule, c)


def _value_checks(table: str, p: Mapping[str, Any]) -> Iterable[Check]:
    """What the values of one column may be: of a list, like a pattern, between limits."""
    c, options = p["name"], p.get("logicalTypeOptions", {})
    allowed = ", ".join(literal(v) for v in enum_of(p) or enum_of(p.get("items", {})))
    if allowed:
        condition = f"{c} NOT IN ({allowed})" if enum_of(p) else f"NOT list_has_all([{allowed}], {c})"
        yield _rows_where(table, f"{c}_allowed_values", f"{c} holds only allowed values", condition)
    if "pattern" in options:
        condition = f"NOT regexp_matches({c}, {literal(options['pattern'])})"
        yield _rows_where(table, f"{c}_pattern", f"{c} matches {options['pattern']}", condition)
    sides = [
        f"{c} {sign} {options[end]}" for end, sign in (("minimum", "<"), ("maximum", ">")) if end in options
    ]
    if sides:
        limits = f"{options.get('minimum', '')} to {options.get('maximum', '')}".strip()
        yield _rows_where(table, f"{c}_limits", f"{c} within {limits}", " OR ".join(sides))


def _sql_rule(table: str, rule: Mapping[str, Any], column: str = "") -> Check:
    if rule.get("type") != "sql":
        raise ContractError(
            f"{table}: rule {rule.get('id')} is not type sql; write limits as column properties"
        )
    query = rule["query"].replace("{object}", table).replace("{property}", column)
    broken = f"SELECT CASE WHEN {_operator(rule, 'n')} THEN GREATEST(n, 1) ELSE 0 END FROM ({query}) AS q(n)"
    return Check(table, rule["id"], rule["description"], broken)


def broken_rules(con: duckdb.DuckDBPyConnection, tables: Iterable[str]) -> list[str]:
    """Run every rule of `tables` on a connection that has them as tables or views; one line per broken rule."""
    broken = []
    for table in tables:
        want = load(table).columns
        have = {r[0]: r[1] for r in con.execute(f"DESCRIBE {table}").fetchall()}
        if list(have) != list(want):
            broken.append(f"{table}: columns are {list(have)}, the contract says {list(want)}")
            continue
        for check in checks(table):
            row = con.execute(check.sql).fetchone()
            if row and row[0]:
                broken.append(f"{table}.{check.id}: {row[0]} rows break it ({check.description})")
    return broken


# --- the files themselves -------------------------------------------------------------------------------------------


def file_problems() -> list[str]:
    """Problems of the contract files: ODCS schema errors, and this repository's own few rules."""
    validator = jsonschema.Draft201909Validator(json.loads(JSON_SCHEMA.read_text(encoding="utf-8")))
    problems = []
    for name in names():
        contract = load(name)
        for error in validator.iter_errors(contract.doc):
            problems.append(f"{name}: {error.json_path}: {error.message[:200]}")
        if contract.doc["id"] != name or contract.object["name"] != name:
            problems.append(f"{name}: id, table and file name differ")
        if contract.layer not in ("raw", "mart", "interface"):
            problems.append(f"{name}: customProperty layer is missing")
        for p in contract.properties:
            problems += _column_problems(f"{name}.{p['name']}", p)
        checks(name)  # raises on a rule that cannot run
    return [*problems, *_vocabulary_problems()]


def _column_problems(where: str, p: Mapping[str, Any]) -> Iterable[str]:
    if not p.get("description"):
        yield f"{where}: no description"
    for r in p.get("relationships", []):
        table, _, column = r["to"].partition(".")
        if table not in names() or column not in load(table).columns:
            yield f"{where}: relationship to {r['to']}, which does not exist"
    pattern = p.get("logicalTypeOptions", {}).get("pattern", "^$")
    if not (pattern.startswith("^") and pattern.endswith("$")):
        # Python checks a line before it is written and DuckDB after: on whole values they agree.
        yield f"{where}: the pattern must match a whole value (^...$)"


def _vocabulary_problems() -> Iterable[str]:
    first: dict[str, tuple[str, set[Any]]] = {}
    for name in names():
        for p in load(name).properties:
            values = set(enum_of(p))
            if values and p["name"] in _SHARED:
                other, seen = first.setdefault(p["name"], (name, values))
                if seen != values:
                    yield f"{p['name']}: {name} and {other} allow different values"


# Columns that mean the same thing wherever they appear, so their vocabularies must agree.
_SHARED = frozenset({"storage_unit", "event_type", "provenance_risk", "colour", "sweetness", "oak_regime"})
