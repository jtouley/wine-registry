"""What is said of a wine that is on record as drunk: it goes to that time, and to another one only when the words say so."""

from datetime import date, datetime, timedelta

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.ingest import cellar, drinking, wines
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


def days(lake):
    """Of the tastings, and of the bottles that are gone."""
    known = (
        [n["opened_at"] for n in tastings(lake)],
        [b["status_since"] for b in cellar.bottles(lake).values()],
    )
    return tuple([day and str(settings.day_of(day)) for day in of] for of in known)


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
    assert "no second tasting was noted" in text(answer) and "answers: the label's number with 'new'" in text(
        answer
    )
    assert answer["labels"][0]["result"] == "already_drunk"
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


# --- no word is lost, and no day is moved ---------------------------------------------------------------------------


def by_photo(purpose):
    return lambda lake, send, **said: send(purpose, quality=60, tasting=said)


def by_hand(lake, send, **said):
    [done] = cellar.add_past_wines(lake, [ESSAI | said])["wines"]
    return done


def elsewhere_by_hand(lake, send, **said):
    return cellar.log_drunk_elsewhere(lake, **ESSAI, **said)


@pytest.mark.parametrize(
    ("first", "later"),
    [
        (by_photo("past"), by_photo("past")),
        (by_photo("elsewhere"), by_photo("elsewhere")),
        (by_hand, by_hand),
        (elsewhere_by_hand, elsewhere_by_hand),
        (lambda lake, send, notes: drunk(lake, notes=notes), by_photo("past")),
        (lambda lake, send, notes: drunk(lake, notes=notes), by_hand),
    ],
    ids=["past", "elsewhere", "by hand", "elsewhere by hand", "a bottle", "a bottle, by hand"],
)
def test_a_day_after_a_tasting_was_noted_is_of_another_evening(lake, send, clock, first, later):
    clock("2026-06-15T20:00")
    first(lake, send, notes="Stony.")
    gone = days(lake)[1]
    clock("2026-10-02T10:00")
    later(lake, send, notes="Lovely.", occurred_at="2026-10-01")
    assert words(lake) == ["Stony.", "Lovely."] and days(lake) == ([None, "2026-10-01"], gone)


def test_that_day_is_of_another_evening_also_when_one_of_two_has_no_day(lake, send, clock):
    clock("2026-06-15T20:00")
    send(quality=80, tasting={"notes": "Salty.", "occurred_at": "2026-06-03"})
    [stony] = send(tasting={"notes": "Stony."}, answers={1: ANOTHER})["note_ids"]
    clock("2026-06-20T20:00")
    send(tasting={"notes": "Thin."}, answers={1: stony})
    clock("2026-10-02T10:00")
    send(quality=60, tasting={"notes": "Lovely.", "occurred_at": "2026-06-17"})
    assert words(lake) == ["Salty.", "Stony.\nThin.", "Lovely."], "it counts when it was noted first"
    assert days(lake)[0] == ["2026-06-03", None, "2026-06-17"]


@pytest.mark.parametrize("gone", [False, True], ids=["a past wine", "a bottle"])
def test_an_answer_does_not_move_a_tasting_to_a_day_after_it_was_noted(lake, send, clock, gone):
    clock("2026-06-15T20:00")
    answer = drunk(lake) if gone else send()["note_ids"][0]
    clock("2026-10-02T10:00")
    said, written = {"notes": "Lovely.", "occurred_at": "2026-10-01"}, lines(lake)
    with pytest.raises(ValueError, match="written down on 2026-06-15, so it was not on 2026-10-01"):
        send(quality=60, tasting=said, answers={1: answer})
    if gone:
        with pytest.raises(ValueError, match="written down on 2026-06-15, so it was not on 2026-10-01"):
            cellar.log_tasting(lake, answer, "consumed", **said)
    assert lines(lake) == written
    send(quality=60, tasting=said | {"occurred_at": "2026-06-14"}, answers={1: answer})
    assert words(lake) == ["Lovely."] and "2026-06-14" in days(lake)[gone], "the day before is remembered"


