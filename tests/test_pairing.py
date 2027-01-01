"""Food pairing, over seven invented wines: the styles the first bottles of the cellar have."""

from __future__ import annotations

import re

import pytest

from wine_registry.recs import AXES, FAIR, GOOD, POOR, VERY_GOOD, config, fit_of, pairing
from wine_registry.recs import cellar as at_home
from wine_registry.recs.pairing import pair
from wine_registry.recs.serving import lead_time, serving_text, stored_at
from wine_registry.recs.wishes import Limits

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
            bottle |= {"grapes": ["chardonnay"], "structure_basis": "appellation"}
            bottles.append(
                bottle | {"drink_status": status, "drink_from": 2030} | values | (change or {}).get(name, {})
            )
            known.append(
                {"wine_id": name, "colour": colour, "appellation_id": "somewhere", "abv": 13.0} | values
            )
            serving = {"serve_temp_min_c": serve[0], "serve_temp_max_c": serve[1], "decant_minutes": decant}
            queue.append(
                {"bottle_id": f"b-{name}", "wine_id": name, "glass": "universal"}
                | serving
                | (queued or {}).get(name, {})
            )
        return tables(mart_cellar_current=bottles, dim_wines=known, mart_drink_now=queue, **more)

    return build


@pytest.fixture
def with_points(monkeypatch):
    """Answers with the points that give the order, which no answer shows."""
    monkeypatch.setattr(pairing, "_shown", list)


def names(answer):
    return [p["display_name"] for p in answer["pairings"]]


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
    assert first["fit"] in (VERY_GOOD, GOOD) and first["reasons"] and not first["cautions"]


def test_heat_and_fish_push_a_tannic_oaky_red_down_and_steak_pulls_it_up(cellar):
    con = cellar(WINES | {"Big Red": TANNIC})
    for dish in ("spicy gochujang turkey bowls", "grilled sea bass"):
        last = pair(con, dish, limit=8)["pairings"][-1]
        assert last["display_name"] == "Big Red" and any("tannin" in c for c in last["cautions"])
    assert names(pair(con, "ribeye steak"))[0] == "Big Red"


def test_a_dish_nothing_suits_is_not_oversold(cellar):
    answer = pair(cellar(), "chocolate cake")
    assert answer["pairings"][0]["fit"] == POOR
    assert answer["advice"].startswith("Nothing in the cellar really suits this. The least bad is ")


def test_an_unknown_dish_gets_a_question_and_no_bottle(cellar):
    answer = pair(cellar(), "blorp", in_cellar_only=False)
    assert answer["pairings"] == [] and answer["to_buy"] == []
    assert "blorp" in answer["advice"] and answer["advice"].endswith("?")


def test_an_unknown_main_ingredient_is_asked_about_and_the_side_gets_no_wine(cellar):
    answer = pair(cellar(), "grilled zlorp with garlic")
    assert answer["pairings"] == []
    assert answer["advice"].startswith('I don\'t know "zlorp"') and "main ingredient" in answer["advice"]


def test_what_a_misspelt_word_was_taken_for_comes_first(cellar):
    answer = pair(cellar(), "steamed muscles with garlic bread")
    assert answer["advice"].startswith('I took "muscles" for mussels. ')
    assert names(answer)[0] == names(pair(cellar(), "steamed mussels with garlic bread"))[0]


@pytest.mark.parametrize(
    ("words", "asked", "question"),
    [
        ("pork, but I don't hate reds", None, "whether you want reds or not"),
        ("steak, no reds except Pelaverga", None, "any wine but the ones you refused?"),
        ("steak with a red or something sparkling", None, "which shall it be"),
        ("steak with a red or something sparkling", Limits(colour="red"), None),
    ],
)
def test_a_wish_that_may_be_a_refusal_gets_a_question_and_no_bottle(cellar, words, asked, question):
    answer = pair(cellar(), words, asked=asked, in_cellar_only=False)
    assert bool(answer["pairings"]) is (question is None) and answer["to_buy"] == []
    assert question is None or (question in answer["advice"] and answer["advice"].endswith("?"))


