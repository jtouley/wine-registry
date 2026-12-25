"""Asking for a photo of a bottle whose vintage is not known, over invented bottles."""

from __future__ import annotations

from datetime import datetime

import pytest

from wine_registry.recs import GOOD, VERY_GOOD, reminders

NOW = datetime(2026, 1, 2)
STRONG, WEAK = VERY_GOOD, GOOD


@pytest.fixture
def shelved(tables, lake):
    """`shelved({...}, undated=("hill",))`: bottles by the columns that matter, and the wines without a vintage."""

    def build(*bottles, undated=("hill",)):
        standing = {"wine_id": "hill", "status": "in_cellar", "storage_unit": "basement_fridge_1"}
        here = [
            standing | {"display_name": f"Château {b.get('wine_id', 'hill').title()}"} | b for b in bottles
        ]
        queue = [{"item_id": w, "kind": "unknown_vintage", "wine_id": w} for w in undated]
        return tables(mart_cellar_current=here, mart_review_queue=queue)

    return build


@pytest.fixture
def photographed(lake):
    """Link photos to a bottle: `photographed(con, "a", "front_label", "back_label")`."""

    def link(con, bottle_id, *roles):
        for seq, role in enumerate(roles, 1):
            sha = f"{seq}{ord(bottle_id):x}".ljust(64, "0")
            uri = f"hf://datasets/someone/cellar/blobs/images/{sha[:2]}/{sha}.jpg"
            photo = {"photo_sha256": sha, "hf_blob_uri": uri, "media_type": "image/jpeg", "photo_role": role}
            photo |= {"extraction_status": "skipped", "captured_at": NOW, "captured_at_source": "ingest"}
            lake.append("raw_bottle_photos", [photo | {"ingested_at": NOW}])
            con.execute(
                "INSERT INTO fct_cellar_inventory (bottle_id, event_seq, photo_sha256) VALUES (?, ?, ?)",
                [bottle_id, seq, sha],
            )

    return link


def pick(bottle_id, fit, wine_id="hill"):
    return {"bottle_id": bottle_id, "wine_id": wine_id, "fit": fit}


# --- the list -------------------------------------------------------------------------------------------------------


def test_the_list_says_where_the_bottle_is_what_to_photograph_and_the_way_out(shelved):
    con = shelved({"bottle_id": "a", "rack_slot": "B2"}, {"bottle_id": "b", "wine_id": "dated"})
    [reminder] = reminders.missing_vintages(con)
    assert reminder["text"] == (
        '"Château Hill" has no vintage on record, so it is not known whether it is ready to drink. Photograph the front'
        " label, the neck label, the back label or the capsule (basement fridge 1, slot B2). If no year is printed"
        " anywhere, not even on the cork, say so, and nobody asks again."
    )
    [bottle] = reminder["bottles"]
    assert (bottle["bottle_id"], bottle["storage_unit"], bottle["rack_slot"]) == (
        "a",
        "basement_fridge_1",
        "B2",
    )
    assert bottle["photos"] == []


def test_a_photo_that_exists_is_named_and_not_asked_for_again(shelved, photographed):
    con = shelved({"bottle_id": "a"})
    photographed(con, "a", "front_label", "back_label")
    [reminder] = reminders.missing_vintages(con)
    [bottle] = reminder["bottles"]
    assert [p["photo_role"] for p in bottle["photos"]] == ["front_label", "back_label"]
    assert bottle["photograph"] == ["neck label", "capsule"]
    assert "Photograph the neck label or the capsule (" in reminder["text"]


@pytest.mark.parametrize(
    ("close_ups", "status", "left"),
    [
        (0, "in_cellar", ["neck label", "capsule"]),
        (1, "in_cellar", ["part of the neck that no photo shows yet"]),
        (2, "in_cellar", []),
        (2, "opened", ["cork end"]),
        (3, "opened", []),
    ],
)
def test_a_close_up_shows_one_place_on_the_neck(shelved, photographed, close_ups, status, left):
    con = shelved({"bottle_id": "a", "status": status})
    photographed(con, "a", "front_label", "back_label", *["close_up"] * close_ups)
    [reminder] = reminders.missing_vintages(con)
    assert reminder["bottles"][0]["photograph"] == left
    [firm] = reminders.for_picks(con, [pick("a", STRONG)])
    [note] = reminders.for_picks(con, [pick("a", WEAK)])
    for text in (reminder["text"], firm["text"], note["text"]):
        assert ("hotograph the" in text) == bool(left) and "o year is printed anywhere" in text
        assert ("photos of every place" in text) != bool(left)


