"""What to take from a shelf, over invented wishes, an invented price list and an invented cellar."""

from __future__ import annotations

import json
from datetime import date
from itertools import permutations

import pytest

from wine_registry import contracts, ontology
from wine_registry.recs import AXES, MIDDLE, config, labels
from wine_registry.recs.liking import Places
from wine_registry.recs.shelf import QUESTION, judge
from wine_registry.recs.wishes import Limits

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
    *others, theirs = answer["already_yours"]
    assert theirs.endswith("You have 1 bottle of it of another year (2015).")
    assert len(others) == config()["shelf"]["few"] and all("maybe another wine" in line for line in others)
    assert "96 more may be wines you have" in " ".join(answer["remarks"])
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


def cellar(**wines):
    """The tables of a cellar with wines of one maker: name=(what is on record of it, bottles here, on order)."""
    known, here, log, queue = [], [], [], []
    for name, (stated, count, to_come) in wines.items():
        wine = {
            "wine_id": name,
            "display_name": f"The {name}",
            "producer": "Durand",
            "vintage": 2021,
        } | stated
        unknown = wine.pop("unknown_grapes", [])
        if place := wine.get("appellation_label"):
            wine["appellation_id"] = ontology.resolve(place, wine.get("cuvee"))
        known.append(wine)
        bottle = {"wine_id": name, "unknown_grapes": unknown}
        here += [bottle | {"bottle_id": f"{name}-{n}"} for n in range(count)]
        ordered = {"wine_id": name, "status": "on_order", "is_current": True}
        log += [ordered | {"event_id": f"{name}-{n}", "bottle_id": f"{name}-o{n}"} for n in range(to_come)]
        queue += [{"wine_id": name, "kind": "unknown_grape"}] if unknown else []
    return {
        "dim_wines": known,
        "mart_cellar_current": here,
        "fct_cellar_inventory": log,
        "mart_review_queue": queue,
    }


def told_of(con, **fields):
    """What is said about a label of theirs with nothing on it but a year and these fields."""
    read = {"producer": "Domaine Durand", "vintage": 2021, "grapes": []} | fields
    told = judge(con, [read])["already_yours"]
    return told[0].split('": ', 1)[1] if told else None


PAUILLAC = {"appellation_label": "Pauillac", "colour": "red"}
MERLOT, MALBEC = ({"grapes": [grape]} | PAUILLAC for grape in ("merlot", "malbec"))
BLEND = {"grapes": ["cabernet_sauvignon", "merlot"]} | PAUILLAC
BY_THEM = "by them from here"


