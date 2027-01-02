"""Which bottle at home to open, over invented bottles and invented remarks. Three evenings stand behind it: a New Year's Eve
of issue #161, a Barbaresco of #130 and a flat Chablis of #164."""

from __future__ import annotations

import random
from typing import Any

import pytest

from wine_registry import ontology
from wine_registry.recs import AXES, POOR, steps
from wine_registry.recs.to_open import WHAT_IS_THERE, to_open
from wine_registry.recs.wishes import Limits

pytestmark = pytest.mark.usefixtures("lake")

# name: maker, colour, place, grape, axes, drink_status
AT_HOME = {
    "Loir Tilleul": ("Maison Loir", "white", "Graves", "semillon", (3, 2, 4, 0, 2.5, 3.5, 2), "DRINK_SOON"),
    "Vole Sancerre": ("Maison Vole", "white", "Sancerre", "sauvignon_blanc", (5, 4, 2, 0, 0, 2, 2), "PEAK"),
    "Quill Aligoté": (
        "Domaine Quill",
        "white",
        "Bourgogne Aligoté",
        "aligote",
        (5, 3.5, 2, 0, 0, 2, 1),
        "PEAK",
    ),
    "Wren Chablis": ("Domaine Wren", "white", "Chablis", "chardonnay", (4.5, 4.5, 2.5, 0, 1, 2, 1), "PEAK"),
    "Finch Chablis": ("Domaine Finch", "white", "Chablis", "chardonnay", (4.5, 4.5, 2.5, 0, 1, 2, 1), "PEAK"),
    "Merle Morgon": ("Domaine Merle", "red", "Morgon", "gamay", (4, 3, 2.5, 1.5, 0, 3, 2), "PEAK"),
    "Osprey Barbaresco": (
        "Cascina Osprey",
        "red",
        "Barbaresco",
        "nebbiolo",
        (4, 3, 4, 5, 2, 2.5, 2),
        "DRINK_SOON",
    ),
}
WHITES = ("Loir Tilleul", "Vole Sancerre", "Quill Aligoté", "Wren Chablis", "Finch Chablis")
NYE = ("cheese with Boursin", "chicken wings")


def said(words: str, **about: Any) -> dict[str, Any]:
    """A row of fct_taste_aspects: their own words, of wine in general unless `about` says otherwise."""
    row = {"aspect_id": f"{words}{sorted(about.items())}", "remark_id": words, "words": words, "quote": words}
    row |= {"said_on": "2026-12-01", "noted_at": "2026-12-01 18:00:00", "is_own": True, "is_faulty": False}
    return row | {"kind": "opinion", "meant_for": "themselves", "feeling": "liked", "said_before": []} | about


def likes(place: str) -> dict[str, Any]:
    return said(f"I love {place}", aspect_kind="place", term=ontology.resolve(place))


def of(name: str, words: str, feeling: str) -> dict[str, Any]:
    return said(words, aspect_kind="whole", subject=name, wine_ids=[name], about_kind="wine", feeling=feeling)


CRISP = said("I want my whites crisp", aspect_kind="axis", term="acidity")
THEIRS = (likes("Chablis"), likes("Saint-Romain"), likes("Sancerre"), CRISP)
TOO_TANNIC = said(
    "Too much tannin for me", aspect_kind="axis", term="tannin", amount="a_lot", feeling="mixed"
)


@pytest.fixture
def ask(tables):
    """`ask(*dishes, said=[...])`: a question to a cellar with one bottle of each wine."""

    def build(*dishes, said=(), only=(), opened=None, change=None, shuffle=None, drunk=(), **question):
        here, known, queue, places = [], [], [], {}
        for at, (name, wine) in enumerate(AT_HOME.items()):
            if only and name not in only:
                continue
            maker, colour, place, grape, axes, status = wine
            own = {"bottle_id": f"b-{name}", "wine_id": name}
            taste = dict(zip(AXES, axes, strict=True)) | {"colour": colour, "grapes": [grape]}
            about = own | taste | {"display_name": name, "producer": maker, "appellation": place}
            about |= {"status": "in_cellar", "storage_unit": "basement_fridge_1", "rack_slot": f"A{at}"}
            if name not in drunk:  # still a wine on record
                here.append(
                    about | {"drink_status": status, "as_of": "2026-12-31"} | (change or {}).get(name, {})
                )
            node = ontology.resolve(place)
            known.append(
                {"wine_id": name, "display_name": name, "producer": maker} | taste | {"appellation_id": node}
            )
            serving = {"serve_temp_min_c": 10, "serve_temp_max_c": 12, "decant_minutes": 0}
            queue.append(own | serving | {"queue_position": at})
            places[node] = {
                "appellation_id": node,
                "name": place,
                "level": "appellation",
                "colours": [colour],
            }
        named_too = {r["term"]: r["term"] for r in said if r.get("aspect_kind") == "place"}
        for node in named_too:
            name = ontology.name("place", node)
            places.setdefault(
                node, {"appellation_id": node, "name": name, "level": "appellation", "colours": ["white"]}
            )
        events = [
            {"bottle_id": f"b-{n}", "event_type": "opened", "occurred_at": day}
            for n, day in (opened or {}).items()
        ]
        marts = {"mart_cellar_current": here, "dim_wines": known, "mart_drink_now": queue}
        marts |= {"fct_cellar_inventory": events, "fct_taste_aspects": [*said]}
        marts["dim_appellations"] = list(places.values())
        if shuffle is not None:
            for rows in marts.values():
                random.Random(shuffle).shuffle(rows)
        return to_open(tables(**marts), dishes=dishes, **question)

    return build