def test_only_the_bottle_that_lacks_a_photo_is_asked_about(shelved, photographed):
    con = shelved({"bottle_id": "a", "rack_slot": "A1"}, {"bottle_id": "b", "rack_slot": "A2"})
    photographed(con, "a", "front_label", "back_label", "close_up", "close_up")
    [reminder] = reminders.missing_vintages(con)
    assert "slot A2" in reminder["text"] and "slot A1" not in reminder["text"]


def test_the_cork_is_asked_for_only_once_it_is_out(shelved):
    con = shelved({"bottle_id": "a"}, {"bottle_id": "b", "status": "opened"})
    [reminder] = reminders.missing_vintages(con)
    assert ["cork end" in b["photograph"] for b in reminder["bottles"]] == [False, True]


def test_two_bottles_of_a_wine_make_one_reminder_that_names_both(shelved, photographed):
    con = shelved({"bottle_id": "a", "rack_slot": "A1"}, {"bottle_id": "b", "storage_unit": None})
    photographed(con, "a", "front_label", "back_label")
    [listed] = reminders.missing_vintages(con)
    assert [b["bottle_id"] for b in listed["bottles"]] == ["a", "b"]
    assert "each of its 2 bottles, since each could be another year" in listed["text"]
    assert (
        "basement fridge 1, slot A1: the neck label or the capsule; not placed yet: the front"
        in listed["text"]
    )
    [firm] = reminders.for_picks(con, [pick("a", STRONG), pick("b", STRONG)])
    assert "Before you open one, photograph each of its 2 bottles" in firm["text"]
    [note] = reminders.for_picks(con, [pick("a", WEAK), pick("b", WEAK)])
    assert "photograph the neck label or the capsule of each of its 2 bottles" in note["text"]
    assert [b["bottle_id"] for b in note["bottles"]] == ["a", "b"]


def test_a_non_vintage_wine_and_a_bottle_already_drunk_are_not_asked_about(shelved):
    """The review queue goes on naming a wine whose last bottle was drunk."""
    con = shelved({"bottle_id": "nv", "wine_id": "fizz"}, undated=("drunk",))
    assert reminders.missing_vintages(con) == []
    assert reminders.for_picks(con, [pick("nv", 99, "fizz"), pick("gone", 99, "drunk")]) == []


def test_the_reminder_goes_for_the_bottle_whose_vintage_is_stated(shelved):
    con = shelved({"bottle_id": "a"}, {"bottle_id": "b"})
    con.execute("UPDATE mart_cellar_current SET wine_id = 'hill-2019' WHERE bottle_id = 'a'")
    assert reminders.for_picks(con, [pick("a", 99, "hill-2019")]) == []
    [left] = reminders.missing_vintages(con)
    assert [b["bottle_id"] for b in left["bottles"]] == ["b"]


# --- with an answer -------------------------------------------------------------------------------------------------


def test_a_strong_pick_is_asked_for_before_it_is_opened(shelved):
    [reminder] = reminders.for_picks(shelved({"bottle_id": "a"}), [pick("a", STRONG)])
    assert reminder["strong"]
    assert reminder["text"].startswith(
        '"Château Hill" is a very good match, but its vintage is missing, so it is not known whether it is'
        " ready to drink. Before you open it, photograph the front label"
    )
    assert reminder["text"].endswith("say so, and nobody asks again.")


def test_a_weak_pick_gets_one_short_sentence(shelved):
    [reminder] = reminders.for_picks(shelved({"bottle_id": "a"}), [pick("a", WEAK)])
    assert not reminder["strong"]
    assert reminder["text"] == (
        'The vintage of "Château Hill" is missing: photograph the front label, the neck label, the back label or the'
        " capsule, or say that no year is printed anywhere."
    )


