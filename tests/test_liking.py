"""What someone says they like, and how near a wine comes to it, over a few invented places."""

from __future__ import annotations

import pytest

from wine_registry import ontology
from wine_registry.recs import AXES, liking
from wine_registry.recs.liking import Places, Wine

pytestmark = pytest.mark.usefixtures("lake")  # an empty one: the settings are the repository's

THREE = ["white", "red", "rose"]
# name: level, the place it lies in, colours, grapes
PLACES = {
    "France": ("country", None, [], []),
    "Italy": ("country", None, [], []),
    "Burgundy": ("region", "France", [], []),
    "Chablis": ("appellation", "Burgundy", ["white"], ["chardonnay"]),
    "Saint-Romain": ("appellation", "Burgundy", ["white", "red"], ["chardonnay", "pinot_noir"]),
    "Volnay": ("appellation", "Burgundy", ["red"], ["pinot_noir"]),
    "Sancerre": ("appellation", "France", THREE, ["sauvignon_blanc", "pinot_noir"]),
    "Barolo": ("appellation", "Italy", ["red"], ["nebbiolo"]),
    "Chianti": ("appellation", "Italy", ["red"], ["sangiovese", "canaiolo"]),
    "Chianti Classico": ("appellation", "Italy", ["red"], ["sangiovese"]),
    "Montefalco": ("appellation", "Italy", ["red"], ["sangiovese"]),
    "Montefalco Sagrantino": ("appellation", "Italy", ["red"], ["sagrantino"]),
}


def place_id(name):
    return ontology.resolve(name) or name.lower()


@pytest.fixture
def places(tables):
    nodes = [
        {"appellation_id": place_id(n), "name": n, "level": level, "parent_id": above and place_id(above)}
        | {"aliases": [], "colours": colours, "grapes": grapes}
        for n, (level, above, colours, grapes) in PLACES.items()
    ]
    return Places(tables(dim_appellations=nodes))


@pytest.fixture
def fit(places):
    """How near a typical wine of a place comes to the words."""

    def judge(likes, place, colour, liked_less=None, **more):
        style = ontology.style(place_id(place), PLACES[place][3][:1] if colour == "white" else [], colour)
        known = {"producer": "Maison Vole", "vintage": 2022, "grapes": PLACES[place][3][:1]}
        wine = Wine(
            **(
                known
                | {"places": places.above(place_id(place)), "colour": colour, "is_sparkling": False}
                | more
            ),
            axes={a: style[a] for a in AXES},
        )
        said, _ = liking.read(places, likes, liked_less)
        return said.fit(wine)

    return judge


def test_a_wine_from_a_place_they_named_comes_first_then_one_like_it(fit):
    order = [("Chablis", "white"), ("Saint-Romain", "white"), ("Barolo", "red")]
    points = [fit("I love Chablis", place, colour).points for place, colour in order]
    assert points == sorted(points, reverse=True) and len(set(points)) == 3
    assert fit("I love Chablis", "Chablis", "white").reasons == ["From Chablis, which you named."]
    assert "Not much like a Chablis" in fit("I love Chablis", "Barolo", "red").cautions[0]


def test_a_region_holds_all_that_lies_in_it(fit):
    assert fit("burgundy", "Volnay", "red").reasons == ["From Burgundy, which you named."]


def test_a_grape_and_a_maker_are_named_too(fit):
    assert fit("nebbiolo", "Barolo", "red").reasons == ["A Nebbiolo, which you named."]
    by_the_maker = fit("the wines of Maison Vole", "Barolo", "red")
    assert by_the_maker.reasons == ["By Maison Vole, whom you named."]


def test_a_whole_country_has_no_taste_of_its_own(fit):
    assert fit("italian reds", "Volnay", "red").cautions == ["Not from Italy."]
    assert fit("italian reds", "Barolo", "red").reasons == ["From Italy, which you named."]


def test_places_that_share_a_colour_mean_that_one(places):
    """Volnay has the colour of a Saint-Romain, but not of the one that is named beside a Chablis."""
    said, remarks = liking.read(places, "Chablis and Saint-Romain")
    assert {s["colour"] for n in said.likes.named for s in n.styles} == {"white"} and remarks == []


@pytest.mark.parametrize(
    ("likes", "colour", "asks"),
    [
        ("Sancerre", None, True),
        ("red Sancerre", None, False),
        ("Sancerre rouge", None, False),
        ("Sancerre", "white", False),
        ("Volnay", None, False),
    ],
)
def test_a_place_of_several_colours_gets_the_question_which(places, likes, colour, asks):
    _, remarks = liking.read(places, likes, colour=colour)
    assert any("which do you mean?" in r for r in remarks) is asks