@pytest.mark.parametrize(
    ("on_label", "at_home", "expected"),
    [
        # Two grapes are two wines, and each is counted for itself.
        (["Merlot"], {"a": (MERLOT, 3, 0), "b": (MALBEC, 5, 0)}, "You have 3 bottles of it."),
        (["Tannat"], {"a": (MERLOT, 3, 0), "b": (MALBEC, 5, 0)}, None),
        (
            ["Merlot"],
            {"a": (MERLOT | {"vintage": 2019}, 4, 0)},
            "You have 4 bottles of it of another year (2019).",
        ),
        (["Merlot"], {"a": (MALBEC, 0, 3), "b": (MERLOT, 0, 7)}, "7 bottles of it are on order."),
        (["Merlot", "Cabernet Sauvignon"], {"a": (BLEND, 3, 0)}, "You have 3 bottles of it."),
        # The label names none: it may be any of them, and each is told with what tells it from the others.
        (
            [],
            {"a": (MERLOT, 3, 0), "b": (MALBEC, 5, 0)},
            f"You have 8 bottles {BY_THEM}: 3 Merlot, 5 Malbec.",
        ),
        (
            [],
            {"a": (MERLOT, 3, 0), "b": (MALBEC | {"vintage": 2019}, 5, 0)},
            f"You have 8 bottles {BY_THEM}: 3 Merlot, 5 Malbec (2019).",
        ),
        (
            [],
            {
                "a": (MERLOT | {"vintage": 2020}, 3, 0),
                "b": (MALBEC | {"vintage": 2019}, 5, 0),
                "c": (MERLOT | {"vintage": None}, 1, 0),
            },
            f"You have 9 bottles {BY_THEM}: 4 Merlot (2020, year not known), 5 Malbec (2019).",
        ),
        (
            [],
            {"a": (MERLOT, 0, 0), "b": (MALBEC, 0, 0)},
            f"You have had wine {BY_THEM}: Merlot, Malbec.",
        ),
        # Only one wine at home fits, so it is probably that.
        (
            [],
            {"a": (MERLOT, 3, 0)},
            "You have 3 bottles of what is probably this wine: the label gives no grape, yours is Merlot.",
        ),
        (
            [],
            {"a": (MERLOT | {"vintage": 2019}, 0, 4)},
            "4 bottles of what is probably this wine of another year (2019) are on order:"
            " the label gives no grape, yours is Merlot.",
        ),
        (
            [],
            {"a": (MERLOT | {"vintage": 2019}, 0, 0)},
            "You have had what is probably this wine (2019): the label gives no grape, yours is Merlot.",
        ),
        (
            ["Merlot"],
            {"a": (PAUILLAC, 3, 0)},
            "You have 3 bottles of what is probably this wine:"
            " the label says Merlot, and the grape of yours is not on record.",
        ),
        # Not when another one that they had fits as well.
        (
            [],
            {"a": (MERLOT, 3, 0), "b": (MALBEC, 0, 0)},
            f"You have 3 bottles {BY_THEM}, maybe another wine: the label gives no grape, yours is Merlot.",
        ),
        # One says a part of what the other says.
        (
            ["Merlot"],
            {"a": (BLEND, 3, 0)},
            f"You have 3 bottles {BY_THEM}, maybe another wine:"
            " the label says Merlot, yours is Cabernet Sauvignon-Merlot.",
        ),
        (
            ["Meritage"],
            {"a": (BLEND, 3, 0)},
            f"You have 3 bottles {BY_THEM}, maybe another wine:"
            " the label says Meritage, yours is Cabernet Sauvignon-Merlot.",
        ),
        (
            ["Merlot"],
            {"a": (MERLOT, 3, 0), "b": (PAUILLAC, 4, 0)},
            f"You have 7 bottles {BY_THEM}: 3 Merlot, 4 of unknown grape; the label says Merlot.",
        ),
        # What is surely it is told too when it is gone.
        (
            ["Merlot"],
            {"a": (MERLOT | {"vintage": 2016}, 0, 0), "b": (PAUILLAC, 4, 0)},
            "You have 4 bottles of what is probably this wine: the label says Merlot, and the grape of yours is not"
            " on record. You have had it before (2016).",
        ),
        # A name that the ontology doesn't know is neither another grape nor none.
        (
            ["Mystery Grape"],
            {"a": (MERLOT, 3, 0)},
            f'You have 3 bottles {BY_THEM}, maybe another wine: the label says "Mystery Grape", yours is Merlot.',
        ),
        (
            ["Mystery Grape"],
            {"a": (MERLOT, 3, 0), "b": (MALBEC, 4, 0)},
            f'You have 7 bottles {BY_THEM}: 3 Merlot, 4 Malbec; the label says "Mystery Grape".',
        ),
        (
            ["Merlott Noir"],
            {"a": (MERLOT, 3, 0)},
            "You have 3 bottles of what is probably this wine:"
            ' the label says "Merlott Noir", yours is Merlot.',
        ),
        (
            ["Merlot"],
            {"a": (PAUILLAC | {"unknown_grapes": ["Mystery Grape"]}, 3, 0)},
            f'You have 3 bottles {BY_THEM}, maybe another wine: the label says Merlot, yours is "Mystery Grape".',
        ),
        (
            ["Mystery grape"],
            {"a": (PAUILLAC | {"unknown_grapes": ["Mystery Grape"]}, 3, 0)},
            "You have 3 bottles of it.",
        ),
    ],
)
def test_a_wine_of_another_grape_is_not_the_one_at_home(shop, on_label, at_home, expected):
    con = shop(**cellar(**at_home))
    con.execute("UPDATE dim_appellations SET grapes = ['malbec', 'merlot'] WHERE name = 'Pauillac'")
    assert told_of(con, **PAUILLAC, grapes=on_label) == expected


def test_a_grape_that_the_place_leaves_no_choice_of_need_not_be_stated(shop):
    sancerre = {"appellation_label": "Sancerre", "colour": "white"}
    con = shop(**cellar(a=(sancerre | {"grapes": ["sauvignon_blanc"]}, 3, 0)))
    probably = "You have 3 bottles of what is probably this wine: the label gives no grape, yours is Sauvignon Blanc."
    assert told_of(con, **sancerre) == probably
    con.execute("UPDATE dim_appellations SET prescribed_grapes = grapes WHERE name = 'Sancerre'")
    assert told_of(con, **sancerre) == "You have 3 bottles of it."
    # The rule is for still wines: a sparkling one can be of any grape there.
    con.execute("UPDATE dim_wines SET is_sparkling = true")
    assert told_of(con, **sancerre, is_sparkling=True) == probably
    # It is only what is usual: a wine of theirs that states another one may still be this.
    con.execute("UPDATE dim_wines SET is_sparkling = false, grapes = ['chardonnay']")
    another = "maybe another wine: the label gives no grape, yours is Chardonnay."
    assert told_of(con, **sancerre) == f"You have 3 bottles {BY_THEM}, {another}"


