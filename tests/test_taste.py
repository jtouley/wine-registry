"""What a person says about wine: kept word for word, read apart, taken back and replaced."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from wine_registry import contracts, ontology, settings
from wine_registry.ingest import cellar, wines
from wine_registry.lake import Lake
from wine_registry.taste import origins, phrases, remarks, vocabulary

SAID = "Loved how crisp the Essai was, but a bit too much oak. Better with fish than the Quillo"


def aspect(kind: str, quote: str, term: str | None = None, **fields: Any) -> dict[str, Any]:
    stated = {"feeling": "liked", "strength": "plain", "sureness": "clear"}
    return {"aspect_kind": kind, "term": term, "quote": quote} | stated | fields


CRISP = aspect("word", "how crisp", "crisp", strength="strong")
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
    assert answer["noted"] == "Noted: you like “crisp”; too much oak for you."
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
    assert answer["noted"] == "Noted: you liked it; you liked “the Quillo”."
    assert "wine_ids" in answer["messages"][0]


def test_a_dry_run_shows_the_line_and_writes_nothing(lake: Lake, bottle_id: str):
    answer = remarks.remember(lake, SAID, [CRISP], bottle_ids=[bottle_id], dry_run=True)
    assert answer["remark_id"] is None and answer["noted"] == "Noted: you like “crisp”."
    assert list(lake.rows("raw_taste_remarks")) == []


def test_a_call_that_is_sent_twice_is_one_remark(lake: Lake):
    first, second = (remarks.remember(lake, SAID, [CRISP]) for _ in range(2))
    assert first["remark_id"] == second["remark_id"]
    assert (second["noted"], second["aspects"]) == ("This was noted before.", [])
    assert len(list(lake.rows("raw_taste_remarks"))) == len(readings(lake)) == 1
    assert remarks.remember(lake, SAID, [CRISP], said_on=date(2020, 1, 1))["remark_id"] != first["remark_id"]


def test_a_wine_that_is_not_on_record_keeps_the_name_they_gave_it(lake: Lake):
    words = "Best wine I ever had was that Quillo at the lake"
    whole = aspect("whole", "Best wine I ever had", strength="favourite")
    answer = remarks.remember(lake, words, [whole], about_name="that Quillo", occasion="at the lake")
    assert answer["noted"] == "Noted: it is your favourite so far."
    [remark] = lake.rows("raw_taste_remarks")
    assert (remark["about"], remark["about_name"], remark["occasion"]) == ([], "that Quillo", "at the lake")


def test_the_names_on_record_are_known_to_the_check(lake: Lake, bottle_id: str):
    """They said "shabli", the reader names the wine in full; the same when the words are read again."""
    both = [aspect("whole", "nice", name) for name in ("Mas Essai Chablis", "Mas Essai")]
    [wine_id] = wines.on_record(lake)
    for about in ({"bottle_ids": [bottle_id]}, {"wine_ids": [wine_id]}, {"winery": "mas essai"}):
        remark_id = remarks.remember(lake, f"nice shabli {len(about)}{[*about]}", both, **about)["remark_id"]
        assert remarks.read_again(lake, remark_id, both[1:])["aspects"][0]["term"] == "Mas Essai"
    with pytest.raises(ValueError, match="did not speak of"):
        remarks.remember(lake, "nice shabli", both)


def test_a_comparison_with_a_wine_on_record_shows_no_id(lake: Lake, bottle_id: str):
    [wine_id] = wines.on_record(lake)
    crisper = aspect("word", "crisper than that one", "crisp", amount="a_lot", than=wine_id)
    answer = remarks.remember(lake, "It's crisper than that one", [crisper], about_name="the Quillo")
    assert answer["noted"] == "Noted: more “crisp” than the other one, which you like."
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
        ({"instructions": "v1"}, "version that came with them"),
        ({"kind": "verdict"}, "kind"),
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


# --- later lines --------------------------------------------------------------------------------------------------------


def test_a_remark_is_taken_back_by_a_line_and_not_twice(lake: Lake):
    remark_id = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    assert SAID in remarks.take_back(lake, remark_id)["noted"]
    assert remarks.standing(lake) == {}
    assert [line["words"] for line in lake.rows("raw_taste_remarks")] == [SAID, None]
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


def test_kept_words_can_be_read_again(lake: Lake):
    remark_id = remarks.remember(lake, SAID, [CRISP])["remark_id"]
    assert remarks.read_again(lake, remark_id, [OAK])["noted"] == "Noted: too much oak for you."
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
        (aspect("word", "crisp", "crisp", feeling="adored"), "feeling is one of"),
        (aspect("word", "crisp", "crisp", strength="9"), "strength is one of"),
        (aspect("nothing", "crisp", "crisp"), "aspect_kind is one of"),
        (aspect("word", "crisp", "crisp", amount="7 of 10"), "amount is one of"),
        (aspect("dish", "crisp", "oysters", amount="a_lot"), "a dish has no amount"),
        (aspect("word", "crisp", "crisp", than="the other"), "whether this wine has more or less"),
        (aspect("word", "crisp", "crisp", score=9), "no field 'score'"),
    ],
)
def test_a_reading_the_words_do_not_bear_out_is_refused(wrong: dict[str, Any], problem: str):
    with pytest.raises(ValueError, match=problem):
        vocabulary.checked([wrong], WORDS)


@pytest.mark.parametrize(
    "kind, name, heard, problem",
    [
        ("grape", "Chardonnay", "the shabli", "too far from Chardonnay: ask them"),
        ("place", "Burgundy", "shabli", "too far from Burgundy"),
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
        ("place", "New Zealand", "kiwi", ""),
        ("place", "Chablis", "shabli", " (from “shabli”)"),
        ("grape", "Cabernet Sauvignon", "cab", " (from “cab”)"),
        ("grape", "Assyrtiko", "a seer teeko", " (from “a seer teeko”)"),
        ("grape", "Pinot Noir", "peanut noir", " (from “peanut noir”)"),
        ("grape", "Gewürztraminer", "ga verts tra meaner", " (from “ga verts tra meaner”)"),
        ("place", "Rioja", "ree oh ha", " (from “ree oh ha”)"),
        ("place", "Barolo", "barrel oh", " (from “barrel oh”)"),
    ],
)
def test_a_name_that_was_misheard_or_cut_short_is_known(
    kind: str, name: str, heard: str | None, came_from: str
):
    given = aspect(kind, "crisp", name, heard=heard)
    [row] = vocabulary.checked([given], f"{WORDS} {heard}")
    assert phrases.phrase(row) == f"you like {name}{came_from}"


@pytest.mark.parametrize(
    "name, words, subject",
    [
        ("Domaine Quillo Sancerre", "the quillo was a treat", []),  # they say one word of the name
        (
            "the Sancerre",
            "the sans air had more of it",
            ["Domaine Quillo Sancerre"],
        ),  # misheard, but it is the subject
        ("Domaine Quillo Sancerre", "the sans air had more of it", ["Domaine Quillo Sancerre"]),
        ("Weingut Essai", "the essai's still my favourite of the two", ["Quillo Pinot Blanc"]),
        ("Cantina Quillo", "I'd buy quillo again in a heartbeat", ["Cantina Quillo", "Mas Essai"]),
    ],
)
def test_a_wine_of_the_subject_or_known_by_one_word_was_spoken_of(name: str, words: str, subject: list[str]):
    whole = aspect("whole", words.split()[-1], name)
    assert vocabulary.checked([whole], words, subject)[0]["term"] == name


@pytest.mark.parametrize("name", ["Domaine Essai", "the red wine", "Quillon"])
def test_a_wine_nobody_spoke_of_is_refused(name: str):
    """Not by a word that half the wineries share, nor by the colour."""
    with pytest.raises(ValueError, match="did not speak of"):
        vocabulary.checked([aspect("whole", "nice", name)], "Domaine Quillo red, nice", ["Domaine Quillo"])


@pytest.mark.parametrize(
    "wrong",
    [
        aspect("other", "corked", "corked", feeling="disliked"),
        aspect("whole", "It was corked, awful", feeling="disliked"),
        aspect("word", "badly corked", "musty", feeling="disliked"),
    ],
)
def test_a_spoiled_bottle_does_not_count_against_the_wine(wrong: dict[str, Any]):
    words = "It was corked, awful. The other one badly corked too. Pity, I like Quillo."
    with pytest.raises(ValueError, match="a fault of the bottle"):
        vocabulary.checked([wrong], words, ["Quillo"])
    assert vocabulary.checked([aspect("whole", "I like Quillo")], words, ["Quillo"])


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
        (aspect("dish", "the shabli", " grilled  fish "), "grilled fish"),
    ],
)
def test_a_term_gets_the_name_the_ontology_has_for_it(right: dict[str, Any], term: str):
    assert vocabulary.checked([right], WORDS)[0]["term"] == term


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
    ],
)
def test_what_people_say_every_day_can_be_noted(
    words: str, kind: str, term: str, amount: str | None, axis: tuple[str, int] | None, noted: str
):
    """Dislikes all of them. On the axis a word speaks of most, the person wants to go the other way."""
    given = aspect(kind, words, term, amount=amount, feeling="disliked")
    [row] = vocabulary.checked([given], words)
    assert phrases.phrase(row) == noted
    wanted = toward(row)
    most = max(wanted, key=lambda a: abs(wanted[a]), default=None)
    assert (most and (most, 1 if wanted[most] > 0 else -1)) == axis


# --- the vocabulary -----------------------------------------------------------------------------------------------------


def test_the_words_for_taste_fit_the_ontology():
    own = settings.ontology("taste_words")
    assert tuple(own["axes"]) == ontology.axes()
    assert all(set(words) == {"name", "is", "a_lot", "a_little"} for words in own["axes"].values())
    assert all(ontology.name("place", key) for key in own["places"])
    for word, shares in own["several"].items():
        assert set(shares) <= set(ontology.axes()) and all(-1 <= s <= 1 for s in shares.values()), word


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
    kept_by_us = {"aspect_id", "reading_id", "remark_id", "recorded_at", "instructions"}
    assert set(given["aspect"]) == set(contracts.load("raw_taste_readings").columns) - kept_by_us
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
        (aspect("whole", "q", amount="a_little", than="the Quillo"), "you liked it less than the Quillo"),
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
        (aspect("place", "q", "fr-burgundy-chablis"), "you like Chablis"),
        (aspect("style", "q", "rose", feeling="unsure"), "you're not sure about rosé wine"),
        (aspect("dish", "q", "oysters"), "you like it with oysters"),
    ],
)
def test_a_reading_is_said_back_in_plain_words(row: dict[str, Any], said: str):
    full = {"amount": None, "than": None, "heard": None} | row
    assert phrases.phrase(full) == said


# --- how bottles came ---------------------------------------------------------------------------------------------------


def test_how_bottles_came_is_kept_as_said(lake: Lake, bottle_id: str):
    origins.say(lake, "subscription", "all theirs come through the club", winery="Mas Essai")
    origins.say(lake, "chosen", "this one I picked because I love it", bottle_ids=[bottle_id])
    kept = [(o["about_kind"], o["about"], o["came_by"]) for o in lake.rows("raw_bottle_origins")]
    assert kept == [("winery", "Mas Essai", "subscription"), ("bottle", bottle_id, "chosen")]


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
