"""What is said of a wine that is on record as drunk: it goes to that time, and to another one only when the words say so."""

from datetime import date, datetime, timedelta

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.ingest import cellar, wines
from wine_registry.ingest.labels import ANOTHER

ESSAI = {"producer": "Domaine Essai", "cuvee": "Les Bancs", "vintage": 2020, "appellation_label": "Chablis"}
OTHER = {"producer": "Bodega Ejemplo", "vintage": 2018}
FLAT = "This one was disappointing."
NOTES = "raw_tasting_notes"
# The person sent the picture on through an app, which made another file of it, or the assistant only read it.
ways = pytest.mark.parametrize("way", ["saved anew", "a reading alone"])


pytestmark = pytest.mark.usefixtures("no_lookups")


@pytest.fixture
def send(lake, tmp_path):
    """Send the photo of a bottle: the same file while it is saved at the same quality."""

    def send(purpose="past", quality=90, wine=ESSAI, role="front_label", **said):
        source = None
        if quality:
            source = tmp_path / f"{wine['producer']}-{quality}.jpg"
            Image.linear_gradient("L").save(source, quality=quality)
        reading = {"labels": [{"legibility": "clear"} | wine], "unread_bottles": 0}
        return cellar.ingest_photo(lake, source, role, purpose=purpose, reading=reading, **said)

    return send


def tastings(lake):
    return [n for n in wines.latest(lake, NOTES).values() if not n["taken_back"]]


def words(lake):
    return [n["note_text"] for n in tastings(lake)]


def lines(lake):
    return {table: len([*lake.rows(table)]) for table in contracts.names("raw")}


def text(answer):
    return " ".join(answer["messages"])


def drunk(lake, day=None, **said):
    """A bottle of the cellar that is empty."""
    bottle_id = cellar.add_bottle(lake, **ESSAI)["bottle_id"]
    cellar.log_tasting(lake, bottle_id, "consumed", occurred_at=day, **said)
    return bottle_id


def again(way):
    return {"quality": 60 if way == "saved anew" else None}


# --- a remark, later ------------------------------------------------------------------------------------------------


@ways
def test_a_remark_on_a_wine_that_is_not_on_record_notes_it(lake, send, way):
    answer = send(**again(way), tasting={"notes": FLAT})
    [note] = tastings(lake)
    assert (note["note_text"], note["own_bottle"], answer["note_ids"]) == (FLAT, True, [note["note_id"]])


@ways
@pytest.mark.parametrize("before", [None, "From the shop at the corner."])
def test_a_remark_on_a_past_wine_goes_to_the_tasting_on_record(lake, send, way, before):
    send(tasting={"notes": before} if before else None)
    [note] = tastings(lake)
    remark = {**again(way), "tasting": {"notes": FLAT}}
    told = send(**remark, dry_run=True)
    assert f"(note {note['note_id']}): what was said was added there" in text(told)
    assert words(lake) == [before]
    done = send(**remark)
    [after] = tastings(lake)
    assert after == note | {"note_text": f"{before}\n{FLAT}" if before else FLAT} | {
        "recorded_at": after["recorded_at"]
    }
    assert done["note_ids"] == [note["note_id"]] and done["labels"][0]["result"] == "drunk"
    written = lines(lake)
    assert "with these words, so nothing was added" in text(send(**remark)) and lines(lake) == written


@ways
@pytest.mark.parametrize("before", [None, {"notes": "Stony."}])
def test_a_remark_on_a_bottle_that_was_drunk_goes_to_that_bottle(lake, send, way, before):
    bottle_id = drunk(lake, day="2025-05-03", **before or {})
    send(**again(way), tasting={"notes": FLAT})
    [note] = tastings(lake)
    assert (note["bottle_id"], note["wine_id"]) == (bottle_id, None)
    assert note["note_text"] == (f"Stony.\n{FLAT}" if before else FLAT)
    assert datetime.fromisoformat(note["opened_at"]) == settings.start_of(date(2025, 5, 3))
    assert cellar.bottles(lake)[bottle_id]["status"] == "consumed"


