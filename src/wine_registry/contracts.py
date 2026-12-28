"""The ODCS contracts, read at run time: they define every table, vocabulary and quality rule.

A column that is handed on from the table below says only its name there. What it takes over, such as its type, stands in
contracts/full.json, which covenant writes: working that out takes seconds, and an app that starts doesn't have them.

Nothing here knows a table by name. A column, an allowed value or a rule is changed in contracts/*.odcs.yaml, and
`wine-registry codegen --write` carries it into dbt.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

import duckdb
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, create_model

from .settings import CONTRACTS, read_yaml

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
_LOGICAL = {
    "VARCHAR": "string", "INTEGER": "integer", "BIGINT": "integer", "HUGEINT": "integer", "FLOAT": "number",
    "DOUBLE": "number", "BOOLEAN": "boolean", "DATE": "date", "TIMESTAMP": "timestamp", "STRUCT": "object", "MAP": "object", "JSON": "object",
}  # fmt: skip
_COUNT = "SELECT COUNT(*) FROM "
_NAMED = 3  # rows that an error names for each broken rule
# A larger number could be written to the lake, and then no build could read it back.
_LARGEST = {"INTEGER": 2**31 - 1, "BIGINT": 2**63 - 1, "DOUBLE": sys.float_info.max}


# Lake.append writes no value that its own version does not allow, so a line that has one is of a later version.
NEWER = "this lake was written by a newer version of wine-registry: update this one first"


class ContractError(ValueError):
    """A row or a file that breaks its contract."""


def _no_truth_value(value: Any) -> Any:
    """Python and Pydantic take true for the number 1."""
    if isinstance(value, bool):
        raise ValueError("it should be a number, not true or false")
    return value


_PYDANTIC_TYPES: dict[str, Any] = {
    "string": str,
    "integer": Annotated[int, BeforeValidator(_no_truth_value)],
    "number": Annotated[float, BeforeValidator(_no_truth_value)],
    "boolean": bool,
}


@dataclass(frozen=True)
class Check:
    """One executable rule: `sql` counts the rows that break it, over a table called `table`, and `rows` returns them."""

    table: str
    id: str
    description: str
    sql: str
    rows: str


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

    @property
    def references(self) -> dict[str, str]:
        """The tables its relationships point to, with the column they name."""
        return {
            table: column
            for p in self.properties
            for table, column in (r["to"].split(".") for r in p.get("relationships", []))
        }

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
        """raw (JSONL in the lake), staging, intermediate or mart (built by dbt) or interface (the shape of an answer). A file that
        the build writes for dbt has none: its stagedBy names the module that writes it."""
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
    return Contract(name, path, _in_full(name, read_yaml(path)))


@cache
def _written_in_full() -> Mapping[str, Mapping[str, Mapping[str, Any]]]:
    """Each column of each table as covenant wrote it down."""
    known = json.loads((CONTRACTS / "full.json").read_text(encoding="utf-8"))
    tables = [table for contract in known["contracts"] for table in contract["tables"]]
    return {table["name"]: {column["name"]: column for column in table["columns"]} for table in tables}


def _in_full(name: str, doc: Mapping[str, Any]) -> Mapping[str, Any]:
    """The contract with what its columns take over from the table below."""
    [table] = doc["schema"]
    if not any(c["property"] == "source" for c in table.get("customProperties", [])):
        return doc
    known = _written_in_full()[name]
    return {
        **doc,
        "schema": [{**table, "properties": [_taken(known[p["name"]]) | p for p in table["properties"]]}],
    }


def _taken(column: Mapping[str, Any]) -> dict[str, Any]:
    kind = column["type"]
    found = {"physicalType": kind, "logicalType": _logical(kind), "description": column["description"]}
    return found | ({"enum": column["enum"]} if column["enum"] else {})


def _logical(kind: str) -> str:
    """ODCS's name for a DuckDB type."""
    return "array" if kind.endswith("]") else _LOGICAL[re.split(r"\W", kind)[0]]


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


