"""What a person says about wine: kept word for word, read apart, taken back and replaced."""

from __future__ import annotations

import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from wine_registry import contracts, ontology, queries, settings, warehouse
from wine_registry.ingest import cellar, change, mistakes, wines
from wine_registry.lake import Lake
from wine_registry.taste import kinds, names, origins, phrases, remarks, telling, vocabulary

SAID = "Loved how crisp the Essai was, but a bit too much oak. Better with fish than the Quillo"


def aspect(kind: str, quote: str, term: str | None = None, **fields: Any) -> dict[str, Any]:
    stated = {"feeling": "liked", "strength": "plain", "sureness": "clear"}
    return {"aspect_kind": kind, "term": term, "quote": quote} | stated | fields


CRISP = aspect("word", "how crisp", "crisp", strength="strong")
OAKY = aspect("word", "oaky", "oaky", feeling="disliked")
OAK = aspect("axis", "a bit too much oak", "oak_level", amount="a_lot", feeling="disliked", strength="slight")


@pytest.fixture
def bottle_id(lake: Lake) -> str:
    return cellar.add_bottle(lake, producer="Mas Essai", appellation_label="Chablis", vintage=2021)[
        "bottle_id"
    ]


def readings(lake: Lake) -> list[dict[str, Any]]:
    return list(lake.rows("raw_taste_readings"))


# --- keeping a remark ---------------------------------------------------------------------------------------------------


def test_the_words_and_their_reading_are_kept_apart(lake: Lake, bottle_id: str):
    version = vocabulary.to_read()["version"]
    answer = remarks.remember(lake, SAID, [CRISP, OAK], bottle_ids=[bottle_id], instructions=version)
    assert answer["noted"] == "Noted on 2021 Mas Essai Chablis: you love “crisp”; a bit too much oak for you."
    [remark] = lake.rows("raw_taste_remarks")
    assert (remark["words"], remark["about_kind"], remark["about"]) == (SAID, "bottle", [bottle_id])
    assert (remark["said_on"], remark["meant_for"]) == (settings.today().isoformat(), "themselves")
    assert [(r["term"], r["amount"], r["feeling"]) for r in readings(lake)] == [
        ("crisp", None, "liked"),
        ("oak_level", "a_lot", "disliked"),
    ]
    assert {r["remark_id"] for r in readings(lake)} == {answer["remark_id"]}
    assert len({r["reading_id"] for r in readings(lake)}) == 1
    assert {r["instructions"] for r in readings(lake)} == {version}


def test_two_wines_that_only_the_grape_tells_apart_are_named_with_it(lake: Lake):
    maker = {"producer": "Bodega Prueba", "appellation_label": "Rioja", "vintage": 2021}
    noted = {
        remarks.remember(lake, "Loved it", [aspect("whole", "Loved it")], bottle_ids=[bottle["bottle_id"]])[
            "noted"
        ]
        for bottle in (cellar.add_bottle(lake, **maker, grapes=[g]) for g in ("Graciano", "Mazuelo"))
    }
    assert noted == {
        f"Noted on 2021 Bodega Prueba Rioja {grape}: you liked it." for grape in ("Graciano", "Mazuelo")
    }


def test_words_without_a_feeling_about_wine_are_not_kept(lake: Lake):
    answer = remarks.remember(lake, "They sent me another six.")
    assert (answer["remark_id"], answer["noted"]) == (None, "Nothing noted.")
    assert list(lake.rows("raw_taste_remarks")) == []


def test_a_feeling_without_a_term_is_kept_in_their_words(lake: Lake):
    church = aspect("other", "how an old church smells", " old  church ")
    answer = remarks.remember(lake, "Tastes how an old church smells, lovely", [church])
    assert answer["noted"] == "Noted: you like “old church”."
    assert [(r["aspect_kind"], r["term"]) for r in readings(lake)] == [("other", "old church")]


def test_another_wine_judged_in_passing_is_kept_by_its_name(lake: Lake, bottle_id: str):
    words = "The Essai was good, the Quillo even better"
    both = [aspect("whole", "The Essai was good"), aspect("whole", "the Quillo even better", "the Quillo")]
    answer = remarks.remember(lake, words, both, bottle_ids=[bottle_id])
    assert answer["noted"] == "Noted on 2021 Mas Essai Chablis: you liked it; you liked “the Quillo”."
    assert "wine_ids" in answer["messages"][0]


@pytest.mark.parametrize(
    "term, is_another",
    [
        *(("the Essai", False), ("the Chablis", False), ("the one from Sunday", False), ("that wine", False)),
        *(("the other Chablis", True), ("the one from Monday", True), ("the white", True)),
    ],
)
def test_the_wine_itself_is_not_taken_for_another_one(
    lake: Lake, bottle_id: str, term: str, is_another: bool
):
    words = "the Essai and the other Chablis, the white, the one from Sunday and the one from Monday, that wine: great"
    whole = [aspect("whole", "great", term)]
    remarks.remember(lake, words, whole, bottle_ids=[bottle_id], about_name="the Chablis from Sunday")
    assert [r["term"] for r in readings(lake)] == [term if is_another else None]


def test_a_dry_run_shows_the_line_and_writes_nothing(lake: Lake, bottle_id: str):
    answer = remarks.remember(lake, SAID, [CRISP], bottle_ids=[bottle_id], dry_run=True)
    assert (
        answer["remark_id"] is None
        and answer["noted"] == "Noted on 2021 Mas Essai Chablis: you love “crisp”."
    )
    assert list(lake.rows("raw_taste_remarks")) == []
    with pytest.raises(ValueError, match="meant_for"):
        remarks.remember(lake, SAID, [CRISP], meant_for="the neighbour", dry_run=True)


def test_a_call_that_is_sent_twice_is_one_remark(lake: Lake):
    first, second = (remarks.remember(lake, SAID, [CRISP]) for _ in range(2))
    assert first["remark_id"] == second["remark_id"]
    assert (second["noted"], second["aspects"]) == ("This was noted before.", [])
    assert len(list(lake.rows("raw_taste_remarks"))) == len(readings(lake)) == 1
    swap = {"replaces": first["remark_id"]}
    assert len({remarks.remember(lake, SAID, [OAK], **swap)["remark_id"] for _ in range(2)}) == 1


@pytest.mark.parametrize(
    "corrected",
    [
        {"said_on": date(2020, 1, 1)},
        {"meant_for": "someone_else"},
        {"occasion": "with fish"},
        {"kind": "request"},
        {"about_name": "the Quillo"},
    ],
)
def test_a_second_call_that_says_something_else_is_not_dropped(lake: Lake, corrected: dict[str, Any]):
    first = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    second = remarks.remember(lake, SAID, [CRISP], **corrected)["remark_id"]
    assert set(remarks.standing(lake)) == {first, second}
    [field] = corrected
    kept = remarks.standing(lake)[second][field]
    assert kept == (corrected[field] if field != "said_on" else "2020-01-01")


def test_whether_they_meant_any_year_is_kept(lake: Lake, bottle_id: str):
    [wine_id] = wines.on_record(lake)
    whole = [aspect("whole", "Loved")]
    answer = remarks.remember(lake, SAID, whole, wine_ids=[wine_id], any_vintage=True)
    assert answer["noted"] == "Noted on 2021 Mas Essai Chablis, any year: you liked it."
    assert remarks.standing(lake)[answer["remark_id"]]["any_vintage"] is True
    assert remarks.remember(lake, SAID, whole, wine_ids=[wine_id])["remark_id"] != answer["remark_id"]


def test_calls_at_the_same_time_are_one_remark(lake: Lake):
    with ThreadPoolExecutor(6) as at_once:
        ids = {a["remark_id"] for a in at_once.map(lambda _: remarks.remember(lake, SAID, [CRISP]), range(6))}
    assert len(ids) == 1 and set(remarks.standing(lake)) == ids


