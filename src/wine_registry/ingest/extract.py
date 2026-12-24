"""Reading a photo with Claude's vision: what is printed on the label, as the contract describes it.

The shape of the answer comes from contracts/raw_bottle_photos.odcs.yaml, the instructions from
config/label_prompt.md, the model from config/extraction.yaml. What comes back is a claim about the photo: numbers
outside their limits, control characters and barcodes that fail their check digit are taken out before anyone uses it.
"""

from __future__ import annotations

import base64
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Protocol

import anthropic
from pydantic import ValidationError

from .. import contracts, settings
from .photos import Photo

PROMPT = settings.CONFIG / "label_prompt.md"
# Fields that can be seen without reading a word, or that say how the reading went.
_NOT_READ_FROM_TEXT = frozenset({"colour", "is_sparkling", "legibility"})
_GTIN_LENGTHS = (8, 12, 13, 14)


@dataclass(frozen=True)
class Reading:
    """How a reading ended (extraction_status), what was read, '<model>@<prompt version>', and why it failed."""

    status: str
    data: dict[str, Any] | None
    model: str | None
    detail: str


class Extractor(Protocol):
    def read(self, photo: Photo, role: str) -> Reading: ...


def default() -> Extractor:
    return ClaudeExtractor()


class ClaudeExtractor:
    """Never raises for a photo that cannot be read: the status says so, and the photo can be read again."""

    def __init__(self, client: anthropic.Anthropic | None = None):
        self._client = client

    def read(self, photo: Photo, role: str) -> Reading:
        system, instructions = prompt(role)
        if photo.preview is None:
            return Reading("failed", None, None, photo.problem)
        config, schema = settings.config("extraction")["model"], _schema()
        try:
            client = self._client or anthropic.Anthropic()
            if client.api_key is None and client.auth_token is None and client.credentials is None:
                return Reading("skipped", None, None, "no Anthropic credential on this computer")
            # Not messages.parse: it validates before the stop reason can be looked at, so a refusal that cuts the
            # answer short would come out as a validation error.
            answer = client.beta.messages.create(
                model=config["id"],
                max_tokens=config["max_tokens"],
                betas=config["betas"],
                fallbacks=config["fallbacks"],
                system=system,
                output_config={
                    "effort": config["effort"],
                    "format": {"type": "json_schema", "schema": schema},
                },
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/jpeg",
                                    "data": base64.standard_b64encode(photo.preview).decode(),
                                },
                            },
                            {"type": "text", "text": instructions},
                        ],
                    }
                ],
            )
        except anthropic.CredentialsError as e:
            return Reading("skipped", None, None, f"the Anthropic credential cannot be used: {_short(e)}")
        except anthropic.AnthropicError as e:  # connection, rate limit, any status the API answers with
            return Reading("failed", None, None, _what_failed(e))
        except (
            Exception
        ) as e:  # what the SDK lets through: a key, an address or a proxy that cannot be used at all
            return Reading("failed", None, None, _what_failed(e))

        if answer.stop_reason == "refusal":
            category = getattr(answer.stop_details, "category", None)
            return Reading("refused", None, None, f"the model declined ({category or 'no category given'})")
        if answer.stop_reason != "end_turn":
            return Reading("failed", None, None, f"the answer is not usable: {answer.stop_reason}")
        text = next((b.text for b in reversed(answer.content) if b.type == "text"), "")
        try:
            parsed = _model().model_validate_json(text)
        except ValidationError as e:
            return Reading(
                "failed", None, None, f"the answer breaks the contract in {e.error_count()} places"
            )
        data = clean(parsed.model_dump(), role)
        found = (
            data["pour_hue"] if role == "pour_color" else any(_has_text(label) for label in data["labels"])
        )
        # The model that answered: after a refusal that is the fallback, not the one asked.
        model = f"{answer.model}@{prompt_version()}"
        return Reading(
            "read" if found else "illegible", data, model, "" if found else "nothing could be read"
        )


# --- the prompt -----------------------------------------------------------------------------------------------------


def prompt(role: str) -> tuple[str, str]:
    """The general instructions, and those for this kind of photo."""
    general, *parts = re.split(r"^## (\w+)$", PROMPT.read_text(encoding="utf-8"), flags=re.MULTILINE)
    by_role = dict(zip(parts[::2], parts[1::2], strict=True))
    if role not in by_role:
        raise ValueError(f"photo_role must be one of {', '.join(by_role)}, not {role!r}")
    return general.strip(), by_role[role].strip()


def prompt_version() -> str:
    return list(settings.config("extraction")["prompt_versions"])[-1]


@cache
def _model() -> type[Any]:
    return contracts.pydantic_model("raw_bottle_photos", "extracted_json")


@cache
def _schema() -> dict[str, Any]:
    return anthropic.transform_schema(_model())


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


def _what_failed(error: Exception) -> str:
    """The error in words that never hold the credential, of whatever kind the sign-in is: a gateway may quote it back,
    and so does the HTTP library when it refuses one that ends in a line break."""
    request = getattr(error, "request", None)
    sent = " ".join(request.headers.get(h, "") for h in ("authorization", "x-api-key")) if request else ""
    name = type(error).__name__
    if isinstance(error, UnicodeError) or isinstance(error.__cause__, UnicodeError) or not sent.isprintable():
        return "the Anthropic key is malformed: it holds a line break or a character that cannot be sent"
    if not isinstance(error, anthropic.AnthropicError):
        return f"the request could not be made ({name}): check the API address and the proxy that are set"
    if any(word in str(error) for word in sent.split() if word != "Bearer"):
        return f"{name}: its text is left out, because it quotes the key"
    return f"{name}: {_short(error)}"


def _short(error: Exception) -> str:
    return plain_text(str(getattr(error, "message", error))[:200], 200) or "no message"