@pytest.mark.parametrize(
    ("likes", "liked_less", "said"),
    [
        ("Chablis", "too oaky", {"not oaky"}),
        ("not oaky, crisp", None, {"not oaky", "crisp"}),
        ("crisp", "crisp", {"crisp"}),  # what they like goes before what they liked less
    ],
)
def test_too_much_of_something_asks_for_less_of_it(places, likes, liked_less, said):
    assert {t.said for t in liking.read(places, likes, liked_less)[0].tastes} == said


def test_what_they_liked_less_is_named_and_only_of_the_year_they_said(fit):
    plain = fit("Chablis", "Chablis", "white")
    less = fit("Chablis", "Chablis", "white", liked_less="Maison Vole 2022")
    assert less.points < plain.points and less.cautions[0] == "You liked 2022 Maison Vole less."
    assert fit("Chablis", "Chablis", "white", liked_less="Maison Vole 2019") == plain


def test_bubbles_set_a_wine_apart(fit):
    still, sparkling = (fit("Chablis", "Saint-Romain", "white", is_sparkling=s).points for s in (False, True))
    assert sparkling < still


@pytest.mark.parametrize("words", ["", "surprise me", "something for tonight", "a white"])
def test_words_that_tell_no_taste_give_nothing_to_go_by(places, words):
    assert not liking.read(places, words)[0].likes.named and not liking.read(places, words)[0].tastes


def test_a_price_and_a_colour_are_limits(places):
    said, _ = liking.read(places, "crisp whites under $40")
    assert (said.limits.colour, said.limits.max_price_usd) == ("white", 40)


@pytest.mark.parametrize(
    ("likes", "named", "left_out"),
    [
        ("Chablis, not Sancerre", ["Chablis"], ("Sancerre",)),
        ("no Chardonnay or Riesling, crisp", [], ("Chardonnay", "Riesling")),
        ("a white, nothing from Burgundy", [], ("Burgundy",)),
        ("not from France, light", [], ("France",)),
        ("crisp, not Italian", [], ("Italy",)),
        ("I can't get enough of Chablis", ["Chablis"], ()),
        ("no oaky Chardonnay", [], ()),  # as "no big reds" asks neither for a red nor for none
        ("I wouldn't want a Chablis", [], ("Chablis",)),
        ("Chardonnay isn't my thing, Chablis is", ["Chablis"], ("Chardonnay",)),
        ("neither Chablis nor Sancerre", [], ("Chablis", "Sancerre")),
    ],
)
def test_a_name_behind_a_not_is_left_out_and_not_liked(places, likes, named, left_out):
    said, _ = liking.read(places, likes)
    assert ([n.name for n in said.likes.named], said.limits.leave_out) == (named, left_out)


def test_a_not_in_what_they_liked_less_is_no_praise(places):
    said, _ = liking.read(places, "Chablis", "not keen on Sancerre")
    assert [n.name for n in said.less.named] == ["Sancerre"] and said.limits.leave_out == ()


def test_a_place_that_is_refused_asks_for_no_colour(places):
    assert liking.read(places, "no Sancerre rouge")[0].limits.colour is None


@pytest.mark.parametrize("words", ["a Burgundy Pinot Noir", "Pinot Noir from Burgundy"])
def test_a_grape_of_a_place_is_one_kind_of_wine(places, fit, words):
    said, _ = liking.read(places, words)
    assert [(n.name, n.place, n.grape) for n in said.likes.named] == [
        ("Burgundy Pinot Noir", place_id("Burgundy"), "pinot_noir")
    ]
    volnay = fit(words, "Volnay", "red", grapes=["pinot_noir"])
    assert volnay.reasons == ["A Burgundy Pinot Noir, which you named."]
    for other in (fit(words, "Chablis", "white"), fit(words, "Sancerre", "red", grapes=["pinot_noir"])):
        assert "which you named" not in " ".join(other.reasons) and other.points < volnay.points


def test_a_place_of_nearly_the_same_name_and_grape_is_as_good(places, fit):
    classico = fit("a good Chianti", "Chianti Classico", "red")
    assert (
        classico.reasons == ["Much like the Chianti that you named."] and classico.said == "a very good match"
    )
    assert fit("a good Chianti", "Chianti", "red").points > classico.points
    assert "Much like" not in " ".join(fit("Chianti Classico", "Chianti", "red").reasons)
    assert places.akin(place_id("Montefalco")) == frozenset()  # the Sagrantino is of another grape


def test_a_place_and_a_grape_in_a_list_are_two(places):
    said, _ = liking.read(places, "Chablis, Pinot Noir")
    assert {(n.place, n.grape) for n in said.likes.named} == {
        (place_id("Chablis"), None),
        (None, "pinot_noir"),
    }