@ways
def test_a_remark_on_a_wine_of_which_a_bottle_is_here_is_asked_about(lake, send, way):
    here = cellar.add_bottle(lake, **ESSAI)["bottle_id"]
    asked = send(**again(way), tasting={"notes": FLAT})
    [entry] = asked["open_labels"]
    assert [c["bottle_id"] for c in entry["candidates"]] == [here] and "tastings" not in entry
    assert tastings(lake) == [] and cellar.bottles(lake)[here]["status"] == "in_cellar"


@ways
@pytest.mark.parametrize("purpose", ["past", "elsewhere"])
def test_the_same_picture_without_a_new_word_notes_nothing(lake, send, way, purpose):
    send(purpose)
    note, wine_lines = tastings(lake), len([*lake.rows("raw_wine_records")])
    answer = send(purpose, **again(way))
    assert tastings(lake) == note and len([*lake.rows(NOTES)]) == 1 and answer["note_ids"] == []
    assert "no second tasting was noted" in text(answer) and "`again`" in text(answer)
    if way == "a reading alone":
        assert len([*lake.rows("raw_wine_records")]) == wine_lines and not answer["recorded"]


def test_a_bottle_that_was_given_away_was_not_drunk_by_them(lake, send):
    bottle_id = cellar.add_bottle(lake, **ESSAI)["bottle_id"]
    cellar.log_tasting(lake, bottle_id, "gifted")
    send()
    assert tastings(lake) == [], "that they had it is on record"
    send(tasting={"notes": FLAT})
    assert [(n["bottle_id"], n["note_text"]) for n in tastings(lake)] == [(None, FLAT)]


# --- another time ---------------------------------------------------------------------------------------------------


@ways
def test_had_it_again_is_another_time(lake, send, way):
    send(tasting={"notes": "Stony."})
    for _ in range(2):
        send(**again(way), tasting={"notes": FLAT, "again": True})
        assert words(lake) == ["Stony.", FLAT], "said twice, recorded once"


def test_had_it_again_without_another_word_is_one_more(lake, send):
    send()
    for _ in range(2):
        send(quality=60, tasting={"again": True})
        assert words(lake) == [None, None]


@pytest.mark.parametrize(
    ("before", "now", "count"),
    [
        ({"occurred_at": "2025-05-03"}, {"occurred_at": "2025-06-01", "notes": FLAT}, 2),
        ({"occurred_at": "2025-05-03"}, {"occurred_at": "2025-05-03", "notes": FLAT}, 1),
        ({"notes": "Stony."}, {"occurred_at": "2025-05-03"}, 1),
        ({"venue": "Osteria Finta"}, {"venue": "Bar Inventado", "notes": FLAT}, 2),
        ({"venue": "Osteria Finta"}, {"venue": "osteria finta ", "notes": FLAT}, 1),
        ({"venue": "Osteria Finta"}, {"notes": FLAT}, 1),
    ],
)
def test_another_day_or_place_is_another_time_and_a_day_is_remembered(lake, send, before, now, count):
    purpose = "elsewhere" if "venue" in before else "past"
    send(purpose, tasting=before)
    send(purpose, quality=60, tasting=now)
    assert len(tastings(lake)) == count
    if count == 1:
        [note] = tastings(lake)
        assert (note["venue"], note["opened_at"] is not None) == (
            before.get("venue"),
            "occurred_at" in before | now,
        )


def test_a_wine_they_are_drinking_now_is_not_the_one_they_had_once(lake, send):
    send(tasting={"notes": "Stony."})
    send("drinking", quality=60, tasting={"notes": FLAT})
    assert words(lake) == ["Stony.", FLAT]
    send("drinking", quality=60, tasting={"notes": "Better with air."})
    send("drinking", quality=40, tasting={"notes": "Now flat."})
    assert words(lake) == ["Stony.", f"{FLAT}\nBetter with air.\nNow flat."], "all of one evening"