def named(answer, part="wines"):
    return [bottle["wine"] for bottle in answer.get(part, [])]


# --- the evenings ---------------------------------------------------------------------------------------------------


def test_new_years_eve_gets_a_crisp_white_first_and_the_semillon_only_with_its_warning(ask):
    answer = ask(*NYE, said=THEIRS)
    assert named(answer)[0] in ("Vole Sancerre", "Wren Chablis", "Finch Chablis", "Quill Aligoté")
    assert "Loir Tilleul" not in named(answer)
    alone = ask(*NYE, said=THEIRS, only=("Loir Tilleul",))
    [semillon] = [*alone.get("wines", []), *alone.get("comes_nearest", [])]
    assert "It should go soon, but by what you have said it is not your usual style." in semillon["but"]
    assert "not your usual style" not in str(ask(*NYE, only=("Loir Tilleul",))), (
        "nothing says what their style is"
    )


def test_their_words_are_the_reason(ask):
    first = ask("raw oysters", said=THEIRS, only=("Wren Chablis", "Finch Chablis"))["wines"][0]
    assert first["wine"] == "Wren Chablis"
    assert first["why"] == "You said on 1 December 2026: “I love Chablis”."
    assert first["kept_in"] == "basement_fridge_1" and first["rack_slot"] and first["serve"]


def test_wagyu_with_a_very_tannic_wine_says_so_when_tannin_has_bothered_them(ask):
    reds = ("Merle Morgon", "Osprey Barbaresco")
    answer = ask("wagyu steak", said=[TOO_TANNIC], only=reds)
    [tannic] = [b for b in answer["wines"] if b["wine"] == "Osprey Barbaresco"]
    assert any(line.startswith("Very tannic, even with the fat. You said") for line in tannic["but"])
    alone = ask("wagyu steak", said=[TOO_TANNIC], only=("Osprey Barbaresco",))
    assert "Very tannic" in " ".join(alone["wines"][0]["but"])
    unsaid = ask("wagyu steak", only=("Osprey Barbaresco",))["wines"][0]
    assert "Very tannic" not in " ".join(unsaid.get("but", []))


def test_one_flat_chablis_is_left_out_and_the_other_chablis_is_not(ask):
    flat = of("Finch Chablis", "Tired and dull", "disliked")
    answer = ask("raw oysters", said=[*THEIRS, flat])
    assert "Finch Chablis" not in named(answer) and "Wren Chablis" in named(answer)
    assert "Tired and dull" in answer["left_out_by_their_words"][0]


def test_a_wine_they_were_of_two_minds_about_is_not_offered_as_liked(ask):
    mixed = of("Wren Chablis", "Not sure about this one", "mixed")
    answer = ask("raw oysters", said=[likes("Chablis"), mixed], only=("Wren Chablis", "Finch Chablis"))
    assert named(answer) == ["Finch Chablis", "Wren Chablis"]
    assert "Not sure about this one" in " ".join(answer["wines"][1]["but"])


def test_a_reason_that_was_corrected_is_not_quoted(ask):
    first = of("Wren Chablis", "Lovely, though a bit oaky", "liked")
    first["quote"] = "Lovely"
    oak = first | {"aspect_id": "oak", "aspect_kind": "axis", "term": "oak_level", "corrected_by": "later"}
    why = ask("raw oysters", said=[first, oak], only=("Wren Chablis",))["wines"][0]["why"]
    assert "“Lovely”" in why and "oaky" not in why


@pytest.mark.parametrize(
    "silent",
    [{"meant_for": "someone_else"}, {"kind": "request"}, {"is_faulty": True}, {"is_own": False}],
)
def test_what_is_not_their_taste_counts_for_nothing(ask, silent):
    wines = ("Wren Chablis", "Finch Chablis")
    flat = of("Finch Chablis", "Flat", "disliked") | silent
    assert ask("raw oysters", said=[flat], only=wines) == ask("raw oysters", only=wines)


# --- the order ------------------------------------------------------------------------------------------------------


