"""Labels read by the assistant the person is talking to: what it is given, and what becomes of its reading."""

import io
import json
import shutil
import socket
import subprocess
import sys
from datetime import date
from uuid import uuid4

import anthropic
import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.enrichment import openfoodfacts
from wine_registry.ingest import assistant, cellar, extract, photos, undo, wines
from wine_registry.ingest.change import changing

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


def ingest(lake, source, role, **said):
    """A photo of bottles to keep, unless the test says otherwise."""
    return cellar.ingest_photo(lake, source, role, **{"purpose": "cellar"} | said)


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
    whole = {"left": 0, "top": 0, "right": 1, "bottom": 1}
    assert given["shown"] == whole | {"original_pixels": [3000, 4000], "image_pixels": [1176, 1568]}
    general, role = extract.prompt("front_label")
    assert all(part in given["instructions"] for part in (general, role, "is recorded as read by you"))
    assert set(given["schema"]["properties"]) == {"labels", "pour_hue", "unread_bottles"}
    assert on_disk(lake) == {}


def test_for_a_photo_in_the_chat_the_instructions_are_enough(lake):
    given = assistant.to_read(lake, "shelf_scan")
    assert given["image"] is given["media_type"] is given["shown"] is given["photo_sha256"] is None
    assert "shelf" in given["instructions"] and given["schema"]
    with pytest.raises(ValueError, match="photo_role"):
        assistant.to_read(lake, "assistant")


def test_a_photo_full_of_detail_is_made_to_fit(monkeypatch):
    out = io.BytesIO()
    Image.effect_noise((900, 700), 90).save(out, "JPEG")
    monkeypatch.setitem(LIMITS, "assistant_max_bytes", 60_000)
    small = photos.for_the_assistant(photos.read_image(out.getvalue()))
    with Image.open(io.BytesIO(small.image)) as image:
        assert len(small.image) <= 60_000 and 300 < image.width < 900
        assert small.image_pixels == image.size and small.original_pixels == (900, 700)


@pytest.mark.parametrize("role", ["front_label", "haul_group"])
def test_the_picture_and_what_goes_with_it_fit_one_tool_result(lake, role):
    """claude.ai takes about 150,000 characters; a picture travels as four of them for three bytes."""
    given = assistant.to_read(lake, role)
    beside = len(given["instructions"]) + len(json.dumps(given["schema"], indent=2))
    assert LIMITS["assistant_max_bytes"] * 4 / 3 + beside < 145_000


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
    neck = {"left": 0.35, "right": 0.65, "top": None, "bottom": 0.2}
    assert assistant.to_read(lake, "haul_group", out.getvalue(), neck)["shown"] == {
        "left": 0.35,
        "top": 0,
        "right": 0.65,
        "bottom": 0.2,
        "original_pixels": [1200, 600],
        "image_pixels": [1200, 600],
    }
    assert middle["instructions"] is middle["schema"] is None and middle["prompt_version"] == VERSION
    assert "part" in assistant.to_read(lake, "haul_group")["instructions"] and on_disk(lake) == {}


@pytest.mark.parametrize(
    ("part", "shown", "original"),
    [
        ({"left": 0.5, "top": 0.5, "right": 0.51, "bottom": 0.51}, (0.345, 0.398, 0.665, 0.611), [320, 320]),
        ({"right": 0.01, "top": 0.99}, (0, 0.787, 0.32, 1), [320, 320]),
        ({"left": 0.99, "bottom": 0.4}, (0.68, 0, 1, 0.4), [320, 600]),
    ],
)
def test_a_very_small_part_is_widened_and_enlarged_and_the_answer_says_so(lake, part, shown, original):
    given = assistant.to_read(lake, "haul_group", snapshot((1000, 1500)), part)["shown"]
    assert tuple(given[edge] for edge in ("left", "top", "right", "bottom")) == shown
    assert given["original_pixels"] == original and max(given["image_pixels"]) == 1000


def test_a_photo_smaller_than_a_part_should_be_is_shown_as_a_whole(lake):
    given = assistant.to_read(lake, "close_up", snapshot((30, 40)), {"left": 0.4, "right": 0.5})["shown"]
    assert given["original_pixels"] == [30, 40] and given["image_pixels"] == [750, 1000]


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
    sha = ingest(lake, snapshot(), "front_label")["photo_sha256"]
    assert assistant.to_read(lake, "front_label", sha)["photo_sha256"] == sha
    for unknown, said in ((sha[::-1], "send the photo itself"), ("../" + sha[3:], "SHA-256: 64 digits")):
        with pytest.raises(photos.PhotoError, match=said):
            assistant.to_read(lake, "front_label", unknown)


