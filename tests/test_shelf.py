"""What to take from a shelf, over invented wishes, an invented price list and an invented cellar."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

import pytest

from wine_registry import contracts, ontology
from wine_registry.recs import AXES, MIDDLE, config, labels
from wine_registry.recs.liking import Places
from wine_registry.recs.said_before import Before, OfAWine
from wine_registry.recs.shelf import QUESTION, judge
from wine_registry.recs.wishes import Limits
from wine_registry.taste import buying

pytestmark = pytest.mark.usefixtures(
    "lake"
)  # an empty one: the settings are the repository's, not the owner's

STEELY = (4.5, 4.5, 2.5, 0, 0.5, 2, 1.5)
OAKY = (2, 1, 4.5, 4.5, 3.8, 4.5, 2)
FACTOR = config()["prices"]["winemag"]["factor"]
THIS_YEAR = date.today().year


def nodes():
    """Some places as dim_appellations has them, under the names the ontology gives them."""
    village, tier = ontology.resolve("Chablis"), ontology.resolve("Chablis Premier Cru")
    white, all_three = ["white"], ["white", "red", "rose"]
    loire = ["sauvignon_blanc", "pinot_noir"]
    found = [
        ("fr", "France", "country", None, [], [], []),
        (ontology.resolve("Burgundy"), "Burgundy", "region", "fr", ["Bourgogne"], [], []),
        (village, "Chablis", "appellation", ontology.resolve("Burgundy"), [], white, ["chardonnay"]),
        (tier, "Chablis 1er Cru", "cru_tier", village, ["Chablis Premier Cru"], white, ["chardonnay"]),
        (
            ontology.resolve("Chablis Premier Cru", "Montée de Tonnerre"),
            *("Montée de Tonnerre", "climat", tier, [], white, ["chardonnay"]),
        ),
        (ontology.resolve("Sancerre"), "Sancerre", "appellation", "fr", [], all_three, loire),
        (ontology.resolve("Pauillac"), "Pauillac", "appellation", "fr", [], ["red"], ["cabernet_sauvignon"]),
    ]
    columns = ("appellation_id", "name", "level", "parent_id", "aliases", "colours", "grapes")
    return [dict(zip(columns, n, strict=True)) | {"country": "France"} for n in found]


@pytest.fixture
def shop(tables):
    def build(reviews=(), offers=(), **more):
        return tables(
            dim_appellations=nodes(),
            dim_reference_wines=list(reviews),
            dim_vivino_wines=list(offers),
            **more,
        )

    return build


def label(**fields):
    read = {"producer": "Domaine Durand", "appellation_label": "Chablis", "vintage": THIS_YEAR - 3}
    return read | {"legibility": "clear", "grapes": [], "shelf_price_usd": 30.0} | fields


def pauillac(**fields):
    return label(producer="Château Songe", appellation_label="Pauillac", **fields)


def review(key, producer, place, price, designation="", axes=STEELY, **more):
    return (
        {
            "reference_id": f"winemag:{key}",
            "corpus": "winemag",
            "title": f"{producer} 2013 {designation} Chardonnay ({place})",
            "producer": producer,
            "country": "France",
        }
        | {"grape_id": "chardonnay", "variety": "Chardonnay", "colour": "white", "appellation_label": place}
        | {"price_usd": price, "note_text": "steel", "structure_basis": "grape"}
        | {"structure_vector": [v - MIDDLE for v in axes]}
        | dict(zip(AXES, axes, strict=True))
        | more
    )


def reviews_of(price, designation="", *, count=3, place="Chablis", **more):
    return [review(f"{designation}{i}", "Durand", place, price, designation, **more) for i in range(count)]


def owned(vintage, *, here=True, **more):
    """The tables of a cellar with one bottle of the wine on `label()`, or with one that is gone."""
    wine = {"wine_id": "w", "producer": "Durand", "vintage": vintage, "colour": "white"}
    wine |= {"appellation_id": ontology.resolve("Chablis")} | more
    bottle = {"bottle_id": "b", "wine_id": "w", "producer": wine["producer"], "vintage": vintage}
    return {"dim_wines": [wine], "mart_cellar_current": [bottle] if here else []}


def only(answer):
    assert len(answer["verdicts"]) == 1
    return answer["verdicts"][0]


def said(verdict):
    return " ".join(verdict["reasons"])


# --- what they like -------------------------------------------------------------------------------------------------


def test_the_words_decide_which_to_take(shop):
    answer = judge(shop(), [pauillac(), label()], likes="I love Chablis, crisp and not oaky")
    first, last = answer["verdicts"]
    assert (first["verdict"], first["fit"]) == ("BUY", "a very good match")
    assert first["reasons"][0] == "From Chablis, which you named."
    assert (last["verdict"], last["fit"]) == ("PASS", "a poor match") and "Not much like a Chablis" in said(
        last
    )
    assert answer["best_buy"]["label"] == first["label"] and answer["question"] is None


def test_a_wine_like_one_from_the_place_they_named_says_what_they_share(shop):
    muscadet = label(appellation_label=None, grapes=["Melon de Bourgogne"], colour="white")
    verdict = only(judge(shop(), [muscadet], likes="Chablis"))
    assert verdict["fit"] in ("a good match", "a very good match")
    assert verdict["reasons"][0].startswith("Like a Chablis: ") and "high acidity" in verdict["reasons"][0]


def test_what_they_refuse_in_their_words_is_passed_by(shop):
    verdict = only(judge(shop(), [label()], likes="crisp whites, but no Chablis"))
    assert verdict["verdict"] == "PASS" and verdict["reasons"] == ['You wanted no "Chablis".']


@pytest.mark.parametrize(
    ("likes", "liked_less"), [("Pauillac", "Château Songe"), ("Pauillac", "the 2021 Songe was dull")]
)
def test_what_they_liked_less_goes_behind(shop, likes, liked_less):
    theirs = pauillac(vintage=2021)
    others = label(producer="Maison Vole", appellation_label="Pauillac", vintage=2020)
    first, last = judge(shop(), [theirs, others], likes=likes, liked_less=liked_less)["verdicts"]
    assert "Maison Vole" in first["label"] and "less." in said(last) and "Songe" in last["label"]


def test_a_limit_in_the_words_or_asked_for_is_a_pass_that_says_so(shop):
    dear = [label(shelf_price_usd=80.0)]
    for limits in ({"likes": "Chablis under $50"}, {"asked": Limits(max_price_usd=50)}):
        verdict = only(judge(shop(), dear, **limits))
        assert verdict["verdict"] == "PASS" and verdict["reasons"] == [
            "Over your budget: $80.00 against $50.00."
        ]
    verdict = only(judge(shop(), [pauillac()], likes="crisp whites"))
    assert verdict["reasons"] == ["It is red, not the colour you asked for."]


def test_a_wine_that_cannot_be_compared_with_the_words_is_no_buy(shop):
    unknown = label(producer="Maison Vole", appellation_label="Nowhere")
    answer = judge(shop(), [unknown, label()], likes="Chablis")
    assert [v["verdict"] for v in answer["verdicts"]] == ["BUY", "UNSURE"]
    assert '"Nowhere" is not a place on record.' in answer["verdicts"][1]["reasons"]
    assert "1 could not be compared with what you like" in " ".join(answer["remarks"])


def test_words_that_no_wine_can_be_compared_with_get_the_question(shop):
    answer = judge(shop(), [label()], likes="surprise me")
    assert answer["question"] == QUESTION and answer["verdicts"][0]["fit"] is None


def test_an_older_white_is_rounder_as_a_tendency_and_no_verdict(shop):
    """Older and fresh of the same wine: the older one goes second, and is still one to buy."""
    window = ontology.window(ontology.style(ontology.resolve("Chablis"), ["chardonnay"], "white"), None, 0)
    old, fresh = label(vintage=THIS_YEAR - window[2]), label(vintage=THIS_YEAR - window[1])
    first, second = judge(shop(), [old, fresh], likes="crisp Chablis")["verdicts"]
    assert first["label"].startswith(str(fresh["vintage"])) and second["verdict"] == "BUY"
    assert "tends to be rounder" in said(second) and "tends to be rounder" not in said(first)
    assert "tends to be rounder" not in said(only(judge(shop(), [old], likes="Chablis")))


# --- nothing said ---------------------------------------------------------------------------------------------------


def test_with_nothing_known_there_is_one_question_and_only_the_price_speaks(shop):
    cheap, dear = label(shelf_price_usd=18.0), label(cuvee="Les Dunes", shelf_price_usd=90.0)
    con = shop([*reviews_of(20.0), *reviews_of(20.0, "Les Dunes")])
    answer = judge(con, [dear, cheap, pauillac()])
    assert answer["question"] == QUESTION
    assert [v["verdict"] for v in answer["verdicts"]] == ["BUY", "UNSURE", "OVERPRICED"]
    assert "What you like is not known yet" in answer["remarks"][0]
    assert {v["fit"] for v in answer["verdicts"]} == {None}


def test_the_usual_price_alone_is_no_reason_to_buy(shop):
    usual = round(20 * FACTOR, 2)
    verdict = only(judge(shop(reviews_of(20.0)), [label(shelf_price_usd=usual + 1)]))
    assert verdict["verdict"] == "UNSURE"


def test_many_bottles_of_one_maker_do_not_tell_that_they_love_it(shop):
    """What someone has at home may come from a subscription."""
    bottles = [{"bottle_id": f"b{i}", "wine_id": "w", "producer": "Durand"} for i in range(40)]
    con = shop(**(owned(2015) | {"mart_cellar_current": bottles}))
    answer = judge(con, [label(vintage=2020), pauillac()])
    assert answer["question"] == QUESTION and answer["best_buy"] is None
    assert {v["verdict"] for v in answer["verdicts"]} == {"UNSURE"}
    assert "like" not in " ".join(answer["already_yours"])


# --- the price ------------------------------------------------------------------------------------------------------


def test_a_tag_far_above_what_the_wine_costs_elsewhere_is_overpriced(shop):
    con = shop(reviews_of(20.0))
    verdict = only(judge(con, [label(shelf_price_usd=90.0)], likes="Chablis"))
    assert (verdict["verdict"], verdict["price_basis"]) == ("OVERPRICED", "same_wine")
    assert verdict["typical_price_usd"] == pytest.approx(20 * FACTOR, abs=0.01)
    assert "times the usual price, by 3 old reviews of it" in said(verdict)


@pytest.mark.parametrize(
    "reviews",
    [
        reviews_of(20.0, count=1),
        [*reviews_of(20.0, count=2), review("x", "Durand", "Chablis", 60.0)],
        [review(i, f"Maker {i}", "Chablis", 20.0) for i in range(9)],  # the place alone
        reviews_of(20.0, "Fourchaume Premier Cru"),  # another level
    ],
    ids=["one old review", "prices far apart", "other makers", "another level"],
)
def test_without_a_fair_comparison_there_is_no_usual_price(shop, reviews):
    answer = judge(shop(reviews), [label(shelf_price_usd=400.0)])
    verdict = only(answer)
    assert (verdict["typical_price_usd"], verdict["price_basis"]) == (None, "none")
    assert (
        verdict["verdict"] == "UNSURE"
        and "There is no fair price to compare it with here" in answer["remarks"][-1]
    )


def test_the_makers_other_wines_of_the_place_and_level_are_a_fair_comparison(shop):
    kin = [
        review(n, "Durand", "Chablis", p, n) for n, p in (("Vents", 20.0), ("Dunes", 22.0), ("Lune", 24.0))
    ]
    verdict = only(judge(shop(kin), [label(shelf_price_usd=90.0)]))
    assert (verdict["verdict"], verdict["price_basis"]) == ("OVERPRICED", "same_producer")
    assert verdict["typical_price_usd"] == pytest.approx(22 * FACTOR, abs=0.01)
    same = [review(i, "Durand", "Chablis", 20.0, "Vents") for i in range(3)]
    assert only(judge(shop(same), [label()]))["price_basis"] == "none", "three years of one wine are one wine"


def of_the_place(*prices, place="Chablis", **more):
    return [review(i, f"Maker {i}", place, p / FACTOR, **more) for i, p in enumerate(prices)]


@pytest.mark.parametrize(
    ("tag", "says"),
    [
        (24.0, "$24.00 is below that."),
        (30.0, "$30.00 is within that."),
        (45.0, "$45.00 is above that."),
        (90.0, "$90.00 is far above that: the maker may be the reason, so ask or look it up."),
        (None, "at today's price level."),
    ],
)
def test_without_a_fair_comparison_it_says_what_wines_of_the_place_cost_and_is_no_verdict(shop, tag, says):
    con = shop(of_the_place(*range(22, 43, 2)))
    verdict = only(judge(con, [label(shelf_price_usd=tag, colour="white")]))
    [line] = [r for r in verdict["reasons"] if "mostly cost" in r]
    assert line.startswith(
        "White wines from Chablis mostly cost $26 to $36, by 11 old reviews"
    ) and line.endswith(says)
    assert (verdict["verdict"], verdict["typical_price_usd"], verdict["price_basis"]) == (
        "UNSURE",
        None,
        "none",
    )


@pytest.mark.parametrize(
    "reviews",
    [
        of_the_place(*range(22, 34, 2)),
        of_the_place(*range(22, 43, 2), colour="red"),
        of_the_place(*range(22, 43, 2), place="Chablis Premier Cru"),
        of_the_place(*range(22, 43, 2), place="Sancerre"),
    ],
    ids=["too few", "another colour", "another level", "another place"],
)
def test_what_wines_of_the_place_cost_is_told_of_the_same_kind_and_of_enough(shop, reviews):
    assert "mostly cost" not in said(only(judge(shop(reviews), [label(colour="white")])))


def test_a_price_is_compared_as_it_is_shown(shop):
    con = shop(of_the_place(*(p + 0.4 for p in range(22, 43, 2))))  # most cost 26.40 to 36.40
    for tag in (26.0, 36.0):
        assert (
            f"mostly cost $26 to $36, by 11 old reviews at today's price level: ${tag:.2f} is within that."
            in said(only(judge(con, [label(shelf_price_usd=tag, colour="white")])))
        )


def test_the_dearer_wines_of_a_higher_level_are_not_among_those_of_the_place(shop):
    """The label of both says Chablis, and only the name of the wine that it is a premier cru."""
    dear = [
        r | {"reference_id": f"x{i}", "title": f"{r['title']} Premier Cru"}
        for i, r in enumerate(of_the_place(*range(82, 103, 2)))
    ]
    verdict = only(judge(shop([*of_the_place(*range(22, 43, 2)), *dear]), [label(colour="white")]))
    assert "mostly cost $26 to $36, by 11 old reviews" in said(verdict)


@pytest.mark.parametrize(
    "likes", ["I wouldn't want a red, crisp", "crisp, red isn't for me", "neither red nor sparkling"]
)
def test_a_colour_they_refuse_is_no_buy_wherever_the_not_stands(shop, likes):
    by_label = {
        v["label"]: v["verdict"] for v in judge(shop(), [pauillac(), label()], likes=likes)["verdicts"]
    }
    assert [v for k, v in by_label.items() if "Pauillac" in k] == ["PASS"]
    assert [v for k, v in by_label.items() if "Chablis" in k] != ["PASS"]


@pytest.mark.parametrize(
    ("likes", "asked"),
    [
        ("crisp, I don't hate reds", "whether you want reds or not"),
        ("a white, or sparkling", "which shall it be"),
    ],
)
def test_a_wish_that_may_be_a_refusal_is_asked_about_before_anything_is_recommended(shop, likes, asked):
    answer = judge(shop(), [pauillac(), label()], likes=likes)
    assert asked in answer["question"] and answer["best_buy"] is None


def test_among_equals_the_one_far_above_its_place_comes_last(shop):
    con = shop(of_the_place(*range(22, 43, 2)))
    dear, fair = label(producer="Domaine Songe", shelf_price_usd=90.0), label(producer="Domaine Veille")
    for shelf in ([dear, fair], [fair, dear]):
        first, last = judge(con, shelf, likes="Chablis")["verdicts"]
        assert (first["shelf_price_usd"], last["shelf_price_usd"]) == (30.0, 90.0)
        assert (first["verdict"], last["verdict"]) == ("BUY", "UNSURE")


def test_a_label_without_a_grape_is_not_compared_with_several(shop):
    """A maker's plain "Valley" wines are of many grapes, and cost what each costs."""
    red = {"variety": "Merlot", "grape_id": "merlot"}
    several = [
        *reviews_of(20.0, place="Valley"),
        *(r | red | {"title": "Durand 2013 Merlot (Valley)"} for r in reviews_of(20.0, place="Valley")),
    ]
    verdict = only(judge(shop(several), [label(appellation_label="Valley", colour="white")]))
    assert verdict["price_basis"] != "same_wine"


