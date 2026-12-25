"""Food pairing, over seven invented wines: the styles the first bottles of the cellar have."""

from __future__ import annotations

import pytest

from wine_registry import settings
from wine_registry.recs import AXES, config
from wine_registry.recs.pairing import pair, parse_dish
from wine_registry.recs.serving import lead_time, serving_text, stored_at, temperature_text

pytestmark = pytest.mark.usefixtures(
    "lake"
)  # an empty one: the settings are the repository's, not the owner's

# name: colour, axes, serving range, decanting, drink_status
WINES = {
    "Chablis Premier Cru": ("white", (5, 5, 2.5, 0, 0, 2, 1), (12, 14), 30, "EARLY_WINDOW"),
    "Verduno Pelaverga": ("red", (4.5, 3, 2, 2, 0.5, 2.5, 5), (13, 14), 0, "PEAK"),
    "Saint-Aubin": ("white", (4, 4, 3, 0, 2, 2.5, 1), (12, 14), 20, "DRINK_SOON"),
    "Pessac-Léognan Blanc": ("white", (4, 3.5, 3, 0, 1.5, 2.5, 2), (10, 12), 0, "EARLY_WINDOW"),
    "Dry Barsac": ("white", (4, 4.5, 3.5, 0, 0.5, 2.5, 1.5), (11, 13), 0, "PEAK"),
    "Graves Blanc": ("white", (4, 3.5, 2.5, 0, 1, 2.5, 2), (10, 12), 0, "PEAK"),
    "Beaujolais Blanc": ("white", (3.5, 3, 2.5, 0, 0, 3, 1), (10, 12), 0, None),
}
STATED = "Better kept: it is not ready before 2030."
ESTIMATED = "Better kept: by the estimate it is not ready before 2030."
TANNIC = ("red", (3, 2, 4.5, 4.5, 4, 4, 2), (16, 18), 60, "PEAK")


@pytest.fixture
def cellar(tables):
    """`cellar(name=(...), extra_bottles=[{...}])`: a database holding one bottle of each wine."""

    def build(wines=None, change=None, queued=None, **more):
        bottles, known, queue = [], [], []
        for name, (colour, axes, serve, decant, status) in (wines or WINES).items():
            values = dict(zip(AXES, axes or [None] * 7, strict=True))
            bottle = {"bottle_id": f"b-{name}", "wine_id": name, "display_name": name, "colour": colour}
            bottle |= {"status": "in_cellar", "storage_unit": "basement_fridge_1", "rack_slot": "A1"}
            bottle |= {"storage_temp_c": 11.0, "provenance_risk": "none", "needs_review": False}
            bottle |= {"grapes": ["chardonnay"]}
            bottles.append(
                bottle | {"drink_status": status, "drink_from": 2030} | values | (change or {}).get(name, {})
            )
            known.append(
                {"wine_id": name, "colour": colour, "appellation_id": "somewhere", "abv": 13.0}
                | {"structure_basis": "appellation"}
                | values
            )
            serving = {"serve_temp_min_c": serve[0], "serve_temp_max_c": serve[1], "decant_minutes": decant}
            queue.append(
                {"bottle_id": f"b-{name}", "wine_id": name, "glass": "universal"}
                | serving
                | (queued or {}).get(name, {})
            )
        return tables(mart_cellar_current=bottles, dim_wines=known, mart_drink_now=queue, **more)

    return build


def names(answer):
    return [p["display_name"] for p in answer["pairings"]]


# --- the dish -------------------------------------------------------------------------------------------------------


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
        extra = set(entry) - traits - set(categories) - {"also", "noun", "at_most", "without"}
        assert not extra, f"{name}: {extra}"
        for limits in (entry, entry.get("at_most", {}), entry.get("without", {})):
            assert all(0 <= limits[t] <= 5 for t in traits & set(limits)), name
        assert all(entry[c] in allowed for c, allowed in categories.items() if c in entry), name
    for rule in rules["rules"]:
        for trait, wanted in rule["when"].items():
            assert trait in traits or set(wanted) <= set(categories[trait]), rule["id"]
        assert rule["wine"] in {*AXES, "sweetness", "abv", "colour"} and rule["weight"] > 0