@pytest.mark.parametrize(
    "words", ["I wouldn't want a red with pork", "pork, red wouldn't be right", "pork, anything but red"]
)
def test_a_colour_that_is_refused_is_in_no_answer(cellar, words):
    answer = pair(cellar(), words, limit=7)
    assert names(answer) and "Verduno Pelaverga" not in names(answer)


@pytest.mark.parametrize("words", ["Emma's cheese plate", "barbecue at Dave's", "grilled asparagus for Bob"])
def test_a_person_is_no_main_ingredient(cellar, words):
    answer = pair(cellar(), words)
    assert names(answer) and "Not understood: " in answer["advice"]


def test_the_name_of_a_maker_at_home_is_no_slip_of_the_pen(cellar):
    con = cellar(change={"Graves Blanc": {"producer": "Sardane"}})
    answer = pair(con, "roast chicken with the Sardane")
    assert "sardine" not in str(answer["dish"]["understood"]) + answer["advice"]


def test_a_partly_understood_dish_says_what_was_ignored(cellar):
    assert "Not understood: blorp." in pair(cellar(), "roast chicken with blorp")["advice"]


def test_a_dish_that_says_little_has_no_very_good_match(cellar):
    assert all(p["fit"] != VERY_GOOD for p in pair(cellar(), "pasta", limit=7)["pairings"])


def test_how_well_a_bottle_suits_a_dish_is_said_in_words_and_never_as_a_number(cellar):
    """The owner doesn't want ratings, and an assistant reads every field aloud."""
    fits = [fit_of(points) for points in (100, 84, 74, 59)]
    assert fits == ["a very good match", "a good match", "it'll do", "a poor match"]
    grape = {"corpus": "winemag", "variety": "Gamay", "grape_id": "gamay", "colour": "red", "price_usd": 20.0}
    grapes = [
        grape | {"reference_id": f"winemag:{i}"} | dict(zip(AXES, (4, 2, 2, 1, 0, 3, 2), strict=True))
        for i in range(config()["pairing"]["min_wines_to_buy"])
    ]
    answer = pair(cellar(dim_reference_wines=grapes), "roast chicken", limit=7, in_cellar_only=False)
    assert answer["to_buy"] and "attributes" not in answer["dish"]
    for entry in (*answer["pairings"], *answer["to_buy"]):
        assert not {"score", "points"} & entry.keys() and entry["fit"] in (VERY_GOOD, GOOD, FAIR, POOR)
        assert not re.search(r"\d", " ".join(entry["reasons"] + entry["cautions"]))
    best = answer["pairings"][0]
    assert answer["advice"].startswith(f'"{best["display_name"]}": {best["fit"]}. {best["reasons"][0]}. ')


def test_a_bottle_to_keep_is_marked_down_and_flagged(cellar, with_points):
    name = "Verduno Pelaverga"
    ready = pair(cellar(), "gochujang turkey")["pairings"][0]
    kept = next(
        p
        for p in pair(cellar(change={name: {"drink_status": "HOLD"}}), "gochujang turkey", limit=7)[
            "pairings"
        ]
        if p["display_name"] == name
    )
    assert kept["_points"] < ready["_points"]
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


def test_a_pick_without_a_vintage_says_so_and_asks_for_a_photo_but_ranks_the_same(cellar, with_points):
    name = "Verduno Pelaverga"
    con = cellar(change={name: {"drink_status": None}})
    before = pair(con, "gochujang turkey")
    con.execute(
        "INSERT INTO mart_review_queue (item_id, kind, wine_id) VALUES ('x', 'unknown_vintage', ?)", [name]
    )
    after = pair(con, "gochujang turkey")
    [reminder] = after["reminders"]
    assert before["reminders"] == [] and reminder["strong"]
    assert f'"{name}" is a very good match, but its vintage is missing' in reminder["text"]
    assert [p["_points"] for p in after["pairings"]] == [p["_points"] for p in before["pairings"]]
    assert "vintage" not in " ".join(before["pairings"][0]["reasons"])
    assert "whether it is ready to drink is not counted" in after["pairings"][0]["reasons"][-1]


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
    assert f'The bottle to have ready: "{answer["pairings"][1]["display_name"]}", a ' in answer["advice"]


def test_without_a_second_bottle_that_suits_the_advice_says_so(cellar):
    name = "Verduno Pelaverga"
    answer = pair(cellar({name: WINES[name]}, queued={name: RISK}), "gochujang turkey")
    assert "No other bottle suits this well enough to stand by." in answer["advice"]