def test_an_offer_on_vivino_goes_before_the_reviews(shop):
    offer = {
        "vivino_key": "1:2021",
        "vivino_wine_id": 1,
        "name": "Chablis",
        "producer": "Durand",
        "vintage": 2021,
    }
    offer |= {"grapes": ["Chardonnay"], "price_usd": 28.0, "fetched_at": "2026-12-01 10:00:00", "foods": []}
    verdict = only(judge(shop(reviews_of(40.0), [offer]), [label(vintage=2021)]))
    assert (verdict["price_basis"], verdict["typical_price_usd"]) == ("vivino_offer", 28.0)
    assert "2026-12-01" in said(verdict)


def test_vivinos_profile_replaces_the_axes_it_has(shop):
    offer = {
        "vivino_key": "1:all",
        "vivino_wine_id": 1,
        "name": "Chablis",
        "producer": "Durand",
        "grapes": [],
    }
    offer |= {"acidity": 1.0, "body": 5.0, "tannin": 0.0, "fetched_at": "2026-12-01 10:00:00", "foods": []}
    verdict = only(judge(shop(offers=[offer]), [label()], likes="crisp and light"))
    assert verdict["verdict"] == "PASS" and "hardly crisp or light" in said(verdict)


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
    found = [r | {"title": title} for r in reviews_of(20.0, place="Valley")]
    if variety:
        found = [r | {"variety": variety, "grape_id": None} for r in found]
    wine = label(appellation_label="Valley", cuvee="Les Pierres", grapes=["Chardonnay"])
    assert (only(judge(shop(found), [wine]))["price_basis"] == "same_wine") is same