def meaning(table: str, column: str, value: str) -> str:
    """What the contract says about a value, or the value itself."""
    texts = {v["value"]: v.get("description", v["value"]) for v in load(table).spec(column)["enum"]}
    return str(texts.get(value, value))


# --- rows ---------------------------------------------------------------------------------------------------------


def _is_a(prop: Mapping[str, Any], value: Any) -> bool:
    """To Python a bool is an int and a datetime is a date; to a contract they are not."""
    kind = prop["logicalType"]
    if prop.get("properties"):
        return isinstance(value, dict)  # JSON text would be stored as one string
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
    if not _is_a(prop, value):
        form = " written YYYY-MM-DD" if kind == "date" else ""
        yield f"{where} must be a {kind}{form}, not {type(value).__name__}"
        return
    if kind == "timestamp" and value.tzinfo is not None:
        yield f"{where} must be UTC without a zone: DuckDB would drop the offset"
    allowed = enum_of(prop)
    if allowed and value not in allowed:
        yield f"{where} must be one of {', '.join(map(str, allowed))}, not {str(value)[:80]!r}"
    if kind == "string":
        yield from _text_problems(prop.get("logicalTypeOptions", {}), value, where)
    if kind in ("integer", "number"):
        yield from _limit_problems(prop, value, where)
    yield from _nested_problems(prop, value, where)


def _nested_problems(prop: Mapping[str, Any], value: Any, where: str) -> Iterable[str]:
    if items := prop.get("items"):
        for i, item in enumerate(value):
            yield from _problems({"required": True, **items}, item, f"{where}[{i}]")
    if fields := prop.get("properties"):
        known = {p["name"] for p in fields}
        yield from (f"{where} has no field {str(name)[:80]}" for name in value if name not in known)
        for p in fields:
            yield from _problems(p, value.get(p["name"]), f"{where}.{p['name']}")


def _text_problems(options: Mapping[str, Any], value: str, where: str) -> Iterable[str]:
    if (pattern := options.get("pattern")) and not re.fullmatch(pattern, value):
        yield f"{where} must match {pattern}"
    if (longest := options.get("maxLength")) and len(value) > longest:
        yield f"{where} must be at most {longest} characters"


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


