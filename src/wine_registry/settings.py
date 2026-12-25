"""Where things are, and the YAML configuration. No schema, vocabulary or threshold is written in Python."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime
from functools import cache
from pathlib import Path
from typing import Any

import yaml

# The package runs from its checkout (an editable install), like the repositories it follows.
ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
ONTOLOGY = ROOT / "ontology"
CONFIG = ROOT / "config"
DBT = ROOT / "dbt"
# Sent with every request. The program and nothing else: an address of this repository would name its owner.
USER_AGENT = "wine-registry/0.1"
# Read by huggingface_hub when it is first imported, which nothing here does before this line. Otherwise it asks the Hub
# for a list of AI agents before its first request of the day, and names the one it runs in with every request.
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
# Read then too. Otherwise it sends the owner's key with every call that does not say, also for other libraries.
os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"


_A_KEY = re.compile("KEY|TOKEN|SECRET|PASSWORD")


def without_keys() -> dict[str, str]:
    """The environment for a program that this one starts: what it was started with is there for others to read."""
    return {name: value for name, value in os.environ.items() if not _A_KEY.search(name)}


def lake_dir() -> Path:
    """The local mirror of the private dataset: $WINE_REGISTRY_LAKE, else ./lake in the checkout."""
    return Path(os.environ.get("WINE_REGISTRY_LAKE") or ROOT / "lake").expanduser().resolve()


# Five times as fast, where PyYAML was built with it: half a second less for the regions.
YAML_LOADER: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@cache
def read_yaml(path: Path) -> Any:
    """A YAML file, read once. Callers must not change what it returns."""
    return yaml.load(path.read_text(encoding="utf-8"), Loader=YAML_LOADER)


def config(name: str) -> dict[str, Any]:
    return read_yaml(CONFIG / f"{name}.yaml")


def ontology(name: str) -> dict[str, Any]:
    return read_yaml(ONTOLOGY / f"{name}.yaml")


def utcnow() -> datetime:
    """Now, UTC, without a zone: every timestamp in the lake is UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


def today() -> date:
    """The day drink_status is worked out for: $WINE_REGISTRY_AS_OF, else today on this computer."""
    as_of = os.environ.get("WINE_REGISTRY_AS_OF")
    try:
        return date.fromisoformat(as_of) if as_of else date.today()
    except ValueError as e:
        raise ValueError(f"WINE_REGISTRY_AS_OF is {as_of!r}, not a day written YYYY-MM-DD") from e


def recommendations(lake_root: Path) -> dict[str, Any]:
    """config/recommendations.yaml with the owner's private <lake>/profile.yaml laid over it."""
    base = config("recommendations")
    private = lake_root / "profile.yaml"
    if not private.exists():
        return base
    try:
        own = yaml.safe_load(private.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ValueError(f"profile.yaml cannot be read: {' '.join(str(e).split())}") from e
    return _merge(base, own or {}, "profile.yaml")


def _merge(base: dict[str, Any], over: Any, where: str) -> dict[str, Any]:
    if not isinstance(over, dict):
        raise ValueError(f"{where}: must hold settings by name, not {over!r}")
    merged = dict(base)
    for key, value in over.items():
        if key not in base:
            raise ValueError(f"{where}: unknown setting {key!r}")
        if isinstance(base[key], dict):
            merged[key] = _merge(base[key], value, f"{where}: {key}")
        elif value is None or _kind(value) == _kind(base[key]):  # null switches a limit off
            merged[key] = value
        else:
            raise ValueError(f"{where}: {key} must be a {_kind(base[key])}, not {value!r}")
    return merged


def _kind(value: Any) -> str:
    return "number" if type(value) in (int, float) else type(value).__name__