def test_a_dish_takes_the_strongest_contribution_not_the_sum():
    dish = parse_dish("spicy gochujang turkey bowls")
    assert dish["status"] == "understood"
    assert (dish["protein"], dish["sauce_base"]) == ("poultry", "chilli")
    assert dish["attributes"]["spice_heat"] == 3.5
    assert max(dish["attributes"].values()) <= 5


def test_the_longest_phrase_wins():
    dish = parse_dish("butter chicken")
    assert dish["understood"] == ["butter chicken"]
    assert dish["sauce_base"] == "cream"


@pytest.mark.parametrize("text", ["crème fraîche", "Creme Fraiche", "CRÈME-FRAÎCHE"])
def test_accents_case_and_hyphens_do_not_matter(text):
    assert parse_dish(text)["sauce_base"] == "cream"


def test_plurals_are_understood():
    assert parse_dish("chillies, anchovies, scallops and potatoes")["understood"] == [
        "chillies",
        "anchovies",
        "scallops",
        "potatoes",
    ]


@pytest.mark.parametrize(
    ("text", "left_out"),
    [
        ("scallops, no cream", ["cream"]),
        ("scallops without cream or butter", ["cream", "butter"]),
        ("scallops without any cream and butter", ["cream", "butter"]),
        ("cream-free scallops", ["cream"]),
        ("scallops with no heavy cream", ["cream"]),
    ],
)
def test_what_is_left_out_does_not_count(text, left_out):
    dish = parse_dish(text)
    assert dish["left_out"] == left_out
    assert dish["sauce_base"] is None and dish["attributes"]["fat"] < 2


def test_no_chilli_is_not_hot_and_not_spicy_caps_the_heat():
    assert parse_dish("turkey bowls without chili")["attributes"]["spice_heat"] == 0
    assert parse_dish("pad thai, no chilli")["attributes"]["spice_heat"] <= 1
    assert parse_dish("curry, not too spicy")["attributes"]["spice_heat"] <= 1


def test_a_negation_ends_with_its_phrase():
    dish = parse_dish("scallops with no cream but lots of butter")
    assert dish["left_out"] == ["cream"] and dish["sauce_base"] == "butter"


def test_the_heaviest_ingredient_is_the_protein():
    assert parse_dish("steak with anchovy butter")["protein"] == "red_meat"


def test_unknown_words_are_named():
    dish = parse_dish("grilled blorp with lemon\x1b[31m")
    assert dish["status"] == "partly"
    assert "blorp" in dish["ignored"]
    assert "\x1b" not in dish["description"]


@pytest.mark.parametrize(
    ("text", "ignored"),
    [
        ("takeout pad thai with shrimp", []),
        ("scallops in the half shell with butter", []),
        ("tacos in a crunchy corn shell on the deck with friends", []),
        ("a box of store-bought roast chicken for date night", []),
        ("pizza at 900 degrees after 12 hours", []),
        ("picnic with brie and blorp", ["blorp"]),
    ],
)
def test_words_that_name_no_food_are_passed_over(text, ignored):
    assert parse_dish(text)["ignored"] == ignored


# --- the bottles ----------------------------------------------------------------------------------------------------


def test_gochujang_turkey_bowls_get_the_pelaverga(cellar):
    answer = pair(cellar(), "spicy gochujang turkey bowls")
    assert names(answer)[0] == "Verduno Pelaverga"
    assert len(answer["pairings"]) == 3
    assert "gochujang" in " ".join(answer["pairings"][0]["reasons"])


def test_scallops_in_butter_get_a_mineral_white_and_the_red_comes_last(cellar):
    ranked = names(pair(cellar(), "seared scallops in butter", limit=7))
    assert ranked[0] in {"Dry Barsac", "Saint-Aubin", "Chablis Premier Cru"}
    assert ranked[-1] == "Verduno Pelaverga"


@pytest.mark.parametrize("dish", ["wood-fired Neapolitan pizza", "roast chicken"])
def test_everyday_dishes_get_a_good_match_with_reasons(cellar, dish):
    first = pair(cellar(), dish)["pairings"][0]
    assert first["fit"] == "good" and first["reasons"] and not first["cautions"]