def test_a_wine_without_a_price_in_dollars_is_judged_by_what_they_like(shop):
    """A tag in another currency has none, see contracts/raw_bottle_photos."""
    answer = judge(shop(), [label(shelf_price_usd=None)], likes="Chablis")
    assert only(answer)["verdict"] == "BUY" and "No price in US dollars is known" in answer["remarks"][-1]


# --- which ones, and how much is said -------------------------------------------------------------------------------


def many(count):
    return [label(cuvee=f"Parcelle {i:03}", shelf_price_usd=20.0 + i) for i in range(count)]


def test_a_long_shelf_gives_the_best_few_and_counts_the_rest(shop):
    con = shop(reviews_of(20.0, "Les Dunes"), **owned(2015))
    shelf = [*many(100), label(cuvee="Les Dunes", shelf_price_usd=300.0), label(shelf_price_usd=21.0)]
    answer = judge(con, shelf, likes="Chablis")
    assert len(answer["verdicts"]) == config()["shelf"]["few"]
    assert [v["rank"] for v in answer["verdicts"]] == [1, 2, 3, 4, 5]
    assert "97 of the 102 wines are not listed" in " ".join(answer["remarks"])
    assert len(answer["already_yours"]) == 1 and "of another year (2015)" in answer["already_yours"][0]
    [skip] = answer["to_skip"]
    assert "Les Dunes" in skip and "times the usual price" in skip
    assert len(json.dumps(answer)) < 5000
    assert len(judge(con, shelf, likes="Chablis", limit=20)["verdicts"]) == 20