@pytest.mark.parametrize(
    ("there", "now"),
    [
        ("Not flat.", "flat"),
        ("Would not buy again.", "buy again"),
        ("Not good at all.", "good"),
        ("Good, a little flat.", "flat"),
    ],
)
def test_words_inside_others_are_another_remark(lake, send, there, now):
    send(tasting={"notes": there})
    send(quality=60, tasting={"notes": now})
    assert words(lake) == [f"{there}\n{now}"]
    send(quality=60, tasting={"notes": f"{now.capitalize()}."})
    assert words(lake) == [f"{there}\n{now}"], "said twice"


@pytest.mark.parametrize("say", [by_photo("past"), by_hand])
def test_words_that_one_of_two_evenings_has_can_be_of_the_other(lake, send, clock, say):
    clock("2026-06-04T20:00")
    send(tasting={"notes": "Lovely.", "occurred_at": "2026-06-03"})
    clock("2026-08-21T20:00")
    send(tasting={"occurred_at": "2026-08-20"})
    clock("2026-08-22T20:00")
    asked = say(lake, send, notes="Lovely.")
    listed = asked.get("tastings") or asked["open_labels"][0]["tastings"]
    assert [t["opened_on"] for t in listed] == ["2026-08-20", "2026-06-03"] and words(lake) == [
        "Lovely.",
        None,
    ]
    cellar.add_to_tasting(lake, listed[0]["note_id"], notes="Lovely.")
    assert words(lake) == ["Lovely.", "Lovely."]


@pytest.mark.parametrize(
    ("say", "said"),
    [
        (by_photo("past"), {"notes": "Lovely."}),
        (by_photo("elsewhere"), {"notes": "Lovely.", "venue": "Osteria Finta"}),
        (by_hand, {"notes": "Lovely."}),
        (by_hand, {"score": 8}),
    ],
)
def test_had_it_again_and_it_was_as_good_as_last_time(lake, send, clock, say, said):
    clock("2026-09-01T20:00")
    say(lake, send, **said)
    for month in (10, 11):
        clock(f"2026-{month}-01T20:00")
        say(lake, send, **said, again=True)
        written = lines(lake)
        clock(f"2026-{month}-01T20:02")
        say(lake, send, **said, again=True)
        assert lines(lake) == written, "the same call twice"
    assert words(lake) == [said.get("notes")] * 3
    assert [n["personal_score_10"] for n in tastings(lake)] == [said.get("score")] * 3


def test_another_time_can_be_said_with_the_answer_too(lake, send, clock):
    clock("2026-09-01T20:00")
    send(tasting={"notes": "Lovely."})
    clock("2026-10-01T20:00")
    for _ in range(2):
        send(tasting={"notes": "Lovely."}, answers={1: ANOTHER})
        assert words(lake) == ["Lovely.", "Lovely."]


@pytest.mark.parametrize("words_said", [None, {"notes": "Lovely."}])
def test_a_label_in_the_chat_can_come_with_the_same_words_another_evening(lake, send, clock, words_said):
    """No picture tells the two apart. A call that came twice comes within minutes."""
    dinner = {"purpose": "elsewhere", "quality": None, "tasting": words_said}
    clock("2026-09-12T21:00")
    send(**dinner)
    for month in (10, 11):
        clock(f"2026-{month}-20T21:00")
        written = lines(lake)
        assert send(**dinner)["open_labels"] and lines(lake) == written
        for minutes in (1, 3):
            clock(f"2026-{month}-20T21:0{minutes}")
            answer = send(**dinner, answers={1: ANOTHER})
            assert len(tastings(lake)) == month - 8, "each evening once"
        assert answer["labels"][0]["result"] == "already_drunk" and "by the same call before" in text(answer)


def test_another_bottle_can_be_emptied_with_the_same_words(lake, send, clock):
    tonight = {"purpose": "drinking", "quality": None, "tasting": {"finished": True}}
    for day in ("2026-05-10", "2026-10-10"):
        clock(f"{day}T20:00")
        bottle_id = cellar.add_bottle(lake, **ESSAI)["bottle_id"]
        clock(f"{day}T20:01")
        assert send(**tonight)["bottle_ids"] == [bottle_id]
        clock(f"{day}T20:02")
        assert send(**tonight)["labels"][0]["result"] == "already_gone"
    assert days(lake)[1] == ["2026-05-10", "2026-10-10"]


