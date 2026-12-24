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
    result = cellar.ingest_photo(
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
    assert state["storage_temp_c"] == contracts.load("raw_bottle_events").custom("default", "storage_temp_c")
    assert facts(lake, bottle_id) == WINE | {"abv": 12.5, "is_nv": False}
    [photo] = lake.rows("raw_bottle_photos")
    sha = result["photo_sha256"]
    assert photo["hf_blob_uri"].endswith(f"blobs/images/{sha[:2]}/{sha}.png")
    assert (lake.root / "blobs" / "images" / sha[:2] / f"{sha}.png").read_bytes() == picture()


def test_the_same_photo_again_changes_nothing(lake):
    reader = Reader(WINE)
    first = cellar.ingest_photo(lake, picture(), "front_label", extractor=reader)
    before = lines(lake)
    again = cellar.ingest_photo(lake, picture(), "front_label", price=5, extractor=reader)
    assert (
        again["already_here"]
        and again["bottle_ids"] == first["bottle_ids"]
        and again["read"] == first["read"]
    )
    assert reader.calls == 1 and lines(lake) == before


@pytest.mark.parametrize("status", ["failed", "skipped"])
def test_a_photo_that_was_not_read_is_read_when_it_comes_again(lake, status):
    first = cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(status=status))
    assert first["bottle_ids"] == [] and first["extraction_status"] == status
    assert cellar.ingest_photo(lake, picture(), "front_label")["already_here"], "there is nobody to read it"
    second = cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE))
    assert len(second["bottle_ids"]) == 1 and not second["already_here"]
    assert lines(lake)["raw_bottle_photos"] == 2
    third = cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(OTHER))
    assert third["bottle_ids"] == second["bottle_ids"]


@pytest.mark.parametrize("status", ["refused", "illegible"])
def test_a_refused_or_illegible_photo_is_not_read_again(lake, status):
    cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(status=status))
    reader = Reader(WINE)
    again = cellar.ingest_photo(lake, picture(), "front_label", extractor=reader)
    assert again["already_here"] and reader.calls == 0 and not again["bottle_ids"]


def test_a_photo_first_sent_under_the_wrong_role_can_be_sent_under_the_right_one(lake):
    reader = Reader(WINE, OTHER)
    assert cellar.ingest_photo(lake, picture(), "shelf_scan", extractor=reader)["bottle_ids"] == []
    assert len(cellar.ingest_photo(lake, picture(), "haul_group", extractor=reader)["bottle_ids"]) == 2
    before = lines(lake)["raw_bottle_events"]
    cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE))
    assert lines(lake)["raw_bottle_events"] == before, "its bottles are already here"


def test_a_reading_cut_off_before_its_bottle_was_written_is_finished_the_next_time(lake, monkeypatch):
    append = lake.append
    monkeypatch.setattr(
        lake, "append", lambda table, rows: append(table, [] if table == "raw_bottle_events" else rows)
    )
    cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE))
    monkeypatch.undo()
    assert cellar.bottles(lake) == {}
    assert len(cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE))["bottle_ids"]) == 1


def test_a_near_duplicate_is_flagged_and_still_taken_in(lake):
    first = cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE))
    out = io.BytesIO()
    Image.open(io.BytesIO(picture())).save(out, "JPEG", quality=70)
    second = cellar.ingest_photo(lake, out.getvalue(), "front_label", extractor=Reader(WINE))
    assert second["near_duplicate_of"] == first["photo_sha256"] and "same bottle" in " ".join(
        second["messages"]
    )
    assert len(cellar.bottles(lake)) == 2
    other = cellar.ingest_photo(lake, picture(1), "front_label", extractor=Reader(OTHER))
    assert other["near_duplicate_of"] is None


@pytest.mark.parametrize(
    ("labels", "said"),
    [([], "No producer"), ([{"vintage": 2020}], "No producer"), ([WINE, OTHER], "haul_group")],
)
def test_a_front_label_without_one_producer_adds_no_bottle_and_says_why(lake, labels, said):
    result = cellar.ingest_photo(lake, picture(), "front_label", price=9, extractor=Reader(*labels))
    assert result["bottle_ids"] == [] and lines(lake)["raw_bottle_events"] == 0
    assert said in " ".join(result["messages"]) and "price" in " ".join(result["messages"])
    assert lines(lake)["raw_bottle_photos"] == 1


