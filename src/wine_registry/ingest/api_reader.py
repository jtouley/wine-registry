"""Photos read by a vision model through the Anthropic API, when the command line is told to: `--read-with-api`.

Nothing else imports this module. The server has no key and asks no API: the assistant the person is talking to reads
their photos (assistant.py).
"""

from __future__ import annotations

import base64
from functools import cache
from typing import Any

import anthropic
from pydantic import ValidationError

from .. import settings
from .extract import Reading, model, plain_text, prompt, prompt_version, reading
from .photos import Photo


class ApiReader:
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
            parsed = model().model_validate_json(text)
        except ValidationError as e:
            return Reading(
                "failed", None, None, f"the answer breaks the contract in {e.error_count()} places"
            )
        # The model that answered: after a refusal that is the fallback, not the one asked.
        return reading(parsed.model_dump(), role, f"{answer.model}@{prompt_version()}")


@cache
def _schema() -> dict[str, Any]:
    return anthropic.transform_schema(model())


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
