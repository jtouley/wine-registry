import io
import uuid
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from PIL import Image, ImageDraw

from wine_registry import contracts, settings
from wine_registry.enrichment import openfoodfacts
from wine_registry.ingest import cellar, extract, wines

FIELDS = [
    p["name"]
    for p in contracts.load("raw_bottle_photos").spec("extracted_json")["properties"][0]["items"][
        "properties"
    ]
]
WINE = {
    "producer": "Domaine Imaginaire",
    "cuvee": "Les Tests",
    "vintage": 2020,
    "appellation_label": "Meursault",
}
OTHER = {"producer": "Cantina Inventata", "vintage": 2021, "appellation_label": "Barolo DOCG"}
RAW = contracts.names("raw")


class Reader:
    """A fake extractor: reads the given labels on every photo and counts the photos."""

    def __init__(self, *labels, status="read", unread=0, hue=None):
        self.labels, self.status, self.unread, self.hue, self.calls = labels, status, unread, hue, 0

    def read(self, photo, role):
        self.calls += 1
        if self.status != "read":
            return extract.Reading(self.status, None, None, "as the test says")
        labels = [
            dict.fromkeys(FIELDS) | {"legibility": "clear", "grapes": []} | label for label in self.labels
        ]
        data = {"labels": labels, "pour_hue": self.hue, "unread_bottles": self.unread}
        return extract.Reading("read", data, "fake@1", "")