WHITE = {"colour": "white"}
CHABLIS, SANCERRE = ({"appellation_label": place} | WHITE for place in ("Chablis", "Sancerre"))
OF_NO_PLACE = 'You have 3 bottles by them, maybe another wine: the label says "{}", yours is from "{}".'
PROBABLY = "You have 3 bottles of what is probably this wine: "


@pytest.mark.parametrize(
    ("at_home", "on_label", "expected"),
    [
        # Places that nobody knows are compared by their words.
        ({"region": "Orbit of Test"}, {"region_label": "Orbit of test"}, "You have 3 bottles of it."),
        ({"region": "chablis"}, {"appellation_label": "Chablis"}, "You have 3 bottles of it."),
        (
            {"region": "Orbit of Test"},
            {"appellation_label": "Chablis"},
            OF_NO_PLACE.format("Chablis", "Orbit of Test"),
        ),
        (CHABLIS, {"appellation_label": "Planet of Test"}, OF_NO_PLACE.format("Planet of Test", "Chablis")),
        (CHABLIS, {"region_label": "Orbit of Test"}, OF_NO_PLACE.format("Orbit of Test", "Chablis")),
        # One names none.
        ({}, CHABLIS, f'{PROBABLY}the label says "Chablis", and the place of yours is not on record.'),
        (CHABLIS, {}, f'{PROBABLY}the label gives no place, yours is from "Chablis".'),
        # A region or a country that the other's place lies in, or doesn't.
        (
            CHABLIS,
            {"region_label": "Burgundy"},
            f'{PROBABLY}the label says "Burgundy", yours is from "Chablis".',
        ),
        ({"region": "Burgundy"}, CHABLIS, f'{PROBABLY}the label says "Chablis", yours is from "Burgundy".'),
        (
            CHABLIS,
            {"country_label": "France"},
            f'{PROBABLY}the label says "France", yours is from "Chablis".',
        ),
        (SANCERRE, {"region_label": "Burgundy"}, None),
        (SANCERRE, {"region_label": "Burgundy", "appellation_label": "Planet of Test"}, None),
        ({"region": "Burgundy"}, SANCERRE, None),
        (CHABLIS, SANCERRE, None),
        # A part of an appellation is a wine of its own.
        (
            {"appellation_label": "Chablis Premier Cru"},
            CHABLIS,
            f'You have 3 bottles {BY_THEM}, maybe another wine: the label says "Chablis", yours is from'
            ' "Chablis Premier Cru".',
        ),
    ],
)
def test_the_places_of_a_label_and_of_a_wine_at_home_are_compared(shop, at_home, on_label, expected):
    con = shop(**cellar(a=(WHITE | at_home, 3, 0)))
    assert told_of(con, **{**WHITE, **on_label}) == expected


CHAMPAGNE = {"appellation_label": "Champagne", "colour": "white", "is_sparkling": True}
NO_YEAR = {"vintage": None, "is_nv": True}