def test_a_wine_of_theirs_is_not_the_one_from_a_restaurant(lake, send):
    send("elsewhere", tasting={"venue": "Osteria Finta"})
    asked = send(quality=60, tasting={"notes": FLAT})
    [entry] = asked["open_labels"]
    assert entry["tastings"][0]["venue"] == "Osteria Finta" and words(lake) == [None]
    assert "drunk elsewhere, at Osteria Finta" in text(asked)
    copy = {"quality": 60, "tasting": {"notes": FLAT}}
    with pytest.raises(ValueError, match="for a wine drunk elsewhere"):
        send(**copy | {"tasting": {"venue": "Bar"}}, answers={1: entry["tastings"][0]["note_id"]})
    send(**copy, answers={1: entry["tastings"][0]["note_id"]})
    assert words(lake) == [FLAT]
    send("elsewhere", quality=40, wine=OTHER)
    send("past", quality=40, wine=OTHER, answers={1: ANOTHER})
    assert [n["own_bottle"] for n in tastings(lake)] == [False, False, True]


# --- which one? -----------------------------------------------------------------------------------------------------


def two_times(send):
    send(tasting={"notes": "Stony.", "occurred_at": "2025-05-03"})
    send(quality=80, tasting={"notes": "Salty.", "occurred_at": "2026-02-01"})


@ways
def test_with_several_tastings_the_latest_is_proposed_before_anything_is_written(lake, send, way):
    two_times(send)
    send(quality=70, tasting={"again": True})
    remark = {**again(way), "tasting": {"notes": FLAT}}
    asked = send(**remark)
    [entry] = asked["open_labels"]
    assert [t["notes"] for t in entry["tastings"]] == ["Salty.", "Stony.", None], "the unknown day comes last"
    assert (
        "3 times" in text(asked) and "Propose the first" in text(asked) and "not recorded" not in text(asked)
    )
    assert words(lake) == ["Stony.", "Salty.", None]
    note_id = entry["tastings"][0]["note_id"]
    done = send(**remark, answers={"1": note_id})
    assert done["note_ids"] == [note_id] and words(lake) == ["Stony.", f"Salty.\n{FLAT}", None]
    written = lines(lake)
    send(**remark, answers={1: note_id})
    send(**remark)
    assert lines(lake) == written, "said twice, recorded once"


@ways
def test_the_answer_can_be_that_it_was_another_time(lake, send, way):
    two_times(send)
    remark = {**again(way), "tasting": {"notes": FLAT}}
    send(**remark)
    send(**remark, answers={1: ANOTHER})
    assert words(lake) == ["Stony.", "Salty.", FLAT]


def test_an_answer_that_names_a_tasting_of_another_wine_is_refused(lake, send):
    two_times(send)
    [note_id] = send(quality=75, wine=OTHER)["note_ids"]
    with pytest.raises(ValueError, match=f"Label 1 .* is not of the wine of note {note_id}"):
        send(quality=60, tasting={"notes": FLAT}, answers={1: note_id})


def test_a_restaurant_is_not_added_to_a_bottle_of_their_own(lake, send):
    [own] = send()["note_ids"]
    written = lines(lake)
    with pytest.raises(ValueError, match="for a wine drunk elsewhere"):
        send("elsewhere", quality=60, tasting={"venue": "Osteria Finta"}, answers={1: own})
    assert lines(lake) == written


def test_words_that_are_there_already_are_kept_once(lake, send):
    send(tasting={"notes": f"Stony. {FLAT}"})
    send(quality=60, tasting={"notes": FLAT, "score": 4})
    assert [(n["note_text"], n["personal_score_10"]) for n in tastings(lake)] == [(f"Stony. {FLAT}", 4)]


