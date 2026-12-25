"""A case for invented people, by what they said, what they have and what they buy, over a few invented outside wines."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest
import yaml
from conftest import KINDS_OF_WINE, outside_wines, place_id

from wine_registry import contracts, ontology, settings
from wine_registry.queries import drink_now
from wine_registry.recs import AXES, config
from wine_registry.recs.enjoying import beside_the_list
from wine_registry.recs.mixed_case import suggest

ALLOWED = ["France", "Italy", "Spain", "Willamette Valley Pinot Noir"]


@pytest.fixture
def person(tables, lake, monkeypatch):
    """The tables of somebody: `bottles` are (count, status, producer, place, vintage, price), those to be drunk first in
    front, and `known` is what else is on record, by the number of the wine."""
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", "2026-06-01")
    rule = {"case": {"min_wines": 3, "min_makers": 3}}  # the outside wines here are few
    (lake.root / "profile.yaml").write_text(yaml.safe_dump(rule), encoding="utf-8")

    def build(*bottles, said=(), habits=(), known=None, pages=()):
        filled = (
            "dim_wines",
            "fct_cellar_inventory",
            "mart_cellar_current",
            "mart_drink_now",
            "mart_on_order",
        )
        found = {name: [] for name in filled}
        for number, (count, status, producer, place, vintage, price) in enumerate(bottles):
            _, grapes, colour, *_ = KINDS_OF_WINE[place]
            of_it = {"wine_id": f"w{number}", "producer": producer, "vintage": vintage, "colour": colour}
            of_it |= {
                "display_name": f"{vintage} {producer} {place}",
                "is_sparkling": place == "Champagne",
                "grapes": grapes,
            }
            style = ontology.style(place_id(place), grapes, colour)
            more = (known or {}).get(number, {})
            of_it |= {k: v for k, v in more.items() if k == "grapes"}
            of_the_place = {"appellation_id": place_id(place), "structure_basis": "appellation"}
            of_the_place |= {k: v for k, v in more.items() if k in of_the_place}
            found["dim_wines"].append(
                of_it | of_the_place | {"usual_grapes": []} | {a: style[a] for a in AXES}
            )
            for bottle in (f"b{number}-{i}" for i in range(count)):
                here = of_it | {"bottle_id": bottle, "usual_grapes": []}
                if status == "on_order":
                    columns = contracts.load("mart_on_order").columns
                    found["mart_on_order"].append({k: v for k, v in here.items() if k in columns})
                    continue
                paid = {"purchase_price_usd": price, "purchase_date": date(2025, 5, 1)}
                found["fct_cellar_inventory"].append(
                    {"event_id": bottle, "bottle_id": bottle, "wine_id": f"w{number}", "status": status}
                    | {"is_current": True}
                    | paid
                )
                if status == "in_cellar":
                    window = {"drink_status": "PEAK"} | {
                        k: v for k, v in more.items() if k not in of_the_place
                    }
                    found["mart_cellar_current"].append(here | {"status": status} | window)
                    place_in_it = {"queue_position": len(found["mart_drink_now"]) + 1}
                    own = {k: here[k] for k in ("bottle_id", "wine_id", "display_name", "colour")}
                    found["mart_drink_now"].append(own | place_in_it | {"reason": "Its peak ends."})
        return tables(
            **outside_wines(),
            fct_taste_aspects=[aspect(n, **s) for n, s in enumerate(said)],
            fct_buying_habits=list(habits),
            mart_wine_descriptions=list(pages),
            **found,
        )

    return build


def aspect(number, **fields):
    own = {"kind": "opinion", "meant_for": "themselves", "is_own": True, "said_on": date(2026, 3, 1)}
    words = {"words": "invented", "quote": "invented", "strength": "plain", "sureness": "clear"}
    return {"aspect_id": f"a{number}", "wineries": [], "wine_ids": []} | own | words | fields


def loved(wine, name, quote="gorgeous", **more):
    given = {"feeling": "liked", "strength": "strong"} | more
    return {
        "aspect_kind": "whole",
        "wine_ids": [wine] if wine else [],
        "subject": name,
        "quote": quote,
    } | given


def habit(words, **parts):
    """One statement; a part is a list of (place, grape, colour, sparkling), the end of which may be left out."""
    kinds = [(name, *(*kind, None, None, None)[:4]) for name, kinds in parts.items() for kind in kinds]
    return [
        {"habit_id": f"{words}{n}", "statement_id": words, "said_on": date(2026, 2, 1), "words": words}
        | {"part": 1, "position": n, "habit": name, "place": place and place_id(place)}
        | {"grape": grape and ontology.grape_id(grape), "colour": colour, "is_sparkling": sparkling}
        for n, (name, place, grape, colour, sparkling) in enumerate(kinds, 1)
    ]


def kept(answer):
    return [f"{line['bottles']} {line['kind']}" for line in answer["case"]]


def of(answer, word):
    return next((line for line in answer["case"] if word in line["kind"]), None)


def countries(answer):
    return {(line["from"] or line["kind"]).split(", ")[-1] for line in answer["case"]}


# --- the case as a whole ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bottles", [1, 5, 12, 18])
def test_exactly_so_many_bottles_from_the_kinds_they_buy_each_with_a_reason(person, bottles):
    con = person((2, "consumed", "Domaine Pinson", "Chablis", 2022, 30))
    answer = suggest(con, bottles=bottles, only_from=ALLOWED, likes="crisp Chablis, and earthy Bierzo")
    assert answer["bottles"] == bottles == sum(line["bottles"] for line in answer["case"])
    assert countries(answer) <= {"France", "Italy", "Spain", "Oregon", "United States"}
    assert not of(answer, "Napa") and not of(answer, "Mosel") and not of(answer, "Champagne")
    assert all(line["why"] and line["search_for"] for line in answer["case"])
    if bottles == 12:
        assert max(line["bottles"] for line in answer["case"]) <= config()["case"]["most"]
        assert countries(answer) == {"France", "Italy", "Spain", "United States"}
        assert of(answer, "Willamette Valley") and answer["next_step"].startswith("Search the web")
    assert not re.search(r"\b(points?|scores?|ratings?|stars?)\b", json.dumps(answer))


def test_the_reasons_are_true_of_the_cellar(person):
    con = person(
        (2, "in_cellar", "Maison Vole", "Chablis", 2022, 30),
        (1, "in_cellar", "Merle", "Soave", 2024, 15),
        (6, "on_order", "Maison Vole", "Sancerre", 2024, None),
        said=[loved("w0", "2022 Maison Vole Chablis"), loved("w2", "2024 Maison Vole Sancerre")],
    )
    answer = suggest(con, likes="crisp whites", bottles=6)
    again = of(answer, "Maison Vole Chablis")
    assert again["part"] == "again" and again["bottles"] == 1, "filled up to three"
    assert "You said of it on 1 March 2026" in again["why"] and "you have 2 at home" in again["why"]
    assert (again["usual_price_usd"], again["price_basis"]) == (30, "What you paid for it in 2025.")
    assert any("Sancerre" in x and "you have 6 on order" in x for x in answer["left_out"])
    assert not of(answer, "Sancerre")
    if soave := of(answer, "Soave"):
        assert "You have 1 at home" in soave["why"]
    assert all("Nothing is on record" in x["why"] for x in answer["case"] if x["part"] == "new")


def test_owning_a_lot_of_it_moves_nothing_towards_it(person):
    """40 bottles of one maker, all against what they say, and most of what there is stays put."""
    said = [
        {"aspect_kind": "word", "term": "oaky", "feeling": "disliked", "subject": None},
        loved("w0", "2021 Weingut Lerche Mosel"),
    ]
    drunk = (4, "consumed", "Weingut Lerche", "Mosel", 2021, 20)
    forty = (40, "in_cellar", "Copper Gulch", "Napa Valley", 2018, 60)
    plain, plenty = (suggest(person(*b, said=said)) for b in ([drunk], [drunk, forty]))
    assert not of(plenty, "Napa") and not any("Copper Gulch" in json.dumps(x) for x in plenty["case"])
    assert [x["kind"] for x in plenty["case"]] == [x["kind"] for x in plain["case"]]


def test_what_is_at_home_counts_by_its_grape_and_not_by_its_place_alone(person):
    theirs = (3, "in_cellar", "Vole", "Bierzo", 2022, 26)
    asked = {"only_from": ["Spain"], "bottles": 6}
    assert not of(suggest(person(theirs), **asked), "Bierzo"), "three of it are enough"
    other = suggest(person(theirs, known={0: {"grapes": ["garnacha"]}}), **asked)
    assert "You have none at home at the moment." in of(other, "Bierzo, red, Mencía")["why"]


def test_a_bottle_without_a_place_on_record_is_said_to_count_by_its_grape(person):
    theirs = (2, "in_cellar", "Vole", "Bierzo", 2022, 26)
    con = person(theirs, known={0: {"appellation_id": None}}, said=[loved("w0", "Vole Bierzo")])
    remarks = suggest(con, bottles=6)["remarks"]
    assert any(r.startswith("2 bottles at home have no place on record") for r in remarks)


def test_what_comes_and_goes_is_bought_again_and_what_stays_put_is_not(person):
    con = person(
        (20, "in_cellar", "Bodegas Gorrion", "Rioja", 2016, 25),
        (1, "consumed", "Loriot", "Beaujolais", 2023, 18),
        (3, "consumed", "Merle", "Soave", 2023, 18),
        habits=[
            *habit("The Rioja stays where it is", stays=[("Rioja",)]),
            *habit("Beaujolais goes fast", comes_and_goes=[("Beaujolais",)]),
        ],
    )
    answer = suggest(con)
    assert (
        not of(answer, "Rioja")
        and of(answer, "Beaujolais")["part"] == of(answer, "Soave")["part"] == "used_up"
    )
    assert "it comes and goes with you: “Beaujolais goes fast”" in of(answer, "Beaujolais")["why"]
    assert "You drank 3 of it, and none is left." in of(answer, "Soave")["why"]
    assert answer["question"], "what they like isn't known, so it asks beside the case"


def test_a_wine_that_let_them_down_and_its_like_are_not_bought_without_saying_so(person):
    down = loved("w0", "2019 Copper Gulch Napa Valley", "so flat", feeling="disliked", strength="plain")
    answer = suggest(
        person((1, "consumed", "Copper Gulch", "Napa Valley", 2019, 60), said=[down]), bottles=12
    )
    assert not of(answer, "Napa")
    again = suggest(
        person((1, "consumed", "Copper Gulch", "Napa Valley", 2019, 60), said=[down]), likes="Napa Valley"
    )
    assert of(again, "Napa"), "what they say now goes before what they said earlier"


def test_what_somebody_else_said_or_a_dish_asked_for_is_not_their_taste(person):
    others = [
        loved(None, "Barolo", is_own=False, said_by="Vera"),
        loved(None, "Barolo", kind="request"),
        loved(None, "Barolo", meant_for="someone_else"),
    ]
    assert (
        suggest(person(said=others))["question"]
        and not suggest(person(said=[loved(None, "Barolo")]))["question"]
    )


def test_a_colour_they_said_they_like_or_not_counts_from_then_on(person):
    def style(look, feeling):
        return {"aspect_kind": "style", "term": look, "feeling": feeling}

    con = person(said=[style("sparkling", "liked"), style("red", "disliked")])
    answer = suggest(con, only_from=["France"])
    assert of(answer, "Champagne") and not any(", red" in x["kind"] for x in answer["case"])
    assert not of(suggest(person(), only_from=["France"]), "Champagne"), (
        "bubbles are for those who speak of them"
    )


def test_one_wine_of_a_wide_place_says_nothing_of_the_others_there(person):
    answer = suggest(person(), likes="The Fringuello Langhe Rosso was great", only_from=["Italy"], bottles=6)
    assert of(answer, "Fringuello")["part"] == "again" and "Like a Fringuello" not in json.dumps(answer)


# --- what they ask for this time -------------------------------------------------------------------------------------


def test_numbers_a_price_and_a_budget_are_kept_to(person):
    con = person()
    eight = suggest(con, numbers=["8 white", "4 red"], likes="crisp whites and earthy reds")
    whites = sum(x["bottles"] for x in eight["case"] if ", white" in x["kind"])
    assert (whites, eight["bottles"]) == (8, 12)
    cheap = suggest(con, max_price_usd=20, bottles=6)
    assert {x["kind"].split(",")[0] for x in cheap["case"]} <= {
        "Muscadet Sèvre et Maine",
        "Beaujolais",
        "Soave",
    }
    assert all("under $20" in x["search_for"] for x in cheap["case"])
    within = suggest(con, budget_usd=300, likes="Barbera d'Alba")
    assert within["bottles"] == 12 and of(within, "Barbera")
    assert sum(x["bottles"] * x["usual_price_usd"] for x in within["case"]) <= 300
    too_little = suggest(con, budget_usd=60)
    assert too_little["case"] == [] and "May a bottle cost more" in too_little["question"]


def test_a_case_is_changed_without_making_it_anew(person):
    con = person()
    first = suggest(con, likes="crisp whites", only_from=ALLOWED)
    assert suggest(con, likes="crisp whites", only_from=ALLOWED) == first
    had = of(first, "Chablis") or of(first, "Sancerre")
    changed = suggest(
        con,
        likes="crisp whites",
        only_from=ALLOWED,
        keep=kept(first),
        numbers=[f"{had['bottles'] + 1} {had['kind']}"],
    )
    assert changed["bottles"] == 12 and of(changed, had["kind"])["bottles"] == had["bottles"] + 1
    before, after = ({x["kind"]: x["bottles"] for x in a["case"]} for a in (first, changed))
    assert sum(before.get(k) != after.get(k) for k in before | after) == 2


def test_nothing_that_they_ever_had(person):
    con = person((1, "consumed", "Maison Vole", "Chablis", 2022, 30))
    answer = suggest(con, only_new=True, bottles=6, only_from=["France"])
    assert answer["bottles"] == 6 and not any("Chardonnay" in x["kind"] for x in answer["case"])
    assert not of(answer, "Chablis") and not of(answer, "Saint-Romain")


def test_an_empty_cellar_and_nothing_said_still_gives_a_case_and_asks(person):
    answer = suggest(person())
    assert answer["bottles"] == 12 and "love" in answer["question"]
    assert {x["part"] for x in answer["case"]} == {"allowed"}, (
        "nothing is new to somebody of whom nothing is known"
    )


@pytest.mark.parametrize(
    ("asked", "wrong"),
    [
        ({"bottles": 0}, "a case has 1 to"),
        ({"only_from": ["Atlantis"]}, "is not known"),
        ({"only_from": ["France and Italy"]}, "not one kind"),
        ({"numbers": ["some white"]}, "no number before it"),
        ({"bottles": 6, "numbers": ["7 white"]}, "more than the 6 bottles"),
        ({"keep": ["2 Chateau Nowhere"]}, "no line of a case"),
    ],
)
def test_what_can_not_be_followed_is_said(person, asked, wrong):
    with pytest.raises(ValueError, match=wrong):
        suggest(person(), **asked)


# --- their rules -----------------------------------------------------------------------------------------------------


def test_a_slip_in_the_name_of_a_kind_they_buy_is_understood_or_asked_about(person):
    allowed = ["Williamette pinot noir"]  # this one is so frequent that it is on record
    assert [x["kind"] for x in suggest(person(), only_from=allowed, bottles=2)["case"]] == [
        "Willamette Valley, red, Pinot Noir"
    ]
    with pytest.raises(ValueError, match="Did they mean Chablis"):
        suggest(person(), only_from=["Chabli"])


def test_a_saved_rule_holds_without_being_repeated_and_the_answer_says_so(person):
    con = person(habits=habit("I only buy French and Spanish", only=[("France",), ("Spain",)]))
    answer = suggest(con)
    assert countries(answer) == {"France", "Spain"}
    assert 'Your rule for buying was kept to: "I only buy French and Spanish".' in answer["how_it_was_made"]
    free = suggest(con, without_rules=True)
    assert countries(free) - {"France", "Spain"} and "rule" not in json.dumps(free)


def test_what_is_asked_for_goes_before_a_rule_for_that_kind_alone(person):
    con = person(habits=habit("Never anything from Italy", never=[("Italy",)]))
    answer = suggest(con, only_from=["Italy", "France"])
    assert countries(answer) == {"Italy", "France"}
    assert any("goes beyond your rule" in x and "since you asked for Italy" in x for x in answer["remarks"])
    assert "Italy" not in countries(suggest(con))


def test_a_rule_that_leaves_nothing_is_named_and_asked_about(person):
    """No short case, and no rule broken in silence: France has wine for $20, but not what the rule leaves of it."""
    con = person(habits=habit("No Muscadet and no Gamay", never=[(None, "melon"), (None, "gamay")]))
    asked = {"only_from": ["France"], "max_price_usd": 20, "bottles": 6}
    answer = suggest(con, **asked)
    assert answer["case"] == [] and 'your rule "No Muscadet and no Gamay"' in answer["question"]
    assert "without_rules" in answer["next_step"]
    assert suggest(con, **asked, without_rules=True)["bottles"] == 6


# --- the bottles that were found --------------------------------------------------------------------------------------


@pytest.fixture
def with_bottles(person):
    """A case with crisp whites, and the bottles that were found for the line of Chablis."""

    def fill(*found, likes="crisp Chablis", said=(), pages=(), **more):
        con = person((1, "consumed", "Trister", "Chablis", 2020, 40), said=said, pages=pages)
        first = suggest(con, likes=likes, **more)
        line = of(first, "Chablis")["kind"]
        put = suggest(con, likes=likes, keep=kept(first), found=[f"{line} | {f}" for f in found], **more)
        assert kept(put) == kept(first)
        return first, put, of(put, "Chablis")

    return fill


def test_a_bottle_whose_description_says_it_goes_before_one_of_which_only_the_kind_is_known(with_bottles):
    first, put, line = with_bottles(
        "Merle Chablis 2022 | $35 | A shop",
        "Loriot Chablis 2023 | $38 | The winery | Crisp and saline.",
        "Vole Chablis 2023 | $30 | A shop | Rich, round and soft.",
    )
    assert "bottle" not in first["case"][0], "no empty fields before anybody looked for bottles"
    assert line["bottle"] == "Loriot Chablis 2023" and line["bottle_price_usd"] == 38
    assert line["bottle_notes"].startswith("By its description it is crisp.")
    assert sum("suits you better" in x for x in put["remarks"]) == 2
    _, _, alone = with_bottles("Merle Chablis 2022 | $35 | A shop")
    assert (
        "No description says that this very bottle is crisp: that is only usual of its kind."
        in alone["bottle_notes"]
    )


def test_a_page_that_was_kept_describes_the_very_wine_and_year_and_no_other(with_bottles):
    page = {"finding_id": "1", "wine_name": "Loriot, Chablis", "vintage": 2023, "publisher": "Loriot"}
    page |= {
        "url": "https://loriot.example/chablis",
        "publisher_kind": "producer",
        "read_on": date(2026, 6, 1),
    }
    page |= {"taste_words": "bright, crisp acidity"}
    _, put, line = with_bottles("Merle Chablis 2022 | $35", "Loriot Chablis 2023 | $38", pages=[page])
    assert line["bottle"] == "Loriot Chablis 2023"
    assert 'By what Loriot says of it it is crisp: "bright, crisp acidity".' in line["bottle_notes"]
    for other in ("Loriot Chablis 2022", "Loriot Chablis Vieilles Vignes 2023"):
        assert "No description says" in with_bottles(f"{other} | $38", pages=[page])[2]["bottle_notes"]


def test_what_to_look_up_is_named_wine_by_wine(with_bottles):
    first, _, line = with_bottles("Merle Chablis 2022 | $35 | A shop | crisp")
    assert "says nothing of a single bottle" in first["next_step"]
    assert all(m in first["next_step"] for m in line["makers_to_look_for"])


@pytest.mark.parametrize(
    ("bottle", "why"),
    [
        ("Merle Sancerre 2022 | $30", "its name says Sancerre"),
        ("Merle Chablis 2022 | $90", "$90 is more than the $60 a bottle may cost"),
    ],
)
def test_a_bottle_that_is_not_what_the_line_asks_for_is_not_taken(with_bottles, bottle, why):
    _, put, line = with_bottles(bottle, max_price_usd=60)
    assert line["bottle"] is None and any(why in x for x in put["remarks"])


def test_a_maker_that_let_them_down_and_a_soft_year_are_told(with_bottles):
    down = loved("w0", "2020 Trister Chablis", "so flat", feeling="disliked")
    first, _, line = with_bottles(
        "Trister Chablis 2018 | $30", said=[down], likes="crisp whites like Chablis"
    )
    assert "Trister" not in json.dumps([x["makers_to_look_for"] for x in first["case"]])
    assert "It is by Trister" in line["bottle_notes"] and "let you down" in line["bottle_notes"]
    assert "2018 speaks against it there" in line["bottle_notes"]
    assert settings.today().year == 2026


# --- what they refuse ------------------------------------------------------------------------------------------------


@pytest.fixture
def lover(person):
    """Somebody who loved a red, a white and bubbles earlier, all by one maker."""
    names = ("Barolo", "Chablis", "Champagne")
    return person(
        *((1, "consumed", "Merle", name, 2015, 70) for name in names),
        said=[loved(f"w{n}", f"Merle {name}") for n, name in enumerate(names)],
    )


@pytest.mark.parametrize(
    "said",
    [
        "I wouldn't want a red, crisp",
        "no reds, crisp",
        "anything but red, crisp please",
        "reds aren't for me, crisp",
        "I'm off red wine, crisp",
        "whites instead of reds",
        "crisp, except for reds",
        "less red wine this time, crisp",
    ],
)
def test_no_bottle_of_what_they_refuse_even_if_they_loved_one_earlier(lover, said):
    answer = suggest(lover, likes=said, bottles=5)
    assert sum(line["bottles"] for line in answer["case"]) == 5
    assert not any(", red" in line["kind"] or "Barolo" in line["kind"] for line in answer["case"])


@pytest.mark.parametrize(
    ("said", "out", "stays"),
    [
        ("no Italian reds", "Barolo", "Bierzo"),
        ("Italian reds aren't for me", "Barolo", "Bierzo"),
        ("no whites from Burgundy, crisp", "Chablis", "Rías Baixas"),
        ("no reds except Willamette pinot noir", "Barolo", "Willamette"),
        ("no Chardonnay but Chablis", "Saint-Romain", "Chablis"),
        ("no Californian wine", "Napa", "Willamette"),
        ("nothing sparkling", "Champagne", "Chablis"),
    ],
)
def test_a_refusal_reaches_as_far_as_they_said(lover, said, out, stays):
    named = [stays] if stays in KINDS_OF_WINE else [next(k for k in KINDS_OF_WINE if k.startswith(stays))]
    answer = suggest(lover, likes=said, bottles=12, numbers=[f"1 {named[0]}"])
    assert not of(answer, out) and of(answer, stays)
    assert any("Left out by your words" in line for line in answer["how_it_was_made"])


def test_where_the_words_can_be_read_two_ways_it_asks_and_fills_no_case(lover):
    answer = suggest(lover, likes="not so sure about reds", bottles=6)
    assert answer["question"] and not answer["case"]


@pytest.mark.parametrize(
    ("said", "allowed"),
    [
        ("I only drink whites", {"white", "sparkling white"}),  # they loved a Champagne
        ("nothing but reds, please", {"red"}),
        ("a white, or something sparkling", {"white", "sparkling white"}),
        ("just reds this time", {"red"}),
        ("I just want a light red", {"red"}),
        ("make it all red, please", {"red"}),
        ("whites or rosés", {"white", "sparkling white"}),  # none of these outside wines is a rosé
    ],
)
@pytest.mark.parametrize("only_from", [(), ("France", "Italy")])
def test_of_the_colours_they_want_and_no_other(lover, said, allowed, only_from):
    answer = suggest(lover, likes=said, bottles=6, only_from=only_from)
    of_a_loved_one = {"Merle Barolo": "red", "Merle Chablis": "white", "Merle Champagne": "sparkling white"}
    kinds = [line["kind"] for line in answer["case"]]
    looks = {of_a_loved_one.get(k.split(", ")[0]) or k.split(", ")[1] for k in kinds}
    assert answer["bottles"] == 6 and looks == allowed


def test_only_so_many_of_a_colour_is_a_number_and_no_limit(lover):
    answer = suggest(lover, likes="only one white, I just drank a red", bottles=6)
    assert answer["question"] is None and of(answer, "Merle Barolo")


def test_a_maker_they_refuse_is_neither_named_nor_taken(lover):
    answer = suggest(lover, likes="crisp Chablis, but nothing by Merle", bottles=6)
    told = json.dumps([line["makers_to_look_for"] for line in answer["case"]])
    assert "Merle" not in told and "Loriot" in told and not of(answer, "Merle")
    assert of(answer, "Chablis"), "others make it too"
    bottle = "Chablis, white, Chardonnay | Merle Chablis 2023 | 30 | A shop | Crisp and fresh."
    answer = suggest(lover, likes="crisp Chablis, but nothing by Merle", bottles=6, found=[bottle])
    assert "2023" not in json.dumps(answer["case"]) and "Merle Chablis 2023" in json.dumps(answer)


@pytest.mark.parametrize("name", ["no reds", "not Chablis", "crisp"])
def test_a_kind_they_buy_is_a_name_and_no_refusal(person, name):
    with pytest.raises(ValueError, match="kind"):
        suggest(person(), only_from=["France", name])


# --- what to drink: due, and enjoyable --------------------------------------------------------------------------------


def which(con, limit=2, **asked):
    shown = drink_now(con, limit=limit, **asked)
    return beside_the_list(con, shown, **asked)


def test_a_bottle_that_is_due_but_goes_against_their_words_comes_with_the_next_that_suits(person):
    here = [
        (1, "in_cellar", "Vole", "Napa Valley", 2016, 80),
        (1, "in_cellar", "Loriot", "Rioja", 2017, 28),
        (1, "in_cellar", "Merle", "Chablis", 2022, 40),
    ]
    said = [
        {"aspect_kind": "place", "term": place_id("Napa Valley"), "feeling": "disliked"},
        {"aspect_kind": "place", "term": place_id("Chablis"), "feeling": "liked"},
    ]
    found = which(person(*here, said=said))
    assert found["against"] == {"b0-0": "You said you don't like Napa Valley."}
    assert (found["next_that_suits"]["bottle_id"], found["why_it_suits"]) == (
        "b2-0",
        "You said you like Chablis.",
    )
    assert "none_suits" in which(person(here[0], said=said))
    first_suits = person(here[2], here[0], said=said)
    assert "next_that_suits" not in which(first_suits), "what is due suits them: one answer is enough"
    assert which(person(*here)) == {}, "nothing is known of their taste, and owning it says nothing"


def test_their_own_words_of_that_wine_go_before_all_else(person):
    here = (1, "in_cellar", "Vole", "Napa Valley", 2016, 80)
    against = {"aspect_kind": "style", "term": "red", "feeling": "disliked"}
    assert which(person(here, said=[against]))["against"] == {"b0-0": "You said you don't like red wine."}
    assert which(person(here, said=[against, loved("w0", "Vole Napa Valley")])) == {}
    flat = loved("w0", "Vole Napa Valley", "so flat", feeling="disliked", strength="plain")
    assert "“so flat”" in which(person(here, said=[flat]))["against"]["b0-0"]


def test_a_bottle_that_stays_put_is_spoken_of_once_when_its_best_years_end(person):
    here = [(1, "in_cellar", "Merle", "Chablis", 2022, 40), (3, "in_cellar", "Vole", "Napa Valley", 2016, 80)]
    stays = habit("The Napa bottles stay put", stays=[("Napa Valley",)])

    def told(**years):
        window = {"peak_end": 2026, "window_source": "appellation", "peak_end_is_estimate": True}
        return which(person(*here, habits=stays, known={1: window | years}), limit=1).get("stays_put", "")

    assert "2016 Vole Napa Valley has its best years until 2026, by the estimate. 2 more" in told()
    assert "by the estimate" not in told(window_source="owner_override", peak_end_is_estimate=False)
    assert not told(window_source="grape"), "the usual years of a grape are a guess for one bottle"
    assert not told(peak_end=2031) and not told(peak_end=2020)


def test_without_outside_wines_it_says_so(tables, lake):
    answer = suggest(tables(), only_from=["France"], bottles=2)
    assert not answer["case"] and "no wines from outside" in answer["next_step"]
