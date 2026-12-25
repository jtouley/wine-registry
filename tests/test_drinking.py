"""What the wine on a photo is to the person: to keep, being drunk, had once, drunk elsewhere or only looked at."""

from contextlib import nullcontext
from datetime import datetime, timedelta

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.enrichment import openfoodfacts
from wine_registry.ingest import cellar, extract, orders, wines
from wine_registry.ingest.change import as_kept

RIDGE = {"producer": "Azienda Finta", "cuvee": "Il Crinale", "vintage": 2019}
SHORE = {"producer": "Quinta Fictícia", "vintage": 2021, "colour": "white"}
CHOICES = settings.config("extraction")["purpose"]["choices"]
EVENTS, NOTES = "raw_bottle_events", "raw_tasting_notes"
BOTTLE = "0b0e7c1c-0000-4000-8000-000000000001"


pytestmark = pytest.mark.usefixtures("no_lookups")


def tell(lake, *labels, role=None, unread=0, source=None, **said):
    """Send what was read on a photo, by itself unless `source` is given."""
    entries = [{"legibility": "clear"} | label for label in labels]
    role = role or ("front_label" if len(labels) == 1 else "haul_group")
    said = {"purpose": None, "reading": {"labels": entries, "unread_bottles": unread}} | said
    return cellar.ingest_photo(lake, source, role, **said)


def photo(tmp_path, colour="teal", taken=None):
    path, tags = tmp_path / f"{colour}.jpg", Image.Exif()
    if taken:
        tags.get_ifd(0x8769)[36867] = f"{taken:%Y:%m:%d %H:%M:%S}"
    Image.new("RGB", (30, 40), colour).save(path, exif=tags)
    return path


def rows(lake, table):
    return list(lake.rows(table))


def count(lake):
    return [len(rows(lake, table)) for table in contracts.names("raw")]


def results(answer):
    return [label["result"] for label in answer["labels"]]


def status(lake, bottle_id):
    return cellar.bottle_state(lake, bottle_id)["status"]


def logged(lake, bottle_id, status, **said):
    """The bottle after its tasting was logged."""
    cellar.log_tasting(lake, bottle_id, status, **said)
    return cellar.bottle_state(lake, bottle_id)


def there(lake, **fields):
    return cellar.add_bottle(lake, **fields)["bottle_id"]


# --- the question ---------------------------------------------------------------------------------------------------


def test_while_nobody_said_nothing_is_written_and_the_answer_is_the_question(lake, tmp_path):
    asked = tell(lake, RIDGE, SHORE, source=photo(tmp_path))
    assert count(lake) == [0] * len(count(lake)) and not (lake.root / "blobs").exists()
    assert asked["recorded"] is False and asked["read"]["labels"][0]["producer"] == "Azienda Finta"
    assert {c["purpose"]: c["means"] for c in asked["question"]["choices"]} == CHOICES
    assert asked["question"]["labels"] == [
        {"label": 1, "read": "2019 Azienda Finta Il Crinale"},
        {"label": 2, "read": "2021 Quinta Fictícia"},
    ]
    assert "looks open or empty" in asked["question"]["text"]


def test_a_reader_that_costs_money_is_not_asked_before_the_person_is(lake, tmp_path):
    class Costly:
        def read(self, *_):
            raise AssertionError("read before anybody said what for")

    asked = cellar.ingest_photo(lake, photo(tmp_path), "front_label", purpose=None, extractor=Costly())
    assert asked["question"]["labels"] == [] and asked["read"] is None


def test_a_photo_can_be_kept_unread_and_the_question_comes_with_its_reading(lake, tmp_path):
    stored = cellar.store_photo(lake, photo(tmp_path), "front_label")
    assert stored["extraction_status"] == "skipped" and cellar.bottles(lake) == {}
    sha, before = stored["photo_sha256"], count(lake)
    assert tell(lake, RIDGE, source=sha)["question"] and count(lake) == before
    assert results(tell(lake, RIDGE, source=sha, purpose="cellar")) == ["new_bottle"]
    assert cellar.store_photo(lake, photo(tmp_path), "front_label")["extraction_status"] == "read"


def test_naming_the_bottle_is_an_answer(lake):
    bottle_id = there(lake, **RIDGE)
    answer = tell(lake, {"importer": "Import"}, role="back_label", bottle_id=bottle_id)
    assert answer["question"] is None and results(answer) == ["bottle_here"]


@pytest.mark.parametrize(
    ("said", "problem"),
    [
        (
            {"purpose": "a gift"},
            "purpose must be one of cellar, drinking, elsewhere, past, looking, ordered, not a gift",
        ),
        ({"purpose": "cellar", "purpose_by_label": {2: "sold"}, "role": "haul_group"}, "not sold"),
        ({"purpose": "cellar", "purpose_by_label": {1: "drinking"}}, "for a photo of several bottles"),
        (
            {"purpose": "cellar", "purpose_by_label": {2: "elsewhere"}, "role": "haul_group"},
            "names label 2, and 1",
        ),
        ({"purpose": "elsewhere", "bottle_id": "here"}, "bottle_id is for a bottle of the cellar"),
        ({"purpose": "elsewhere", "role": "shelf_scan"}, "only looked at"),
        (
            {"purpose": "elsewhere", "price": 60, "merchant": "Osteria"},
            "merchant, purchase_price_usd: .*menu_price",
        ),
        ({"purpose": "elsewhere", "answers": {1: "here"}}, "no bottle of the cellar"),
        ({"purpose": "cellar", "tasting": {"score": 8}}, "its purpose is one of drinking, elsewhere, past"),
        ({"purpose": "past", "tasting": {"venue": "Osteria"}}, "for a wine drunk elsewhere"),
        ({"purpose": "drinking", "tasting": {"venue": "Osteria"}}, "for a wine drunk elsewhere"),
        ({"purpose": "elsewhere", "tasting": {"stars": 5}}, "Unknown: stars"),
        ({"purpose": "elsewhere", "tasting": {"score": 11}}, "personal_score_10"),
        (
            {"purpose": "elsewhere", "tasting": {"menu_price": 9, "menu_price_for": "magnum"}},
            "menu_price_for",
        ),
    ],
)
def test_what_does_not_go_together_is_refused_and_nothing_is_written(lake, said, problem):
    here = there(lake, **RIDGE)
    before = count(lake)
    said = said | {k: here for k in ("bottle_id",) if k in said}
    said |= {"answers": {1: here}} if "answers" in said else {}
    with pytest.raises(ValueError, match=problem):
        tell(lake, RIDGE, **said)
    assert count(lake) == before


