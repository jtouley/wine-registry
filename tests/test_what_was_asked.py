"""What somebody asks of a case is met as a whole, or there is no case and one question that says what is in the way."""

from __future__ import annotations

import json
import re

import pytest
from conftest import countries, habit, kept, loved, of, reviews_of

from wine_registry.recs.mixed_case import suggest

HOME = "in_cellar"
ROSE = [
    *reviews_of("Tavel", "grenache", "rose", 22),
    *reviews_of("Bandol", "mourvedre", "rose", 30),
    *reviews_of("Sancerre", "pinot_noir", "rose", 28),
    *reviews_of("Rioja", "tempranillo", "rose", 14),
]
SPARKLING = [
    *reviews_of("Crémant de Bourgogne", "chardonnay", "white", 22, "crisp", called="Brut"),
    *reviews_of("Cava", "xarel_lo", "white", 16, "crisp", called="Brut"),
]


def colours(answer):
    """How many bottles of each look, a sparkling one by itself."""
    found: dict[str, int] = {}
    for line in answer["case"]:
        kind = {"Vole Barolo": "Barolo, red", "Vole Chablis": "Chablis, white"}.get(
            line["kind"], line["kind"]
        )
        look = re.search(r"sparkling (?:white|rosé|red)|white|rosé|red|orange", kind.partition(",")[2])
        found[look[0]] = found.get(look[0], 0) + line["bottles"]
    return found


def bottles_of(answer, *names):
    return sum(x["bottles"] for x in answer["case"] if any(n in f"{x['kind']}, {x['from']}" for n in names))


def is_asked_instead(answer, *words):
    """No case, and a question with these words."""
    return not answer["case"] and all(w in answer["question"] for w in words)


# --- numbers ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("likes", [None, "crisp whites"])
def test_several_numbers_are_met_together(person, likes):
    answer = suggest(person(), numbers=["4 French", "4 Italian", "4 Spanish"], likes=likes)
    assert answer["bottles"] == 12 and countries(answer) == {"France", "Italy", "Spain"}
    assert [bottles_of(answer, c) for c in ("France", "Italy", "Spain")] == [4, 4, 4]


@pytest.mark.parametrize(
    ("numbers", "found"),
    [
        (["8 white", "4 sparkling"], {"white": 8, "sparkling white": 4}),
        (["12 rosé"], {"rosé": 12}),
        (["3 red", "4 still white", "2 sparkling"], {"red": 3, "white": 4, "sparkling white": 2}),
        (["at least 9 red", "at most 1 sparkling"], None),
    ],
)
def test_bubbles_and_rose_come_when_a_number_asks_for_them(person, numbers, found):
    size = sum(found.values()) if found else 12
    answer = suggest(person(others=[*ROSE, *SPARKLING]), numbers=numbers, bottles=size)
    assert answer["bottles"] == size
    if found:
        assert colours(answer) == found
    else:
        assert colours(answer)["red"] >= 9 and colours(answer).get("sparkling white", 0) <= 1


def test_a_number_of_a_small_country_is_met_with_the_little_there_is_on_record(person):
    few = [
        *reviews_of("Tokaj", "furmint", "white", 25, makers=2),
        *reviews_of("Naoussa", "xinomavro", "red", 24, makers=1),
    ]
    answer = suggest(person(others=few), bottles=6, numbers=["2 Hungary", "2 Greece"])
    assert answer["bottles"] == 6 and bottles_of(answer, "Hungary") == bottles_of(answer, "Greece") == 2


@pytest.mark.parametrize(
    ("asked", "words"),
    [
        ({"numbers": ["6 red", "3 rosé"], "bottles": 6}, ["6 red", "3 rosé", "9"]),
        ({"numbers": ["8 white"], "likes": "no whites"}, ["8 white", "don't want"]),
        (
            {"numbers": ["2 red", "2 white"], "bottles": 6, "likes": "only reds and whites"},
            ["2 red", "2 white", "4"],
        ),
        ({"numbers": ["1 Burgundy"], "bottles": 6, "max_price_usd": 20}, ["1 Burgundy", "$20"]),
        ({"numbers": ["4 Pinot Noir"], "only_from": ["Germany", "Austria"]}, ["4 Pinot Noir", "Germany"]),
        ({"numbers": ["2 Croatia"], "bottles": 6}, ["Croatia"]),
        ({"budget_usd": 60}, ["$60"]),
    ],
)
def test_what_can_not_be_met_together_is_asked_and_no_case_is_made(person, asked, words):
    answer = suggest(person(others=ROSE), **asked)
    assert is_asked_instead(answer, *words), answer["question"]
    assert "As you asked" not in json.dumps(answer)