def test_the_note_of_a_bottle_that_is_gone_is_no_answer_for_a_label_that_names_no_producer(lake, send):
    """Else the words would go to a wine of their own, without a producer."""
    drunk(lake, notes="Stony.")
    [note], written = tastings(lake), lines(lake)
    nameless = ESSAI | {"producer": None}
    with pytest.raises(ValueError, match="is not of the wine of note"):
        send(quality=60, wine=nameless, tasting={"notes": "Lovely."}, answers={1: note["note_id"]})
    assert lines(lake) == written


def test_words_go_after_those_that_a_tasting_has_by_its_number_too(lake, send):
    [note_id] = send(tasting={"notes": "Not flat.", "score": 5})["note_ids"]
    for _ in range(2):
        cellar.add_to_tasting(lake, note_id, notes="Flat.", score=4)
    assert [(n["note_text"], n["personal_score_10"]) for n in tastings(lake)] == [("Not flat.\nFlat.", 4)]


# --- whose day it is ------------------------------------------------------------------------------------------------


def test_an_evening_is_of_the_day_it_was_where_they_live(lake, send, clock):
    clock("2026-10-02T21:30")
    bottle_id = drunk(lake, day=settings.utcnow())
    cellar.add_bottle(lake, **ESSAI)
    clock("2026-10-09T10:00")
    asked = send(quality=60, tasting={"notes": "Lovely."})
    assert f"bottle {bottle_id}, consumed on 2026-10-02 (without a note)" in text(asked)
    assert asked["open_labels"][0]["tastings"][0]["opened_on"] == "2026-10-02" and "2026-10-03" not in text(
        asked
    )
    send(quality=60, tasting={"notes": "Lovely.", "occurred_at": "2026-10-02"}, answers={1: bottle_id})
    assert words(lake) == ["Lovely."] and days(lake)[1][0] == "2026-10-02"


@pytest.mark.parametrize("evening", ["2026-07-10", "2026-12-10"])
def test_the_back_of_the_bottle_on_the_table_is_asked_about_after_seven_too(lake, send, clock, evening):
    clock(f"{evening}T18:45")
    send("drinking")
    clock(f"{evening}T19:15")
    asked = send("drinking", quality=60, role="back_label", wine=ESSAI | {"vintage": None})
    assert [t["opened_on"] for t in asked["open_labels"][0]["tastings"]] == [evening] and words(lake) == [
        None
    ]


def test_an_evening_does_not_end_at_midnight(lake, send, clock):
    clock("2026-10-10T22:00")
    send("drinking", tasting={"notes": "Fizzy."})
    [note] = tastings(lake)
    clock("2026-10-11T00:20")
    send("drinking", quality=60, tasting={"notes": "Flat now."})
    [after] = tastings(lake)
    assert (after["note_text"], after["opened_at"]) == ("Fizzy.\nFlat now.", note["opened_at"])
    clock("2026-10-11T19:00")
    send("drinking", quality=40, tasting={"notes": "Another one."})
    assert words(lake) == ["Fizzy.\nFlat now.", "Another one."]


def test_the_hour_on_record_stays_when_the_day_is_said_again(lake, send, clock):
    clock("2026-10-10T18:30")
    send("drinking", tasting={"notes": "Lovely."})
    [note] = tastings(lake)
    clock("2026-10-11T09:00")
    send(quality=60, tasting={"notes": "A headache from it.", "occurred_at": "2026-10-10"})
    [after] = tastings(lake)
    assert (after["note_text"], after["opened_at"]) == ("Lovely.\nA headache from it.", note["opened_at"])


def test_the_days_of_a_bottle_are_those_where_they_live(clock):
    """West of UTC an evening is on the next day there: of the bottle, and of the day that is asked about."""
    clock("2026-10-10T12:00")
    opened, empty = "2026-10-01T23:00:00", "2026-10-03T01:30:00"  # the evenings of the 1st and the 2nd
    for day, was in ((30, False), (1, True), (2, True), (3, False)):
        noon = datetime(2026, 9 if day == 30 else 10, day, 16)
        assert drinking.is_between(opened, noon, empty) is was
    assert drinking.is_between(opened, datetime(2026, 10, 3, 3), empty), "late in the evening of the 2nd"
    assert not drinking.is_between(opened, datetime(2026, 10, 3, 5), empty), "past midnight"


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