# --- to keep --------------------------------------------------------------------------------------------------------


def test_a_bottle_to_keep_is_added_or_found(lake):
    assert results(tell(lake, RIDGE, purpose="cellar")) == ["new_bottle"]
    assert results(tell(lake, RIDGE, purpose="cellar")) == ["question"]
    assert len(cellar.bottles(lake)) == 1 and rows(lake, NOTES) == []


# --- being drunk ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("finished", "then"), [(False, "opened"), (True, "consumed")])
def test_the_only_bottle_it_can_be_is_opened(lake, tmp_path, finished, then):
    bottle_id, other = there(lake, **RIDGE), there(lake, **SHORE)
    said = {"purpose": "drinking", "tasting": {"score": 9, "finished": finished}, "source": photo(tmp_path)}
    answer = tell(lake, RIDGE, **said)
    assert results(answer) == [then] and answer["bottle_ids"] == [bottle_id]
    assert (status(lake, bottle_id), status(lake, other)) == (then, "in_cellar")
    assert cellar.bottle_state(lake, bottle_id)["photo_sha256"] == answer["photo_sha256"]
    [note] = rows(lake, NOTES)
    assert (note["note_id"], note["bottle_id"], note["wine_id"]) == (answer["note_ids"][0], bottle_id, None)
    before = count(lake)
    if not finished:
        assert "was opened already" in " ".join(tell(lake, RIDGE, **said)["messages"])
        assert count(lake) == before, "the same photo again adds nothing"


def test_which_of_several_bottles_is_open_is_asked(lake):
    first, second = there(lake, **RIDGE), there(lake, **RIDGE)
    asked = tell(lake, RIDGE, purpose="drinking")
    assert results(asked) == ["question"] and len(asked["open_labels"][0]["candidates"]) == 2
    tell(lake, RIDGE, purpose="drinking", answers={1: second})
    assert (status(lake, first), status(lake, second)) == ("in_cellar", "opened")


def test_a_bottle_that_never_was_in_the_cellar_does_not_get_into_it(lake):
    kept = there(lake, **RIDGE)
    answer = tell(lake, SHORE, purpose="drinking", tasting={"score": 8})
    assert results(answer) == ["drunk"] and list(cellar.bottles(lake)) == [kept]
    another = tell(lake, RIDGE, purpose="drinking", answers={1: cellar.ANOTHER})
    assert results(another) == ["drunk"] and status(lake, kept) == "in_cellar"


def test_a_photo_of_a_bottle_to_keep_can_come_back_when_it_is_opened(lake, tmp_path):
    source = photo(tmp_path)
    [bottle_id] = tell(lake, RIDGE, purpose="cellar", source=source)["bottle_ids"]
    assert results(tell(lake, RIDGE, purpose="drinking", source=source)) == ["question"]
    opened = tell(lake, RIDGE, purpose="drinking", source=source, answers={1: bottle_id})
    assert results(opened) == ["opened"]
    assert status(lake, bottle_id) == "opened" and len(cellar.bottles(lake)) == 1


# --- drunk elsewhere ------------------------------------------------------------------------------------------------


def test_a_wine_drunk_elsewhere_is_recorded_without_a_bottle(lake, tmp_path):
    there(lake, **RIDGE)
    evening = settings.utcnow().replace(microsecond=0) - timedelta(days=3)
    meal = {"venue": "Trattoria Immaginaria", "menu_price": 14, "menu_price_for": "glass", "notes": "Salty."}
    said = {"purpose": "elsewhere", "tasting": meal, "source": photo(tmp_path, taken=evening)}
    answer = tell(lake, RIDGE, **said)
    assert results(answer) == ["drunk"] and answer["labels"][0]["on_record_before"] is True
    [note] = rows(lake, NOTES)
    assert (note["bottle_id"], note["wine_id"]) == (None, answer["wines"][0]["wine_id"])
    assert note["photo_sha256"] == answer["photo_sha256"] and note["venue"] == "Trattoria Immaginaria"
    assert (note["menu_price_usd"], note["menu_price_for"]) == (14, "glass")
    assert note["opened_at"] is None and note["own_bottle"] is False
    assert f"The photo was taken on {evening:%Y-%m-%d}: was it that day?" in " ".join(answer["messages"])
    assert len(cellar.bottles(lake)) == 1 and len(rows(lake, EVENTS)) == 1

    before = count(lake)
    again = tell(lake, RIDGE, **said)
    assert results(again) == ["already_drunk"] and "on record as drunk from this photo" in " ".join(
        again["messages"]
    )
    assert count(lake) == before