def test_a_stored_file_that_is_not_what_its_name_says_is_not_shown(lake):
    sha = photos.read_image(snapshot()).sha256
    folder = lake.root / "blobs" / "images" / sha[:2]
    folder.mkdir(parents=True)
    (folder / f"{sha}.jpg.1a2b3c4d.partial").write_bytes(snapshot())
    with pytest.raises(photos.PhotoError, match="No photo with the SHA-256"):
        assistant.to_read(lake, "front_label", sha)
    (folder / f"{sha}.jpg").write_bytes(snapshot(colour="black"))
    with pytest.raises(photos.PhotoError, match="is damaged"):
        assistant.to_read(lake, "front_label", sha)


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
    with pytest.raises(ValueError, match="prompt_version must be one of v3, "):
        assistant.handed_in(read(HILL), "front_label", "claude-9@v3")
    with pytest.raises(ValueError, match="must be one of"):
        assistant.handed_in(read(HILL), "front_label", "v1")  # no assistant was ever given that one


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (read(HILL, HILL | {"colour": "blue"}), "labels 2 colour: Input should be 'white'"),
        (read(HILL | {"vintage": "old"}), "labels 1 vintage"),
        (read(HILL | {"price": 9}), "labels 1 price: Extra inputs"),
        (read(HILL | {"abv": True}), "labels 1 abv: .*a number, not true"),
        (read(*[{"a": 1, "b": 2}] * 200), r"labels 5 b: Extra inputs are not permitted; and 390 more\."),
        (read(HILL | {"\x1b[31m": 9}), r"labels 1 \[31m: Extra"),
        ({"labels": [HILL], "unread_bottles": 0}, "labels 1 legibility: Field required"),
        ({"labels": "Weingut Beispiel", "unread_bottles": 0}, "labels: Input should be a valid list"),
        ({"labels": []}, "unread_bottles: Field required"),
        ("a white wine", "the reading: "),
    ],
)
def test_a_reading_of_another_shape_is_refused_by_name_and_nothing_is_written(lake, answer, said):
    with pytest.raises(ValueError, match=said) as refused:
        ingest(lake, snapshot(), "front_label", reading=answer)
    assert "\x1b" not in str(refused.value) and on_disk(lake) == {}


def test_a_photo_and_its_reading_become_a_bottle(lake):
    answer = ingest(
        lake, snapshot(), "front_label", reading=read(HILL), prompt_version=VERSION, rack_slot="C1"
    )
    [bottle_id] = answer["bottle_ids"]
    [photo] = lake.rows("raw_bottle_photos")
    assert photo["extraction_model"] == f"assistant@{VERSION}" and photo["extraction_status"] == "read"
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == photo["photo_sha256"]
    assert answer["recorded"] and results(answer) == ["new_bottle"]
    assert answer["labels"][0] | {"on_record_before": False, "bottle_id": bottle_id} == answer["labels"][0]


def test_nobody_else_reads_a_photo_even_with_a_key_set(lake, monkeypatch):
    """Neither a client nor a connection is made, also when an error of either would go unnoticed."""
    asked = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-FAKE")
    monkeypatch.setattr(anthropic, "Anthropic", lambda *args, **options: asked.append("a client"))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **options: asked.append("a connection"))
    answer = ingest(lake, snapshot(), "front_label")
    assert answer["extraction_status"] == "skipped" and "no reading was handed in" in answer["messages"][0]
    assert ingest(lake, snapshot(colour="black"), "front_label", dry_run=True)["read"] is None
    later = ingest(lake, answer["photo_sha256"], "front_label", reading=read(HILL))
    [bottle_id] = later["bottle_ids"]
    assert bottle_id, "a stored photo can be read later"
    with pytest.raises(ValueError, match="no reading to answer for"):
        ingest(lake, snapshot(colour="black"), "haul_group", answers={1: "new"})
    cellar.log_tasting(lake, bottle_id, "opened", photo=snapshot(colour="black"))
    assert asked == []
    program = "import sys, wine_registry.ingest.cellar; sys.exit('anthropic' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", program], check=False).returncode == 0


def test_a_photo_nobody_could_read_takes_a_reading_and_one_that_was_read_keeps_its_own(lake):
    blurred = ingest(lake, snapshot(), "front_label", reading=read({"colour": "red"}))
    assert blurred["extraction_status"] == "illegible" and not blurred["bottle_ids"]
    little = read({"country_label": "Germany"})
    assert ingest(lake, snapshot(), "front_label", reading=little)["extraction_status"] == "read"
    first = ingest(lake, snapshot(), "front_label", reading=read(HILL))
    assert len(first["bottle_ids"]) == 1
    again = ingest(lake, snapshot(), "front_label", reading=read(VALE))
    assert again["bottle_ids"] == first["bottle_ids"] and again["read"] == first["read"]
    assert "the reading on record was kept" in again["messages"][0] and not again["recorded"]


@pytest.mark.parametrize(
    ("role", "other", "said"),
    [
        ("haul_group", read(), "less could be read this time (nothing could be read)"),
        ("front_label", read({"country_label": "Germany"}), "less could be read this time (fewer wines)"),
        ("back_label", read({"importer": "Import"}), "hand it in with replace_reading"),
        ("front_label", read(HILL, VALE), "hand it in with replace_reading"),
        ("pour_color", read(HILL, pour_hue="gold"), "The colour in the glass was not recorded"),
    ],
)
def test_a_reading_that_names_a_wine_does_not_make_way_by_itself(lake, role, other, said):
    first = ingest(lake, snapshot(), "front_label", reading=read(HILL))
    before = on_disk(lake)
    again = ingest(lake, snapshot(), role, reading=other)
    assert (again["read"], again["photo_role"]) == (first["read"], "front_label")
    assert said in " ".join(again["messages"]) and on_disk(lake) == before and not again["recorded"]