def test_heat_and_fish_push_a_tannic_oaky_red_down_and_steak_pulls_it_up(cellar):
    con = cellar(WINES | {"Big Red": TANNIC})
    for dish in ("spicy gochujang turkey bowls", "grilled sea bass"):
        last = pair(con, dish, limit=8)["pairings"][-1]
        assert last["display_name"] == "Big Red" and any("tannin" in c for c in last["cautions"])
    assert names(pair(con, "ribeye steak"))[0] == "Big Red"


def test_a_dish_nothing_suits_is_not_oversold(cellar):
    answer = pair(cellar(), "chocolate cake")
    assert answer["pairings"][0]["fit"] == "poor"
    assert answer["advice"].startswith("Nothing in the cellar really suits this dish")


def test_an_unknown_dish_gets_a_question_and_no_bottle(cellar):
    answer = pair(cellar(), "blorp", in_cellar_only=False)
    assert answer["pairings"] == [] and answer["to_buy"] == []
    assert "blorp" in answer["advice"] and answer["advice"].endswith("?")


def test_a_partly_understood_dish_says_what_was_ignored(cellar):
    assert "Not understood and left out: blorp." in pair(cellar(), "roast chicken with blorp")["advice"]


def test_a_dish_that_says_little_does_not_score_high(cellar):
    assert all(p["score"] <= 80 for p in pair(cellar(), "pasta", limit=7)["pairings"])


def test_a_bottle_to_keep_is_marked_down_and_flagged(cellar):
    name = "Verduno Pelaverga"
    ready = pair(cellar(), "gochujang turkey")["pairings"][0]
    kept = next(
        p
        for p in pair(cellar(change={name: {"drink_status": "HOLD"}}), "gochujang turkey", limit=7)[
            "pairings"
        ]
        if p["display_name"] == name
    )
    assert kept["score"] < ready["score"]
    assert "not ready before 2030" in " ".join(kept["warnings"])


# What mart_cellar_current says of a bottle that is ready from 2030: source, peak, and whether drink_from and
# peak_start are estimates.
@pytest.mark.parametrize(
    ("window_source", "peak", "from_is_estimate", "start_is_estimate", "warning"),
    [
        pytest.param("appellation", (2032, 2036), True, True, ESTIMATED, id="all from the curve"),
        pytest.param("owner_override", (2030, 2036), False, False, STATED, id="the owner's peak start"),
        pytest.param(
            "owner_override", (2034, 2036), True, False, ESTIMATED, id="the curve opens before that peak"
        ),
        pytest.param(
            "owner_override", (2030, 2036), False, False, STATED, id="the curve and the owner agree"
        ),
        pytest.param(
            "owner_override", (2030, 2030), True, True, ESTIMATED, id="only the end of the peak stated"
        ),
    ],
)
def test_a_year_the_owner_did_not_state_is_called_an_estimate(
    cellar, window_source, peak, from_is_estimate, start_is_estimate, warning
):
    name = "Verduno Pelaverga"
    window = {"window_source": window_source, "peak_start": peak[0], "peak_end": peak[1]}
    flags = {"drink_from_is_estimate": from_is_estimate, "peak_start_is_estimate": start_is_estimate}
    con = cellar(change={name: {"drink_status": "HOLD"} | window | flags})
    found = pair(con, "gochujang turkey", limit=7)["pairings"]
    assert warning in next(p["warnings"] for p in found if p["display_name"] == name)


def test_a_pick_without_a_vintage_says_so_and_asks_for_a_photo_but_scores_the_same(cellar):
    name = "Verduno Pelaverga"
    con = cellar(change={name: {"drink_status": None}})
    before = pair(con, "gochujang turkey")
    con.execute(
        "INSERT INTO mart_review_queue (item_id, kind, wine_id) VALUES ('x', 'unknown_vintage', ?)", [name]
    )
    after = pair(con, "gochujang turkey")
    [reminder] = after["reminders"]
    assert before["reminders"] == [] and reminder["strong"]
    assert f"{name} is a good match ({after['pairings'][0]['score']} of 100)" in reminder["text"]
    assert [p["score"] for p in after["pairings"]] == [p["score"] for p in before["pairings"]]
    assert "vintage" not in " ".join(before["pairings"][0]["reasons"])
    assert "leaves out whether it is ready" in after["pairings"][0]["reasons"][-1]