def test_without_a_word_on_it_a_wine_is_still_on_record_as_drunk(lake, tmp_path):
    tell(lake, SHORE, purpose="elsewhere")
    [note] = rows(lake, NOTES)
    assert note["wine_id"] and not any(note[c] for c in ("personal_score_10", "note_text", "would_rebuy"))
    again = tell(lake, SHORE, purpose="elsewhere")
    assert "by the same call" in again["messages"][0] and len(rows(lake, NOTES)) == 1
    told = tell(lake, SHORE, purpose="elsewhere", source=photo(tmp_path))
    assert results(told) == ["already_drunk"] and told["note_ids"] == []
    assert "nobody said when" in " ".join(told["messages"]) and len(rows(lake, NOTES)) == 1
    tell(lake, SHORE, purpose="drinking")
    tell(lake, SHORE, purpose="elsewhere", tasting={"venue": "Osteria"})
    third = tell(lake, SHORE, purpose="elsewhere", tasting={"venue": "Bar"}, dry_run=True)
    assert "take_back_tasting takes one of the two back" in " ".join(third["messages"]), (
        "on a day unknown too"
    )


def test_a_glass_without_a_label_says_that_the_wine_is_missing(lake, tmp_path):
    answer = tell(lake, role="pour_color", source=photo(tmp_path), purpose="elsewhere", tasting={"score": 7})
    said = " ".join(answer["messages"])
    assert "No producer could be read" in said and "the tasting was not recorded" in said
    assert rows(lake, NOTES) == []


def test_a_wine_drunk_elsewhere_can_be_recorded_by_hand_and_rated_later(lake):
    logged = cellar.log_drunk_elsewhere(lake, **SHORE, venue="at a friend's")
    cellar.add_to_tasting(lake, logged["note_id"], score=9, notes="Again!")
    note = wines.latest(lake, NOTES)[logged["note_id"]]
    assert (note["personal_score_10"], note["venue"], len(rows(lake, NOTES))) == (9, "at a friend's", 2)
    assert note["wine_id"] == logged["wine"]["wine_id"] and cellar.bottles(lake) == {}


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda lake, note: cellar.log_drunk_elsewhere(lake, venue="Bar"), "at least a producer"),
        (lambda lake, note: cellar.add_to_tasting(lake, "unknown", score=5), "no tasting 'unknown'"),
        (lambda lake, note: cellar.add_to_tasting(lake, note), "nothing to add"),
        (lambda lake, note: cellar.add_to_tasting(lake, note, finished=True), "log_tasting"),
    ],
)
def test_a_tasting_by_hand_that_cannot_be_is_refused(lake, change, problem):
    note = cellar.log_drunk_elsewhere(lake, **SHORE)["note_id"]
    before = count(lake)
    with pytest.raises(ValueError, match=problem):
        change(lake, note)
    assert count(lake) == before


# --- had once -------------------------------------------------------------------------------------------------------


def test_a_past_wine_was_theirs_and_is_gone_and_nothing_else_is_known_of_it(lake, tmp_path):
    taken = settings.utcnow().replace(microsecond=0) - timedelta(days=9)
    answer = tell(lake, SHORE, purpose="past", source=photo(tmp_path, taken=taken))
    assert results(answer) == ["drunk"] and cellar.bottles(lake) == {}
    [note] = rows(lake, NOTES)
    known = {k: v for k, v in note.items() if v is not None and k not in ("note_id", "recorded_at")}
    assert known == {
        "wine_id": answer["wines"][0]["wine_id"],
        "photo_sha256": answer["photo_sha256"],
        "photo_label": 1,
        "own_bottle": True,
    }
    assert not any("when it was" in message for message in answer["messages"]), "nobody asked for a day"


def test_one_answer_holds_for_several_photos_of_past_wines(lake, tmp_path):
    wine = {"legibility": "clear"} | SHORE
    sent = [
        {
            "source": photo(tmp_path),
            "role": "front_label",
            "reading": {"labels": [wine], "unread_bottles": 0},
        },
        {"source": tmp_path / "missing.jpg", "role": "front_label"},
        {"role": "haul_group", "reading": {"labels": [wine | RIDGE, wine], "unread_bottles": 0}},
    ]
    asked = cellar.ingest_photos(lake, [sent[0], sent[2]], purpose=None)
    assert [(label["photo"], label["label"]) for label in asked["question"]["labels"]] == [
        (1, 1),
        (2, 1),
        (2, 2),
    ]
    assert not asked["recorded"] and count(lake) == [0] * len(count(lake))

    answer = cellar.ingest_photos(lake, sent, purpose="past")
    first, refused, third = answer["photos"]
    assert "missing.jpg" in refused["refused"] and answer["messages"] == ["Refused: photo 2."]
    assert results(first) == ["drunk"] and results(third) == ["drunk", "already_drunk"]
    assert "on record already, as drunk, nobody said when" in " ".join(third["messages"])
    assert len(rows(lake, NOTES)) == 2, "the same wine in two photos was had once, as far as anybody said"
    before = count(lake)
    cellar.ingest_photos(lake, sent, purpose="past")
    assert count(lake) == before


