"""What was wrong on record: a bottle that never was, and a name that another photo reads in full."""

import json
from datetime import timedelta

import pytest
from PIL import Image

from wine_registry import contracts, settings
from wine_registry.ingest import cellar, mistakes, wines

SHORT = {"producer": "Weingut Erfunden", "cuvee": "Steinhang", "vintage": 2018}
FULL = SHORT | {"producer": "Weingut Erfunden und Söhne"}


def lines(lake):
    return {table: len(list(lake.rows(table))) for table in contracts.names("raw")}


def show(lake, tmp_path, colour, label, role="front_label", **said):
    """One photo of one label, always the same for one colour."""
    path = tmp_path / f"{colour}.png"
    Image.new("RGB", (30, 40), colour).save(path)
    reading = {"labels": [{"legibility": "clear"} | label], "unread_bottles": 0}
    return cellar.ingest_photo(lake, path, role, **{"purpose": "cellar", "reading": reading} | said)


def here(lake):
    return [i for i, bottle in cellar.bottles(lake).items() if bottle["status"] == "in_cellar"]


# --- entered by mistake ---------------------------------------------------------------------------------------------


def test_nothing_is_taken_back_before_the_person_confirms_it(lake):
    bottle_id = cellar.add_bottle(lake, **SHORT, price=20)["bottle_id"]
    before = lines(lake)
    asked = mistakes.take_back_bottle(lake, bottle_id)
    assert lines(lake) == before and asked["recorded"] is False and asked["bottle_id"] == bottle_id
    assert "On record of it: a price" in asked["question"] and "log_tasting" in asked["question"]
    assert asked["wine"]["producer"] == "Weingut Erfunden"

    done = mistakes.take_back_bottle(lake, bottle_id, confirmed=True)
    assert done["recorded"] and done["state"] is None and cellar.bottles(lake) == {}
    assert "leaves the lists" in " ".join(done["messages"])
    after = lines(lake)
    assert after == before | {"raw_bottle_events": 2}, "one line more, and none less"
    with pytest.raises(ValueError, match="no bottle"):
        mistakes.take_back_bottle(lake, bottle_id, confirmed=True)
    assert lines(lake) == after


def test_of_two_entries_of_one_bottle_the_bare_one_is_proposed(lake, tmp_path):
    [real] = show(lake, tmp_path, "teal", SHORT, storage_unit="basement_fridge_1")["bottle_ids"]
    bare = cellar.add_bottle(lake, **SHORT)["bottle_id"]
    asked = mistakes.take_back_bottle(lake, real)
    assert asked["bottle_id"] == bare and f"{bare}, which has less, is proposed" in asked["messages"][0]
    assert {b["bottle_id"]: b["on_record"] for b in asked["bottles"]} == {
        real: ["a photo", "a place"],
        bare: [],
    }
    assert mistakes.take_back_bottle(lake, bare)["bottle_id"] == bare
    mistakes.take_back_bottle(lake, bare, confirmed=True)
    assert here(lake) == [real]


@pytest.mark.parametrize(
    ("status", "how"), [("consumed", "consumed"), ("gifted", "given away"), ("flawed_premox", "found faulty")]
)
def test_a_bottle_that_is_gone_says_how_it_went(lake, status, how):
    bottle_id = cellar.add_bottle(lake, **SHORT)["bottle_id"]
    cellar.log_tasting(lake, bottle_id, status, occurred_at="2025-06-01T18:00:00", score=8)
    asked = mistakes.take_back_bottle(lake, bottle_id)
    assert f"{how} on 2025-06-01" in asked["question"] and "a tasting" in asked["question"]


def test_a_bottle_that_was_taken_back_comes_back_as_it_was(lake):
    bottle_id = cellar.add_bottle(lake, **SHORT, storage_unit="walk_in_cellar")["bottle_id"]
    cellar.log_tasting(lake, bottle_id, "opened", occurred_at="2025-06-01")
    before = cellar.bottles(lake)
    mistakes.take_back_bottle(lake, bottle_id, confirmed=True)
    assert mistakes.bring_back_bottle(lake, bottle_id)["state"] == before[bottle_id]
    assert cellar.bottles(lake) == before
    with pytest.raises(ValueError, match="was not taken back"):
        mistakes.bring_back_bottle(lake, "unknown")
    mistakes.take_back_bottle(lake, bottle_id, confirmed=True)
    assert cellar.bottles(lake) == {}, "and once more"


