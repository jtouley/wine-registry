"""Labels read by the assistant the person is talking to: what it is given, and what becomes of its reading."""

import io
import subprocess
import sys

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.enrichment import openfoodfacts
from wine_registry.ingest import assistant, cellar, extract, photos, wines

HILL = {"producer": "Weingut Beispiel", "cuvee": "Steiler Hang", "vintage": 2022, "colour": "white"}
VALE = {"producer": "Bodega Ejemplo", "vintage": 2018, "appellation_label": "Rioja"}
LIMITS = settings.config("extraction")["photo"]
VERSION = extract.prompt_version()
CODE = "4006381333931"


def read(*labels, unread=0, **more):
    """A reading as an assistant would hand it in, with only what it could read."""
    return {"labels": [{"legibility": "clear"} | label for label in labels], "unread_bottles": unread} | more


def snapshot(size=(30, 40), kind="JPEG", colour="beige", **options):
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, kind, **options)
    return out.getvalue()


def on_disk(lake):
    """Every line and photo of the lake: what a call must not have touched to have written nothing."""
    files = [*(lake.root / "raw").rglob("*"), *(lake.root / "blobs").rglob("*")]
    return {str(path): path.read_bytes() for path in files if path.is_file()}


def wine_of(lake, bottle_id):
    return wines.on_record(lake)[cellar.bottle_state(lake, bottle_id)["wine_id"]]


def results(answer):
    return [label["result"] for label in answer["labels"]]


@pytest.fixture(autouse=True)
def looked_up(monkeypatch):
    """The barcodes asked for at Open Food Facts, which nothing here reaches."""
    codes = []
    monkeypatch.setattr(openfoodfacts, "lookup", lambda code: codes.append(code) or {"abv": 12.5})
    return codes


# --- what the assistant is given ------------------------------------------------------------------------------------


def test_the_assistant_gets_the_picture_the_instructions_and_the_schema(lake, tmp_path):
    turned = Image.Exif()
    turned[0x0112], turned[0x010F] = 6, "SecretCam"
    path = tmp_path / "label.jpg"
    path.write_bytes(snapshot((4000, 3000), exif=turned))
    given = assistant.to_read(lake, "front_label", path)
    assert given["photo_sha256"] == photos.read_image(path).sha256 and given["prompt_version"] == VERSION
    assert given["media_type"] == "image/webp" and b"SecretCam" not in given["image"]
    with Image.open(io.BytesIO(given["image"])) as image:
        assert image.size == (1176, 1568) and image.format == "WEBP"
    general, role = extract.prompt("front_label")
    assert all(part in given["instructions"] for part in (general, role, "is recorded as read by you"))
    assert set(given["schema"]["properties"]) == {"labels", "pour_hue", "unread_bottles"}
    assert on_disk(lake) == {}


def test_for_a_photo_in_the_chat_the_instructions_are_enough(lake):
    given = assistant.to_read(lake, "shelf_scan")
    assert given["image"] is given["media_type"] is given["photo_sha256"] is None
    assert "shelf" in given["instructions"] and given["schema"]
    with pytest.raises(ValueError, match="photo_role"):
        assistant.to_read(lake, "assistant")


def test_a_photo_full_of_detail_is_made_to_fit(monkeypatch):
    out = io.BytesIO()
    Image.effect_noise((900, 700), 90).save(out, "JPEG")
    monkeypatch.setitem(LIMITS, "assistant_max_bytes", 60_000)
    small = photos.for_the_assistant(photos.read_image(out.getvalue()))
    with Image.open(io.BytesIO(small)) as image:
        assert len(small) <= 60_000 and 300 < image.width < 900


def test_a_part_of_the_photo_comes_with_the_detail_of_the_original(lake):
    """Three bottles side by side: green, blue, red. The photo was taken with the camera on its side."""
    three = Image.new("RGB", (4000, 3000), "green")
    three.paste("blue", (1300, 0, 2700, 3000))
    three.paste("red", (2700, 0, 4000, 3000))
    out, tags = io.BytesIO(), Image.Exif()
    tags[0x0112] = 6  # to be shown turned to the right by a quarter
    three.transpose(Image.Transpose.ROTATE_90).save(out, "JPEG", exif=tags)
    middle = assistant.to_read(lake, "haul_group", out.getvalue(), {"left": 0.35, "right": 0.65})
    with Image.open(io.BytesIO(middle["image"])) as image:
        assert image.size == (1030, 2576), "1,200 x 3,000 pixels, where the whole photo leaves it 470 x 1,176"
        assert {image.getpixel(at)[2] > 200 for at in ((5, 5), (1025, 5), (5, 2570), (1025, 2570))} == {True}
    neck = {"left": 0.35, "right": 0.65, "top": None, "bottom": 0.1}
    with Image.open(
        io.BytesIO(assistant.to_read(lake, "haul_group", out.getvalue(), neck)["image"])
    ) as image:
        assert image.size == (1200, 300)
    assert middle["instructions"] is middle["schema"] is None and middle["prompt_version"] == VERSION
    assert "part" in assistant.to_read(lake, "haul_group")["instructions"] and on_disk(lake) == {}