def test_a_shelf_whose_reading_stays_is_still_a_shelf(lake):
    ingest(lake, snapshot(), "shelf_scan", reading=read(HILL, VALE))
    answer = ingest(lake, snapshot(), "haul_group", reading=read(HILL))
    assert answer["photo_role"] == "shelf_scan" and cellar.bottles(lake) == {}
    assert "A shelf_scan adds no bottle" in " ".join(answer["messages"])


@pytest.mark.parametrize("first", [{"country_label": "Germany"}, HILL | {"not_wine": "vermouth"}])
def test_a_reading_that_names_no_wine_makes_way_for_one_that_does(lake, first):
    assert ingest(lake, snapshot(), "front_label", reading=read(first))["bottle_ids"] == []
    done = ingest(lake, snapshot(), "front_label", reading=read(HILL), answers={1: "new"})
    assert results(done) == ["new_bottle"] and done["read"]["labels"][0]["not_wine"] is None


TYPED = [{"producer": "Domaine Vole", "appellation_label": "Chablis"}, {"producer": "Château Songe"}]


def test_a_list_that_the_person_typed_needs_nothing_that_only_a_photo_has():
    labels, unread = assistant.shelf_handed_in([{"labels": TYPED}])
    assert [v["producer"] for v in labels] == ["Domaine Vole", "Château Songe"] and unread == 0
    assert {v["legibility"] for v in labels} == {"clear"}
    with pytest.raises(ValueError, match="legibility"):  # from a photo it is asked for
        assistant.shelf_handed_in([{"labels": TYPED}], VERSION)


def test_several_photos_of_one_shop_are_one_shelf_and_a_bad_reading_is_named():
    labels, unread = assistant.shelf_handed_in([read(HILL, unread=2), read(VALE, unread=1)], VERSION)
    assert len(labels) == 2 and unread == 3
    with pytest.raises(ValueError, match="^Reading 2 of 2: "):
        assistant.shelf_handed_in([read(HILL), {"labels": "none"}])


def test_a_corrected_reading_is_handed_in_on_purpose(lake):
    wrong = ingest(lake, snapshot(), "haul_group", reading=read(HILL | {"producer": "Weinhaus"}))
    [bottle_id] = wrong["bottle_ids"]
    fixed = {"reading": read(HILL, VALE), "replace_reading": True}
    asked = ingest(lake, snapshot(), "haul_group", **fixed)
    assert asked["read"]["labels"][0]["producer"] == HILL["producer"] and results(asked) == ["question"] * 2
    done = ingest(lake, snapshot(), "haul_group", answers={1: bottle_id, 2: "new"})
    assert bottle_id in done["bottle_ids"] and len(cellar.bottles(lake)) == 2
    same = ingest(lake, snapshot(), "haul_group", **fixed)
    assert "says the same" in same["messages"][0] and not same["recorded"]
    with pytest.raises(ValueError, match="replace_reading are about a reading"):
        ingest(lake, snapshot(), "haul_group", replace_reading=True)
    with pytest.raises(ValueError, match="prompt_version and replace_reading are about"):
        ingest(lake, snapshot(), "haul_group", prompt_version="v99")


@pytest.mark.parametrize(("first", "then"), [("shelf_scan", "haul_group"), ("close_up", "front_label")])
def test_a_photo_used_for_something_else_is_read_again_for_that(lake, first, then):
    shelf = ingest(lake, snapshot(), first, reading=read(HILL))
    with pytest.raises(ValueError, match=f"on record as {first}. To use it as {then}, look at it again"):
        ingest(lake, shelf["photo_sha256"], then)
    done = ingest(lake, shelf["photo_sha256"], then, reading=read(HILL))
    assert results(done) == ["new_bottle"] and done["photo_role"] == then
    unread = ingest(lake, snapshot(colour="black"), first)["photo_sha256"]
    assert ingest(lake, unread, then)["photo_role"] == then, "nothing was read for the other"


def test_a_reading_goes_with_the_photo_it_was_made_of(lake, tmp_path):
    path = tmp_path / "label.jpg"
    path.write_bytes(snapshot())
    given = assistant.to_read(lake, "front_label", path)
    of = {"photo_sha256": given["photo_sha256"], "reading": read(HILL), "prompt_version": VERSION}
    path.write_bytes(snapshot(colour="black"))
    with pytest.raises(ValueError, match="The reading is of another photo"):
        ingest(lake, path, "front_label", **of)
    with pytest.raises(photos.PhotoError, match="send the photo itself"):
        ingest(lake, None, "front_label", **of)
    assert on_disk(lake) == {}
    path.write_bytes(snapshot())
    checked = ingest(lake, path, "front_label", **of)
    assert not any("could not be checked" in m for m in checked["messages"]) and checked["recorded"]
    unchecked = ingest(lake, snapshot(colour="black"), "front_label", reading=read(VALE))
    assert "could not be checked, since no photo_sha256" in unchecked["messages"][-1]
    with pytest.raises(ValueError, match="The reading is of another photo"):
        glass = {"reading": read(pour_hue="gold"), "photo_sha256": of["photo_sha256"]}
        cellar.log_tasting(lake, unchecked["bottle_ids"][0], "opened", photo=snapshot((8, 8)), **glass)


