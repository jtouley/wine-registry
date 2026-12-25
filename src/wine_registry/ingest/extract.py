"""The reading of a photo: what is printed on the label, as the contract describes it.

Its shape comes from contracts/raw_bottle_photos.odcs.yaml, the instructions for whoever reads from
config/label_prompt.md. A reading is a claim about the photo: numbers outside their limits, control characters and
barcodes that fail their check digit are taken out before anyone uses it. assistant.py and api_reader.py are the two
ways to one.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Protocol

from .. import contracts, settings
from .photos import Photo

PROMPT = settings.CONFIG / "label_prompt.md"
# Fields that can be seen without reading a word, or that say how the reading went.
_NOT_READ_FROM_TEXT = frozenset({"colour", "is_sparkling", "legibility"})
_ASSISTANT = "assistant"  # the part of the prompt that is not about a kind of photo
_GTIN_LENGTHS = (8, 12, 13, 14)


@dataclass(frozen=True)
class Reading:
    """How a reading ended (extraction_status), what was read, by whom (extraction_model), and why it failed."""

    status: str
    data: dict[str, Any] | None
    model: str | None
    detail: str


class Extractor(Protocol):
    def read(self, photo: Photo, role: str) -> Reading: ...


def reading(data: Mapping[str, Any], role: str, by: str) -> Reading:
    """The reading in an answer of the right shape, cleaned. It is illegible when there is nothing in it to go by."""
    kept = clean(data, role)
    found = kept["pour_hue"] if role == "pour_color" else any(_has_text(label) for label in kept["labels"])
    return Reading("read" if found else "illegible", kept, by, "" if found else "nothing could be read")


# --- the prompt -----------------------------------------------------------------------------------------------------


def prompt(role: str) -> tuple[str, str]:
    """The general instructions, and those for this kind of photo."""
    general, by_role = _prompt_file()
    if role not in by_role or role == _ASSISTANT:
        known = ", ".join(r for r in by_role if r != _ASSISTANT)
        raise ValueError(f"photo_role must be one of {known}, not {str(role)[:60]!r}")
    return general, by_role[role]


def prompt_for_the_assistant() -> str:
    """What only the assistant needs to be told, which has the person to talk to and hands its reading in."""
    return _prompt_file()[1][_ASSISTANT]


def _prompt_file() -> tuple[str, dict[str, str]]:
    general, *parts = re.split(r"^## (\w+)$", PROMPT.read_text(encoding="utf-8"), flags=re.MULTILINE)
    return general.strip(), {k: v.strip() for k, v in zip(parts[::2], parts[1::2], strict=True)}


def prompt_version() -> str:
    return list(settings.config("extraction")["prompt_versions"])[-1]


@cache
def model() -> type[Any]:
    """The shape of a reading, built from the contract."""
    return contracts.pydantic_model("raw_bottle_photos", "extracted_json")


# --- the answer -----------------------------------------------------------------------------------------------------


def clean(data: Mapping[str, Any], role: str) -> dict[str, Any]:
    """The reading with everything taken out that cannot be right."""
    spec = contracts.load("raw_bottle_photos").spec("extracted_json")
    limit = settings.config("extraction")["max_text_characters"]
    kept = _clean_text(contracts.null_out_of_range(spec, data), limit)
    kept["unread_bottles"] = kept["unread_bottles"] or 0  # required; a negative count was nulled above
    if role != "pour_color":
        kept["pour_hue"] = None
    for label in kept["labels"]:
        label["barcode"] = barcode(label["barcode"])
    return kept


def _clean_text(value: Any, limit: int) -> Any:
    if isinstance(value, dict):
        return {k: _clean_text(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [v for v in (_clean_text(v, limit) for v in value) if v is not None]
    return plain_text(value, limit) if isinstance(value, str) else value


def plain_text(text: str, limit: int) -> str | None:
    """One line without control, invisible or direction-changing characters; None when empty or over the limit."""
    line = " ".join("".join(map(_visible, text)).split())
    return line if 0 < len(line) <= limit else None


def _visible(character: str) -> str:
    category = unicodedata.category(character)
    return "" if category == "Cf" else " " if category[0] in "CZ" else character


def barcode(text: str | None) -> str | None:
    """The digits of an EAN or UPC whose check digit holds, else None: one misread digit is another product."""
    digits = re.sub(r"[\s-]", "", text or "")
    if not re.fullmatch(r"[0-9]+", digits) or len(digits) not in _GTIN_LENGTHS:
        return None
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(reversed(digits)))
    return digits if total % 10 == 0 else None


def _has_text(label: Mapping[str, Any]) -> bool:
    return any(v not in (None, []) for k, v in label.items() if k not in _NOT_READ_FROM_TEXT)