def test_another_score_does_not_take_the_place_of_the_first_unasked(lake, send):
    send(tasting={"score": 8})
    remark = {"quality": 60, "tasting": {"score": 5, "notes": FLAT}}
    asked = send(**remark)
    assert "score 8, and now 5" in text(asked) and words(lake) == [None]
    send(**remark, answers={1: asked["open_labels"][0]["tastings"][0]["note_id"]})
    assert [(n["personal_score_10"], n["note_text"]) for n in tastings(lake)] == [(5, FLAT)]


@ways
def test_a_past_wine_of_which_a_bottle_is_here_too_is_asked_about_with_both(lake, send, way):
    send()
    here = cellar.add_bottle(lake, **ESSAI, storage_unit="basement_fridge_1", rack_slot="B2")["bottle_id"]
    [note] = tastings(lake)
    remark = {**again(way), "tasting": {"notes": FLAT}}
    asked = send(**remark)
    [entry] = asked["open_labels"]
    assert [t["note_id"] for t in entry["tastings"]] == [note["note_id"]]
    assert [c["bottle_id"] for c in entry["candidates"]] == [here]
    assert f"nobody said when (note {note['note_id']}), and there is bottle {here}" in text(asked)
    assert (
        "basement_fridge_1, B2" in text(asked) and "stays as it is" in text(asked) and words(lake) == [None]
    )

    send(**remark, answers={1: note["note_id"]})
    assert words(lake) == [FLAT] and cellar.bottles(lake)[here]["status"] == "in_cellar"
    written = lines(lake)
    assert send(**remark)["open_labels"] == [] and lines(lake) == written, "nothing is left to ask"
    send(**again(way), tasting={"notes": "Emptied it."}, answers={1: here})
    assert cellar.bottles(lake)[here]["status"] == "consumed" and words(lake) == [FLAT, "Emptied it."]


# --- the very same photo --------------------------------------------------------------------------------------------


def test_the_same_photo_with_a_word_on_it_adds_the_word(lake, send):
    send()
    send(tasting={"notes": FLAT})
    assert words(lake) == [FLAT]
    asked = send("cellar")
    assert asked["open_labels"][0]["on_record"] and words(lake) == [FLAT]
    send(tasting={"score": 4})
    written = lines(lake)
    asked = send(tasting={"score": 6})
    assert "score 4, and now 6" in text(asked) and lines(lake) == written
    send(tasting={"score": 6}, answers={1: ANOTHER})
    assert [(n["personal_score_10"], n["note_text"]) for n in tastings(lake)] == [(4, FLAT), (6, None)]
    written = lines(lake)
    send(tasting={"score": 6}, answers={1: ANOTHER})
    assert lines(lake) == written


def test_the_same_photo_with_another_day_is_another_time(lake, send):
    send(tasting={"occurred_at": "2025-05-03"})
    send(tasting={"notes": FLAT})
    send(tasting={"notes": "Stony.", "occurred_at": "2025-06-01"})
    assert words(lake) == [FLAT, "Stony."]
    asked = send(tasting={"notes": "Salty."})
    assert len(asked["open_labels"][0]["tastings"]) == 2 and words(lake) == [FLAT, "Stony."]
    send(tasting={"notes": "Salty."}, answers={1: asked["open_labels"][0]["tastings"][0]["note_id"]})
    assert words(lake) == [FLAT, "Stony.\nSalty."]


def test_a_back_that_is_read_again_as_another_wine_is_no_longer_of_the_first(lake, send):
    send()
    [first] = tastings(lake)
    back = {"quality": 60, "role": "back_label"}
    send(**back, wine={"producer": None, "importer": "Import Exemple"}, answers={1: first["note_id"]})
    assert tastings(lake) == [first]
    send(**back, wine=OTHER, replace_reading=True)
    assert [n["wine_id"] for n in tastings(lake)] == [first["wine_id"], "bodega-ejemplo-2018"]