def test_a_readiness_that_counts_is_not_said_to_be_left_out(cellar):
    """The owner stated the peak years of a wine whose vintage is not known."""
    name = "Verduno Pelaverga"
    con = cellar(mart_review_queue=[{"item_id": "x", "kind": "unknown_vintage", "wine_id": name}])
    assert "leaves out" not in " ".join(pair(con, "gochujang turkey")["pairings"][0]["reasons"])


RISK = {
    "reason": "It stood on a warm shop shelf before it was bought, so it may have aged early.",
    "serving_warning": "Watch for premature oxidation: taste it before you serve it, and have a backup bottle.",
}
OVER = {
    "reason": "Its window ended in 2012.",
    "serving_warning": "It may have faded: taste it before you serve it, and have a backup bottle.",
}


def test_a_bottle_kept_warm_comes_with_the_warning_of_the_queue_and_a_second_bottle(cellar):
    name = "Verduno Pelaverga"
    answer = pair(cellar(queued={name: RISK}), "gochujang turkey")
    assert answer["pairings"][0]["display_name"] == name
    [warning] = answer["pairings"][0]["warnings"]
    assert "premature oxidation" in warning and "have a backup bottle" in warning
    assert warning in answer["advice"]
    assert f"The bottle to have ready: {answer['pairings'][1]['display_name']} (" in answer["advice"]


def test_without_a_second_bottle_that_suits_the_advice_says_so(cellar):
    name = "Verduno Pelaverga"
    answer = pair(cellar({name: WINES[name]}, queued={name: RISK}), "gochujang turkey")
    assert "No other bottle suits this dish well enough to stand by." in answer["advice"]


def test_a_bottle_past_its_window_is_offered_beside_the_others_not_before_them(cellar):
    old, young = "Old Barolo", "Young Barolo"
    wines = {old: (*TANNIC[:4], "PAST_PEAK"), young: TANNIC}
    con = cellar(WINES | wines, queued={old: OVER})
    answer = pair(con, "roast lamb")
    assert answer["pairings"][0]["display_name"] == young and old not in names(answer)
    [beside] = answer["past_their_window"]
    assert beside["display_name"] == old and beside["score"] == answer["pairings"][0]["score"]
    assert f"Out of curiosity, open {old} first with {young} ready" in answer["advice"]


def test_no_decanting_time_is_given_for_a_wine_past_its_window(cellar):
    old = "Old Barolo"
    answer = pair(cellar({old: (*TANNIC[:4], "PAST_PEAK")}, queued={old: OVER}), "roast lamb")
    [beside] = answer["past_their_window"]
    assert beside["decant_minutes"] is None and "ecant" not in beside["lead_time"]["text"]
    assert "No decanting time is given" in " ".join(beside["warnings"])
    assert "No bottle within its window could be scored." in answer["advice"]
    assert "no other bottle is there to stand by" in answer["advice"]


def test_two_bottles_of_a_wine_are_one_answer_and_the_open_one_comes_first(cellar):
    con = cellar()
    con.execute(
        "INSERT INTO mart_cellar_current SELECT * REPLACE ('open' AS bottle_id, 'opened' AS status, 'door' AS rack_slot)"
        " FROM mart_cellar_current WHERE wine_id = 'Chablis Premier Cru'"
    )
    found = [p for p in pair(con, "oysters", limit=8)["pairings"] if p["bottles"] == 2]
    assert len(found) == 1
    assert (found[0]["bottle_id"], found[0]["rack_slot"], found[0]["decant_minutes"]) == ("open", "door", 0)
    assert "Already open" in " ".join(found[0]["warnings"])


MYSTERY = {"Mystery": ("white", None, (None, None), None, None)}


@pytest.mark.parametrize(
    ("bottle", "is_resolved", "reason"),
    [
        ({"colour": None}, False, "its appellation is not resolved, nor is its colour known."),
        ({"colour": None}, True, "its colour is not known."),
        ({"is_sparkling": True}, True, "no style is on record for a sparkling wine of its place and grapes."),
        ({"is_sparkling": True, "grapes": []}, True, "its grape is not known."),
    ],
)
def test_a_bottle_whose_colour_or_kind_tells_nothing_is_named_with_what_is_missing(
    cellar, bottle, is_resolved, reason
):
    """Each of them needs review, and so does a wine without a vintage or an ageing curve."""
    con = cellar(WINES | MYSTERY, change={"Mystery": {"needs_review": True} | bottle})
    if not is_resolved:
        con.execute("DELETE FROM dim_wines WHERE wine_id = 'Mystery'")
    answer = pair(con, "roast chicken", limit=8)
    assert "Mystery" not in names(answer)
    [left_out] = answer["not_scored"]
    assert left_out["display_name"] == "Mystery"
    assert left_out["reason"] == f"Too little is known about its structure: {reason}"