def test_the_food_goes_before_their_taste_and_taste_before_running_out(ask):
    assert named(ask("raw oysters", said=[likes("Barbaresco")]))[0] != "Osprey Barbaresco"
    soon = {"Finch Chablis": {"drink_status": "DRINK_SOON"}}
    wines = ("Wren Chablis", "Finch Chablis")
    assert named(ask("raw oysters", only=wines, change=soon))[0] == "Finch Chablis"
    loved = [of("Wren Chablis", "Loved it", "liked")]
    assert named(ask("raw oysters", only=wines, change=soon, said=loved))[0] == "Wren Chablis"


def test_something_crisp_without_food(ask):
    assert named(ask(feel_like="something crisp", said=THEIRS))[0] in WHITES[1:]


def test_at_most_three_and_none_that_stood_open_too_long(ask):
    answer = ask(
        "raw oysters",
        said=THEIRS,
        change={"Wren Chablis": {"status": "opened"}},
        opened={"Wren Chablis": "2026-12-24"},
    )
    assert len(answer["wines"]) == 3 and "Wren Chablis" not in named(answer) + named(answer, "may_be_over")


@pytest.mark.parametrize(
    "question",
    [{}, {"feel_like": "something nice"}],
)
def test_without_food_or_taste_it_asks(ask, question):
    assert ask(**question) == {"question": WHAT_IS_THERE}


def test_what_suits_nothing_is_no_match(ask):
    answer = ask("chocolate cake")
    assert "wines" not in answer and answer["nothing_suits"]
    assert [b["how_well"] for b in answer["comes_nearest"]] == [POOR]


def test_a_colour_that_is_asked_for_is_kept_to(ask):
    assert set(named(ask("roast chicken", asked=Limits(colour="red")))) <= {
        "Merle Morgon",
        "Osprey Barbaresco",
    }


def test_the_same_question_gives_the_same_answer_whatever_the_order_of_the_rows(ask):
    first = ask(*NYE, said=THEIRS)
    assert ask(*NYE, said=THEIRS) == first
    assert all(ask(*NYE, said=THEIRS, shuffle=seed) == first for seed in range(3))


def test_a_step_that_is_not_built_changes_no_answer(ask, monkeypatch):
    questions = [(NYE, THEIRS), (("wagyu steak",), [TOO_TANNIC]), (("roast duck",), [])]
    with_them = [ask(*dishes, said=remarks) for dishes, remarks in questions]
    built = (steps.suits_the_food, steps.their_taste, steps.running_out)
    assert set(built) < set(steps.STEPS)
    monkeypatch.setattr(steps, "STEPS", built)
    assert [ask(*dishes, said=remarks) for dishes, remarks in questions] == with_them


def test_a_step_that_is_not_built_has_no_opinion_and_its_model_says_so():
    for step in (steps.grape_beside_place, steps.fat_and_tannin, steps.preference_model):
        assert step({}) is None
    with pytest.raises(NotImplementedError):
        steps.disagreements({})
    with pytest.raises(NotImplementedError):
        steps.predict_preference([], {})
    with pytest.raises(NotImplementedError):
        steps.what_to_buy([], 3)


def test_a_wine_they_liked_with_a_complaint_goes_after_one_without(ask):
    about = {"aspect_kind": "word", "term": "crisp", "amount": "a_little", "wine_ids": ["Wren Chablis"]}
    but = said("too soft", subject="Wren Chablis", feeling="disliked", than="the other one", **about)
    remarks = [likes("Chablis"), of("Wren Chablis", "It's good", "liked"), but]
    answer = ask("raw oysters", said=remarks, only=("Wren Chablis", "Finch Chablis"))
    assert named(answer) == ["Finch Chablis", "Wren Chablis"]
    assert "too soft" in " ".join(answer["wines"][1]["but"])


# --- what they ask for now, and what they said last -----------------------------------------------------------------


def disliked(kind: str, name: str, words: str) -> dict[str, Any]:
    return said(words, aspect_kind=kind, term=name, feeling="disliked")


def dated(row: dict[str, Any], day: str) -> dict[str, Any]:
    return row | {"said_on": day, "noted_at": f"{day} 18:00:00"}


CHABLIS = ("Wren Chablis", "Finch Chablis")


@pytest.mark.parametrize(
    "asked",
    [
        {"asked": Limits(only=("Chardonnay",))},
        {"asked": Limits(only=("Chablis",))},
        {"feel_like": "a Chardonnay"},
    ],
    ids=["only_from a grape", "only_from a place", "feel_like"],
)
def test_a_grape_they_ask_for_now_is_not_emptied_by_an_older_dislike(ask, asked):
    remark = disliked("grape", "chardonnay", "I don't like Chardonnay")
    answer = ask("raw oysters", said=[remark], only=CHABLIS, **asked)
    assert set(named(answer)) == set(CHABLIS) and "nothing_suits" not in answer
    assert all("I don't like Chardonnay" in " ".join(b["but"]) for b in answer["wines"])
    unasked = ask("raw oysters", said=[remark], only=CHABLIS)
    assert not named(unasked) and unasked["left_out_by_their_words"]
    assert "what they asked for" not in str(unasked)