def test_a_country_whose_regions_are_not_known_has_wines_all_the_same(person):
    """Its reviews name places that nobody here knows. They stand for the country, as long as nothing narrower does."""
    reds = [
        r | {"appellation_label": "Unbekannt", "region": "Unbekannt"}
        for r in reviews_of("Tokaj", "blaufrankisch", "red", 30)
    ]
    con = person(others=[*reds, *reviews_of("Tokaj", "furmint", "white", 30)])
    answer = suggest(con, numbers=["1 Hungarian red", "2 Hungarian white"], bottles=4)
    kinds = {x["kind"]: x["bottles"] for x in answer["case"]}
    assert kinds["Hungary, red, Blaufränkisch"] == 1 and kinds["Tokaj, white, Furmint"] == 2


def test_a_number_counts_no_wine_that_its_place_does_not_make(person):
    """Reviews have a few of them all the same: names that were misread."""
    wrong = [
        *reviews_of("Barolo", "barbera", "red", 40, makers=2),
        *reviews_of("Barolo", "chardonnay", "white", 40, makers=2),
        *reviews_of("Champagne", "chasselas", "white", 50, called="Brut", makers=2),
    ]
    con = person((2, HOME, "Vole", "Barolo", 2018, 60), others=wrong)
    for number, kind in (
        ("6 Barolo", "Barolo, red, Nebbiolo"),
        ("3 Champagne", "Champagne, sparkling white"),
    ):
        answer = suggest(con, numbers=[number], bottles=6)
        name = number.split()[1]
        assert {x["kind"] for x in answer["case"] if name in x["kind"]} == {kind}
        assert bottles_of(answer, name) == int(number.split()[0])


def test_a_number_lifts_no_other_limit(person):
    con = person()
    cheap = suggest(con, numbers=["4 Italian"], max_price_usd=20, bottles=6)
    assert bottles_of(cheap, "Italy") == 4 and not of(cheap, "Barolo") and not of(cheap, "Barbera")
    no_reds = suggest(con, numbers=["6 Spanish"], likes="no reds", bottles=6)
    assert colours(no_reds) == {"white": 6} and countries(no_reds) == {"Spain"}


@pytest.mark.parametrize(
    ("said", "colour"),
    [
        ("reds, but no Merlot", "red"),
        ("whites, not Sauvignon Blanc and nothing sweet", "white"),
        ("white wine please", "white"),
        ("crisp whites", "white"),
    ],
)
def test_a_colour_alone_is_the_colour_of_the_case(person, said, colour):
    loved_both = person(
        (1, "consumed", "Vole", "Barolo", 2018, 60),
        (1, "consumed", "Vole", "Chablis", 2022, 30),
        said=[loved("w0", "Vole Barolo"), loved("w1", "Vole Chablis")],
    )
    for con in (person(), loved_both):
        answer = suggest(con, likes=said, bottles=6)
        assert answer["bottles"] == colours(answer).get(colour, 0) == 6
    more = suggest(person(others=ROSE), likes=said, bottles=6, numbers=["2 rosé"])
    assert colours(more) == {colour: 4, "rosé": 2}, "a number is asked for as well"


def test_a_colour_with_a_number_below_the_case_is_no_limit(person):
    """The words tell how the two whites should be. What the others are is left open."""
    answer = suggest(person(), likes="crisp whites", numbers=["2 white"], bottles=4)
    assert answer["bottles"] == 4 and colours(answer) == {"white": 2, "red": 2}


def test_a_wine_they_want_a_number_of_goes_beside_the_colour_of_the_others(person):
    beside = suggest(person(), likes="white wine please", numbers=["at least 2 Rioja"], bottles=6)
    assert bottles_of(beside, "Rioja") >= 2 and colours(beside)["white"] == 6 - bottles_of(beside, "Rioja")
    against = suggest(person(), likes="just whites", numbers=["at least 2 Rioja"], bottles=6)
    assert is_asked_instead(against, "2 Rioja", "white")


@pytest.mark.parametrize("likes", [None, "just reds"])
def test_a_number_of_what_they_leave_out_is_asked_about(person, likes):
    answer = suggest(person(), likes=likes, only_from=["red"], numbers=["2 white"], bottles=4)
    assert is_asked_instead(answer, "2 white", "red")


def test_a_number_with_a_word_between_it_and_its_kind(person):
    answer = suggest(person(), likes="crisp whites, and one really special red", bottles=6)
    assert colours(answer) == {"white": 5, "red": 1}
    assert any("really special" in x for x in answer["not_followed"])


def test_at_most_so_many_of_any_one_wine(person):
    for given in ({"numbers": ["at most 1 of any wine"]}, {"likes": "no more than one bottle of any wine"}):
        answer = suggest(person(), bottles=9, **given)
        assert answer["bottles"] == 9 and {x["bottles"] for x in answer["case"]} == {1}
        assert not answer["not_followed"]
    asked = suggest(person(), bottles=24, numbers=["at most 1 of each"])
    assert is_asked_instead(asked, "at most 1")


