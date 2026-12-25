"""What the wine on a photo is to the person: to keep, being drunk, drunk elsewhere or only looked at. Never assumed."""

from datetime import datetime, timedelta

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.enrichment import openfoodfacts
from wine_registry.ingest import cellar, extract, wines

RIDGE = {"producer": "Azienda Finta", "cuvee": "Il Crinale", "vintage": 2019}
SHORE = {"producer": "Quinta Fictícia", "vintage": 2021, "colour": "white"}
CHOICES = settings.config("extraction")["purpose"]["choices"]
EVENTS, NOTES = "raw_bottle_events", "raw_tasting_notes"


@pytest.fixture(autouse=True)
def no_lookups(monkeypatch):
    monkeypatch.setattr(openfoodfacts, "lookup", lambda code: None)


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


def there(lake, **fields):
    return cellar.add_bottle(lake, **fields)["bottle_id"]


# --- the question ---------------------------------------------------------------------------------------------------


def test_while_nobody_said_nothing_is_written_and_the_answer_is_the_question(lake, tmp_path):
    asked = tell(lake, RIDGE, SHORE, source=photo(tmp_path))
    assert count(lake) == [0] * len(count(lake)) and not (lake.root / "blobs").exists()
    assert asked["recorded"] is False and asked["read"]["labels"][0]["producer"] == "Azienda Finta"
    assert {c["purpose"]: c["means"] for c in asked["question"]["choices"]} == CHOICES
    assert asked["question"]["labels"] == [
        {"label": 1, "read": "Azienda Finta Il Crinale 2019"},
        {"label": 2, "read": "Quinta Fictícia 2021"},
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
        ({"purpose": "a gift"}, "purpose must be one of cellar, drinking, elsewhere, looking, not a gift"),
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
        ({"purpose": "cellar", "tasting": {"score": 8}}, "its purpose is drinking or elsewhere"),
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
    assert results(tell(lake, RIDGE, purpose="drinking", source=source)) == ["opened"]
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
    assert datetime.fromisoformat(note["opened_at"]) == evening, "the photo was taken when it was drunk"
    assert len(cellar.bottles(lake)) == 1 and len(rows(lake, EVENTS)) == 1

    before = count(lake)
    again = tell(lake, RIDGE, **said)
    assert results(again) == ["drunk"] and "on record as drunk from this photo" in " ".join(again["messages"])
    assert count(lake) == before


def test_without_a_word_on_it_a_wine_is_still_on_record_as_drunk(lake):
    tell(lake, SHORE, purpose="elsewhere")
    [note] = rows(lake, NOTES)
    assert note["wine_id"] and not any(note[c] for c in ("personal_score_10", "note_text", "would_rebuy"))
    told = tell(lake, SHORE, purpose="elsewhere", dry_run=True)
    assert results(told) == ["drunk"] and told["note_ids"] == []
    assert "as drunk on that day already" in " ".join(told["messages"]) and len(rows(lake, NOTES)) == 1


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
    assert results(again) == ["bottle_here", "drunk"] and len(cellar.bottles(lake)) == 1


def test_the_prompt_version_goes_with_every_purpose(lake, tmp_path):
    version = extract.prompt_version()
    answer = tell(lake, SHORE, purpose="elsewhere", source=photo(tmp_path), prompt_version=version)
    assert answer["extraction_model"] == f"assistant@{version}"