@pytest.mark.parametrize(
    "question",
    [
        {"asked": Limits(colour="white")},
        {"feel_like": "red or white"},
        {"asked": Limits(only=("Chardonnay",))},
    ],
    ids=["one colour", "two colours", "a grape of that colour"],
)
def test_a_colour_they_ask_for_now_is_offered_with_the_old_remark_as_a_doubt(ask, question):
    remark = disliked("style", "white", "I don't like white wine")
    answer = ask("raw oysters", said=[remark], only=CHABLIS, **question)
    assert set(named(answer)) == set(CHABLIS)
    assert "I don't like white wine" in " ".join(answer["wines"][0]["but"])


def test_a_colour_they_refuse_asks_for_no_other(ask):
    remark = disliked("style", "white", "I don't like white wine")
    answer = ask("raw oysters", said=[remark], only=CHABLIS, asked=Limits(not_colours=("rose",)))
    assert not named(answer)


def test_of_one_wine_they_spoke_against_it_is_not_called_unasked_for(ask):
    flat = of("Finch Chablis", "Tired and dull", "disliked")
    answer = ask("raw oysters", said=[flat], only=("Finch Chablis",), asked=Limits(only=("Chablis",)))
    assert "what they asked for" not in str(answer) and answer["left_out_by_their_words"]


LOVES_TANNIN = said("I love big tannic reds now", aspect_kind="axis", term="tannin", amount="a_lot")


def test_a_newer_word_on_tannin_goes_before_an_older_one(ask):
    old, new = dated(TOO_TANNIC, "2025-03-01"), dated(LOVES_TANNIN, "2026-12-01")
    answer = ask("wagyu steak", said=[old, new], only=("Osprey Barbaresco",))
    assert "Too much tannin" not in str(answer) and "Very tannic" not in str(answer)
    back = ask(
        "wagyu steak",
        said=[dated(TOO_TANNIC, "2026-12-01"), dated(LOVES_TANNIN, "2025-03-01")],
        only=("Osprey Barbaresco",),
    )
    assert "Very tannic" in str(back)


def test_a_newer_liking_of_one_wine_goes_before_an_older_complaint_of_it(ask):
    about = {"aspect_kind": "word", "term": "crisp", "amount": "a_little", "wine_ids": ["Wren Chablis"]}
    thin = said("a bit thin", subject="Wren Chablis", feeling="disliked", **about)
    loved = of("Wren Chablis", "Loved it tonight", "liked")
    remarks = [dated(thin, "2025-03-01"), dated(loved, "2026-12-01")]
    [wine] = ask("raw oysters", said=remarks, only=("Wren Chablis",))["wines"]
    assert "Loved it tonight" in wine["why"] and "a bit thin" not in str(wine)
    later = [dated(thin, "2026-12-01"), dated(loved, "2025-03-01")]
    assert "a bit thin" in str(ask("raw oysters", said=later, only=("Wren Chablis",))["wines"][0]["but"])


def test_an_old_complaint_of_a_wine_since_loved_gives_it_no_warning(ask):
    harsh = TOO_TANNIC | {
        "aspect_id": "harsh",
        "subject": "Osprey Barbaresco",
        "wine_ids": ["Osprey Barbaresco"],
    }
    loved = of("Osprey Barbaresco", "Loved it tonight", "liked")
    remarks = [dated(harsh, "2025-03-01"), dated(loved, "2026-12-01")]
    assert "Very tannic" not in str(ask("wagyu steak", said=remarks, only=("Osprey Barbaresco",)))


# --- bottles that stood open too long -------------------------------------------------------------------------------


def test_a_bottle_left_out_for_being_open_too_long_is_named(ask):
    opened = {"Merle Morgon": "2026-12-01"}
    change = {"Merle Morgon": {"status": "opened"}}
    line = '"Merle Morgon": open since 1 December 2026.'
    only_red = ("Merle Morgon", "Wren Chablis")
    for question in ({"feel_like": "a red"}, {"asked": Limits(only=("Morgon",))}):
        answer = ask("roast chicken", only=only_red, opened=opened, change=change, **question)
        assert answer["open_too_long"] == [line]
        assert "what they asked for" not in str(answer)
    assert "open_too_long" not in ask(
        "raw oysters", feel_like="a white", only=only_red, opened=opened, change=change
    )
    unknown = ask("roast chicken", only=("Merle Morgon",), change=change)
    assert unknown["open_too_long"] == ['"Merle Morgon": open, no day on record.']


