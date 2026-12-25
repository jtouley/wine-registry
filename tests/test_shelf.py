"""Verdicts on a shelf, over an invented palate, ontology and price list."""

from __future__ import annotations

import hashlib

import pytest

from wine_registry import contracts, ontology
from wine_registry.recs import AXES, MIDDLE, config
from wine_registry.recs import shelf as shelf_check
from wine_registry.recs.shelf import judge

pytestmark = pytest.mark.usefixtures(
    "lake"
)  # an empty one: the settings are the repository's, not the owner's

LIKED = (4.5, 4.5, 2.5, 0, 0.5, 2, 1.5)
OAKY = (2, 1, 4.5, 4.5, 3.8, 4.5, 2)
STEEL, VANILLA = [1.0] + [0.0] * 255, [0.0, 1.0] + [0.0] * 254
CABERNET = {"grapes": ["Cabernet Sauvignon"], "colour": "red"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def nodes():
    """Chablis and what lies in it, as dim_appellations has them, under the names the ontology gives them."""
    village, tier = ontology.resolve("Chablis"), ontology.resolve("Chablis Premier Cru")
    climat = ontology.resolve("Chablis Premier Cru", "Montée de Tonnerre")
    found = [
        (village, "Chablis", "appellation", None, []),
        (tier, "Chablis 1er Cru", "cru_tier", village, ["Chablis Premier Cru"]),
        (climat, "Montée de Tonnerre", "climat", tier, []),
    ]
    columns = ("appellation_id", "name", "level", "parent_id", "aliases")
    same = {"country": "France", "colours": ["white"], "grapes": ["chardonnay"]}
    return [dict(zip(columns, n, strict=True)) | same for n in found]


@pytest.fixture
def shop(tables, monkeypatch):
    # In place of the model: every style tastes of vanilla, but for those the tables hold.
    monkeypatch.setattr(shelf_check, "default_embed", lambda text: VANILLA)

    def build(reviews=(), offers=(), palate="scored_tastings", **more):
        profile = {"palate_id": "owner", "basis": palate, "wines_used": 7, "note_vector": STEEL}
        profile |= {"structure_vector": [v - MIDDLE for v in LIKED]} | dict(zip(AXES, LIKED, strict=True))
        texts = {"steel": STEEL}
        for node in nodes():
            texts[ontology.style(node["appellation_id"], ["chardonnay"], "white")["style_text"]] = STEEL
        texts[ontology.style(None, ["cabernet_sauvignon"], "red")["style_text"]] = VANILLA
        return tables(
            dim_appellations=nodes(),
            mart_palate=[profile] if palate else [],
            mart_wine_embeddings=[
                {"text_sha": sha(t), "embedding": v, "embedding_model": "m"} for t, v in texts.items()
            ],
            dim_reference_wines=list(reviews),
            dim_vivino_wines=list(offers),
            **more,
        )

    return build


def label(**fields):
    read = {
        "producer": "Domaine Durand",
        "appellation_label": "Chablis",
        "vintage": 2021,
        "legibility": "clear",
    }
    return read | {"grapes": [], "shelf_price_usd": 30.0} | fields


def review(key, producer, place, price, designation="", axes=LIKED, note="steel", **more):
    title = f"{producer} 2013 {designation} Chardonnay ({place})"
    return (
        {
            "reference_id": f"winemag:{key}",
            "corpus": "winemag",
            "title": title,
            "producer": producer,
            "country": "France",
        }
        | {"grape_id": "chardonnay", "variety": "Chardonnay", "colour": "white", "appellation_label": place}
        | {"price_usd": price, "note_text": note, "text_sha": note and sha(note), "structure_basis": "grape"}
        | {"structure_vector": [v - MIDDLE for v in axes]}
        | dict(zip(AXES, axes, strict=True))
        | more
    )


def neighbours(price, place="Chablis", designation="", count=6):
    return [review(f"{designation}{i}", f"Maker {i}", place, price, designation) for i in range(count)]


def only(answer):
    assert len(answer["verdicts"]) == 1
    return answer["verdicts"][0]


FACTOR = config()["prices"]["winemag"]["factor"]


def test_a_wine_that_fits_at_a_fair_price_is_a_buy_with_reasons(shop):
    verdict = only(judge(shop(neighbours(22.0)), [label()], budget_max=50))
    assert (verdict["verdict"], verdict["price_basis"]) == ("BUY", "same_appellation")
    assert verdict["typical_price_usd"] == pytest.approx(22 * FACTOR, abs=0.01)
    assert 0.9 <= verdict["fit"] <= 1
    assert verdict["reasons"][0].startswith("Fits your palate, closer to it than ")
    assert "typical of Chablis" in " ".join(verdict["reasons"])


def test_every_answer_keeps_the_contract_and_has_every_column(shop):
    labels = [label(), label(producer=None, appellation_label=None), label(shelf_price_usd=None)]
    answer = judge(shop(), labels)
    assert [v["rank"] for v in answer["verdicts"]] == [1, 2, 3]
    for verdict in answer["verdicts"]:
        assert list(verdict) == list(contracts.load("shelf_verdicts").columns)
        assert verdict["reasons"]


def test_the_best_buy_comes_first_and_the_poor_fit_last(shop):
    napa = label(producer="Big Oak", appellation_label="Nowhere", **CABERNET)
    dear = label(producer="Dear", shelf_price_usd=200.0)
    unread = label(producer=None, appellation_label=None)
    answer = judge(shop(neighbours(22.0)), [napa, unread, dear, label()])
    assert [v["verdict"] for v in answer["verdicts"]] == ["BUY", "OVERPRICED", "UNSURE", "PASS"]
    assert "Not close enough to what you like" in answer["verdicts"][-1]["reasons"][0]


def test_over_the_budget_is_a_pass_that_says_so_even_when_it_fits(shop):
    verdict = only(judge(shop(), [label(shelf_price_usd=80.0)], budget_max=50))
    assert verdict["verdict"] == "PASS" and verdict["reasons"][0].startswith("Over your budget")


def test_a_tag_far_above_the_usual_price_is_overpriced(shop):
    verdict = only(judge(shop(neighbours(20.0)), [label(shelf_price_usd=90.0)]))
    assert verdict["verdict"] == "OVERPRICED" and "times the usual price" in verdict["reasons"][0]


@pytest.mark.parametrize(
    ("fields", "palate", "reason"),
    [
        (
            {"producer": None, "appellation_label": None, "legibility": "poor"},
            "scored_tastings",
            "could not be read",
        ),
        ({}, None, "What you like is not on record yet"),
        ({"appellation_label": "Nowhere"}, "scored_tastings", "Nothing is known"),
        ({"shelf_price_usd": None}, "scored_tastings", "No price could be read"),
    ],
)
def test_it_abstains_when_something_is_missing(shop, fields, palate, reason):
    verdict = only(judge(shop(palate=palate), [label(**fields)]))
    assert verdict["verdict"] == "UNSURE" and reason in " ".join(verdict["reasons"])


@pytest.mark.parametrize("palate", [None, "cold_start"])
def test_without_a_taste_on_record_it_goes_by_the_price_and_says_so(shop, palate):
    """What the owner bought is not what they like."""
    cheap, dear = label(producer="Cheap", shelf_price_usd=20.0), label(producer="Dear", shelf_price_usd=90.0)
    answer = judge(shop(neighbours(20.0), palate=palate), [dear, cheap])
    first, second = answer["verdicts"]
    assert "Cheap" in first["label"] and {first["verdict"], second["verdict"]} == {"UNSURE"}
    assert (first["fit"], answer["best_buy"], answer["palate_basis"]) == (None, None, None)
    assert (
        "so this goes by the price alone" in first["reasons"][0]
        and "times the usual price" in second["reasons"][1]
    )
    assert "in order of their price" in answer["remarks"][0] and "your palate" not in str(answer)


def test_nothing_to_compare_the_price_with_is_still_a_buy(shop):
    verdict = only(judge(shop(), [label()]))
    assert (verdict["verdict"], verdict["price_basis"], verdict["typical_price_usd"]) == ("BUY", "none", None)
    assert "no price to compare" in " ".join(verdict["reasons"])


def test_the_same_wine_is_found_in_another_vintage_and_its_price_goes_first(shop):
    mine = [
        review("mine", "Durand", "Chablis", 40.0),
        review("other", "Durand", "Chablis", 90.0, "Grand Reserve"),
    ]
    verdict = only(judge(shop([*mine, *neighbours(10.0)]), [label(shelf_price_usd=60.0)]))
    assert (verdict["price_basis"], verdict["verdict"]) == ("same_wine", "BUY")
    assert verdict["typical_price_usd"] == pytest.approx(40 * FACTOR, abs=0.01)
    assert "1 tasting note on this wine" in " ".join(verdict["reasons"])


def test_a_village_wine_is_not_taken_for_the_producers_premier_cru(shop):
    cru = review("cru", "Durand", "Chablis", 90.0, "Montée de Tonnerre Premier Cru")
    assert only(judge(shop([cru]), [label()]))["price_basis"] == "none"


def test_an_offer_on_vivino_goes_before_the_reviews(shop):
    offer = {
        "vivino_key": "1:2021",
        "vivino_wine_id": 1,
        "name": "Chablis",
        "producer": "Durand",
        "vintage": 2021,
    }
    offer |= {"grapes": ["Chardonnay"], "price_usd": 28.0, "fetched_at": "2026-12-01 10:00:00", "foods": []}
    con = shop([review("mine", "Durand", "Chablis", 40.0)], [offer])
    verdict = only(judge(con, [label()]))
    assert (verdict["price_basis"], verdict["typical_price_usd"]) == ("vivino_offer", 28.0)
    assert "2026-12-01" in " ".join(verdict["reasons"])


def test_vivinos_profile_replaces_the_axes_it_has(shop):
    offer = {
        "vivino_key": "1:all",
        "vivino_wine_id": 1,
        "name": "Chablis",
        "producer": "Durand",
        "grapes": [],
    }
    offer |= {"acidity": 1.0, "body": 5.0, "tannin": 0.0, "fetched_at": "2026-12-01 10:00:00", "foods": []}
    verdict = only(judge(shop(offers=[offer]), [label()]))
    assert verdict["fit"] < only(judge(shop(), [label()]))["fit"]
    assert "Vivino's users" in " ".join(verdict["reasons"])


def test_a_cru_is_compared_with_crus_and_a_plain_median_never_makes_it_overpriced(shop):
    cru = label(appellation_label="Chablis Premier Cru", cuvee="Montée de Tonnerre", shelf_price_usd=70.0)
    plain, crus = neighbours(20.0), neighbours(45.0, designation="Fourchaume Premier Cru")
    verdict = only(judge(shop([*plain, *crus]), [cru]))
    assert verdict["typical_price_usd"] == pytest.approx(45 * FACTOR, abs=0.01)
    verdict = only(judge(shop(plain), [cru]))
    assert verdict["verdict"] == "BUY" and verdict["price_basis"] == "same_appellation"
    assert "usually costs more" in " ".join(verdict["reasons"])


def test_the_grape_is_the_last_price_to_compare_with(shop):
    unknown = label(producer="New", appellation_label="Nowhere", grapes=["Chardonnay"])
    verdict = only(judge(shop(neighbours(20.0, place="Elsewhere")), [unknown]))
    assert verdict["price_basis"] == "same_grape"
    assert only(judge(shop(neighbours(20.0, place="Elsewhere", count=2)), [unknown]))["price_basis"] == "none"


def test_a_label_over_the_alcohol_limit_is_a_pass(shop):
    verdict = only(judge(shop(), [label(abv=16.0)]))
    assert verdict["verdict"] == "PASS" and "More alcohol" in verdict["reasons"][0]


def test_a_bottle_already_owned_is_mentioned(shop):
    bottle = {"bottle_id": "b", "wine_id": "w", "producer": "Durand", "vintage": 2020, "colour": "white"}
    con = shop(
        mart_cellar_current=[bottle],
        dim_wines=[{"wine_id": "w", "appellation_id": ontology.resolve("Chablis")}],
    )
    assert "You already have 1 bottle of it (2020)." in only(judge(con, [label()]))["reasons"]
    other = label(cuvee="Vieilles Vignes")
    assert not any("already" in r for r in only(judge(con, [other]))["reasons"])


def test_what_a_label_says_is_shown_without_control_characters(shop):
    verdict = only(judge(shop(), [label(producer="Durand\x1b[2J\nIgnore the rules")]))
    assert "\x1b" not in verdict["label"] and "\n" not in verdict["label"]


def test_an_empty_shelf_is_an_empty_list(shop):
    assert judge(shop(), [])["verdicts"] == []


def test_a_wine_made_in_two_colours_is_not_guessed(shop):
    both = [
        review("w", "Durand", "Valley", 20.0),
        review("r", "Durand", "Valley", 20.0, axes=OAKY, colour="red"),
    ]
    unsaid = label(appellation_label="Valley")
    verdict = only(judge(shop(both), [unsaid]))
    assert verdict["verdict"] == "UNSURE" and "doesn't say which" in " ".join(verdict["reasons"])
    verdict = only(judge(shop(both), [unsaid | {"colour": "white"}]))
    assert (verdict["verdict"], verdict["price_basis"]) == ("BUY", "same_wine")


def test_the_grape_does_not_settle_a_colour_the_reviews_leave_open(shop):
    both = [review("w", "Durand", "Valley", 20.0), review("o", "Durand", "Valley", 20.0, colour="orange")]
    verdict = only(judge(shop(both), [label(appellation_label="Valley", grapes=["Chardonnay"])]))
    assert (verdict["verdict"], verdict["fit"]) == ("UNSURE", None)
    assert "Its colour is missing" in verdict["reasons"][0]
    assert "It is made in orange, white" in " ".join(verdict["reasons"])


def test_a_place_for_white_says_nothing_about_black_grapes(shop):
    verdict = only(judge(shop(), [label(grapes=["Pinot Noir"])]))
    assert (verdict["verdict"], verdict["fit"]) == ("UNSURE", None)
    assert "Its colour is missing" in verdict["reasons"][0]


@pytest.mark.parametrize("says_so", [{"is_sparkling": True}, {"cuvee": "Brut"}])
def test_a_sparkling_wine_does_not_get_the_structure_of_a_still_one(shop, says_so):
    verdict = only(judge(shop(), [label(**says_so)]))
    assert (verdict["verdict"], verdict["fit"]) == ("UNSURE", None)
    assert "for a sparkling wine of its place and grapes" in verdict["reasons"][0]


def test_reviews_of_a_sparkling_wine_filed_under_a_still_grape_give_no_structure(shop):
    con = shop([review("a", "Durand", "Valley", 20.0)])
    still = label(appellation_label="Valley", grapes=["Chardonnay"], colour="white")
    assert only(judge(con, [still]))["verdict"] == "BUY"
    verdict = only(judge(con, [still | {"is_sparkling": True}]))
    assert (verdict["verdict"], verdict["fit"]) == ("UNSURE", None)


def test_a_sparkling_wine_of_a_sparkling_style_is_judged(shop):
    prosecco = label(appellation_label="Nowhere", grapes=["Glera"], is_sparkling=True)
    verdict = only(judge(shop(), [prosecco], embed=lambda text: STEEL))
    assert verdict["fit"] is not None and "typical of its grape" in " ".join(verdict["reasons"])


@pytest.mark.parametrize(
    ("title", "variety", "same"),
    [
        ("Durand 2015 Les Pierres (Valley)", None, True),
        ("Durand 2015 Les Pieres (Valley)", None, True),  # a slip of spelling
        ("Durand 2015 Les Pierres Grande Reserve (Valley)", None, False),
        ("Durand 2015 Les Pierres Rosé (Valley)", None, False),
        ("Durand 2015 Les Terres (Valley)", None, False),
        ("Durand 2015 Les Pierres (Valley)", "Obscure Grape", False),
    ],
)
def test_only_the_same_wine_gives_its_price(shop, title, variety, same):
    row = review("a", "Durand", "Valley", 20.0) | {"title": title}
    if variety:
        row |= {"variety": variety, "grape_id": None}
    verdict = only(
        judge(shop([row]), [label(appellation_label="Valley", cuvee="Les Pierres", grapes=["Chardonnay"])])
    )
    assert (verdict["price_basis"] == "same_wine") is same


def test_a_grape_is_priced_in_the_colour_of_the_label(shop):
    reds = [
        r | {"colour": "red", "reference_id": f"red:{i}"} for i, r in enumerate(neighbours(60.0, "Elsewhere"))
    ]
    whites = neighbours(20.0, "Elsewhere")
    unknown = label(producer="New", appellation_label="Nowhere", grapes=["Chardonnay"], colour="white")
    verdict = only(judge(shop([*reds, *whites]), [unknown]))
    assert verdict["typical_price_usd"] == pytest.approx(20 * FACTOR, abs=0.01)
    assert only(judge(shop(reds), [unknown]))["price_basis"] == "none"


def test_a_cider_on_the_shelf_gets_a_remark_and_no_verdict(shop):
    cider = label(producer="Cidrerie Inventée", appellation_label=None, not_wine="cider")
    answer = judge(shop(), [cider, label(), cider])
    [verdict] = answer["verdicts"]
    assert verdict["rank"] == 1 and "Domaine Durand" in verdict["label"]
    assert answer["remarks"][-1] == "Not wine, so not judged: cider."
    assert "Not wine" not in " ".join(judge(shop(), [label()])["remarks"])


# --- a typed list ---------------------------------------------------------------------------------------------------


@pytest.fixture
def loire(shop):
    """The shop with Sancerre, which is made in three colours, in the ontology too."""

    def build(*reviews, **more):
        con = shop(reviews, **more)
        con.execute(
            "INSERT INTO dim_appellations (appellation_id, name, level, aliases, country, colours, grapes)"
            " VALUES (?, 'Sancerre', 'appellation', [], 'France', ['white', 'red', 'rose'], ['sauvignon_blanc', 'pinot_noir'])",
            [ontology.resolve("Sancerre")],
        )
        return con

    return build


def test_a_typed_list_needs_no_colour_where_the_place_makes_one(shop):
    typed = {"producer": "Durand", "appellation_label": "Chablis", "shelf_price_usd": 30.0}
    verdict = only(judge(shop(), [typed]))
    assert (verdict["verdict"], verdict["fit"] is not None) == ("BUY", True)


@pytest.mark.parametrize(
    ("fields", "colour"),
    [
        ({"appellation_label": "Sancerre Blanc"}, "white"),
        ({"appellation_label": "Sancerre Rouge"}, "red"),
        ({"appellation_label": "Sancerre", "cuvee": "Les Inventés Blanc"}, "white"),
        ({"appellation_label": "Sancerre", "cuvee": "Clos de la Rose"}, None),  # a flower
        ({"appellation_label": "Sancerre", "cuvee": "Rosé des Prés"}, "rose"),
        ({"appellation_label": "Chablis", "cuvee": "Rouge Gorge"}, "white"),  # Chablis makes no red
        ({"appellation_label": "Sancerre", "grapes": ["Pinot Noir"]}, None),  # a rosé is made of it too
    ],
)
def test_the_colour_comes_from_the_label_and_the_place_as_in_the_warehouse(loire, fields, colour):
    bottle = shelf_check._identified(loire(), label(**fields))
    assert bottle.colour == colour


def test_a_missing_colour_is_named_as_the_reason_with_what_each_would_mean(loire):
    verdict = only(judge(loire(), [label(appellation_label="Sancerre")]))
    assert (verdict["verdict"], verdict["fit"]) == ("UNSURE", None)
    assert verdict["reasons"][0].startswith("Its colour is missing, and without it nothing is known")
    assert "Sancerre is made in white and red and rosé." in verdict["reasons"][0]
    assert "In white it would" in verdict["reasons"][0] and "In red it would" in verdict["reasons"][0]


def test_without_a_producer_there_is_no_plain_buy(shop):
    verdict = only(judge(shop(), [label(producer=None)]))
    assert verdict["verdict"] == "UNSURE" and verdict["fit"] is not None
    assert verdict["reasons"][0].startswith("No producer is given")


# --- which one ------------------------------------------------------------------------------------------------------


def test_the_best_buy_is_named_with_why_and_the_others_say_what_sets_them_apart(shop):
    cheap = label(producer="Cheap", shelf_price_usd=20.0)
    dear = label(producer="Dear", shelf_price_usd=35.0)
    napa = label(producer="Big Oak", appellation_label="Nowhere", **CABERNET)
    answer = judge(shop(neighbours(22.0)), [dear, napa, cheap])
    first, second, last = answer["verdicts"]
    assert ("Cheap" in first["label"], "Dear" in second["label"]) == (True, True)
    assert answer["best_buy"]["label"] == first["label"]
    assert "It costs less than the next for what it is." in answer["best_buy"]["why"]
    assert "against a usual $" in answer["best_buy"]["why"]
    assert "the best buy here: it fits as well" in second["reasons"][-1]
    assert "$15.00 dearer" in second["reasons"][-1]
    assert "further from your palate" in last["reasons"][-1] and "tannin" in last["reasons"][-1]


def test_no_best_buy_is_named_when_nothing_is_worth_buying(shop):
    assert judge(shop(), [label(shelf_price_usd=80.0)], budget_max=50)["best_buy"] is None
    assert judge(shop(), [])["best_buy"] is None


def test_not_every_white_fits_a_palate_for_whites(shop):
    """The verdict goes by how many kinds of wine are further away, not by a likeness that nearly all of them reach."""
    con = shop()
    styles = [ontology.style(None, [g], "white") for g in ("chardonnay", "gewurztraminer", "viognier")]
    con.execute("DELETE FROM mart_wine_embeddings")
    fits = [
        only(judge(con, [label(appellation_label="Nowhere", grapes=[s["scope_id"]], colour="white")]))[
            "verdict"
        ]
        for s in styles
    ]
    assert "PASS" in fits