def test_a_bottle_past_its_window_is_not_counted_on_for_a_meal(cellar, with_points):
    old, young = "Old Barolo", "Young Barolo"
    wines = {old: (*TANNIC[:4], "PAST_PEAK"), young: TANNIC}
    con = cellar(WINES | wines, queued={old: OVER})
    answer = pair(con, "roast lamb")
    assert answer["pairings"][0]["display_name"] == young and old not in names(answer)
    [beside] = answer["past_their_window"]
    assert beside["display_name"] == old and beside["_points"] == answer["pairings"][0]["_points"]
    assert old not in answer["advice"]
    assert f'their time has ended by the estimate: "{old}"' in " ".join(answer["remarks"])


def test_no_decanting_time_is_given_for_a_wine_past_its_window(cellar):
    old = "Old Barolo"
    answer = pair(cellar({old: (*TANNIC[:4], "PAST_PEAK")}, queued={old: OVER}), "roast lamb")
    [beside] = answer["past_their_window"]
    assert beside["decant_minutes"] is None and "ecant" not in beside["lead_time"]["text"]
    assert "No decanting time is given" in " ".join(beside["warnings"])
    assert f'There is only "{old}", and it may be over.' in answer["advice"]


@pytest.mark.parametrize(
    ("days", "expected"),
    [(1, ("open", "door", 0, 2)), (40, ("b-Chablis Premier Cru", "A1", 30, 1))],
    ids=["opened yesterday", "opened long ago"],
)
def test_two_bottles_of_a_wine_are_one_answer_and_one_just_opened_comes_first(cellar, days, expected):
    con = cellar()
    con.execute("UPDATE mart_cellar_current SET as_of = current_date")
    con.execute(
        "INSERT INTO mart_cellar_current SELECT * REPLACE ('open' AS bottle_id, 'opened' AS status, 'door' AS rack_slot)"
        " FROM mart_cellar_current WHERE wine_id = 'Chablis Premier Cru'"
    )
    con.execute(
        "INSERT INTO fct_cellar_inventory (bottle_id, event_type, occurred_at) VALUES"
        " ('open', 'opened', current_date - ?)",
        [days],
    )
    answer = pair(con, "oysters", limit=8)
    [found] = [p for p in answer["pairings"] if p["wine_id"] == "Chablis Premier Cru"]
    assert (found["bottle_id"], found["rack_slot"], found["decant_minutes"], found["bottles"]) == expected
    assert ("Opened a day ago: taste it first." in found["warnings"]) is (days == 1)


@pytest.mark.parametrize(
    ("days", "traits", "is_offered"),
    [
        (5, {}, True),
        (6, {}, False),
        (3, {"is_sparkling": True}, True),
        (4, {"is_sparkling": True}, False),
        (28, {"grapes": ["port"], "colour": "red"}, True),
        (29, {"grapes": ["port"], "colour": "red"}, False),
        (28, {"grapes": ["port"], "colour": "rose"}, True),
        (28, {"grapes": ["sherry"], "colour": "white"}, True),
        (28, {"appellation_id": "pt-madeira", "grapes": [], "colour": "white"}, True),
        (28, {"appellation_id": "pt-madeira", "grapes": ["sercial"], "colour": None}, True),
        (28, {"appellation_id": "pt-madeira", "grapes": ["malvasia"], "colour": "red"}, True),
        (28, {"appellation_id": "pt-douro-porto", "grapes": [], "colour": "white"}, True),
        (28, {"appellation_id": "pt-douro-porto", "grapes": [], "colour": "rose"}, True),
        (28, {"appellation_id": "es-jerez-manzanilla", "grapes": [], "colour": None}, True),
        (28, {"appellation_id": "it-sicily-marsala", "grapes": [], "colour": "red"}, True),
        (28, {"appellation_id": "fr-rhone-southern-rhone-rasteau", "grapes": [], "colour": "white"}, True),
        (
            6,
            {"appellation_id": "fr-rhone-southern-rhone-rasteau", "grapes": ["grenache"], "colour": "red"},
            False,
        ),
        (6, {"appellation_id": "pt-douro", "grapes": [], "colour": "red"}, False),
    ],
)
def test_a_bottle_is_offered_for_the_days_its_kind_keeps(cellar, days, traits, is_offered):
    name = "Verduno Pelaverga"
    of_the_bottle = {key: value for key, value in traits.items() if key != "appellation_id"}
    con = cellar(change={name: {"status": "opened"} | of_the_bottle})
    con.execute(
        "UPDATE dim_wines SET appellation_id = ? WHERE wine_id = ?", [traits.get("appellation_id"), name]
    )
    con.execute("UPDATE mart_cellar_current SET as_of = current_date")
    con.execute(
        "INSERT INTO fct_cellar_inventory (bottle_id, event_type, occurred_at) VALUES (?, 'opened', current_date - ?)",
        [f"b-{name}", days],
    )
    assert set(at_home.stale_open(con)) == (set() if is_offered else {f"b-{name}"})
    answer = pair(con, "gochujang turkey", limit=9)
    listed = names(answer) + [b["display_name"] for b in answer["past_their_window"]]
    assert (name in listed) is is_offered