def test_a_reading_that_cannot_be_kept_leaves_no_remark(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(vocabulary, "checked", lambda *_, **__: [dict.fromkeys(vocabulary.KEPT)])
    with pytest.raises(contracts.ContractError):
        remarks.remember(lake, SAID, [CRISP])
    assert list(lake.rows("raw_taste_remarks")) == []


def test_a_remark_that_was_cut_off_from_its_reading_gets_one(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    """The computer stops between the two files; the assistant sends the same call again."""
    with monkeypatch.context() as stopping:
        rename = Path.replace

        def stops(path: Path, target: Path) -> Path:
            if "taste_readings" in str(target):
                raise OSError("no space left")
            return rename(path, target)

        stopping.setattr(Path, "replace", stops)
        with pytest.raises(OSError, match="no space"):
            remarks.remember(lake, SAID, [CRISP])
    [alone] = remarks.standing(lake)
    assert readings(lake) == []
    answer = remarks.remember(lake, SAID, [CRISP])
    assert (answer["remark_id"], answer["noted"]) == (alone, "Noted: you love “crisp”.")
    assert [r["remark_id"] for r in readings(lake)] == [alone]
    assert len(list(lake.rows("raw_taste_remarks"))) == 1


def test_a_wine_that_is_not_on_record_keeps_the_name_they_gave_it(lake: Lake):
    words = "Best wine I ever had was that Quillo at the lake"
    whole = aspect("whole", "Best wine I ever had", strength="favourite")
    answer = remarks.remember(lake, words, [whole], about_name="that Quillo", occasion="at the lake")
    assert answer["noted"] == "Noted on “that Quillo”: it is your favourite so far."
    [remark] = lake.rows("raw_taste_remarks")
    assert (remark["about"], remark["about_name"], remark["occasion"]) == ([], "that Quillo", "at the lake")


def test_the_names_on_record_are_known_to_the_check(lake: Lake, bottle_id: str):
    """They said "shabli", the reader names the wine in full; the same when the words are read again."""
    [wine_id] = wines.on_record(lake)
    for name, about in (
        ("2021 Mas Essai Chablis", {"bottle_ids": [bottle_id]}),
        ("Mas Essai Chablis", {"wine_ids": [wine_id]}),
        ("Mas Essai", {"winery": "mas essai"}),
    ):
        whole = [aspect("whole", "nice", name)]
        answer = remarks.remember(lake, "nice shabli", whole, **about)
        again = remarks.read_again(lake, answer["remark_id"], whole)
        assert [said["aspects"][0]["term"] for said in (answer, again)] == [None, None], "that very wine"
        with pytest.raises(ValueError, match="did not speak of"):
            remarks.remember(lake, "a nice shabli", whole)


def test_a_comparison_with_a_wine_on_record_shows_no_id(lake: Lake, bottle_id: str):
    [wine_id] = wines.on_record(lake)
    crisper = aspect("word", "crisper than that one", "crisp", amount="a_lot", than=wine_id)
    answer = remarks.remember(lake, "It's crisper than that one", [crisper], about_name="the Quillo")
    assert answer["noted"] == (
        "Noted on “the Quillo”: more “crisp” than 2021 Mas Essai Chablis, which you like."
    )
    assert [r["than"] for r in readings(lake)] == [wine_id]


def test_a_winery_is_spelled_as_on_record(lake: Lake, bottle_id: str):
    good = aspect("whole", "fine by me")
    remarks.remember(lake, "all of mas essai is fine by me", [good], winery="mas  essai")
    [remark] = lake.rows("raw_taste_remarks")
    assert (remark["about_kind"], remark["about"]) == ("winery", ["Mas Essai"])
    remarks.remember(lake, "Quillo is fine by me", [good], winery="Quillo")
    assert [r["about"] for r in lake.rows("raw_taste_remarks")][1] == ["Quillo"]


@pytest.mark.parametrize(
    "about, problem",
    [
        ({"bottle_ids": ["nowhere"]}, "no bottle 'nowhere'"),
        ({"wine_ids": ["nowhere"]}, "no wine 'nowhere'"),
        ({"wine_ids": ["a"], "winery": "b"}, "not several"),
        ({"winery": "Quillo", "any_vintage": True}, "goes with wine_ids"),
        ({"replaces": "nothing"}, "no remark 'nothing'"),
        ({"instructions": "v1"}, "instructions must match"),
        ({"kind": "verdict"}, "kind"),
        ({"occasion": "on the moon"}, "not in their words"),
        ({"said_on": date(2999, 1, 1)}, "still to come"),
    ],
)
def test_what_is_not_on_record_or_not_allowed_writes_nothing(lake: Lake, about: dict[str, Any], problem: str):
    with pytest.raises(ValueError, match=problem):
        remarks.remember(lake, SAID, [CRISP], **about)
    assert list(lake.rows("raw_taste_remarks")) == []


@pytest.mark.parametrize("words", ["", "  ", "x" * 2001])
def test_no_words_and_a_whole_speech_are_refused(lake: Lake, words: str):
    with pytest.raises(ValueError, match="Nothing was written"):
        remarks.remember(lake, words)
    if len(words) > 2:
        remark_id = remarks.remember(lake, SAID, [CRISP])["remark_id"]
        with pytest.raises(ValueError, match="Nothing was written"):
            remarks.take_back(lake, remark_id, words=words)


# --- later lines --------------------------------------------------------------------------------------------------------


def test_a_remark_is_taken_back_by_a_line_and_not_twice(lake: Lake):
    remark_id = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    assert SAID in remarks.take_back(lake, remark_id)["noted"]
    assert remarks.standing(lake) == {}
    assert [line["words"] for line in lake.rows("raw_taste_remarks")] == [SAID, SAID]
    with pytest.raises(ValueError, match="taken back"):
        remarks.take_back(lake, remark_id)
    assert remarks.remember(lake, SAID, [CRISP])["remark_id"] != remark_id  # said again, it counts again


def test_what_was_replaced_stands_again_when_the_later_remark_is_taken_back(lake: Lake):
    merlot = aspect("grape", "Merlot", "Merlot", heard="Merlot")
    old = remarks.remember(lake, "I can't stand Merlot", [merlot | {"feeling": "disliked"}])["remark_id"]
    new = remarks.remember(lake, "Merlot has grown on me", [merlot], replaces=old)["remark_id"]
    assert set(remarks.standing(lake)) == {new}
    remarks.take_back(lake, new)
    assert set(remarks.standing(lake)) == {old}


def test_taking_back_says_what_counts_again(lake: Lake):
    old = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    new = remarks.remember(lake, "Not crisp at all", [OAK | {"quote": "Not"}], replaces=old)["remark_id"]
    [message] = remarks.take_back(lake, new)["messages"]
    assert SAID in message and old in message
    assert remarks.take_back(lake, old)["messages"] == []


def test_the_last_line_tells_what_was_said_and_when_it_was_taken_back(lake: Lake, bottle_id: str):
    today = settings.today()
    days = [today - timedelta(days=9), today - timedelta(days=2)]
    remark_id = remarks.remember(lake, SAID, [CRISP], bottle_ids=[bottle_id], said_on=days[0])["remark_id"]
    [first] = lake.rows(remarks.REMARKS)
    with pytest.raises(ValueError, match="still to come"):
        remarks.take_back(lake, remark_id, said_on=settings.latest_day() + timedelta(days=1))
    remarks.take_back(lake, remark_id, words=" no, forget that ", said_on=days[1])
    *_, last = lake.rows(remarks.REMARKS)
    assert first["noted_at"] == first["recorded_at"] < last["recorded_at"]
    changed = {
        "taken_back": True,
        "taken_back_on": days[1].isoformat(),
        "taken_back_words": "no, forget that",
    }
    assert last == first | changed | {"recorded_at": last["recorded_at"]}


def test_what_somebody_else_wrote_is_theirs_only_after_a_yes(lake: Lake):
    """Statement by statement: what isn't so is taken back, and none of it takes the place of their own words."""
    crisp, oaky = aspect("word", "crisp", "crisp"), aspect("word", "oaky", "oaky", feeling="disliked")
    own = remarks.remember(lake, "I like them crisp", [crisp])["remark_id"]
    passed_on = {"said_by": "another_assistant"}
    said = remarks.remember(lake, "You avoid oaky wine", [oaky], **passed_on)
    assert said["noted"].startswith("Noted as another assistant put it, not yet from you: ")
    with pytest.raises(ValueError, match="theirs, and only they replace it"):
        remarks.remember(lake, "You avoid oaky wine", [oaky], replaces=own, **passed_on)
    with pytest.raises(ValueError, match="only their own words correct"):
        remarks.remember(lake, "You avoid oaky wine", [oaky], corrects=[own], **passed_on)
    with pytest.raises(ValueError, match="in their own words already"):
        remarks.vouch(lake, [said["remark_id"], own])
    assert remarks.standing(lake)[said["remark_id"]]["confirmed_on"] is None
    for _ in range(2):
        assert remarks.vouch(lake, [said["remark_id"]])["noted"] == "Yours now: “You avoid oaky wine”."
    assert len(list(lake.rows(remarks.REMARKS))) == 3, "a second yes writes nothing"
    now = remarks.standing(lake)[said["remark_id"]]
    assert now["confirmed_on"] == settings.today().isoformat() and now["words"] == "You avoid oaky wine"
    assert "another assistant" not in remarks.read_again(lake, said["remark_id"], [oaky])["noted"]
    with pytest.raises(ValueError, match="theirs, and only they replace it"):
        remarks.remember(lake, "You love oaky wine", [oaky], replaces=said["remark_id"], **passed_on)
    remarks.take_back(lake, said["remark_id"])
    first, *_, last = (line for line in lake.rows(remarks.REMARKS) if line["remark_id"] == said["remark_id"])
    assert (last["noted_at"], last["confirmed_on"]) == (first["noted_at"], now["confirmed_on"])


def test_a_later_reason_for_one_wine_leaves_the_earlier_words_standing(lake: Lake, bottle_id: str):
    first = {"bottle_ids": [bottle_id], "said_on": settings.today()}
    old = remarks.remember(lake, "I found it too oaky", [aspect("word", "oaky", "oaky")], **first)[
        "remark_id"
    ]
    general = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    by_name = remarks.remember(lake, SAID, [CRISP], about_name="the Essai")["remark_id"]
    other = cellar.add_bottle(lake, producer="Mas Autre", appellation_label="Chablis")["bottle_id"]
    dull = [aspect("other", "dull", "dull", feeling="disliked")]
    for wrong in (
        {"corrects": [general], "bottle_ids": [bottle_id]},
        {"corrects": [old], "bottle_ids": [other]},
    ):
        with pytest.raises(ValueError, match="is not about this wine"):
            remarks.remember(lake, "It was dull", dull, **wrong)
    with pytest.raises(ValueError, match="no remark 'nothing'"):
        remarks.remember(lake, "It was dull", dull, bottle_ids=[bottle_id], corrects=["nothing"])
    new = remarks.remember(lake, "It was dull", dull, bottle_ids=[bottle_id], corrects=[old, by_name])
    assert (
        new["messages"][0]
        == "“I found it too oaky” stays, but for this wine the reason they give now counts."
    )
    assert set(remarks.standing(lake)) == {old, general, by_name, new["remark_id"]}


def test_a_correction_counts_though_the_clock_is_behind(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    remark_id = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    now = settings.utcnow
    monkeypatch.setattr(settings, "utcnow", lambda: now() - timedelta(minutes=2))
    remarks.read_again(lake, remark_id, [OAK])
    assert [r["term"] for r in remarks.latest_readings(lake)[remark_id]] == ["oak_level"]
    for word in ("replaces", "corrects"):
        first = remarks.remember(lake, f"{word}: oaky", [OAKY], about_name="the Essai")["remark_id"]
        monkeypatch.setattr(settings, "utcnow", lambda: now() - timedelta(minutes=5))
        named = first if word == "replaces" else [first]
        later = remarks.remember(lake, "It was too oaky", [OAKY], about_name="the Essai", **{word: named})
        noted = {line["remark_id"]: line["noted_at"] for line in lake.rows(remarks.REMARKS)}
        assert noted[later["remark_id"]] > noted[first], "of two reasons the later counts"
        remarks.take_back(lake, later["remark_id"])
    remarks.take_back(lake, remark_id)
    assert remark_id not in remarks.standing(lake)


def test_a_correction_outlives_the_wording_of_either_remark(lake: Lake, bottle_id: str):
    """Who puts the later reason in other words still corrects the earlier one, unless it was about another wine."""
    dull = aspect("other", "dull", "dull", feeling="disliked")
    about = {"bottle_ids": [bottle_id]}
    old = remarks.remember(lake, "I found it too oaky", [aspect("word", "oaky", "oaky")], **about)[
        "remark_id"
    ]
    reason = remarks.remember(lake, "Not that, it was dull", [dull], corrects=[old], **about)["remark_id"]
    again = {"words": "It was dull, not oaky", "aspects": [dull], "replaces": reason}
    new = remarks.remember(lake, **again, **about)
    assert new["messages"] == [
        "“I found it too oaky” stays, but for this wine the reason they give now counts."
    ]
    assert remarks.standing(lake)[new["remark_id"]]["corrects"] == [old]
    assert remarks.remember(lake, **again, **about)["remark_id"] == new["remark_id"], "sent twice, noted once"
    other = cellar.add_bottle(lake, producer="Mas Autre", appellation_label="Chablis")["bottle_id"]
    moved = remarks.remember(
        lake, "The other one was dull", [dull], bottle_ids=[other], replaces=new["remark_id"]
    )
    assert remarks.standing(lake)[moved["remark_id"]]["corrects"] is None and moved["messages"] == []


def test_what_was_said_of_a_bottle_outlives_its_entry(lake: Lake, bottle_id: str):
    """That the bottle was entered by mistake takes back nothing of what they said about the wine."""
    old = remarks.remember(
        lake, "I found it too oaky", [aspect("word", "oaky", "oaky")], bottle_ids=[bottle_id]
    )
    wine_id = change.bottles(lake)[bottle_id]["wine_id"]
    mistakes.take_back_bottle(lake, bottle_id, confirmed=True)
    assert "Mas Essai" in remarks.read_again(lake, old["remark_id"], [OAKY])["noted"]
    dull = aspect("other", "dull", "dull", feeling="disliked")
    remarks.remember(lake, "It was dull", [dull], wine_ids=[wine_id], corrects=[old["remark_id"]])


def elsewhere(lake: Lake, tmp_path: Path) -> Lake:
    """The lake of another computer, as far as it is the same."""
    shutil.copytree(lake.root, tmp_path / "elsewhere")
    return Lake(tmp_path / "elsewhere")


def brought_together(lake: Lake, other: Lake) -> None:
    shutil.copytree(other.root / "raw", lake.root / "raw", dirs_exist_ok=True)


def test_the_same_remark_from_two_computers_counts_once(lake: Lake, bottle_id: str, tmp_path: Path):
    other = elsewhere(lake, tmp_path)
    for one in (lake, other):
        remarks.remember(one, SAID, [CRISP], bottle_ids=[bottle_id])
    brought_together(lake, other)
    [remark_id] = remarks.standing(lake)
    remarks.take_back(lake, remark_id)
    assert remarks.standing(lake) == {}


@pytest.mark.parametrize("bottles", [1, 2])
def test_what_is_taken_back_goes_from_the_tasting_too(lake: Lake, bottles: int):
    """The sentence can have been noted when the bottle was opened as well, and would go on standing there."""
    essai = {"producer": "Mas Essai", "appellation_label": "Chablis"}
    held = [cellar.add_bottle(lake, **essai, vintage=2020 + n)["bottle_id"] for n in range(2)]
    for bottle_id in held[:bottles]:
        cellar.log_tasting(lake, bottle_id, "opened", notes="Open for an hour. It was dull!\nWith soup.")
    dull = aspect("other", "dull", "dull", feeling="disliked")
    first = remarks.remember(lake, "It was dull", [dull], bottle_ids=held[:1])["remark_id"]
    remarks.take_back(lake, first)
    notes = {n["bottle_id"]: n["note_text"] for n in wines.latest(lake, change.NOTES).values()}
    assert notes.pop(held[0]) == "Open for an hour. With soup."
    assert list(notes.values()) == ["Open for an hour. It was dull!\nWith soup."] * (bottles - 1)
    remark = remarks.remember(lake, "With soup", [aspect("dish", "With soup", "soup")], bottle_ids=held[:1])
    remarks.remember(lake, "With stew", [aspect("dish", "stew", "stew")], replaces=remark["remark_id"])
    assert remarks.not_noted_yet(lake, held[0], "With stew") == "With stew", "about no wine now"
    assert {
        n["note_text"] for n in wines.latest(lake, change.NOTES).values() if n["bottle_id"] == held[0]
    } == {"Open for an hour."}


@pytest.mark.parametrize(
    "note, left",
    [
        ("Just dull.", None),
        ("just DULL", None),
        ("Open for an hour. Just dull! With soup", "Open for an hour. With soup"),
        ("Just dull, and we poured it away", "Just dull, and we poured it away"),
        ("Dullish", "Dullish"),
        ("Great. Finished it with stew.", "Great. Finished it with stew."),
        ("Loved it", None),
        ("Open for an hour.\nGood with  soup. ", "Open for an hour.\nGood with  soup. "),
        ("  ", "  "),
        (None, None),
    ],
)
def test_a_sentence_that_stands_in_a_remark_is_not_said_twice(note: str | None, left: str | None):
    """Whole sentences only: "Great." isn't in "not great", and is kept beside it. What loses none stays as written."""
    remarks_on_it = ["We opened it. Just dull", "Loved it", "The last one was not great, sorry"]
    assert telling.beyond(note, remarks_on_it) == left


def test_the_same_word_on_another_day_is_another_opinion(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    essai, great = {"producer": "Mas Essai", "appellation_label": "Chablis"}, aspect("whole", "Great")
    long_ago = settings.utcnow() - timedelta(days=300)
    with monkeypatch.context() as then:
        then.setattr(settings, "utcnow", lambda: long_ago)
        held = [cellar.add_bottle(lake, **essai)["bottle_id"] for _ in range(2)]
        cellar.log_tasting(lake, held[0], "opened", notes="Great.")
    today = remarks.remember(lake, "Great", [great], bottle_ids=held[:1])["remark_id"]
    assert remarks.not_noted_yet(lake, held[1], "Great.") is None, "said just now, through both tools"
    remarks.take_back(lake, today)
    assert [n["note_text"] for n in wines.latest(lake, change.NOTES).values()] == ["Great."]
    with monkeypatch.context() as then:
        then.setattr(settings, "utcnow", lambda: long_ago)
        remarks.remember(lake, "Great", [great], bottle_ids=held[:1])
    assert remarks.not_noted_yet(lake, held[1], "Great.") == "Great.", "that was another evening"


def test_the_other_way_round_of_the_same_kind_is_what_they_said_before(lake: Lake, bottle_id: str):
    """Nothing else is: another wine, somebody else's words, or what they feel the same about."""
    against = {"feeling": "disliked"}
    chablis = aspect("place", "Chablis", "Chablis", heard="Chablis")
    old = remarks.remember(
        lake, "Chablis is not for me", [chablis | against | {"quote": "Chablis is not for me"}]
    )
    remarks.remember(lake, "You hate Chablis", [chablis | against], said_by="another_assistant")
    remarks.remember(lake, "Crisp is not for me", [aspect("word", "Crisp", "crisp", **against)])
    remarks.remember(lake, "Too crisp for me", [aspect("word", "crisp", "crisp", **against)], about_name="it")
    answer = remarks.remember(
        lake, "I love Chablis now, so crisp", [chablis, aspect("word", "crisp", "crisp")]
    )
    assert [one["remark_id"] for one in answer["said_before"]] == [old["remark_id"]]
    assert remarks.remember(lake, "Chablis, always", [chablis])["said_before"] == answer["said_before"]
    of_it = remarks.remember(lake, "Loved it", [aspect("whole", "Loved it")], bottle_ids=[bottle_id])
    assert of_it["said_before"] == []
    again = remarks.remember(lake, "A bit crisp", [aspect("word", "crisp", "crisp")], bottle_ids=[bottle_id])
    assert [one["words"] for one in again["said_before"]] == ["Loved it"]


def test_a_change_of_mind_about_a_kind_of_wine_is_about_the_whole_kind(lake: Lake):
    """Who has no taste for red Chablis can love reds, and always did."""

    def said(words: str, feeling: str, of: str | None) -> list[str]:
        both = [aspect("style", "red", "red"), aspect("place", "Chablis", "Chablis", heard="Chablis")]
        read = [one | {"feeling": feeling, "part_of": of} for one in (both if of else both[:1])]
        return [one["words"] for one in remarks.remember(lake, words, read)["said_before"]]

    assert said("No red Chablis for me", "disliked", "red Chablis") == []
    assert said("I love any red", "liked", None) == []
    assert said("I love red Chablis now", "liked", "red Chablis") == ["No red Chablis for me"]
    assert said("No red for me any more", "disliked", None) == ["I love any red"]


@pytest.mark.parametrize("which", [0, 1, 2])
def test_only_the_remark_that_is_named_is_taken_back(lake: Lake, bottle_id: str, which: int):
    """The same words about two wines, and about one of them on another day."""
    quillo = cellar.add_bottle(lake, producer="Quillo", appellation_label="Chablis")["bottle_id"]
    earlier = settings.today() - timedelta(days=40)
    of = [
        remarks.remember(lake, "Loved it", [aspect("whole", "Loved it")], **about)["remark_id"]
        for about in (
            {"bottle_ids": [bottle_id]},
            {"bottle_ids": [bottle_id], "said_on": earlier},
            {"bottle_ids": [quillo]},
        )
    ]
    gone = of.pop(which)
    remarks.take_back(lake, gone)
    assert set(remarks.standing(lake)) == set(of)


def test_a_remark_by_name_that_is_tied_to_its_wine_stays_of_its_day_and_goes_as_one(
    lake: Lake, bottle_id: str
):
    """That it is this wine is no new remark. Put in other words, it would be."""
    then, dull = settings.today() - timedelta(days=30), aspect("other", "dull", "dull", feeling="disliked")
    first = remarks.remember(lake, "Dull, that one", [dull], about_name="that one", said_on=then)["remark_id"]
    tied = remarks.remember(lake, "Dull, that one", [dull], bottle_ids=[bottle_id], replaces=first)
    [line] = remarks.standing(lake).values()
    assert (line["remark_id"], line["said_on"]) == (tied["remark_id"], then.isoformat())
    assert remarks.take_back(lake, tied["remark_id"])["messages"] == [] and remarks.standing(lake) == {}


def test_the_wines_that_they_may_mean(lake: Lake):
    essai = {"producer": "Mas Essai", "appellation_label": "Chablis Premier Cru", "colour": "white"}
    held = [cellar.add_bottle(lake, **essai, vintage=year)["bottle_id"] for year in (2020, 2021)]
    cellar.log_tasting(lake, held[0], "consumed", occurred_at=date(2025, 3, 1))
    cellar.log_drunk_elsewhere(
        lake, producer="Bodega Prueba", appellation_label="Rioja", grapes=["Tempranillo"]
    )

    def found(called: str) -> dict[str, str]:
        return {
            one["wine"].removesuffix(" Chablis Premier Cru"): one["bottles"]
            for one in telling.may_be(lake, called)
        }

    assert found("that Chablis from Friday") == {
        "2020 Mas Essai": "drunk 2025-03-01",
        "2021 Mas Essai": "unopened",
    }
    assert found("the 2021 Chablis") == {"2021 Mas Essai": "unopened"}
    assert (
        [*found("that tempranillo").values()] == ["drunk elsewhere"] == [*found("one of the Riojas").values()]
    )
    assert found("the white Burgundy") == found("that Chablis") and found("the port") == {}
    assert [*found("the Prueva").values()] == ["drunk elsewhere"], "dictated, and misspelt"
    for number in range(telling.MOST_MATCHES):
        cellar.add_bottle(lake, producer=f"Domaine {number}", appellation_label="Chablis")
    assert telling.may_be(lake, "that Chablis") == [], "too many to name"


def test_of_two_corrections_of_one_remark_the_later_counts(lake: Lake, tmp_path: Path):
    old = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    other = elsewhere(lake, tmp_path)
    first = remarks.remember(lake, "It was oaky", [aspect("word", "oaky", "oaky")], replaces=old)["remark_id"]
    remarks.remember(lake, "It was a bit oaky", [aspect("word", "oaky", "oaky")], replaces=first)
    later = remarks.remember(other, "It was flat", [aspect("word", "flat", "flat")], replaces=old)
    brought_together(lake, other)
    assert set(remarks.standing(lake)) == {later["remark_id"]}


@pytest.mark.dbt
@pytest.mark.usefixtures("no_text_model")
def test_what_they_said_last_counts_whatever_noted_it(lake: Lake, tmp_path: Path):
    """The same words noted on two computers, and then replaced or taken back, before the two know of each other or after. In
    Python and in the tables."""

    def said(where: Lake, words: str, **more: Any) -> str:
        return remarks.remember(where, words, [aspect("other", words, words)], **more)["remark_id"]

    chain = said(lake, "a chain", replaces=said(lake, "the first of a chain"))
    other = elsewhere(lake, tmp_path)
    here, there = (
        {
            words: said(where, words)
            for words in ("replaced here", "on both", "alike", "taken back", "again", "later")
        }
        for where in (lake, other)
    )
    said(lake, "the new one", replaces=here["replaced here"])
    said(lake, "the earlier one", replaces=here["on both"])
    said(other, "the later one", replaces=there["on both"])
    alike = [said(where, "not alike", replaces=its["alike"]) for where, its in ((lake, here), (other, there))]
    for remark_id in (alike[0], here["taken back"], here["again"], chain):
        remarks.take_back(lake, remark_id)
    remarks.take_back(other, there["again"])
    said(other, "again")
    said(other, "the end of a chain", replaces=chain)
    brought_together(lake, other)
    [standing] = [key for key, line in remarks.standing(lake).items() if line["words"] == "later"]
    said(lake, "replaced later", replaces=standing)

    standing = remarks.standing(lake)
    assert sorted(line["words"] for line in standing.values()) == [
        *("again", "alike", "replaced later", "the end of a chain", "the later one", "the new one")
    ]
    warehouse.build(lake)
    with warehouse.connect(lake) as con:
        rows = queries.rows(con, "SELECT remark_id FROM fct_taste_aspects")
    assert sorted(row["remark_id"] for row in rows) == sorted(standing)


@pytest.mark.parametrize("confirmed", [False, True])
def test_their_own_words_count_though_somebody_elses_came_later(lake: Lake, tmp_path: Path, confirmed: bool):
    """Neither computer knows of the other when it writes. One has their own words, or their yes."""
    passed_on = {"said_by": "another_assistant"}
    old = remarks.remember(lake, "You avoid oaky wine", [OAKY], **passed_on)["remark_id"]
    other = elsewhere(lake, tmp_path)
    if confirmed:
        remarks.vouch(lake, [old])
        own = old
    else:
        own = remarks.remember(lake, "I do not mind it oaky", [OAKY], replaces=old)["remark_id"]
    remarks.remember(other, "You hate oaky wine", [OAKY], replaces=old, **passed_on)
    brought_together(lake, other)
    assert set(remarks.standing(lake)) == {own}


@pytest.mark.dbt
@pytest.mark.usefixtures("no_text_model")
def test_after_a_change_of_mind_the_first_opinion_is_still_told_with_its_day(lake: Lake):
    """And what they said is found by the names that the wine goes by, whole words only."""
    essai = {"producer": "Mas Essai", "colour": "red", "vintage": 2020}
    held = cellar.add_bottle(lake, **essai, appellation_label="Etna Rosso")["bottle_id"]
    fresh, dull = aspect("other", "fresh", "fresh"), aspect("other", "dull", "dull", feeling="disliked")
    days = [settings.today() - timedelta(days=n) for n in (60, 30, 0)]

    def said(words: str, one: dict[str, Any], day: date, **more: Any) -> str:
        return remarks.remember(lake, words, [one], said_on=day, **more)["remark_id"]

    first = said("Loved it, so fresh", fresh, days[0], about_name="that one")
    tied = said("Loved it, so fresh", fresh, days[0], bottle_ids=[held], replaces=first)
    second = said("A bit dull after all", dull, days[1], bottle_ids=[held], replaces=tied)
    said("I was tired. No, it was dull", dull, days[2], bottle_ids=[held], replaces=second)
    old = said("Cava is dull", dull, days[0])
    said("Cava can be fresh", fresh, days[1])  # noted beside the first, and only then in its place
    said("Cava is fresh", fresh, days[2], replaces=said("Cava can be fresh", fresh, days[1], replaces=old))
    passed_on = said("You find rosé dull", dull, days[0], said_by="another_assistant")
    said("Rosé is fresh", fresh, days[1], replaces=passed_on)
    warehouse.build(lake)
    with warehouse.connect(lake) as con:

        def told(words: str | None = None) -> dict[str, Any]:
            return telling.what_they_said(con, words)

        before = {
            remark["words"]: [(one["said_on"], one["words"]) for one in remark.get("said_before", ())]
            for remark in told()["said"]
        }
        found = {
            words: [remark["words"] for remark in told(words)["said"]]
            for words in ("the Etna Rosso", "red wines", "Sicily", "tire", "loved", "Rosé")
        }
        assert told("Merlot")["in_all"].startswith("3 remarks")
        cut = telling.what_they_said(con, limit=1)
    iso = [day.isoformat() for day in days]
    assert before == {
        "I was tired. No, it was dull": [(iso[1], "A bit dull after all"), (iso[0], "Loved it, so fresh")],
        "Cava is fresh": [(iso[1], "Cava can be fresh"), (iso[0], "Cava is dull")],
        "Rosé is fresh": [],
    }, "somebody else's words are no earlier opinion of theirs"
    of_it = ["I was tired. No, it was dull"]
    by_name = dict.fromkeys(("the Etna Rosso", "red wines", "Sicily", "loved"), of_it)
    assert found == by_name | {"tire": [], "Rosé": ["Rosé is fresh"]}
    assert (cut["count"], cut["left_out"]) == (3, "2 earlier ones: narrow it down by words")


@pytest.mark.dbt
@pytest.mark.usefixtures("no_text_model")
def test_a_corrected_reason_stays_corrected(lake: Lake, tmp_path: Path):
    """In the table, whichever of the two remarks was put in other words later, and on whichever computer."""
    for name in ("Mas Uno", "Mas Dos", "Mas Tres", "Mas Cuatro", "Mas Cinco", "Mas Seis", "Mas Siete"):
        cellar.add_bottle(lake, producer=name, appellation_label="Chablis")
    ids = {wine["producer"]: wine_id for wine_id, wine in wines.on_record(lake).items()}

    def said(where: Lake, name: str, words: str, **more: Any) -> str:
        """Each remark has one thing to say: too oaky, too sweet or dull."""
        term = next(t for t in ("oaky", "sweet", "dull") if t in words)
        kind = {"oaky": "word", "sweet": "style", "dull": "other"}[term]
        one = aspect(kind, term, term, feeling="disliked", amount=None if term == "dull" else "a_lot")
        return remarks.remember(where, words, [one], wine_ids=[ids[name]], **more)["remark_id"]

    def twice(name: str, first: str = "Too oaky") -> tuple[str, str]:
        old = said(lake, name, first)
        return old, said(lake, name, f"Not that, it was dull, the {name}", corrects=[old])

    _, later = twice("Mas Uno")
    said(lake, "Mas Uno", "It was dull, that is all", replaces=later)
    old, _ = twice("Mas Dos")
    said(lake, "Mas Dos", "Far too oaky, I said", replaces=old)
    twice("Mas Tres", "Too sweet")
    old, later = twice("Mas Cuatro")
    said(lake, "Mas Cuatro", "No, it was too oaky after all", replaces=old, corrects=[later])
    old, _ = twice("Mas Cinco")
    said(lake, "Mas Siete", "It was the Siete that was too oaky", replaces=old)
    other = elsewhere(lake, tmp_path)
    old = said(lake, "Mas Seis", "Too oaky")
    said(lake, "Mas Seis", "Not that, it was dull", corrects=[old])
    said(other, "Mas Seis", "Too oaky")
    brought_together(lake, other)

    warehouse.build(lake)
    with warehouse.connect(lake) as con:
        rows = queries.rows(
            con, "SELECT wineries[1] AS winery, term, corrected_by IS NULL AS counts FROM fct_taste_aspects"
        )
    assert {(row["winery"].removeprefix("mas "), row["term"]): row["counts"] for row in rows} == {
        ("uno", "oaky"): False, ("uno", "dull"): True, ("dos", "oaky"): False, ("dos", "dull"): True,
        ("tres", "sweet"): False, ("tres", "dull"): True, ("cuatro", "oaky"): True, ("cuatro", "dull"): False,
        ("siete", "oaky"): True, ("cinco", "dull"): True, ("seis", "oaky"): False, ("seis", "dull"): True,
    }  # fmt: skip
    assert len(rows) == 12


@pytest.mark.dbt
@pytest.mark.usefixtures("no_text_model")
def test_a_new_conversation_finds_what_was_said(lake: Lake, tmp_path: Path):
    """The table has the aspects of the remarks that stand, each with the words, what it is about and whose words they are."""
    essai = {"producer": "Mas Essai", "appellation_label": "Chablis"}
    held = [cellar.add_bottle(lake, **essai, vintage=year)["bottle_id"] for year in (2020, 2021)]
    unplaced = cellar.add_bottle(lake, producer="Bodega Prueba", appellation_label="Nowhere")["bottle_id"]
    wine_of = {key: bottle["wine_id"] for key, bottle in change.bottles(lake).items()}
    bottle, wine = {"bottle_ids": [held[0]]}, {"wine_ids": [wine_of[held[0]]]}
    whole, crisp, oaky = (
        aspect("whole", "Loved"),
        aspect("word", "crisp", "crisp"),
        aspect("word", "oaky", "oaky"),
    )

    def said(words: str, *aspects: dict[str, Any], **about: Any) -> str:
        return remarks.remember(lake, words, aspects, **about)["remark_id"]

    cellar.log_tasting(lake, held[0], "opened", notes="Open for an hour. Loved it, only a bit oaky.")
    hoped = aspect("other", "only", "only", feeling="let_down")
    old = said("Loved it, only a bit oaky", whole, oaky | {"feeling": "mixed"}, hoped, **bottle)
    said(
        "Not oaky, it was dull", aspect("other", "dull", "dull", feeling="disliked"), corrects=[old], **bottle
    )
    said("Loved it whatever the year", whole, any_vintage=True, **wine)
    said(
        "Loved both, whatever the year",
        whole,
        any_vintage=True,
        wine_ids=[wine_of[held[1]], wine_of[unplaced]],
    )
    twice = cellar.add_bottle(lake, producer="Quillo", appellation_label="Chablis", vintage=2019)["bottle_id"]
    said("Loved that one of 2019", whole, bottle_ids=[twice])
    said("Loved it, the 2019", whole, wine_ids=[change.bottles(lake)[twice]["wine_id"]])
    mistakes.take_back_bottle(lake, twice, confirmed=True)
    said(
        "Loved all they make, more than the Quillo",
        whole | {"amount": "a_lot", "than": "the Quillo"},
        winery="mas essai",
    )
    said("Loved the Quillo", whole, about_name="the Quillo")
    said("It let me down", aspect("whole", "let me down", feeling="let_down"), about_name="the Fictif")
    said("Loved this one, and crisp", whole, crisp, bottle_ids=[unplaced])
    said(
        SAID,
        CRISP,
        aspect("whole", "Better with fish than the Quillo", "the Quillo", feeling="mixed"),
        **bottle,
    )
    said(BAROLO, *MISHEARD)
    from_chablis = said(
        FROM_CHABLIS, *kind_of("white from Chablis", ("style", "white"), ("place", "Chablis"))
    )
    said("Hold that white barrel oh back for me", *kind_of("white barrel oh", ("style", "white"), BARREL_OH))
    waits = said("You like crisp wine", crisp, said_by="another_assistant")
    remarks.vouch(
        lake, [said("You avoid oaky wine", oaky | {"feeling": "disliked"}, said_by="another_assistant")]
    )
    remarks.take_back(lake, said("I like it oaky", oaky))
    replaced = said("Crisp is what I like", crisp)
    theirs = [said(f"You like {n} crisp", crisp, said_by="another_assistant") for n in ("it", "them")]
    other = elsewhere(lake, tmp_path)
    remarks.vouch(lake, [theirs[0]])
    said("As crisp as can be", crisp, replaces=theirs[1])
    for remark_id in theirs:
        remarks.remember(other, "You hate it crisp", [crisp], replaces=remark_id, said_by="another_assistant")
    for one, words in ((lake, "Crisp, in summer"), (other, "Crisp, all year")):
        new = remarks.remember(one, words, [crisp | {"quote": "Crisp"}], replaces=replaced)["remark_id"]
        if one is lake:  # put in other words twice here, and once, later, on the other computer
            remarks.remember(one, "Crisp, in spring", [crisp | {"quote": "Crisp"}], replaces=new)
        remarks.remember(one, "Said on both, crisp", [crisp])
        both = remarks.remember(one, "You said crisp on both", [crisp], said_by="another_assistant")
        if one is lake:  # their yes on one computer, before the other noted the same words
            remarks.vouch(one, [both["remark_id"]])
    brought_together(lake, other)
    remarks.read_again(lake, waits, [crisp | {"strength": "strong"}])

    warehouse.build(lake)
    with warehouse.connect(lake) as con:
        rows = queries.rows(con, "SELECT * FROM fct_taste_aspects ORDER BY words, aspect_kind DESC, term")
        told, of_one = (telling.what_they_said(con, words) for words in (None, "Prueba"))
    read = remarks.latest_readings(lake)
    expected = {
        row["aspect_id"]
        for remark_id in remarks.standing(lake)
        for parts in kinds.together(read[remark_id])
        if all(row["name_is"] in (None, names.SAID, names.CONFIRMED) for row in parts)
        for row in parts
    }
    assert {row["aspect_id"] for row in rows} == expected and len(rows) == len(expected) == 24
    by_words = {(row["words"], row["aspect_kind"]): row for row in rows}
    kind = [row["part_of"] for row in rows if row["remark_id"] == from_chablis]
    assert kind == ["white from Chablis"] * 2, (
        "and nothing of a white wine whose place they are still asked about"
    )

    def about(words: str, kind: str = "whole") -> tuple[Any, ...]:
        row = by_words[words, kind]
        return row["subject"], row["wineries"], sorted(row["wine_ids"])

    ids = [wine_of[bottle_id] for bottle_id in held]
    assert about("Loved it whatever the year") == ("Mas Essai Chablis", ["mas essai"], sorted(ids))
    assert about("Loved both, whatever the year")[0] is None
    [left] = by_words["Loved that one of 2019", "whole"]["wine_ids"]
    assert about("Loved that one of 2019")[0] == left and "quillo" in left, (
        "the wine left the lists, the words did not"
    )
    assert about("Loved all they make, more than the Quillo") == ("Mas Essai", ["mas essai"], [])
    assert about("Loved the Quillo") == ("the Quillo", [], [])
    assert about(SAID) == ("the Quillo", [], []), "judged in passing, and not the wine they spoke of"
    assert about(SAID, "word")[1:] == (["mas essai"], [ids[0]])
    assert about("Loved this one, and crisp")[1:] == (["bodega prueba"], [wine_of[unplaced]])
    assert by_words["Loved all they make, more than the Quillo", "whole"]["than"] == "the Quillo"
    assert by_words["It let me down", "whole"]["feeling"] == "let_down"
    corrected = {row["quote"] for row in rows if row["corrected_by"]}
    assert corrected == {"oaky"}, "the reason is corrected; that they loved it is not"
    theirs = {row["words"]: row["is_own"] for row in rows if row["said_by"]}
    assert theirs == {
        "You like crisp wine": False,
        "You avoid oaky wine": True,
        "You like it crisp": True,
        "You said crisp on both": True,
    }
    assert by_words["You like crisp wine", "word"]["strength"] == "strong"
    first = {line["remark_id"]: line["noted_at"] for line in lake.rows(remarks.REMARKS)}
    assert all(row["noted_at"] == first[row["remark_id"]] for row in rows)
    assert by_words["Loved it, the 2019", "whole"]["wine_ids"] == [left]
    gone = {"I like it oaky", "Crisp is what I like", "Crisp, in summer", "Crisp, in spring"}
    assert not gone & {row["words"] for row in rows}

    remembered = {remark["words"]: remark for remark in told["said"]}
    assert remembered[FROM_CHABLIS]["read_as"] == ["you like white wine from Chablis"]
    assert (
        remembered["You avoid oaky wine"].keys() >= {"read_as"} and "only_a_reading" not in remembered[SAID]
    )
    assert told["count"] == len(remembered) == len({row["remark_id"] for row in rows})
    first_words = remembered["Loved it, only a bit oaky"]
    assert {*first_words["read_as"]} == {
        "you liked it",
        "you had hoped for more from “only”",
    } and first_words["about"] == "2020 Mas Essai Chablis"
    assert first_words["not_for_this_wine_any_more"] == ["you're in two minds about “oaky”"]
    assert first_words["said_on"] == settings.today().isoformat() and "not_theirs_yet" not in first_words
    assert remembered["You like crisp wine"]["not_theirs_yet"] is True
    vouched = remembered["You avoid oaky wine"]
    assert vouched["written_by"] == "another assistant" and "not_theirs_yet" not in vouched
    both = remembered["Loved both, whatever the year"]["about"]
    assert "2021 Mas Essai Chablis" in both and "Bodega Prueba" in both
    assert told["noted_at_a_tasting"] == [
        {"said_on": None, "words": "Open for an hour.", "about": "2020 Mas Essai Chablis"}
    ], "what is a remark as well is said once"
    assert {remark["words"] for remark in of_one["said"]} == {
        "Loved this one, and crisp",
        "Loved both, whatever the year",
    }
    assert "noted_at_a_tasting" not in of_one


FROM_CHABLIS = "Any white from Chablis is a treat"
BARREL_OH = ("place", "Barolo", "barrel oh")


def kind_of(part_of: str, *parts: tuple[str, ...], **said: Any) -> list[dict[str, Any]]:
    """The entries for one kind of wine: (what sort of thing, its term, what it was heard as)."""
    return [
        aspect(kind, part_of, term, part_of=part_of, heard=heard[0] if heard else None, **said)
        for kind, term, *heard in parts
    ]


@pytest.mark.parametrize(
    "words, part_of, parts, feeling, noted",
    [
        (
            "White Rioja, always",
            "White Rioja",
            [("style", "white"), ("place", "Rioja")],
            "liked",
            "you like white wine from Rioja",
        ),
        (
            "young Chianti does nothing for me",
            "young Chianti",
            [("other", "young"), ("place", "Chianti")],
            "disliked",
            "“young” wine from Chianti is not for you",
        ),
        (
            "I go for Loire reds",
            "Loire reds",
            [("style", "red"), ("place", "Loire")],
            "liked",
            "you like red wine from Loire",
        ),
        (
            "any sparkling from Alsace",
            "sparkling from Alsace",
            [("style", "sparkling"), ("place", "Alsace")],
            "liked",
            "you like sparkling wine from Alsace",
        ),
        (
            "No oaky Chardonnay, thanks",
            "oaky Chardonnay",
            [("word", "oaky"), ("grape", "Chardonnay")],
            "disliked",
            "“oaky” Chardonnay is not for you",
        ),
        (
            "a dry Riesling from the Mosel in Germany",
            "dry Riesling from the Mosel in Germany",
            [("place", "Germany"), ("style", "dry"), ("grape", "Riesling"), ("place", "Mosel")],
            "liked",
            "you like dry Riesling from Mosel in Germany",
        ),
    ],
)
def test_a_kind_of_wine_is_one_liking(words: str, part_of: str, parts: list[Any], feeling: str, noted: str):
    """Neither the place nor the colour alone was spoken of, and a reading that says so is sent back."""
    rows = vocabulary.checked(kind_of(part_of, *parts, feeling=feeling), words)
    assert len(rows) == len(parts) and phrases.noted(rows) == f"Noted: {noted}."
    apart = [row | {"part_of": None} for row in kind_of(part_of, *parts, feeling=feeling)]
    with pytest.raises(ValueError, match="stand side by side in their words, as one kind of wine"):
        vocabulary.checked(apart, words)


@pytest.mark.parametrize(
    "words, one, other",
    [
        ("I like whites, Rioja and beer", ("style", "white", "liked"), ("place", "Rioja", "liked")),
        ("I like whites and Rioja", ("style", "white", "liked"), ("place", "Rioja", "liked")),
        ("Whites! Rioja too", ("style", "white", "liked"), ("place", "Rioja", "liked")),
        ("Rioja whites aside, I like it there", ("style", "white", "disliked"), ("place", "Rioja", "liked")),
    ],
)
def test_two_things_side_by_side_are_two_likings(words: str, one: tuple[str, ...], other: tuple[str, ...]):
    rows = [aspect(kind, term, term, feeling=feeling) for kind, term, feeling in (one, other)]
    rows = vocabulary.checked([row | {"quote": words} for row in rows], words)
    assert [row["part_of"] for row in rows] == [None, None]


@pytest.mark.parametrize(
    "words, term, feeling, is_refused",
    [
        ("Not oaky, lovely", "oaky", "liked", True),
        ("It wasn't very crisp, a shame", "crisp", "disliked", True),
        ("hardly any bite, sadly", "bite", "disliked", True),
        ("No oaky wine, please", "oaky", "disliked", False),
        ("not another oaky one", "oaky", "disliked", False),
        ("I don't like oaky wine", "oaky", "disliked", False),
        ("not crisp at first, then so crisp", "crisp", "liked", False),
    ],
)
def test_not_crisp_is_about_little_of_it(words: str, term: str, feeling: str, is_refused: bool):
    row = aspect("word", term, term, feeling=feeling)
    assert vocabulary.checked([row | {"amount": "a_little"}], words)
    if is_refused:
        with pytest.raises(ValueError, match="give `amount`"):
            vocabulary.checked([row], words)
    else:
        assert vocabulary.checked([row], words)


WHITE_RIOJA = kind_of("white Rioja", ("style", "white"), ("place", "Rioja"))


@pytest.mark.parametrize(
    "aspects, problem",
    [
        (WHITE_RIOJA[:1], "it has one part, style 'white'"),
        ([WHITE_RIOJA[0], WHITE_RIOJA[1] | {"feeling": "disliked"}], "the same `feeling` and `strength`"),
        ([WHITE_RIOJA[0], WHITE_RIOJA[1] | {"strength": "strong"}], "the same `feeling` and `strength`"),
        ([*WHITE_RIOJA, aspect("whole", "white Rioja", part_of="white Rioja")], "can be parts of a kind"),
        ([*WHITE_RIOJA, *kind_of("white Rioja", ("style", "red"))], "no wine has two colours"),
        ([*WHITE_RIOJA, *kind_of("white Rioja", ("place", "Chablis"))], "comes from two places"),
        ([*WHITE_RIOJA, aspect("place", "Rioja", "Rioja")], "they named place 'es-rioja' once"),
        (kind_of("Rioja whites", ("style", "white"), ("place", "Rioja")), "'Rioja whites' is not in theirs"),
    ],
)
def test_a_kind_of_wine_that_does_not_hold_together(aspects: list[dict[str, Any]], problem: str):
    with pytest.raises(ValueError, match=re.escape(problem)):
        vocabulary.checked(aspects, "red or white Rioja, not Chablis", ["it"])


def test_reds_and_whites_of_one_place_are_two_kinds():
    words = "Loire reds and whites from the Loire"
    red = kind_of("Loire reds", ("style", "red"), ("place", "Loire"))
    white = kind_of("whites from the Loire", ("style", "white"), ("place", "Loire"))
    rows = vocabulary.checked([*red, *white], words)
    assert phrases.noted(rows) == "Noted: you like red wine from Loire; you like white wine from Loire."


def test_what_was_only_read_into_their_words_is_not_told_as_theirs():
    rows = [aspect("whole", "Good"), aspect("word", "smoky", "smoky", amount="a_little", than="the Quillo")]
    rows[1] |= {"feeling": "disliked", "sureness": "likely"}
    rows = vocabulary.checked(rows, "Good, less smoky than the Quillo", ["it"])
    assert phrases.noted(rows) == (
        "Noted: you liked it. My reading, not your words: less “smoky” than the Quillo, and you'd want more."
    )
    assert phrases.noted(rows[1:]) == (
        "Noted. My reading, not your words: less “smoky” than the Quillo, and you'd want more."
    )
    dry = kind_of("dry Riesling", ("style", "dry"), ("grape", "Riesling"))
    dry = vocabulary.checked([dry[0], dry[1] | {"sureness": "likely"}], "that dry Riesling")
    assert {row["sureness"] for row in dry} == {"likely"}, "as sure as its least sure part"


BAROLO = "that barrel oh was a treat, and the shabli too"
MISHEARD = [
    aspect("place", "a treat", "Barolo", heard="barrel oh"),
    aspect("place", "the shabli too", "Chablis", heard="shabli"),
]


def test_a_misheard_name_counts_only_after_their_answer(lake: Lake):
    said = {"words": BAROLO, "about_name": "that"}
    liked = aspect("whole", "a treat")
    claimed = MISHEARD[0] | {"name_is": "confirmed"}
    answer = remarks.remember(lake, aspects=[claimed, MISHEARD[1], liked], **said)
    assert answer["noted"] == "Noted on “that”: you liked it. Did you mean Barolo?", "nobody had asked them"
    assert (
        "“barrel oh” is only like Barolo" in answer["messages"][0] and "`confirmed`" in answer["messages"][0]
    )
    remark_id = answer["remark_id"]
    answer = remarks.remember(lake, aspects=[claimed, liked], replaces=remark_id, **said)
    assert answer["noted"] == "Noted on “that”: you like Barolo (from “barrel oh”); you liked it."
    assert answer["remark_id"] == remark_id and len(remarks.standing(lake)) == 1, "one remark, read again"
    kept = [(r["term"], r["name_is"]) for r in remarks.latest_readings(lake)[remark_id]]
    assert kept == [(vocabulary.term_id("place", "Barolo"), "confirmed"), (None, None)]
    again = remarks.read_again(lake, remark_id, MISHEARD[:1])  # they are not asked twice
    assert (again["noted"], again["messages"]) == ("Noted on “that”: you like Barolo (from “barrel oh”).", [])


def test_another_name_can_be_the_answer(lake: Lake):
    remark_id = remarks.remember(lake, BAROLO, MISHEARD[:1])["remark_id"]
    barbera = aspect("grape", "a treat", "Barbera", heard="barrel oh", name_is="confirmed")
    answer = remarks.remember(lake, BAROLO, [barbera], replaces=remark_id)
    assert answer["noted"] == "Noted: you like Barbera (from “barrel oh”)."
    [row] = remarks.latest_readings(lake)[remark_id]
    assert (row["aspect_kind"], row["term"], row["name_is"]) == ("grape", "barbera", "confirmed")


@pytest.mark.parametrize(
    "kind, name, heard, may_be",
    [
        ("place", "Chablis", "shabli", True),
        ("grape", "Assyrtiko", "a seer teeko", True),
        ("grape", "Pinot Noir", "pinot", False),  # or Pinot Gris
        ("place", "New Zealand", "kiwi", False),  # or the fruit
    ],
)
def test_a_plain_slip_is_settled_without_asking(kind: str, name: str, heard: str, may_be: bool):
    slip = aspect(kind, "crisp", name, heard=heard, name_is="understood")
    if may_be:
        [row] = vocabulary.checked([slip], f"{WORDS} {heard}")
        assert (row["name_is"], row["heard"]) == ("understood", heard)
        assert phrases.noted([row]) == f"Noted: you like {name} (from “{heard}”)."
    else:
        with pytest.raises(ValueError, match="can mean something else"):
            vocabulary.checked([slip], f"{WORDS} {heard}")


def test_kept_words_can_be_read_again(lake: Lake):
    remark_id = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    assert remarks.read_again(lake, remark_id, [OAK])["noted"] == "Noted: a bit too much oak for you."
    assert [r["term"] for r in readings(lake)] == ["crisp", "oak_level"]
    assert len({r["reading_id"] for r in readings(lake)}) == 2
    with pytest.raises(ValueError, match="not in their words"):
        remarks.read_again(lake, remark_id, [aspect("word", "how lovely", "crisp")])
    remarks.read_again(lake, remark_id, [])
    assert [(r["aspect_kind"], r["feeling"]) for r in readings(lake)][2:] == [("nothing", None)]


# --- a reading their words don't bear out -------------------------------------------------------------------------------

WORDS = "the shabli was crisp, cab is not my thing, no Merlots please, and that a seer teeko, too sweet"


@pytest.mark.parametrize(
    "wrong, problem",
    [
        (aspect("word", "so very crisp", "crisp"), "not in their words"),
        (aspect("word", "", "crisp"), "not in their words"),
        (aspect("word", "crisp", "plonky"), "no word 'plonky'"),
        (aspect("word", "crisp", "no oak"), "no word 'no oak'"),  # said with an amount instead
        (aspect("grape", "crisp"), "names no term"),
        (aspect("whole", "crisp"), "needs the wine it is about"),
        (aspect("whole", "crisp", "the Quillo"), "did not speak of 'the Quillo'"),
        (aspect("word", "cris", "crisp"), "copy whole words"),
        (aspect("word", "crisp", ["crisp"]), "term is text"),
        ("crisp, liked", "not an object"),
        (aspect("whole", "crisp", "cab", strength="favourite", feeling="disliked"), "not disliked"),
        (
            aspect("whole", "crisp", "cab", amount="a_lot", than="the shabli", feeling="disliked"),
            "more than the other one and dislike it",
        ),
        (aspect("word", "crisp", "crisp", feeling="adored"), "feeling is one of"),
        (aspect("word", "crisp", "crisp", strength="9"), "strength is one of"),
        (aspect("nothing", "crisp", "crisp"), "aspect_kind is one of"),
        (aspect("word", "crisp", "crisp", amount="7 of 10"), "amount is one of"),
        (aspect("dish", "crisp", "oysters", amount="a_lot"), "a dish has no amount"),
        (aspect("word", "crisp", "crisp", than="the other"), "whether this wine has or is more"),
        (aspect("word", "crisp", "crisp", score=9), "no field 'score'"),
    ],
)
def test_a_reading_the_words_do_not_bear_out_is_refused(wrong: Any, problem: str):
    with pytest.raises(ValueError, match=problem):
        vocabulary.checked([wrong], WORDS)


@pytest.mark.parametrize(
    "kind, name, heard, problem",
    [
        ("grape", "Chardonnay", "the shabli", "too far from Chardonnay: ask them"),
        ("place", "Burgundy", "shabli", "too far from Burgundy"),
        ("grape", "Merlot", "crisp", "too far from Merlot"),
        ("place", "Santorini", "a seer teeko", "too far from Santorini"),
        ("grape", "Cabernet Franc", "merlots", "too far from Cabernet Franc"),
        ("grape", "Syrah", "shiraz", "not in theirs"),
        ("grape", "Chardonnay", None, "did not name the grape Chardonnay"),
        ("place", "Chablis", None, "`heard` lacks the words"),
    ],
)
def test_a_name_nobody_said_is_refused(kind: str, name: str, heard: str | None, problem: str):
    with pytest.raises(ValueError, match=problem):
        vocabulary.checked([aspect(kind, "crisp", name, heard=heard)], WORDS)


@pytest.mark.parametrize(
    "kind, name, heard, came_from",
    [
        ("grape", "Merlot", "Merlots", ""),
        ("grape", "Merlot", None, ""),  # it stands there as it is written
        ("place", "Burgundy", "burgundies", ""),
        ("place", "Germany", "german", ""),
        ("place", "Chablis", "chablis premier cru", ""),
        ("grape", "Cabernet Sauvignon", "cab", " (from “cab”)"),
        ("grape", "Cabernet Franc", "cab franc", " (from “cab franc”)"),
        ("grape", "Zinfandel", "zins", ""),
        ("place", "Beaujolais", "beauj", " (from “beauj”)"),
    ],
)
def test_a_name_that_was_said_in_full_or_cut_short_counts(
    kind: str, name: str, heard: str | None, came_from: str
):
    given = aspect(kind, "crisp", name, heard=heard)
    [row] = vocabulary.checked([given], f"{WORDS} {heard}")
    assert (row["name_is"], phrases.phrase([row])) == ("said", f"you like {name}{came_from}")


@pytest.mark.parametrize(
    "kind, name, heard",
    [
        ("place", "Chablis", "shabli"),
        ("place", "Barolo", "barrel oh"),
        ("place", "Prosecco", "pro secco"),
        ("grape", "Assyrtiko", "a seer teeko"),
        ("grape", "Gewürztraminer", "ga verts tra meaner"),
        ("grape", "Pinot Noir", "pinot"),  # or Pinot Gris
        ("place", "New Zealand", "kiwi"),  # or the fruit
    ],
)
def test_a_name_that_only_sounds_alike_waits_for_a_yes(kind: str, name: str, heard: str):
    [row] = vocabulary.checked([aspect(kind, "crisp", name, heard=heard)], f"{WORDS} {heard}")
    assert (row["name_is"], phrases.noted([row])) == ("to_confirm", f"Did you mean {name}?")


@pytest.mark.parametrize(
    "kind, name, words, heard",
    [
        ("grape", "Riesling", "lovely in the kitchen", "kitchen"),
        ("place", "Burgundy", "that was good", "good"),
        ("grape", "Grenache", "I can't stand the stuff", "can"),
        ("grape", "Cabernet Sauvignon", "kept it in the cabinet, good", "cab"),
        ("place", "United States", "between us, lovely", None),
        ("grape", "Syrah", "a lovely Petite Sirah", None),
        ("place", "Barolo", "a good Barbaresco", "Barbaresco"),
    ],
)
def test_an_ordinary_word_or_another_name_does_not_pass_for_one(
    kind: str, name: str, words: str, heard: str | None
):
    quote = "good" if "good" in words else "lovely" if "lovely" in words else "stand"
    with pytest.raises(ValueError, match="too far from|did not name|not in theirs"):
        vocabulary.checked([aspect(kind, quote, name, heard=heard)], words)


def test_every_short_form_is_of_a_name_the_ontology_has():
    own = settings.ontology("taste_words")
    for kind in ("grape", "place"):
        for short, meant in own[f"short_{kind}s"].items():
            for name in meant:
                key = vocabulary.term_id(kind, name)
                assert key and names.basis(kind, key, short) in ("said", "to_confirm"), short


@pytest.mark.parametrize(
    "kind, name, heard",
    [
        ("place", "Maury", "more"),
        ("place", "Vienna", "when"),
        ("place", "Rully", "rule"),
        ("place", "Muscadet", "Muscat"),
    ],
)
def test_a_short_word_or_the_name_of_another_is_not_asked_about(kind: str, name: str, heard: str):
    """The short ones sound the same as the name, letter for letter of the sound."""
    key = vocabulary.term_id(kind, name)
    assert key and names.basis(kind, key, heard) is None


@pytest.mark.parametrize(
    "name, words, subject, kept",
    [
        ("Domaine Quillo Sancerre", "the quillo was a treat", [], "Quillo"),  # not the rest of the name
        ("Orvane Riserva 1990", "the Orvane was nice", [], "Orvane"),
        ("the Quillo", "the quillo was a treat", [], "the Quillo"),
        # misheard, but it is what the words are about
        ("the Sancerre", "the sans air had more of it", ["Domaine Quillo Sancerre"], "the Sancerre"),
        ("Domaine Quillo", "the sans air had more of it", ["Domaine Quillo Sancerre"], "Domaine Quillo"),
    ],
)
def test_a_wine_is_kept_by_what_they_called_it(name: str, words: str, subject: list[str], kept: str):
    quote = words.split()[-1]
    [whole] = vocabulary.checked([aspect("whole", quote, name)], words, subject)
    assert whole["term"] == (None if subject else kept), "the wine that the remark is about needs no name"
    compared = aspect("word", quote, "crisp", amount="a_lot", than=name)
    assert vocabulary.checked([compared], words, subject)[0]["than"] == kept


@pytest.mark.parametrize(
    "name", ["Domaine Essai", "the red wine", "Quillon", "Finca at Home", "Essai Quillo", " "]
)
def test_a_wine_nobody_spoke_of_is_refused(name: str):
    """Not by a word that half the wineries share, nor by the colour, nor by a word from the end of its name."""
    words = "Domaine Quillo red, nice at home"
    for wrong in (aspect("whole", "nice", name), aspect("word", "nice", "crisp", amount="a_lot", than=name)):
        with pytest.raises(ValueError, match="did not speak of"):
            vocabulary.checked([wrong], words, ["Domaine Quillo"])


@pytest.mark.parametrize(
    "kind, term, problem",
    [
        ("dish", "oysters", "did not say 'oysters'"),
        ("occasion", "breakfast with the boss", "did not say 'breakfast'"),
        ("other", "tastes like Barolo 1990", "did not say 'tastes'"),
    ],
)
def test_a_term_of_their_own_is_in_their_words(kind: str, term: str, problem: str):
    with pytest.raises(ValueError, match=problem):
        vocabulary.checked([aspect(kind, "crisp", term)], "it was crisp with the boss")


def test_a_tasting_word_they_did_not_say_is_likely_and_shows_what_it_came_from():
    given = [
        aspect("word", "crispness", "crisp"),
        aspect("word", "like a wet pebble", "stony"),
        aspect("style", "no bubbles", "sparkling", feeling="disliked"),
    ]
    rows = vocabulary.checked(given, "that crispness, like a wet pebble, and no bubbles")
    assert [row["sureness"] for row in rows] == ["clear", "likely", "likely"]
    assert phrases.noted(rows) == (
        "Noted: you like “crisp”. My reading, not your words: you like “stony” (from “like a wet pebble”);"
        " sparkling wine is not for you (from “no bubbles”)."
    )


@pytest.mark.parametrize(
    "wrong",
    [
        aspect("other", "corked", "corked", feeling="disliked"),
        aspect("whole", "awful", feeling="disliked"),  # the word is not in the quote
        aspect("word", "badly corked", "musty", feeling="disliked"),
        aspect("whole", "awful", feeling="mixed"),
    ],
)
def test_a_spoiled_bottle_does_not_count_against_the_wine(wrong: dict[str, Any]):
    words = "It was corked, awful. The other one badly corked too. Pity, I like Quillo."
    with pytest.raises(ValueError, match="a fault of the bottle|a spoiled bottle"):
        vocabulary.checked([wrong], words, ["Quillo"])
    assert vocabulary.checked([aspect("whole", "I like Quillo")], words, ["Quillo"])


def test_who_says_that_it_was_not_corked_did_not_like_the_wine(lake: Lake):
    words = "it wasn't corked, I just didn't like it"
    whole = aspect("whole", "I just didn't like it", feeling="disliked")
    with pytest.raises(ValueError, match="fault_ruled_out"):
        remarks.remember(lake, words, [whole], about_name="the Quillo")
    answer = remarks.remember(lake, words, [whole], about_name="the Quillo", fault_ruled_out=True)
    assert answer["noted"] == "Noted on “the Quillo”: you didn't like it."
    corked = aspect("other", "corked", "corked", feeling="disliked")
    with pytest.raises(ValueError, match="a fault of the bottle"):
        remarks.read_again(lake, answer["remark_id"], [corked], fault_ruled_out=True)


@pytest.mark.dbt
@pytest.mark.usefixtures("no_text_model")
def test_what_is_said_of_a_faulty_bottle_is_kept_and_counts_for_nothing(lake: Lake, clock):
    """But a wine that was good on the first evening stays good when the rest of the bottle turned."""
    loved, awful = aspect("whole", "Loved"), aspect("whole", "Awful", feeling="disliked")

    def bottle(name: str) -> str:
        clock("2026-09-01T10:00")
        return cellar.add_bottle(lake, producer=name, vintage=2021)["bottle_id"]

    def say(of: str, status: str, notes: str, score: int, **more: Any) -> None:
        cellar.log_tasting(lake, of, status, notes=notes, score=score, **more)
        words = f"{notes}, that one"
        told = remarks.remember(lake, words, [awful if "Awful" in notes else loved], bottle_ids=[of])
        assert bool(told["messages"]) == (status in change.FAULTY), told

    turned, at_once, by_the_way, told_later, fine = map(
        bottle, ("Quillo", "Essai", "Prueba", "Finta", "Mira")
    )
    clock("2026-10-05T20:00")
    say(turned, "opened", "Loved it", 9)
    say(at_once, "opened", "Loved the start", 9)
    say(by_the_way, "consumed", "Awful", 2)
    clock("2026-10-05T23:30")
    say(at_once, "corked", "Awful after all", 8)
    clock("2026-10-11T20:00")
    say(turned, "flawed_premox", "Awful by now", 9)
    say(by_the_way, "corked", "Awful, corks", 9, instead=True)
    say(told_later, "opened", "Loved this", 9, occurred_at=date(2026, 10, 5))
    say(told_later, "flawed_other", "Awful today", 9)
    say(fine, "corked", "Loved it, no cork", 9)
    cellar.log_tasting(lake, fine, "consumed", instead=True)  # "no, it was fine after an hour"

    warehouse.build(lake)
    with warehouse.connect(lake) as con:
        notes = queries.rows(con, "SELECT note_text, is_faulty FROM fct_tasting_notes")
        aspects = queries.rows(con, "SELECT words, is_faulty FROM fct_taste_aspects")
        [palate] = queries.rows(con, "SELECT basis, wines_used FROM mart_palate")
        told = telling.what_they_said(con)["said"]
    counts = {"Loved it", "Loved this", "Loved it, no cork"}
    assert {n["note_text"] for n in notes if not n["is_faulty"]} == counts and len(notes) == 9
    assert {a["words"] for a in aspects if not a["is_faulty"]} == {f"{c}, that one" for c in counts}
    assert len(aspects) == 9, "their words are kept, all of them"
    assert {one["words"] for one in told if "of_a_faulty_bottle" not in one} == {
        f"{c}, that one" for c in counts
    }
    assert palate == {"basis": "scored_tastings", "wines_used": 3}


def test_everything_that_is_wrong_is_said_at_once():
    unknown, right, elsewhere = (
        aspect("word", q, t) for q, t in (("crisp", "plonky"), ("crisp", "crisp"), ("zz", "crisp"))
    )
    with pytest.raises(ValueError, match="aspect 1: .*plonky.*aspect 3: .*not in their words"):
        vocabulary.checked([unknown, right, elsewhere], WORDS)


@pytest.mark.parametrize(
    "right, term",
    [
        (aspect("word", "Crisp", "Crisp"), "crisp"),
        (aspect("axis", "crisp", "acidity"), "acidity"),
        (aspect("style", "too sweet", "off-dry", amount="a_lot"), "off_dry"),
        (aspect("word", "crisp", "Cat pee"), "cat pee"),
        (aspect("dish", "the shabli", " Shabli  too "), "Shabli too"),
    ],
)
def test_a_term_gets_the_name_the_ontology_has_for_it(right: dict[str, Any], term: str):
    assert vocabulary.checked([right], WORDS)[0]["term"] == term


def test_a_quote_may_differ_in_how_it_was_typed():
    """Another dash, another form of the letter with its accent; and the same thing said to us twice is kept once."""
    words = "the ros\u00e9 \u2014 lovely"
    twice = [aspect("style", "ros\u0065\u0301 - lovely", "rose")] * 2
    assert len(vocabulary.checked(twice, words)) == 1


def test_a_reader_may_leave_out_how_strong_and_how_sure():
    short = {"aspect_kind": "word", "term": "crisp", "feeling": "liked", "quote": "crisp"}
    [row] = vocabulary.checked([short], WORDS)
    assert (row["strength"], row["sureness"]) == ("plain", "likely")


def toward(row: dict[str, Any]) -> dict[str, float]:
    """The axes an aspect speaks of, and which way the person wants them to go."""
    more = (row["feeling"] == "liked") == (row["amount"] != "a_little")
    shares = vocabulary.effects(row["aspect_kind"], row["term"]) if row["aspect_kind"] != "style" else {}
    return {axis: share if more else -share for axis, share in shares.items()}


@pytest.mark.parametrize(
    "words, kind, term, amount, axis, noted",
    [
        ("too sweet", "style", "sweet", "a_lot", None, "too sweet for you"),
        ("not sweet enough", "style", "sweet", "a_little", None, "not sweet enough for you"),
        ("too dry", "style", "dry", "a_lot", None, "too dry for you"),
        ("too strong", "word", "strong", "a_lot", ("body", -1), "too “strong” for you"),
        ("it was flat", "word", "flat", None, ("acidity", 1), "“flat” is not for you"),
        ("too sour", "word", "sour", "a_lot", ("acidity", -1), "too “sour” for you"),
        ("a bit weak", "word", "weak", None, ("body", 1), "“weak” is not for you"),
        ("too heavy", "word", "heavy", "a_lot", ("body", -1), "too “heavy” for you"),
        (
            "not fruity enough",
            "word",
            "fruity",
            "a_little",
            ("fruit_ripeness", 1),
            "not “fruity” enough for you",
        ),
        ("really harsh", "word", "harsh", None, ("tannin", -1), "“harsh” is not for you"),
        ("just boring", "word", "boring", None, None, "“boring” is not for you"),
        ("quite dull", "word", "dull", None, ("acidity", 1), "“dull” is not for you"),
        ("not tart", "word", "tart", "a_little", ("acidity", 1), "not “tart” enough for you"),
        ("no zip", "word", "zip", "a_little", ("acidity", 1), "you'd like more “zip”"),
        ("a bit grippy", "word", "grippy", None, ("tannin", -1), "“grippy” is not for you"),
        ("one-dimensional", "word", "one dimensional", None, None, "“one dimensional” is not for you"),
    ],
)
def test_what_people_say_every_day_can_be_noted(
    words: str, kind: str, term: str, amount: str | None, axis: tuple[str, int] | None, noted: str
):
    """Dislikes all of them. On the axis a word speaks of most, the person wants to go the other way."""
    given = aspect(kind, words, term, amount=amount, feeling="disliked")
    [row] = vocabulary.checked([given], words)
    assert phrases.phrase([row]) == noted
    wanted = toward(row)
    most = max(wanted, key=lambda a: abs(wanted[a]), default=None)
    assert (most and (most, 1 if wanted[most] > 0 else -1)) == axis


# --- a wine that let them down ------------------------------------------------------------------------------------------

LET_DOWN = "The Essai was a letdown, and I adore Rioja. My uncle swore by that gran reserva. Watery stuff"


def test_a_wine_that_let_them_down_says_nothing_against_its_place(lake: Lake):
    """Four things in one breath. All are kept as said, and none takes the place of another."""
    answer = remarks.remember(
        lake,
        LET_DOWN,
        [
            aspect("place", "I adore Rioja", "Rioja", strength="strong"),
            aspect("whole", "the Essai was a letdown", feeling="let_down"),
            aspect("other", "swore by that gran reserva", "gran reserva", feeling="let_down"),
            aspect("word", "Watery", "watery", feeling="disliked"),
        ],
        about_name="the Essai",
    )
    assert answer["noted"] == (
        "Noted on “the Essai”: you love Rioja; it let you down; you had hoped for more from “gran reserva”; “watery” is not"
        " for you."
    )
    assert [(r["aspect_kind"], r["feeling"]) for r in readings(lake)] == [
        ("place", "liked"),
        ("whole", "let_down"),
        ("other", "let_down"),
        ("word", "disliked"),
    ]
    assert list(lake.rows("raw_bottle_events")) == [], (
        "no bottle is made up for a wine that was drunk elsewhere"
    )


def test_what_a_wine_lacked_and_what_they_like_besides_are_kept_together(lake: Lake, bottle_id: str):
    words = "Soave I always enjoy, and a sparkling Vouvray. This was limp, no zing in it at all"
    given = [
        aspect("word", "limp", "limp", feeling="disliked"),
        aspect("word", "no zing in it", "zing", amount="a_little", feeling="disliked"),
        aspect("place", "Soave I always enjoy", "Soave"),
        *kind_of("sparkling Vouvray", ("style", "sparkling"), ("place", "Vouvray")),
    ]
    remarks.remember(lake, words, given, bottle_ids=[bottle_id])
    limp, zing, *_ = readings(lake)
    assert toward(limp)["acidity"] > 0 and toward(zing)["acidity"] > 0, "they missed it: they want more of it"
    assert len(readings(lake)) == 5


@pytest.mark.parametrize(
    "wrong",
    [
        aspect("place", "Rioja", "Rioja", feeling="let_down"),
        aspect("word", "Watery", "watery", feeling="let_down"),
        aspect("whole", "a letdown", feeling="let_down", strength="favourite"),
        aspect("whole", "a letdown", feeling="let_down", amount="a_little", than="the Essai"),
        aspect("other", "gran reserva", "gran reserva", feeling="let_down", amount="a_lot"),
    ],
)
def test_only_a_wine_or_its_promise_lets_them_down(wrong: dict[str, Any]):
    with pytest.raises(ValueError, match="let_down is for|a favourite is not"):
        vocabulary.checked([wrong], LET_DOWN, ["Mas Essai"])


@pytest.mark.parametrize(
    "words, subject, is_sparkling, is_asked",
    [
        ("Rather flat, sadly", "Mas Essai Crémant de Loire", False, True),
        ("Rather flat, sadly", "Mas Essai", True, True),
        ("The Champagne was flat", "", False, True),
        ("Rather flat, sadly", "Mas Essai Chablis", False, False),
    ],
)
def test_flat_can_mean_that_the_bubbles_were_gone(
    words: str, subject: str, is_sparkling: bool, is_asked: bool
):
    flat = [aspect("word", "flat", "flat", feeling="disliked")]
    if is_asked:
        with pytest.raises(ValueError, match="bubbles were gone.*ask them"):
            vocabulary.checked(flat, words, [subject], is_sparkling=is_sparkling)
    assert vocabulary.checked(flat, words, [subject], is_sparkling=is_sparkling, fault_ruled_out=is_asked)


def test_a_sparkling_wine_is_known_by_its_record(lake: Lake):
    kept = cellar.add_bottle(lake, producer="Mas Essai", appellation_label="Vouvray", is_sparkling=True)
    flat = [aspect("word", "flat", "flat", feeling="disliked")]
    with pytest.raises(ValueError, match="bubbles were gone"):
        remarks.remember(lake, "a bit flat", flat, bottle_ids=[kept["bottle_id"]])


# --- the vocabulary -----------------------------------------------------------------------------------------------------


def test_the_words_for_taste_fit_the_ontology():
    own = settings.ontology("taste_words")
    assert tuple(own["axes"]) == ontology.axes()
    assert all(set(words) == {"name", "is", "a_lot", "a_little"} for words in own["axes"].values())
    assert all(ontology.name("place", key) for key in own["places"])
    for word, shares in own["several"].items():
        assert set(shares) <= set(ontology.axes()) and all(-1 <= s <= 1 for s in shares.values()), word


def test_a_quality_without_an_axis_has_words_for_both_ends():
    for name, ends in settings.ontology("taste_words")["qualities"].items():
        assert set(ends) == {"a_lot", "a_little"} and not set(ends["a_lot"]) & set(ends["a_little"]), name
        assert all(vocabulary.term_id("word", word) == word for end in ends.values() for word in end), name


def test_an_everyday_word_means_several_things_and_an_aroma_what_its_family_does():
    assert vocabulary.effects("word", "crisp")["acidity"] > 0
    assert vocabulary.effects("word", "crisp")["oak_level"] < 0
    assert vocabulary.effects("axis", "tannin") == {"tannin": 1}
    assert vocabulary.effects("word", "petrol") == {}  # known, though it tells nothing about an axis
    assert (
        vocabulary.effects("word", "yellow apple").keys()
        == vocabulary.effects("word", "orchard fruit").keys()
    )


def test_the_reader_gets_every_field_and_no_scale():
    given = vocabulary.to_read()
    kept_by_us = {"aspect_id", "reading_id", "remark_id", "recorded_at", "instructions", "name_is"}
    assert set(given["aspect"]) == set(contracts.load("raw_taste_readings").columns) - kept_by_us
    assert "another_assistant" in given["remark"]["said_by"]
    assert "crisp" in given["terms"]["word"]["tasting words"]
    assert given["version"] == vocabulary.instructions()[1]
    assert "score" not in str(given).lower() and "stars" not in str(given).lower()


# --- saying it back -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "row, said",
    [
        (aspect("whole", "q", strength="strong"), "you loved it"),
        (aspect("whole", "q", feeling="mixed", strength="slight"), "it was all right, no more than that"),
        (aspect("whole", "q", feeling="unsure"), "you're not sure about it"),
        (aspect("whole", "q", feeling="let_down", strength="strong"), "it let you down badly"),
        (aspect("other", "q", "cru", feeling="let_down"), "you had hoped for more from “cru”"),
        (
            aspect("whole", "q", amount="a_little", than="the Quillo"),
            "you liked it, though less than the Quillo",
        ),
        (
            aspect("whole", "q", amount="a_little", than="the Quillo", feeling="disliked", strength="strong"),
            "you didn't like it, and the Quillo was far better",
        ),
        (
            aspect("whole", "q", amount="a_lot", than="the Quillo", feeling="unsure"),
            "you're not sure whether you liked it more than the Quillo",
        ),
        (
            aspect("word", "q", "crisp", amount="a_lot", than="it", feeling="unsure"),
            "more “crisp” than it, and you're not sure about that",
        ),
        (
            aspect("word", "q", "crisp", amount="a_little", than="the Quillo", feeling="disliked"),
            "less “crisp” than the Quillo, and you'd want more",
        ),
        (aspect("word", "q", "crisp", amount="a_lot", than="it"), "more “crisp” than it, which you like"),
        (aspect("axis", "q", "acidity", amount="a_little", feeling="disliked"), "you'd like more freshness"),
        (aspect("axis", "q", "tannin", amount="a_little"), "you like little drying grip"),
        (aspect("word", "q", "oaky", amount="a_little"), "you like it not too “oaky”"),
        (aspect("word", "q", "crisp", amount="a_lot"), "you like it very “crisp”"),
        (aspect("style", "q", "sweet"), "you like sweet wine"),
        (aspect("grape", "q", "merlot", feeling="disliked"), "Merlot is not for you"),
        (
            aspect("grape", "q", "merlot", feeling="disliked", strength="strong"),
            "Merlot is not at all for you",
        ),
        (aspect("grape", "q", "merlot", strength="favourite"), "Merlot is your favourite"),
        (aspect("grape", "q", "merlot", strength="slight"), "you quite like Merlot"),
        (
            aspect("word", "q", "oaky", amount="a_lot", feeling="disliked", strength="strong"),
            "far too “oaky” for you",
        ),
        (aspect("place", "q", "fr-burgundy-chablis"), "you like Chablis"),
        (aspect("style", "q", "rose", feeling="unsure"), "you're not sure about rosé wine"),
        (aspect("dish", "q", "oysters"), "you like it with oysters"),
    ],
)
def test_a_reading_is_said_back_in_plain_words(row: dict[str, Any], said: str):
    assert phrases.phrase([spoken(row)]) == said


def spoken(row: dict[str, Any]) -> dict[str, Any]:
    """As it is kept, with every word of the term in the quote."""
    return dict.fromkeys(vocabulary.KEPT) | row | {"quote": str(row["term"]).replace("_", " ")}


@pytest.mark.parametrize(
    "about, row, line",
    [
        (
            {"meant_for": "someone_else"},
            aspect("style", "q", "sweet", strength="strong"),
            "Noted as someone else's taste, not yours: they love sweet wine.",
        ),
        (
            {"meant_for": "someone_else"},
            aspect("word", "q", "oaky", amount="a_lot", feeling="disliked"),
            "Noted as someone else's taste, not yours: too “oaky” for them.",
        ),
        (
            {"meant_for": "someone_else"},
            aspect("whole", "q", feeling="let_down"),
            "Noted as someone else's taste, not yours: it let them down.",
        ),
        (
            {"kind": "request"},
            aspect("word", "q", "light"),
            "Noted as a wish for this time: you want “light”.",
        ),
        (
            {"kind": "request", "meant_for": "someone_else"},
            aspect("grape", "q", "merlot", feeling="disliked"),
            "Noted as a wish for this time, as someone else's taste, not yours: they don't want Merlot.",
        ),
        (
            {"kind": "request", "meant_for": "dish"},
            aspect("word", "q", "crisp", amount="a_lot"),
            "Noted as a wish for this time, for that dish or occasion only: you want it very “crisp”.",
        ),
        (
            {"kind": "choice"},
            aspect("whole", "q", "the Quillo"),
            "Noted from what you picked: you picked “the Quillo”.",
        ),
        (
            {"kind": "refusal", "about": "“the Quillo”"},
            aspect("whole", "q", feeling="disliked"),
            "Noted on “the Quillo”, from what you turned down: you turned it down.",
        ),
    ],
)
def test_the_line_says_whose_taste_it_is_and_whether_it_was_a_wish(
    about: dict[str, str], row: dict[str, Any], line: str
):
    assert phrases.noted([spoken(row)], **about) == line


# --- how bottles came ---------------------------------------------------------------------------------------------------


def test_how_bottles_came_is_kept_as_said(lake: Lake, bottle_id: str):
    club = {"winery": "Mas Essai"}
    answer = origins.say(lake, "subscription", "all theirs come through the club", **club)
    assert answer["noted"] == "Noted for all of Mas Essai: came by subscription."
    origins.say(lake, "chosen", "this one I picked because I love it", bottle_ids=[bottle_id])
    kept = [(o["about_kind"], o["about"], o["came_by"]) for o in lake.rows("raw_bottle_origins")]
    assert kept == [("winery", "Mas Essai", "subscription"), ("bottle", bottle_id, "chosen")]
    twice = origins.say(lake, "subscription", "all theirs come through the club", **club)
    assert (twice["origin_ids"], twice["noted"]) == (answer["origin_ids"], "This was noted before.")
    assert len(list(lake.rows("raw_bottle_origins"))) == 2


def test_how_a_bottle_came_can_be_taken_back(lake: Lake, bottle_id: str, monkeypatch: pytest.MonkeyPatch):
    """What was said of its winery then holds for it again, also when the clock is behind."""
    origins.say(lake, "subscription", "all by the club", winery="Mas Essai")
    wrong = origins.say(lake, "gift", "a present", bottle_ids=[bottle_id])["origin_ids"]
    now = settings.utcnow
    monkeypatch.setattr(settings, "utcnow", lambda: now() - timedelta(minutes=2))
    assert origins.take_back(lake, wrong)["noted"] == "Taken back: “a present”."
    assert [one["about"] for one in origins.standing(lake)] == ["Mas Essai"]
    with pytest.raises(ValueError, match="no statement"):
        origins.take_back(lake, wrong)


@pytest.mark.parametrize(
    "came_by, words, about, problem",
    [
        ("subscription", "by the club", {}, "say which"),
        ("found", "in the attic", {"winery": "Quillo"}, "came_by is one of"),
        ("gift", " ", {"winery": "Quillo"}, "how did they say it"),
        ("gift", "from a friend", {"bottle_ids": ["nowhere"]}, "no bottle"),
    ],
)
def test_an_origin_that_says_too_little_writes_nothing(
    lake: Lake, came_by: str, words: str, about: dict[str, Any], problem: str
):
    with pytest.raises(ValueError, match=problem):
        origins.say(lake, came_by, words, **about)
    assert list(lake.rows("raw_bottle_origins")) == []


# --- what the contracts let in ------------------------------------------------------------------------------------------

REMARK = {
    "remark_id": "r",
    "kind": "opinion",
    "words": "nice",
    "meant_for": "themselves",
    "taken_back": False,
}
READING = {"aspect_id": "a", "reading_id": "g", "remark_id": "r", "instructions": "none"}
ORIGIN = {
    "origin_id": "o",
    "about_kind": "winery",
    "about": "Mas Essai",
    "came_by": "gift",
    "words": "a gift",
}


@pytest.mark.parametrize(
    "wrong, rule",
    [
        ({"replaces": "nothing"}, "replaces_exists_in"),
        ({"about_kind": "wine"}, "about_says_what_it_names"),
        ({"about": ["x"]}, "about_says_what_it_names"),
        ({"about_name": " "}, "about_says_what_it_names"),
        ({"about_kind": "wine", "about": ["nowhere"]}, "about_what_is_on_record"),
        ({"about_kind": "bottle", "about": ["nowhere"]}, "about_what_is_on_record"),
        ({"about_kind": "winery", "about": [" "]}, "about_what_is_on_record"),
        ({"any_vintage": True}, "any_vintage_of_a_wine"),
        ({"said_by": "Aunt Prudence"}, "said_by must be one of"),
        ({"confirmed_on": date(2026, 1, 1)}, "said_by_somebody"),
        ({"said_by": "another_assistant", "corrects": ["r0"]}, "said_by_somebody"),
        ({"corrects": ["r"]}, "replaces_another"),
        ({"taken_back_on": date(2026, 1, 1)}, "taken_back_on_a_day"),
        ({"taken_back": True, "taken_back_words": " "}, "taken_back_on_a_day"),
        ({"words": " "}, "words_unless_taken_back"),
    ],
)
def test_a_remark_that_makes_no_sense_is_not_let_in(lake: Lake, wrong: dict[str, Any], rule: str):
    at = {"recorded_at": settings.utcnow()}
    with pytest.raises(contracts.ContractError, match=rule):
        lake.append("raw_taste_remarks", [REMARK | at | wrong])
    lake.append("raw_taste_remarks", [REMARK | at])


@pytest.mark.parametrize(
    "wrong, rule",
    [
        ({"term": None}, "a_term_where_one_is_needed"),
        ({"term": "  "}, "a_term_where_one_is_needed"),
        ({"aspect_kind": "nothing"}, "a_term_where_one_is_needed"),
        ({"feeling": None}, "an_aspect_is_complete"),
        ({"strength": None}, "an_aspect_is_complete"),
        ({"sureness": None}, "an_aspect_is_complete"),
        ({"quote": " "}, "an_aspect_is_complete"),
        ({"aspect_kind": "axis", "term": "loudness"}, "a_term_that_can_be"),
        ({"aspect_kind": "style", "term": "green"}, "a_term_that_can_be"),
        ({"than": " ", "amount": "a_lot"}, "an_amount_where_there_is_one"),
        ({"aspect_kind": "grape"}, "a_name_says_how_it_is_known"),
        ({"aspect_kind": "grape", "name_is": "to_confirm"}, "a_name_says_how_it_is_known"),
        ({"name_is": "said"}, "a_name_says_how_it_is_known"),
        ({"heard": "crisp"}, "only_a_name_is_heard"),
        ({"feeling": "disliked", "strength": "favourite"}, "no_feeling_against_itself"),
        ({"feeling": "let_down"}, "let_down_by_a_wine"),
        ({"instructions": "rubbish"}, "instructions must match"),
        ({"remark_id": "nowhere"}, "remark_id_exists_in"),
    ],
)
def test_a_reading_that_makes_no_sense_is_not_let_in(lake: Lake, wrong: dict[str, Any], rule: str):
    at = {"recorded_at": settings.utcnow()}
    remark, reading = REMARK | at, READING | at | aspect("word", "nice", "crisp")
    for table in ({"raw_taste_readings": [reading | wrong]}, {"raw_taste_readings": [reading]}):
        both = {"raw_taste_remarks": [remark]} | table
        if table["raw_taste_readings"] == [reading]:
            lake.append_together(both)
        else:
            with pytest.raises(contracts.ContractError, match=rule):
                lake.append_together(both)
            assert list(lake.rows("raw_taste_remarks")) == []


@pytest.mark.parametrize(
    "wrong", [{"words": " "}, {"about": " "}, {"about_kind": "wine", "about": "nowhere"}]
)
def test_an_origin_that_makes_no_sense_is_not_let_in(lake: Lake, wrong: dict[str, Any]):
    at = {"recorded_at": settings.utcnow(), "taken_back": False}
    with pytest.raises(contracts.ContractError, match="words_unless_taken_back|about_what_is_on_record"):
        lake.append("raw_bottle_origins", [ORIGIN | at | wrong])


def test_the_axes_and_styles_of_the_contract_are_those_of_the_ontology():
    [rule] = [c for c in contracts.checks("raw_taste_readings") if c.id == "a_term_that_can_be"]
    assert all(f"'{term}'" in rule.sql for term in (*ontology.axes(), *vocabulary.styles()))


def test_noting_without_asking_is_theirs_to_switch_on():
    assert settings.config("recommendations")["taste"]["note_without_asking"] is False