def test_what_does_not_open_as_a_picture_was_read_by_nobody(lake):
    damaged = b"\xff\xd8\xff\xe0 not much of a jpeg"
    with pytest.raises(ValueError, match="cannot be what was read: the image does not decode"):
        ingest(lake, damaged, "front_label", reading=read(HILL))
    assert on_disk(lake) == {}
    kept = ingest(lake, damaged, "front_label")
    assert kept["extraction_status"] == "failed" and "does not decode" in kept["messages"][0]


def test_a_number_that_no_table_holds_is_not_stored(lake):
    """The lake is append-only: such a number would stop every later build."""
    shelf = read(HILL | {"shelf_price_usd": float("inf")}, unread=3_000_000_000)
    answer = ingest(lake, snapshot(), "haul_group", reading=shelf)
    assert answer["recorded"] and answer["read"]["unread_bottles"] == 0
    assert answer["read"]["labels"][0]["shelf_price_usd"] is None


def test_every_number_of_a_reading_has_a_limit_on_both_sides():
    def numbers(field):
        inside = [*field.get("properties", []), *([field["items"]] if "items" in field else [])]
        if field["logicalType"] in ("integer", "number"):
            yield field
        for each in inside:
            yield from numbers(each)

    found = list(numbers(contracts.load("raw_bottle_photos").spec("extracted_json")))
    assert len(found) == 5 and all({"minimum", "maximum"} <= f["logicalTypeOptions"].keys() for f in found)


def test_answers_go_by_the_reading_on_record(lake):
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    asked = ingest(lake, snapshot(), "haul_group", reading=read(VALE, HILL))
    assert results(asked) == ["new_bottle", "question"]
    sha, answers = asked["photo_sha256"], {2: here}
    with pytest.raises(ValueError, match="another reading"):
        ingest(lake, sha, "haul_group", reading=read(HILL, VALE), answers=answers)
    settled = ingest(lake, sha, "haul_group", reading=read(VALE, HILL), answers=answers)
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
        ingest(lake, source, "front_label", **options)
    assert on_disk(lake) == {}


# --- a reading without the photo ------------------------------------------------------------------------------------


def test_a_bottle_is_recorded_from_its_reading_and_gets_its_photo_later(lake):
    answer = ingest(lake, None, "front_label", reading=read(HILL), price=20)
    [bottle_id] = answer["bottle_ids"]
    state = cellar.bottle_state(lake, bottle_id)
    assert state["photo_sha256"] is answer["photo_sha256"] is None and state["purchase_price_usd"] == 20
    assert "No photo is stored with this" in answer["messages"][-1]
    [said] = lake.rows("raw_wine_records")
    assert (said["source"], said["photo_sha256"]) == ("extraction", None)
    assert not list(lake.rows("raw_bottle_photos"))

    linked = ingest(lake, snapshot(), "front_label", bottle_id=bottle_id, reading=read(HILL))
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == linked["photo_sha256"]
    assert len(cellar.bottles(lake)) == 1


def test_without_a_photo_all_labels_are_settled_together(lake):
    """Nothing would remember that the first label was recorded already when the second one is answered for."""
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    before, group = on_disk(lake), read(VALE, HILL)
    asked = ingest(lake, None, "haul_group", reading=group)
    assert results(asked) == ["waits", "question"] and on_disk(lake) == before
    said = " ".join(asked["messages"])
    assert "No label is recorded until label 2 (" in said and "is not kept" in said
    settled = ingest(lake, None, "haul_group", reading=group, answers={2: here})
    assert results(settled) == ["new_bottle", "bottle_here"] and len(cellar.bottles(lake)) == 2
    asked = ingest(lake, None, "haul_group", reading=group)
    assert results(asked) == ["question"] * 2, "the same reading once more adds nothing by itself"


def test_the_photo_of_a_group_is_added_later_with_the_answers_that_are_named(lake):
    group = read(VALE, HILL)
    first = ingest(lake, None, "haul_group", reading=group)
    one, two = first["bottle_ids"]
    assert f"with answers: label 1 is {one}, label 2 is {two}." in first["messages"][-1]
    done = ingest(lake, snapshot(), "haul_group", reading=group, answers={1: one, 2: two})
    assert {b["photo_sha256"] for b in cellar.bottles(lake).values()} == {done["photo_sha256"]}
    assert len(cellar.bottles(lake)) == 2