def test_the_photo_of_a_bottle_taken_back_adds_it_again_only_when_they_say_so(lake, tmp_path):
    [wrong] = show(lake, tmp_path, "teal", SHORT)["bottle_ids"]
    mistakes.take_back_bottle(lake, wrong, confirmed=True)
    asked = show(lake, tmp_path, "teal", SHORT)
    assert [entry["label"] for entry in asked["open_labels"]] == [1] and here(lake) == []
    assert f"bottle {wrong} (bring_back_bottle), taken back" in " ".join(asked["messages"])
    [new] = show(lake, tmp_path, "teal", SHORT, answers={1: cellar.ANOTHER})["bottle_ids"]
    assert new != wrong and here(lake) == [new] and lines(lake)["raw_bottle_photos"] == 1


def test_so_does_a_reading_without_a_photo(lake):
    said = {
        "purpose": "cellar",
        "reading": {"labels": [{"legibility": "clear"} | SHORT], "unread_bottles": 0},
    }
    [wrong] = cellar.ingest_photo(lake, None, "front_label", **said)["bottle_ids"]
    mistakes.take_back_bottle(lake, wrong, confirmed=True)
    asked = cellar.ingest_photo(lake, None, "front_label", **said)
    assert asked["open_labels"] and here(lake) == [] and wrong in " ".join(asked["messages"])
    [new] = cellar.ingest_photo(lake, None, "front_label", **said, answers={1: cellar.ANOTHER})["bottle_ids"]
    assert new != wrong and here(lake) == [new]


def test_a_tasting_is_taken_back_and_brought_back(lake):
    logged = cellar.log_drunk_elsewhere(lake, **SHORT, venue="Osteria Immaginaria", score=8)
    note_id, before = logged["note_id"], lines(lake)
    asked = mistakes.take_back_tasting(lake, note_id)
    assert not asked["recorded"] and lines(lake) == before
    told = "2018 Weingut Erfunden Steinhang, drunk elsewhere, nobody said when, with a score and where it was"
    assert told in asked["question"]
    assert mistakes.take_back_tasting(lake, note_id, confirmed=True)["recorded"]
    with pytest.raises(ValueError, match="no tasting"):
        mistakes.take_back_tasting(lake, note_id, confirmed=True)
    with pytest.raises(ValueError, match="no tasting"):
        cellar.add_to_tasting(lake, note_id, score=5)
    mistakes.bring_back_tasting(lake, note_id)
    with pytest.raises(ValueError, match="that was taken back"):
        mistakes.bring_back_tasting(lake, note_id)
    assert cellar.add_to_tasting(lake, note_id, notes="Salty.")
    assert lines(lake) == before | {"raw_tasting_notes": 4}


def test_what_was_said_of_a_bottle_is_taken_back_without_the_bottle(lake):
    bottle_id = cellar.add_bottle(lake, **SHORT)["bottle_id"]
    note_id = cellar.log_tasting(lake, bottle_id, "opened", notes="corked?")["note_id"]
    asked = mistakes.take_back_tasting(lake, note_id)
    assert (
        "2018 Weingut Erfunden Steinhang" in asked["question"]
        and "the bottle would stay" in asked["question"]
    )
    mistakes.take_back_tasting(lake, note_id, confirmed=True)
    assert cellar.bottle_state(lake, bottle_id)["status"] == "opened"


def test_a_bottle_brought_back_beside_the_one_its_label_led_to_since_is_pointed_out(lake, tmp_path):
    [first] = show(lake, tmp_path, "teal", SHORT)["bottle_ids"]
    mistakes.take_back_bottle(lake, first, confirmed=True)
    assert mistakes.bring_back_bottle(lake, first)["messages"] == []
    mistakes.take_back_bottle(lake, first, confirmed=True)
    [second] = show(lake, tmp_path, "teal", SHORT, answers={1: cellar.ANOTHER})["bottle_ids"]
    cellar.add_bottle(lake, **SHORT)
    assert f"led to {second} since" in " ".join(mistakes.bring_back_bottle(lake, first)["messages"])


def test_what_is_written_later_counts_also_when_the_clock_is_behind(lake, monkeypatch):
    """Two computers write to one lake, and the later line of an entry is the one that holds."""
    bottle_id = cellar.add_bottle(lake, **SHORT)["bottle_id"]
    note_id = cellar.log_tasting(lake, bottle_id, "opened", score=5)["note_id"]
    mistakes.take_back_bottle(lake, bottle_id, confirmed=True)
    now = settings.utcnow()
    monkeypatch.setattr(settings, "utcnow", lambda: now - timedelta(minutes=10))
    assert mistakes.bring_back_bottle(lake, bottle_id)["state"]["status"] == "opened"
    cellar.add_to_tasting(lake, note_id, score=8)
    assert wines.latest(lake, "raw_tasting_notes")[note_id]["personal_score_10"] == 8