@pytest.mark.parametrize("stored", [True, False])
def test_the_back_of_a_past_wine_adds_what_it_says_and_no_second_tasting(lake, tmp_path, stored):
    def send(colour, role, label):
        source = photo(tmp_path, colour) if stored else None
        reading = {"labels": [label | {"legibility": "clear"}], "unread_bottles": 0}
        return cellar.ingest_photo(lake, source, role, purpose="past", reading=reading)

    front = send("teal", "front_label", RIDGE | {"abv": 13.0})
    back = RIDGE | {"importer": "Test Imports", "barcode": "12345670", "abv": 14.5}
    told = send("navy", "back_label", back)
    [note] = rows(lake, NOTES)
    wine = wines.on_record(lake)[note["wine_id"]]
    assert [wine.get(f) for f in ("importer", "barcode", "abv")] == ["Test Imports", "12345670", 13.0]
    said = " ".join(told["messages"])
    assert "no second tasting was noted" in said and "abv 14.5" in said, "what it reads otherwise is reported"
    assert told["labels"][0]["wine_id"] == front["labels"][0]["wine_id"] and told["note_ids"] == []

    before = count(lake)
    send("navy", "back_label", back)
    assert count(lake) == before


FRONT = {"producer": "Domaine Essai", "cuvee": "Les Bancs", "vintage": 2020}
# What the back of that bottle can read, and what it adds to the wine.
BACKS = {
    "a place more": (FRONT | {"appellation_label": "Chablis"}, {"appellation_label": "Chablis"}),
    "no year": ({k: v for k, v in FRONT.items() if k != "vintage"}, {}),
    "no cuvée": ({"producer": "Domaine Essai", "vintage": 2020, "importer": "Test"}, {"importer": "Test"}),
    "the firm in full": (FRONT | {"producer": "SCEA Domaine Essai Père et Fils"}, {}),
    "no producer": ({"cuvee": "Les Bancs", "importer": "Test"}, {"importer": "Test"}),
}


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize("purpose", ["past", "elsewhere", "drinking"])
@pytest.mark.parametrize("back", BACKS)
def test_the_back_of_a_wine_that_was_drunk_is_asked_about_when_it_says_less(
    lake, tmp_path, back, purpose, stored
):
    label, adds = BACKS[back]
    tell(lake, FRONT, purpose=purpose, source=photo(tmp_path) if stored else None)
    [note], [front] = rows(lake, NOTES), wines.on_record(lake).values()
    said = {"role": "back_label", "source": photo(tmp_path, "navy") if stored else None, "purpose": purpose}
    asked = tell(lake, label, **said)
    [entry] = asked["open_labels"]
    assert [t["note_id"] for t in entry["tastings"]] == [note["note_id"]]
    assert "It can be the other side of the same bottle" in " ".join(asked["messages"])
    assert rows(lake, NOTES) == [note] and [*wines.on_record(lake).values()] == [front]

    done = tell(lake, label, **said, answers={"1": note["note_id"]})
    assert results(done) == ["already_drunk"] and rows(lake, NOTES) == [note]
    [wine] = wines.on_record(lake).values()
    assert {k: v for k, v in wine.items() if v and wine[k] != front.get(k)} == adds
    if stored:
        written = count(lake)
        assert tell(lake, label, **said)["open_labels"] == [] and count(lake) == written, "asked once"


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize("producer", ["Domaine Essai", "SCEA Domaine Essai Père et Fils"])
@pytest.mark.parametrize("back", [{"appellation_label": "Chablis"}, {"vintage": 2020}])
def test_who_made_it_told_for_a_back_label_makes_no_second_wine(lake, tmp_path, back, producer, stored):
    """The review list asks who made it. The answer must not lead to one wine more."""
    front = FRONT | {"appellation_label": "Chablis"}
    tell(lake, front, purpose="past", source=photo(tmp_path) if stored else None)
    [note], label = rows(lake, NOTES), back | {"importer": "Test"}
    said = {"role": "back_label", "source": photo(tmp_path, "navy") if stored else None, "purpose": "past"}
    tell(lake, label, **said)
    [entry] = tell(lake, label, **said, producer=producer)["open_labels"]
    assert [t["note_id"] for t in entry["tastings"]] == [note["note_id"]]
    done = tell(lake, label, **said, producer=producer, answers={1: note["note_id"]})
    [wine] = wines.on_record(lake).values()
    assert results(done) == ["already_drunk"] and rows(lake, NOTES) == [note]
    assert (wine["producer"], wine["importer"]) == ("Domaine Essai", "Test")


def test_the_front_and_the_back_in_one_picture_are_one_wine(lake, tmp_path):
    both, group = (
        (FRONT, {"cuvee": "Les Bancs", "importer": "Test"}),
        {"source": photo(tmp_path), "purpose": "past"},
    )
    assert results(tell(lake, *both, **group)) == ["drunk", "no_producer"]
    [note] = rows(lake, NOTES)
    asked = tell(lake, *both, **group, producer_by_label={2: "Domaine Essai"})
    assert [e["label"] for e in asked["open_labels"]] == [2]
    for _ in range(2):
        tell(lake, *both, **group, answers={2: note["note_id"]})
    [wine] = wines.on_record(lake).values()
    assert wine["importer"] == "Test" and rows(lake, NOTES) == [note]
    assert [r["photo_label"] for r in rows(lake, "raw_wine_records")] == [1, 2]


@pytest.mark.parametrize("purpose", ["past", "elsewhere"])
def test_the_front_and_the_back_with_the_same_day_are_one_tasting(lake, tmp_path, purpose):
    said = {"purpose": purpose, "tasting": {"occurred_at": "2025-05-03"}}
    tell(lake, FRONT, source=photo(tmp_path), **said)
    again = tell(lake, FRONT | {"importer": "Test"}, source=photo(tmp_path, "navy"), **said)
    assert "no second tasting" in " ".join(again["messages"]) and len(rows(lake, NOTES)) == 1
    tell(lake, FRONT, source=photo(tmp_path, "red"), **said | {"tasting": {"occurred_at": "2025-05-04"}})
    assert len(rows(lake, NOTES)) == 2, "another day is another tasting"