@pytest.mark.parametrize("size", [3, 6, 12])
def test_more_of_one_line_leaves_the_case_as_large_as_it_was(person, size):
    con = person()
    first = suggest(con, bottles=size, likes="crisp whites")
    line = first["case"][0]
    more = suggest(
        con, likes="crisp whites", keep=kept(first), numbers=[f"{line['bottles'] + 1} {line['kind']}"]
    )
    assert more["bottles"] == size and of(more, line["kind"])["bottles"] == line["bottles"] + 1
    whole = suggest(con, likes="crisp whites", keep=kept(first), numbers=[f"{size + 1} {line['kind']}"])
    assert is_asked_instead(whole, f"the case has {size}")


@pytest.mark.parametrize(
    ("said", "reds"),
    [("a bit less red", 5), ("2 fewer reds", 4), ("1 more red", 7), ("one bottle of red less", 5)],
)
def test_a_change_is_told_as_a_number_of_the_case_before(person, said, reds):
    con = person()
    first = suggest(con, numbers=["6 red", "6 white"])
    answer = suggest(con, keep=kept(first), numbers=[said])
    assert answer["bottles"] == 12 and colours(answer)["red"] == reds
    assert "0 instead" not in json.dumps(answer)


# --- limits -----------------------------------------------------------------------------------------------------------


def test_what_is_at_home_can_be_asked_for(person):
    con = person((3, HOME, "Merle", "Soave", 2024, 18), (3, HOME, "Vole", "Barolo", 2018, 60))
    for name in ("Soave", "Barolo"):
        answer = suggest(con, only_from=[name], bottles=6)
        assert answer["bottles"] == 6 == bottles_of(answer, name)
        assert "3 at home" in answer["case"][0]["why"]


def test_the_highest_price_holds_for_a_wine_they_loved(person):
    con = person((1, "consumed", "Vole", "Soave", 2022, 90), said=[loved("w0", "2022 Vole Soave")])
    answer = suggest(con, max_price_usd=25, bottles=6)
    assert answer["bottles"] == 6 and not of(answer, "Vole Soave") and of(answer, "Soave")
    assert any("Vole Soave: you paid $90 for it" in x for x in answer["left_out"])


def test_what_costs_an_unknown_sum_fills_no_case_with_a_highest_price(person):
    unknown = reviews_of("Tavel", "grenache", "red", None)
    answer = suggest(person(others=unknown), numbers=["2 Chablis"], max_price_usd=45, bottles=6)
    assert answer["bottles"] == 6 and all(x["usual_price_usd"] <= 45 for x in answer["case"])


def test_a_price_that_is_not_known_meets_no_limit(person):
    """Only of what they ask for by name, and then it is said. Where the others from there cost more, it is not taken either."""
    unpriced = [*reviews_of("Pouilly-Fumé", "sauvignon_blanc", "white", None)]
    assert is_asked_instead(suggest(person(others=unpriced), budget_usd=36), "$36")
    asked = {"numbers": ["1 Pouilly-Fumé"], "bottles": 3, "max_price_usd": 25}
    named = suggest(person(others=unpriced), **asked)
    line = of(named, "Pouilly-Fumé")
    assert line["usual_price_usd"] is None and "whether it is within $25" in line["price_basis"]
    dear = [*unpriced, *reviews_of("Pouilly-Fumé", "chasselas", "white", 60)]
    assert is_asked_instead(suggest(person(others=dear), **asked), "1 Pouilly-Fumé", "$25")
    had = suggest(person(others=unpriced), numbers=["2 Pouilly-Fumé"], bottles=6)
    now = suggest(person(others=unpriced), keep=kept(had), budget_usd=240)
    assert now["bottles"] == 6 and not of(now, "Pouilly-Fumé")
    assert any("Pouilly-Fumé" in x and "not known" in x for x in now["left_out"])


def test_a_refusal_and_a_price_hold_for_the_lines_they_had(person):
    con = person()
    reds = ["2 Barolo, red, Nebbiolo", "2 Bierzo, red, Mencía", "2 Chablis, white, Chardonnay"]
    answer = suggest(con, keep=reds, likes="crisp whites, no reds")
    assert (
        answer["bottles"] == 6 and colours(answer) == {"white": 6} and of(answer, "Chablis")["bottles"] == 2
    )
    assert sum("Barolo" in x or "Bierzo" in x for x in answer["left_out"]) == 2
    cheaper = suggest(con, keep=reds, max_price_usd=42)
    assert not of(cheaper, "Barolo") and any("Barolo" in x and "$42" in x for x in cheaper["left_out"])


def test_a_budget_holds_for_the_lines_they_had_and_the_prices_stay(person):
    con = person()
    dear = ["2 Barolo, red, Nebbiolo", "2 Pauillac, red", "1 Beaujolais, red, Gamay"]
    answer = suggest(con, keep=dear, bottles=6, budget_usd=200)
    prices = {x["kind"]: x["usual_price_usd"] for x in answer["case"]}
    assert answer["bottles"] == 6 and sum(x["bottles"] * prices[x["kind"]] for x in answer["case"]) <= 200
    assert prices["Beaujolais, red, Gamay"] == 18
    assert any("budget" in x for x in answer["left_out"])