# --- one dislike asked against says nothing of the others -----------------------------------------------------------

NO_WHITE = disliked("style", "white", "I don't like white wine")
NO_SWEET = disliked("style", "sweet", "I don't like sweet wine")
NO_BUBBLES = disliked("style", "sparkling", "I don't like sparkling wine")
NO_CHARDONNAY = disliked("grape", "chardonnay", "I don't like Chardonnay")
NO_CHABLIS = disliked("place", ontology.resolve("Chablis"), "I don't like Chablis")


@pytest.mark.parametrize(
    ("asked", "answered", "other", "is_bubbly"),
    [
        (Limits(colour="white"), NO_WHITE, NO_SWEET, False),
        (Limits(sweetness="sweet"), NO_SWEET, NO_WHITE, False),
        (Limits(sparkling=True), NO_BUBBLES, NO_WHITE, True),
        (Limits(only=("Chardonnay",)), NO_CHARDONNAY, NO_SWEET, False),
        (Limits(only=("Chablis",)), NO_CHABLIS, NO_SWEET, False),
        (Limits(only=("Chardonnay",)), NO_CHARDONNAY, NO_CHABLIS, False),
    ],
    ids=["colour", "sweetness", "bubbles", "grape", "place", "grape beside place"],
)
def test_only_the_dislike_they_ask_against_becomes_a_doubt(ask, asked, answered, other, is_bubbly):
    is_sweet = NO_SWEET in (answered, other)
    change = {"Wren Chablis": {"sweetness": "sweet" if is_sweet else None, "is_sparkling": is_bubbly}}
    question = {"only": ("Wren Chablis",), "change": change, "asked": asked}
    alone = ask(said=[answered], **question)
    [wine] = [*alone.get("wines", []), *alone.get("comes_nearest", [])]
    assert answered["quote"] in " ".join(wine["but"])
    both = ask(said=[answered, other], **question)
    assert not named(both) and not named(both, "comes_nearest")
    assert other["quote"] in both["left_out_by_their_words"][0]


@pytest.mark.parametrize("word", ["soft", "mellow", "easy", "round"])
def test_only_a_word_about_tannin_answers_a_complaint_of_it(ask, word):
    later = said(f"I don't like {word} wines", aspect_kind="word", term=word, feeling="disliked")
    remarks = [dated(TOO_TANNIC, "2025-03-01"), dated(later, "2026-12-01")]
    assert "Very tannic" in str(ask("wagyu steak", said=remarks, only=("Osprey Barbaresco",)))


def test_a_newer_liking_of_tannic_wines_answers_it(ask):
    later = said("I like them tannic", aspect_kind="word", term="tannic")
    remarks = [dated(TOO_TANNIC, "2025-03-01"), dated(later, "2026-12-01")]
    assert "Very tannic" not in str(ask("wagyu steak", said=remarks, only=("Osprey Barbaresco",)))


# --- a complaint of one wine, and a grape that is only likely --------------------------------------------------------

THIN = [
    {"aspect_kind": "word", "term": "thin"},
    {"aspect_kind": "axis", "term": "body", "amount": "a_little"},
]


def of_one(words: str, wine: str, **about: Any) -> dict[str, Any]:
    return said(words, subject=wine, wine_ids=[wine], about_kind="wine", feeling="disliked", **about)


@pytest.mark.parametrize("about", THIN, ids=["word", "axis"])
@pytest.mark.parametrize(
    "question", [{"feel_like": "crisp"}, {"dishes": ("raw oysters",)}], ids=["crisp", "oysters"]
)
def test_a_complaint_of_one_wine_is_told_of_that_wine_alone(ask, question, about):
    question = dict(question)
    dishes = question.pop("dishes", ())
    remarks = [likes("Sancerre"), of_one("too thin", "Quill Aligoté", **about)]
    wines = ("Quill Aligoté", "Wren Chablis", "Vole Sancerre")
    soon = {name: {"drink_status": "DRINK_SOON"} for name in wines}
    answer = ask(*dishes, said=remarks, only=wines, change=soon, **question)
    plain = ask(*dishes, said=remarks[:1], only=wines, change=soon, **question)
    of_it = {b["wine"]: b for b in answer["wines"]}
    assert "You said of Quill Aligoté on 1 December 2026: “too thin”." in of_it.pop("Quill Aligoté")["but"]
    assert list(of_it.values()) == [b for b in plain["wines"] if b["wine"] != "Quill Aligoté"]
    assert "liked less" not in str(answer)