def test_strong_picks_come_first_and_every_bottle_shown_has_its_reminder(shelved):
    names = [f"wine-{i}" for i in range(6)]
    con = shelved(*({"bottle_id": n, "wine_id": n} for n in names), undated=names)
    picks = [pick(n, WEAK, n) for n in names[:-1]] + [pick(names[-1], STRONG, names[-1])]
    assert [r["wine_id"] for r in reminders.for_picks(con, picks)] == [names[-1], *names[:-1]]


def test_a_row_of_the_cellar_without_a_fit_or_an_urgency_is_no_strong_pick(shelved):
    con = shelved({"bottle_id": "a"})
    [reminder] = reminders.for_picks(con, [{"bottle_id": "a", "wine_id": "hill"}])
    assert not reminder["strong"]


def test_in_the_queue_a_bottle_to_drink_at_once_is_the_strong_one(shelved):
    con = shelved(
        {"bottle_id": "a", "status": "opened"},
        {"bottle_id": "b", "wine_id": "vale"},
        undated=("hill", "vale"),
    )
    queue = [
        {"bottle_id": "b", "wine_id": "vale", "urgency_tier": "UNKNOWN"},
        {"bottle_id": "a", "wine_id": "hill", "urgency_tier": "DRINK_IMMEDIATELY"},
    ]
    first, second = reminders.for_picks(con, queue)
    assert first["strong"] and 'Hill" is one of the first to drink now, but' in first["text"]
    assert "Before you finish it, photograph" in first["text"] and "or the cork end" in first["text"]
    assert not second["strong"]


def queued(con, *bottles):
    """The queue: bottle_id, wine_id and any other columns of each bottle, most urgent first."""
    for n, (bottle_id, wine_id, *more) in enumerate(bottles, 1):
        row = {"bottle_id": bottle_id, "wine_id": wine_id, "urgency_tier": "ENJOY_NOW", "queue_position": n}
        row |= more[0] if more else {}
        marks = ", ".join("?" * len(row))
        con.execute(f"INSERT INTO mart_drink_now ({', '.join(row)}) VALUES ({marks})", list(row.values()))  # noqa: S608 - invented rows in the test's own database
    return con


def test_a_bottle_the_queue_shows_gets_its_reminder_and_no_line(shelved):
    con = queued(shelved({"bottle_id": "a"}, {"bottle_id": "b"}), ("a", "hill"), ("b", "hill"))
    answer = reminders.with_queue(con, limit=1)
    assert [r["wine_id"] for r in answer["reminders"]] == ["hill"]
    assert "others_without_a_vintage" not in answer, "the reminder names both bottles of the wine"


@pytest.mark.parametrize(
    ("others", "line"),
    [
        (
            1,
            "1 other bottle has no vintage on record and can't be judged by age without a year. The cellar check lists it.",
        ),
        (
            2,
            "2 other bottles have no vintage on record and can't be judged by age without a year. The cellar check lists them.",
        ),
    ],
)
def test_bottles_the_queue_does_not_show_are_only_counted(shelved, others, line):
    undated = [{"bottle_id": f"u{n}", "wine_id": f"undated{n}"} for n in range(others)]
    con = shelved({"bottle_id": "a", "wine_id": "dated"}, *undated, undated=[b["wine_id"] for b in undated])
    queued(con, ("a", "dated"), *[(b["bottle_id"], b["wine_id"]) for b in undated])
    answer = reminders.with_queue(con, limit=1)
    assert answer["reminders"] == [] and answer["others_without_a_vintage"] == line


def test_nothing_is_said_when_every_bottle_has_its_vintage(shelved):
    con = queued(shelved({"bottle_id": "a", "wine_id": "dated"}, undated=()), ("a", "dated"))
    answer = reminders.with_queue(con, limit=1)
    assert answer["reminders"] == [] and "others_without_a_vintage" not in answer


def test_the_others_are_not_counted_for_a_style_they_may_not_be_of(shelved):
    con = shelved({"bottle_id": "a", "wine_id": "dated", "colour": "red"}, {"bottle_id": "u"})
    queued(con, ("a", "dated"), ("u", "hill"))
    assert "others_without_a_vintage" in reminders.with_queue(con, limit=1)
    assert "others_without_a_vintage" not in reminders.with_queue(con, limit=1, style="red")