def test_a_little_less_of_it_takes_one_away_and_leaves_the_others(person):
    con = person()
    had = ["3 Barbera d'Alba, red", "2 Chablis, white, Chardonnay", "1 Rioja, red, Tempranillo"]
    line = next(x["kind"] for x in suggest(con, only_from=["Barbera d'Alba"], bottles=1)["case"])
    had[0] = f"3 {line}"
    answer = suggest(con, keep=had, likes="a little less Barbera")
    assert answer["bottles"] == 6 and of(answer, "Barbera")["bottles"] == 2
    assert of(answer, "Barbera")["usual_price_usd"] == 25
    assert "Left out by your words" not in json.dumps(answer)


# --- a second call ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("rule", "place"), [("chardonnay", "Champagne"), ("merlot", "Pauillac")])
def test_a_rule_that_nobody_can_decide_holds_in_the_second_call_as_in_the_first(person, rule, place):
    con = person(habits=habit(f"No {rule}", never=[(None, rule)]))
    first = suggest(con, only_from=[place], bottles=3)
    again = suggest(con, only_from=[place], keep=kept(first))
    assert first["bottles"] == 3 and kept(again) == kept(first)
    assert "Probably within your rule" in first["case"][0]["why"]


def test_a_line_that_a_rule_leaves_out_now_is_dropped_and_named(person):
    con = person(habits=habit("No Barolo", never=[("Barolo",)]))
    answer = suggest(con, keep=["2 Barolo, red, Nebbiolo", "2 Chablis, white, Chardonnay"])
    assert answer["bottles"] == 4 and not of(answer, "Barolo")
    assert any("Barolo" in x and "No Barolo" in x for x in answer["left_out"])


def test_the_first_reasons_are_there_after_the_second_call(person):
    con = person((2, HOME, "Loriot", "Beaujolais", 2023, 18), said=[loved(None, "Chablis")])
    first = suggest(con, bottles=6, likes="crisp whites")
    again = suggest(con, likes="crisp whites", keep=kept(first))
    assert {x["kind"]: (x["part"], x["why"]) for x in again["case"]} == {
        x["kind"]: (x["part"], x["why"]) for x in first["case"]
    }


def test_what_there_is_less_of_after_a_new_budget_is_not_made_up_with_one_wine_alone(person):
    con = person()
    first = suggest(con, numbers=["6 red", "6 white"])
    answer = suggest(con, keep=kept(first), budget_usd=300)
    assert answer["bottles"] == 12 and max(x["bottles"] for x in answer["case"]) <= 3


# --- makers -----------------------------------------------------------------------------------------------------------

NEVER = {"aspect_kind": "whole", "about_kind": "winery", "feeling": "disliked", "strength": "strong"}


def of_a_maker(name, **more):
    return NEVER | {"subject": name, "wineries": [name.lower()], "quote": "never again"} | more


@pytest.mark.parametrize("liked_less", [None, "never again Merle"])
@pytest.mark.parametrize("others", [(), ("Loriot Chablis 2023 | 30 | A shop",)])
def test_a_maker_they_want_nothing_from_again_is_never_taken(person, liked_less, others):
    con = person(said=[of_a_maker("Merle")])
    line = "Chablis, white, Chardonnay"
    found = [f"{line} | {b}" for b in ("Merle Chablis 2022 | 25 | A shop | crisp", *others)]
    answer = suggest(con, keep=[f"3 {line}"], only_from=["Chablis"], liked_less=liked_less, found=found)
    taken = answer["case"][0]["bottle"]
    assert taken == ("Loriot Chablis 2023" if others else None)
    assert "Merle" not in json.dumps(answer["case"][0]["makers_to_look_for"])
    assert any("Merle Chablis 2022" in x and "never again" in x for x in answer["remarks"])


@pytest.mark.parametrize("order", [1, -1])
def test_the_maker_they_love_goes_before_one_nobody_knows(person, order):
    favourite = of_a_maker("Merle", feeling="liked", strength="favourite", quote="my favourite")
    line = "Chablis, white, Chardonnay"
    bottles = ["Merle Chablis 2022 | 45 | A shop", "Vole Chablis 2023 | 30 | A shop | crisp and fresh"][
        ::order
    ]
    asked = {"keep": [f"2 {line}"], "found": [f"{line} | {b}" for b in bottles], "likes": "crisp Chablis"}
    for con, more in (
        (person(said=[favourite]), {}),
        (person(), {"likes": "crisp Chablis, above all by Merle"}),
    ):
        answer = suggest(con, **asked | more)
        assert answer["case"][0]["bottle"] == "Merle Chablis 2022"


