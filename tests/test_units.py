"""What the owner calls a storage unit, how cold it is there, and which unit a typed name means. Every name is invented."""

from datetime import datetime, timedelta

import pytest

from wine_registry import contracts
from wine_registry.ingest import cellar, naming, units

DEFAULT = contracts.load("raw_bottle_events").custom("assumed", "storage_temp_c")


def said(lake, unit, minutes, **fields):
    """A line as another computer would have written it: nobody asked this lake first."""
    at = datetime(2026, 6, 1, 12) + timedelta(minutes=minutes)
    line = {"record_id": f"{unit}{minutes}", "storage_unit": unit, "recorded_at": at}
    lake.append(units.UNITS, [line | fields])


def test_a_place_means_the_same_in_every_table():
    for table in ("raw_storage_units", "fct_cellar_inventory"):
        assert contracts.enum(table, "storage_unit") == contracts.enum("raw_bottle_events", "storage_unit")
    assert "kitchen_fridge" in units.IDS


def test_nothing_is_known_of_a_unit_until_it_is_said(lake):
    assert units.on_record(lake) == dict.fromkeys(units.IDS, {"storage_name": None, "storage_temp_c": None})


def test_a_newer_line_changes_what_it_states_and_leaves_the_rest(lake):
    first = naming.describe_unit(lake, "basement_fridge_1", name="  Old\u202e  Béss\n", temperature=8)
    assert first == {
        "storage_unit": "basement_fridge_1",
        "storage_name": "Old Béss",
        "storage_temp_c": 8,
        "messages": [],
    }
    colder = naming.describe_unit(lake, "old bess", temperature="43.7 °F")
    assert (colder["storage_name"], colder["storage_temp_c"]) == ("Old Béss", 6.5)
    renamed = naming.describe_unit(lake, "basement_fridge_1", name="The Vault")
    assert (renamed["storage_name"], renamed["storage_temp_c"]) == ("The Vault", 6.5)
    assert len(list(lake.rows(units.UNITS))) == 3, "every statement is a line of its own"
    with pytest.raises(ValueError, match="No storage unit is called 'old bess'"):
        naming.called(lake, "old bess")


@pytest.mark.parametrize(
    ("typed", "unit"),
    [
        ("Old Béss", "basement_fridge_1"),
        ("old-bess", "basement_fridge_1"),
        (" OLD  BESS! ", "basement_fridge_1"),
        ("Κελάρι", "walk_in_cellar"),
        ("κελαρι", "walk_in_cellar"),
        ("doc", "kitchen_fridge"),  # to ontology.normalise this is no word at all
        ("basement_fridge_1", "basement_fridge_1"),
        ("Basement Fridge 2", "basement_fridge_2"),
        ("walk-in cellar", "walk_in_cellar"),
    ],
)
def test_a_name_is_found_however_it_is_typed(lake, typed, unit):
    naming.describe_unit(lake, "basement_fridge_1", name="Old Béss")
    naming.describe_unit(lake, "walk_in_cellar", name="Κελάρι")
    naming.describe_unit(lake, "kitchen_fridge", name="Doc")
    assert naming.called(lake, typed) == unit


@pytest.mark.parametrize("typed", ["Old Bes", "bess", "", "?", "garage"])
def test_a_near_miss_is_not_guessed_at(lake, typed):
    naming.describe_unit(lake, "basement_fridge_1", name="Old Bess")
    with pytest.raises(ValueError, match="No storage unit is called") as refused:
        naming.called(lake, typed)
    assert "In use: basement_fridge_1 ('Old Bess'). Not in use so far: upstairs_pantry_fridge," in str(
        refused.value
    )