# --- the groups of the queue ----------------------------------------------------------------------------------------


COLD = {"storage_temp_c": 11.0, "serve_temp_min_c": 16.0, "serve_temp_max_c": 18.0, "decant_minutes": 60}


def groups(answer):
    names = ("queue", "past_their_window", "without_a_window")
    return tuple([b["bottle_id"] for b in answer[name]] for name in names)


def test_what_may_be_over_and_what_nobody_knows_are_kept_apart_from_the_best_right_now(shelved):
    here = [{"bottle_id": b, "wine_id": b} for b in ("over", "best", "new", "old")]
    here[2] |= {"purchase_date": "2024-05-01"}
    here[3] |= {"purchase_date": "2020-05-01"}
    here[0] |= {"drink_status": "PAST_PEAK"}
    con = shelved(*here, undated=())
    past = {"drink_status": "PAST_PEAK", "urgency_tier": "DRINK_IMMEDIATELY", "serving_warning": "Taste it."}
    unknown = {"urgency_tier": "UNKNOWN", "reason": "No drinking window: its grape is not known."}
    here = (
        ("over", "over", past | COLD),
        ("best", "best", COLD),
        ("new", "new", unknown),
        ("old", "old", unknown),
    )
    answer = reminders.with_queue(queued(con, *here), limit=1)
    assert groups(answer) == (["best"], ["over"], ["old"]), "each group has room of its own"
    assert "2 of the bottles" in answer["window_note"] and "no order of urgency" in answer["window_note"]
    assert answer["without_a_window"][0]["reason"] == unknown["reason"]
    assert [answer[g][0]["decant_minutes"] for g in ("queue", "past_their_window")] == [60, None]


def test_an_open_bottle_whose_window_has_ended_is_finished_first(shelved):
    con = shelved({"bottle_id": "a", "status": "opened", "drink_status": "PAST_PEAK"}, undated=())
    con.execute("UPDATE mart_cellar_current SET as_of = current_date")
    con.execute(
        "INSERT INTO fct_cellar_inventory (bottle_id, event_type, occurred_at) VALUES ('a', 'opened', current_date - 1)"
    )
    row = {"drink_status": "PAST_PEAK", "urgency_tier": "DRINK_IMMEDIATELY"} | COLD
    answer = reminders.with_queue(queued(con, ("a", "hill", row)), limit=5)
    assert groups(answer) == (["a"], [], [])
    assert answer["queue"][0]["decant_minutes"] == 0


def test_the_queue_says_how_long_to_warm_a_bottle_and_nothing_without_both_temperatures(shelved):
    con = shelved({"bottle_id": "a"}, {"bottle_id": "b"}, undated=())
    queued(con, ("a", "hill", COLD), ("b", "hill", COLD | {"serve_temp_min_c": None}))
    known, unknown = reminders.with_queue(con, limit=5)["queue"]
    assert known["lead_time"]["action"] == "take_out" and "rough estimate" in known["lead_time"]["text"]
    assert unknown["lead_time"] is None


def test_the_queue_gives_no_time_for_a_storage_temperature_that_nobody_stated(shelved):
    con = shelved({"bottle_id": "a"} | {k: v for k, v in COLD.items() if k == "storage_temp_c"}, undated=())
    con.execute("UPDATE mart_cellar_current SET storage_temp_basis = 'assumed'")
    queued(con, ("a", "hill", COLD | {"storage_temp_basis": "assumed"}))
    [bottle] = reminders.with_queue(con, limit=5)["queue"]
    assert bottle["lead_time"] is None and bottle["serve"].startswith("16-18 °C")


def test_a_window_the_owner_stated_is_not_called_unknown(shelved):
    con = shelved({"bottle_id": "a", "drink_from": 2024})
    [reminder] = reminders.for_picks(con, [pick("a", STRONG)])
    assert "the peak years you gave cannot be compared" in reminder["text"]
    assert "not known whether" not in reminder["text"]
