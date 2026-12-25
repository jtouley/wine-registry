"""Photos read by the assistant the person is talking to, on the subscription they have.

It is given the picture and the instructions (`to_read`), and hands in what it read (`handed_in`). That goes through
the same checks as the answer of a model asked through the API.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .. import contracts, settings
from ..lake import Lake
from . import photos
from .extract import Reading, model, plain_text, prompt, prompt_for_the_assistant, prompt_version, reading

_READER = "assistant"
_NAMED = 10  # problems of a reading that are named; the rest are counted


def to_read(
    lake: Lake,
    role: str,
    source: Path | bytes | str | None = None,
    part: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """What an assistant needs to read a photo. Nothing is written.

    `image` holds the bytes of a small upright copy without metadata, null without a photo: one that was dropped into
    the chat is there already. With a `part`, by its left, top, right and bottom in fractions of the photo, it is that
    part with the detail of the original, for what was too small to read; the instructions and the schema were given
    with the whole. `shown` says which part of the photo the picture is and how many pixels each has: a small part is
    widened and enlarged.
    """
    instructions = "\n\n".join([*prompt(role), prompt_for_the_assistant()])
    if part is not None and source is None:
        raise ValueError(
            "To look closer at a part, the photo itself is needed: its path, or the SHA-256 of a stored one."
        )
    photo = photos.find(lake, source) if source is not None else None
    shown = photos.for_the_assistant(photo, part) if photo else None
    return {
        "photo_sha256": photo.sha256 if photo else None,
        "photo_role": role,
        "image": shown.image if shown else None,
        "media_type": photos.ASSISTANT_TYPE if shown else None,
        "shown": shown.facts() if shown else None,
        "instructions": instructions if part is None else None,
        "schema": model().model_json_schema() if part is None else None,
        "prompt_version": prompt_version(),
    }


def handed_in(answer: Mapping[str, Any], role: str, version: str | None = None) -> Reading:
    """The reading an assistant hands in, checked. `version` is the prompt_version it was given, if it was given one.

    What is left out counts as not read. Raises ValueError naming every value that the contract does not allow.
    """
    prompt(role)
    config = settings.config("extraction")
    versions = list(config["prompt_versions"])
    known = versions[versions.index(config["assistant_prompts_from"]) :]
    if version is not None and version not in known:
        raise ValueError(
            f"prompt_version must be one of {', '.join(known)}, as it was given, or be left out."
        )
    spec = contracts.load("raw_bottle_photos").spec("extracted_json")
    try:
        whole = _whole(spec, answer)
        parsed = model().model_validate(whole)
    except ValidationError as e:
        problems = "; ".join(f"{_place(error['loc'])}: {error['msg']}" for error in e.errors()[:_NAMED])
        if e.error_count() > _NAMED:
            problems += f"; and {e.error_count() - _NAMED} more"
        raise ValueError(f"The reading does not fit its schema, so it was not used. {problems}.") from e
    return reading(parsed.model_dump(), role, f"{_READER}@{version}" if version else _READER)


def _whole(spec: Mapping[str, Any], value: Any) -> Any:
    """The value with a null, or an empty list, for each field that was left out and may be unknown."""
    if spec["logicalType"] == "array":
        return [_whole(spec["items"], v) for v in value] if isinstance(value, list) else value
    if spec["logicalType"] != "object" or not isinstance(value, Mapping):
        return value
    full = dict(value)
    for field in spec["properties"]:
        name = field["name"]
        if field["logicalType"] == "array" and full.get(name) is None:
            full[name] = []
        elif not field.get("required"):
            full.setdefault(name, None)
        if name in full:
            full[name] = _whole(field, full[name])
    return full


def shelf_labels(given: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The wines of a shelf as an assistant read them, or the person typed them, checked against contracts/shelf_labels. Raises
    ValueError naming the label and every value that the contract doesn't allow."""
    checked = []
    for number, label in enumerate(given, 1):
        said = {name: value for name, value in label.items() if value not in (None, "", [])}
        try:
            checked.append(contracts.complete_row("shelf_labels", said))
        except contracts.ContractError as e:
            raise ValueError(f"Label {number} of {len(given)}: {e}") from e
    return checked


def shelf_schema() -> dict[str, Any]:
    """The entries of `shelf_labels` as JSON schema."""
    columns = contracts.load("shelf_labels").properties
    return {"type": "object", "properties": {c["name"]: contracts.json_schema(c) for c in columns}}


def _place(path: tuple[int | str, ...]) -> str:
    """Where in the reading, with labels counted from 1 as everywhere else. A name may be the caller's own."""
    parts = [str(p + 1) if isinstance(p, int) else plain_text(p, 60) or "?" for p in path]
    return " ".join(parts) or "the reading"