@pytest.mark.parametrize(
    "remarks",
    [
        [said("I don't like light wines", aspect_kind="word", term="light", feeling="disliked")],
        [of_one("thin", name, aspect_kind="word", term="thin") for name in ("Merle Morgon", "Finch Chablis")],
    ],
    ids=["said in general", "said of two wines"],
)
def test_what_they_say_in_general_or_of_several_wines_counts_for_every_wine(ask, remarks):
    answer = ask("raw oysters", said=remarks, only=("Quill Aligoté",), change={"Quill Aligoté": {"status": "opened"}},
                 opened={"Quill Aligoté": "2026-12-31"})  # fmt: skip
    but = " ".join(answer["wines"][0]["but"])
    assert "you said you liked less" in but and "not your usual style" in but


def test_one_complaint_of_a_colour_keeps_no_other_wine_back(ask):
    remark = of_one("too white for me", "Finch Chablis", aspect_kind="style", term="white")
    assert "Wren Chablis" in named(ask("raw oysters", said=[remark], only=CHABLIS))


ROSES = {
    "Loir Tilleul": {"colour": "rose", "grapes": [], "usual_grapes": ["grenache", "cinsault"]},
    "Vole Sancerre": {"colour": "rose", "grapes": ["grenache"], "drink_status": "PEAK"},
}


def test_a_wine_that_is_only_likely_of_the_grape_comes_after_and_says_so(ask):
    answer = ask(only=tuple(ROSES), change=ROSES, asked=Limits(only=("Grenache",)))
    assert named(answer) == ["Vole Sancerre", "Loir Tilleul"]
    recorded, guessed = (" ".join(b.get("but", [])) for b in answer["wines"])
    assert "guess" in guessed and "guess" not in recorded
    assert answer["kept_to"] == ['Kept to "Grenache", on record or guessed.']
    alone = ask(only=("Vole Sancerre",), change=ROSES, asked=Limits(only=("Grenache",)))
    assert alone["kept_to"] == ['Kept to "Grenache".'] and "guess" not in str(alone)


# --- of whom a remark speaks ----------------------------------------------------------------------------------------


def of_maker(words: str, maker: str, **about: Any) -> dict[str, Any]:
    return said(
        words, **{"subject": maker, "wine_ids": [], "wineries": [maker], "about_kind": "winery"} | about
    )


def thin_of(*wines: str, words: str = "too thin", maker: str = "Domaine Quill") -> dict[str, Any]:
    subject = wines[0] if len(wines) == 1 else None
    about = {"aspect_kind": "word", "term": "thin", "feeling": "disliked", "about_kind": "wine"}
    return said(words, subject=subject, wine_ids=list(wines), wineries=[maker], **about)


THIN_MAKER = of_maker(
    "Domaine Quill is always too thin", "Domaine Quill", aspect_kind="word", term="thin", feeling="disliked"
)
SOON = {name: {"drink_status": "DRINK_SOON"} for name in AT_HOME}


def test_a_complaint_of_a_maker_is_told_on_their_wines_alone(ask):
    answer = ask("raw oysters", said=[THIN_MAKER], only=("Quill Aligoté", "Wren Chablis"))
    but = {b["wine"]: " ".join(b.get("but", [])) for b in answer["wines"]}
    assert (
        "You said of Domaine Quill on 1 December 2026: “Domaine Quill is always too thin”."
        in but["Quill Aligoté"]
    )
    assert "thin" not in but["Wren Chablis"] and "liked less" not in str(answer)


@pytest.mark.parametrize(
    ("remarks", "is_general"),
    [
        ([thin_of("Quill Aligoté"), thin_of("Quill Aligoté", "Quill 2020", words="still thin")], False),
        ([THIN_MAKER, thin_of("Quill Aligoté")], False),
        ([thin_of("Merle Morgon", "Finch Chablis", words="both too thin")], False),
        ([THIN_MAKER, thin_of("Finch Chablis", maker="Domaine Finch")], True),
        ([thin_of("Merle Morgon"), thin_of("Finch Chablis", maker="Domaine Finch")], True),
    ],
    ids=["overlapping ids", "maker and their wine", "one remark of two", "maker and another's", "two wines"],
)
def test_a_complaint_is_a_taste_only_when_said_of_two(ask, remarks, is_general):
    answer = ask("raw oysters", said=remarks, only=("Vole Sancerre",))
    assert ("liked less" in str(answer)) is is_general


def test_a_later_liking_that_overlaps_answers_a_complaint_of_tannin(ask):
    old = TOO_TANNIC | {
        "subject": "Osprey Barbaresco",
        "wine_ids": ["Osprey Barbaresco"],
        "about_kind": "wine",
    }
    new = LOVES_TANNIN | {"wine_ids": ["Osprey Barbaresco", "Osprey 2019"], "about_kind": "wine"}
    remarks = [dated(old, "2025-03-01"), dated(new, "2026-12-01")]
    assert "Very tannic" not in str(ask("wagyu steak", said=remarks, only=("Osprey Barbaresco",)))


