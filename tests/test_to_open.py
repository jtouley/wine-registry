"""Which bottle at home to open, over invented wines and invented remarks."""

from __future__ import annotations

import pytest
from conftest import taste_aspect

from wine_registry import ontology
from wine_registry.recs import AXES, GOOD, POOR, VERY_GOOD
from wine_registry.recs.said_before import said_before
from wine_registry.recs.to_open import WHAT_IS_THERE, to_open
from wine_registry.recs.wishes import Limits

pytestmark = pytest.mark.usefixtures("lake")

# name: maker, colour, place, grape, axes, drink_status
AT_HOME = {
    "Vole Chablis": ("Maison Vole", "white", "Chablis", "chardonnay", (5, 4, 2, 0, 0, 2, 1), "PEAK"),
    "Quill Meursault": ("Domaine Quill", "white", "Meursault", "chardonnay", (3, 3, 4, 0, 4, 3, 1), "PEAK"),
    "Merle Morgon": ("Domaine Merle", "red", "Morgon", "gamay", (4, 3, 2.5, 1.5, 0, 3, 2), "PEAK"),
    "Merle Fleurie": ("Domaine Merle", "red", "Fleurie", "gamay", (4, 3, 2.3, 1.5, 0, 3, 2), "PEAK"),
    "Osprey Barolo": ("Cascina Osprey", "red", "Barolo", "nebbiolo", (4, 3, 4.5, 5, 2, 2.5, 2), "PEAK"),
    "Heron Gigondas": ("Mas Heron", "red", "Gigondas", "grenache", (2.5, 2, 4.7, 2.5, 2, 4, 4), "PEAK"),
}


@pytest.fixture
def ask_home(tables):
    """`ask_home(said=[...], **{"Vole Chablis": {...}})`: a question to a cellar with one bottle of each wine, but for the columns
    given, and with these remarks on record."""

    def ask(*dishes, said=(), only=(), no_year=(), sweet=(), opened=None, change=None, **question):
        here, known, queue, undated = [], [], [], []
        for place, (name, wine) in enumerate(AT_HOME.items()):
            if only and name not in only:
                continue
            maker, colour, appellation, grape, axes, status = wine
            own = {"bottle_id": f"b-{name}", "wine_id": name}
            taste = dict(zip(AXES, axes, strict=True)) | {"colour": colour, "grapes": [grape]}
            about = own | taste | {"display_name": name, "producer": maker, "appellation": appellation}
            about |= {"status": "in_cellar", "storage_unit": "basement_fridge_1", "rack_slot": f"A{place}"}
            here.append(
                about | {"drink_status": status, "as_of": "2026-12-25"} | (change or {}).get(name, {})
            )
            where = {
                "appellation_id": ontology.resolve(appellation),
                "sweetness": "sweet" if name in sweet else "dry",
            }
            known.append({"wine_id": name, "display_name": name, "producer": maker} | taste | where)
            serving = {"serve_temp_min_c": 12, "serve_temp_max_c": 14, "decant_minutes": 0}
            queue.append(own | serving | {"queue_position": place})
            if name in no_year:
                undated.append({"kind": "unknown_vintage", "wine_id": name, "bottle_id": f"b-{name}"})
        con = tables(
            mart_cellar_current=here,
            dim_wines=known,
            mart_drink_now=queue,
            mart_review_queue=undated,
            fct_cellar_inventory=[
                {"bottle_id": f"b-{name}", "event_type": "opened", "occurred_at": day}
                for name, day in (opened or {}).items()
            ],
            fct_taste_aspects=[*said],
            dim_appellations=[
                {"appellation_id": ontology.resolve(place), "name": place, "level": "appellation"}
                | {"aliases": [], "colours": [colour], "grapes": [grape]}
                for _, colour, place, grape, *_ in AT_HOME.values()
            ],
        )
        return to_open(con, dishes=dishes, before=said_before(con), **question)

    return ask


def wines(answer, part="open"):
    return [bottle["wine"] for bottle in answer.get(part, [])]


# --- the answer -----------------------------------------------------------------------------------------------------


def test_three_at_most_each_with_a_reason_its_place_and_how_to_serve_it_and_no_score(ask_home):
    answer = ask_home("roast duck")
    assert len(answer["open"]) == 3
    for bottle in answer["open"]:
        assert bottle["how_well"] in (VERY_GOOD, GOOD) and 1 <= len(bottle["why"]) <= 2
        assert bottle["kept_in"] == "basement_fridge_1" and bottle["rack_slot"] and bottle["serve"]
    assert not {"points", "_points", "likeness", "score"} & {k for b in answer["open"] for k in b}
    assert all(part not in (None, [], "") for part in answer.values()), "nothing empty to wonder about"


def test_oysters_get_the_crisp_white_and_steak_the_tannic_red(ask_home):
    assert wines(ask_home("raw oysters"))[0] == "Vole Chablis"
    assert wines(ask_home("grilled ribeye steak"))[0] == "Osprey Barolo"


