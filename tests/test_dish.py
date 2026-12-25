"""What a described dish is taken for: its ingredients, what is left out of it, and what is said about the wine beside it."""

from __future__ import annotations

import pytest

from wine_registry import settings
from wine_registry.recs import AXES, dish

pytestmark = pytest.mark.usefixtures("lake")  # an empty one: the settings are the repository's


def one(text):
    """The only dish that the words name."""
    [found] = dish.read(text).dishes
    return found


# --- the vocabulary -------------------------------------------------------------------------------------------------


def test_every_lexicon_entry_and_rule_uses_the_declared_vocabulary():
    rules = settings.ontology("food_pairing_rules")
    traits = set(rules["attributes"])
    categories = {
        k: rules[f"{k}s" if k != "sauce_base" else "sauce_bases"]
        for k in ("protein", "cooking_method", "sauce_base")
    }
    entries = [(n, e) for group in rules["lexicon"].values() for n, e in group.items()]
    assert len(entries) >= 250
    for name, entry in entries:
        extra = set(entry) - traits - set(categories) - {"also", "noun", "at_most", "without", "savoury"}
        assert extra <= {"usual", "main", "minor", "alone", "side"}, f"{name}: {extra}"
        for limits in (entry, *(entry.get(k, {}) for k in ("at_most", "without", "savoury"))):
            assert all(0 <= limits[t] <= 5 for t in traits & set(limits)), name
        assert all(entry[c] in allowed for c, allowed in categories.items() if c in entry), name
    for rule in rules["rules"]:
        for trait, wanted in (*rule["when"].items(), *rule.get("unless", {}).items()):
            assert trait in traits or set(wanted) <= set(categories[trait]), rule["id"]
        assert rule["wine"] in {*AXES, "sweetness", "abv", "colour", "is_sparkling"} and rule["weight"] > 0


# --- the ingredients ------------------------------------------------------------------------------------------------


def test_a_dish_takes_the_strongest_contribution_not_the_sum():
    found = one("spicy gochujang turkey bowls")
    assert (found.categories["protein"], found.categories["sauce_base"]) == ("poultry", "chilli")
    assert found.attributes["spice_heat"] == 3.5
    assert max(v for v in found.attributes.values() if v is not None) <= 5


def test_the_longest_phrase_wins():
    assert dish.read("butter chicken").understood == ("butter chicken",)
    assert one("butter chicken").categories["sauce_base"] == "cream"


@pytest.mark.parametrize("text", ["crème fraîche", "Creme Fraiche", "CRÈME-FRAÎCHE"])
def test_accents_case_and_hyphens_do_not_matter(text):
    assert one(text).categories["sauce_base"] == "cream"


def test_plurals_are_understood():
    found = dish.read("chillies, anchovies, scallops and potatoes").understood
    assert found == ("chillies", "anchovies", "scallops", "potatoes")


def test_the_heaviest_ingredient_is_the_protein():
    assert one("steak with anchovy butter").categories["protein"] == "red_meat"


@pytest.mark.parametrize(
    ("text", "protein"),
    [("steak and kidney pie", "red_meat"), ("chicken pot pie", "poultry"), ("a fish pie", "fish")],
)
def test_a_savoury_pie_is_no_dessert(text, protein):
    found = one(text)
    assert found.categories["protein"] == protein and (found.attributes["sweetness"] or 0) < 2
    assert (one("apple pie").attributes["sweetness"] or 0) >= 3


@pytest.mark.parametrize("text", ["tuna steak", "a steak of tuna", "grilled tuna steaks"])
def test_a_steak_of_fish_is_fish(text):
    assert one(text).categories["protein"] == "fish"


def test_what_is_made_with_another_meat_is_of_that_meat():
    assert one("burgers made with turkey").categories["protein"] == "poultry"