def test_a_bottle_opened_nobody_knows_when_is_not_offered(cellar):
    name = "Verduno Pelaverga"
    answer = pair(cellar(change={name: {"status": "opened"}}), "gochujang turkey")
    assert name not in names(answer) and answer["past_their_window"] == []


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
    [left_out] = answer["not_judged"]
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
    assert answer["not_judged"] == []
    [mystery] = [p for p in answer["pairings"] if p["display_name"] == "Mystery"]
    assert mystery["fit"] != POOR and mystery["rank"] < 8
    [said] = [r for r in mystery["reasons"] if "judged by" in r]
    assert (
        said.startswith(f"{why}, so it is judged by the average of ")
        and "grapes that make white wine" in said
    )
    assert said.endswith(f"{reason} So whether it is ready to drink is not counted.")


def test_the_average_is_that_of_its_place_and_the_owners_words_go_before_it(cellar, with_points):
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
    assert noted["pairings"][0]["_points"] > plain["_points"]
    of_a_faulty_bottle = [note[0] | {"is_faulty": True}]
    faulty = pair(
        cellar(MYSTERY, change=change, fct_tasting_notes=of_a_faulty_bottle, **more), "goat cheese salad"
    )
    assert faulty["pairings"][0]["_points"] == plain["_points"]