def test_the_photo_of_a_bottle_that_is_gone_adds_a_word_to_its_tasting(lake, send):
    [bottle_id] = send("cellar")["bottle_ids"]
    cellar.log_tasting(lake, bottle_id, "consumed", notes="Stony.", occurred_at=settings.today())
    send(tasting={"notes": FLAT})
    send(quality=60, tasting={"notes": "Salty."})
    assert words(lake) == [f"Stony.\n{FLAT}\nSalty."] and len(cellar.bottles(lake)) == 1
    send(tasting={"notes": "Better.", "again": True})
    assert words(lake) == [f"Stony.\n{FLAT}\nSalty.", "Better."]


def test_the_day_on_record_of_a_bottle_is_not_changed_by_a_remark(lake, send):
    bottle_id, written = drunk(lake, day="2025-05-03"), lines(lake)
    other_day = {"notes": FLAT, "occurred_at": "2025-06-01"}
    with pytest.raises(ValueError, match="and not on 2025-06-01"):
        send(tasting=other_day, answers={1: bottle_id})
    with pytest.raises(ValueError, match="consumed on 2025-05-03, and not on 2025-06-01"):
        cellar.log_tasting(lake, bottle_id, "consumed", **other_day)
    assert lines(lake) == written


def test_a_day_is_remembered_for_a_bottle_that_is_gone(lake, send):
    bottle_id = drunk(lake)
    send(quality=60, tasting={"notes": FLAT, "occurred_at": "2025-05-03"})
    day = cellar.bottles(lake)[bottle_id]["status_since"]
    assert datetime.fromisoformat(day) == settings.start_of(date(2025, 5, 3))
    assert [(n["opened_at"], n["note_text"]) for n in tastings(lake)] == [(day, FLAT)]


# --- by hand --------------------------------------------------------------------------------------------------------


def test_a_remark_by_hand_goes_to_the_tasting_on_record_too(lake):
    def had(**said):
        return cellar.add_past_wines(lake, [ESSAI | said])["wines"][0]

    first = had()
    assert had(notes=FLAT)["note_id"] == first["note_id"] and words(lake) == [FLAT]
    assert had(notes=FLAT)["note_id"] is None and had()["note_id"] is None and words(lake) == [FLAT]
    second = had(notes="Better.", again=True)
    assert second["note_id"] != first["note_id"] and words(lake) == [FLAT, "Better."]
    asked = had(notes="Salty.")
    assert asked["note_id"] is None and "add_to_tasting" in text(asked) and words(lake) == [FLAT, "Better."]
    assert {t["note_id"] for t in asked["tastings"]} == {first["note_id"], second["note_id"]}
    with pytest.raises(ValueError, match="a tasting of its own"):
        cellar.add_to_tasting(lake, first["note_id"], notes="Salty.", again=True)


def test_a_remark_by_hand_is_asked_about_when_a_bottle_is_here(lake):
    [past] = cellar.add_past_wines(lake, [ESSAI])["wines"]
    here = cellar.add_bottle(lake, **ESSAI)["bottle_id"]
    [asked] = cellar.add_past_wines(lake, [ESSAI | {"notes": FLAT}])["wines"]
    assert asked["note_id"] is None and [t["note_id"] for t in asked["tastings"]] == [past["note_id"]]
    assert here in text(asked) and words(lake) == [None]


def test_a_wine_drunk_elsewhere_once_more_needs_another_day_or_place(lake):
    def had(**said):
        return cellar.log_drunk_elsewhere(lake, **ESSAI, **said)["note_id"]

    yesterday = settings.today() - timedelta(days=1)
    first = had(venue="Osteria Finta")
    assert had(notes=FLAT) == first and had() is None
    assert had(venue="Bar Inventado") not in (None, first) and had(occurred_at=yesterday) is None
    assert words(lake) == [FLAT, None]