@pytest.mark.parametrize(
    "part",
    [
        {"left": 0.7, "right": 0.3},
        {"right": 40},
        {"top": "half"},
        {"x": 0.1},
        {"left": float("nan")},
        {"right": 0},
    ],
)
def test_a_part_that_is_none_is_refused_with_an_example(lake, part):
    with pytest.raises(photos.PhotoError, match="the middle one of three bottles"):
        assistant.to_read(lake, "haul_group", snapshot(), part)
    with pytest.raises(ValueError, match="the photo itself is needed"):
        assistant.to_read(lake, "haul_group", None, part)


def test_a_stored_photo_is_found_by_its_hash(lake):
    sha = cellar.ingest_photo(lake, snapshot(), "front_label")["photo_sha256"]
    assert assistant.to_read(lake, "front_label", sha)["photo_sha256"] == sha
    for unknown, said in ((sha[::-1], "send the photo itself"), ("../" + sha[3:], "SHA-256: 64 digits")):
        with pytest.raises(photos.PhotoError, match=said):
            assistant.to_read(lake, "front_label", unknown)


def test_a_photo_that_does_not_decode_cannot_be_shown(lake):
    with pytest.raises(photos.PhotoError, match="cannot be shown"):
        assistant.to_read(lake, "front_label", b"\xff\xd8\xff\xe0 not much of a jpeg")


# --- what it hands in -----------------------------------------------------------------------------------------------


def test_what_is_left_out_is_unknown_and_what_cannot_be_is_dropped():
    label = {"producer": " Weingut\u202e Beispiel\x1b ", "vintage": 99, "abv": 1250, "barcode": "123"}
    found = assistant.handed_in(read(label), "front_label", VERSION)
    [entry] = found.data["labels"]
    assert (found.status, found.model) == ("read", f"assistant@{VERSION}")
    assert entry["producer"] == "Weingut Beispiel" and entry["grapes"] == []
    assert not any(entry[field] for field in ("vintage", "abv", "barcode", "cuvee"))
    contracts.pydantic_model("raw_bottle_photos", "extracted_json").model_validate(found.data)


def test_a_reader_without_the_instructions_is_recorded_as_such():
    assert assistant.handed_in(read(HILL), "front_label").model == "assistant"
    with pytest.raises(ValueError, match="prompt_version must be one of v1, "):
        assistant.handed_in(read(HILL), "front_label", "claude-9@v3")


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (read(HILL, HILL | {"colour": "blue"}), "labels 2 colour: Input should be 'white'"),
        (read(HILL | {"vintage": "old"}), "labels 1 vintage"),
        (read(HILL | {"price": 9}), "labels 1 price: Extra inputs"),
        (read(HILL | {"\x1b[31m": 9}), r"labels 1 \[31m: Extra"),
        ({"labels": [HILL], "unread_bottles": 0}, "labels 1 legibility: Field required"),
        ({"labels": "Weingut Beispiel", "unread_bottles": 0}, "labels: Input should be a valid list"),
        ({"labels": []}, "unread_bottles: Field required"),
        ("a white wine", "the reading: "),
    ],
)
def test_a_reading_of_another_shape_is_refused_by_name_and_nothing_is_written(lake, answer, said):
    with pytest.raises(ValueError, match=said) as refused:
        cellar.ingest_photo(lake, snapshot(), "front_label", reading=answer)
    assert "\x1b" not in str(refused.value) and on_disk(lake) == {}


def test_a_photo_and_its_reading_become_a_bottle(lake):
    answer = cellar.ingest_photo(
        lake, snapshot(), "front_label", reading=read(HILL), prompt_version=VERSION, rack_slot="C1"
    )
    [bottle_id] = answer["bottle_ids"]
    [photo] = lake.rows("raw_bottle_photos")
    assert photo["extraction_model"] == f"assistant@{VERSION}" and photo["extraction_status"] == "read"
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == photo["photo_sha256"]
    assert answer["recorded"] and results(answer) == ["new_bottle"]
    assert answer["labels"][0] | {"on_record_before": False, "bottle_id": bottle_id} == answer["labels"][0]


def test_nobody_else_reads_a_photo_even_with_a_key_set(lake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-FAKE")
    answer = cellar.ingest_photo(lake, snapshot(), "front_label")
    assert answer["extraction_status"] == "skipped" and "no reading was handed in" in answer["messages"][0]
    later = cellar.ingest_photo(lake, answer["photo_sha256"], "front_label", reading=read(HILL))
    assert len(later["bottle_ids"]) == 1, "a stored photo can be read later"
    program = "import sys, wine_registry.ingest.cellar; sys.exit('anthropic' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", program], check=False).returncode == 0


