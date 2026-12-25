"""What counts of what was said before, over invented remarks."""

from __future__ import annotations

import pytest
from conftest import taste_aspect

from wine_registry import ontology
from wine_registry.recs.said_before import Before, said_before

pytestmark = pytest.mark.usefixtures("lake")

LATER = "2026-11-02"
OAKY = {"aspect_kind": "word", "term": "oaky", "feeling": "disliked", "amount": "a_lot"}


@pytest.fixture
def before(tables):
    def read(*aspects, **more) -> Before:
        return said_before(tables(fct_taste_aspects=aspects, **more))

    return read


def test_a_wine_is_known_by_its_name_on_record_and_the_favourite_comes_first(before):
    wine = {"wine_id": "w", "display_name": "Durand Chablis 2021", "colour": "white"}
    found = before(
        taste_aspect("nice", subject="Maison Vole Volnay", said_on=LATER),
        taste_aspect("the best I had", wine_ids=["w"], strength="favourite"),
        dim_wines=[wine],
    )
    first, second = found.liked
    assert (first.name, first.colour, second.name) == ("Durand Chablis 2021", "white", "Maison Vole Volnay")
    assert first.said == "You said of Durand Chablis 2021 on 14 August 2026: “the best I had”."
    assert found.has_likes and len(found.remarks) == 2 and "2 November" in found.remarks[0]


def test_the_last_word_on_a_wine_a_place_and_a_taste_counts(before):
    volnay, chablis = {"subject": "Maison Vole Volnay"}, ontology.resolve("Chablis")
    place = {"aspect_kind": "place", "term": chablis}
    found = before(
        taste_aspect("lovely", **volnay),
        taste_aspect("flat this time", feeling="disliked", said_on=LATER, **volnay),
        taste_aspect("no Chablis for me", feeling="disliked", **place),
        taste_aspect("I love Chablis now", said_on=LATER, **place),
        taste_aspect("too oaky", **OAKY),
        taste_aspect("give me oak", aspect_kind="word", term="oaky", said_on=LATER),
    )
    assert not found.liked and [w.words for w in found.let_down] == ["flat this time"]
    assert (found.names, found.names_less) == (["Chablis"], [])
    assert (found.wishes, found.wishes_less) == (["oaky"], [])


def test_too_much_and_not_enough_ask_for_the_opposite(before):
    not_enough = {"aspect_kind": "word", "term": "crisp", "feeling": "disliked", "amount": "a_little"}
    found = before(taste_aspect("too oaky", **OAKY), taste_aspect("not crisp enough", **not_enough))
    assert (found.wishes, found.wishes_less) == (["crisp"], ["oaky"])


def test_a_maker_is_no_wine(before):
    maker = {"about_kind": "winery", "subject": "Maison Vole"}
    assert [m.name for m in before(taste_aspect("always good", **maker)).makers] == ["Maison Vole"]
    found = before(taste_aspect("never again", feeling="disliked", **maker))
    assert [m.words for m in found.makers_less] == ["never again"] and not found.let_down


@pytest.mark.parametrize(
    "more",
    [
        {"is_own": False},
        {"kind": "request"},
        {"meant_for": "someone_else"},
        {"meant_for": "dish"},
        {"than": "the other one"},
        {"corrected_by": "a later remark"},
        {"feeling": "mixed"},
        {"is_faulty": True},
    ],
)
def test_what_does_not_speak_of_their_taste_is_left_out(before, more):
    assert not before(taste_aspect("very good", subject="Maison Vole Volnay", **more)).has_likes


def test_nothing_said_is_nothing_known(before):
    found = before()
    assert not found.has_likes and not (found.remarks or found.rules or found.let_down)