def test_the_barcode_on_the_back_of_a_known_wine_is_looked_up(lake, tmp_path, monkeypatch):
    monkeypatch.setattr(openfoodfacts, "lookup", lambda code: {"country_label": "France"})
    tell(lake, FRONT, purpose="past", source=photo(tmp_path))
    back = FRONT | {"barcode": "12345670"}
    tell(lake, back, purpose="past", source=photo(tmp_path, "navy"))
    [wine] = wines.on_record(lake).values()
    assert wine["country_label"] == "France"


def test_a_label_that_is_of_another_wine_than_the_one_named_is_one_more(lake, tmp_path):
    tell(lake, FRONT, purpose="past")
    village = {"producer": "Domaine Essai", "vintage": 2020}
    [note] = rows(lake, NOTES)
    tell(lake, village, purpose="past", source=photo(tmp_path), answers={1: cellar.ANOTHER})
    assert len({n["wine_id"] for n in rows(lake, NOTES)}) == 2
    for wrong, purpose, why in (
        (SHORE, "past", "is not of the wine"),
        (village, "cellar", "no wine that was"),
    ):
        with pytest.raises(ValueError, match=why):
            tell(lake, wrong, purpose=purpose, answers={1: note["note_id"]})
    assert results(tell(lake, FRONT | {"vintage": 2019}, purpose="past")) == ["drunk"], "another year"


def test_the_year_on_the_back_of_a_past_wine_is_that_of_its_tasting(lake, tmp_path):
    front = {k: v for k, v in FRONT.items() if k != "vintage"}
    tell(lake, front, purpose="past", tasting={"score": 8})
    [note] = rows(lake, NOTES)
    tell(lake, FRONT, role="back_label", purpose="past", answers={1: note["note_id"]})
    [now] = wines.latest(lake, NOTES).values()
    assert wines.on_record(lake)[now["wine_id"]]["vintage"] == 2020 and now["personal_score_10"] == 8


def test_the_back_of_a_bottle_that_is_gone_is_asked_about(lake, tmp_path):
    here = there(lake, **FRONT)
    cellar.log_tasting(lake, here, "consumed", occurred_at="2025-05-03")
    label, _ = BACKS["no year"]
    said = {"role": "back_label", "source": photo(tmp_path), "purpose": "past"}
    [entry] = tell(lake, label, **said)["open_labels"]
    assert [c["bottle_id"] for c in entry["candidates"]] == [here] and rows(lake, NOTES) == []
    done = tell(lake, label, **said, answers={1: here})
    assert done["bottle_ids"] == [here] and rows(lake, NOTES) == []


def test_a_wine_they_are_drinking_is_not_taken_for_one_of_another_day(lake):
    tell(lake, FRONT, purpose="past", tasting={"occurred_at": "2025-05-03"})
    assert results(tell(lake, BACKS["no year"][0], purpose="drinking")) == ["drunk"]
    assert len(rows(lake, NOTES)) == 2


def test_a_wine_by_hand_that_may_be_on_record_as_drunk_is_asked_about_before_it_is_written(lake):
    first = cellar.add_past_wines(lake, [FRONT])["wines"][0]["note_id"]
    said, before = BACKS["no year"][0] | {"notes": "Lovely."}, count(lake)
    [asked] = cellar.add_past_wines(lake, [said])["wines"]
    assert (asked["note_id"], asked["wine"]["wine_id"]) == (None, None) and count(lake) == before
    assert [t["note_id"] for t in asked["tastings"]] == [first] and "Nothing was" in asked["messages"][0]
    [another] = cellar.add_past_wines(lake, [said | {"again": True}])["wines"]
    assert another["note_id"] not in (None, first) and len(rows(lake, NOTES)) == 2


def test_a_bottle_that_is_gone_is_asked_about_too_when_a_past_wine_is_said_by_hand(lake):
    here = there(lake, **FRONT)
    cellar.log_tasting(lake, here, "consumed", occurred_at="2025-05-03")
    [asked] = cellar.add_past_wines(lake, [BACKS["no year"][0]])["wines"]
    assert [t["bottle_id"] for t in asked["tastings"]] == [here] and rows(lake, NOTES) == []


@pytest.mark.parametrize("back", BACKS)
def test_a_bottle_that_came_from_an_order_goes_through_the_same_questions(lake, tmp_path, back):
    orders.add_order(lake, [FRONT | {"bottles": 2}])
    front, other = photo(tmp_path), {"role": "back_label", "source": photo(tmp_path, "navy")}
    assert tell(lake, FRONT, source=front)["question"], "whose it is, first"
    label, adds = BACKS[back]
    asked = [tell(lake, label, purpose=purpose, source=front) for purpose in ("cellar", "drinking")]
    orders.record_arrival(lake)
    asked += [tell(lake, label, purpose="past", **other)]
    here = {*cellar.bottles(lake)}
    for answer in asked:
        assert {c["bottle_id"] for c in answer["open_labels"][0]["candidates"]} == here
    assert ["has arrived" in " ".join(answer["messages"]) for answer in asked] == [True, True, False]

    for bottle_id in here:
        cellar.log_tasting(lake, bottle_id, "consumed")
    [entry] = tell(lake, label, purpose="past", **other)["open_labels"]
    assert {c["bottle_id"] for c in entry["candidates"]} == here
    one = min(here)
    tell(lake, label, purpose="past", **other, answers={1: one})
    [wine] = wines.on_record(lake).values()
    assert {k: v for k, v in wine.items() if v and FRONT.get(k) != v} == adds and rows(lake, NOTES) == []