@pytest.mark.parametrize(
    ("bottle", "is_resolved", "why"),
    [
        ({"grapes": []}, True, "Its grape is not known"),
        ({}, True, "No style is on record for a wine of its place and grapes"),
        ({}, False, "Its appellation is not resolved"),
    ],
)
def test_a_bottle_of_known_colour_is_offered_all_the_same_and_says_once_what_is_not_known(
    cellar, bottle, is_resolved, why
):
    reason = "No drinking window: its grape is not known."
    con = cellar(WINES | MYSTERY, change={"Mystery": bottle}, queued={"Mystery": {"reason": reason}})
    if not is_resolved:
        con.execute("DELETE FROM dim_wines WHERE wine_id = 'Mystery'")
    answer = pair(con, "roast chicken", limit=8)
    assert answer["not_scored"] == []
    [mystery] = [p for p in answer["pairings"] if p["display_name"] == "Mystery"]
    assert mystery["fit"] != "poor" and mystery["rank"] < 8
    [said] = [r for r in mystery["reasons"] if "judged by" in r]
    assert (
        said.startswith(f"{why}, so it is judged by the average of ")
        and "grapes that make white wine" in said
    )
    assert said.endswith(f"{reason} So the score leaves out whether it is ready to drink.")
    assert "of 5)" not in " ".join(mystery["reasons"]), "no number that is not this wine's"


def test_the_average_is_that_of_its_place_and_the_owners_words_go_before_it(cellar):
    least = config()["likely"]["min_wines"]
    place = {"appellation_id": "somewhere", "name": "Somewhere", "level": "appellation", "country": "US"}
    axes = dict(zip(AXES, (2.5, 2, 3, 0, 1, 3, 1), strict=True))
    there = [
        {"reference_id": f"winemag:{i}", "corpus": "winemag", "colour": "white", "region": "Somewhere"}
        | {"structure_vector": [0.0] * 7}
        | axes
        for i in range(least)
    ]
    more = {"dim_appellations": [place], "dim_reference_wines": there}
    change = {"Mystery": {"grapes": []}}
    plain = pair(cellar(MYSTERY, change=change, **more), "goat cheese salad")["pairings"][0]
    assert f"the average of {least} white wines from Somewhere." in plain["reasons"][-1]
    note = [{"note_id": "1", "wine_id": "Mystery", "note_text": "Crisp, high acidity."}]
    noted = pair(cellar(MYSTERY, change=change, fct_tasting_notes=note, **more), "goat cheese salad")
    assert "white wines from Somewhere, and what you wrote about it." in noted["pairings"][0]["reasons"][-1]
    assert noted["pairings"][0]["score"] > plain["score"]


def test_no_year_on_the_label_is_said_and_asked_about_no_more(cellar):
    """The owner stated it, so mart_review_queue has no unknown_vintage for the wine."""
    name = "Verduno Pelaverga"
    reason = "No drinking window: its label states no year."
    con = cellar(change={name: {"drink_status": None}}, queued={name: {"reason": reason}})
    answer = pair(con, "gochujang turkey")
    assert answer["pairings"][0]["display_name"] == name and answer["reminders"] == []
    assert answer["pairings"][0]["reasons"][-1] == (
        f"{reason} So the score leaves out whether it is ready to drink."
    )
    assert answer["pairings"][0]["warnings"] == []


def test_a_colour_that_is_not_known_counts_neither_for_nor_against_a_bottle(cellar):
    name = "Beaujolais Blanc"
    for colour, is_said in (("white", True), (None, False)):
        found = pair(cellar(change={name: {"colour": colour}}), "seared scallops in butter", limit=7)
        bottle = next(p for p in found["pairings"] if p["display_name"] == name)
        assert ("a white, the usual company" in " ".join(bottle["reasons"]).lower()) is is_said
        assert "not a white" not in " ".join(bottle["cautions"]).lower()


