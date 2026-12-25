"""The grapes of a wine and the share of each. Every wine is invented."""

import time

import pytest

from wine_registry.contracts import ContractError
from wine_registry.ingest import blend, cellar, orders, wines

HILL = {"producer": "Cave Fictive", "cuvee": "La Butte", "vintage": 2021}
BLEND = {"grapes": ["Merlot", "Malbec"], "grape_shares": [60.0, 40.0]}


def on_record(lake):
    [wine] = wines.on_record(lake).values()
    return {k: wine.get(k) for k in ("grapes", "grape_shares")}


def read(lake, *grapes, role="front_label", **said):
    label = {"legibility": "clear", **HILL, "grapes": [*grapes]}
    reading = {"labels": [label], "unread_bottles": 0}
    said = {"purpose": None if "bottle_id" in said else "cellar"} | said
    return cellar.ingest_photo(lake, None, role, reading=reading, **said)


def back(lake, bottle_id, *grapes):
    return " ".join(read(lake, *grapes, role="back_label", bottle_id=bottle_id)["messages"])


@pytest.mark.parametrize(
    ("said", "name", "share"),
    [
        ("38 % Charbono", "Charbono", 38),
        ("38% de Mourvèdre", "Mourvèdre", 38),
        ("Merlot (62,5 %)", "Merlot", 62.5),
        ("Petite Sirah: 7.25 percent", "Petite Sirah", 7.25),
        ("100% Gamay", "Gamay", 100),
        ("Gamay", "Gamay", None),
        ("Vidal 256", "Vidal 256", None),
        ("60% Merlot,", "Merlot", 60),
        ("Malbec – 38%.", "Malbec", 38),
        ("38 %: Malbec", "Malbec", 38),
        ("(38 %) Malbec", "Malbec", 38),
        ("60% d'Arinto", "Arinto", 60),
        ("60% del Merlot", "Merlot", 60),
    ],
)
def test_a_share_is_taken_out_of_the_name(said, name, share):
    assert blend.read([said]) == ([name], [share], [])


UNCLEAR = [
    "80-85 % Merlot",
    "min. 85% Merlot",
    "80 to 85 per cent Merlot",
    "Merlot 60",
    "Merlot 60.",
    "120% Merlot",
]
NO_ONE_GRAPE = ["60% Merlot, 40% Malbec", "60-70% Unheard", "0 % Merlot", "%", "Ravat 51", "60%"]


@pytest.mark.parametrize("said", UNCLEAR + NO_ONE_GRAPE)
def test_a_person_is_asked_for_what_can_be_no_share_and_no_name(lake, said):
    assert blend.read(["Gamay", said]) == (["Gamay"], [None], [said])
    with pytest.raises(ValueError, match='Which grape and how much .* "60 % Merlot"'):
        cellar.add_bottle(lake, **HILL, grapes=[said])


@pytest.mark.parametrize("said", UNCLEAR)
def test_of_a_label_the_name_is_kept_when_only_its_share_is_unclear(lake, said):
    messages = " ".join(read(lake, said, "Malbec 5%")["messages"])
    assert on_record(lake) == {"grapes": ["Merlot", "Malbec"], "grape_shares": [None, 5]}
    assert f"{said}: how much is not clear" in messages


@pytest.mark.parametrize("said", NO_ONE_GRAPE)
def test_a_label_with_a_grape_that_stays_unclear_gives_none(lake, said):
    """It may be the main one, and the wine would be taken for a Malbec."""
    messages = " ".join(read(lake, said, "Malbec 5%")["messages"])
    assert on_record(lake) == {"grapes": None, "grape_shares": None}
    assert f"{said}: which grape" in messages and "none of its grapes was taken" in messages


def test_a_label_of_any_length_is_read_at_once():
    began = time.monotonic()
    blend.read_label(["x" + "," * 20_000, "9" * 20_000, "(" * 20_000, "Merlot " * 3_000 + "38 %"])
    assert time.monotonic() - began < 1


@pytest.mark.parametrize(
    "stated", [BLEND, {"grapes": ["60 % Merlot", "40 % Malbec"]}, {"grapes": ["Merlot", "Malbec"]}]
)
def test_the_owner_an_order_and_a_label_state_them_alike(lake, stated):
    want = {"grape_shares": None} | (stated if stated is BLEND or "%" not in stated["grapes"][0] else BLEND)
    cellar.add_bottle(lake, **HILL, **stated)
    assert on_record(lake) == want
    orders.add_order(lake, [HILL | {"vintage": 2022, "bottles": 1} | stated])
    read(lake, *stated["grapes"], answers={1: "new"})
    assert len(wines.on_record(lake)) == 2 and all(
        {k: w.get(k) for k in want} == want for w in wines.on_record(lake).values()
    )


@pytest.mark.parametrize(
    ("stated", "why"),
    [
        ({"grape_shares": [60, 40]}, "go with grapes"),
        ({"grapes": ["Merlot"], "grape_shares": [60, 40]}, "1 grapes and 2 grape_shares"),
        ({"grapes": ["60 % Merlot"], "grape_shares": [60]}, "given twice"),
        ({"grapes": ["Merlot", "Malbec"], "grape_shares": [0, 100]}, "above 0"),
        ({"grapes": ["Merlot", "Malbec"], "grape_shares": [70, 40]}, "add up to 110"),
    ],
)
def test_shares_that_cannot_be_are_refused_before_anything_is_written(lake, stated, why):
    with pytest.raises(ValueError, match=why):
        cellar.add_bottle(lake, **HILL, **stated)
    assert not list(lake.rows("raw_wine_records"))