def test_a_call_without_a_photo_that_comes_twice_adds_one_bottle(lake):
    cellar.add_bottle(lake, **HILL)
    call = {"reading": read(HILL), "answers": {1: "new"}}
    [bottle_id] = ingest(lake, None, "front_label", **call)["bottle_ids"]
    before = on_disk(lake)
    again = ingest(lake, None, "front_label", **call)
    assert results(again) == ["question"] and not again["recorded"] and on_disk(lake) == before
    assert again["open_labels"][0]["candidates"][0]["bottle_id"] == bottle_id
    assert "was recorded by the same call before" in again["messages"][0]
    other = ingest(lake, None, "front_label", **call, price=12)
    assert results(other) == ["new_bottle"], "with something else to say it is another bottle"
    cellar.log_tasting(lake, bottle_id, "consumed")
    asked = ingest(lake, None, "front_label", **call)
    assert results(asked) == ["question"] and "which is gone (consumed" in asked["messages"][0]


def test_a_back_label_without_a_photo_fills_in_the_stated_bottle_or_is_not_kept(lake):
    loose = ingest(lake, None, "back_label", reading=read(VALE))
    assert "none in the cellar fits it." in loose["messages"][0] and "is not kept" in loose["messages"][-1]
    bottle_id = cellar.add_bottle(lake, **VALE)["bottle_id"]
    ingest(lake, None, "back_label", reading=read({"importer": "Import"}), bottle_id=bottle_id)
    assert wine_of(lake, bottle_id)["importer"] == "Import"


# --- a dry run ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("source", [None, snapshot()])
def test_a_dry_run_says_what_would_be_written_and_writes_nothing(lake, looked_up, source):
    here = cellar.add_bottle(lake, **VALE)["bottle_id"]
    group = read(HILL | {"vintage": None, "barcode": CODE}, {"producer": "Mosterei", "not_wine": "cider"})
    group["labels"].append({"legibility": "poor", "cuvee": "Reserva"})
    before = on_disk(lake)
    facts = {
        "producer": "Weingut Beispiel",
        "cuvee": "Steiler Hang",
        "colour": "white",
        "barcode": CODE,
    }
    told = ingest(lake, source, "haul_group", reading=group, dry_run=True)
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
        "fills_in": facts,
    }
    assert told["bottle_ids"] == [] and told["wines"][0]["wine_id"] is None
    said = " ".join(told["messages"])
    assert f"The barcode {CODE} will be looked up at Open Food Facts" in said
    assert "for the new bottle (Weingut Beispiel Steiler Hang)" in said

    done = ingest(lake, source, "haul_group", reading=group)
    assert done["recorded"] and results(done) == results(told) and looked_up == [CODE]
    assert len(set(done["bottle_ids"]) - {here}) == 1
    looked_at = facts | {
        "abv": 12.5
    }  # Open Food Facts adds this: the dry run only says that it will be asked
    written = wines.on_record(lake)[done["labels"][0]["wine_id"]]
    assert done["labels"][0]["fills_in"] == looked_at == {fact: written[fact] for fact in looked_at}


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_dry_run_refuses_what_the_change_would_be_refused_for(lake, dry_run):
    with changing(lake, dry_run) as change:
        change.event(str(uuid4()), "acquired", storage_unit="under the stairs")
        with pytest.raises(contracts.ContractError, match="storage_unit"):
            change.write()
    assert on_disk(lake) == {}


def test_a_dry_run_does_not_pay_for_a_reading(lake):
    with pytest.raises(ValueError, match="A dry run does not ask the API"):
        ingest(lake, snapshot(), "front_label", extractor=object(), dry_run=True)


def test_a_photo_whose_line_is_refused_is_not_stored_either(lake):
    photo = photos.read_image(snapshot())
    with changing(lake) as change:
        change.add("raw_bottle_photos", photo_sha256=photo.sha256, photo_role="selfie")
        with pytest.raises(contracts.ContractError, match="photo_role"):
            change.write(photo)
    assert on_disk(lake) == {}


def test_a_dry_run_names_what_is_here_by_its_id(lake):
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    asked = ingest(lake, snapshot(), "front_label", reading=read(HILL), dry_run=True)
    assert asked["open_labels"][0]["candidates"][0]["bottle_id"] == here
    assert "Send the photo and its reading again with the same purpose, and with answers" in " ".join(
        asked["messages"]
    )
    told = ingest(lake, snapshot(), "front_label", reading=read(HILL), answers={1: here}, dry_run=True)
    [label] = told["labels"]
    assert (label["result"], label["bottle_id"], label["on_record_before"]) == ("bottle_here", here, True)
    assert cellar.bottle_state(lake, here)["photo_sha256"] is None


# --- place, price, shop and date ----------------------------------------------------------------------------------