def test_a_past_wine_is_not_one_that_is_on_order(lake, tmp_path):
    orders.add_order(lake, [FRONT | {"bottles": 2}])
    assert results(tell(lake, FRONT, purpose="past", source=photo(tmp_path))) == ["drunk"]
    asked = tell(lake, BACKS["no producer"][0], role="back_label", purpose="past")
    assert [len(asked["open_labels"][0][k]) for k in ("candidates", "tastings")] == [0, 1]
    assert {b["status"] for b in cellar.bottles(lake).values()} == {"on_order"}


def test_past_wines_without_a_photo_are_noted_in_one_call(lake):
    done = cellar.add_past_wines(lake, [RIDGE, SHORE | {"would_rebuy": True}, RIDGE])
    ridge, shore, again = done["wines"]
    assert ridge["note_id"] and shore["note_id"] and again["note_id"] is None
    assert again["wine"]["wine_id"] == ridge["wine"]["wine_id"] and "on record" in again["messages"][0]
    notes = rows(lake, NOTES)
    assert [(n["opened_at"], n["own_bottle"], n["would_rebuy"]) for n in notes] == [
        (None, True, None),
        (None, True, True),
    ]
    cellar.add_to_tasting(lake, ridge["note_id"], notes="Loved it.", occurred_at="2025-05-01")
    note = wines.latest(lake, NOTES)[ridge["note_id"]]
    assert note["note_text"] == "Loved it." and note["opened_at"][:7] in ("2025-04", "2025-05")
    assert cellar.bottles(lake) == {}

    before = count(lake)
    with pytest.raises(ValueError, match="Wine 2: A wine needs at least a producer"):
        cellar.add_past_wines(lake, [SHORE | {"vintage": 2001}, {"cuvee": "X"}])
    with pytest.raises(ValueError, match="for a wine drunk elsewhere"):
        cellar.add_past_wines(lake, [SHORE | {"venue": "Bar"}])
    assert count(lake) == before, "all or none"


def test_a_past_wine_that_may_still_be_here_is_asked_about(lake):
    here = there(lake, **RIDGE)
    asked = tell(lake, RIDGE, purpose="past")
    assert results(asked) == ["question"] and status(lake, here) == "in_cellar" and rows(lake, NOTES) == []
    [by_hand] = cellar.add_past_wines(lake, [RIDGE])["wines"]
    assert here in by_hand["messages"][0] and status(lake, here) == "in_cellar"
    tell(lake, RIDGE, purpose="past", answers={1: here})
    assert status(lake, here) == "consumed" and cellar.bottles(lake)[here]["status_since"] is None
    [again] = cellar.add_past_wines(lake, [RIDGE])["wines"]
    assert again["note_id"] is None, "that they had it is known"


def test_a_score_for_several_photos_is_of_none_of_them(lake, tmp_path):
    def of(label, **said):
        reading = {"labels": [{"legibility": "clear"} | label], "unread_bottles": 0}
        return {"role": "front_label", "reading": reading} | said

    tasting = {"score": 9, "occurred_at": "2025-05-03"}
    sent = [of(RIDGE), of(SHORE, tasting={"score": 6})]
    answer = cellar.ingest_photos(lake, sent, purpose="past", tasting=tasting)
    assert "since several wines were drunk" in answer["messages"][0]
    scores = [(n["personal_score_10"], bool(n["opened_at"])) for n in rows(lake, NOTES)]
    assert scores == [(None, True), (6, False)], "the day holds for all, and a tasting of its own for one"
    one = cellar.ingest_photos(lake, [of({"producer": "Altri"})], purpose="past", tasting=tasting)
    assert one["messages"] == [] and rows(lake, NOTES)[-1]["personal_score_10"] == 9


def test_a_bottle_that_only_may_be_the_one_is_not_opened_unasked(lake):
    here = there(lake, **RIDGE | {"vintage": None})
    asked = tell(lake, RIDGE, purpose="drinking")
    assert results(asked) == ["question"] and status(lake, here) == "in_cellar"


def test_a_bottle_that_is_gone_without_a_day_is_offered_for_a_photo_from_before(lake, tmp_path):
    here = there(lake, **RIDGE)
    cellar.log_tasting(lake, here, "consumed")
    old = photo(tmp_path, taken=datetime(2025, 5, 3, 12))
    [entry] = tell(lake, RIDGE, source=old, purpose="cellar")["open_labels"]
    assert [c["bottle_id"] for c in entry["candidates"]] == [here]


# --- when it was ----------------------------------------------------------------------------------------------------


def test_a_day_nobody_named_is_not_today(lake, tmp_path):
    altri = {"producer": "Altri", "vintage": 2020}
    first, second, third = there(lake, **RIDGE), there(lake, **SHORE), there(lake, **altri)
    added = settings.utcnow()
    done = cellar.log_tasting(lake, first, "consumed", score=8)
    assert "Nobody said when" in " ".join(done["messages"])
    assert status(lake, first) == "consumed" and cellar.bottles(lake)[first]["status_since"] is None
    assert [n["opened_at"] for n in rows(lake, NOTES)] == [None]
    with pytest.raises(ValueError, match="already gone: consumed, nobody said when"):
        cellar.log_tasting(lake, first, "consumed")
    cellar.log_tasting(lake, second, "opened")
    with pytest.raises(ValueError, match="already open, nobody said since when"):
        cellar.log_tasting(lake, second, "opened")

    assert results(tell(lake, altri, purpose="drinking")) == ["opened"]
    assert datetime.fromisoformat(cellar.bottles(lake)[third]["status_since"]) >= added, "being drunk is now"