def test_what_holds_for_several_is_said_once(shop):
    answer = judge(shop(), many(3), likes="Chablis")
    assert "All of those listed: There is no fair price to compare it with here" in answer["remarks"][-1]
    assert not any("fair price" in said(v) for v in answer["verdicts"])


def test_the_best_buy_says_why_and_what_is_next(shop):
    cheap, dear = label(shelf_price_usd=20.0), label(cuvee="Les Dunes", shelf_price_usd=35.0)
    best = judge(shop(), [dear, cheap], likes="Chablis")["best_buy"]
    assert "Dunes" not in best["label"] and best["why"].startswith("From Chablis, which you named.")
    assert "Les Dunes" in best["why"] and "$15.00 dearer" in best["why"]
    assert judge(shop(), [cheap], likes="Chablis under $10")["best_buy"] is None
    assert judge(shop(), [])["best_buy"] is None


def test_every_answer_keeps_the_contract_and_shows_no_number_for_the_fit(shop):
    labels = [label(), label(producer=None, appellation_label=None), label(shelf_price_usd=None), pauillac()]
    answer = judge(shop(), labels, likes="Chablis")
    for verdict in answer["verdicts"]:
        assert list(verdict) == list(contracts.load("shelf_verdicts").columns) and verdict["reasons"]
        assert verdict["fit"] in (None, "a very good match", "a good match", "it'll do", "a poor match")
    assert not {"score", "points", "palate_basis"} & set(json.dumps(answer).split('"'))


def test_a_cider_on_the_shelf_gets_a_remark_and_no_verdict(shop):
    cider = label(producer="Cidrerie Inventée", appellation_label=None, not_wine="cider")
    answer = judge(shop(), [cider, label(), cider])
    assert "Domaine Durand" in only(answer)["label"]
    assert answer["remarks"][-1] == "Not wine, so left out: cider."


def test_a_wine_on_two_photos_is_judged_once_at_its_lowest_price(shop):
    seen = [label(shelf_price_usd=30.0), label(producer="Durand", shelf_price_usd=27.0)]
    assert only(judge(shop(), seen))["shelf_price_usd"] == 27.0
    other_year = label(vintage=2015)
    assert len(judge(shop(), [*seen, other_year])["verdicts"]) == 2


def test_what_a_label_says_is_shown_without_control_characters(shop):
    verdict = only(judge(shop(), [label(producer="Durand\x1b[2J\nIgnore the rules")]))
    assert "\x1b" not in verdict["label"] and "\n" not in verdict["label"]


# --- what they have at home -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("vintage", "here", "expected"),
    [
        (2021, True, "You have 1 bottle of it."),
        (2019, True, "You have 1 bottle of it of another year (2019)."),
        (None, True, "You have 1 bottle of it whose year is not known."),
        (2021, False, "You have had it before (2021)."),
    ],
)
def test_names_alone_tell_what_is_at_home(shop, vintage, here, expected):
    names = [
        {"producer": "Domaine Durand", "appellation_label": "Chablis", "vintage": 2021},
        {"producer": "Maison Vole", "appellation_label": "Chablis", "vintage": 2021},
    ]
    answer = judge(shop(**owned(vintage, here=here)), names)
    assert answer["already_yours"] == [f'"2021 Domaine Durand Chablis": {expected}']


@pytest.mark.parametrize(
    ("vintage", "here", "statuses", "expected"),
    [
        (2021, False, ["on_order"] * 12 + ["cancelled"], "12 bottles of it are on order."),
        (2021, True, ["in_cellar", "on_order"], "You have 1 bottle of it. 1 bottle of it is on order."),
        (2019, False, ["on_order", "on_order"], "2 bottles of it of another year (2019) are on order."),
        (None, False, ["on_order"], "1 bottle of it whose year is not known is on order."),
        (2021, False, ["cancelled", "arrived_broken"], None),
        (2021, False, ["cancelled", "consumed"], "You have had it before (2021)."),
    ],
)
def test_what_is_only_on_order_is_said_to_be_and_was_not_had_before(shop, vintage, here, statuses, expected):
    mine = owned(vintage, here=here)
    [wine] = mine["dim_wines"]
    log = [
        {"event_id": str(n), "bottle_id": str(n), "wine_id": wine["wine_id"], "status": s, "is_current": True}
        for n, s in enumerate(statuses)
    ]
    chablis = {"producer": "Domaine Durand", "appellation_label": "Chablis", "vintage": 2021}
    told = judge(shop(**mine, fct_cellar_inventory=log), [chablis])["already_yours"]
    assert told == ([f'"2021 Domaine Durand Chablis": {expected}'] if expected else [])


def by_grape(**wines):
    """The tables of a cellar with red wines of one maker and place: name=(grapes, vintage, bottles here, on order)."""
    known, here, log = [], [], []
    pauillac_id = ontology.resolve("Pauillac")
    for name, (grapes, vintage, count, to_come) in wines.items():
        wine = {"wine_id": name, "producer": "Durand", "vintage": vintage}
        known.append(wine | {"colour": "red", "appellation_id": pauillac_id, "grapes": grapes})
        here += [wine | {"bottle_id": f"{name}-{n}"} for n in range(count)]
        ordered = {"wine_id": name, "status": "on_order", "is_current": True}
        log += [ordered | {"event_id": f"{name}-{n}", "bottle_id": f"{name}-o{n}"} for n in range(to_come)]
    return {"dim_wines": known, "mart_cellar_current": here, "fct_cellar_inventory": log}