def test_what_was_said_of_the_photo_is_not_written_on_a_bottle_that_is_here(lake):
    here = cellar.add_bottle(lake, **HILL, merchant="Shop A", purchase_date=date(2024, 3, 1))["bottle_id"]
    before = cellar.bottle_state(lake, here)
    said = {"merchant": "Shop B", "purchase_date": date(2025, 12, 1), "storage_unit": "walk_in_cellar"}
    group = {"reading": read(VALE, HILL), "answers": {2: here}, **said}
    told = ingest(lake, snapshot(), "haul_group", **group, dry_run=True)
    done = ingest(lake, snapshot(), "haul_group", **group)
    after = cellar.bottle_state(lake, here)
    assert {k for k in after if after[k] != before[k]} == {"photo_sha256"}
    [new] = set(done["bottle_ids"]) - {here}
    assert cellar.bottle_state(lake, new)["merchant"] == "Shop B"
    [change] = done["changes_to_confirm"]
    assert told["changes_to_confirm"] == [change] and change["bottle_id"] == here
    assert change["fields"] == {
        "storage_unit": {"now": None, "new": "walk_in_cellar"},
        "merchant": {"now": "Shop A", "new": "Shop B"},
        "purchase_date": {"now": "2024-03-01", "new": "2025-12-01"},
    }
    assert "merchant Shop B (on record: Shop A)" in " ".join(done["messages"])
    cellar.update_bottle(lake, here, **{k: v["new"] for k, v in change["fields"].items() if k == "merchant"})
    assert cellar.bottle_state(lake, here)["merchant"] == "Shop B"


@pytest.mark.parametrize("role", ["front_label", "haul_group"])
def test_what_is_said_when_a_photo_comes_again_is_asked_about(lake, role):
    first = ingest(lake, snapshot(), role, reading=read(HILL), merchant="Shop A")
    before = on_disk(lake)
    again = ingest(lake, first["photo_sha256"], role, merchant="Shop B")
    [change] = again["changes_to_confirm"]
    assert change["bottle_id"] == first["bottle_ids"][0] and on_disk(lake) == before
    assert change["fields"] == {"merchant": {"now": "Shop A", "new": "Shop B"}}


def test_a_bottle_that_is_gone_is_offered_no_place(lake):
    gone = cellar.add_bottle(lake, **HILL)["bottle_id"]
    cellar.log_tasting(lake, gone, "consumed")
    said = {"storage_unit": "walk_in_cellar", "merchant": "Shop B"}
    done = ingest(lake, snapshot(), "front_label", reading=read(HILL), bottle_id=gone, **said)
    assert list(done["changes_to_confirm"][0]["fields"]) == ["merchant"]


def test_what_was_said_of_the_photo_is_kept_for_a_label_that_is_answered_later(lake):
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    said = {"merchant": "Shop B", "purchase_date": date(2025, 12, 1), "price": 20}
    asked = ingest(lake, snapshot(), "haul_group", reading=read(VALE, HILL), **said)
    assert results(asked) == ["new_bottle", "question"]
    assert "are kept for a bottle that is added then" in " ".join(asked["messages"])
    done = ingest(lake, asked["photo_sha256"], "haul_group", answers={2: "new"})
    [new] = set(done["bottle_ids"]) - {here, *asked["bottle_ids"]}
    state = cellar.bottle_state(lake, new)
    assert (state["merchant"], state["purchase_date"]) == ("Shop B", "2025-12-01")
    assert state["purchase_price_usd"] is None and done["changes_to_confirm"] == []


@pytest.mark.parametrize("source", [None, snapshot()])
def test_what_is_not_kept_for_the_answer_is_asked_for_again(lake, source):
    cellar.add_bottle(lake, **HILL)
    call = {"reading": read(HILL), "merchant": "Shop B", "dry_run": source is not None}
    asked = ingest(lake, source, "front_label", **call)
    assert (
        results(asked) == ["question"] and "Say the place, price, shop and date again" in asked["messages"][0]
    )


def test_a_price_for_one_of_several_labels_is_not_that_of_another(lake):
    """The answers come with the photo, so the price was said of the group."""
    here = cellar.add_bottle(lake, **HILL)["bottle_id"]
    group = {"reading": read(VALE, HILL), "answers": {2: here}, "price": 20, "rack_slot": "A1"}
    done = ingest(lake, snapshot(), "haul_group", **group)
    states = [cellar.bottle_state(lake, b) for b in done["bottle_ids"]]
    assert {(s["purchase_price_usd"], s["rack_slot"]) for s in states} == {(None, None)}
    assert "price was not recorded, since it is for several bottles" in " ".join(done["messages"])


# --- a producer the label does not name -----------------------------------------------------------------------------

UNNAMED = {"cuvee": "Steiler Hang", "vintage": 2019, "grapes": ["Riesling"]}


def test_a_stated_producer_is_the_owners_word_and_the_rest_stays_what_was_read(lake):
    said = {"purpose": "cellar", "merchant": "Laden"}
    first = ingest(lake, snapshot(), "haul_group", reading=read(UNNAMED, VALE), **said)
    assert results(first) == ["no_producer", "new_bottle"]
    assert "producer or producer_by_label" in " ".join(first["messages"])
    sha = first["photo_sha256"]
    done = ingest(lake, sha, "haul_group", producer_by_label={1: "Weingut Beispiel"})
    assert results(done) == ["new_bottle", "bottle_here"]
    [label, _] = done["labels"]
    assert (
        label["read"] == "2019 Steiler Hang Riesling"
        and label["wine"] == "2019 Weingut Beispiel Steiler Hang Riesling"
    )
    bottle = cellar.bottle_state(lake, label["bottle_id"])
    assert bottle["merchant"] == "Laden", "what was said the first time holds for it"
    owners, photos_ = (
        [r for r in lake.rows("raw_wine_records") if r["source"] == s] for s in ("owner", "extraction")
    )
    assert [(r["producer"], r["vintage"], r["photo_sha256"]) for r in owners] == [
        ("Weingut Beispiel", None, None)
    ]
    [as_read] = [r for r in photos_ if r["cuvee"] == "Steiler Hang"]
    assert (as_read["producer"], as_read["vintage"], as_read["grapes"]) == (None, 2019, ["Riesling"])
    assert as_read["photo_sha256"] == sha

    before = on_disk(lake)
    assert (
        results(ingest(lake, sha, "haul_group")) == ["bottle_here", "bottle_here"] and on_disk(lake) == before
    )