@pytest.mark.parametrize(
    ("remark", "asked"),
    [(NO_WHITE, Limits(colour="white")), (NO_CHARDONNAY, Limits(only=("Chardonnay",)))],
    ids=["colour", "grape"],
)
def test_what_they_said_in_general_and_ask_against_still_makes_it_not_their_style(ask, remark, asked):
    answer = ask("raw oysters", said=[remark], only=("Wren Chablis",), change=SOON, asked=asked)
    assert "not your usual style" in " ".join(answer["wines"][0]["but"])


def praised(wine: str) -> list[dict[str, Any]]:
    about = {"subject": wine, "wine_ids": [wine], "about_kind": "wine"}
    return [
        of(wine, f"so crisp, loved the {wine}", "liked"),
        said(f"so crisp {wine}", aspect_kind="axis", term="acidity", **about),
    ]


@pytest.mark.parametrize(
    ("remarks", "bottle", "is_a_style"),
    [
        (praised("Quill Aligoté"), "Loir Tilleul", False),
        ([*praised("Quill Aligoté"), *praised("Merle Morgon")], "Osprey Barbaresco", True),
        (
            [*praised("Quill Aligoté"), likes("Chablis") | {"wine_ids": ["Quill Aligoté"]}],
            "Loir Tilleul",
            True,
        ),
    ],
    ids=["one wine", "two wines", "its place named too"],
)
def test_praise_of_one_wine_makes_no_style(ask, remarks, bottle, is_a_style):
    only = (bottle, "Quill Aligoté", "Merle Morgon")
    drunk = ("Quill Aligoté", "Merle Morgon")
    flat = {
        "Osprey Barbaresco": SOON["Osprey Barbaresco"] | {"acidity": 2}
    }  # far from "crisp" said of two wines
    answer = ask("roast chicken", said=remarks, only=only, drunk=drunk, change=SOON | flat)
    assert ("not your usual style" in str(answer)) is is_a_style


# --- what is asked now goes first -----------------------------------------------------------------------------------

# Praise of a place given through a white wine; the red at home from there is open.
OPEN_RED = {"Merle Morgon": {"status": "opened"}}
PRAISE = (likes("Morgon") | {"wine_ids": ["Wren Chablis"], "subject": "Wren Chablis"},)
CRISP_WHITES = ("Vole Sancerre", "Quill Aligoté")


@pytest.mark.parametrize("acidity", [3, 4], ids=["not crisp", "crisp"])
@pytest.mark.parametrize(
    "question", [{"feel_like": "something crisp"}, {"dishes": ("roast chicken",)}], ids=["crisp", "chicken"]
)
def test_an_open_red_is_not_put_first_by_praise_of_a_white(ask, question, acidity):
    question = dict(question)
    dishes = question.pop("dishes", ())
    red_there = {"Merle Morgon": OPEN_RED["Merle Morgon"] | {"acidity": acidity}}
    events = {"only": ("Merle Morgon", "Wren Chablis", *CRISP_WHITES), "drunk": ("Wren Chablis",)}
    events |= {"change": red_there, "opened": {"Merle Morgon": "2026-12-30"}}
    thin = thin_of("Quill Aligoté")
    answer = ask(*dishes, said=[*PRAISE, thin], **events, **question)
    assert "I love Morgon" not in str(answer)
    if acidity == 3 and not dishes:
        assert named(answer)[-1] == "Merle Morgon"


def test_praise_said_in_general_counts_for_every_colour(ask):
    [red] = ask("roast chicken", said=[likes("Morgon")], only=("Merle Morgon",))["wines"]
    assert "I love Morgon" in red["why"]


def test_a_wine_that_is_not_as_asked_goes_after_those_that_are(ask):
    soft = {"Merle Morgon": {"acidity": 3}}
    answer = ask(
        feel_like="something crisp", said=[likes("Morgon")], only=("Merle Morgon", *CRISP_WHITES), change=soft
    )
    assert named(answer)[-1] == "Merle Morgon"


FULL = said("I like full-bodied wines", aspect_kind="word", term="full bodied")


@pytest.mark.parametrize(
    ("remarks", "white"),
    [
        ([FULL, of("Merle Morgon", "Loved it", "liked")], "Quill Aligoté"),
        (
            [of("Merle Morgon", "Loved it", "liked"), of("Osprey Barbaresco", "Loved that", "liked")],
            "Loir Tilleul",
        ),
    ],
    ids=["said in general beside a liked red", "two liked reds"],
)
def test_likings_of_reds_still_say_that_a_white_is_far_from_their_style(ask, remarks, white):
    reds = ("Merle Morgon", "Osprey Barbaresco")
    answer = ask("roast chicken", said=remarks, only=(white, *reds), drunk=reds, change=SOON)
    [found] = [*answer.get("wines", []), *answer.get("comes_nearest", [])]
    assert "not your usual style" in " ".join(found["but"])