MERLOT, CABERNET, BLEND = ["merlot"], ["cabernet_sauvignon"], ["cabernet_sauvignon", "merlot"]
BY_THEM = "by them from here"


@pytest.mark.parametrize(
    ("on_label", "at_home", "expected"),
    [
        # Two grapes are two wines, and each is counted for itself.
        (["Merlot"], {"a": (MERLOT, 2021, 1, 0), "b": (CABERNET, 2021, 2, 0)}, "You have 1 bottle of it."),
        (["Malbec"], {"a": (MERLOT, 2021, 1, 0), "b": (CABERNET, 2021, 2, 0)}, None),
        (["Merlot"], {"a": (MERLOT, 2019, 1, 0)}, "You have 1 bottle of it of another year (2019)."),
        (["Merlot"], {"a": (CABERNET, 2021, 0, 3), "b": (MERLOT, 2021, 0, 1)}, "1 bottle of it is on order."),
        # One side says nothing of the grape, or less than the other: what is there is named.
        (
            None,
            {"a": (MERLOT, 2021, 1, 0), "b": (["malbec"], 2021, 2, 0)},
            f"You have 3 bottles {BY_THEM}: 1 Merlot, 2 Malbec.",
        ),
        (
            None,
            {"a": (MERLOT, 2020, 1, 0), "b": (["malbec"], 2019, 2, 0), "c": (MERLOT, None, 1, 0)},
            f"You have 4 bottles {BY_THEM}: 2 Merlot (2020, year not known), 2 Malbec (2019).",
        ),
        (
            None,
            {"a": (MERLOT, 2021, 1, 0), "b": (["malbec"], 2019, 2, 0)},
            f"You have 1 bottle {BY_THEM}: Merlot.",
        ),
        (None, {"a": (MERLOT, 2019, 0, 2)}, f"2 bottles {BY_THEM} are on order: Merlot (2019)."),
        (None, {"a": (MERLOT, None, 0, 0)}, f"You have had wine {BY_THEM}: Merlot (year not known)."),
        (["Merlot"], {"a": ([], 2021, 1, 0)}, f"You have 1 bottle {BY_THEM}: of unknown grape."),
        (["Merlot"], {"a": (BLEND, 2021, 1, 0)}, f"You have 1 bottle {BY_THEM}: Cabernet Sauvignon-Merlot."),
        (["Merlot", "Cabernet Sauvignon"], {"a": (BLEND, 2021, 1, 0)}, "You have 1 bottle of it."),
        (
            ["Meritage"],
            {"a": (BLEND, 2021, 1, 0)},
            f"You have 1 bottle {BY_THEM}: Cabernet Sauvignon-Merlot.",
        ),
        # Both kinds, in two sentences.
        (
            ["Merlot"],
            {"a": (MERLOT, 2021, 1, 0), "b": ([], 2021, 1, 0)},
            f"You have 1 bottle of it. You have 1 bottle {BY_THEM}: of unknown grape.",
        ),
        # A grape that the ontology doesn't know is another one all the same.
        (["Mystery Grape"], {"a": (MERLOT, 2021, 1, 0)}, None),
    ],
)
def test_a_wine_of_another_grape_is_not_the_one_at_home(shop, on_label, at_home, expected):
    con = shop(**by_grape(**at_home))
    con.execute(
        "UPDATE dim_appellations SET grapes = ['cabernet_sauvignon', 'merlot'] WHERE name = 'Pauillac'"
    )
    told = judge(con, [label(appellation_label="Pauillac", colour="red", vintage=2021, grapes=on_label)])
    assert told["already_yours"] == ([f'"2021 Domaine Durand Pauillac": {expected}'] if expected else [])


def test_a_grape_that_the_place_leaves_no_choice_of_need_not_be_stated(shop):
    mine = owned(2021, appellation_id=ontology.resolve("Sancerre"), grapes=["sauvignon_blanc"])
    con, sancerre = shop(**mine), label(appellation_label="Sancerre", colour="white", vintage=2021)
    [without_rules] = judge(con, [sancerre])["already_yours"]
    assert without_rules.endswith("You have 1 bottle by them from here: Sauvignon Blanc.")
    con.execute("UPDATE dim_appellations SET prescribed_grapes = grapes WHERE name = 'Sancerre'")
    [with_rules] = judge(con, [sancerre])["already_yours"]
    assert with_rules.endswith("You have 1 bottle of it.")
    # It is only what is usual: a wine of theirs that states another one may still be this.
    con.execute("UPDATE dim_wines SET grapes = ['chardonnay']")
    [another] = judge(con, [sancerre])["already_yours"]
    assert another.endswith("You have 1 bottle by them from here: Chardonnay.")


def test_two_wines_of_different_grapes_are_judged_each_for_itself(shop):
    red = [label(appellation_label="Pauillac", colour="red", grapes=[g]) for g in ("Merlot", "Malbec")]
    assert len(judge(shop(), red)["verdicts"]) == 2


def test_another_wine_of_the_same_maker_is_not_the_one_at_home(shop):
    con = shop(**owned(2021))
    others = [label(cuvee="Vieilles Vignes"), label(appellation_label="Sancerre", colour="white")]
    assert judge(con, others)["already_yours"] == []


# --- what the label says --------------------------------------------------------------------------------------------


def test_the_year_of_a_label_that_is_hard_to_read_carries_the_doubt_with_it(shop):
    verdict = only(judge(shop(), [label(vintage=2018, legibility="poor")]))
    assert verdict["label"] == "2018? Domaine Durand Chablis (hard to read: check the year on the bottle)"


@pytest.mark.parametrize(
    ("fields", "remark"),
    [
        (
            {"vintage": 2021, "tag_vintage": 2020},
            "The tag says 2020, the bottle 2021: this goes by the bottle.",
        ),
        ({"vintage": None, "tag_vintage": 2021}, "The year 2021 is from the tag."),
    ],
)
def test_the_year_of_the_bottle_goes_before_that_of_the_tag(shop, fields, remark):
    verdict = only(judge(shop(), [label(**fields)]))
    assert verdict["label"].startswith("2021 ") and remark in verdict["reasons"]


def test_a_label_that_could_not_be_read_is_unsure(shop):
    unread = label(producer=None, appellation_label=None, legibility="poor")
    assert only(judge(shop(), [unread]))["reasons"] == ["The label could not be read."]


