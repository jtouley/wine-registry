"""Where things are, and the YAML configuration. No schema, vocabulary or threshold is written in Python."""

from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

# The package runs from its checkout (an editable install), like the repositories it follows.
ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
CATALOG = ROOT / "catalog"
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


def owns_tables() -> bool:
    """Whether the tables that this server works out replace those in the dataset also when a newer version made them:
    $WINE_REGISTRY_OWNS_TABLES, `yes` or `no`. It is for the one online server, so that its owner can go back to an older
    version of it. Off unless it is said."""
    said = os.environ.get("WINE_REGISTRY_OWNS_TABLES", "").strip() or "no"
    if said not in ("yes", "no"):
        raise ValueError("WINE_REGISTRY_OWNS_TABLES is yes or no")
    return said == "yes"


def time_zone() -> ZoneInfo | None:
    """Where the owner's days begin and end: $WINE_REGISTRY_TIME_ZONE, such as Europe/Paris. None: this computer's
    clock, which is the owner's own unless the server runs somewhere else."""
    name = os.environ.get("WINE_REGISTRY_TIME_ZONE")
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"WINE_REGISTRY_TIME_ZONE is {name!r}, not a name such as Europe/Paris") from e


def start_of(day: date) -> datetime:
    """When a day of the owner's begins, as the lake keeps it."""
    return from_the_clock(datetime.combine(day, time()))


def from_the_clock(moment: datetime) -> datetime:
    """A time on the owner's clock, as the lake keeps it."""
    return moment.replace(tzinfo=time_zone()).astimezone(UTC).replace(tzinfo=None)


def on_the_clock(moment: datetime | str) -> datetime:
    """A time of the lake, or its text, on the owner's clock."""
    kept = datetime.fromisoformat(moment) if isinstance(moment, str) else moment
    return kept.replace(tzinfo=UTC).astimezone(time_zone()).replace(tzinfo=None)


def day_of(moment: datetime | str) -> date:
    """The owner's day in which a time of the lake falls. No date comes from such a time in another way: what its text
    begins with is the day of UTC, which on an evening in America is the next one."""
    return on_the_clock(moment).date()


def minute_of(moment: datetime | str) -> str:
    """A time of the lake as somebody reads it, on the owner's clock. The models have the macro `minute` for it."""
    return f"{on_the_clock(moment):%Y-%m-%d %H:%M}"


def latest_day(moment: datetime | None = None) -> date:
    """The last day that has begun, now or at another moment of the lake: the owner's, and when nobody said where they
    are the last one that has begun anywhere, which is this long before it does in UTC."""
    return day_of((moment or utcnow()) + (timedelta() if time_zone() else timedelta(hours=14)))


def today() -> date:
    """The day drink_status is worked out for: $WINE_REGISTRY_AS_OF, else the owner's day now."""
    as_of = os.environ.get("WINE_REGISTRY_AS_OF")
    if not as_of:
        return day_of(utcnow())
    try:
        return date.fromisoformat(as_of)
    except ValueError as e:
        raise ValueError(f"WINE_REGISTRY_AS_OF is {as_of!r}, not a day written YYYY-MM-DD") from e


def recommendations(lake_root: Path) -> dict[str, Any]:
    """config/recommendations.yaml with the owner's private <lake>/profile.yaml laid over it."""
    private = lake_root / "profile.yaml"
    try:
        return _with_profile(private.read_bytes()) if private.exists() else config("recommendations")
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ValueError(f"profile.yaml cannot be read: {' '.join(str(e).split())}") from e


@cache
def _with_profile(own: bytes) -> dict[str, Any]:
    """Read once for as long as the file says the same: an engine looks at its settings hundreds of times for an answer."""
    return _merge(config("recommendations"), yaml.safe_load(own.decode()) or {}, "profile.yaml")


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