def picture(seed=0):
    """Bytes of an image whose hash is far from that of any other seed."""
    image = Image.new("L", (90, 80))
    draw = ImageDraw.Draw(image)
    for cell, bit in enumerate(f"{uuid.uuid5(uuid.NAMESPACE_OID, str(seed)).int:0128b}"[:72]):
        x, y = cell % 9 * 10, cell // 9 * 10
        draw.rectangle((x, y, x + 9, y + 9), fill=40 + 170 * int(bit) + cell % 9)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No test may look a barcode up for real; returns the barcodes asked for."""
    asked = []

    def lookup(barcode):
        asked.append(barcode)
        return {"colour": "white", "abv": 99.0}

    monkeypatch.setattr(openfoodfacts, "lookup", lookup)
    return asked


def ingest(lake, source, role, **said):
    """A photo of bottles to keep, unless the test says otherwise."""
    return cellar.ingest_photo(lake, source, role, **{"purpose": "cellar"} | said)


def lines(lake):
    return {t: sum(1 for _ in lake.rows(t)) for t in RAW}


def facts(lake, bottle_id):
    return wines.on_record(lake)[cellar.bottle_state(lake, bottle_id)["wine_id"]]


def add(lake, **fields):
    return cellar.add_bottle(lake, **WINE | fields)["bottle_id"]


def ago(**time):
    return settings.utcnow() - timedelta(**time)


# --- a front label --------------------------------------------------------------------------------------------------


def test_a_front_label_becomes_a_bottle_with_its_wine_and_photo(lake):
    result = ingest(
        lake, picture(), "front_label", storage_unit="basement_fridge_1", price=30, merchant=" A shop ",
        purchase_date=date(2026, 1, 5), rack_slot="B2", extractor=Reader(WINE | {"abv": 12.5}),
    )  # fmt: skip
    [bottle_id] = result["bottle_ids"]
    state = cellar.bottle_state(lake, bottle_id)
    assert state["wine_id"] == "domaine-imaginaire-les-tests-meursault-2020" == result["wines"][0]["wine_id"]
    assert (state["status"], state["storage_unit"], state["rack_slot"]) == (
        "in_cellar",
        "basement_fridge_1",
        "B2",
    )
    assert (state["purchase_price_usd"], state["merchant"]) == (30, "A shop")
    assert state["acquired_at"].startswith("2026-01-05") and state["photo_sha256"] == result["photo_sha256"]
    assert state["storage_temp_c"] == contracts.load("raw_bottle_events").custom("assumed", "storage_temp_c")
    assert facts(lake, bottle_id) == WINE | {"abv": 12.5, "is_nv": False}
    [photo] = lake.rows("raw_bottle_photos")
    sha = result["photo_sha256"]
    assert photo["hf_blob_uri"].endswith(f"blobs/images/{sha[:2]}/{sha}.png")
    assert (lake.root / "blobs" / "images" / sha[:2] / f"{sha}.png").read_bytes() == picture()


def test_the_same_photo_again_changes_nothing(lake):
    reader = Reader(WINE)
    first = ingest(lake, picture(), "front_label", extractor=reader)
    before = lines(lake)
    again = ingest(lake, picture(), "front_label", price=5, extractor=reader)
    assert (
        again["already_here"]
        and again["bottle_ids"] == first["bottle_ids"]
        and again["read"] == first["read"]
    )
    assert reader.calls == 1 and lines(lake) == before


@pytest.mark.parametrize("status", ["failed", "skipped"])
def test_a_photo_that_was_not_read_is_read_when_it_comes_again(lake, status):
    first = ingest(lake, picture(), "front_label", extractor=Reader(status=status))
    assert first["bottle_ids"] == [] and first["extraction_status"] == status
    assert ingest(lake, picture(), "front_label")["already_here"], "there is nobody to read it"
    second = ingest(lake, picture(), "front_label", extractor=Reader(WINE))
    assert len(second["bottle_ids"]) == 1 and not second["already_here"]
    assert lines(lake)["raw_bottle_photos"] == 2
    third = ingest(lake, picture(), "front_label", extractor=Reader(OTHER))
    assert third["bottle_ids"] == second["bottle_ids"]


@pytest.mark.parametrize("status", ["refused", "illegible"])
def test_a_refused_or_illegible_photo_is_not_read_again(lake, status):
    ingest(lake, picture(), "front_label", extractor=Reader(status=status))
    reader = Reader(WINE)
    again = ingest(lake, picture(), "front_label", extractor=reader)
    assert again["already_here"] and reader.calls == 0 and not again["bottle_ids"]


def test_a_photo_first_sent_under_the_wrong_role_can_be_sent_under_the_right_one(lake):
    reader = Reader(WINE, OTHER)
    assert ingest(lake, picture(), "shelf_scan", extractor=reader)["bottle_ids"] == []
    assert len(ingest(lake, picture(), "haul_group", extractor=reader)["bottle_ids"]) == 2
    before = lines(lake)["raw_bottle_events"]
    ingest(lake, picture(), "front_label", extractor=Reader(WINE))
    assert lines(lake)["raw_bottle_events"] == before, "its bottles are already here"


def test_a_reading_cut_off_before_its_bottle_was_written_is_finished_the_next_time(lake, monkeypatch):
    append = lake.append
    monkeypatch.setattr(
        lake, "append", lambda table, rows: append(table, [] if table == "raw_bottle_events" else rows)
    )
    ingest(lake, picture(), "front_label", extractor=Reader(WINE))
    monkeypatch.undo()
    assert cellar.bottles(lake) == {}
    assert len(ingest(lake, picture(), "front_label", extractor=Reader(WINE))["bottle_ids"]) == 1


def test_a_near_duplicate_is_flagged_and_its_bottle_asked_about(lake):
    first = ingest(lake, picture(), "front_label", extractor=Reader(WINE))
    out = io.BytesIO()
    Image.open(io.BytesIO(picture())).save(out, "JPEG", quality=70)
    second = ingest(lake, out.getvalue(), "front_label", extractor=Reader(WINE))
    assert second["near_duplicate_of"] == first["photo_sha256"]
    assert "earlier photo" in " ".join(second["messages"])
    assert len(second["open_labels"]) == 1 and len(cellar.bottles(lake)) == 1
    other = ingest(lake, picture(1), "front_label", extractor=Reader(OTHER))
    assert other["near_duplicate_of"] is None


@pytest.mark.parametrize(
    ("labels", "said"),
    [([], "No producer"), ([{"vintage": 2020}], "No producer"), ([WINE, OTHER], "haul_group")],
)
def test_a_front_label_without_one_producer_adds_no_bottle_and_says_why(lake, labels, said):
    result = ingest(lake, picture(), "front_label", price=9, extractor=Reader(*labels))
    assert result["bottle_ids"] == [] and lines(lake)["raw_bottle_events"] == 0
    assert said in " ".join(result["messages"]) and "price" in " ".join(result["messages"])
    assert lines(lake)["raw_bottle_photos"] == 1


@pytest.mark.parametrize("year", [1812, 1949, settings.utcnow().year + 1])
def test_a_year_that_cannot_be_the_vintage_is_left_out(lake, year):
    result = ingest(lake, picture(), "front_label", extractor=Reader(WINE | {"vintage": year}))
    assert result["wines"][0]["wine_id"].endswith("-undated") and str(year) in " ".join(result["messages"])
    assert result["read"]["labels"][0]["vintage"] == year, "the reading itself is kept"


# --- a photo of a bottle that is here -------------------------------------------------------------------------------


def test_a_photo_of_a_known_bottle_adds_what_was_not_on_record(lake):
    bottle_id = add(lake)
    label = {"producer": "SCEA Domaine Imaginaire", "importer": "An Importer", "abv": 13.0}
    result = ingest(
        lake,
        picture(),
        "back_label",
        bottle_id=bottle_id,
        storage_unit="walk_in_cellar",
        extractor=Reader(label),
    )
    assert result["bottle_ids"] == [bottle_id] and len(cellar.bottles(lake)) == 1
    state = cellar.bottle_state(lake, bottle_id)
    assert (state["photo_sha256"], state["storage_unit"]) == (result["photo_sha256"], None)
    [offered] = result["changes_to_confirm"]
    assert offered == {
        "bottle_id": bottle_id,
        "fields": {"storage_unit": {"now": None, "new": "walk_in_cellar"}},
    }
    known = facts(lake, bottle_id)
    assert known["producer"] == "Domaine Imaginaire" and known["importer"] == "An Importer"


@pytest.mark.parametrize(
    "label", [OTHER, WINE | {"vintage": 2019}, WINE | {"cuvee": "Les Autres"}, WINE | {"colour": "red"}]
)
def test_a_label_that_contradicts_the_bottle_changes_nothing_about_the_wine(lake, label):
    bottle_id = add(lake, colour="white")
    before = facts(lake, bottle_id)
    result = ingest(lake, picture(), "front_label", bottle_id=bottle_id, extractor=Reader(label | {"abv": 9}))
    assert facts(lake, bottle_id) == before and "Nothing about the wine" in " ".join(result["messages"])
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == result["photo_sha256"]


def test_a_vintage_read_later_identifies_an_undated_bottle(lake):
    bottle_id = add(lake, vintage=None, grapes=["Chardonnay"], peak_end=2030)
    assert cellar.bottle_state(lake, bottle_id)["wine_id"].endswith("-undated")
    ingest(lake, picture(), "back_label", bottle_id=bottle_id, extractor=Reader({"vintage": 2020}))
    assert cellar.bottle_state(lake, bottle_id)["wine_id"] == "domaine-imaginaire-les-tests-meursault-2020"
    known = facts(lake, bottle_id)
    assert (known["vintage"], known["grapes"], known["peak_end"]) == (2020, ["Chardonnay"], 2030)
    assert {r["source"] for r in lake.rows("raw_wine_records") if r["wine_id"].endswith("2020")} == {
        "owner",
        "extraction",
    }


@pytest.mark.parametrize(
    "label",
    [
        {"appellation_label": "Barolo DOCG", "grapes": ["Nebbiolo"], "abv": 14.5},
        {"classification": "Riserva"},
        {"cuvee": "Un'Altra"},
        {"sweetness": "sweet"},
    ],
)
def test_a_back_label_of_another_wine_of_that_producer_and_year_is_not_linked(lake, label):
    wine = {"producer": "Cantina Inventata", "vintage": 2020, "appellation_label": "Barbera d'Asti"}
    bottle_id = cellar.add_bottle(lake, **wine, cuvee="Una", sweetness="dry")["bottle_id"]
    before = lines(lake)["raw_wine_records"], cellar.bottle_state(lake, bottle_id)
    label = {"producer": "Cantina Inventata", "vintage": 2020} | label
    result = ingest(lake, picture(), "back_label", extractor=Reader(label))
    assert result["bottle_ids"] == [] and "belongs to no bottle yet" in " ".join(result["messages"])
    assert (lines(lake)["raw_wine_records"], cellar.bottle_state(lake, bottle_id)) == before


def test_a_back_label_finds_the_only_bottle_it_can_be_of(lake):
    bottle_id = add(lake)
    add(lake, vintage=2019)
    cellar.add_bottle(lake, **OTHER)
    label = {"producer": "Dom. Imaginaire", "vintage": 2020, "importer": "An Importer"}
    result = ingest(lake, picture(), "back_label", extractor=Reader(label))
    assert result["bottle_ids"] == [bottle_id] and facts(lake, bottle_id)["importer"] == "An Importer"


@pytest.mark.parametrize(
    ("label", "candidates"),
    [
        ({"producer": "Domaine Imaginaire", "vintage": 2020}, 2),
        ({"producer": "Domaine Imaginaire"}, 3),  # without a vintage it could be any of them
        ({"producer": "Domaine Imaginaire", "vintage": 2011}, 0),
        ({"vintage": 2020}, 0),
    ],
)
def test_a_back_label_that_may_be_of_several_waits_for_the_bottle_id(lake, label, candidates):
    first, _, _ = add(lake), add(lake), add(lake, vintage=2019)
    cellar.log_tasting(lake, add(lake), "consumed")  # a bottle that is gone is no candidate
    result = ingest(lake, picture(), "back_label", extractor=Reader(label | {"abv": 12}))
    assert result["bottle_ids"] == [] and len(result["candidates"]) == candidates
    assert cellar.bottle_state(lake, first)["photo_sha256"] is None

    reader = Reader()
    linked = ingest(lake, picture(), "back_label", bottle_id=first, extractor=reader)
    assert linked["bottle_ids"] == [first] and reader.calls == 0, "linked from the reading that is here"
    assert cellar.bottle_state(lake, first)["photo_sha256"] == result["photo_sha256"]
    assert facts(lake, first).get("abv") == (None if label.get("vintage") == 2011 else 12)


def test_a_back_label_that_came_first_goes_to_the_bottle_of_the_front_label(lake):
    back = {"producer": "Domaine Imaginaire", "vintage": 2020, "importer": "An Importer"}
    first = send(lake, back, role="back_label")
    assert first["bottle_ids"] == [] and "front label comes later" in " ".join(first["messages"])
    for seed, other in enumerate(({"vintage": 2019}, {"not_wine": "beer"}, OTHER), 1):
        send(lake, back | other, seed=seed, role="back_label")
    front = send(lake, WINE, seed=9, role="front_label")
    [bottle_id] = front["bottle_ids"]
    assert facts(lake, bottle_id) == WINE | {"importer": "An Importer", "is_nv": False}
    [said] = front["messages"]
    assert "A back label photographed on" in said and f"linked to {bottle_id}" in said
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == first["photo_sha256"]
    before = lines(lake)
    assert send(lake, back, role="back_label")["bottle_ids"] == [bottle_id]
    assert "back label photographed" not in " ".join(send(lake, WINE, seed=9, role="front_label")["messages"])
    assert lines(lake) == before


@pytest.mark.parametrize("front", [[WINE | {"vintage": None}], [WINE, WINE]])
def test_a_back_label_that_came_first_and_may_be_of_several_is_only_mentioned(lake, front):
    back = send(lake, {"producer": "Domaine Imaginaire", "vintage": 2020}, role="back_label")
    result = send(lake, *front, seed=1)
    [said] = [m for m in result["messages"] if m.startswith("A back label photographed on")]
    assert all(b in said for b in result["bottle_ids"]) and "send it again with bottle_id" in said
    linked = {e["photo_sha256"] for e in lake.rows("raw_bottle_events")}
    assert back["photo_sha256"] not in linked


def test_a_glass_is_linked_only_to_a_stated_bottle(lake):
    bottle_id = add(lake)
    loose = ingest(lake, picture(), "pour_color", extractor=Reader(hue="gold"))
    assert loose["bottle_ids"] == [] and "bottle_id" in " ".join(loose["messages"])
    linked = ingest(lake, picture(1), "pour_color", bottle_id=bottle_id, extractor=Reader(hue="gold"))
    assert linked["bottle_ids"] == [bottle_id] and linked["read"]["pour_hue"] == "gold"


# --- a label of a bottle that may be here ---------------------------------------------------------------------------


def send(lake, *labels, seed=0, role="haul_group", **options):
    return ingest(lake, picture(seed), role, extractor=Reader(*labels), **options)


def test_a_label_of_a_bottle_that_is_here_adds_nothing_and_is_asked_about(lake):
    here, _ = add(lake, storage_unit="walk_in_cellar"), add(lake, vintage=2019)
    result = send(lake, OTHER, WINE, storage_unit="basement_fridge_1")
    [asked] = result["open_labels"]
    assert asked["label"] == 2 and asked["read"] == WINE | {"is_nv": False}
    [candidate] = asked["candidates"]
    assert candidate == {
        "bottle_id": here,
        "wine_id": "domaine-imaginaire-les-tests-meursault-2020",
        "status": "in_cellar",
        "storage_unit": "walk_in_cellar",
        "rack_slot": None,
        "name": "2020 Domaine Imaginaire Meursault Les Tests",
    } | dict.fromkeys(("classification", "colour", "grapes")) | WINE | {"is_nv": False}
    assert len(result["bottle_ids"]) == 1 and len(cellar.bottles(lake)) == 3, "the other label is new"
    assert "one of those named there, or another bottle" in " ".join(result["messages"])
    before = lines(lake)
    again = send(lake, OTHER, WINE)
    assert again["open_labels"] == result["open_labels"] and lines(lake) == before


def test_the_answers_are_taken_from_the_reading_on_record(lake):
    here = add(lake, vintage=None)
    asked = send(lake, WINE, WINE, OTHER, price=9)
    assert [a["label"] for a in asked["open_labels"]] == [1, 2] and len(asked["bottle_ids"]) == 1
    reader = Reader()
    one = ingest(lake, picture(), "haul_group", answers={1: here}, price=20, rack_slot="B1", extractor=reader)
    state = cellar.bottle_state(lake, here)
    assert (state["photo_sha256"], state["purchase_price_usd"]) == (one["photo_sha256"], None)
    assert one["changes_to_confirm"][0]["fields"]["price"] == {"now": None, "new": 20}
    assert facts(lake, here)["vintage"] == 2020 and len(cellar.bottles(lake)) == 2
    [left] = one["open_labels"]
    assert left["label"] == 2 and left["candidates"] == [], "that bottle is taken"
    two = ingest(lake, picture(), "haul_group", answers={2: cellar.ANOTHER}, extractor=reader)
    assert len(cellar.bottles(lake)) == 3 and two["open_labels"] == []
    assert two["wines"][0]["wine_id"] == cellar.bottle_state(lake, here)["wine_id"]
    assert reader.calls == 0 and lines(lake)["raw_bottle_photos"] == 1
    before = lines(lake)
    done = send(lake, WINE, WINE, OTHER)
    assert len(done["bottle_ids"]) == 3 and "already here, so none" in " ".join(done["messages"])
    assert lines(lake) == before


def test_answers_for_several_labels_come_in_one_go(lake):
    here = add(lake)
    send(lake, WINE, WINE)
    done = send(lake, answers={1: here, 2: cellar.ANOTHER}, price=20, storage_unit="walk_in_cellar")
    assert done["open_labels"] == [] and len(done["bottle_ids"]) == 2 and len(cellar.bottles(lake)) == 2
    states = [cellar.bottle_state(lake, b) for b in done["bottle_ids"]]
    assert {(s["bottle_id"] == here, s["storage_unit"], s["purchase_price_usd"]) for s in states} == {
        (True, None, None),
        (False, "walk_in_cellar", None),
    }
    assert "price was not recorded" in " ".join(done["messages"])


def test_the_same_bottle_in_a_close_up_and_in_a_group_is_added_once(lake):
    close_up = send(lake, WINE, role="front_label")
    group = send(lake, OTHER, WINE | {"vintage": None}, seed=1)
    [asked] = group["open_labels"]
    assert [c["bottle_id"] for c in asked["candidates"]] == close_up["bottle_ids"]
    assert len(cellar.bottles(lake)) == 2
    send(lake, seed=1, answers={2: close_up["bottle_ids"][0]})
    assert len(cellar.bottles(lake)) == 2


@pytest.mark.parametrize(
    ("answers", "options", "said"),
    [
        ({3: "new"}, {}, "no wine on label 3. Labels to answer for: 1"),
        ({2: "new"}, {}, "Label 2 is on record already, as bottle"),
        ({1: "unknown"}, {}, "no bottle 'unknown'"),
        ({1: "second"}, {}, "Two labels of this photo cannot both be"),
        ({1: "here"}, {"bottle_id": "here", "role": "front_label"}, "not both"),
        (
            {1: "here"},
            {"role": "back_label"},
            "on record as haul_group. To use it as back_label, look at it again",
        ),
        ({1: "here"}, {"seed": 5}, "no reading to answer for"),
    ],
)
def test_an_answer_that_cannot_be_is_refused_and_nothing_is_written(lake, answers, options, said):
    here, gone = add(lake), add(lake)
    [second] = send(lake, WINE, OTHER)["bottle_ids"]
    cellar.log_tasting(lake, gone, "consumed")
    ids = {"here": here, "gone": gone, "second": second}
    options = {k: ids.get(v, v) for k, v in options.items()}
    before = lines(lake)
    with pytest.raises(ValueError, match=said):
        send(lake, answers={n: ids.get(a, a) for n, a in answers.items()}, **options)
    assert lines(lake) == before


def test_a_label_without_a_producer_can_be_a_bottle_that_is_here_but_no_new_one(lake):
    here = add(lake)
    asked = send(lake, {"cuvee": "Les Tests"})["open_labels"]
    assert [c["bottle_id"] for c in asked[0]["candidates"]] == [here]
    with pytest.raises(ValueError, match="No producer could be read on label 1.*producer_by_label"):
        send(lake, answers={1: cellar.ANOTHER})
    assert send(lake, answers={1: here})["bottle_ids"] == [here]


def test_labels_nothing_is_added_for_are_named_by_what_could_be_read(lake):
    add(lake)
    result = send(lake, OTHER, {"cuvee": "Clos Inventé", "appellation_label": "Vouvray"}, WINE, {"abv": 12})
    said = " ".join(result["messages"])
    assert "No producer could be read on label 2 (Vouvray Clos Inventé), 4 (no name on it), so" in said
    assert "Nothing was added for label 3 (2020 Domaine Imaginaire Meursault Les Tests), because" in said


@pytest.mark.parametrize(
    "names", [("Bel Air", "Belair"), ("Les Hauts Murs", "Les Hautsmurs"), ("Closhaut", "Clos Haut")]
)
def test_a_name_that_is_split_otherwise_is_asked_about(lake, names):
    here = add(lake, cuvee=names[0])
    [asked] = send(lake, WINE | {"cuvee": names[1]}, role="front_label")["open_labels"]
    assert [c["bottle_id"] for c in asked["candidates"]] == [here] and len(cellar.bottles(lake)) == 1


def test_two_bottles_of_one_wine_in_a_group_are_two(lake):
    result = send(lake, WINE, WINE)
    assert len(set(result["bottle_ids"])) == 2 and len(wines.on_record(lake)) == 1


@pytest.mark.parametrize("missing", ["vintage", "appellation_label", "cuvee"])
def test_a_fact_missing_on_either_side_is_no_difference_but_a_question(lake, missing):
    for seed, (known, label) in enumerate(((WINE, WINE | {missing: None}), (OTHER | {missing: None}, OTHER))):
        here = cellar.add_bottle(lake, **known)["bottle_id"]
        [asked] = send(lake, label, seed=seed, role="front_label")["open_labels"]
        assert here in [c["bottle_id"] for c in asked["candidates"]]
    assert len(cellar.bottles(lake)) == 2


def test_a_bottle_that_left_after_the_photo_was_taken_may_be_the_one_in_it(lake, monkeypatch):
    drunk = add(lake, purchase_date=ago(days=30).date())
    cellar.log_tasting(lake, drunk, "consumed", occurred_at=ago(days=2))
    assert send(lake, WINE)["open_labels"] == [], "a photo of today shows another bottle"
    out, exif = io.BytesIO(), Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = ago(days=9).strftime("%Y:%m:%d %H:%M:%S")
    Image.open(io.BytesIO(picture(1))).save(out, "JPEG", exif=exif)
    earlier = ingest(lake, out.getvalue(), "front_label", extractor=Reader(WINE))
    assert drunk in [c["bottle_id"] for c in earlier["open_labels"][0]["candidates"]]


def test_what_the_owner_stated_stays_and_a_label_only_fills_what_is_empty(lake, tmp_path):
    path = tmp_path / "mine.yaml"
    path.write_text(
        "bottles:\n  - {key: one, wine: {producer: Domaine Imaginaire, cuvee: Les Tests, abv: 13,"
        " importer: An Importer, peak_end: 2031}}\n",
        encoding="utf-8",
    )
    [bottle_id] = cellar.seed(lake, path)["bottle_ids"]
    label = WINE | {"abv": 14.0, "importer": "Another One", "colour": "white"}
    send(lake, label)
    result = send(lake, answers={1: bottle_id})
    known = facts(lake, bottle_id)
    assert (known["abv"], known["importer"], known["peak_end"]) == (13, "An Importer", 2031)
    assert (known["vintage"], known["appellation_label"], known["colour"]) == (2020, "Meursault", "white")
    [said] = [m for m in result["messages"] if "something else than the record" in m]
    assert "abv 14.0, on record 13" in said and "importer Another One, on record An Importer" in said
    assert len(cellar.bottles(lake)) == 1


def test_a_drink_that_is_not_wine_is_named_and_left_out(lake):
    cider = {"producer": "Cidrerie Inventée", "cuvee": "Brut", "vintage": 2023, "not_wine": "cider"}
    result = send(lake, cider, WINE)
    assert len(result["bottle_ids"]) == 1 and len(wines.on_record(lake)) == 1
    assert "Label 1 (Cidrerie Inventée Brut) is cider, not wine" in " ".join(result["messages"])
    assert result["read"]["labels"][0]["producer"] == "Cidrerie Inventée", "the reading itself is kept"
    with pytest.raises(ValueError, match="no wine on label 1"):
        send(lake, answers={1: cellar.ANOTHER})
    alone = send(lake, cider, seed=1, role="front_label", bottle_id=result["bottle_ids"][0])
    assert facts(lake, result["bottle_ids"][0])["producer"] == WINE["producer"], alone["messages"]


# --- a vintage that is missing --------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["front_label", "back_label"])
def test_a_year_alone_fills_the_missing_vintage_of_a_stated_bottle(lake, tmp_path, role):
    path = tmp_path / "mine.yaml"
    path.write_text(
        "bottles:\n  - {key: one, wine: {producer: Domaine Imaginaire, grapes: [Chardonnay], peak_end: 2031}}\n",
        encoding="utf-8",
    )
    [bottle_id] = cellar.seed(lake, path)["bottle_ids"]
    before = facts(lake, bottle_id)
    result = send(lake, {"vintage": 2020, "legibility": "poor"}, role=role, bottle_id=bottle_id)
    assert result["bottle_ids"] == [bottle_id] and len(cellar.bottles(lake)) == 1
    assert result["wines"][0]["wine_id"] == "domaine-imaginaire-2020" and result["messages"] == []
    assert facts(lake, bottle_id) == before | {"vintage": 2020, "is_nv": False}
    kept = [r for r in lake.rows("raw_wine_records") if r["wine_id"].endswith("2020") and r["producer"]]
    assert [r["source"] for r in kept] == ["seed"], "the owner's facts stay the owner's"


def test_a_photo_without_a_year_says_what_else_to_photograph(lake):
    bottle_id = add(lake, vintage=None)
    for seed, labels in enumerate([[{"importer": "An Importer"}], []]):
        result = send(lake, *labels, seed=seed, role="back_label", bottle_id=bottle_id)
        [said] = [m for m in result["messages"] if "No vintage" in m]
        assert bottle_id in said and "neck label" in said and "non-vintage" in said
    glass = ingest(lake, picture(7), "pour_color", bottle_id=bottle_id, extractor=Reader(hue="gold"))
    assert not any("No vintage" in m for m in glass["messages"])


def test_another_year_than_the_stated_one_is_reported_and_changes_nothing(lake):
    bottle_id = add(lake)
    before = facts(lake, bottle_id)
    result = send(lake, {"vintage": 2018}, role="back_label", bottle_id=bottle_id)
    assert "the label reads 2018, the wine is 2020" in " ".join(result["messages"])
    assert facts(lake, bottle_id) == before


def test_a_new_bottle_without_a_vintage_is_asked_about_while_it_is_at_hand(lake):
    result = send(lake, WINE | {"vintage": None}, OTHER)
    [said] = [m for m in result["messages"] if "No vintage" in m]
    assert result["bottle_ids"][0] in said and "neck label or its back label" in said
    assert "(Domaine Imaginaire Meursault Les Tests)" in said
    sparkling = send(lake, {"producer": "Casa Fittizia", "is_nv": True}, seed=1)
    assert len(sparkling["bottle_ids"]) == 1 and sparkling["messages"] == []


@pytest.mark.parametrize(
    ("stated", "label", "said"),
    [
        ({"vintage": None, "peak_end": 2015}, {"vintage": 2020}, "the peak on record is 2015"),
        ({"vintage": None, "purchase_date": date(2018, 5, 1)}, {"vintage": 2020}, "was bought on 2018-05-01"),
    ],
)
def test_a_year_that_the_record_rules_out_is_a_contradiction(lake, stated, label, said):
    bottle_id = add(lake, **stated)
    result = send(lake, label, role="back_label", bottle_id=bottle_id)
    assert said in " ".join(result["messages"]) and "vintage" not in facts(lake, bottle_id)


def test_a_purchase_before_the_vintage_on_the_label_is_left_out(lake):
    result = send(lake, WINE, purchase_date=date(2019, 5, 1), merchant="A shop")
    state = cellar.bottle_state(lake, result["bottle_ids"][0])
    assert state["purchase_date"] is None and state["merchant"] == "A shop"
    assert "before the vintage 2020" in " ".join(result["messages"])


# --- several bottles ------------------------------------------------------------------------------------------------


def test_a_group_photo_adds_a_bottle_per_label_and_leaves_the_price_to_the_owner(lake):
    result = ingest(
        lake, picture(), "haul_group", price=20, rack_slot="A1", storage_unit="walk_in_cellar", merchant="A shop",
        extractor=Reader(WINE, OTHER, {"vintage": 2020}, unread=1),
    )  # fmt: skip
    states = [cellar.bottle_state(lake, b) for b in result["bottle_ids"]]
    assert [s["wine_id"] for s in states] == [w["wine_id"] for w in result["wines"]] and len(states) == 2
    assert all(s["purchase_price_usd"] is None and s["rack_slot"] is None for s in states)
    assert all(s["storage_unit"] == "walk_in_cellar" and s["merchant"] == "A shop" for s in states)
    said = " ".join(result["messages"])
    assert "price was not recorded" in said and "could not be read: 1" in said


def test_a_group_photo_of_one_label_takes_the_price(lake):
    result = ingest(lake, picture(), "haul_group", price=20, extractor=Reader(WINE))
    assert cellar.bottle_state(lake, result["bottle_ids"][0])["purchase_price_usd"] == 20


def test_a_shelf_adds_no_bottle_and_no_wine(lake):
    result = ingest(lake, picture(), "shelf_scan", extractor=Reader(WINE, OTHER))
    assert result["bottle_ids"] == [] and len(result["read"]["labels"]) == 2
    assert "adds no bottle" in " ".join(result["messages"])
    assert lines(lake)["raw_wine_records"] == lines(lake)["raw_bottle_events"] == 0


# --- barcodes -------------------------------------------------------------------------------------------------------


def test_a_barcode_is_looked_up_once_and_fills_gaps_only(lake, no_network):
    reader = Reader(WINE | {"barcode": "4006381333931", "abv": 12.5})
    first = ingest(lake, picture(), "front_label", extractor=reader)
    ingest(lake, picture(1), "front_label", extractor=reader)
    assert no_network == ["4006381333931"]
    known = facts(lake, first["bottle_ids"][0])
    assert known["colour"] == "white" and known["abv"] == 12.5
    [line] = [r for r in lake.rows("raw_wine_records") if r["source"] == "openfoodfacts"]
    assert line["abv"] is None, "99 percent is outside the contract"


@pytest.mark.parametrize("answer", [None, openfoodfacts.OpenFoodFactsError("Open Food Facts answered 503")])
def test_a_failed_lookup_is_reported_and_the_bottle_recorded(lake, monkeypatch, answer):
    def lookup(barcode):
        if answer:
            raise answer
        return None

    monkeypatch.setattr(openfoodfacts, "lookup", lookup)
    result = ingest(lake, picture(), "front_label", extractor=Reader(WINE | {"barcode": "4006381333931"}))
    assert len(result["bottle_ids"]) == 1 and "Open Food Facts" in " ".join(result["messages"])


# --- which wine is it -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "wine_id"),
    [
        (
            ("Château d'Œuvre & Fils", "L'Été", "Volnay 1er Cru", 2018),
            "chateau-d-oeuvre-fils-l-ete-volnay-1er-cru-2018",
        ),
        (("A", None, None, None, True), "a-nv"),
        (("A", None, "B"), "a-b-undated"),
    ],
)
def test_a_wine_id_is_a_slug_of_producer_cuvee_appellation_and_vintage(fields, wine_id):
    assert cellar.wine_id_for(*fields) == wine_id


@pytest.mark.parametrize(
    ("classification", "in_the_id"),
    [
        ("Riserva", "-riserva"),
        ("Gran Selezione DOCG", "-gran-selezione"),
        ("Grand Cru Classé en 1855", ""),  # of the estate: the wine is no other one for it
        ("Classico", ""),  # is said already
    ],
)
def test_a_classification_is_part_of_the_id_when_it_tells_wines_apart(classification, in_the_id):
    wine_id = cellar.wine_id_for(
        "Poggio Finto", None, "Chianti Classico", 2019, classification=classification
    )
    assert wine_id == f"poggio-finto-chianti-classico{in_the_id}-2019"


def test_names_in_another_alphabet_stay_apart():
    ids = {cellar.wine_id_for(name, vintage=2020) for name in ("Κτήμα Άλφα", "Κτήμα Βήτα", "ქინძმარაული")}
    assert len(ids) == 3
    pattern = contracts.load("raw_wine_records").spec("wine_id")["logicalTypeOptions"]["pattern"]
    assert all(__import__("re").search(pattern, i) for i in ids)


MEURSAULT = {"producer": "Domaine Imaginaire & Fils", "cuvee": "Les Grandes Épreuves", "vintage": 2020, "appellation_label": "Meursault 1er Cru"}  # fmt: skip


@pytest.mark.parametrize(
    ("change", "same"),
    [
        ({}, True),
        ({"producer": "Imaginaire et Fils", "cuvee": "Les Grande Epreuves"}, True),
        ({"cuvee": None, "appellation_label": "Meursault 1er Cru Les Grandes Épreuves"}, True),
        ({"colour": "white"}, True),
        ({"vintage": 2021}, False),
        ({"vintage": None}, False),
        ({"vintage": None, "is_nv": True}, False),
        ({"cuvee": "Les Petites Épreuves"}, False),
        ({"cuvee": "Les Grandes Pierres"}, False),
        ({"cuvee": None}, False),
        ({"producer": "Domaine Imaginaire-Fictif & Fils"}, False),
        ({"cuvee": "Les Grandes Épreuves 2"}, False),
        ({"appellation_label": "Meursault Grand Cru"}, False),
        ({"cuvee": "Les Grandes Épreuves Κτήμα"}, False),  # a word the ontology's rule drops
        ({"classification": "Riserva"}, False),
        ({"classification": "Premier Cru"}, True),  # is said already
        ({"classification": "Grand Cru Classé en 1855"}, True),  # of the estate
        ({"sweetness": "sweet"}, False),
        ({"sweetness": "dry"}, True),
        ({"is_sparkling": True}, False),
        ({"grapes": ["Aligoté"]}, False),
        ({"grapes": ["Pinot Gris", "Aligoté"]}, False),  # each names one that the other does not
        ({"grapes": ["Chardonnay"]}, True),  # the main one
        ({"grapes": ["CHARDONNAY 60 %", "Pinot Blanc", "Pinot Gris"]}, True),
    ],
)
def test_a_wine_is_recognised_by_its_names_and_never_against_what_is_stated(change, same):
    traits = {"sweetness": "dry", "is_sparkling": False, "grapes": ["Chardonnay", "Pinot Gris"]}
    known = {"known": MEURSAULT | traits}
    identity = wines.identify(MEURSAULT | change, known)
    assert identity.known is same and (identity.wine_id == "known") is same and identity.why


# How grapes were told apart when the first wines were recorded. A name that the ontology has learnt since must neither
# split a wine on record nor join two.
@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Bordeaux-style Red Blend", "Meritage"),
        ("Cabernet Sauvignon-Merlot", "Meritage"),
        ("Meritage", "Red Meritage"),
        ("Cabernet Franc", "Franc"),
        ("Muscat", "Muscat d'Alexandrie"),
        ("Auxerrois", "Auxerrois Noir"),
        ("Counoise", "Counoise Noire"),
    ],
)
def test_a_wine_on_record_is_not_split_by_what_its_grapes_are_called(one, other):
    name = {"producer": "Domaine Fictif", "vintage": 2020}
    for first, second in ((one, other), (other, one)):
        identity = wines.identify(name | {"grapes": [second]}, {"recorded": name | {"grapes": [first]}})
        assert (identity.wine_id, identity.known) == ("recorded", True)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Sauvignon Blanc", "Sauvignon Bl"),
        ("Bordeaux-style White Blend", "Meritage"),
        ("Graciano", "Morrastel"),
        ("Moscatel", "Muscadel"),
    ],
)
def test_two_wines_on_record_stay_two_when_their_grapes_turn_out_to_be_one(one, other):
    name = {"producer": "Domaine Fictif", "vintage": 2020}
    first, second = (name | {"grapes": [grape]} for grape in (one, other))
    known = {"domaine-fictif-2020": first, "domaine-fictif-2020-other": second}
    assert [wines.identify(wine, known).wine_id for wine in (first, second)] == list(known)
    # With only one of them on record, the other name is of that wine.
    assert wines.identify(second, {"recorded": first}).known
    assert wines.identify(first, {"recorded": second}).known


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ({"producer": "Verdini"}, {"producer": "La Verdina"}),
        (
            {"producer": "Domaine Fictif", "cuvee": "Λευκός"},
            {"producer": "Domaine Fictif", "cuvee": "Ερυθρός"},
        ),
        (
            {"producer": "A", "appellation_label": "Juliénas"},
            {"producer": "A", "appellation_label": "Saint-Julien"},
        ),
    ],
)
def test_names_that_are_only_alike_are_two_wines(one, other):
    assert not wines.same_wine(one | {"vintage": 2020}, other | {"vintage": 2020})


def test_a_name_written_as_one_word_is_the_same_name():
    one, other = (
        {"producer": name, "vintage": 2020} for name in ("Clos du Mont Fictif", "Clos du Montfictif")
    )
    assert wines.same_wine(one, other)


def test_red_and_white_of_one_name_are_two_wines(lake):
    red = cellar.add_bottle(
        lake, producer="Clos Fictif", vintage=2020, appellation_label="Lirac", colour="red"
    )
    white = cellar.add_bottle(
        lake, producer="Clos Fictif", vintage=2020, appellation_label="Lirac", colour="white"
    )
    again = cellar.add_bottle(
        lake, producer="Clos Fictif", vintage=2020, appellation_label="Lirac Blanc", colour="white"
    )
    ids = [r["wines"][0]["wine_id"] for r in (red, white, again)]
    assert ids == [
        "clos-fictif-lirac-2020",
        "clos-fictif-lirac-2020-white",
        "clos-fictif-lirac-2020-white",
    ]


@pytest.mark.parametrize(
    ("one", "other", "apart"),
    [
        ({"sweetness": "dry"}, {"sweetness": "sweet"}, "-sweet"),
        ({"is_sparkling": True}, {"is_sparkling": False}, "-still"),
        ({"grapes": ["Barbera"]}, {"grapes": ["Pinot Noir", "Barbera d'Asti"]}, None),
        ({"grapes": ["Barbera"]}, {"grapes": ["Pinot Noir"]}, "-pinot-noir"),
        ({}, {"classification": "Riserva"}, "riserva-2020"),
        ({"classification": "Crianza"}, {"classification": "Gran Reserva"}, "gran-reserva-2020"),
        ({"colour": "white", "sweetness": "dry"}, {"colour": "white", "sweetness": "off_dry"}, "-off-dry"),
    ],
)
def test_wines_that_differ_in_what_is_stated_stay_apart_and_have_ids_that_say_how(lake, one, other, apart):
    name = {"producer": "Domaine Fictif", "vintage": 2020}
    first = cellar.add_bottle(lake, **name, **one, peak_end=2026)
    second = cellar.add_bottle(lake, **name, **other, peak_end=2050)
    ids = [r["wines"][0]["wine_id"] for r in (first, second)]
    assert (ids[0] != ids[1]) is (apart is not None) and ids[1].endswith(apart or ids[0])
    if apart:
        assert facts(lake, first["bottle_id"])["peak_end"] == 2026
        again = cellar.add_bottle(lake, **name, **other)["wines"][0]
        assert again["wine_id"] == ids[1] and again["on_record_before"]


def test_a_third_wine_of_the_same_names_gets_an_id_of_its_own(lake):
    name = {"producer": "Domaine Fictif", "vintage": 2020}
    traits = [
        {"sweetness": "dry", "colour": "white"},
        {"sweetness": "sweet", "colour": "white"},
        {"sweetness": "sweet", "colour": "white", "is_sparkling": True},
        {"sweetness": "sweet", "colour": "white", "is_sparkling": False, "grapes": ["Chenin Blanc"]},
    ]
    ids = [cellar.add_bottle(lake, **name, **t)["wines"][0]["wine_id"] for t in traits]
    assert ids[:2] == ["domaine-fictif-2020", "domaine-fictif-2020-sweet"]
    assert ids[2] == ids[1], "nobody had said whether the sweet one is sparkling"
    assert ids[3] == "domaine-fictif-2020-sweet-still"


def test_a_label_may_be_of_a_wine_that_is_spelled_a_little_otherwise():
    wine = MEURSAULT | {"colour": "white"}
    for label, may_be in [
        (MEURSAULT | {"producer": "Domaine Imagineire et Fis"}, True),
        (MEURSAULT | {"producer": "Imaginaire", "vintage": None, "cuvee": None}, True),
        ({"cuvee": "Grandes Épreuves Vieilles Vignes"}, True),
        ({"vintage": 2020}, False),  # no name on it
        (MEURSAULT | {"producer": "Domaine Fictif"}, False),
        (MEURSAULT | {"vintage": 2021}, False),
        (MEURSAULT | {"colour": "red"}, False),
    ]:
        assert wines.may_be(label, wine) is may_be, label


# --- by hand --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"producer": " "}, "producer"),
        ({"shelf": "top"}, "shelf"),
        ({"storage_unit": "garage"}, "storage_unit"),
        ({"price": -1}, "purchase_price_usd"),
        ({"vintage": settings.utcnow().year + 1}, "vintage"),
        ({"vintage": 1900}, "vintage"),
        ({"is_nv": True}, "one of the three"),
        ({"no_year_on_label": True}, "one of the three"),
        ({"purchase_date": date.today() + timedelta(days=9)}, "future"),
        ({"purchase_date": "2026-01-01"}, "purchase_date"),
        ({"purchase_date": datetime(2026, 1, 1, 10)}, "must be a date written YYYY-MM-DD, not datetime"),
        ({"purchase_date": date(2019, 1, 1)}, "before the vintage"),
        ({"price": 1, "purchase_price_usd": 1}, "are the same"),
        ({"soil": "clay_limstone"}, "soil must be one of"),
        ({"serve_temp_min_c": 14, "serve_temp_max_c": 12}, "no less than 14"),
        ({"serve_temp_max_c": "55 °C"}, "at most 30"),
        ({"storage_temp_c": 52}, "storage_temp_c: Is that 52 °C or 52 °F, which is 11.1 °C"),
        ({"peak_start": 2019}, "before the vintage"),
    ],
)
def test_a_wrong_value_is_refused_and_nothing_is_written(lake, fields, said):
    with pytest.raises(ValueError, match=said):
        cellar.add_bottle(lake, **WINE | fields)
    assert not any(lines(lake).values())


@pytest.mark.parametrize(
    ("role", "options", "said"),
    [
        ("selfie", {}, "photo_role"),
        ("front_label", {"storage_unit": "garage"}, "storage_unit"),
        ("front_label", {"bottle_id": "unknown"}, "no bottle"),
        ("haul_group", {"bottle_id": "unknown"}, "bottle_id"),
        ("shelf_scan", {"bottle_id": "unknown"}, "bottle_id"),
    ],
)
def test_a_photo_with_a_wrong_detail_is_refused_before_it_is_read(lake, role, options, said):
    reader = Reader(WINE)
    with pytest.raises(ValueError, match=said):
        ingest(lake, picture(), role, extractor=reader, **options)
    assert reader.calls == 0 and not any(lines(lake).values()) and not (lake.root / "blobs").exists()


def test_a_bottle_is_placed_moved_and_priced(lake):
    bottle_id = add(lake)
    cellar.update_bottle(lake, bottle_id, storage_unit="basement_fridge_1", rack_slot="A1", storage_temp_c=8)
    result = cellar.update_bottle(
        lake, bottle_id, price=12.5, provenance_risk="retail_warm_shelf", note="receipt"
    )
    state = result["state"]
    assert (state["rack_slot"], state["storage_temp_c"], state["purchase_price_usd"]) == ("A1", 8, 12.5)
    assert state["provenance_risk"] == "retail_warm_shelf" and result["previous_wine_id"] is None
    moved = cellar.update_bottle(lake, bottle_id, storage_unit="walk_in_cellar")["state"]
    assert (moved["rack_slot"], moved["storage_temp_c"]) == (None, 11.0), "those were of the other fridge"
    kinds = [e["event_type"] for e in lake.rows("raw_bottle_events")]
    assert kinds == ["acquired", "moved", "corrected", "moved"]


def test_a_corrected_vintage_makes_it_another_wine_and_leaves_the_old_one(lake):
    bottle_id, twin = add(lake, abv=12.5, peak_end=2030), add(lake)
    old = facts(lake, twin)
    result = cellar.update_bottle(lake, bottle_id, vintage=2019)
    assert result["wine_id"].endswith("-2019") and result["previous_wine_id"].endswith("-2020")
    known = facts(lake, bottle_id)
    assert (known["vintage"], known["producer"], known["abv"]) == (2019, WINE["producer"], 12.5)
    assert "peak_end" not in known, "it was stated for the other vintage"
    assert facts(lake, twin) == old
    back = cellar.update_bottle(lake, bottle_id, vintage=2020)
    assert back["wine_id"] == result["previous_wine_id"]


def test_a_corrected_name_is_corrected_on_the_wine(lake):
    bottle_id = ingest(lake, picture(), "front_label", extractor=Reader(WINE))["bottle_ids"][0]
    twin = add(lake)
    result = cellar.update_bottle(lake, bottle_id, producer="Domaine Réel")
    assert result["previous_wine_id"] is None and facts(lake, twin)["producer"] == "Domaine Réel"
    assert "1 more" in " ".join(result["messages"])


def test_a_corrected_name_of_another_wine_on_record_moves_the_bottle_to_it(lake):
    misread, right = add(lake, producer="Domaine Imagerie"), add(lake)
    result = cellar.update_bottle(lake, misread, producer="Domaine Imaginaire")
    assert result["wine_id"] == cellar.bottle_state(lake, right)["wine_id"]


def test_one_more_bottle_by_hand_is_added_as_told_and_names_what_is_here(lake):
    first = send(lake, WINE, role="front_label")["bottle_ids"][0]
    second = cellar.add_bottle(lake, **WINE, abv=13.0)
    assert len(cellar.bottles(lake)) == 2 and first in " ".join(second["messages"])
    third = cellar.add_bottle(lake, **WINE | {"producer": "Dom. Imaginaire"}, abv=12.5)
    assert "abv was 13.0 and is now 12.5" in " ".join(third["messages"])
    assert facts(lake, first)["producer"] == WINE["producer"]


# --- one bottle of another wine -------------------------------------------------------------------------------------


def test_one_bottle_moves_to_a_wine_of_its_own_and_the_others_stay(lake):
    bottle_id, twin = add(lake, colour="white", abv=13, peak_end=2030), add(lake)
    before = facts(lake, twin)
    result = cellar.move_to_wine(lake, bottle_id, classification="Riserva", peak_end=2040)
    assert result["wine_id"] == "domaine-imaginaire-les-tests-meursault-riserva-2020"
    assert result["previous_wine_id"] == "domaine-imaginaire-les-tests-meursault-2020"
    assert result["state"]["wine_id"] == result["wine_id"] and "not taken along" in result["messages"][0]
    assert facts(lake, bottle_id) == WINE | {
        "classification": "Riserva", "colour": "white", "is_nv": False, "peak_end": 2040,
    }  # fmt: skip
    assert facts(lake, twin) == before
    back = cellar.move_to_wine(lake, bottle_id, wine_id=result["previous_wine_id"])
    assert back["state"]["wine_id"] == result["previous_wine_id"] and facts(lake, bottle_id) == before


def test_two_wines_nobody_had_told_apart_are_parted_by_saying_what_one_is(lake):
    name = {"producer": "Domaine Fictif", "appellation_label": "Vouvray", "vintage": 2020}
    one, two = (cellar.add_bottle(lake, **name)["bottle_id"] for _ in range(2))
    moved = cellar.move_to_wine(lake, two, sweetness="sweet")
    assert moved["wine_id"] == "domaine-fictif-vouvray-2020-sweet"
    third = cellar.add_bottle(lake, **name)["bottle_id"]
    assert cellar.move_to_wine(lake, third, sweetness="sweet")["wine_id"] == moved["wine_id"]
    assert "sweetness" not in facts(lake, one)


def test_a_bottle_moved_to_another_producer_takes_nothing_along(lake):
    bottle_id = add(lake, colour="white")
    cellar.move_to_wine(lake, bottle_id, producer="Mas Inventé", vintage=2019)
    assert facts(lake, bottle_id) == {"producer": "Mas Inventé", "vintage": 2019, "is_nv": False}


@pytest.mark.parametrize(
    ("options", "said"),
    [
        ({}, "one of the two"),
        ({"wine_id": "domaine-imaginaire-les-tests-meursault-2019", "colour": "red"}, "one of the two"),
        ({"wine_id": "unknown"}, "no wine 'unknown'"),
        ({"wine_id": "domaine-imaginaire-les-tests-meursault-2020"}, "as this wine already"),
        ({"colour": "white"}, "does not set the bottle's wine apart"),
        ({"abv": 13.0}, "does not set the bottle's wine apart"),
        ({"cuvee": "LES TESTS"}, "does not set the bottle's wine apart"),
        ({"price": 3}, "about the bottle"),
        ({"vintage": 2022}, "before the vintage 2022"),
        ({"colour": "blue"}, "must be one of"),
    ],
)
def test_a_move_that_cannot_be_is_refused_and_nothing_is_written(lake, options, said):
    bottle_id = add(lake, colour="white", purchase_date=date(2021, 6, 1))
    add(lake, vintage=2019)
    before = lines(lake)
    with pytest.raises(ValueError, match=said):
        cellar.move_to_wine(lake, bottle_id, **options)
    with pytest.raises(ValueError, match="no bottle"):
        cellar.move_to_wine(lake, "unknown", colour="red")
    assert lines(lake) == before


def test_a_wine_without_vintage_can_be_said_to_be_non_vintage_and_back(lake):
    bottle_id = add(lake, vintage=None)
    assert cellar.update_bottle(lake, bottle_id, is_nv=True)["wine_id"].endswith("-nv")
    assert cellar.update_bottle(lake, bottle_id, is_nv=False)["wine_id"].endswith("-undated")
    assert cellar.update_bottle(lake, bottle_id, vintage=2018)["wine_id"].endswith("-2018")
    assert facts(lake, bottle_id)["is_nv"] is False


def test_an_update_that_cannot_be_is_refused(lake):
    bottle_id = add(lake)
    for bad in (
        {},
        {"price": None},
        {"colour": "blue"},
        {"vintage": 3000},
        {"purchase_date": date(2019, 1, 1)},
    ):
        with pytest.raises(ValueError):
            cellar.update_bottle(lake, bottle_id, **bad)
    with pytest.raises(ValueError, match="no bottle"):
        cellar.update_bottle(lake, str(uuid.uuid4()), price=1)
    cellar.log_tasting(lake, bottle_id, "gifted")
    with pytest.raises(ValueError, match="gifted"):
        cellar.update_bottle(lake, bottle_id, storage_unit="walk_in_cellar")
    assert cellar.update_bottle(lake, bottle_id, price=1)["state"]["status"] == "gifted"


# --- opened and drunk -----------------------------------------------------------------------------------------------


def test_opened_then_consumed_with_notes(lake):
    bottle_id = add(lake)
    opened = cellar.log_tasting(lake, bottle_id, "opened", score=8, photo=picture())
    cellar.log_tasting(lake, bottle_id, "consumed", notes="Better the next day.", would_rebuy=False)
    state = cellar.bottle_state(lake, bottle_id)
    first, second = lake.rows("raw_tasting_notes")
    assert state["status"] == "consumed" and opened["note_id"] == first["note_id"]
    assert first["opened_at"] == second["opened_at"] == state["opened_at"]
    assert first["personal_score_10"] == 8 and second["would_rebuy"] is False
    [photo] = lake.rows("raw_bottle_photos")
    assert first["photo_sha256"] == photo["photo_sha256"] and photo["photo_role"] == "pour_color"
    assert photo["extraction_status"] == "skipped"
    for status in ("opened", "consumed", "gifted", "corked", "flawed_premox", "flawed_other"):
        with pytest.raises(ValueError, match="consumed"):
            cellar.log_tasting(lake, bottle_id, status)


@pytest.mark.parametrize("fault", ["corked", "flawed_premox", "flawed_other"])
def test_a_faulty_bottle_is_gone_and_what_was_wrong_is_noted(lake, fault):
    bottle_id, other = add(lake), add(lake)
    answer = cellar.log_tasting(lake, bottle_id, fault, notes="Wet cardboard.")
    states = cellar.bottles(lake)
    assert (states[bottle_id]["status"], states[other]["status"]) == (fault, "in_cellar")
    [note] = lake.rows("raw_tasting_notes")
    assert (note["note_id"], note["note_text"]) == (answer["note_id"], "Wet cardboard.")
    with pytest.raises(ValueError, match=r"already gone: found (corked|faulty)"):
        cellar.log_tasting(lake, bottle_id, fault, notes="It was awful.")


@pytest.mark.parametrize(("first", "then"), [("consumed", "corked"), ("flawed_premox", "consumed")])
def test_a_bottle_that_ended_otherwise_is_put_right_when_asked_to(lake, first, then):
    bottle_id = add(lake)
    drunk = cellar.log_tasting(lake, bottle_id, first, notes="Dull.", occurred_at=date(2026, 5, 1))
    with pytest.raises(ValueError, match="already gone.*`instead` puts it right"):
        cellar.log_tasting(lake, bottle_id, then)
    with pytest.raises(ValueError, match="and not on 2026-05-09.*leave the day out"):
        cellar.log_tasting(lake, bottle_id, then, occurred_at=date(2026, 5, 9), instead=True)
    answer = cellar.log_tasting(lake, bottle_id, then, notes="By the way.", instead=True)
    state = cellar.bottle_state(lake, bottle_id)
    assert (answer["event_id"], state["status"]) == (drunk["event_id"], then), "one end, said anew"
    assert settings.day_of(state["status_since"]) == date(2026, 5, 1), "the day stays"
    notes = wines.latest(lake, "raw_tasting_notes").values()
    assert {n["note_text"]: settings.day_of(n["opened_at"]) for n in notes} == {
        "Dull.": date(2026, 5, 1),
        "By the way.": date(2026, 5, 1),
    }


def test_the_day_can_come_with_the_word_that_it_was_corked(lake):
    bottle_id = add(lake)
    cellar.log_tasting(lake, bottle_id, "consumed", notes="Dull.")
    cellar.log_tasting(lake, bottle_id, "corked", occurred_at=settings.today(), instead=True)
    state, [note] = cellar.bottle_state(lake, bottle_id), wines.latest(lake, "raw_tasting_notes").values()
    assert state["status"] == "corked" and state["status_since"] == note["opened_at"] is not None


@pytest.mark.parametrize("given", ["in_cellar", "opened", "gifted"])
def test_only_a_bottle_that_was_drunk_or_faulty_ended_otherwise(lake, given):
    bottle_id = add(lake)
    if given != "in_cellar":
        cellar.log_tasting(lake, bottle_id, given)
    if given == "gifted":
        with pytest.raises(ValueError, match="already gone: given away, nobody said when.$"):
            cellar.log_tasting(lake, bottle_id, "corked", instead=True)
    else:
        cellar.log_tasting(lake, bottle_id, "corked", instead=True)
    kinds = [e["event_type"] for e in wines.latest(lake, "raw_bottle_events").values()]
    assert (
        kinds[0] == "acquired"
        and kinds[1:]
        == {
            "in_cellar": ["corked"],
            "opened": ["opened", "corked"],
            "gifted": ["gifted"],
        }[given]
    ), "a line of its own, and nothing in place of another"


def test_without_a_word_on_the_taste_there_is_no_note(lake):
    result = cellar.log_tasting(lake, add(lake), "flawed_premox", notes="  ")
    assert result["note_id"] is None and lines(lake)["raw_tasting_notes"] == 0


def test_an_open_bottle_is_not_opened_again_but_takes_a_note(lake):
    bottle_id = add(lake)
    cellar.log_tasting(lake, bottle_id, "opened")
    with pytest.raises(ValueError, match="already open"):
        cellar.log_tasting(lake, bottle_id, "opened")
    result = cellar.log_tasting(lake, bottle_id, "opened", acidity=4)
    assert result["event_id"] is None and result["note_id"]
    assert [e["event_type"] for e in lake.rows("raw_bottle_events")] == ["acquired", "opened"]


def test_a_tasting_that_cannot_be_is_refused_and_nothing_is_written(lake):
    bottle_id = add(lake, purchase_date=settings.utcnow().date())
    before = lines(lake)
    for status, options in [
        ("drunk", {}),
        ("consumed", {"score": 11}),
        ("consumed", {"acidity": -1}),
        ("consumed", {"photo": b"no image"}),
        ("consumed", {"score": 11, "photo": picture()}),
        ("consumed", {"occurred_at": ago(days=-1)}),
        ("consumed", {"occurred_at": ago(days=2)}),  # before the bottle was bought
        ("consumed", {"occurred_at": "last summer"}),
    ]:
        with pytest.raises(ValueError):
            cellar.log_tasting(lake, bottle_id, status, **options)
    with pytest.raises(ValueError, match="no bottle"):
        cellar.log_tasting(lake, "unknown", "opened")
    assert lines(lake) == before and not (lake.root / "blobs").exists()


def test_a_tasting_can_be_logged_later_in_the_owners_time_zone(lake):
    bottle_id = add(lake, purchase_date=ago(days=30).date())
    evening = ago(days=2).replace(microsecond=0)
    local = evening.replace(tzinfo=UTC).astimezone(timezone(timedelta(hours=-6)))
    cellar.log_tasting(lake, bottle_id, "opened", occurred_at=local)
    assert datetime.fromisoformat(cellar.bottle_state(lake, bottle_id)["opened_at"]) == evening


def test_the_state_follows_the_time_of_the_events_not_of_the_writing(lake):
    bottle_id = add(lake, purchase_date=ago(days=30).date())
    cellar.update_bottle(lake, bottle_id, storage_unit="walk_in_cellar")
    cellar.log_tasting(lake, bottle_id, "opened", occurred_at=ago(days=2))
    state = cellar.bottle_state(lake, bottle_id)
    assert (state["status"], state["storage_unit"]) == ("opened", "walk_in_cellar")
    assert cellar.bottle_state(lake, "unknown") is None