def test_serving_and_place_come_with_the_answer(cellar):
    first = pair(cellar(), "gochujang turkey")["pairings"][0]
    assert (first["storage_unit"], first["rack_slot"], first["glass"]) == (
        "basement_fridge_1",
        "A1",
        "universal",
    )
    assert first["serve_temp_c"] == [13, 14] and first["serve_temp_f"] == [55, 57]
    assert first["lead_time"]["action"] == "take_out"


def test_a_bottle_without_an_appellation_is_served_as_the_queue_says(cellar):
    name = "Verduno Pelaverga"
    con = cellar()
    con.execute("DELETE FROM dim_wines WHERE wine_id = ?", [name])
    first = pair(con, "gochujang turkey")["pairings"][0]
    assert first["display_name"] == name and first["structure_basis"] is None
    assert (first["serve_temp_c"], first["glass"], first["decant_minutes"]) == ([13, 14], "universal", 0)


def test_an_empty_cellar_says_so(tables):
    answer = pair(tables(), "roast chicken")
    assert answer["pairings"] == [] and "no bottle" in answer["advice"]


def test_what_to_buy_is_kept_apart_with_its_price_and_count(cellar):
    axes = dict(zip(AXES, (4.5, 3, 2.5, 1, 0.5, 2.5, 4.5), strict=True))
    reference = [
        {
            "reference_id": f"winemag:{i}",
            "corpus": "winemag",
            "title": f"Wine {i}",
            "grape_id": "gamay",
            "colour": "red",
        }
        | {"variety": "Gamay", "price_usd": 20.0}
        | axes
        for i in range(config()["pairing"]["min_wines_to_buy"])
    ]
    rare = [reference[0] | {"reference_id": "winemag:x", "grape_id": "rare"}]
    answer = pair(cellar(dim_reference_wines=reference + rare), "gochujang turkey", in_cellar_only=False)
    assert "Gamay" not in names(answer)
    assert [b["grape_id"] for b in answer["to_buy"]] == ["gamay"]
    assert answer["to_buy"][0]["reference_wines"] == len(reference)
    assert answer["to_buy"][0]["median_price_usd"] > 20  # brought to today's level
    assert "review price from 2017 or earlier" in answer["to_buy"][0]["price_note"]
    assert "to_buy" not in pair(cellar(), "gochujang turkey")


# --- serving --------------------------------------------------------------------------------------------------------


def test_a_red_from_the_cellar_is_taken_out_and_a_white_is_chilled():
    red, white = lead_time(11, 16, 18, 0), lead_time(11, 8, 10, 0)
    assert red["action"] == "take_out" and 16 <= red["expected_temp_c"] <= 18
    assert white["action"] == "chill" and 8 <= white["expected_temp_c"] <= 10
    assert "ice water" in white["text"]


def test_a_bottle_in_its_range_is_poured_at_once():
    assert lead_time(11, 11, 13, 0)["start_minutes_before"] == 0


def test_lead_times_are_whole_steps_and_decanting_counts_towards_warming():
    answer = lead_time(11, 16, 18, 60)
    assert answer["start_minutes_before"] % 5 == 0 and answer["start_minutes_before"] >= 60
    assert lead_time(11, 12, 14, 30)["start_minutes_before"] == 30


def test_a_wine_that_warms_while_decanted_is_cooled_again():
    answer = lead_time(11, 8, 10, 30)
    assert answer["action"] == "chill" and answer["start_minutes_before"] > 30
    assert "decanter in ice water" in answer["text"]


def test_no_serving_temperature_is_said_not_guessed():
    assert lead_time(11, None, None, 0)["action"] == "unknown"
    unstated = lead_time(None, 8, 10, 0)
    assert (unstated["action"], unstated["start_minutes_before"]) == ("unknown", 0)
    assert "Nobody stated how cold it is kept" in unstated["text"]
    assert temperature_text(None, 12) is None


def test_an_assumed_storage_temperature_is_none():
    assert stored_at({"storage_temp_c": 11.0, "storage_temp_basis": "assumed"}) is None
    assert stored_at({"storage_temp_c": 9.0, "storage_temp_basis": "storage_unit"}) == 9.0