@pytest.mark.parametrize(
    ("on_label", "at_home", "expected"),
    [
        # A vineyard that stands beside the appellation, and the same wine without it.
        (
            WHITE | {"cuvee": "Montée de Tonnerre", "appellation_label": "Chablis Premier Cru"},
            {
                "a": (
                    WHITE | {"cuvee": "Montée de Tonnerre", "appellation_label": "Chablis Premier Cru"},
                    3,
                    0,
                ),
                "b": (WHITE | {"appellation_label": "Chablis Premier Cru"}, 4, 0),
            },
            'You have 7 bottles by them: 3 from "Montée de Tonnerre", 4 from "Chablis Premier Cru"; '
            'the label says "Montée de Tonnerre".',
        ),
        # A label that is silent about what they differ in.
        (
            WHITE,
            {"a": (CHABLIS, 3, 0), "b": (SANCERRE, 4, 0)},
            'You have 7 bottles by them: 3 from "Chablis", 4 from "Sancerre".',
        ),
        (
            {"appellation_label": "Sancerre"},
            {"a": (SANCERRE, 3, 0), "b": (SANCERRE | {"colour": "rose"}, 4, 0)},
            f"You have 7 bottles {BY_THEM}: 3 white, 4 rosé.",
        ),
        (
            {"appellation_label": "Sancerre"},
            {"a": (SANCERRE, 3, 0)},
            f"{PROBABLY}the label gives no colour, yours is white.",
        ),
        (
            SANCERRE,
            {"a": ({"appellation_label": "Sancerre"}, 3, 0)},
            f"{PROBABLY}the label says white, and the colour of yours is not on record.",
        ),
        (SANCERRE, {"a": (SANCERRE | {"colour": "red"}, 3, 0)}, None),
        # A colour that only the grape tells speaks against none that is stated.
        (
            {"region_label": "Burgundy", "grapes": ["Pinot Noir"]},
            {"a": ({"region": "Burgundy", "colour": "rose", "grapes": ["pinot_noir"]}, 3, 0)},
            "You have 3 bottles by them, maybe another wine: the label's is taken for red, yours for rosé, and one of"
            " the two was only worked out.",
        ),
        # Classifications, stated on both sides or on one.
        (
            CHABLIS | {"classification": "Reserva"},
            {"a": (CHABLIS | {"classification": "Riserva"}, 3, 0)},
            "You have 3 bottles of it.",
        ),
        (
            CHABLIS | {"classification": "Gran Reserva"},
            {"a": (CHABLIS | {"classification": "Reserva"}, 3, 0)},
            None,
        ),
        (
            CHABLIS | {"classification": "Reserva"},
            {"a": (CHABLIS, 3, 0)},
            f'You have 3 bottles {BY_THEM}, maybe another wine: the label says "Reserva", which is not on record of'
            " yours.",
        ),
        (
            CHABLIS,
            {"a": (CHABLIS | {"classification": "Reserva"}, 3, 0), "b": (CHABLIS, 4, 0)},
            f'You have 7 bottles {BY_THEM}: 3 "Reserva", 4 with no further name.',
        ),
        # The name may stand behind the place, too.
        (
            WHITE | {"appellation_label": "Chablis Reserva"},
            {"a": (CHABLIS | {"cuvee": "Reserva"}, 3, 0)},
            "You have 3 bottles of it.",
        ),
        (
            CHABLIS | {"cuvee": "Les Grivottes"},
            {"a": (CHABLIS | {"cuvee": "Le Merle"}, 3, 0)},
            None,
        ),
        (
            CHABLIS | {"cuvee": "Les Grivottes"},
            {"a": (CHABLIS | {"cuvee": "Les Grivotes"}, 3, 0)},
            f'{PROBABLY}the label says "Les Grivottes", yours is "Les Grivotes".',
        ),
        # Bubbles and sugar.
        (
            CHABLIS | {"is_sparkling": True},
            {"a": (CHABLIS, 3, 0)},
            f"You have 3 bottles {BY_THEM}, maybe another wine: the label's is sparkling, yours is not on record as"
            " that.",
        ),
        (
            CHABLIS,
            {"a": (CHABLIS | {"is_sparkling": True}, 3, 0), "b": (CHABLIS, 4, 0)},
            f"You have 7 bottles {BY_THEM}: 3 sparkling, 4 not known to sparkle.",
        ),
        (CHABLIS | {"sweetness": "sweet"}, {"a": (CHABLIS | {"sweetness": "dry"}, 3, 0)}, None),
        (CHABLIS, {"a": (CHABLIS | {"sweetness": "dry"}, 3, 0)}, "You have 3 bottles of it."),
        (
            CHABLIS,
            {"a": (CHABLIS | {"sweetness": "sweet"}, 3, 0)},
            f"You have 3 bottles {BY_THEM}, maybe another wine: the label gives no sweetness, yours is sweet.",
        ),
        (
            CHABLIS | {"grapes": ["Riesling"]},
            {"a": (CHABLIS | {"grapes": ["riesling"], "sweetness": "dry"}, 3, 0)},
            f"You have 3 bottles {BY_THEM}, maybe another wine: the label gives no sweetness, yours is dry.",
        ),
        # With and without a year.
        (
            CHAMPAGNE | NO_YEAR,
            {"a": (CHAMPAGNE | NO_YEAR, 3, 0), "b": (CHAMPAGNE, 4, 0)},
            "You have 3 bottles of it.",
        ),
        (CHAMPAGNE, {"a": (CHAMPAGNE | NO_YEAR, 3, 0)}, None),
        (
            CHAMPAGNE | {"vintage": None},
            {"a": (CHAMPAGNE | NO_YEAR, 3, 0), "b": (CHAMPAGNE, 4, 0)},
            "You have 7 bottles by them: 4 (2021), 3 (NV).",
        ),
        (
            CHAMPAGNE | NO_YEAR | {"cuvee": "Brut"},
            {"a": (CHAMPAGNE | NO_YEAR | {"cuvee": "Extra Brut"}, 3, 0)},
            None,
        ),
        # The maker's name.
        (
            CHABLIS | {"producer": "Maison Durand"},
            {"a": (CHABLIS | {"producer": "Domaine Durand"}, 3, 0)},
            f'{PROBABLY}the label says "Maison Durand", yours is by "Domaine Durand".',
        ),
        (
            CHABLIS | {"producer": "Château Montrevel"},
            {
                "a": (CHABLIS | {"producer": "Château Montrevell"}, 3, 0),
                "b": (CHABLIS | {"producer": "Montrevel"}, 4, 0),
            },
            "You have 4 bottles of it.",
        ),
    ],
)
def test_what_makes_it_another_wine_is_told(shop, on_label, at_home, expected):
    assert told_of(shop(**cellar(**at_home)), **on_label) == expected