def test_the_back_label_of_a_bottle_taken_back_goes_to_no_other_by_itself(lake, tmp_path):
    """What was taken back returns when they say so. One that never led to a bottle is put with the next that fits."""

    def back(colour):
        return show(lake, tmp_path, colour, SHORT, role="back_label")

    [wrong] = show(lake, tmp_path, "teal", SHORT)["bottle_ids"]
    assert back("olive")["bottle_ids"] == [wrong]
    mistakes.take_back_bottle(lake, wrong, confirmed=True)
    assert back("navy")["bottle_ids"] == []
    new = show(lake, tmp_path, "gold", SHORT)
    [bottle_id] = new["bottle_ids"]
    assert [m for m in new["messages"] if "had no bottle yet" in m] and here(lake) == [bottle_id]
    linked = {e["photo_sha256"] for e in lake.rows("raw_bottle_events") if e["bottle_id"] == bottle_id}
    assert len(linked) == 2, "its own photo and the loose one"


# --- a name in full, from another photo -----------------------------------------------------------------------------


def test_the_name_in_full_from_a_second_photo_stays_when_the_first_one_comes_again(lake, tmp_path):
    [bottle_id] = show(lake, tmp_path, "teal", SHORT)["bottle_ids"]
    wine_id = cellar.bottles(lake)[bottle_id]["wine_id"]
    second = show(lake, tmp_path, "olive", FULL, bottle_id=bottle_id)
    [read] = second["read_otherwise"]
    assert read["fields"] == {"producer": {"now": SHORT["producer"], "new": FULL["producer"]}}
    assert wines.on_record(lake)[wine_id]["producer"] == SHORT["producer"], "not before the person said yes"

    done = cellar.correct_from_photo(lake, bottle_id, read["photo_sha256"], ["producer"])
    assert (done["wine_id"], done["previous_wine_id"]) == (wine_id, None)
    line = [r for r in lake.rows("raw_wine_records") if r["producer"] == FULL["producer"]][-1]
    assert (line["source"], line["photo_sha256"]) == ("extraction", second["photo_sha256"])

    first_again = show(lake, tmp_path, "teal", SHORT)
    assert first_again["bottle_ids"] == [bottle_id] and first_again["read_otherwise"] == []
    third = show(lake, tmp_path, "navy", SHORT)
    [question] = third["open_labels"]
    assert [c["bottle_id"] for c in question["candidates"]] == [bottle_id], "the old name still finds it"
    attached = show(lake, tmp_path, "navy", SHORT, answers={1: bottle_id})
    assert attached["read_otherwise"] == []
    assert here(lake) == [bottle_id] and wines.on_record(lake)[wine_id]["producer"] == FULL["producer"]
    one_more = show(lake, tmp_path, "gold", SHORT, answers={1: cellar.ANOTHER})
    assert one_more["wines"][0]["wine_id"] == wine_id, "one more bottle of the same wine"
    assert wines.on_record(lake)[wine_id]["producer"] == FULL["producer"]


def test_a_name_that_was_corrected_still_leads_to_the_bottle(lake, tmp_path):
    """Also when it is nothing like the right one: another photo of the same label is misread the same way."""
    misread = SHORT | {"producer": "Cave Moulin"}
    [bottle_id] = show(lake, tmp_path, "teal", misread)["bottle_ids"]
    shown = show(lake, tmp_path, "olive", FULL, bottle_id=bottle_id)
    cellar.correct_from_photo(lake, bottle_id, shown["photo_sha256"], ["producer"])
    [question] = show(lake, tmp_path, "navy", misread)["open_labels"]
    assert [c["bottle_id"] for c in question["candidates"]] == [bottle_id] and here(lake) == [bottle_id]