def test_what_suits_nothing_is_said_first_and_what_comes_nearest_is_no_match(ask_home):
    answer = ask_home("chocolate cake")
    assert answer["nothing_suits"].startswith("Nothing here really suits this.") and "open" not in answer
    assert [b["how_well"] for b in answer["comes_nearest"]] == [POOR]


def test_guests_with_different_plates_get_one_wine_each_when_none_does_for_both(ask_home):
    answer = ask_home("raw oysters", "grilled ribeye steak", only=("Vole Chablis", "Osprey Barolo"))
    assert "goes well with all of it" in answer["nothing_suits"] and "open" not in answer
    assert [(b["for"], b["wine"]) for b in answer["one_for_each"]] == [
        ("raw oysters", "Vole Chablis"),
        ("grilled ribeye steak", "Osprey Barolo"),
    ]
    assert "one_for_each" not in ask_home("roast duck", "grilled lamb chops")


@pytest.mark.parametrize("nothing", [{}, {"feel_like": " "}, {"asked_about": "Barolo"}])
def test_without_a_dish_or_a_wish_there_is_one_question(ask_home, nothing):
    assert ask_home(**nothing) == {"question": WHAT_IS_THERE}


def test_a_dish_that_nobody_knows_is_asked_about_and_gets_no_wine(ask_home):
    answer = ask_home("grilled blorp")
    assert set(answer) == {"question"} and "blorp" in answer["question"]


def test_words_that_are_no_taste_are_named(ask_home):
    assert set(ask_home(feel_like="blorp")) == {"question", "remarks"}
    answer = ask_home(feel_like="crisp and blorpy")
    assert wines(answer)[0] == "Vole Chablis" and answer["remarks"] == ['Not understood: "blorpy".']


# --- how the wine is to be ------------------------------------------------------------------------------------------


def test_a_taste_without_a_dish_finds_the_wines_that_have_it(ask_home):
    assert wines(ask_home(feel_like="crisp"))[0] == "Vole Chablis"
    big = ask_home(feel_like="a full-bodied red, not too tannic")
    assert wines(big)[0] == "Heron Gigondas" and "full bodied" in big["open"][0]["why"][0]


def test_a_wish_and_a_dish_both_count(ask_home):
    assert wines(ask_home("roast chicken", feel_like="oaky, full-bodied"))[0] == "Quill Meursault"


def test_what_should_wait_is_not_the_first_for_a_taste(ask_home):
    waits = {"Osprey Barolo": {"drink_status": "HOLD", "drink_from": 2034}}
    reds = ask_home(feel_like="full-bodied", only=("Osprey Barolo", "Heron Gigondas"), change=waits)
    assert wines(reds) == ["Heron Gigondas", "Osprey Barolo"]
    assert reds["open"][1]["but"] == ["Better kept: it is not ready before 2034."]


def test_limits_are_kept_to_and_repeated(ask_home):
    answer = ask_home("roast chicken", asked=Limits(not_colours=("red",), leave_out=("Meursault",)))
    assert wines(answer) == ["Vole Chablis"]
    assert answer["kept_to"] == ['Left out: "Meursault".', "No red wine."]
    assert (
        ask_home("steak", asked=Limits(sparkling=True))["nothing_suits"]
        == "No bottle here is what they asked for."
    )


def test_not_the_expensive_ones(ask_home):
    paid = {name: {"purchase_price_usd": 20 + i} for i, name in enumerate(AT_HOME)}
    paid["Osprey Barolo"] = {"purchase_price_usd": 90}
    assert wines(ask_home("grilled ribeye steak", change=paid))[0] == "Osprey Barolo"
    answer = ask_home("grilled ribeye steak", change=paid, not_the_dearest=True)
    assert "Osprey Barolo" not in str(answer["open"]) and "over $34 here" in answer["kept_to"][0]
    unpaid = ask_home("grilled ribeye steak", not_the_dearest=True)
    assert "Nobody noted what the bottles cost" in unpaid["remarks"][0]


# --- one they name, one that is open, one that may be over ----------------------------------------------------------


def test_the_one_they_name_is_judged_and_two_others_stand_beside_it(ask_home):
    answer = ask_home("raw oysters", asked_about="the Barolo")
    [named] = answer["about_the_one_they_named"]
    assert named["wine"] == "Osprey Barolo" and named["how_well"] == POOR
    assert any("metallic" in said for said in named["but"])
    assert wines(answer)[0] == "Vole Chablis" and len(answer["open"]) <= 2


def test_one_that_is_not_here_or_not_what_they_asked_for_is_said_to_be(ask_home):
    assert ask_home("steak", asked_about="Rioja")["about_the_one_they_named"] == [
        {"wine": "Rioja", "but": ["There is none in the cellar."]}
    ]
    kept = ask_home("steak", asked_about="Barolo", asked=Limits(colour="white"))["about_the_one_they_named"]
    assert kept == [{"wine": "Osprey Barolo", "but": ["It is not what they asked for. Only white wines."]}]