def test_no_year_on_the_label_is_said_and_asked_about_no_more(cellar):
    """The owner stated it, so mart_review_queue has no unknown_vintage for the wine."""
    name = "Verduno Pelaverga"
    reason = "No drinking window: its label states no year."
    con = cellar(change={name: {"drink_status": None}}, queued={name: {"reason": reason}})
    answer = pair(con, "gochujang turkey")
    assert answer["pairings"][0]["display_name"] == name and answer["reminders"] == []
    assert answer["pairings"][0]["reasons"][-1] == (
        f"{reason} So whether it is ready to drink is not counted."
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
    con = cellar(change={name: {"structure_basis": "grape"}})
    con.execute("DELETE FROM dim_wines WHERE wine_id = ?", [name])
    first = pair(con, "gochujang turkey")["pairings"][0]
    assert (first["display_name"], first["structure_basis"]) == (name, "grape")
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
    assert "nobody stated how cold it is kept" in unstated["text"]
    assert serving_text({"serve_temp_min_c": None, "serve_temp_max_c": 12}) is None


def test_an_assumed_storage_temperature_is_none():
    assert stored_at({"storage_temp_c": 11.0, "storage_temp_basis": "assumed"}) is None
    assert stored_at({"storage_temp_c": 9.0, "storage_temp_basis": "storage_unit"}) == 9.0


@pytest.mark.parametrize("serve", [(16, 18), (8, 10)])
def test_a_time_is_a_span_in_which_the_wine_is_in_its_range_and_called_an_estimate(serve):
    answer = lead_time(11, *serve, 0)
    first, last = answer["start_minutes_span"]
    assert first < answer["start_minutes_before"] < last
    assert "rough estimate" in answer["text"]


def test_a_range_is_given_in_both_scales():
    bottle = {"serve_temp_min_c": 12, "serve_temp_max_c": 14}
    assert serving_text(bottle) == "12-14 °C (54-57 °F)"


# --- the colour -----------------------------------------------------------------------------------------------------


def test_a_colour_given_keeps_to_wines_of_it_and_says_when_none_fits(cellar):
    answer = pair(cellar(), "seared scallops in butter", asked=Limits(colour="red"), limit=10)
    assert names(answer) == ["Verduno Pelaverga"]
    assert answer["advice"].startswith("Only red wines. None of them really suits this.")
    assert 'Without that wish: "' in answer["advice"]
    assert answer["remarks"] == []


def test_a_colour_the_cellar_does_not_have_gives_no_other(cellar):
    answer = pair(cellar(), "roast chicken", asked=Limits(colour="orange"))
    assert answer["pairings"] == [] and "No bottle in the cellar is known to be that." in answer["advice"]


def test_a_bottle_of_unknown_colour_is_named_not_paired(cellar):
    con = cellar(change={"Beaujolais Blanc": {"colour": None}})
    answer = pair(con, "roast chicken", asked=Limits(colour="white"), limit=10)
    assert "Beaujolais Blanc" not in names(answer) and "Verduno Pelaverga" not in names(answer)
    assert [(b["display_name"], b["reason"]) for b in answer["not_judged"]] == [
        ("Beaujolais Blanc", "Its colour is not known.")
    ]
    assert "Beaujolais Blanc" in names(pair(con, "roast chicken", limit=10))


def test_a_usual_grape_finds_a_bottle_and_is_no_reason_for_it(cellar):
    """Nobody stated the grape of it: the rules of its place name one."""
    con = cellar(change={"Verduno Pelaverga": {"grapes": [], "usual_grapes": ["nebbiolo"]}})
    asked = pair(con, "roast chicken", asked=Limits(only=("Nebbiolo",)), limit=10)
    assert names(asked) == ["Verduno Pelaverga"]
    liked = pair(con, "roast chicken", likes="Nebbiolo", limit=10)
    assert "which you named" not in str(liked["pairings"])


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
    bought = pair(con, "gochujang turkey", asked=Limits(colour="rose"), in_cellar_only=False)["to_buy"]
    assert {b["colour"] for b in bought} == {"rose"}


@pytest.mark.parametrize(
    "text",
    ["a red for roast chicken", "roast chicken with a red wine", "a Sancerre rouge with roast chicken"],
)
def test_a_colour_wished_in_the_text_is_kept_to_and_said(cellar, text):
    answer = pair(cellar(), text, limit=10)
    assert names(answer) == ["Verduno Pelaverga"] and answer["limits"] == ["Only red wines."]
    by_option = pair(cellar(), text, asked=Limits(colour="white"), limit=10)
    assert "Verduno Pelaverga" not in names(by_option), "the option wins over the words"


@pytest.mark.parametrize(
    "dish",
    [
        "mussels, white wine, garlic",
        "beef braised in red wine",
        "mussels in vin blanc",
        "white fish",
        "chicken in white wine sauce",
        "salmon with beurre blanc",
    ],
)
def test_wine_that_is_cooked_with_is_neither_a_filter_nor_a_wish(cellar, dish):
    answer = pair(cellar(), dish, limit=10)
    assert len(answer["pairings"]) == len(WINES) and answer["remarks"] == []


def test_a_colour_that_does_not_exist_is_refused(cellar):
    with pytest.raises(ValueError, match="white, red, rose, orange"):
        pair(cellar(), "roast chicken", asked=Limits(colour="green"))


# --- what they like -------------------------------------------------------------------------------------------------


def test_what_they_like_decides_between_bottles_that_suit_about_equally(cellar):
    steely, oaky = (4, 4, 3, 0, 0, 2.5, 1), (4, 3, 3, 0, 4, 2.5, 1)
    con = cellar({n: ("white", a, (10, 12), 0, "PEAK") for n, a in (("Oaky", oaky), ("Steely", steely))})
    for likes, first in (("mineral, not oaky", "Steely"), ("oaky whites", "Oaky")):
        answer = pair(con, "roast chicken", likes=likes)
        assert names(answer)[0] == first and "As you like it: " in " ".join(answer["pairings"][0]["reasons"])
    assert "As you like it" not in str(pair(con, "roast chicken"))


def test_what_they_like_does_not_make_a_bottle_suit_the_dish(cellar):
    con = cellar(WINES | {"Big Red": TANNIC})
    assert names(pair(con, "grilled sea bass", likes="tannic reds", limit=8))[-1] == "Big Red"


# --- what is said, and in what order --------------------------------------------------------------------------------


def test_of_two_that_suit_alike_the_one_at_its_peak_goes_first_and_the_reason_says_so(cellar):
    young, ready = "A Young One", "B Ready One"
    wines = {young: (*TANNIC[:4], "EARLY_WINDOW"), ready: TANNIC}
    answer = pair(cellar(wines), "roast lamb")
    assert names(answer) == [ready, young]
    assert f'It is at its peak, and "{young}", which suits as well, can wait.' in answer["advice"]


def test_a_trait_is_praised_or_warned_about_but_never_both(cellar):
    con = cellar(WINES | {"Big Red": TANNIC})
    for dish in ("spicy beef stew", "pepper steak", "steak with chilli", "salmon", "steak in blue cheese"):
        for bottle in pair(con, dish, limit=8)["pairings"]:
            for_it, against = " ".join(bottle["reasons"]).lower(), " ".join(bottle["cautions"]).lower()
            for trait in ("tannin", "acidity", "oak", "body"):
                assert not (trait in for_it and trait in against), (dish, bottle["display_name"], trait)


def test_a_touch_of_sweetness_is_a_reason_with_heat(cellar):
    off_dry = ("white", (4, 3, 2, 0, 0, 2.5, 4), (8, 10), 0, "PEAK")
    con = cellar({"Off-dry": off_dry, "Dry": off_dry})
    con.execute("UPDATE dim_wines SET sweetness = 'off_dry' WHERE wine_id = 'Off-dry'")
    con.execute("UPDATE dim_wines SET sweetness = 'dry' WHERE wine_id = 'Dry'")
    hot = pair(con, "thai green curry")
    assert names(hot) == ["Off-dry", "Dry"]
    assert "sweetness" in " ".join(hot["pairings"][0]["reasons"]).lower()
    assert "sweetness" not in " ".join(hot["pairings"][1]["reasons"]).lower()


def test_how_many_bottles_were_left_out_is_said_in_one_line(cellar):
    con = cellar(WINES | MYSTERY, change={"Mystery": {"colour": None}})
    assert "1 bottle is left out: too little is on record to judge it" in pair(con, "roast chicken")["advice"]


# --- without a dish, and with two -----------------------------------------------------------------------------------


def test_a_wish_without_a_dish_gets_what_to_drink_first(cellar):
    answer = pair(cellar(), "something white for tonight")
    assert answer["advice"].startswith("You named no dish, so this goes by what to drink first.")
    assert answer["pairings"] and all(b["fit"] is None for b in answer["pairings"])


def test_two_dishes_get_one_wine_and_one_for_each_when_none_does_for_both(cellar):
    con = cellar({"Big Red": TANNIC, "Chablis Premier Cru": WINES["Chablis Premier Cru"]})
    answer = pair(con, "oysters and then a ribeye steak")
    assert answer["dish"]["for_both"] == ["oysters", "ribeye"]
    assert "Better a wine for each: " in answer["advice"]
    assert 'for the oysters "Chablis Premier Cru"' in answer["advice"]
    assert 'for the ribeye "Big Red"' in answer["advice"]


def test_a_wine_of_the_cellar_named_in_the_question_is_kept_to(cellar):
    con = cellar(change={"Dry Barsac": {"producer": "Château Songe", "appellation": "Barsac"}})
    assert names(pair(con, "a barsac with salmon", limit=7)) == ["Dry Barsac"]
    without = pair(con, "salmon, but no barsac", limit=7)
    assert "Dry Barsac" not in names(without) and len(without["pairings"]) == len(WINES) - 1


def test_a_storage_temperature_nobody_stated_gives_no_time(cellar):
    name = "Verduno Pelaverga"
    con = cellar(change={name: {"storage_temp_basis": "assumed"}})
    first = pair(con, "gochujang turkey")["pairings"][0]
    assert first["display_name"] == name and first["lead_time"]["action"] == "unknown"
    assert "nobody stated how cold it is kept" in first["lead_time"]["text"]