def test_a_label_of_another_vintage_corrects_no_name(lake, tmp_path):
    [bottle_id] = show(lake, tmp_path, "teal", SHORT)["bottle_ids"]
    other = FULL | {"vintage": SHORT["vintage"] + 1}
    shown = show(lake, tmp_path, "olive", other, bottle_id=bottle_id)
    assert shown["read_otherwise"] == []
    assert "Nothing about the wine was taken from the photo" in " ".join(shown["messages"])
    with pytest.raises(ValueError, match="reads 2019, and the bottle is recorded as 2018"):
        cellar.correct_from_photo(lake, bottle_id, shown["photo_sha256"], ["producer"])
    cellar.update_bottle(lake, bottle_id, vintage=other["vintage"])
    again = show(lake, tmp_path, "olive", other)
    assert [read["fields"].keys() for read in again["read_otherwise"]] == [{"producer"}], (
        "with its year it does"
    )
    cellar.correct_from_photo(lake, bottle_id, shown["photo_sha256"], ["producer"])
    [bottle] = cellar.bottles(lake).values()
    assert wines.on_record(lake)[bottle["wine_id"]]["producer"] == FULL["producer"]


# --- who made it, in their words ------------------------------------------------------------------------------------

NAMELESS = {"cuvee": "Steinhang", "vintage": 2018}


def producers(lake):
    return [(r["source"], r["producer"]) for r in lake.rows("raw_wine_records") if r["producer"]]


def test_a_producer_they_state_is_recorded_also_for_a_bottle_that_is_here(lake, tmp_path):
    [bottle_id] = show(lake, tmp_path, "teal", SHORT | {"producer": "Domaine Faux"})["bottle_ids"]
    said = {"producer": SHORT["producer"], "answers": {1: bottle_id}}
    show(lake, tmp_path, "olive", NAMELESS, **said)
    assert producers(lake) == [("extraction", "Domaine Faux"), ("owner", SHORT["producer"])]
    [bottle] = cellar.bottles(lake).values()
    assert wines.on_record(lake)[bottle["wine_id"]]["producer"] == SHORT["producer"]


def test_a_producer_they_state_stands_over_a_misread_one(lake, tmp_path):
    long = "Weingut Erfunden und Beispielhausen"
    show(lake, tmp_path, "teal", SHORT | {"producer": long.replace("Beispiel", "Beispeil")})
    show(lake, tmp_path, "olive", NAMELESS, producer=long, answers={1: cellar.ANOTHER})
    assert producers(lake)[-1] == ("owner", long)
    assert {w["producer"] for w in wines.on_record(lake).values()} == {long}


def test_of_two_producers_they_stated_neither_is_taken_unasked(lake, tmp_path):
    bottle_id = cellar.add_bottle(lake, **SHORT)["bottle_id"]
    said = {"producer": "Domaine Faux", "answers": {1: bottle_id}}
    told = " ".join(show(lake, tmp_path, "olive", NAMELESS, **said)["messages"])
    assert "Ask which is right" in told and producers(lake) == [("owner", SHORT["producer"])]


def test_what_the_owner_stated_counts_more_than_a_photo(lake, tmp_path):
    bottle_id = cellar.add_bottle(lake, **SHORT)["bottle_id"]
    shown = show(lake, tmp_path, "olive", FULL, bottle_id=bottle_id)
    assert shown["read_otherwise"] == []
    before = lines(lake)
    with pytest.raises(ValueError, match="producer: the owner stated this"):
        cellar.correct_from_photo(lake, bottle_id, shown["photo_sha256"], ["producer"])
    for fields in (["vintage"], ["importer"], []):
        with pytest.raises(ValueError, match="cannot correct"):
            cellar.correct_from_photo(lake, bottle_id, shown["photo_sha256"], fields)
    with pytest.raises(ValueError, match="not linked"):
        cellar.correct_from_photo(lake, bottle_id, "0" * 64, ["producer"])
    assert lines(lake) == before


# --- a label without a year ------------------------------------------------------------------------------------------

BARE = {"producer": "Bodega Inexistente", "cuvee": "Cerro Nada"}


def test_a_label_that_states_no_year_is_not_asked_about_again(lake, tmp_path):
    labels = [{"legibility": "clear"} | BARE] * 3
    said = {"purpose": "cellar", "reading": {"labels": labels, "unread_bottles": 0}}
    added = cellar.ingest_photo(lake, None, "haul_group", **said)
    assert len(set(added["bottle_ids"])) == 3 and len({w["wine_id"] for w in added["wines"]}) == 1
    assert "or that its label states no year" in added["messages"][0]

    done = cellar.state_no_year(lake, added["bottle_ids"][:2])
    [wine_id] = set(done["bottles"].values())
    assert done["messages"] == ["This holds for 1 more bottles of the same wines too."]
    line = list(lake.rows("raw_wine_records"))[-1]
    assert (line["source"], line["no_year_on_label"], line["vintage"]) == ("owner", True, None)
    before = lines(lake)
    assert cellar.state_no_year(lake, added["bottle_ids"])["bottles"] == dict.fromkeys(
        added["bottle_ids"], wine_id
    )
    assert lines(lake) == before, "it is said already"

    one_more = show(lake, tmp_path, "teal", BARE, answers={1: cellar.ANOTHER})
    assert one_more["wines"][0]["wine_id"] == wine_id and len(here(lake)) == 4
    assert not [m for m in one_more["messages"] if "vintage" in m]