def test_a_bottle_that_is_open_comes_first_only_where_it_suits(ask_home):
    yesterday = {
        "change": {"Merle Morgon": {"status": "opened"}},
        "opened": {"Merle Morgon": "2026-12-24 20:00:00"},
    }
    answer = ask_home("roast duck", **yesterday)
    assert wines(answer, "already_open") == ["Merle Morgon"] and "Merle Morgon" not in wines(answer)
    assert answer["already_open"][0]["but"] == ["Opened a day ago: taste it first."]
    assert "already_open" not in ask_home("raw oysters", **yesterday)
    long_ago = yesterday | {"opened": {"Merle Morgon": "2026-11-20 20:00:00"}}
    assert wines(ask_home("roast duck", **long_ago), "may_be_over") == ["Merle Morgon"]


def test_one_past_its_window_stands_apart(ask_home):
    past = {"Vole Chablis": {"drink_status": "PAST_PEAK"}}
    answer = ask_home("raw oysters", change=past)
    assert wines(answer, "may_be_over") == ["Vole Chablis"] and "Vole Chablis" not in wines(answer)


def test_of_two_alike_the_one_without_a_year_comes_second(ask_home):
    alike = dict(only=("Merle Morgon", "Merle Fleurie"))
    assert wines(ask_home("roast chicken", **alike))[0] == "Merle Morgon"
    answer = ask_home(
        "roast chicken", no_year=("Merle Morgon",), change={"Merle Morgon": {"drink_status": None}}, **alike
    )
    assert wines(answer) == ["Merle Fleurie", "Merle Morgon"]
    assert answer["open"][1]["but"] == [
        "Its vintage is missing, so whether it is ready to drink is not counted."
    ]
    assert "Merle Morgon" in answer["year_to_look_for"][0]


# --- what they said before ------------------------------------------------------------------------------------------


def test_what_they_liked_is_quoted_and_goes_first_of_two_alike(ask_home):
    alike = dict(only=("Merle Morgon", "Merle Fleurie"))
    praise = taste_aspect("bright and juicy", wine_ids=["Merle Fleurie"])
    answer = ask_home("roast chicken", said=[praise], **alike)
    assert wines(answer)[0] == "Merle Fleurie" and "“bright and juicy”" in answer["open"][0]["they_said"]


def test_one_that_let_them_down_is_left_out_with_their_words_and_a_faulty_one_is_not(ask_home):
    remark = {"wine_ids": ["Vole Chablis"], "feeling": "disliked"}
    answer = ask_home("raw oysters", said=[taste_aspect("thin and sour", **remark)])
    assert "Vole Chablis" not in wines(answer)
    assert answer["left_out_by_their_words"][0].startswith('"Vole Chablis": ')
    assert "“thin and sour”" in answer["left_out_by_their_words"][0]
    corked = taste_aspect("smelt of wet cardboard", is_faulty=True, **remark)
    assert wines(ask_home("raw oysters", said=[corked]))[0] == "Vole Chablis"


def test_another_wine_by_a_maker_that_let_them_down_comes_with_the_doubt(ask_home):
    let_down = taste_aspect("no life in it", wine_ids=["Merle Morgon"], feeling="disliked")
    answer = ask_home("roast chicken", said=[let_down], only=("Merle Morgon", "Merle Fleurie"))
    [other] = answer["open"]
    assert other["wine"] == "Merle Fleurie" and other["but"][0].startswith("By Domaine Merle, too.")


def test_too_much_oak_in_a_dry_wine_says_nothing_of_a_sweet_one(ask_home):
    oaky = taste_aspect("way too oaky", aspect_kind="word", term="oaky", feeling="disliked", amount="a_lot")
    [bottle] = ask_home("blue cheese", said=[oaky], only=("Quill Meursault",), sweet=("Quill Meursault",))[
        "open"
    ]
    assert "but" not in bottle and bottle["typically"][0] == "sweet"


def test_a_colour_that_is_not_for_them_is_left_out_unless_they_ask_for_it(ask_home):
    no_reds = taste_aspect("reds are not for me", aspect_kind="style", term="red", feeling="disliked")
    answer = ask_home("grilled ribeye steak", said=[no_reds])
    assert not {"Osprey Barolo", "Merle Morgon"} & set(wines(answer))
    assert "red wine is not for you" in answer["left_out_by_their_words"][0]
    asked = ask_home("grilled ribeye steak", said=[no_reds], asked=Limits(colour="red"))
    assert wines(asked)[0] == "Osprey Barolo"


def test_too_much_oak_before_is_a_doubt_and_not_when_they_ask_for_oak(ask_home):
    oaky = taste_aspect("way too oaky", aspect_kind="word", term="oaky", feeling="disliked", amount="a_lot")
    [doubted] = ask_home("mushroom risotto", said=[oaky], only=("Quill Meursault",))["open"]
    assert doubted["but"] == ["Likely oaky, which you said before you liked less."]
    [wanted] = ask_home("mushroom risotto", said=[oaky], only=("Quill Meursault",), feel_like="oaky")["open"]
    assert "but" not in wanted