def test_one_producer_holds_for_all_labels_without_one_and_never_against_a_label(lake):
    said = {"producer": "Weingut Beispiel", "storage_unit": "walk_in_cellar"}
    labels = UNNAMED, HILL, UNNAMED | {"vintage": 2020}, VALE
    answer = ingest(lake, snapshot(), "haul_group", reading=read(*labels), **said)
    assert results(answer) == ["new_bottle", "new_bottle", "new_bottle", "question"]
    [asked] = answer["open_labels"]
    assert asked["producer"] == {"read": "Bodega Ejemplo", "stated": "Weingut Beispiel"}
    assert "for which 'Weingut Beispiel' was stated" in " ".join(answer["messages"])
    names = {wines.on_record(lake)[b["wine_id"]]["producer"] for b in cellar.bottles(lake).values()}
    assert names == {"Weingut Beispiel"}
    settled = said | {"producer_by_label": {4: "Bodega Ejemplo"}}
    done = ingest(lake, answer["photo_sha256"], "haul_group", **settled)
    assert results(done) == ["bottle_here"] * 3 + ["new_bottle"]
    assert {b["storage_unit"] for b in cellar.bottles(lake).values()} == {"walk_in_cellar"}


def test_a_stated_producer_finds_the_bottle_that_is_here(lake):
    [here] = ingest(lake, None, "front_label", reading=read(HILL | {"vintage": 2019}))["bottle_ids"]
    asked = ingest(lake, snapshot(), "front_label", reading=read(UNNAMED), producer="Weingut Beispiel")
    assert [c["bottle_id"] for c in asked["open_labels"][0]["candidates"]] == [here]
    assert "with the same purpose and producer" in " ".join(asked["messages"])
    said = {"producer": "Weingut Beispiel", "answers": {1: cellar.ANOTHER}}
    again = ingest(lake, asked["photo_sha256"], "front_label", **said)
    assert again["wines"][0]["on_record_before"] and len(cellar.bottles(lake)) == 2


def test_a_wine_drunk_can_have_a_stated_producer_too(lake):
    said = {"purpose": "past", "producer": "Weingut Beispiel"}
    answer = ingest(lake, snapshot(), "front_label", reading=read(UNNAMED), **said)
    assert results(answer) == ["drunk"] and cellar.bottles(lake) == {}
    assert wines.on_record(lake)[answer["wines"][0]["wine_id"]]["producer"] == "Weingut Beispiel"


def test_the_question_says_which_labels_name_no_producer(lake):
    asked = cellar.ingest_photo(lake, None, "haul_group", purpose=None, reading=read(HILL, UNNAMED))
    assert "on label 2. If the person knows" in asked["messages"][1]
    named = cellar.ingest_photo(lake, None, "haul_group", purpose=None, reading=read(HILL))
    assert len(named["messages"]) == 1


@pytest.mark.parametrize(
    ("said", "problem"),
    [
        ({"producer_by_label": {2: "Weingut Beispiel"}}, "names label 2, and 1"),
        ({"producer_by_label": {1: " "}}, "no producer for label 1"),
        ({"producer": "Weingut Beispiel", "bottle_id": "here"}, "update_bottle"),
        ({"answers": {1: cellar.ANOTHER}}, "producer_by_label"),
    ],
)
def test_a_producer_that_cannot_be_stated_is_refused(lake, said, problem):
    here = cellar.add_bottle(lake, **VALE)["bottle_id"]
    before = on_disk(lake)
    said = said | ({"bottle_id": here} if "bottle_id" in said else {})
    with pytest.raises(ValueError, match=problem):
        ingest(lake, None, "front_label", reading=read(UNNAMED), **said)
    assert on_disk(lake) == before