def test_a_name_that_is_no_maker_on_record_is_not_looked_for(person):
    answer = suggest(person(), likes="my Grandma Rosa Barolo was great", bottles=3)
    assert "Rosa" not in json.dumps(answer["case"])
    line = of(
        suggest(
            person((1, "consumed", "Vole", "Soave", 2022, 20), said=[loved("w0", "Vole Soave")]),
            max_price_usd=25,
            bottles=3,
        ),
        "Soave",
    )
    assert "$" not in line["search_for"], "beside a maker a price only narrows the search"


# --- bottles that were found ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "bottle", "why"),
    [
        ("Chablis, white, Chardonnay", "Vole Riesling 2022", "Riesling"),
        ("Chablis, white, Chardonnay", "Vole Chablis Rouge 2022", "red"),
        ("Crémant de Bourgogne, sparkling white, Chardonnay", "Vole Bourgogne Chardonnay 2023", "sparkling"),
        ("Rioja, red, Tempranillo", "Vole Rioja Blanco 2022", "white"),
        ("Soave, white, Garganega", "Vole Soave 2022 Spumante Brut", "sparkling"),
    ],
)
def test_a_bottle_of_another_wine_is_not_taken(person, line, bottle, why):
    con = person(others=SPARKLING)
    asked = {"keep": [f"2 {line}"], "only_from": [line.split(",")[0]]}
    kind = suggest(con, **asked)["case"][0]["kind"]
    answer = suggest(
        con,
        keep=[f"2 {kind}"],
        only_from=asked["only_from"],
        found=[f"{kind} | {bottle} | 20 | A shop | crisp"],
    )
    assert answer["case"][0]["bottle"] is None
    assert any(bottle in x and why in x for x in answer["remarks"])


def test_a_bottle_whose_name_does_not_show_the_place_or_whose_year_is_past_is_told(person):
    line = "Chablis, white, Chardonnay"
    asked = {"keep": [f"2 {line}"], "only_from": ["Chablis"]}

    def notes(bottle):
        return suggest(person(), **asked, found=[f"{line} | {bottle} | 30"])["case"][0]["bottle_notes"] or ""

    assert "doesn't say Chablis" in notes("Vole Vieilles Vignes 2023")
    assert "2004" in notes("Vole Chablis 2004") and "2031" in notes("Vole Chablis 2031")
    assert "best" not in notes("Vole Chablis 2022")


def test_the_cheaper_of_two_like_offers_is_taken_and_the_shop_named(person):
    line = "Chablis, white, Chardonnay"
    found = [f"{line} | Vole Chablis 2022 | {p} | {s}" for p, s in ((35, "Shop A"), (22, "Shop B"))]
    for offers in (found, found[::-1]):
        answer = suggest(person(), keep=[f"2 {line}"], only_from=["Chablis"], found=offers)
        assert answer["case"][0]["bottle_price_usd"] == 22
        assert any("Shop A" in x and "$35" in x and "$22" in x for x in answer["remarks"])


def test_found_bottles_that_break_the_budget_are_told_with_the_line(person):
    line = "Chablis, white, Chardonnay"
    asked = {"keep": [f"2 {line}"], "only_from": ["Chablis"], "budget_usd": 200}
    cost = suggest(person(), **asked, found=[f"{line} | Vole Chablis 2022 | 400"])["cost"]
    assert "$600 more than the budget of $200" in cost and "Vole Chablis 2022" in cost


@pytest.mark.parametrize(
    "bad",
    [
        "Vole Chablis 2022 | sold out | A shop",
        "Vole Chablis 2022 | €20 | A shop",
        "Vole Chablis 2022 | 20 | sold out at A shop",
        "Vole Chablis 2022 | 20 | A shop | crisp | dry | long",
    ],
)
def test_one_bad_offer_does_not_spoil_the_others(person, bad):
    line = "Chablis, white, Chardonnay"
    found = [f"{line} | {bad}", f"{line} | Merle Chablis 2023 | 30 | A shop"]
    answer = suggest(person(), keep=[f"2 {line}"], only_from=["Chablis"], found=found)
    assert answer["case"][0]["bottle"] in ("Merle Chablis 2023", "Vole Chablis 2022")
    if "long" not in bad:
        assert answer["case"][0]["bottle"] == "Merle Chablis 2023"
        assert any("Vole Chablis 2022" in x for x in answer["remarks"])


def test_a_rule_holds_for_the_very_bottle(person):
    con = person(habits=habit("No Barolo", never=[("Barolo",)]))
    line = "Langhe, red, Nebbiolo"
    con = person(
        habits=habit("No Barolo", never=[("Barolo",)]), others=[*reviews_of("Langhe", "nebbiolo", "red", 25)]
    )
    answer = suggest(con, keep=[f"2 {line}"], only_from=["Langhe"], found=[f"{line} | Vole Barolo 2019 | 60"])
    assert answer["case"][0]["bottle"] is None and any("No Barolo" in x for x in answer["remarks"])