@pytest.mark.parametrize("year", [1812, 1949, settings.utcnow().year + 1])
def test_a_year_that_cannot_be_the_vintage_is_left_out(lake, year):
    result = cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE | {"vintage": year}))
    assert result["wines"][0]["wine_id"].endswith("-undated") and str(year) in " ".join(result["messages"])
    assert result["read"]["labels"][0]["vintage"] == year, "the reading itself is kept"


def test_a_bottle_already_here_without_a_photo_is_pointed_out(lake):
    bottle_id = add(lake)
    result = cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE))
    assert bottle_id in " ".join(result["messages"]) and len(cellar.bottles(lake)) == 2


# --- a photo of a bottle that is here -------------------------------------------------------------------------------


def test_a_photo_of_a_known_bottle_adds_what_was_not_on_record(lake):
    bottle_id = add(lake)
    label = {"producer": "SCEA Domaine Imaginaire", "importer": "An Importer", "abv": 13.0}
    result = cellar.ingest_photo(
        lake,
        picture(),
        "back_label",
        bottle_id=bottle_id,
        storage_unit="walk_in_cellar",
        extractor=Reader(label),
    )
    assert result["bottle_ids"] == [bottle_id] and len(cellar.bottles(lake)) == 1
    state = cellar.bottle_state(lake, bottle_id)
    assert (state["photo_sha256"], state["storage_unit"]) == (result["photo_sha256"], "walk_in_cellar")
    known = facts(lake, bottle_id)
    assert known["producer"] == "Domaine Imaginaire" and known["importer"] == "An Importer"


@pytest.mark.parametrize(
    "label", [OTHER, WINE | {"vintage": 2019}, WINE | {"cuvee": "Les Autres"}, WINE | {"colour": "red"}]
)
def test_a_label_that_contradicts_the_bottle_changes_nothing_about_the_wine(lake, label):
    bottle_id = add(lake, colour="white")
    before = facts(lake, bottle_id)
    result = cellar.ingest_photo(
        lake, picture(), "front_label", bottle_id=bottle_id, extractor=Reader(label | {"abv": 9})
    )
    assert facts(lake, bottle_id) == before and "Nothing about the wine" in " ".join(result["messages"])
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == result["photo_sha256"]


def test_a_vintage_read_later_identifies_an_undated_bottle(lake):
    bottle_id = add(lake, vintage=None, grapes=["Chardonnay"], peak_end=2030)
    assert cellar.bottle_state(lake, bottle_id)["wine_id"].endswith("-undated")
    cellar.ingest_photo(
        lake, picture(), "back_label", bottle_id=bottle_id, extractor=Reader({"vintage": 2020})
    )
    assert cellar.bottle_state(lake, bottle_id)["wine_id"] == "domaine-imaginaire-les-tests-meursault-2020"
    known = facts(lake, bottle_id)
    assert (known["vintage"], known["grapes"], known["peak_end"]) == (2020, ["Chardonnay"], 2030)
    assert {r["source"] for r in lake.rows("raw_wine_records") if r["wine_id"].endswith("2020")} == {
        "owner",
        "extraction",
    }


def test_a_back_label_finds_the_only_bottle_it_can_be_of(lake):
    bottle_id = add(lake)
    add(lake, vintage=2019)
    cellar.add_bottle(lake, **OTHER)
    label = {"producer": "Dom. Imaginaire", "vintage": 2020, "importer": "An Importer"}
    result = cellar.ingest_photo(lake, picture(), "back_label", extractor=Reader(label))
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
    result = cellar.ingest_photo(lake, picture(), "back_label", extractor=Reader(label | {"abv": 12}))
    assert result["bottle_ids"] == [] and len(result["candidates"]) == candidates
    assert cellar.bottle_state(lake, first)["photo_sha256"] is None

    reader = Reader()
    linked = cellar.ingest_photo(lake, picture(), "back_label", bottle_id=first, extractor=reader)
    assert linked["bottle_ids"] == [first] and reader.calls == 0, "linked from the reading that is here"
    assert cellar.bottle_state(lake, first)["photo_sha256"] == result["photo_sha256"]
    assert facts(lake, first).get("abv") == (None if label.get("vintage") == 2011 else 12)