def test_who_made_it_can_be_said_of_one_label_later_and_happened_when_the_photo_came(lake, clock):
    """The rest of the photo stays as it is, and the photo itself is not needed: another computer may have it."""
    clock("2026-05-01T20:00")
    other = UNNAMED | {"cuvee": "Nordhang"}
    first = ingest(lake, snapshot(), "haul_group", reading=read(UNNAMED, other, VALE), purpose="drinking")
    sha = first["photo_sha256"]
    assert results(first) == ["no_producer", "no_producer", "drunk"]
    shutil.rmtree(lake.root / "blobs")
    clock("2026-05-04T20:00")
    done = cellar.state_producer(lake, f"{sha}/2", "Weingut Beispiel")
    assert done["messages"] == [], "the other one is of another wine"
    assert results(done) == ["drunk"] and done["labels"][0]["label"] == 2
    [note] = [n for n in lake.rows("raw_tasting_notes") if n["wine_id"] == done["labels"][0]["wine_id"]]
    assert str(settings.day_of(note["opened_at"])) == "2026-05-01"
    [left] = cellar.without_a_producer(lake)
    said = {"label_id": f"{sha}/1", "read": "2019 Steiler Hang Riesling"}
    assert left == said | {"purpose": "drinking", "said_on": "2026-05-01", "bottle_details": {}}

    before = on_disk(lake)
    for of, producer in ((f"{sha}/2", "Y"), (f"{sha}/3", "Y"), (sha, "Y"), (f"{sha}/1", " ")):
        with pytest.raises(ValueError, match="no such label on record|no producer for label 1"):
            cellar.state_producer(lake, of, producer)
    cellar.state_producer(lake, f"{sha}/1", "Weingut Beispiel", dry_run=True)
    assert on_disk(lake) == before


def test_another_producer_than_the_one_on_record_changes_nothing_by_itself(lake):
    """The label says neither. That the first was wrong is said by taking it back, and then it is asked again."""
    sha = ingest(lake, snapshot(), "front_label", reading=read(UNNAMED), purpose="past")["photo_sha256"]
    cellar.state_producer(lake, f"{sha}/1", "Weingut Beispiel")
    before = on_disk(lake)
    again = ingest(lake, sha, "front_label", purpose="past", producer="Bodega Ejemplo")
    assert "is on record as 2019 Weingut Beispiel Steiler Hang Riesling already" in " ".join(
        again["messages"]
    )
    assert on_disk(lake) == before
    undo.take_back(lake, confirmed=True)
    cellar.state_producer(lake, f"{sha}/1", "Bodega Ejemplo")
    [note] = [n for n in wines.latest(lake, "raw_tasting_notes").values() if not n["taken_back"]]
    assert wines.on_record(lake)[note["wine_id"]]["producer"] == "Bodega Ejemplo"


def test_a_second_label_of_the_same_wine_is_brought_up_once_one_is_named(lake):
    front, back = (
        ingest(lake, snapshot(colour=c), "front_label", reading=read(UNNAMED), purpose="past")["photo_sha256"]
        for c in ("red", "black")
    )
    done = cellar.state_producer(lake, f"{front}/1", "Weingut Beispiel")
    assert f"If they say that it is, state_producer takes it, with label_id {back}/1" in " ".join(
        done["messages"]
    )
    assert results(cellar.state_producer(lake, f"{back}/1", "Weingut Beispiel")) == ["already_drunk"]
    assert len(wines.latest(lake, "raw_tasting_notes")) == 1 and not cellar.without_a_producer(lake)


def test_a_photo_that_names_the_producer_brings_up_the_one_that_did_not(lake):
    sha = ingest(lake, snapshot(), "front_label", reading=read(UNNAMED), purpose="past")["photo_sha256"]
    told = {}
    for colour, label in (("red", VALE), ("black", UNNAMED | {"producer": "Weingut Beispiel"})):
        told[colour] = " ".join(
            ingest(lake, snapshot(colour=colour), "back_label", reading=read(label))["messages"]
        )
    assert "without a producer" not in told["red"]
    assert "without a producer: 2019 Steiler Hang Riesling, which may be this wine" in told["black"]
    assert f"label_id {sha}/1 and producer 'Weingut Beispiel'" in told["black"]
    assert [one["label_id"] for one in cellar.without_a_producer(lake)] == [f"{sha}/1"]


# --- a close-up -----------------------------------------------------------------------------------------------------


def test_a_close_up_gives_the_year_to_the_bottle_it_is_said_to_be_of(lake):
    bottle_id = cellar.add_bottle(lake, **HILL | {"vintage": None})["bottle_id"]
    lost = ingest(lake, snapshot(), "close_up", reading=read({"vintage": 2022}))
    assert lost["bottle_ids"] == [] and "say which bottle this is" in lost["messages"][0]
    found = ingest(lake, lost["photo_sha256"], "close_up", bottle_id=bottle_id)
    [entry] = found["labels"]
    assert (entry["read"], entry["wine"]) == ("2022", "2022 Weingut Beispiel Steiler Hang")
    assert entry["on_record_before"] is False, "with its year it is another wine than the undated one"
    assert wine_of(lake, bottle_id)["vintage"] == 2022
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == lost["photo_sha256"]


def test_a_close_up_finds_its_bottle_like_a_back_label_and_never_adds_one(lake):
    capsule = {"producer": "Weingut Beispiel", "vintage": 2022}
    early = ingest(lake, snapshot(), "close_up", reading=read(capsule))
    assert early["bottle_ids"] == [] and "front label comes later" in early["messages"][0]
    front = ingest(lake, None, "front_label", reading=read(HILL))
    assert "A close-up photographed on" in front["messages"][0]
    [bottle_id] = front["bottle_ids"]
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == early["photo_sha256"]
    other = ingest(lake, snapshot(colour="black"), "close_up", reading=read(capsule))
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
