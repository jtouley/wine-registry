import copy
import json
import uuid
from datetime import UTC, datetime, timedelta, timezone

import duckdb
import pytest

from wine_registry import codegen, contracts, settings
from wine_registry.lake import Lake


def event(**fields):
    now = settings.utcnow()
    base = {"event_id": str(uuid.uuid4()), "bottle_id": str(uuid.uuid4()), "wine_id": "a-wine-2020"}
    return base | {"event_type": "acquired", "occurred_at": now, "recorded_at": now} | fields


def test_contract_files_are_valid_odcs_and_follow_the_house_rules():
    assert contracts.file_problems() == []


def test_dbt_files_match_the_contracts():
    assert codegen.drift() == [], "run: uv run wine-registry codegen --write"


def test_a_row_that_breaks_its_contract_is_refused_with_every_problem_and_nothing_is_written(lake: Lake):
    with pytest.raises(contracts.ContractError) as error:
        lake.append(
            "raw_bottle_events", [event(), event(event_type="drunk", storage_temp_c=99, colour="red")]
        )
    for part in ("no column colour", "event_type must be one of", "storage_temp_c must be at most 40"):
        assert part in str(error.value)
    assert lake.files("raw_bottle_events") == []


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), "11"])
def test_a_number_must_be_a_finite_number(lake: Lake, bad):
    with pytest.raises(contracts.ContractError, match="storage_temp_c"):
        lake.append("raw_bottle_events", [event(storage_temp_c=bad)])


def statement(**fields):
    now = settings.utcnow()
    return {"record_id": "r", "wine_id": "a-wine-2020", "source": "owner", "recorded_at": now} | fields


@pytest.mark.parametrize(
    ("table", "row"),
    [
        ("raw_wine_records", statement(vintage=20_250_000_000)),
        ("raw_wine_records", statement(wine_id="a-wine-2020\n")),
        ("raw_bottle_events", event(purchase_price_usd=10**400)),
        ("raw_bottle_events", event(occurred_at=datetime(2026, 1, 1, tzinfo=UTC))),
        ("raw_bottle_events", event(occurred_at=datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=-5))))),
    ],
    ids=["too large", "line end", "beyond a double", "utc zone", "other zone"],
)
def test_a_line_no_build_could_read_back_right_is_refused(lake: Lake, table, row):
    with pytest.raises(contracts.ContractError):
        lake.append(table, [row])
    assert lake.files(table) == []


def test_the_largest_values_taken_can_be_staged(lake: Lake, tmp_path):
    lake.append("raw_wine_records", [statement(vintage=2**31 - 1, abv=25)])
    assert lake.stage("raw_wine_records", tmp_path / "records.parquet") == 1


def test_a_pattern_that_matches_only_a_part_is_a_problem(monkeypatch):
    # Python would check a line one way before it is written, and DuckDB another way after.
    real = contracts.load("raw_bottle_events")
    doc = copy.deepcopy(dict(real.doc))
    next(p for p in doc["schema"][0]["properties"] if p["name"] == "note")["logicalTypeOptions"] = {
        "pattern": "[a-z]"
    }
    changed = contracts.Contract(real.name, real.path, doc)
    monkeypatch.setattr(contracts, "names", lambda layer=None: (real.name,))
    monkeypatch.setattr(contracts, "load", lambda name: changed)
    assert any("raw_bottle_events.note: the pattern" in p for p in contracts.file_problems())


def test_the_rules_find_broken_rows():
    con = duckdb.connect()
    columns = contracts.load("raw_bottle_photos").columns
    con.execute(f"CREATE TABLE raw_bottle_photos ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    con.execute(
        "INSERT INTO raw_bottle_photos (photo_sha256, photo_role) VALUES ('XYZ', 'selfie'), ('XYZ', 'selfie')"
    )
    broken = " ".join(contracts.broken_rules(con, ["raw_bottle_photos"]))
    for rule in (
        "primary_key_unique",
        "photo_sha256_pattern",
        "photo_role_allowed_values",
        "ingested_at_required",
    ):
        assert f"raw_bottle_photos.{rule}" in broken


def test_a_changed_column_is_a_broken_contract():
    con = duckdb.connect()
    con.execute("CREATE TABLE raw_tasting_notes (note_id VARCHAR)")
    assert "columns are" in contracts.broken_rules(con, ["raw_tasting_notes"])[0]


def test_the_allowed_values_are_listed_with_what_they_mean():
    text = contracts.enum_text("raw_bottle_events", "event_type")
    assert text.startswith("acquired: The bottle entered the cellar.; moved: ")
    assert "; opened; consumed; " in text, "a value without a description stands alone"


def test_the_extraction_model_is_built_from_the_contract():
    model = contracts.pydantic_model("raw_bottle_photos", "extracted_json")
    schema = json.dumps(model.model_json_schema())
    assert "shelf_price_usd" in schema and "pale_lemon" in schema
    label = {"legibility": "clear"} | {
        p["name"]: None
        for p in contracts.load("raw_bottle_photos").spec("extracted_json")["properties"][0]["items"][
            "properties"
        ]
        if p["name"] != "legibility"
    }
    model.model_validate({"labels": [label], "pour_hue": None, "unread_bottles": 0})
    with pytest.raises(ValueError):
        model.model_validate({"labels": [label | {"colour": "blue"}], "pour_hue": None, "unread_bottles": 0})


def test_a_reading_outside_the_limits_becomes_null():
    spec = contracts.load("raw_bottle_photos").spec("extracted_json")
    reading = {
        "labels": [{"vintage": 20215, "abv": 13.0, "legibility": "clear"}],
        "pour_hue": None,
        "unread_bottles": 1,
    }
    cleaned = contracts.null_out_of_range(spec, reading)
    assert cleaned["labels"][0]["vintage"] is None and cleaned["labels"][0]["abv"] == 13.0


def test_lines_round_trip_with_their_types(lake: Lake, tmp_path):
    row = event(purchase_date=settings.today(), purchase_price_usd=31.5, note='Ünïcode, "quotes"\nand lines')
    lake.append("raw_bottle_events", [row])
    lake.append("raw_bottle_events", [event()])
    out = tmp_path / "events.parquet"
    assert lake.stage("raw_bottle_events", out) == 2
    back = duckdb.connect().execute(
        "SELECT occurred_at, purchase_date, note FROM read_parquet(?) WHERE event_id = ?",
        [str(out), row["event_id"]],
    )
    assert back.fetchone() == (row["occurred_at"], row["purchase_date"], row["note"])


def test_an_empty_table_stages_with_its_columns(lake: Lake, tmp_path):
    out = tmp_path / "notes.parquet"
    assert lake.stage("raw_tasting_notes", out) == 0
    described = duckdb.connect().execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(out)]).fetchall()
    assert [r[0] for r in described] == list(contracts.load("raw_tasting_notes").columns)


def test_the_fingerprint_moves_with_every_line_and_not_otherwise(lake: Lake):
    before = lake.fingerprint()
    assert lake.fingerprint() == before
    lake.append("raw_bottle_events", [event()])
    assert lake.fingerprint() != before