# --- rules, and what they said ----------------------------------------------------------------------------------------


def test_a_wish_of_today_that_a_rule_leaves_out_is_named_and_asked_about(person):
    con = person(habits=habit("Never anything from Spain", never=[("Spain",)]))
    answer = suggest(con, likes="I'd love some Rioja this time", bottles=6)
    assert answer["bottles"] == 6 and "Spain" not in countries(answer)
    assert "Never anything from Spain" in answer["question"] and "Rioja" in answer["question"]
    assert any("Rioja" in x and "Never anything from Spain" in x for x in answer["left_out"])


def test_what_they_say_now_goes_before_what_they_said_earlier(person):
    con = person((1, "consumed", "Vole", "Rioja", 2018, 25), said=[loved("w0", "Vole Rioja")])
    assert of(suggest(con, bottles=6), "Vole Rioja")
    now = suggest(con, bottles=6, liked_less="Rioja was so dull lately, I'm off it")
    assert not of(now, "Rioja") and any("Rioja" in x for x in now["left_out"])


def test_bottles_of_another_colour_at_home_are_no_stock_of_it(person):
    white = {0: {"grapes": ["macabeo"], "colour": "white"}}
    con = person((5, HOME, "Vole", "Rioja", 2022, 25), known=white)
    answer = suggest(con, only_from=["Rioja"], bottles=2)
    assert "at home" not in of(answer, "Rioja, red")["why"].replace("none at home", "")


def test_a_loved_wine_that_stays_put_is_not_bought_without_a_word(person):
    stays = habit("The Barolo stays where it is", stays=[("Barolo",)])
    con = person((1, HOME, "Vole", "Barolo", 2016, 70), said=[loved("w0", "Vole Barolo")], habits=stays)
    answer = suggest(con, bottles=6)
    assert not of(answer, "Barolo") and any("stays put" in x for x in answer["left_out"])
    assert of(suggest(con, bottles=6, likes="more of the Vole Barolo please"), "Barolo")


def test_what_stays_put_does_so_by_the_wider_name_of_its_place_as_well(person):
    """Many a label says Barossa for the Barossa Valley."""
    shiraz = [
        *reviews_of("Barossa", "syrah", "red", 30),
        *reviews_of("Barossa Valley", "syrah", "red", 30),
    ]
    con = person(others=shiraz, habits=habit("The Barossa stays put", stays=[("Barossa Valley",)]))
    answer = suggest(con, only_from=["Australia", "Rioja"], bottles=4)
    assert not of(answer, "Barossa")


def test_a_grape_they_refuse_is_not_taken_in_a_blend_that_is_made_with_it(person):
    answer = suggest(person(), likes="reds, but no Merlot", only_from=["Pauillac", "Rioja"], bottles=2)
    assert not of(answer, "Pauillac") and of(answer, "Rioja")
    assert any("Pauillac" in x and "Merlot" in x for x in answer["left_out"])
    asked = suggest(person(), likes="no Merlot", numbers=["2 Pauillac"], bottles=4)
    assert is_asked_instead(asked, "Merlot")


def test_what_they_drink_all_the_time_is_filled_up_before_it_is_out(person):
    con = person(
        (10, "consumed", "Loriot", "Beaujolais", 2023, 18), (3, HOME, "Loriot", "Beaujolais", 2023, 18)
    )
    line = of(suggest(con, bottles=6), "Beaujolais")
    assert line["part"] == "used_up" and "10" in line["why"] and "3 at home" in line["why"]


def test_what_is_on_order_is_told(person):
    con = person((6, "on_order", "Vole", "Quincy", 2024, None))
    answer = suggest(con, bottles=6, likes="crisp whites")
    assert not of(answer, "Quincy") and any(
        "on order" in x and "6 of 2024 Vole Quincy" in x for x in answer["remarks"]
    )


def test_none_at_home_is_only_said_when_it_is_so(person):
    chianti = [
        *reviews_of("Tuscany", "sangiovese", "red", 40),
        *reviews_of("Chianti Classico", "sangiovese", "red", 30),
        *reviews_of("Tuscany", "red_blend", "red", 40),
    ]
    con = person(
        (1, "opened", "Vole", "Chablis", 2022, 40),
        (8, HOME, "Vole", "Barbera d'Alba", 2022, 20),
        others=chianti,
    )
    opened = suggest(con, only_from=["Chablis"], bottles=1)["case"][0]["why"]
    assert "1 opened at home" in opened and "none at home" not in opened
    assert "none at home" not in json.dumps(suggest(con, only_from=["Barbera d'Alba"], bottles=1))


# --- what is said about them ------------------------------------------------------------------------------------------