@pytest.mark.parametrize("serve", [(16, 18), (8, 10)])
def test_a_time_is_a_span_in_which_the_wine_is_in_its_range_and_called_an_estimate(serve):
    answer = lead_time(11, *serve, 0)
    first, last = answer["start_minutes_span"]
    assert first < answer["start_minutes_before"] < last
    assert "rough estimate" in answer["text"]


def test_the_usual_range_of_a_colour_is_not_said_to_be_that_of_the_wine():
    bottle = {"serve_temp_min_c": 14, "serve_temp_max_c": 18, "colour": "red"}
    assert serving_text(bottle) == "14-18 °C (57-64 °F)"
    usual = serving_text(bottle | {"serve_temp_basis": "colour"})
    assert usual == "14-18 °C (57-64 °F), the usual range for a red wine"


def test_a_range_is_given_in_both_scales():
    assert temperature_text(12, 14) == "12-14 °C (54-57 °F)"


# --- the colour -----------------------------------------------------------------------------------------------------


def test_a_colour_given_keeps_to_wines_of_it_and_says_when_none_fits(cellar):
    answer = pair(cellar(), "seared scallops in butter", colour="red", limit=10)
    assert names(answer) == ["Verduno Pelaverga"]
    assert answer["advice"].startswith("No red wine in the cellar really suits this dish")
    assert answer["remarks"] == []


def test_a_colour_the_cellar_does_not_have_gives_no_other(cellar):
    answer = pair(cellar(), "roast chicken", colour="orange")
    assert answer["pairings"] == [] and "known to be orange" in answer["advice"]


def test_a_bottle_of_unknown_colour_is_named_not_paired(cellar):
    con = cellar(change={"Beaujolais Blanc": {"colour": None}})
    answer = pair(con, "roast chicken", colour="white", limit=10)
    assert "Beaujolais Blanc" not in names(answer) and "Verduno Pelaverga" not in names(answer)
    assert [(b["display_name"], b["reason"]) for b in answer["not_scored"]] == [
        ("Beaujolais Blanc", "Its colour is not known.")
    ]
    assert "Beaujolais Blanc" in names(pair(con, "roast chicken", limit=10))


def test_what_to_buy_keeps_to_the_colour_too(cellar):
    axes = dict(zip(AXES, WINES["Verduno Pelaverga"][1], strict=True))
    reference = [
        {
            "reference_id": f"{colour}{i}",
            "corpus": "winemag",
            "grape_id": colour,
            "variety": colour,
            "colour": colour,
        }
        | axes
        for i in range(config()["pairing"]["min_wines_to_buy"])
        for colour in ("red", "rose")
    ]
    con = cellar(dim_reference_wines=reference)
    assert {b["colour"] for b in pair(con, "gochujang turkey", in_cellar_only=False)["to_buy"]} == {
        "red",
        "rose",
    }
    bought = pair(con, "gochujang turkey", colour="rose", in_cellar_only=False)["to_buy"]
    assert {b["colour"] for b in bought} == {"rose"}


def test_a_colour_wished_in_the_text_is_not_applied_but_the_option_is_named(cellar):
    con = cellar()
    plain = pair(con, "roast chicken", limit=10)
    for text in ("a red for roast chicken", "roast chicken with a red wine"):
        wished = pair(con, text, limit=10)
        assert names(wished) == names(plain) and "colour='red'" in wished["remarks"][0]
    assert plain["remarks"] == [] and pair(con, "a red for roast chicken", colour="red")["remarks"] == []


@pytest.mark.parametrize(
    "dish",
    [
        "mussels, white wine, garlic",
        "beef braised in red wine",
        "mussels in vin blanc",
        "white fish",
        "chicken in white wine sauce",
    ],
)
def test_wine_that_is_cooked_with_is_neither_a_filter_nor_a_wish(cellar, dish):
    answer = pair(cellar(), dish, limit=10)
    assert len(answer["pairings"]) == len(WINES) and answer["remarks"] == []


def test_a_colour_that_does_not_exist_is_refused(cellar):
    with pytest.raises(ValueError, match="white, red, rose, orange"):
        pair(cellar(), "roast chicken", colour="green")