def test_the_units_the_owner_has_come_before_those_that_are_possible(lake):
    assert naming.listed(lake) == f"Not in use so far: {', '.join(units.IDS)}."
    naming.describe_unit(lake, "upstairs_pantry_fridge", temperature=0)
    stated = {"producer": "Domaine Imaginaire", "storage_unit": "kitchen_fridge"}
    here = cellar.add_bottle(lake, vintage=2019, **stated)["bottle_ids"][0]
    unused = "basement_fridge_1, basement_fridge_2, walk_in_cellar"
    in_use = naming.listed(lake)
    assert in_use == f"In use: upstairs_pantry_fridge, kitchen_fridge. Not in use so far: {unused}."
    cellar.update_bottle(lake, here, storage_unit="basement_fridge_1")  # it was put down in the wrong one
    assert naming.listed(lake).startswith("In use: upstairs_pantry_fridge, basement_fridge_1. Not in use")


@pytest.mark.parametrize(
    ("unit", "stated", "why"),
    [
        ("walk_in_cellar", {"name": "OLD-BÉSS"}, r"basement_fridge_1 \('Old Bess'\) is called that already"),
        ("walk_in_cellar", {"name": "Kitchen fridge"}, "kitchen_fridge is called that already"),
        ("walk_in_cellar", {}, "Say what the unit is called"),
        ("walk_in_cellar", {"name": " \u200b "}, "Say what the unit is called"),
        ("walk_in_cellar", {"name": "!?"}, "no letter or digit"),
        ("walk_in_cellar", {"name": "x" * 61}, "at most 60 characters, and this one 61"),
        ("walk_in_cellar", {"temperature": "55 °C"}, "at most 30"),
        ("walk_in_cellar", {"temperature": True}, "must be a number"),
        ("garage", {"name": "The Vault"}, "No storage unit is called 'garage'"),
    ],
)
def test_what_cannot_be_recorded_is_refused_and_leaves_no_line(lake, unit, stated, why):
    naming.describe_unit(lake, "basement_fridge_1", name="Old Bess")
    with pytest.raises(ValueError, match=why):
        naming.describe_unit(lake, unit, **stated)
    assert len(list(lake.rows(units.UNITS))) == 1


@pytest.mark.parametrize(
    ("said", "degrees"),
    [(11, 11), (12.5, 12.5), ("11", 11), ("12,5 °C", 12.5), ("-2 c", -2), ("28 Celsius", 28)]
    + [("38 °F", 3.3), ("55f", 12.8), ("50 degrees F", 10), (" 52º Fahrenheit ", 11.1)],
)
def test_a_temperature_is_understood_as_it_is_said(lake, said, degrees):
    assert naming.describe_unit(lake, "kitchen_fridge", temperature=said)["storage_temp_c"] == degrees


@pytest.mark.parametrize("said", [38, "38", 55.0, "50", 26, -1])
def test_a_number_that_is_hardly_celsius_is_asked_about(lake, said):
    with pytest.raises(ValueError, match=rf"Is that {float(said):g} °C or {float(said):g} °F") as asked:
        naming.describe_unit(lake, "kitchen_fridge", temperature=said)
    assert "from 0 to 25 only" in str(asked.value)
    assert list(lake.rows(units.UNITS)) == []


@pytest.mark.parametrize("said", ["cold", "", "11 K", "8 to 10", "nan", "1e3"])
def test_what_is_no_temperature_is_refused(lake, said):
    with pytest.raises(ValueError, match="must be a number of degrees"):
        naming.describe_unit(lake, "kitchen_fridge", temperature=said)


def test_a_blank_name_is_no_name(lake):
    with pytest.raises(contracts.ContractError, match="storage_name"):
        said(lake, "kitchen_fridge", 1, storage_name=" ")


def test_of_two_lines_of_one_time_the_one_with_the_later_id_counts(lake):
    at = datetime(2026, 6, 1, 12)
    lines = [
        {"record_id": id_, "storage_unit": "kitchen_fridge", "storage_name": name, "recorded_at": at}
        for id_, name in (("b", "The Larder"), ("a", "Cubby"))
    ]
    lake.append(units.UNITS, lines)
    assert units.on_record(lake)["kitchen_fridge"]["storage_name"] == "The Larder"


