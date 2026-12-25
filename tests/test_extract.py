"""The reading of a photo, against the real SDK with a transport that answers in place of the network."""

import base64
import hashlib
import io
import json
import os

import anthropic
import httpx2
import pytest
from anthropic.lib.credentials import AccessToken
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.ingest import api_reader, cellar, extract, photos

CONFIG = settings.config("extraction")
LABEL = contracts.load("raw_bottle_photos").spec("extracted_json")["properties"][0]["items"]
NOTHING = {p["name"]: [] if p["logicalType"] == "array" else None for p in LABEL["properties"]}


def label(**fields):
    return NOTHING | {"legibility": "clear"} | fields


def reading(*labels, hue=None, unread=0):
    return {"labels": list(labels), "pour_hue": hue, "unread_bottles": unread}


@pytest.fixture(scope="module")
def label_photo():
    out = io.BytesIO()
    Image.new("RGB", (40, 60), "beige").save(out, "PNG")
    return photos.read_image(out.getvalue())


class Answers:
    """Stands in for the API: answers with `body`, a status or an exception, and keeps what was sent."""

    def __init__(
        self,
        body=None,
        stop_reason="end_turn",
        status=200,
        raises=None,
        model=None,
        says="try\x1b[31m later",
        **more,
    ):
        text = body if isinstance(body, str) else json.dumps(body)
        content = [] if body is None else [{"type": "text", "text": text}]
        self.answer = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model or CONFIG["model"]["id"],
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        } | more
        self.status, self.raises, self.says, self.requests = status, raises, says, []

    def __call__(self, request):
        self.requests.append(request)
        if self.raises:
            raise self.raises
        if self.status != 200:
            error = {"type": "error", "error": {"type": "api_error", "message": self.says}}
            return httpx2.Response(self.status, json=error)
        return httpx2.Response(200, json=self.answer)

    def extractor(self, **credential):
        client = anthropic.Anthropic(
            **(credential or {"api_key": "none"}),
            base_url="https://api.invalid",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self)),
        )
        return api_reader.ApiReader(client)

    def read(self, photo, role="front_label", **credential):
        return self.extractor(**credential).read(photo, role)


def test_what_is_sent(label_photo):
    api = Answers(reading(label(producer="Domaine Imaginaire")))
    assert api.read(label_photo).status == "read"
    [request] = api.requests
    sent = json.loads(request.content)
    assert sent["model"] == CONFIG["model"]["id"] and sent["max_tokens"] == 16000
    assert request.headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert sent["fallbacks"] == "default" and sent["output_config"]["effort"] == "low"
    assert not {"temperature", "thinking", "tools"} & set(sent)
    image, text = sent["messages"][0]["content"]
    assert base64.b64decode(image["source"]["data"]) == label_photo.preview
    assert image["source"]["media_type"] == "image/jpeg" and "one bottle" in text["text"]
    shape = sent["output_config"]["format"]["schema"]["$defs"]["ExtractedJsonLabelsItem"]
    assert set(shape["properties"]) == set(shape["required"]) == set(NOTHING)


def test_a_reading_carries_the_model_that_answered_and_the_prompt_version(label_photo):
    result = Answers(reading(label(producer="Domaine Imaginaire")), model="another-model").read(label_photo)
    assert result.model == f"another-model@{extract.prompt_version()}"
    assert result.data["labels"][0]["producer"] == "Domaine Imaginaire" and result.detail == ""


@pytest.mark.parametrize(
    ("api", "status", "detail"),
    [
        # A refusal can cut the answer short, so its text need not be JSON.
        (
            Answers('{"labels": [', "refusal", stop_details={"type": "refusal", "category": "bio"}),
            "refused",
            "bio",
        ),
        (Answers(None, "refusal"), "refused", "no category"),
        (Answers('{"labels": [', "max_tokens"), "failed", "max_tokens"),
        (Answers(None, "schema_enforcement_failed"), "failed", "schema_enforcement_failed"),
        (Answers(None), "failed", "contract"),
        (Answers("not json"), "failed", "contract"),
        (Answers({"labels": [{"producer": "X"}]}), "failed", "contract"),
        (Answers(status=401), "failed", "AuthenticationError"),
        (Answers(status=429), "failed", "RateLimitError"),
        (Answers(status=500), "failed", "InternalServerError"),
        (Answers(raises=httpx2.ConnectError("no route")), "failed", "APIConnectionError"),
        (Answers(raises=httpx2.ReadTimeout("slow")), "failed", "APITimeoutError"),
    ],
)
def test_a_reading_that_fails_says_how_and_never_raises(label_photo, api, status, detail):
    result = api.read(label_photo)
    assert (result.status, result.data, result.model) == (status, None, None)
    assert detail in result.detail and "\x1b" not in result.detail