def test_what_they_do_not_want_counts_as_it_does_in_what_to_drink(person):
    """The usual tannin of a Rioja is no more than that of most reds, and still more than they want."""
    answer = suggest(person(), likes="reds, but not tannic", numbers=["6 red"], bottles=6)
    assert not of(answer, "Barolo") and not of(answer, "Rioja")
    only = suggest(person(), likes="reds, but not tannic", only_from=["Rioja"], bottles=2)
    assert "rather the opposite of what you want: not tannic" in only["case"][0]["why"]


def test_what_fits_most_wines_is_no_reason(person):
    answer = suggest(person(), likes="I love Chablis", liked_less="the last one was bitter", bottles=9)
    assert "bitter" not in json.dumps([x["why"] for x in answer["case"]])
    told = json.dumps(suggest(person(), likes="crisp whites", bottles=6))
    assert "than most white wines, by an estimate" in told and "usually crisp" not in told


def test_with_nothing_known_the_case_is_mixed_by_colour(person):
    found = colours(suggest(person(), bottles=9))
    assert min(found["red"], found["white"]) >= 4


def test_what_is_new_is_told_by_name_and_is_no_more_than_the_rules_want(person):
    con = person((1, "consumed", "Vole", "Chablis", 2022, 30), said=[loved("w0", "Vole Chablis")])
    answer = suggest(con)
    new = [x["kind"] for x in answer["case"] if x["part"] == "new"]
    told = next(x for x in answer["how_it_was_made"] if x.startswith("New to you"))
    assert new and all(k in told for k in new)


@pytest.mark.parametrize(
    ("given", "named"),
    [
        ({"likes": "crisp whites. One really good bottle."}, "one really good bottle"),
        ({"likes": "half of them under $20, the others up to $45"}, "$20"),
        ({"only_from": ["France", "Croatia"]}, "Croatia"),
        ({"likes": "crisp whites", "liked_less": "the labels were ugly"}, "the labels were ugly"),
        ({"likes": "Chablis by Rosalba"}, "Rosalba"),
    ],
)
def test_what_the_case_does_not_go_by_is_named(person, given, named):
    answer = suggest(person(), bottles=6, **given)
    assert answer["bottles"] == 6 and any(named in x.lower() or named in x for x in answer["not_followed"]), (
        answer["not_followed"]
    )
    assert not suggest(person(), bottles=6, likes="crisp whites, and juicy Beaujolais")["not_followed"]


def test_each_thing_is_said_once(person):
    answer = suggest(person(), likes="crisp whites")
    lines = json.dumps(answer["case"])
    assert "none at home" not in lines and "today's level" not in lines
    assert sum("today's level" in x for x in [*answer["remarks"], answer["cost"]]) == 1
    makers = {m for line in answer["case"] for m in line["makers_to_look_for"]}
    assert not any(m in answer["next_step"] for m in makers)


# --- a lake with little in it -----------------------------------------------------------------------------------------


def test_places_that_only_the_tables_know_are_no_reason_to_fail(person):
    """The tables were built with the register of the EU, and here it is missing."""
    con = person((1, "consumed", "Vole", "Chablis", 2022, 30), said=[loved("w0", "Vole Invented")])
    con.execute(
        "INSERT INTO dim_appellations (appellation_id, name, level, parent_id, colours, grapes, country)"
        " VALUES ('fr-invented', 'Invented', 'appellation', 'fr', ['white'], ['chardonnay'], 'France')"
    )
    con.execute("UPDATE dim_wines SET appellation_id = 'fr-invented'")
    assert suggest(con, bottles=6, only_from=["France"])["bottles"] == 6
    asked = suggest(con, bottles=2, only_from=["Invented"])
    assert asked["bottles"] == 2 or is_asked_instead(asked, "Invented")
    assert suggest(con, bottles=6, likes="Invented is lovely")["bottles"] == 6


def test_places_that_the_tables_lack_are_no_reason_to_fail(person):
    """And the other way round: the register came after the tables were built."""
    con = person((1, "consumed", "Vole", "Chablis", 2022, 30), said=[loved("w0", "Vole Chablis")])
    con.execute("DELETE FROM dim_appellations WHERE name IN ('Chablis', 'Soave')")
    assert suggest(con, bottles=6)["bottles"] == 6
    for asked in ({"only_from": ["Chablis"]}, {"numbers": ["3 Chablis"]}):
        assert is_asked_instead(suggest(con, **asked), "Chablis")
    assert "Chablis" in json.dumps(suggest(con, likes="Chablis and Rioja")["not_followed"])


def test_without_any_outside_wine_it_says_what_is_missing(person):
    con = person((2, HOME, "Vole", "Barolo", 2018, 60))
    con.execute("DELETE FROM dim_reference_wines")
    answer = suggest(con)
    assert answer["case"] == [] and "no wines from outside" in answer["next_step"]