@pytest.mark.parametrize("event", ["opened", "consumed"])
def test_a_day_remembered_later_is_added_to_the_bottle_and_its_tasting(lake, event):
    bottle_id = there(lake, **RIDGE, purchase_date=datetime(2025, 1, 2).date())
    logged = cellar.log_tasting(lake, bottle_id, event, score=8)
    assert f"log_tasting with {event} and occurred_at adds it" in " ".join(logged["messages"])
    with pytest.raises(ValueError, match="log_tasting with its status"):
        cellar.add_to_tasting(lake, logged["note_id"], occurred_at="2025-06-01")
    with pytest.raises(ValueError, match="before the bottle was bought"):
        cellar.log_tasting(lake, bottle_id, event, occurred_at="2025-01-01")
    assert (
        cellar.log_tasting(lake, bottle_id, event, occurred_at="2025-06-01")["event_id"] == logged["event_id"]
    )
    state, notes = cellar.bottle_state(lake, bottle_id), wines.latest(lake, NOTES)
    day = as_kept(settings.start_of(datetime(2025, 6, 1).date()))
    assert (state["status"], state["status_since"], state["purchase_date"]) == (event, day, "2025-01-02")
    assert [(n["opened_at"], n["personal_score_10"]) for n in notes.values()] == [(day, 8)]
    with pytest.raises(ValueError, match="already"):
        cellar.log_tasting(lake, bottle_id, event, occurred_at="2025-07-01")


def test_what_they_think_of_a_bottle_that_is_gone_is_not_replaced_unasked(lake, tmp_path):
    first = tell(lake, RIDGE, source=photo(tmp_path), purpose="cellar")
    [bottle_id] = first["bottle_ids"]
    cellar.log_tasting(lake, bottle_id, "consumed")
    said = {"source": photo(tmp_path), "purpose": "past"}
    [note_id] = tell(lake, RIDGE, **said, tasting={"score": 9})["note_ids"]
    again = tell(lake, RIDGE, **said, tasting={"score": 7})
    assert again["note_ids"] == [] and again["open_labels"][0]["tastings"][0]["note_id"] == note_id
    with pytest.raises(ValueError, match=f"{bottle_id} is already gone.* add_to_tasting with {note_id}"):
        cellar.log_tasting(lake, bottle_id, "consumed", score=7)
    with pytest.raises(ValueError, match="already gone"):
        cellar.log_tasting(lake, bottle_id, "gifted", score=7)
    assert [n["personal_score_10"] for n in rows(lake, NOTES)] == [9]


@pytest.mark.parametrize("finished", [False, True])
def test_the_same_call_twice_is_one_drink(lake, finished):
    """Without a stored photo, as from a chat whose client sends a call again when no answer came."""
    bottles = [there(lake, **RIDGE), there(lake, **SHORE)]
    said = {"purpose": "drinking", "tasting": {"score": 9, "finished": finished}}
    tell(lake, RIDGE, **said)
    before = count(lake)
    again = tell(lake, RIDGE, **said)
    assert results(again) == ["already_gone" if finished else "bottle_here"] and count(lake) == before
    assert f"by the same call before, as bottle {bottles[0]}" in " ".join(again["messages"])
    tell(lake, bottle_id=bottles[1], role="close_up", **said)
    before = count(lake)
    tell(lake, bottle_id=bottles[1], role="close_up", **said)
    assert count(lake) == before
    away = {"purpose": "elsewhere", "tasting": {"score": 9}}
    tell(lake, {"producer": "Altri"}, **away)
    before = count(lake)
    assert results(tell(lake, {"producer": "Altri"}, **away)) == ["already_drunk"] and count(lake) == before
    another = away | {"tasting": {"score": 5, "again": True}}
    assert results(tell(lake, {"producer": "Altri"}, **another)) == ["drunk"]
    assert count(lake) != before, "something else was said"


def test_a_bottle_added_by_a_call_that_comes_again_is_asked_about_also_when_it_is_gone(lake):
    [bottle_id] = tell(lake, RIDGE, purpose="cellar")["bottle_ids"]
    cellar.log_tasting(lake, bottle_id, "gifted")
    again = tell(lake, RIDGE, purpose="cellar")
    assert results(again) == ["question"] and "which is gone (given away" in " ".join(again["messages"])
    assert len(cellar.bottles(lake)) == 1


def test_one_bottle_is_not_both_of_two_that_are_open(lake, tmp_path):
    here = there(lake, **RIDGE)
    said = {"source": photo(tmp_path), "purpose": "drinking", "tasting": {"finished": True}}
    asked = tell(lake, RIDGE, RIDGE, **said)
    assert results(asked) == ["question", "question"] and status(lake, here) == "in_cellar"
    done = tell(lake, RIDGE, RIDGE, **said, answers={"1": here, "2": cellar.ANOTHER})
    assert results(done) == ["consumed", "drunk"], "the other one is on record too"
    assert [e["event_type"] for e in rows(lake, EVENTS)].count("consumed") == 1 and len(
        rows(lake, NOTES)
    ) == 1


def test_past_wines_sent_twice_are_noted_once(lake):
    past = [
        RIDGE | {"score": 9},
        SHORE | {"notes": "Good.", "occurred_at": "2025-05-03"},
        {"producer": "Altri"},
    ]
    cellar.add_past_wines(lake, past)
    again = cellar.add_past_wines(lake, past)
    assert [w["note_id"] for w in again["wines"]] == [None] * 3 and len(rows(lake, NOTES)) == 3
    other_day = SHORE | {"notes": "Good.", "occurred_at": "2025-05-04"}
    cellar.add_past_wines(lake, [RIDGE | {"score": 8, "again": True}, other_day])
    assert len(rows(lake, NOTES)) == 5, "that they say so, or another day, is another time"


