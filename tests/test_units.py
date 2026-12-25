"""What the owner calls a storage unit, how cold it is there, and which unit a typed name means. Every name is invented."""

from datetime import datetime, timedelta

import pytest

from wine_registry import contracts
from wine_registry.ingest import cellar, naming, units

DEFAULT = contracts.load("raw_bottle_events").custom("default", "storage_temp_c")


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
    first = naming.describe_unit(lake, "basement_fridge_1", name="  Old\u202e  Béss\n", storage_temp_c=8)
    assert first == {
        "storage_unit": "basement_fridge_1",
        "storage_name": "Old Béss",
        "storage_temp_c": 8,
        "messages": [],
    }
    colder = naming.describe_unit(lake, "old bess", storage_temp_c=6.5)
    assert (colder["storage_name"], colder["storage_temp_c"]) == ("Old Béss", 6.5)
    renamed = naming.describe_unit(lake, "basement_fridge_1", name="The Vault")
    assert (renamed["storage_name"], renamed["storage_temp_c"]) == ("The Vault", 6.5)
    assert len(list(lake.rows(units.UNITS))) == 3, "every statement is a line of its own"
    with pytest.raises(ValueError, match="No storage unit is called 'old bess'"):
        units.called(lake, "old bess")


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
    assert units.called(lake, typed) == unit


@pytest.mark.parametrize("typed", ["Old Bes", "bess", "", "?", "garage"])
def test_a_near_miss_is_not_guessed_at(lake, typed):
    naming.describe_unit(lake, "basement_fridge_1", name="Old Bess")
    with pytest.raises(ValueError, match="No storage unit is called") as refused:
        units.called(lake, typed)
    assert "basement_fridge_1 ('Old Bess'), basement_fridge_2, walk_in_cellar" in str(refused.value)


@pytest.mark.parametrize(
    ("unit", "stated", "why"),
    [
        ("walk_in_cellar", {"name": "OLD-BÉSS"}, r"basement_fridge_1 \('Old Bess'\) is called that already"),
        ("walk_in_cellar", {"name": "Kitchen fridge"}, "kitchen_fridge is called that already"),
        ("walk_in_cellar", {}, "Say what the unit is called"),
        ("walk_in_cellar", {"name": " \u200b "}, "Say what the unit is called"),
        ("walk_in_cellar", {"name": "!?"}, "no letter or digit"),
        ("walk_in_cellar", {"name": "x" * 61}, "storage_name"),
        ("walk_in_cellar", {"storage_temp_c": 55}, "at most 40"),
        ("walk_in_cellar", {"storage_temp_c": True}, "must be a number"),
        ("garage", {"name": "The Vault"}, "No storage unit is called 'garage'"),
    ],
)
def test_what_cannot_be_recorded_is_refused_and_leaves_no_line(lake, unit, stated, why):
    naming.describe_unit(lake, "basement_fridge_1", name="Old Bess")
    with pytest.raises(ValueError, match=why):
        naming.describe_unit(lake, unit, **stated)
    assert len(list(lake.rows(units.UNITS))) == 1


def test_a_unit_may_keep_its_name_in_another_spelling_or_be_called_by_its_id(lake):
    naming.describe_unit(lake, "basement_fridge_1", name="old bess")
    assert naming.describe_unit(lake, "basement_fridge_1", name="Old Bess")["storage_name"] == "Old Bess"
    assert naming.describe_unit(lake, "walk_in_cellar", name="Walk-in cellar")["storage_name"]


def test_a_name_two_computers_gave_away_is_the_last_ones_until_that_is_renamed(lake):
    said(lake, "basement_fridge_2", 2, storage_name="old bess")
    said(lake, "basement_fridge_1", 1, storage_name="Old Bess")
    assert units.called(lake, "Old Bess") == "basement_fridge_2"
    assert units.on_record(lake)["basement_fridge_1"]["storage_name"] is None
    naming.describe_unit(lake, "basement_fridge_2", name="The Vault")
    assert units.called(lake, "Old Bess") == "basement_fridge_1"


def test_an_id_means_itself_also_when_a_unit_was_named_so_before_there_was_that_id(lake):
    said(lake, "walk_in_cellar", 1, storage_name="Kitchen Fridge")
    assert units.called(lake, "kitchen_fridge") == units.called(lake, "Kitchen Fridge") == "kitchen_fridge"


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
    naming.describe_unit(lake, "walk_in_cellar", storage_temp_c=13)
    assert [temperature(b) for b in (kept, own, unplaced)] == [13, 9, DEFAULT]
    assert cellar.bottle_state(lake, unplaced)["storage_unit"] is None
    # Its own temperature was that of the place it left.
    naming.describe_unit(lake, "kitchen_fridge", storage_temp_c=0)
    moved = cellar.update_bottle(lake, own, storage_unit="kitchen_fridge")["state"]
    assert (moved["storage_unit"], moved["storage_temp_c"]) == ("kitchen_fridge", 0)