# --- what is left out -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "left_out"),
    [
        ("scallops, no cream", ("cream",)),
        ("scallops without cream or butter", ("cream", "butter")),
        ("scallops without any cream and butter", ("cream", "butter")),
        ("cream-free scallops", ("cream",)),
        ("scallops with no heavy cream", ("cream",)),
        ("scallops, hold the cream", ("cream",)),
    ],
)
def test_what_is_left_out_does_not_count(text, left_out):
    assert dish.read(text).left_out == left_out
    found = one(text)
    assert found.categories["sauce_base"] is None and found.attributes["fat"] < 2


@pytest.mark.parametrize(
    ("text", "understood"),
    [
        ("not sure what goes with steak", ("steak",)),
        ("I have no idea, maybe steak", ("steak",)),
        ("nothing fancy, just roast chicken", ("roast chicken",)),
        ("we can't decide between friends: salmon", ("salmon",)),
    ],
)
def test_a_negation_reaches_no_further_than_its_own_phrase(text, understood):
    found = dish.read(text)
    assert (found.understood, found.left_out) == (understood, ())


def test_a_negation_ends_with_its_phrase():
    text = "scallops with no cream but lots of butter"
    assert dish.read(text).left_out == ("cream",) and one(text).categories["sauce_base"] == "butter"


def test_no_chilli_is_not_hot_and_not_spicy_caps_the_heat():
    assert one("turkey bowls without chili").attributes["spice_heat"] == 0
    assert one("pad thai, no chilli").attributes["spice_heat"] <= 1
    assert one("curry, not too spicy").attributes["spice_heat"] <= 1


# --- more than one dish ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("salmon and steak", ["salmon", "steak"]),
        ("steak but my wife is having fish", ["steak", "fish"]),
        ("fish and prawns in butter", None),  # they want the same wine
        ("steak with anchovy butter", None),
    ],
)
def test_two_main_ingredients_that_want_different_wines_are_two_dishes(text, names):
    found = dish.read(text).dishes
    assert ([d.name for d in found] if len(found) > 1 else None) == names


# --- words that are not known ---------------------------------------------------------------------------------------


def test_unknown_words_are_named():
    found = dish.read("grilled blorp with lemon\x1b[31m")
    assert ("blorp",) in found.unknown
    assert "\x1b" not in str(found)


def test_a_country_is_no_slip_of_the_pen_and_can_be_refused():
    found = dish.read("salmon, but nothing from France")
    assert found.understood == ("salmon",) and found.unknown == (("france",),)
    assert found.refused == {0} and not found.respelled


def test_a_slip_of_the_pen_is_read_and_said():
    found = dish.read("roast chiken with spagetti")
    assert found.respelled == {"chiken": "chicken", "spagetti": "spaghetti"} and not found.unknown


@pytest.mark.parametrize(
    ("text", "respelled"),
    [
        ("steamed muscles with garlic bread", {"muscles": "mussels"}),
        ("grilled shirmp", {"shirmp": "shrimp"}),
        ("dukc brest with plums", {"dukc": "duck", "brest": "breast"}),
        ("a stake with fries", {"stake": "steak"}),
        ("cepes on toast", {}),
        ("a pasty", {}),
        ("crawfish etouffee", {}),
        ("anchoa on toast with chitlins", {}),
        ("salmonn and leaks", {"salmonn": "salmon", "leaks": "leeks"}),
    ],
)
def test_the_main_ingredient_is_known_by_a_close_spelling(text, respelled):
    found = dish.read(text)
    assert found.respelled == respelled and found.has_a_main and not found.unknown


@pytest.mark.parametrize(
    "word",
    ["sole", "bass", "hare", "beach", "drill", "choir", "clamp", "noir", "sweetness", "unsalted", "sloe"],
)
def test_a_real_word_near_another_is_taken_at_its_word(word):
    found = dish.read(f"{word} with garlic")
    assert not found.respelled