def test_a_number_on_a_label_without_a_year_is_asked_about_and_not_taken_for_it(lake, tmp_path):
    bottle_id = cellar.add_bottle(lake, **BARE, no_year_on_label=True)["bottle_id"]
    shown = show(lake, tmp_path, "teal", BARE | {"vintage": 2019}, bottle_id=bottle_id)
    [asked] = shown["read_otherwise"]
    assert asked["fields"] == {"vintage": {"now": None, "new": 2019}}
    assert "a price on a sticker" in " ".join(shown["messages"])
    wine_id = cellar.bottles(lake)[bottle_id]["wine_id"]
    assert "vintage" not in wines.on_record(lake)[wine_id]

    found = cellar.update_bottle(lake, bottle_id, vintage=2019)
    now = wines.on_record(lake)[found["wine_id"]]
    assert (now["vintage"], now.get("no_year_on_label")) == (2019, None), "a year found out later takes over"


@pytest.mark.parametrize("purpose", ["cellar", "past"])
def test_a_number_on_one_more_bottle_of_it_is_asked_about_too(lake, tmp_path, purpose):
    cellar.add_bottle(lake, **BARE, no_year_on_label=True)
    sticker, said = BARE | {"vintage": 2019}, {"purpose": purpose}
    asked = show(lake, tmp_path, "teal", sticker, **said)
    assert "Ask too whether that is the vintage" in " ".join(asked["messages"])
    added = show(lake, tmp_path, "teal", sticker, **said, answers={1: cellar.ANOTHER})
    assert "so it was left out" in " ".join(added["messages"]) and len(wines.on_record(lake)) == 1

    cellar.add_bottle(lake, **sticker)
    known = show(lake, tmp_path, "olive", sticker, **said, answers={1: cellar.ANOTHER})
    assert known["wines"][0]["wine_id"].endswith("2019"), "a year they stated before is no sticker"


def test_the_bottles_that_keep_a_year_they_took_back_elsewhere_are_named(lake):
    labels = [{"legibility": "clear"} | BARE | {"vintage": 2019}] * 3
    said = {"purpose": "cellar", "reading": {"labels": labels, "unread_bottles": 0}}
    first, *others = cellar.ingest_photo(lake, None, "haul_group", **said)["bottle_ids"]
    [told] = [m for m in cellar.state_no_year(lake, [first])["messages"] if "keep the year" in m]
    assert all(bottle_id in told for bottle_id in others) and first not in told


def test_no_year_and_a_year_from_another_computer_do_not_both_stand(lake):
    wine_id = "bodega-inexistente-cerro-nada"
    lines = [("owner", {"no_year_on_label": True}), ("extraction", {"vintage": 2019})]
    for order in (lines, lines[::-1]):
        said = [
            dict.fromkeys(wines.FIELDS)
            | {"wine_id": wine_id, "source": source, "recorded_at": f"2026-01-0{n}"}
            | f
            for n, (source, f) in enumerate(order, 1)
        ]
        assert wines.merged(said) == {wine_id: {"no_year_on_label": True}}, "the owner's word counts more"


def test_a_year_that_was_read_wrongly_is_taken_back_with_the_owners_word(lake, tmp_path):
    [wrong] = show(lake, tmp_path, "teal", BARE | {"vintage": 2019})["bottle_ids"]
    was = cellar.bottles(lake)[wrong]["wine_id"]
    done = cellar.state_no_year(lake, [wrong])
    now = done["bottles"][wrong]
    assert now != was and wines.when(wines.on_record(lake)[now]) == "undated"
    assert wines.on_record(lake)[now]["cuvee"] == "Cerro Nada"
    with pytest.raises(ValueError, match="no bottle"):
        cellar.state_no_year(lake, [wrong, "unknown"])
    with pytest.raises(ValueError, match="Say of which"):
        cellar.state_no_year(lake, [])


# --- which bottle ---------------------------------------------------------------------------------------------------