def test_what_they_said_in_general_orders_wines_of_a_colour_they_praised_none_of(ask):
    red = of("Merle Morgon", "Loved it", "liked")
    events = {"only": ("Quill Aligoté", "Wren Chablis", "Merle Morgon"), "drunk": ("Merle Morgon",)}
    assert named(ask("cheese", said=[red], **events))[0] == "Quill Aligoté"
    assert named(ask("cheese", said=[FULL, red], **events))[0] == "Wren Chablis"


@pytest.mark.parametrize(
    ("question", "first"),
    [
        ({"feel_like": "something crisp"}, "Vole Sancerre"),
        ({"feel_like": "a crisp red"}, "Merle Morgon"),
        ({"feel_like": "something crisp", "only": ("Merle Morgon",)}, "Merle Morgon"),
        ({"feel_like": "fresh"}, "Merle Morgon"),
        ({"feel_like": "light and fresh"}, "Vole Sancerre"),
        ({"dishes": ("crispy pork",)}, "Merle Morgon"),
    ],
    ids=["crisp", "a crisp red", "only reds at home", "fresh", "light and fresh", "crispy food"],
)
def test_a_word_said_of_whites_puts_them_before_an_open_red(ask, question, first):
    question = {"only": ("Merle Morgon", *CRISP_WHITES)} | question
    events = {"change": OPEN_RED, "opened": {"Merle Morgon": "2026-12-30"}}
    assert named(ask(*question.pop("dishes", ()), **events, **question))[0] == first


def test_with_a_dish_what_suits_it_goes_before_what_they_ask(ask):
    wines = ("Wren Chablis", "Osprey Barbaresco")
    question = {"feel_like": "something full-bodied", "only": wines}
    assert named(ask("mushroom risotto", **question)) == ["Wren Chablis", "Osprey Barbaresco"]
    assert named(ask(**question))[0] == "Osprey Barbaresco"


def test_a_wine_near_what_they_said_in_general_is_not_far_from_their_style(ask):
    crisp = said("I like crisp wines", aspect_kind="word", term="crisp")
    red = of("Merle Morgon", "Loved it", "liked")
    events = {"only": ("Quill Aligoté", "Merle Morgon"), "drunk": ("Merle Morgon",), "change": SOON}
    assert "not your usual style" not in str(ask("raw oysters", said=[crisp, red], **events))


@pytest.mark.parametrize("term", ["full bodied", "full-bodied", "Full_Bodied"])
def test_a_stored_word_is_read_however_it_is_joined(ask, term):
    full = said("I like full-bodied wines", aspect_kind="word", term=term)
    red = of("Merle Morgon", "Loved it", "liked")
    events = {"only": ("Quill Aligoté", "Wren Chablis", "Merle Morgon"), "drunk": ("Merle Morgon",)}
    assert named(ask("cheese", said=[full, red], **events))[0] == "Wren Chablis"


def test_a_general_dislike_brings_no_wine_near_their_style(ask):
    reds = ("Merle Morgon", "Osprey Barbaresco")
    oaky = said("I don't like oaky wines", aspect_kind="word", term="oaky", feeling="disliked")
    remarks = [of(reds[0], "Loved it", "liked"), of(reds[1], "Loved that", "liked"), oaky]
    answer = ask("roast chicken", said=remarks, only=("Quill Aligoté", *reds), drunk=reds, change=SOON)
    [white] = [*answer.get("wines", []), *answer.get("comes_nearest", [])]
    assert "not your usual style" in " ".join(white["but"])


@pytest.mark.parametrize(
    ("feel_like", "first"),
    [
        ("something crisp and fresh", "Vole Sancerre"),
        ("crisp and bright", "Vole Sancerre"),
        ("something fresh and crisp", "Vole Sancerre"),
        ("not crisp but fresh", "Merle Morgon"),
        ("less crisp, fresh", "Merle Morgon"),
    ],
)
def test_a_word_of_whites_counts_wherever_it_stands(ask, feel_like, first):
    events = {"change": OPEN_RED, "opened": {"Merle Morgon": "2026-12-30"}}
    assert named(ask(feel_like=feel_like, only=("Merle Morgon", *CRISP_WHITES), **events))[0] == first


@pytest.mark.parametrize(
    ("acidity", "first"), [(3, "Quill Aligoté"), (1, "Merle Morgon")], ids=["fair", "poor"]
)
def test_a_crisper_red_goes_before_a_white_only_when_the_white_is_poor(ask, acidity, first):
    change = {"Merle Morgon": {"acidity": 3.4}, "Quill Aligoté": {"acidity": acidity}}
    only = ("Merle Morgon", "Quill Aligoté")
    assert named(ask(feel_like="something crisp", only=only, change=change))[0] == first