def test_a_glass_is_linked_only_to_a_stated_bottle(lake):
    bottle_id = add(lake)
    loose = cellar.ingest_photo(lake, picture(), "pour_color", extractor=Reader(hue="gold"))
    assert loose["bottle_ids"] == [] and "bottle_id" in " ".join(loose["messages"])
    linked = cellar.ingest_photo(
        lake, picture(1), "pour_color", bottle_id=bottle_id, extractor=Reader(hue="gold")
    )
    assert linked["bottle_ids"] == [bottle_id] and linked["read"]["pour_hue"] == "gold"


# --- several bottles ------------------------------------------------------------------------------------------------


def test_a_group_photo_adds_a_bottle_per_label_and_leaves_the_price_to_the_owner(lake):
    result = cellar.ingest_photo(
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
    result = cellar.ingest_photo(lake, picture(), "haul_group", price=20, extractor=Reader(WINE))
    assert cellar.bottle_state(lake, result["bottle_ids"][0])["purchase_price_usd"] == 20


def test_a_shelf_adds_no_bottle_and_no_wine(lake):
    result = cellar.ingest_photo(lake, picture(), "shelf_scan", extractor=Reader(WINE, OTHER))
    assert result["bottle_ids"] == [] and len(result["read"]["labels"]) == 2
    assert "adds no bottle" in " ".join(result["messages"])
    assert lines(lake)["raw_wine_records"] == lines(lake)["raw_bottle_events"] == 0


# --- barcodes -------------------------------------------------------------------------------------------------------


def test_a_barcode_is_looked_up_once_and_fills_gaps_only(lake, no_network):
    reader = Reader(WINE | {"barcode": "4006381333931", "abv": 12.5})
    first = cellar.ingest_photo(lake, picture(), "front_label", extractor=reader)
    cellar.ingest_photo(lake, picture(1), "front_label", extractor=reader)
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
    result = cellar.ingest_photo(
        lake, picture(), "front_label", extractor=Reader(WINE | {"barcode": "4006381333931"})
    )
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
    ],
)
def test_a_wine_is_recognised_by_its_names_and_never_across_vintages(change, same):
    known = {"known": MEURSAULT}
    identity = wines.identify(MEURSAULT | change, known)
    assert identity.known is same and (identity.wine_id == "known") is same and identity.why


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
        ({"is_nv": True}, "not both"),
        ({"purchase_date": date.today() + timedelta(days=9)}, "future"),
        ({"purchase_date": "2026-01-01"}, "purchase_date"),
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
        cellar.ingest_photo(lake, picture(), role, extractor=reader, **options)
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
    bottle_id = cellar.ingest_photo(lake, picture(), "front_label", extractor=Reader(WINE))["bottle_ids"][0]
    twin = add(lake)
    result = cellar.update_bottle(lake, bottle_id, producer="Domaine Réel")
    assert result["previous_wine_id"] is None and facts(lake, twin)["producer"] == "Domaine Réel"
    assert "1 more" in " ".join(result["messages"])


def test_a_corrected_name_of_another_wine_on_record_moves_the_bottle_to_it(lake):
    misread, right = add(lake, producer="Domaine Imagerie"), add(lake)
    result = cellar.update_bottle(lake, misread, producer="Domaine Imaginaire")
    assert result["wine_id"] == cellar.bottle_state(lake, right)["wine_id"]


def test_a_wine_without_vintage_can_be_said_to_be_non_vintage_and_back(lake):
    bottle_id = add(lake, vintage=None)
    assert cellar.update_bottle(lake, bottle_id, is_nv=True)["wine_id"].endswith("-nv")
    assert cellar.update_bottle(lake, bottle_id, is_nv=False)["wine_id"].endswith("-undated")
    assert cellar.update_bottle(lake, bottle_id, vintage=2018)["wine_id"].endswith("-2018")
    assert facts(lake, bottle_id)["is_nv"] is False


