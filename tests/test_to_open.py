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

    def build(*dishes, said=(), only=(), opened=None, change=None, shuffle=None, **question):
        here, known, queue, places = [], [], [], {}
        for at, (name, wine) in enumerate(AT_HOME.items()):
            if only and name not in only:
                continue
            maker, colour, place, grape, axes, status = wine
            own = {"bottle_id": f"b-{name}", "wine_id": name}
            taste = dict(zip(AXES, axes, strict=True)) | {"colour": colour, "grapes": [grape]}
            about = own | taste | {"display_name": name, "producer": maker, "appellation": place}
            about |= {"status": "in_cellar", "storage_unit": "basement_fridge_1", "rack_slot": f"A{at}"}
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