def unknown_values(table: str, rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """The columns in which a line on record has a value that this version does not know."""
    return sorted({column for row, unknown in _judged(table, rows) for column in unknown})


def understood[R: Mapping[str, Any]](table: str, rows: Iterable[R]) -> list[R]:
    """The lines on record without those that have such a value."""
    return [row for row, unknown in _judged(table, rows) if not unknown]


def by_a_newer_version[R: Mapping[str, Any]](table: str, rows: Iterable[R]) -> list[R]:
    """Those that do: only a newer version can have written them."""
    return [row for row, unknown in _judged(table, rows) if unknown]


def _judged[R: Mapping[str, Any]](table: str, rows: Iterable[R]) -> Iterator[tuple[R, list[str]]]:
    allowed = {p["name"]: (None, *values) for p in load(table).properties if (values := enum_of(p))}
    return ((row, [c for c, values in allowed.items() if row.get(c) not in values]) for row in rows)


# --- structured output ----------------------------------------------------------------------------------------------


def pydantic_model(table: str, column: str) -> type[BaseModel]:
    """The Pydantic model of an object column, built from its nested properties.

    Numeric limits are left out, because the structured-output endpoint does not take them. A caller clears what is
    outside them (`null_out_of_range`), and the lake refuses a reading that still breaks one.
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


def json_schema(prop: Mapping[str, Any]) -> dict[str, Any]:
    """A column as an assistant is told of it. Without "this or null": some apps refuse that, and what may be null can be
    left out."""
    kind = prop["logicalType"]
    said = [prop.get("description", "")]
    schema: dict[str, Any] = {"type": "string", "format": "date"} if kind == "date" else {"type": kind}
    if allowed := enum_of(prop):
        schema["enum"] = list(allowed)
        said += [f"{e['value']}: {e['description']}" for e in prop["enum"] if e.get("description")]
    if items := prop.get("items"):
        schema["items"] = json_schema(items)
    if fields := prop.get("properties"):
        schema["properties"] = {p["name"]: json_schema(p) for p in fields}
        schema["required"] = [p["name"] for p in fields if p.get("required")]
    return schema | ({"description": text} if (text := " ".join(filter(None, said))) else {})


def null_out_of_range(prop: Mapping[str, Any], value: Any) -> Any:
    """`value` with every number outside its contract's limits set to null, at any depth.

    Also a required one: only the caller knows what to put there, and the lake refuses the row until it has.
    """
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
    found: list[Check] = []

    def add(id_: str, description: str, condition: str) -> None:
        rows = f"{table} WHERE {condition}"
        found.append(Check(table, id_, description, f"{_COUNT}{rows}", f"SELECT * FROM {rows}"))

    def duplicates(id_: str, columns: list[str]) -> None:
        cols = ", ".join(columns)
        inner = (
            f"SELECT {cols} FROM {table} WHERE {columns[0]} IS NOT NULL GROUP BY {cols} HAVING COUNT(*) > 1"
        )
        found.append(Check(table, id_, f"{cols} is unique", f"{_COUNT}({inner})", inner))

    if contract.primary_key:
        duplicates("primary_key_unique", contract.primary_key)
    for p in contract.properties:
        c = p["name"]
        if p.get("required"):
            add(f"{c}_required", f"{c} is never null", f"{c} IS NULL")
        if p.get("unique") and contract.primary_key != [c]:
            duplicates(f"{c}_unique", [c])
        if enum_of(p):
            allowed = ", ".join(literal(v) for v in enum_of(p))
            add(f"{c}_allowed_values", f"{c} holds only allowed values", f"{c} NOT IN ({allowed})")
        if p["logicalType"] == "array" and enum_of(p.get("items", {})):
            allowed = ", ".join(literal(v) for v in enum_of(p["items"]))
            add(
                f"{c}_allowed_values", f"{c} holds only allowed values", f"NOT list_has_all([{allowed}], {c})"
            )
        options = p.get("logicalTypeOptions", {})
        if "pattern" in options:
            pattern = literal(options["pattern"])
            add(f"{c}_pattern", f"{c} matches {options['pattern']}", f"NOT regexp_matches({c}, {pattern})")
        if p["logicalType"] in ("integer", "number") and ("minimum" in options or "maximum" in options):
            sides = [f"{c} < {options['minimum']}"] if "minimum" in options else []
            sides += [f"{c} > {options['maximum']}"] if "maximum" in options else []
            limits = f"{options.get('minimum', '')} to {options.get('maximum', '')}".strip()
            add(f"{c}_limits", f"{c} within {limits}", " OR ".join(sides))
        for r in p.get("relationships", []):
            other, key = r["to"].split(".")
            condition = f"{c} IS NOT NULL AND {c} NOT IN (SELECT {key} FROM {other} WHERE {key} IS NOT NULL)"
            add(f"{c}_exists_in_{other}", f"{c} exists in {r['to']}", condition)
        found += [_sql_rule(table, rule, c) for rule in p.get("quality", [])]
    found += [_sql_rule(table, rule) for rule in contract.object.get("quality", [])]
    ids = [c.id for c in found]
    if len(ids) != len(set(ids)):
        raise ContractError(f"{table}: two rules share an id")
    return tuple(found)


@cache
def read_by_rules(table: str) -> dict[str, dict[str, str]]:
    """The tables that the rules of a contract read, itself among them when a rule compares its rows: each with the
    columns they name and their types."""
    text = " ".join(check.sql for check in checks(table))
    others = {name for name in names() if name != table and re.search(rf"\b(FROM|JOIN) {name}\b", text)}
    if table in load(table).references:
        others.add(table)
    return {
        name: {c: t for c, t in load(name).columns.items() if re.search(rf"\b{c}\b", text)}
        for name in sorted(others)
    }


def _sql_rule(table: str, rule: Mapping[str, Any], column: str = "") -> Check:
    if rule.get("type") != "sql":
        raise ContractError(
            f"{table}: rule {rule.get('id')} is not type sql; write limits as column properties"
        )
    query = rule["query"].replace("{object}", table).replace("{property}", column)
    broken = f"SELECT CASE WHEN {_operator(rule, 'n')} THEN GREATEST(n, 1) ELSE 0 END FROM ({query}) AS q(n)"
    rows = f"SELECT * FROM {query.removeprefix(_COUNT)}" if query.startswith(_COUNT) else ""
    return Check(table, rule["id"], rule["description"], broken, rows)


def broken_rules(
    con: duckdb.DuckDBPyConnection, tables: Iterable[str], *, apart_from: str = "", skip: str = ""
) -> list[str]:
    """Run every rule of `tables` on a connection that has them as tables or views; one line per broken rule.

    `apart_from` names a table with the keys of rows that are there to be pointed to, and are not judged themselves. The
    rule with the id `skip` is not run.
    """
    broken = []
    for table in tables:
        want = list(load(table).columns.items())
        have = [(r[0], r[1]) for r in con.execute(f"DESCRIBE {table}").fetchall()]
        if have != want:
            wrong = [f"{c} {t}" for c, t in have if (c, t) not in want] or "in another order"
            absent = [f"{c} {t}" for c, t in want if (c, t) not in have]
            broken.append(f"{table}: columns are {wrong}, the contract says {absent or 'otherwise'}")
            continue
        for check in [_of_the_others(check, apart_from) for check in checks(table) if check.id != skip]:
            row = con.execute(check.sql).fetchone()
            if row and row[0]:
                which = "; ".join(_named_rows(con, check))
                broken.append(
                    f"{table}.{check.id}: {row[0]} rows break it ({check.description}){which and f': {which}'}"
                )
    return broken


def _of_the_others(check: Check, known: str) -> Check:
    """The rule without the rows whose key is in the table `known`. A rule that cannot name its rows stays as it is."""
    if not (known and check.rows):
        return check
    key = ", ".join(load(check.table).primary_key)
    # A row without a key is in no table, so it is judged.
    rows = f"SELECT * FROM ({check.rows}) WHERE (({key}) IN (SELECT ({key}) FROM {known})) IS NOT TRUE"
    return replace(check, sql=f"{_COUNT}({rows})", rows=rows)


def _named_rows(con: duckdb.DuckDBPyConnection, check: Check) -> list[str]:
    """The first rows that break a rule, by the ids every row of the table has, or by what the rule groups by."""
    if not check.rows:
        return []
    found = con.execute(f"{check.rows} LIMIT {_NAMED}")
    columns = [c[0] for c in found.description or []]
    ids = [p["name"] for p in load(check.table).properties if p.get("required") and p["name"].endswith("_id")]
    shown = [c for c in columns if c in ids] or columns[:1]
    return [", ".join(f"{c} {str(row[columns.index(c)])[:80]!r}" for c in shown) for row in found.fetchall()]


# --- the files themselves -------------------------------------------------------------------------------------------


_LAYERS = ("raw", "staging", "intermediate", "mart", "interface")


def file_problems() -> list[str]:
    """Problems of the contract files: what covenant finds, the ODCS schema first, and this repository's own few rules."""
    from . import codegen

    try:
        codegen.tables()
    except ValueError as e:
        return [str(e)]
    problems = []
    for name in names():
        contract = load(name)
        if contract.doc["id"] != name or contract.object["name"] != name:
            problems.append(f"{name}: id, table and file name differ")
        if contract.layer not in _LAYERS and not contract.custom("stagedBy"):
            problems.append(f"{name}: customProperty layer or stagedBy is missing")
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