@pytest.mark.parametrize(
    ("text", "has_a_main"),
    [
        ("grilled zlorp with garlic", False),
        ("zlorp with blue cheese and plums", False),
        ("zlorp and mashed potatoes", False),
        ("cheese with zlorp", True),
        ("lasagna with zlorp", True),
        ("zlorp with salmon", True),
        ("garlic and cream", True),  # every word is known, so that is all there is
        ("stuffed peppers from Emma", True),
        ("Dave's barbecue", True),
        ("barbecue at Dave's", True),
        ("Emmas cheese plate", True),
        ("grilled asparagus for Bob", True),
        ("wine for zlorp and rice", False),
        ("roasted broccoli, Emma style", True),
        ("zlorp cheese", True),
        ("asparagus with zlorp", False),
        ("zlorp chops", False),
        ("lam chops with mint", False),
        ("glorious chops", True),
        ("zlorp lasagna", True),
    ],
)
def test_what_goes_with_a_dish_does_not_stand_in_for_an_unknown_main_ingredient(text, has_a_main):
    assert dish.read(text).has_a_main is has_a_main


def test_a_slip_in_a_word_that_is_no_food_is_not_worth_a_remark():
    found = dish.read("steak tonihgt")
    assert not found.respelled and not found.unknown


def test_a_word_that_is_like_none_is_not_swallowed():
    assert dish.read("the oldest with steak").unknown == (("oldest",),)


@pytest.mark.parametrize(
    ("text", "gains"),
    [
        ("blue cheese", True),
        ("stilton and walnuts", True),
        ("steak with blue cheese sauce", False),
        ("penne with gorgonzola", False),
        ("roquefort salad", False),
    ],
)
def test_a_blue_cheese_wants_a_sweet_wine_only_by_itself(text, gains):
    [one] = dish.read(text).dishes
    assert bool(one.attributes["sweet_wine"]) is gains


def test_every_negation_of_a_wine_is_one_of_a_dish():
    """Else "a steak, not a Cabernet" is understood and "a steak that isn't a Cabernet" is kept to Cabernet."""
    of_wine, of_food = settings.ontology("wine_wishes"), settings.ontology("food_pairing_rules")
    refusals = of_wine["refusals"]
    assert {*refusals["contractions"]} <= {*of_food["negations"]["before"]}


@pytest.mark.parametrize(
    ("text", "unknown"),
    [
        ("takeout pad thai with shrimp", ()),
        ("scallops in the half shell with butter", ()),
        ("tacos in a crunchy corn shell on the deck with friends", ()),
        ("a box of store-bought roast chicken for date night", ()),
        ("pizza at 900 degrees after 12 hours", ()),
        ("picnic with brie and blorp", (("blorp",),)),
    ],
)
def test_words_that_name_no_food_are_passed_over(text, unknown):
    assert dish.read(text).unknown == unknown


# --- what is said of the wine beside it -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "limits"),
    [
        ("a red for roast chicken", {"colour": "red"}),
        ("what red works with pizza", {"colour": "red"}),
        ("roast chicken, no red please", {"not_colours": ("red",)}),
        ("something sparkling with oysters", {"sparkling": True}),
        ("no bubbles, with oysters", {"sparkling": False}),
        ("a dry white for turkey", {"colour": "white", "sweetness": "dry"}),
    ],
)
def test_what_the_words_ask_of_the_wine_is_a_limit(text, limits):
    found = dish.read(text).wishes.limits
    assert {k: getattr(found, k) for k in limits} == limits


@pytest.mark.parametrize(
    "text",
    [
        "mussels, white wine, garlic",
        "beef braised in red wine",
        "mussels in vin blanc",
        "white fish",
        "chicken in white wine sauce",
        "a dry rub on pork",
    ],
)
def test_wine_that_is_cooked_with_and_a_colour_of_food_are_no_wish(text):
    assert not dish.read(text).wishes


@pytest.mark.parametrize(
    ("text", "axis", "end"),
    [
        ("steak, nothing too heavy", "body", "low"),
        ("roast chicken, not oaky", "oak_level", "low"),
        ("a bold red for lamb", "body", "high"),
        ("something crisp with oysters", "acidity", "high"),
    ],
)
def test_how_the_wine_should_taste_is_heard(text, axis, end):
    assert (axis, end) in {(t.axis, t.end) for t in dish.read(text).wishes.tastes}