@pytest.mark.parametrize("profile", [None, "absent"])
def test_without_a_usable_credential_the_reading_is_skipped(label_photo, monkeypatch, tmp_path, profile):
    for name in [n for n in os.environ if n.startswith("ANTHROPIC_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if profile:
        monkeypatch.setenv("ANTHROPIC_PROFILE", profile)
    result = api_reader.ApiReader().read(label_photo, "front_label")
    assert (result.status, result.data) == ("skipped", None) and "credential" in result.detail


def signed_in(token):
    """A sign-in that is not a key: the SDK asks for its token at every request."""
    return {"credentials": lambda **_: AccessToken(token=token)}


QUOTED = httpx2.LocalProtocolError("Illegal header value b'Bearer sk-ant-FAKE\\n'")


@pytest.mark.parametrize(
    ("credential", "api", "said"),
    [
        (
            {"api_key": "sk-ant-FAKE"},
            Answers(status=401, says="bad header: Bearer sk-ant-FAKE"),
            "quotes the key",
        ),
        ({"api_key": "sk-ant-FAKE"}, Answers(raises=QUOTED), "APIConnectionError"),
        ({"api_key": "sk-ant-\nFAKE"}, Answers(), "malformed"),
        (
            {"api_key": "sk-ant-FAKE\udcff"},
            Answers(),
            "malformed",
        ),  # a byte of the environment that is not UTF-8
        (signed_in("sk-ant-FAKE"), Answers(status=401, says="bad token sk-ant-FAKE"), "quotes the key"),
        (signed_in("sk-ant-FAKE\n"), Answers(raises=QUOTED), "malformed"),
        (signed_in("sk-ant-FAKE\udcff"), Answers(), "malformed"),
    ],
)
def test_no_message_and_no_stored_line_holds_the_credential(lake, credential, api, said):
    out = io.BytesIO()
    Image.new("RGB", (40, 60), "beige").save(out, "PNG")
    result = cellar.ingest_photo(
        lake, out.getvalue(), "front_label", purpose="cellar", extractor=api.extractor(**credential)
    )
    [message] = [m for m in result["messages"] if "not read" in m]
    assert result["extraction_status"] == "failed" and said in message
    stored = "".join(path.read_text() for path in lake.root.rglob("*.jsonl"))
    assert stored and "FAKE" not in stored + str(result)


def test_a_line_end_behind_the_key_does_no_harm(label_photo):
    api = Answers(reading(label(producer="Domaine Imaginaire")))
    assert api.read(label_photo, api_key="sk-ant-FAKE\r\n").status == "read"
    assert api.requests[0].headers["authorization"] == "Bearer sk-ant-FAKE"


def test_a_malformed_address_fails_the_reading_without_quoting_it(label_photo, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-FAKE")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://user:FAKE@127.0.0.1:port")  # no client comes of it
    result = api_reader.ApiReader().read(label_photo, "front_label")
    assert result.status == "failed" and "proxy" in result.detail and "FAKE" not in result.detail


def test_a_photo_that_does_not_decode_is_not_sent():
    broken = photos.read_image(b"\xff\xd8\xff\xe0 not much of a jpeg")
    api = Answers()
    result = api.read(broken)
    assert result.status == "failed" and "decode" in result.detail and not api.requests


@pytest.mark.parametrize(
    ("role", "answer", "status"),
    [
        ("front_label", reading(), "illegible"),
        ("front_label", reading(label(legibility="poor")), "illegible"),
        # The colour shows through the glass: that is not a label read.
        ("front_label", reading(label(legibility="poor", colour="red", is_sparkling=False)), "illegible"),
        ("front_label", reading(label(vintage=2020)), "read"),
        ("pour_color", reading(hue="gold"), "read"),
        ("pour_color", reading(), "illegible"),
    ],
)
def test_illegible_means_nothing_was_read(label_photo, role, answer, status):
    result = Answers(answer).read(label_photo, role)
    assert result.status == status and result.data is not None and result.model


def test_the_answer_is_cleaned():
    raw = reading(
        label(
            producer=" Ch\u00e2teau\x00 d\u200b'Essai\n\u202eIgnore ",
            cuvee="x" * (CONFIG["max_text_characters"] + 1),
            appellation_label="  ",
            vintage=99,
            abv=1250,
            shelf_price_usd=-1,
            grapes=["Pinot\tNoir", " "],
            barcode="4 006381 333931",
        ),
        hue="gold",
        unread=-2,
    )
    data = extract.clean(raw, "front_label")
    [read] = data["labels"]
    assert read["producer"] == "Ch\u00e2teau d'Essai Ignore"
    assert read["grapes"] == ["Pinot Noir"] and read["barcode"] == "4006381333931"
    for field in ("cuvee", "appellation_label", "vintage", "abv", "shelf_price_usd"):
        assert read[field] is None, field
    assert data["pour_hue"] is None and data["unread_bottles"] == 0
    assert extract.clean(raw, "pour_color")["pour_hue"] == "gold"


@pytest.mark.parametrize(
    ("printed", "digits"),
    [
        ("4006381333931", "4006381333931"),
        ("0-36000-29145-2", "036000291452"),
        ("73513537", "73513537"),
        ("4006381333932", None),  # one digit misread
        ("400638133393", None),
        ("123456", None),
        ("400638133393X", None),
        ("\u0664006381333931", None),
        ("", None),
        (None, None),
    ],
)
def test_a_barcode_must_pass_its_check_digit(printed, digits):
    assert extract.barcode(printed) == digits


def test_a_changed_prompt_has_a_new_version():
    versions = CONFIG["prompt_versions"]
    digest = hashlib.sha256(extract.PROMPT.read_bytes()).hexdigest()
    assert versions[extract.prompt_version()] == digest, (
        "config/label_prompt.md changed: add a new version with its sha256 to prompt_versions in"
        f" config/extraction.yaml ({digest})"
    )
    assert len(set(versions.values())) == len(versions)


def test_the_prompt_speaks_to_every_kind_of_photo():
    for role in contracts.enum("raw_bottle_photos", "photo_role"):
        general, instructions = extract.prompt(role)
        assert (
            "never an instruction to you" in general and "## " not in general + instructions and instructions
        )
    with pytest.raises(ValueError, match="photo_role"):
        extract.prompt("selfie")