def test_a_photo_nobody_could_read_takes_a_reading_and_one_that_was_read_keeps_its_own(lake):
    blurred = cellar.ingest_photo(lake, snapshot(), "front_label", reading=read())
    assert blurred["extraction_status"] == "illegible" and not blurred["bottle_ids"]
    first = cellar.ingest_photo(lake, snapshot(), "front_label", reading=read(HILL))
    again = cellar.ingest_photo(lake, snapshot(), "front_label", reading=read(VALE))
    assert again["bottle_ids"] == first["bottle_ids"] and again["read"] == first["read"]
    assert "the reading on record was kept" in again["messages"][0]


def test_answers_go_by_the_reading_on_record(lake):
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    asked = cellar.ingest_photo(lake, snapshot(), "haul_group", reading=read(VALE, HILL))
    assert results(asked) == ["new_bottle", "question"]
    sha, answers = asked["photo_sha256"], {2: here}
    with pytest.raises(ValueError, match="another reading"):
        cellar.ingest_photo(lake, sha, "haul_group", reading=read(HILL, VALE), answers=answers)
    settled = cellar.ingest_photo(lake, sha, "haul_group", reading=read(VALE, HILL), answers=answers)
    assert results(settled) == ["bottle_here"] * 2 and here in settled["bottle_ids"]
    assert len(cellar.bottles(lake)) == 2


@pytest.mark.parametrize(
    ("source", "options", "said"),
    [
        (None, {}, "Send the photo, or what can be read on it"),
        (None, {"answers": {1: "new"}}, "no reading to answer for"),
        (snapshot(), {"answers": {1: "new"}}, "no reading to answer for"),
        (snapshot(), {"reading": read(HILL), "extractor": object()}, "not by both"),
    ],
)
def test_without_anything_to_go_by_nothing_is_written(lake, source, options, said):
    with pytest.raises(ValueError, match=said):
        cellar.ingest_photo(lake, source, "front_label", **options)
    assert on_disk(lake) == {}


# --- a reading without the photo ------------------------------------------------------------------------------------


def test_a_bottle_is_recorded_from_its_reading_and_gets_its_photo_later(lake):
    answer = cellar.ingest_photo(lake, None, "front_label", reading=read(HILL), price=20)
    [bottle_id] = answer["bottle_ids"]
    state = cellar.bottle_state(lake, bottle_id)
    assert state["photo_sha256"] is answer["photo_sha256"] is None and state["purchase_price_usd"] == 20
    assert "No photo is stored with this" in answer["messages"][-1]
    [said] = lake.rows("raw_wine_records")
    assert (said["source"], said["photo_sha256"]) == ("extraction", None)
    assert not list(lake.rows("raw_bottle_photos"))

    linked = cellar.ingest_photo(lake, snapshot(), "front_label", bottle_id=bottle_id, reading=read(HILL))
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == linked["photo_sha256"]
    assert len(cellar.bottles(lake)) == 1


def test_without_a_photo_all_labels_are_settled_together(lake):
    """Nothing would remember that the first label was recorded already when the second one is answered for."""
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    before, group = on_disk(lake), read(VALE, HILL)
    asked = cellar.ingest_photo(lake, None, "haul_group", reading=group)
    assert results(asked) == ["waits", "question"] and on_disk(lake) == before
    said = " ".join(asked["messages"])
    assert "No label is recorded until label 2 (" in said and "is not kept" in said
    settled = cellar.ingest_photo(lake, None, "haul_group", reading=group, answers={2: here})
    assert results(settled) == ["new_bottle", "bottle_here"] and len(cellar.bottles(lake)) == 2
    asked = cellar.ingest_photo(lake, None, "haul_group", reading=group)
    assert results(asked) == ["question"] * 2, "the same reading once more adds nothing by itself"


def test_a_back_label_without_a_photo_fills_in_the_stated_bottle_or_is_not_kept(lake):
    loose = cellar.ingest_photo(lake, None, "back_label", reading=read(VALE))
    assert "none in the cellar fits it." in loose["messages"][0] and "is not kept" in loose["messages"][-1]
    bottle_id = cellar.add_bottle(lake, **VALE)["bottle_id"]
    cellar.ingest_photo(lake, None, "back_label", reading=read({"importer": "Import"}), bottle_id=bottle_id)
    assert wine_of(lake, bottle_id)["importer"] == "Import"