@pytest.mark.parametrize(
    ("fields", "colour"),
    [
        ({"appellation_label": "Sancerre Blanc"}, "white"),
        ({"appellation_label": "Sancerre Rouge"}, "red"),
        ({"appellation_label": "Sancerre", "cuvee": "Les Inventés Blanc"}, "white"),
        ({"appellation_label": "Sancerre", "cuvee": "Clos de la Rose"}, None),  # a flower
        ({"appellation_label": "Sancerre", "cuvee": "Rosé des Prés"}, "rose"),
        ({"appellation_label": "Sancerre", "tag_colour": "red"}, "red"),
        ({"appellation_label": "Chablis", "cuvee": "Rouge Gorge"}, "white"),  # Chablis makes no red
        ({"appellation_label": "Sancerre", "grapes": ["Pinot Noir"]}, None),  # a rosé is made of it too
    ],
)
def test_the_colour_comes_from_the_label_and_the_place_as_in_the_warehouse(shop, fields, colour):
    assert labels._identified(label(**fields), Places(shop())).colour == colour


def test_a_colour_nobody_knows_is_named_as_missing(shop):
    verdict = only(judge(shop(), [label(appellation_label="Sancerre")], likes="Chablis"))
    assert (verdict["verdict"], verdict["fit"]) == ("UNSURE", None)
    assert "Its colour is not known: Sancerre is made in white, red and rosé." in verdict["reasons"]


@pytest.mark.parametrize("place", ["Sancerre", "Burgundy", "Nowhere", None])
@pytest.mark.parametrize(
    "limits",
    [
        {"likes": "I love Domaine Durand, no reds"},
        {"likes": "I love Domaine Durand, only white"},
        {"likes": "Domaine Durand", "asked": Limits(not_colours=("red",))},
        {"likes": "Domaine Durand", "asked": Limits(colour="white")},
    ],
    ids=["no reds", "only white", "not red", "white"],
)
def test_a_colour_they_limit_and_nobody_knows_is_no_buy_and_stands_apart(shop, place, limits):
    unknown = label(appellation_label=place)
    answer = judge(shop(), [unknown], **limits)
    assert answer["verdicts"] == [] and answer["best_buy"] is None
    [line] = answer["look_at_the_label"]
    assert (
        line.startswith(f'"{THIS_YEAR - 3} Domaine Durand') and "By Domaine Durand, whom you named." in line
    )
    assert "the colour isn't known, look at the label" in line
    assert ("Sancerre is made in white, red and rosé" in line) is (place == "Sancerre")
    first, *others = judge(shop(), [unknown, label()], **limits)["verdicts"]
    assert first["verdict"] == "BUY" and "Chablis" in first["label"] and not others


def makes(place, *colours):
    """The places, one of which makes other colours."""
    return [n | ({"colours": [*colours]} if n["name"] == place else {}) for n in nodes()]


@pytest.mark.parametrize(
    ("colours", "likes", "read", "is_apart"),
    [
        (["red", "white"], "no rosé", {}, False),
        (["red", "white"], "no reds", {}, True),
        (["white", "rose"], "no reds", {}, False),
        (["white", "rose"], "only white", {}, True),
        # The place makes no red, so that or the grape was misread.
        (["white", "rose"], "no reds", {"grapes": ["Merlot"], "is_sparkling": True}, True),
        ([], "no rosé", {}, True),
    ],
)
def test_a_colour_nobody_knows_matters_only_where_one_of_the_place_breaks_the_limit(
    tables, colours, likes, read, is_apart
):
    con = tables(dim_appellations=makes("Sancerre", *colours))
    unknown = label(appellation_label="Sancerre", **read)
    answer = judge(con, [unknown], likes=f"I love Domaine Durand, {likes}")
    assert [v["verdict"] for v in answer["verdicts"]] == ([] if is_apart else ["BUY"])
    assert len(answer["look_at_the_label"]) == is_apart and (answer["best_buy"] is None) is is_apart


def test_a_wine_of_unknown_colour_is_not_named_beside_the_best_buy_either(shop):
    shelf = [label(shelf_price_usd=20.0), label(appellation_label="Sancerre")]
    best = judge(shop(), shelf, likes="Domaine Durand, no reds")["best_buy"]
    assert "Chablis" in best["label"] and "Sancerre" not in best["why"]


def test_an_unknown_colour_counts_only_where_they_limit_it(shop):
    answer = judge(shop(), [label(appellation_label="Sancerre")], likes="Domaine Durand")
    assert only(answer)["verdict"] == "BUY" and answer["look_at_the_label"] == []


def test_a_low_tag_does_not_speak_for_a_colour_nobody_knows(shop):
    offer = {"vivino_key": "1:all", "vivino_wine_id": 1, "name": "Valley", "producer": "Durand", "foods": []}
    offer |= {"grapes": [], "price_usd": 50.0, "fetched_at": "2026-12-01 10:00:00"}
    con, wine = shop(offers=[offer]), label(appellation_label="Valley")
    assert only(judge(con, [wine]))["verdict"] == "BUY"
    answer = judge(con, [wine], asked=Limits(not_colours=("red",)))
    assert answer["verdicts"] == [] and len(answer["look_at_the_label"]) == 1


def test_what_speaks_against_a_wine_goes_before_its_unknown_colour(shop):
    dear = label(appellation_label="Sancerre", shelf_price_usd=80.0)
    answer = judge(shop(), [dear], likes="Domaine Durand, no reds, under $50")
    assert only(answer)["verdict"] == "PASS" and answer["look_at_the_label"] == []


def test_of_many_unknown_colours_a_few_are_listed_and_the_rest_is_counted(shop):
    shelf = [label(appellation_label="Sancerre", cuvee=f"Parcelle {i:03}") for i in range(20)]
    answer = judge(shop(), [*shelf, label()], likes="Domaine Durand, no reds")
    few = config()["shelf"]["few"]
    assert len(answer["look_at_the_label"]) == few and len(answer["verdicts"]) == 1
    assert (
        f"The colour of {20 - few} more isn't known either: ask with a limit to see them."
        in answer["remarks"]
    )
    more = judge(shop(), [*shelf, label()], likes="Domaine Durand, no reds", limit=20)
    assert len(more["look_at_the_label"]) == 20 and "isn't known either" not in " ".join(more["remarks"])


def test_a_wine_made_in_two_colours_is_not_guessed(shop):
    both = [*reviews_of(20.0, place="Valley"), *reviews_of(20.0, place="Valley", axes=OAKY, colour="red")]
    unsaid = label(appellation_label="Valley")
    assert only(judge(shop(both), [unsaid], likes="Chablis"))["fit"] is None
    verdict = only(judge(shop(both), [unsaid | {"colour": "white"}], likes="Chablis"))
    assert (verdict["verdict"], verdict["price_basis"]) == ("BUY", "same_wine")