def test_two_wines_of_different_grapes_are_judged_each_for_itself(shop):
    red = [label(**PAUILLAC, grapes=[grape], shelf_price_usd=30.0) for grape in ("Merlot", "Malbec")]
    con = shop(**cellar(a=(MERLOT | {"vintage": THIS_YEAR - 3}, 3, 0)))
    answer = judge(con, red)
    names = {f"{THIS_YEAR - 3} Domaine Durand Pauillac, {grape}" for grape in ("Merlot", "Malbec")}
    assert {v["label"] for v in answer["verdicts"]} == names
    assert answer["already_yours"] == [
        f'"{THIS_YEAR - 3} Domaine Durand Pauillac, Merlot": You have 3 bottles of it.'
    ]


SILENT = label(**SANCERRE)
NAMED = [SILENT | {"grapes": ["Pinot Gris"]}, SILENT | {"grapes": ["Pinot Gris"], "shelf_price_usd": 27.0}]


@pytest.mark.parametrize(
    ("shelf", "wines"),
    [
        (NAMED, 1),
        # A label without the grape is that of the one wine it fits, and of neither when it fits two.
        ([SILENT, *NAMED], 1),
        ([SILENT, *NAMED, SILENT | {"grapes": ["Chardonnay"]}], 3),
        ([SILENT | {"region_label": "Loire"}, SILENT, *NAMED], 1),
        # What says more on one of them can be another wine.
        ([SILENT, SILENT | {"classification": "Riserva"}], 2),
        ([SILENT, SILENT | {"is_sparkling": True}], 2),
        ([SILENT, SILENT | {"vintage": 2015}], 2),
        ([SILENT, SILENT | {"appellation_label": "Chablis"}], 2),
    ],
)
def test_the_order_of_the_photos_makes_no_difference(shop, shelf, wines):
    con, answers = shop(), set()
    for order in permutations(shelf):
        verdicts = judge(con, order, limit=10)["verdicts"]
        answers.add(tuple(sorted((v["label"], v["shelf_price_usd"]) for v in verdicts)))
    [found] = answers
    assert len(found) == wines


UNOAKED = ("Unoaked", "Essai Un-Wooded", "Oak Knoll")


# --- what the label says --------------------------------------------------------------------------------------------


def test_a_wine_without_oak_by_its_name_is_not_taken_for_its_grape_in_that(shop):
    con = shop()
    named = [label(appellation_label=None, colour="white", grapes=["Chardonnay"], cuvee=c) for c in UNOAKED]
    oak = {b.label["cuvee"]: b.axes["oak_level"] for b in labels.bottles(con, named, Places(con))}
    assert oak == {
        "Unoaked": 0,
        "Essai Un-Wooded": 0,
        "Oak Knoll": ontology.style(None, ["chardonnay"], None)["oak_level"],
    }
    assert oak["Oak Knoll"] > 0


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


def test_several_colours_of_a_named_place_get_the_question_which(shop):
    answer = judge(shop(), [label()], likes="Sancerre")
    assert "Sancerre is made in white, red and rosé: which do you mean?" in answer["remarks"]
    answer = judge(shop(), [label()], likes="Sancerre", asked=Limits(colour="white"))
    assert "which do you mean" not in " ".join(answer["remarks"]) and only(answer)["fit"] is not None
