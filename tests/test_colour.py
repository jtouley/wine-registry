"""The colour a person asks for, told from the colours of peppers, fruit, flowers and food."""

from __future__ import annotations

import pytest

from wine_registry import contracts, settings
from wine_registry.recs.colour import stated_colours

pytestmark = pytest.mark.usefixtures("lake")


@pytest.mark.parametrize(
    ("text", "colour"),
    [
        ("light red, white pepper, strawberry, crisp acidity, low tannin", "red"),
        ("Light RED with white pepper", "red"),
        ("a crisp white with lemon and wet stone", "white"),
        ("red wine, black tea, orange peel", "red"),
        ("a red for white meat", "red"),
        ("a white wine that goes with white fish", "white"),
        ("juicy reds from Sicily", "red"),
        ("I would like something like a light red", "red"),
        ("a white Burgundy with some age", "white"),
        ("a red Pinot Noir, earthy", "red"),
        ("pale red - sour cherry", "red"),
        ("deep red colour, plum", "red"),
        ("not a white, a light red", "red"),
        ("not white but red", "red"),
        ("a dry rosé, red berries", "rose"),
        ("vino rosato, salty", "rose"),
        ("white zinfandel, sweet strawberry", "rose"),
        ("an orange wine, apricot, tea", "orange"),
        ("vin blanc, green apple", "white"),
        ("a red that's not sweet, not too heavy", "red"),
        ("a red thats light", "red"),
        ("a white I'd open with friends", "white"),
        ("a red who's soft", "red"),
        ("a red, there's no oak in it", "red"),
    ],
)
def test_a_stated_colour_is_read(text, colour):
    assert stated_colours(text) == [colour]


@pytest.mark.parametrize(
    "text",
    [
        "white pepper",
        "white pepper, strawberry, crisp acidity",
        "red cherry and rose petals",
        "red fruit, soft",
        "red-fruited, light bodied",
        "white flowers, green apple",
        "white peach, orange blossom",
        "black tea, orange peel",
        "blood orange, lemon",
        "rose, violet, tar",
        "red rose, violet",
        "dried rosé petals",
        "red and black fruit",
        "red, black and blue fruit",
        "fruit: red, black",
        "red and white pepper",
        "white, pink and yellow flowers",
        "red apple, white truffle",
        "egg whites, brioche",
        "something that goes with white fish",
        "goes with a white, flaky fish",
        "for beef in red wine sauce",
        "something for mussels in white wine",
        "a wine for white or red meat",
        "a Cabernet from Red Mountain",
        "",
    ],
)
def test_the_colour_of_something_else_is_not_the_wines(text):
    assert stated_colours(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "not a red",
        "anything but white",
        "darker than a white",
        "drinks like a red",
        "aromas of red and ripe berries",
        "a white or a rosé",
        "a red or rosé, light",
    ],
)
def test_in_doubt_nothing_is_stated(text):
    assert stated_colours(text) == []


@pytest.mark.parametrize(
    "text", ["red or white", "a light red and white blend", "I drink white but want a red"]
)
def test_two_colours_are_both_given(text):
    assert stated_colours(text) == ["red", "white"]


def test_the_colours_are_those_of_the_contract():
    rules = settings.ontology("colour_words")
    allowed = set(contracts.enum("dim_reference_wines", "colour"))
    assert set(rules["names"]) == allowed
    assert rules["words"].keys() | rules["phrases"].keys() <= allowed


def test_no_word_for_a_flavour_is_taken_for_a_region_or_a_grape():
    families = settings.ontology("tasting_taxonomy")["aroma_families"]
    for name in (n for names in families.values() for n in names):
        assert stated_colours(f"red {name}") == stated_colours(f"white {name}") == [], name