@pytest.mark.parametrize(
    "stated",
    [
        {"grape_shares": [60.0]},
        {"grapes": ["Merlot"], "grape_shares": [None]},
        {"grapes": ["Merlot", "Malbec"], "grape_shares": [0.0, 60.0]},
        {"grapes": ["Merlot", "Malbec"], "grape_shares": [60.0, 42.0]},
        {"grapes": ["60 % Merlot"]},
        {"grapes": ["Merlot (100)"]},
        {"grapes": ["Merlot 60."]},
    ],
)
def test_the_lake_takes_no_such_line_from_anyone(lake, stated):
    line = {"record_id": "r", "wine_id": "w", "source": "extraction", "recorded_at": cellar.settings.utcnow()}
    with pytest.raises(ContractError):
        lake.append("raw_wine_records", [line | stated])


def test_shares_rounded_up_and_shares_that_are_not_all_stated_are_kept(lake):
    third = {"grapes": ["Merlot", "Malbec", "Gamay"], "grape_shares": [33.5, 33.5, 33.5]}
    cellar.add_bottle(lake, **HILL, **third)
    cellar.add_bottle(lake, **HILL, grapes=["Merlot", "15 % Malbec", "Gamay"])
    assert on_record(lake) == third | {"grape_shares": [None, 15, None]}


NAMES_ALONE = {"grapes": ["Merlot", "Malbec"]}


def order(lake, *grapes):
    said = orders.add_order(lake, [HILL | {"bottles": 1, "grapes": [*grapes]}])
    return " ".join(said["messages"])


@pytest.mark.parametrize("told", [back, order])
def test_the_shares_count_also_when_somebody_else_named_the_grapes(lake, told):
    bottle_id = cellar.add_bottle(lake, **HILL, **NAMES_ALONE)["bottle_id"]
    told(lake, *([bottle_id] if told is back else []), "Merlot 60%", "Malbec 40%")
    assert on_record(lake) == BLEND


def test_a_list_that_somebody_shortened_does_not_come_back(lake):
    """Not with the photo sent again, and not when the year is put right."""
    read(lake, "60% Merlot", "40% Malbec")
    [bottle_id] = cellar.bottles(lake)
    cellar.update_bottle(lake, bottle_id, grapes=["Merlot"])
    alone = {"grapes": ["Merlot"], "grape_shares": None}
    assert on_record(lake) == alone
    lines = len(list(lake.rows("raw_wine_records")))
    said = back(lake, bottle_id, "60% Merlot", "40% Malbec")
    assert on_record(lake) == alone and len(list(lake.rows("raw_wine_records"))) == lines
    assert "left out (60 %, 40 % of Merlot, Malbec), since the grapes on record are Merlot" in said
    cellar.update_bottle(lake, bottle_id, vintage=2020)
    now = wines.on_record(lake)[cellar.bottles(lake)[bottle_id]["wine_id"]]
    assert now["vintage"] == 2020 and now["grapes"] == ["Merlot"] and "grape_shares" not in now


@pytest.mark.parametrize("more", [{}, {"vintage": 2020}])
@pytest.mark.parametrize("first", ["owner", "label"])
def test_the_same_grapes_named_again_keep_their_shares(lake, first, more):
    if first == "label":
        read(lake, "60% Merlot", "40% Malbec")
    else:
        cellar.add_bottle(lake, **HILL, **BLEND)
    [bottle_id] = cellar.bottles(lake)
    cellar.update_bottle(lake, bottle_id, grapes=["malbec", "Merlot"], **more)
    now = wines.on_record(lake)[cellar.bottles(lake)[bottle_id]["wine_id"]]
    assert {k: now[k] for k in BLEND} == {"grapes": ["Malbec", "Merlot"], "grape_shares": [40, 60]}


def test_a_grape_more_named_by_the_owner_leaves_the_wine_without_shares(lake):
    """Else the shares of one list would stand beside the names of another."""
    read(lake, "60% Merlot", "40% Malbec")
    [bottle_id] = cellar.bottles(lake)
    cellar.update_bottle(lake, bottle_id, grapes=["Merlot", "Malbec", "Gamay"])
    assert on_record(lake) == {"grapes": ["Merlot", "Malbec", "Gamay"], "grape_shares": None}


def test_of_two_that_give_shares_the_stronger_counts(lake):
    bottle_id = cellar.add_bottle(lake, **HILL, grapes=["Merlot"])["bottle_id"]
    order(lake, "Merlot 70%", "Malbec 30%")
    assert on_record(lake)["grape_shares"] == [70, 30]
    said = back(lake, bottle_id, "Merlot 60%", "Malbec 40%")
    assert on_record(lake)["grape_shares"] == [70, 30] and "on record 70 %, 30 %" in said


def test_a_back_label_adds_the_shares_and_the_grapes_that_the_front_does_not_name(lake):
    read(lake, "Merlot")
    [bottle_id] = cellar.bottles(lake)
    said = back(lake, bottle_id, "Merlot 60%", "Malbec 40%")
    assert on_record(lake) == BLEND and "something else" not in said
    said = back(lake, bottle_id, "Merlot 50%", "Malbec 50%")
    assert on_record(lake) == BLEND and "grape_shares 50 %, 50 %, on record 60 %, 40 %" in said


def test_a_label_that_names_only_one_of_the_grapes_on_record_adds_no_share(lake):
    bottle_id = cellar.add_bottle(lake, **HILL, grapes=["Merlot", "Malbec"])["bottle_id"]
    said = back(lake, bottle_id, "Merlot 85%") + order(lake, "Merlot 85%")
    assert on_record(lake) == {"grapes": ["Merlot", "Malbec"], "grape_shares": None}
    assert said.count("left out (85 % of Merlot), since the grapes on record are Merlot, Malbec") == 2