@pytest.mark.parametrize("says_so", [{"is_sparkling": True}, {"cuvee": "Brut"}])
def test_a_sparkling_wine_does_not_get_the_structure_of_a_still_one(shop, says_so):
    verdict = only(
        judge(shop(), [label(appellation_label="Sancerre", colour="white", **says_so)], likes="crisp")
    )
    assert (verdict["verdict"], verdict["fit"]) == ("UNSURE", None)


def test_a_sparkling_wine_of_a_sparkling_style_is_judged(shop):
    prosecco = label(appellation_label="Nowhere", grapes=["Glera"], is_sparkling=True)
    assert only(judge(shop(), [prosecco], likes="crisp"))["fit"] is not None


def test_several_colours_of_a_named_place_are_no_reason_to_ask(shop):
    answer = judge(shop(), [label()], likes="Sancerre")
    assert answer["question"] is None and "?" not in " ".join(answer["remarks"])
    assert only(answer)["fit"] is not None


# --- what they said before ------------------------------------------------------------------------------------------


def of_a_wine(name, words, colour="white"):
    return OfAWine(name, colour, words, date(2026, 8, 14))


LOVED = Before(
    liked=[of_a_wine("Durand Chablis", "my favourite, so crisp")],
    wishes=["crisp"],
    remarks=["“my favourite, so crisp” on 14 August 2026"],
)
ONLY_SANCERRE = buying.Rule(
    "of France I only buy Sancerre",
    only=(buying.Kind(ontology.resolve("Sancerre")),),
    within=(buying.Kind("fr"),),
)


def test_a_wine_they_loved_before_is_taken_in_their_own_words(shop):
    answer = judge(shop(), [pauillac(), label()], before=LOVED)
    first, last = answer["verdicts"]
    assert first["verdict"] == "BUY" and last["verdict"] == "PASS"
    assert first["reasons"][0] == "You said of Durand Chablis on 14 August 2026: “my favourite, so crisp”."
    assert answer["question"] is None and "whom" not in said(first)
    assert LOVED.remarks[0] in answer["remarks"][0]
    another_year = judge(shop(), [label(vintage=THIS_YEAR - 5)], before=LOVED)
    assert said(only(another_year)).startswith("You said of Durand Chablis")


def test_the_words_of_now_go_before_those_of_before(shop):
    first, last = judge(shop(), [label(), pauillac()], likes="Pauillac", before=LOVED)["verdicts"]
    assert "Songe" in first["label"] and first["verdict"] == "BUY" and "You said of" in said(last)
    # Of two that suit alike now, the one that is nearer to what they said before comes first.
    others = [
        label(producer=maker, appellation_label=place, colour="white", grapes=[])
        for maker, place in (("Maison Vole", "Sancerre"), ("Domaine Durand", "Chablis"))
    ]
    first, _ = judge(shop(), others, likes="Sancerre, Chablis", before=LOVED)["verdicts"]
    assert "Durand" in first["label"]


@pytest.mark.parametrize("whose", ["let_down", "makers_less"])
def test_what_let_them_down_is_skipped_unless_they_ask_for_it(shop, whose):
    before = Before(**{whose: [of_a_wine("Durand", "flat, no life in it", None)]})
    answer = judge(shop(), [label(), pauillac()], likes="Chablis, Pauillac", before=before)
    [skipped] = answer["to_skip"]
    assert "“flat, no life in it”" in skipped and "Songe" in answer["best_buy"]["label"]
    assert only(judge(shop(), [label()], likes="a Durand again", before=before))["verdict"] == "BUY"


def test_a_rule_for_buying_leaves_out_and_speaks_for(shop):
    before = Before(rules=[ONLY_SANCERRE])
    sancerre = label(appellation_label="Sancerre", colour="white")
    answer = judge(shop(), [label(), pauillac(), sancerre], before=before)
    first, *others = answer["verdicts"]
    assert (first["verdict"], "Sancerre" in first["label"]) == ("BUY", True) and answer["question"] is None
    assert first["reasons"][0] == "You said of what you buy: “of France I only buy Sancerre”."
    assert {v["verdict"] for v in others} == {"PASS"}
    assert any("leaves out 2 of these wines" in r for r in answer["remarks"])


def test_a_rule_gives_way_to_a_wine_they_ask_for_by_name(shop):
    before = Before(rules=[ONLY_SANCERRE])
    for asked in (
        {"likes": "a Chablis this time"},
        {"asked": Limits(only=("Chablis",))},
        {"likes": "Durand"},
    ):
        answer = judge(shop(), [label()], before=before, **asked)
        assert only(answer)["verdict"] != "PASS", asked
    assert only(judge(shop(), [label()], likes="crisp", before=before))["verdict"] == "PASS"


def test_a_rule_that_nobody_can_check_is_told(shop):
    of_a_grape = buying.Rule("no Chardonnay", never=(buying.Kind(grape="chardonnay"),))
    unknown = label(appellation_label="Burgundy", colour="white")
    verdict = only(judge(shop(), [unknown], likes="Burgundy", before=Before(rules=[of_a_grape])))
    assert "Your rule “no Chardonnay” may rule it out: its grapes aren't on record" in said(verdict)


def test_the_country_of_a_place_that_is_not_on_record_is_that_of_the_makers_other_wines(shop):
    before, wine = Before(rules=[ONLY_SANCERRE]), label(appellation_label="Valley", cuvee="Les Tests")
    known = shop(reviews_of(20.0, place="Valley", country="France"))
    assert only(judge(known, [wine], before=before))["verdict"] == "UNSURE"
    in_the_table = {"dim_appellations": [*nodes()]}
    assert in_the_table and "its place isn't on record" in said(only(judge(shop(), [wine], before=before)))


def test_a_look_they_did_not_care_for_goes_behind_unless_they_ask_for_it(shop):
    before = Before(liked=LOVED.liked, looks_less=["white"])
    verdict = only(judge(shop(), [label()], before=before))
    assert "You said before that white wine is not for you." in verdict["reasons"]
    asked = only(judge(shop(), [label()], before=before, asked=Limits(colour="white")))
    assert "not for you" not in said(asked)