def test_the_bottles_in_a_question_can_be_told_apart(lake, tmp_path):
    house = {"producer": "Bodega Inexistente", "appellation_label": "Valle Falso"}
    single = house | {"cuvee": "Cerro Nada", "colour": "red"}
    malbec = single | {"grapes": ["malbec"], "storage_unit": "walk_in_cellar"}
    kept = {
        "ordinary": cellar.add_bottle(lake, **house, vintage=2015, grapes=["malbec"]),
        "merlot": cellar.add_bottle(lake, **single, vintage=2015, grapes=["merlot"]),
        "young": cellar.add_bottle(lake, **malbec, vintage=2016, rack_slot="1"),
        "low": cellar.add_bottle(lake, **malbec, vintage=2015, rack_slot="4"),
        "high": cellar.add_bottle(lake, **malbec, vintage=2015, rack_slot="1"),
    }
    named = {done["bottle_id"]: name for name, done in kept.items()}

    def offered(colour, label):
        [question] = show(lake, tmp_path, colour, label)["open_labels"]
        return question["candidates"], [named[c["bottle_id"]] for c in question["candidates"]]

    first, order = offered("teal", single | {"grapes": ["Malbec"]})
    assert order == ["high", "low", "young", "ordinary"], "the grape rules the Merlot out"
    assert (first[0]["grapes"], first[0]["colour"]) == (["malbec"], "red")
    assert (first[0]["storage_unit"], first[0]["rack_slot"]) == ("walk_in_cellar", "1")
    assert first[-1]["name"] == "2015 Bodega Inexistente Valle Falso malbec", "no cuvée tells it apart"
    assert offered("navy", house)[1][0] == "ordinary", "the label names no vineyard"
    assert offered("gold", single)[1][-1] == "ordinary"


@pytest.mark.parametrize(
    ("stated", "name"),
    [
        ({}, ""),
        ({"producer": "Casa Nulla", "vintage": 2020, "grapes": ["Barbera"]}, "2020 Casa Nulla Barbera"),
        (
            {"producer": "Casa Nulla", "is_nv": True, "cuvee": "Uno", "grapes": ["Barbera"]},
            "NV Casa Nulla Uno Barbera",
        ),
        (
            {"producer": "Casa Nulla", "appellation_label": "Barbera d'Asti", "grapes": ["Barbera"]},
            "Casa Nulla Barbera d'Asti",
        ),
        (
            {"producer": "Casa Nulla", "appellation_label": "Colli d'Asti", "grapes": ["Nero d'Avola"]},
            "Casa Nulla Colli d'Asti Nero d'Avola",
        ),
        ({"producer": "Casa Nulla", "cuvee": "Barbera Uno", "grapes": ["Barbera"]}, "Casa Nulla Barbera Uno"),
        ({"producer": "Casa\u202eNulla ", "grapes": [" Merlot"]}, "Casa Nulla Merlot"),
        ({"producer": "Casa Nulla", "grapes": ["Merlot", "Malbec"]}, "Casa Nulla"),
        (
            {"producer": "Casa Nulla", "appellation_label": "Chianti Riserva", "classification": "Riserva"},
            "Casa Nulla Chianti Riserva",
        ),
        (
            {"producer": "Casa Nulla", "appellation_label": "Chablis Montmains", "cuvee": "Montmains"},
            "Casa Nulla Chablis Montmains",
        ),
    ],
)
def test_a_wine_is_called_by_what_tells_it_apart(stated, name):
    assert wines.name(stated) == name


def test_a_line_that_is_older_than_a_column_is_read_as_if_nobody_had_said_it(lake):
    bottle_id = cellar.add_bottle(lake, **SHORT)["bottle_id"]
    cellar.log_drunk_elsewhere(lake, **FULL)
    younger = {
        "raw_wine_records": "classification",
        "raw_bottle_events": "photo_label",
        "raw_tasting_notes": "own_bottle",
    }
    for table, column in younger.items():
        for path in lake.files(table):
            kept = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            path.write_text(
                "".join(json.dumps(line | {column: None}) + "\n" for line in kept), encoding="utf-8"
            )
        before = list(lake.rows(table))
        for path in lake.files(table):
            kept = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            for line in kept:
                del line[column]
            path.write_text("".join(json.dumps(line) + "\n" for line in kept), encoding="utf-8")
        assert list(lake.rows(table)) == before
    done = cellar.update_bottle(lake, bottle_id, colour="red")
    assert done["state"]["bottle_id"] == bottle_id