@pytest.mark.parametrize(
    ("line", "holds"),
    [
        ({"bottle_id": BOTTLE}, True),
        ({"wine_id": "x"}, True),
        ({}, False),
        ({"bottle_id": BOTTLE, "wine_id": "x"}, False),
    ],
)
def test_a_tasting_is_of_a_bottle_or_of_a_wine(lake, line, holds):
    line = {"note_id": "n", "recorded_at": settings.utcnow()} | line
    with nullcontext() if holds else pytest.raises(contracts.ContractError, match="a_bottle_or_a_wine"):
        lake.append(NOTES, [contracts.complete_row(NOTES, line)])


@pytest.mark.parametrize(
    ("event", "holds"),
    [("opened", True), ("consumed", True), ("gifted", True), ("acquired", False), ("moved", False)],
)
def test_only_an_opening_or_an_end_can_be_without_a_day(lake, event, holds):
    line = {"event_id": "e", "bottle_id": BOTTLE, "event_type": event, "recorded_at": settings.utcnow()}
    line |= {"wine_id": "x"} if event == "acquired" else {}
    with (
        nullcontext()
        if holds
        else pytest.raises(contracts.ContractError, match="only_drinking_and_orders_have_no_date")
    ):
        lake.append(EVENTS, [contracts.complete_row(EVENTS, line)])


@pytest.mark.parametrize("said", ["2025-05-03", "2025-05-03T00:00:00", datetime(2025, 5, 3).date()])
def test_a_day_is_kept_as_the_day_it_is_here(lake, said):
    state = logged(lake, there(lake, **RIDGE), "consumed", occurred_at=said)
    assert datetime.fromisoformat(state["status_since"]) == settings.start_of(datetime(2025, 5, 3).date())


def test_the_day_it_was_bought_is_no_day_too_early_to_open_it(lake):
    today = settings.utcnow().date() - timedelta(days=30)
    bottle_id = there(lake, **RIDGE, purchase_date=today)
    with pytest.raises(ValueError, match="before the bottle was bought"):
        cellar.log_tasting(lake, bottle_id, "opened", occurred_at=today - timedelta(days=1))
    assert logged(lake, bottle_id, "opened", occurred_at=today)["status"] == "opened"


def test_an_opening_without_a_day_comes_before_an_end_with_one(lake):
    bottle_id = there(lake, **RIDGE)
    cellar.log_tasting(lake, bottle_id, "opened")
    state = logged(lake, bottle_id, "consumed", occurred_at="2025-05-03")
    assert state["status"] == "consumed" and state["status_since"] and state["opened_at"] is None


# --- only looking ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["shelf_scan", "front_label"])
def test_a_wine_only_looked_at_leaves_nothing_behind(lake, tmp_path, role):
    answer = tell(lake, RIDGE, role=role, purpose="looking", source=photo(tmp_path))
    assert results(answer) == ["looked_at"] and not answer["recorded"]
    assert answer["read"]["labels"][0]["producer"] == "Azienda Finta"
    assert count(lake) == [0] * len(count(lake)) and not (lake.root / "blobs").exists()


# --- one answer with exceptions -------------------------------------------------------------------------------------


def test_one_answer_holds_for_the_photo_but_for_the_labels_that_are_named(lake, tmp_path):
    """All mine, but the second is the one we're drinking, the third we had at the bar, and the last is my friend's."""
    open_one = there(lake, **SHORE)
    bar = {"producer": "Bodega Inexistente", "vintage": 2017}
    said = {
        "purpose": "cellar",
        "purpose_by_label": {2: "drinking", 3: "elsewhere", 4: "looking"},
        "storage_unit": "walk_in_cellar",
        "tasting": {"venue": "a bar", "score": 6},
        "source": photo(tmp_path),
    }
    answer = tell(lake, RIDGE, SHORE, bar, {"producer": "Altri"}, **said)
    assert results(answer) == ["new_bottle", "opened", "drunk", "looked_at"]
    assert "several wines were drunk" in " ".join(answer["messages"]), "whose score was it?"
    kept = next(b for b in answer["bottle_ids"] if b != open_one)
    assert cellar.bottle_state(lake, kept)["storage_unit"] == "walk_in_cellar"
    assert cellar.bottle_state(lake, open_one)["storage_unit"] is None and status(lake, open_one) == "opened"
    [note] = rows(lake, NOTES)
    assert note["personal_score_10"] is None and note["venue"] == "a bar"
    before = count(lake)
    assert len(tell(lake, RIDGE, SHORE, bar, {"producer": "Altri"}, **said)["labels"]) == 4
    assert count(lake) == before, "the same photo and the same answer once more"


def test_a_wine_drunk_from_a_photo_is_not_added_when_the_exception_is_forgotten(lake, tmp_path):
    source, exceptions = photo(tmp_path), {2: "elsewhere"}
    tell(lake, RIDGE, SHORE, purpose="cellar", purpose_by_label=exceptions, source=source)
    again = tell(lake, RIDGE, SHORE, purpose="cellar", source=source)
    assert results(again) == ["bottle_here", "already_drunk"] and len(cellar.bottles(lake)) == 1


def test_the_prompt_version_goes_with_every_purpose(lake, tmp_path):
    version = extract.prompt_version()
    answer = tell(lake, SHORE, purpose="elsewhere", source=photo(tmp_path), prompt_version=version)
    assert answer["extraction_model"] == f"assistant@{version}"