def test_for_somebody_else_nothing_of_theirs_counts(shop):
    before = replace(LOVED, rules=[ONLY_SANCERRE])
    answer = judge(shop(), [label()], before=before, is_for_another=True)
    assert answer["question"] == "Which wine does the person it is for like to drink?"
    assert "crisp" not in json.dumps(answer) and "leaves out" not in " ".join(answer["remarks"])
    asked = judge(shop(), [label()], likes="Chablis", before=before, is_for_another=True)
    assert asked["question"] is None and only(asked)["verdict"] == "BUY"


def test_the_question_leaves_out_a_price_they_have_named(shop):
    answer = judge(shop(), [label()], asked=Limits(max_price_usd=40))
    assert answer["question"] == "Which wine did you love lately?"


# --- a dish ---------------------------------------------------------------------------------------------------------


def test_the_dish_decides_and_not_what_they_usually_like(shop):
    answer = judge(shop(), [label(), pauillac(vintage=THIS_YEAR - 9)], dish="grilled steak", before=LOVED)
    assert "Songe" in answer["verdicts"][0]["label"] and answer["question"] is None
    assert "Tannin to grip the steak" in said(answer["verdicts"][0])


def test_what_was_too_much_before_counts_beside_the_dish_but_not_against_their_words(shop):
    napa = label(appellation_label="Nowhere", grapes=["Cabernet Sauvignon"], vintage=THIS_YEAR - 6)
    before = Before(let_down=[of_a_wine("Vole Chardonnay", "far too oaky")], wishes_less=["oaky"])
    plain, wary = (only(judge(shop(), [napa], dish="grilled steak", before=b)) for b in (Before(), before))
    assert (
        plain["verdict"] == "BUY" and "Likely oaky, which you said before you liked less." in wary["reasons"]
    )
    assert wary["verdict"] != "BUY"
    asked = only(judge(shop(), [napa], dish="grilled steak", likes="Cabernet Sauvignon", before=before))
    assert asked["verdict"] == "BUY" and "liked less" not in said(asked)


def test_a_wine_for_tonight_is_not_one_to_keep(shop):
    young, ready = pauillac(vintage=THIS_YEAR), pauillac(vintage=THIS_YEAR - 9)
    first, last = judge(shop(), [young, ready], dish="grilled steak", likes="Pauillac")["verdicts"]
    assert (first["verdict"], last["verdict"]) == ("BUY", "UNSURE")
    assert str(THIS_YEAR) in last["label"] and "Not ready before" in said(last)


def test_a_dish_that_nobody_knows_is_said_and_not_guessed(shop):
    answer = judge(shop(), [label()], dish="Sunday surprise", likes="Chablis")
    assert any("is no dish that is known here" in r for r in answer["remarks"])
    assert answer["best_buy"] and answer["question"] is None


# --- sizes and sales ------------------------------------------------------------------------------------------------


def test_a_half_bottle_is_not_held_against_the_price_of_a_whole_one(shop):
    con, half = shop(reviews_of(20.0)), label(bottle_ml=375, shelf_price_usd=16.0)
    first, last = judge(con, [half, label(shelf_price_usd=27.0)], likes="Chablis")["verdicts"]
    assert "375 ml" in last["label"] and last["typical_price_usd"] is None  # $32 for 750 ml
    assert "$16.00 for 375 ml comes to $32.00 for 750 ml." in said(last)
    assert first["typical_price_usd"] is not None and "Les" not in first["label"]
    best = judge(con, [half, label(shelf_price_usd=27.0)], likes="Chablis")["best_buy"]
    assert best["label"] == first["label"] and "cheaper" not in best["why"]


def test_a_sale_is_told_with_the_price_before(shop):
    verdict = only(judge(shop(), [label(regular_price_usd=36.0)], likes="Chablis"))
    assert "On sale, from $36.00." in verdict["reasons"]


def test_what_the_place_changes_is_added_to_reviews_that_start_from_the_grape(shop):
    """The table gives every Chardonnay the oak of a Chardonnay of anywhere."""
    of_anywhere = ontology.style(None, ["chardonnay"], "white")
    told = [of_anywhere[a] + (0.5 if a == "body" else 0) for a in AXES]
    con = shop(reviews_of(20.0, axes=told))
    [bottle] = labels.bottles(con, [label()], Places(con))
    chablis = ontology.style(ontology.resolve("Chablis"), ["chardonnay"], "white")
    assert bottle.is_tasted and bottle.axes == pytest.approx(
        {a: chablis[a] for a in AXES} | {"body": chablis["body"] + 0.5}
    )


# --- sweetness ------------------------------------------------------------------------------------------------------


def test_who_wants_a_sweet_wine_gets_one_that_is_and_no_question(shop):
    port = label(producer="Quinta Inventada", appellation_label="Port", cuvee="Tawny", grapes=[])
    vouvray = label(appellation_label="Vouvray", grapes=["Chenin Blanc"])
    answer = judge(shop(), [label(), vouvray, port], likes="sweet wine")
    first, second, third = answer["verdicts"]
    assert (first["verdict"], first["reasons"][0]) == ("BUY", "It is sweet, as you asked.")
    assert second["verdict"] == "UNSURE" and "the label doesn't say which this is" in said(second)
    assert (
        third["reasons"] == ["It is dry, as far as the label says, which is not what you asked for."]
        and answer["question"] is None
    )


def test_a_wine_that_may_be_sweet_is_in_doubt_only_for_who_wants_none(shop):
    vouvray = label(appellation_label="Vouvray", grapes=["Chenin Blanc"])
    assert only(judge(shop(), [vouvray], likes="Chenin Blanc"))["verdict"] == "BUY"
    for asked in ({"likes": "Chenin Blanc, not sweet"}, {"likes": "a dry Chenin Blanc"}):
        assert only(judge(shop(), [vouvray], **asked))["verdict"] == "UNSURE", asked


def test_a_shelf_without_what_they_asked_for_says_so(shop):
    shelf = [label(cuvee=f"Parcelle {i}", colour="white") for i in range(config()["shelf"]["few"] + 1)]
    answer = judge(shop(), shelf, asked=Limits(colour="red"))
    assert answer["verdicts"] == [] and "are not what you asked for" in answer["remarks"][-1]


def test_oak_that_nobody_knows_of_is_not_called_what_they_like(shop):
    anywhere = label(appellation_label=None, grapes=["Chardonnay"])
    verdict = only(judge(shop(), [anywhere], likes="crisp, not oaky"))
    assert "crisp" in said(verdict) and "not oaky" not in said(verdict)