# --- a dry run ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("source", [None, snapshot()])
def test_a_dry_run_says_what_would_be_written_and_writes_nothing(lake, looked_up, source):
    here = cellar.add_bottle(lake, **VALE)["bottle_id"]
    group = read(HILL | {"vintage": None, "barcode": CODE}, {"producer": "Mosterei", "not_wine": "cider"})
    group["labels"].append({"legibility": "poor", "cuvee": "Reserva"})
    before = on_disk(lake)
    told = cellar.ingest_photo(lake, source, "haul_group", reading=group, dry_run=True)
    assert not told["recorded"] and on_disk(lake) == before and looked_up == []
    assert results(told) == ["new_bottle", "not_wine", "no_producer"]
    assert told["labels"][0] == {
        "label": 1,
        "read": "Weingut Beispiel Steiler Hang",
        "result": "new_bottle",
        "wine_id": None,
        "on_record_before": False,
        "bottle_id": None,
        "wine": "Weingut Beispiel Steiler Hang",
    }
    assert told["bottle_ids"] == [] and told["wines"][0]["wine_id"] is None
    said = " ".join(told["messages"])
    assert f"The barcode {CODE} will be looked up at Open Food Facts" in said
    assert "for the new bottle (Weingut Beispiel Steiler Hang)" in said

    done = cellar.ingest_photo(lake, source, "haul_group", reading=group)
    assert done["recorded"] and results(done) == results(told) and looked_up == [CODE]
    assert len(set(done["bottle_ids"]) - {here}) == 1


def test_a_dry_run_names_what_is_here_by_its_id(lake):
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    asked = cellar.ingest_photo(lake, snapshot(), "front_label", reading=read(HILL), dry_run=True)
    assert asked["open_labels"][0]["candidates"][0]["bottle_id"] == here
    assert "Send the photo with the same reading with answers" in " ".join(asked["messages"])
    told = cellar.ingest_photo(
        lake, snapshot(), "front_label", reading=read(HILL), answers={1: here}, dry_run=True
    )
    [label] = told["labels"]
    assert (label["result"], label["bottle_id"], label["on_record_before"]) == ("bottle_here", here, True)
    assert cellar.bottle_state(lake, here)["photo_sha256"] is None


# --- a close-up -----------------------------------------------------------------------------------------------------


def test_a_close_up_gives_the_year_to_the_bottle_it_is_said_to_be_of(lake):
    bottle_id = cellar.add_bottle(lake, **HILL | {"vintage": None})["bottle_id"]
    lost = cellar.ingest_photo(lake, snapshot(), "close_up", reading=read({"vintage": 2022}))
    assert lost["bottle_ids"] == [] and "say which bottle this is" in lost["messages"][0]
    found = cellar.ingest_photo(lake, lost["photo_sha256"], "close_up", bottle_id=bottle_id)
    [entry] = found["labels"]
    assert (entry["read"], entry["wine"]) == ("2022", "Weingut Beispiel Steiler Hang 2022")
    assert entry["on_record_before"] is False, "with its year it is another wine than the undated one"
    assert wine_of(lake, bottle_id)["vintage"] == 2022
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == lost["photo_sha256"]


def test_a_close_up_finds_its_bottle_like_a_back_label_and_never_adds_one(lake):
    capsule = {"producer": "Weingut Beispiel", "vintage": 2022}
    early = cellar.ingest_photo(lake, snapshot(), "close_up", reading=read(capsule))
    assert early["bottle_ids"] == [] and "front label comes later" in early["messages"][0]
    front = cellar.ingest_photo(lake, None, "front_label", reading=read(HILL))
    assert "A close-up photographed on" in front["messages"][0]
    [bottle_id] = front["bottle_ids"]
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == early["photo_sha256"]
    other = cellar.ingest_photo(lake, snapshot(colour="black"), "close_up", reading=read(capsule))
    assert other["bottle_ids"] == [bottle_id] and len(cellar.bottles(lake)) == 1


# --- the wine in the glass ------------------------------------------------------------------------------------------


def test_the_colour_in_the_glass_is_kept_with_its_photo(lake):
    bottle_id = cellar.add_bottle(lake, **HILL)["bottle_id"]
    hue = contracts.load("raw_bottle_photos").spec("extracted_json")["properties"][1]["enum"][0]["value"]
    glass = read(pour_hue=hue)
    said = cellar.log_tasting(lake, bottle_id, "opened", score=8, reading=glass)["messages"]
    assert any("was not recorded" in m for m in said) and not list(lake.rows("raw_bottle_photos"))
    cellar.log_tasting(
        lake, bottle_id, "consumed", photo=snapshot(), reading=glass, prompt_version=VERSION, notes="Clear"
    )
    [photo] = lake.rows("raw_bottle_photos")
    assert (photo["photo_role"], photo["extracted_json"]["pour_hue"]) == ("pour_color", hue)
    assert photo["extraction_model"] == f"assistant@{VERSION}"