def test_a_grape_that_only_the_reviews_know_is_called_by_its_id(person):
    """Many an outside wine is of a grape that the ontology has no entry for."""
    unknown = [
        *reviews_of("Tuscany", "inventata_nera", "red", 25),
        *reviews_of("Chablis", "inventata", "white", 25),
    ]
    con = person(
        (2, HOME, "Vole", "Barolo", 2018, 60), others=unknown, known={0: {"grapes": ["inventata_nera"]}}
    )
    for asked in ({"likes": "red wine from Tuscany"}, {"only_from": ["Tuscany"]}, {"numbers": ["2 Tuscany"]}):
        answer = suggest(con, bottles=6, **asked)
        assert answer["bottles"] == 6
    line = of(answer, "Tuscany")["kind"]
    assert line == "Tuscany, red, Inventata Nera"
    found = [f"{line} | Vole Tuscany Sangiovese 2022 | 20", f"{line} | Vole Tuscany 2022 | 25"]
    again = suggest(con, keep=kept(answer), numbers=[f"3 {line}"], found=found)
    assert of(again, "Tuscany")["bottle"] == "Vole Tuscany 2022"


# --- each word they say does something, or they hear that it does nothing ---


@pytest.mark.parametrize(
    ("said", "word"),
    [
        ("organic crisp whites", "organic"),
        ("crisp whites for the summer", "summer"),
        ("reds from small growers, no Merlot", "growers"),
        ("reds under 13 percent", "percent"),
        ("Chablis from old vines", "vines"),
        ("whites, but nothing by Fringuello", "Fringuello"),
        ("nothing oaky or trendy", "trendy"),
        ("unfiltered Barolo", "unfiltered"),
    ],
)
def test_a_word_that_nobody_follows_is_named_also_beside_one_that_is(person, said, word):
    answer = suggest(person(), bottles=3, likes=said)
    assert any(word in x for x in answer["not_followed"])


def test_what_a_refusal_is_of_is_asked_when_a_word_in_it_is_not_known(person):
    assert is_asked_instead(suggest(person(), likes="no biodynamic whites"), "biodynamic")


def test_so_it_is_in_a_complaint(person):
    answer = suggest(person(), bottles=3, liked_less="the last reds were too tannic and reductive")
    assert any("reductive" in x for x in answer["not_followed"])


@pytest.mark.parametrize(
    "said", ["crisp whites", "I'd love some Chablis, please", "reds, nothing oaky or sweet"]
)
def test_nothing_is_named_when_every_word_is_followed(person, said):
    assert suggest(person(), bottles=3, likes=said)["not_followed"] == []


def test_a_name_for_several_countries_is_all_of_them(person):
    afar = [
        *reviews_of("Marlborough", "sauvignon_blanc", "white", 20),
        *reviews_of("Mendoza", "malbec", "red", 20),
    ]
    con = person(others=afar)
    without = suggest(con, likes="nothing from the New World", bottles=6)
    assert not of(without, "Marlborough") and not of(without, "Mendoza")
    assert "New Zealand" in without["how_it_was_made"][0]
    only = suggest(con, only_from=["New World"], bottles=4)
    assert only["bottles"] == 4 and countries(only) <= {"United States", "New Zealand", "Argentina"}
    assert bottles_of(suggest(con, only_from=["South American red"], bottles=2), "Mendoza") == 2


def test_an_outside_maker_who_is_called_like_what_they_say_is_named(person):
    """Nobody can tell whether "nothing from the Old Coast" means a maker or a place, so they hear what was made of it."""
    con = person(
        others=[r | {"producer": "Old Coast"} for r in reviews_of("Sancerre", "sauvignon_blanc", "white", 30)]
    )
    answer = suggest(con, likes="whites, but nothing from the Old Coast", bottles=4)
    assert any("Left out by your words" in x and "wine by Old Coast" in x for x in answer["how_it_was_made"])


def test_what_they_except_from_a_refusal_is_let_in(person):
    of_both = {"only_from": ["Burgundy", "Rioja"], "bottles": 4}
    but = suggest(person(), likes="no Burgundy except Chablis", **of_both)
    assert {x["kind"].split(",")[0] for x in but["case"]} == {"Chablis", "Rioja"}
    without = suggest(person(), likes="no Burgundy", **of_both)
    assert any("Burgundy: you said you don't want it" in x for x in without["left_out"])


def test_no_chianti_is_no_chianti_classico_either(person):
    wines = [
        *reviews_of("Chianti", "sangiovese", "red", 18),
        *reviews_of("Chianti Classico", "sangiovese", "red", 25),
    ]
    answer = suggest(person(others=wines), likes="reds, but no Chianti", bottles=6)
    assert not bottles_of(answer, "Chianti")
    of_both = {"only_from": ["Chianti", "Chianti Classico", "Rioja"], "bottles": 4}
    but = suggest(person(others=wines), likes="no Chianti except Chianti Classico", **of_both)
    assert not of(but, "Chianti, red") and of(but, "Chianti Classico")