def test_an_update_that_cannot_be_is_refused(lake):
    bottle_id = add(lake)
    for bad in ({}, {"price": None}, {"colour": "blue"}, {"vintage": 3000}):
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
    for status in ("opened", "consumed", "gifted", "flawed_premox"):
        with pytest.raises(ValueError, match="consumed"):
            cellar.log_tasting(lake, bottle_id, status)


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
    bottle_id = add(lake)
    before = lines(lake)
    for status, options in [
        ("drunk", {}),
        ("consumed", {"score": 11}),
        ("consumed", {"acidity": -1}),
        ("consumed", {"photo": b"no image"}),
        ("consumed", {"score": 11, "photo": picture()}),
        ("consumed", {"occurred_at": ago(days=-1)}),
        ("consumed", {"occurred_at": ago(days=1)}),  # before the bottle came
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


# --- the seed -------------------------------------------------------------------------------------------------------


EXAMPLE = settings.ROOT / "seeds" / "example.yaml"


def test_a_seed_file_adds_its_bottles_once(lake):
    first = cellar.seed(lake, EXAMPLE)
    assert first["added"] == 3 and len(set(first["bottle_ids"])) == 3
    cellar.update_bottle(lake, first["bottle_ids"][0], storage_unit="basement_fridge_1")
    before = lines(lake)
    again = cellar.seed(lake, EXAMPLE)
    assert again == {"added": 0, "already_there": 3, "bottle_ids": first["bottle_ids"]}
    assert lines(lake) == before
    assert cellar.bottle_state(lake, first["bottle_ids"][0])["storage_unit"] == "basement_fridge_1"


def test_the_seed_states_what_the_file_does_and_nothing_else(lake):
    ids = cellar.seed(lake, EXAMPLE)["bottle_ids"]
    chablis, barolo, bordeaux = (facts(lake, i) for i in ids)
    assert (chablis["acidity"], chablis["body"], chablis["peak_end"], chablis["soil"]) == (
        5,
        2.5,
        2040,
        "kimmeridgian_limestone",
    )
    assert (barolo["importer"], barolo["vintage"]) == ("Example Imports", 2018)
    assert "warm shop" in barolo["window_override_reason"] and "peak_end" not in barolo
    assert "vintage" not in bordeaux and "is_nv" not in bordeaux
    first, second, third = (cellar.bottle_state(lake, i) for i in ids)
    assert (first["purchase_price_usd"], first["merchant"]) == (30, "The Example Shop")
    assert first["acquired_at"].startswith("2026-01-15")
    assert [s["provenance_risk"] for s in (first, second, third)] == [None, "retail_warm_shelf", None]
    assert third["storage_unit"] is None and third["purchase_price_usd"] is None


def test_a_peak_that_ends_before_it_starts_is_refused_by_what_is_then_on_record(lake):
    bottle_id = add(lake, peak_start=2027, peak_end=2030)
    before = lines(lake)
    for years in ({"peak_start": 2031}, {"peak_end": 2026}, {"peak_start": 2032, "peak_end": 2031}):
        with pytest.raises(ValueError, match="cannot start in .* give both"):
            cellar.update_bottle(lake, bottle_id, **years)
    with pytest.raises(ValueError, match="peak_start must be at least 1950"):
        cellar.update_bottle(lake, bottle_id, peak_start=27)
    assert lines(lake) == before
    cellar.update_bottle(lake, bottle_id, peak_start=2031, peak_end=2035)
    assert (facts(lake, bottle_id)["peak_start"], facts(lake, bottle_id)["peak_end"]) == (2031, 2035)


def test_a_seed_file_with_a_mistake_names_the_entry_and_adds_nothing(lake, tmp_path):
    path = tmp_path / "mine.yaml"
    good = "bottles:\n  - {key: one, wine: {producer: A}}\n"
    for n, bad in enumerate(
        [
            "{key: two, wine: {vintage: 2020}}",
            "{key: two, wine: {producer: B, price: 3}}",
            "{key: two, wine: {producer: B, peak_start: 2031, peak_end: 2030}}",
        ]
    ):
        path = tmp_path / f"mine{n}.yaml"
        path.write_text(f"{good}  - {bad}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="two"):
            cellar.seed(lake, path)
    assert not any(lines(lake).values())
