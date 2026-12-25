"""The grapes of a wine and the share of each. Every wine is invented."""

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
    ],
)
def test_a_share_is_taken_out_of_the_name(said, name, share):
    assert blend.read([said]) == ([name], [share], [])


@pytest.mark.parametrize(
    "said",
    [
        "80-85 % Merlot",
        "min. 85% Merlot",
        "Merlot 60",
        "60% Merlot, 40% Malbec",
        "0 % Merlot",
        "120% Merlot",
        "%",
    ],
)
def test_what_can_be_no_share_and_no_name_is_not_guessed(lake, said):
    assert blend.read(["Gamay", said]) == (["Gamay"], [None], [said])
    with pytest.raises(ValueError, match="Which grape and which share"):
        cellar.add_bottle(lake, **HILL, grapes=[said])
    messages = " ".join(read(lake, "Gamay", said)["messages"])
    assert (
        on_record(lake) == {"grapes": ["Gamay"], "grape_shares": None} and f"{said}: which grape" in messages
    )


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


def test_the_shares_are_those_of_the_line_that_names_the_grapes(lake):
    """Else the shares of one list would stand beside the names of another."""
    read(lake, "60% Merlot", "40% Malbec")
    [bottle_id] = cellar.bottles(lake)
    cellar.update_bottle(lake, bottle_id, grapes=["Merlot", "Malbec", "Gamay"])
    assert on_record(lake) == {"grapes": ["Merlot", "Malbec", "Gamay"], "grape_shares": None}
    cellar.update_bottle(lake, bottle_id, grapes=["Merlot", "Malbec"], vintage=2020)
    now = wines.on_record(lake)[cellar.bottles(lake)[bottle_id]["wine_id"]]
    assert now["vintage"] == 2020 and now["grapes"] == ["Merlot", "Malbec"] and not now.get("grape_shares")


def test_a_back_label_adds_the_shares_and_the_grapes_that_the_front_does_not_name(lake):
    read(lake, "Merlot")
    [bottle_id] = cellar.bottles(lake)
    said = back(lake, bottle_id, "Merlot 60%", "Malbec 40%")
    assert on_record(lake) == BLEND and "something else" not in said
    said = back(lake, bottle_id, "Merlot 50%", "Malbec 50%")
    assert on_record(lake) == BLEND and "grape_shares 50 %, 50 %, on record 60 %, 40 %" in said


def test_a_label_that_names_only_one_of_the_grapes_on_record_adds_no_share(lake):
    bottle_id = cellar.add_bottle(lake, **HILL, grapes=["Merlot", "Malbec"])["bottle_id"]
    back(lake, bottle_id, "Merlot 85%")
    assert on_record(lake) == {"grapes": ["Merlot", "Malbec"], "grape_shares": None}