def test_a_line_from_a_computer_whose_clock_is_ahead_is_named(lake):
    year = 60 * 24 * 365 * 100
    said(lake, "kitchen_fridge", year, storage_name="Cubby", storage_temp_c=4)
    answer = naming.describe_unit(lake, "kitchen_fridge", name="The Larder", temperature=4)
    assert (answer["storage_name"], len(answer["messages"])) == ("Cubby", 1)
    assert "storage_name is still 'Cubby'" in answer["messages"][0]


def test_a_unit_may_keep_its_name_in_another_spelling_or_be_called_by_its_id(lake):
    naming.describe_unit(lake, "basement_fridge_1", name="old bess")
    assert naming.describe_unit(lake, "basement_fridge_1", name="Old Bess")["storage_name"] == "Old Bess"
    assert naming.describe_unit(lake, "walk_in_cellar", name="Walk-in cellar")["storage_name"]


def test_a_name_two_computers_gave_away_is_the_last_ones_until_that_is_renamed(lake):
    said(lake, "basement_fridge_2", 2, storage_name="old bess")
    said(lake, "basement_fridge_1", 1, storage_name="Old Bess")
    assert naming.called(lake, "Old Bess") == "basement_fridge_2"
    assert units.on_record(lake)["basement_fridge_1"]["storage_name"] is None
    naming.describe_unit(lake, "basement_fridge_2", name="The Vault")
    assert naming.called(lake, "Old Bess") == "basement_fridge_1"


def test_an_id_means_itself_also_when_a_unit_was_named_so_before_there_was_that_id(lake):
    said(lake, "walk_in_cellar", 1, storage_name="Kitchen Fridge")
    assert naming.called(lake, "kitchen_fridge") == naming.called(lake, "Kitchen Fridge") == "kitchen_fridge"


def test_a_bottle_is_as_cold_as_its_unit_unless_it_has_a_temperature_of_its_own(lake):
    def temperature(bottle_id):
        return cellar.bottle_state(lake, bottle_id)["storage_temp_c"]

    def add(vintage, **place):
        return cellar.add_bottle(lake, producer="Domaine Imaginaire", vintage=vintage, **place)["bottle_ids"][
            0
        ]

    kept, own, unplaced = (
        add(2019, storage_unit="walk_in_cellar"),
        add(2020, storage_unit="walk_in_cellar", storage_temp_c=9),
        add(2021),
    )
    assert [temperature(b) for b in (kept, own, unplaced)] == [DEFAULT, 9, DEFAULT]
    naming.describe_unit(lake, "walk_in_cellar", temperature=13)
    assert [temperature(b) for b in (kept, own, unplaced)] == [13, 9, DEFAULT]
    said = naming.describe_unit(lake, "walk_in_cellar", temperature=13)["messages"]
    assert said == ["1 of the 2 bottles there keep the temperature stated for the bottle itself."]
    assert cellar.bottle_state(lake, unplaced)["storage_unit"] is None
    # Its own temperature was that of the place it left.
    naming.describe_unit(lake, "kitchen_fridge", temperature=0)
    moved = cellar.update_bottle(lake, own, storage_unit="kitchen_fridge")["state"]
    assert (moved["storage_unit"], moved["storage_temp_c"]) == ("kitchen_fridge", 0)
    back = cellar.update_bottle(lake, own, storage_unit="walk_in_cellar")["state"]
    assert (back["storage_temp_c"], back["storage_temp_basis"]) == (13, "storage_unit")


def test_what_was_said_before_a_bottle_had_a_place_is_not_said_of_its_first_one(lake):
    stated = {"storage_temp_c": 20, "rack_slot": "on the counter"}
    added = cellar.add_bottle(lake, producer="Domaine Imaginaire", vintage=2019, **stated)["bottle_ids"][0]
    before = cellar.bottle_state(lake, added)
    assert (before["storage_temp_c"], before["storage_temp_basis"]) == (20, "bottle")
    placed = cellar.update_bottle(lake, added, storage_unit="walk_in_cellar")["state"]
    assert (placed["rack_slot"], placed["storage_temp_c"], placed["storage_temp_basis"]) == (
        None,
        DEFAULT,
        "assumed",
    )
