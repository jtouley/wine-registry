"""Reading a cellar file; seeds/example.yaml shows its form.

All of it is checked before any of it is used, and every mistake is named with its entry and line: a bottle that was
loaded wrong stays on record, and YAML itself passes over a line that is there twice.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .. import settings
from . import fields, wines
from .wines import Facts

_LIST = "bottles"
_PARTS = {"wine": wines.FIELDS, "bottle": (*fields.OF_A_BOTTLE, *fields.ALSO_CALLED)}
_ENTRY = ("key", *_PARTS)


@dataclass(frozen=True)
class Entry:
    key: str
    facts: Facts
    details: dict[str, Any]


def read(path: Path) -> list[Entry]:
    """The entries of the file, in its order. Raises one ValueError that names everything to correct."""
    try:
        node, document = _parsed(path)
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ValueError(f"{path.name} cannot be read as YAML: {' '.join(str(e).split())}") from e
    entries: list[Entry] = []
    problems = list(_file_problems(node, document)) or list(_entry_problems(node, document[_LIST], entries))
    if problems:
        raise ValueError("\n- ".join([f"{path.name} was not loaded, and nothing was added.", *problems]))
    return entries


def _entry_problems(node: Any, listed: list[Any], entries: list[Entry]) -> Iterator[str]:
    """What is wrong with each entry; the right ones are added to `entries`."""
    [(_, nodes)] = node.value
    keys: dict[str, str] = {}
    for number, (part, raw) in enumerate(zip(nodes.value, listed, strict=True), 1):
        where = f"line {part.start_mark.line + 1}, entry {number}"
        try:
            entry = _entry(part, raw)
        except ValueError as e:
            name = f" ({raw['key']})" if isinstance(raw, Mapping) and raw.get("key") else ""
            yield f"{where}{name}: {e}"
            continue
        if entry.key in keys:
            yield f"{where} ({entry.key}): {keys[entry.key]} has this key too; each bottle needs its own"
        keys.setdefault(entry.key, where)
        entries.append(entry)


def _parsed(path: Path) -> tuple[Any, Any]:
    """The file as YAML's nodes, which know their lines and hold every key, and as plain values."""
    text = path.read_text(encoding="utf-8")
    return yaml.compose(text, Loader=settings.YAML_LOADER), yaml.load(text, Loader=settings.YAML_LOADER)


def _file_problems(node: Any, document: Any) -> Iterator[str]:
    if not isinstance(document, Mapping) or _LIST not in document:
        yield f"it needs a list called {_LIST}, like seeds/example.yaml"
        return
    yield from (f"{said}: put all entries under one {_LIST}" for said in _given_twice(node))
    if unknown := [str(name) for name in document if name != _LIST]:
        yield f"{', '.join(unknown)}: beside {_LIST} the file holds nothing"
    if not isinstance(document[_LIST], list):
        yield f"{_LIST} must be a list: each entry begins with a dash"


def _entry(node: Any, raw: Any) -> Entry:
    if not isinstance(raw, Mapping):
        raise ValueError(f"it holds key and wine, and bottle if there is more to say, not {raw!r}")
    if twice := list(_given_twice(node)):
        raise ValueError(f"{'; '.join(twice)}. Does a dash lack where the next entry begins?")
    if astray := [_where_it_belongs(name) for name in raw if name not in _ENTRY]:
        raise ValueError("; ".join(astray))
    key = raw.get("key")
    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"key must be a text of your own that no other entry has, not {key!r}")
    for part, value in node.value:
        if part.value in _PARTS and (twice := list(_given_twice(value))):
            raise ValueError(f"{part.value}: {'; '.join(twice)}")
    facts, details = (_part(raw, name) for name in _PARTS)
    if not facts.get("producer"):
        raise ValueError("wine: a bottle needs at least a producer")
    fields.refuse_bought_before_the_vintage(facts.get("vintage"), details.get("purchase_date"))
    return Entry(key.strip(), facts, details)


def _part(raw: Mapping[str, Any], name: str) -> dict[str, Any]:
    """What an entry says under `wine` or `bottle`, checked."""
    stated = raw.get(name)
    if stated is None:
        return {}
    if not isinstance(stated, Mapping):
        raise ValueError(f"{name} must hold fields by name, one per line, not {stated!r}")
    if astray := [_where_it_belongs(field, name) for field in stated if field not in _PARTS[name]]:
        raise ValueError(f"{name}: {'; '.join(astray)}")
    facts, details = fields.split(stated)
    return facts if name == "wine" else details


def _where_it_belongs(name: Any, under: str | None = None) -> str:
    part = next((part for part, known in _PARTS.items() if name in known), None)
    if part:
        return f"{name} belongs under {part}"
    if under:
        return f"{name} is not known here: it can be {', '.join(_PARTS[under])}"
    return f"{name} is not known here: an entry holds {', '.join(_ENTRY)}, and stands for one bottle"


def _given_twice(node: Any) -> Iterator[str]:
    """The names a mapping holds more than once: YAML would keep the last one and say nothing."""
    pairs: Sequence[Any] = node.value if isinstance(node, yaml.MappingNode) else ()
    first: dict[str, int] = {}
    for name, _ in pairs:
        line = name.start_mark.line + 1
        if str(name.value) in first:
            yield f"{name.value} is given twice, in lines {first[name.value]} and {line}"
        first.setdefault(str(name.value), line)
