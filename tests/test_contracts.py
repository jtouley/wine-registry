import copy
import json
import uuid
from datetime import UTC, datetime, timedelta, timezone

import duckdb
import pytest
from covenant import quality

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


def test_files_of_the_old_generator_are_a_problem(tmp_path):
    assert codegen.left_by_the_old_generator() == []
    old = [
        "dbt/models/base/_contracts.yml",
        "dbt/models/marts/_contracts.yml",
        "dbt/tests/contracts/a_keeps_it.sql",
    ]
    for name in [*old, "dbt/models/marts/a.yml", "dbt/tests/a_rule_of_ours.sql"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    assert codegen.left_by_the_old_generator(tmp_path) == old


def _limits(prop: dict) -> set[str]:
    """The options of a column and of all that is inside it."""
    inside = [*(prop.get("properties") or []), *([prop["items"]] if prop.get("items") else [])]
    return set(prop.get("logicalTypeOptions", {})).union(*map(_limits, inside))


def test_a_build_asks_each_table_what_a_line_is_asked_before_it_is_written():
    """covenant writes the build's tests and `contracts.checks` the ones for a line. Neither may know a rule the other
    does not: a line that only a build refuses would stop every later one. What a list or an object holds, that it is
    one and how long a text is, a line is asked in Python (`contracts._problems`)."""
    tables = codegen.tables()
    for name in (*contracts.names("raw"), *contracts.names("mart")):
        ours, build = contracts.checks(name), quality.checks(tables[name], tables)
        in_python = [
            c for c in build if "__" in c.name or c.name.startswith(("inside_", "type_", "max_length_"))
        ]
        assert len(ours) == len(build) - len(in_python), name
        own = {rule["id"] for rule in contracts.load(name).object.get("quality", [])}
        assert own <= {check.id for check in ours} and own <= {check.name for check in build}, name
        # A rule that only warns lets a line through. Only what a contract tolerates may do so.
        lenient = {column.name for column in tables[name].columns if column.custom("tolerateUnreadable")}
        assert {check.column for check in build if check.severity != "error"} == lenient, name
    for name in contracts.names("raw"):
        asked = set().union(*map(_limits, contracts.load(name).object["properties"]))
        assert asked <= {"minimum", "maximum", "pattern", "maxLength"}, name


def test_a_text_that_is_too_long_is_refused(lake: Lake):
    named = {"storage_unit": "walk_in_cellar", "storage_name": "x" * 61, "recorded_at": datetime(2026, 1, 1)}
    with pytest.raises(contracts.ContractError, match="storage_name must be at most 60 characters"):
        lake.append("raw_storage_units", [named])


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


@pytest.mark.parametrize("given", ['{"q": "a"}', ["a"]], ids=["text", "list"])
def test_an_object_without_named_parts_is_an_object_too(given):
    """The build asks each JSON column for its type, also where the contract names no parts."""
    [column] = [p for p in contracts.load("raw_vivino_lookups").properties if p["name"] == "options_json"]
    assert list(contracts._problems(column, {"q": "a"}, "options_json")) == []
    [problem] = contracts._problems(column, given, "options_json")
    assert problem.startswith("options_json must be a object, not ")


def test_the_largest_values_taken_can_be_staged(lake: Lake, tmp_path):
    lake.append(
        "raw_wine_records", [statement(vintage=settings.today().year, decant_minutes=2**31 - 1, abv=25)]
    )
    assert lake.stage("raw_wine_records", tmp_path / "records.parquet") == 1


PHOTO = "ab" * 32


@pytest.mark.parametrize(
    ("table", "row", "rule"),
    [
        ("raw_wine_records", statement(vintage=2201), "vintage_not_in_the_future"),
        ("raw_bottle_events", event(photo_sha256="not a hash"), "photo_sha256_exists_in_raw_bottle_photos"),
        ("raw_bottle_events", event(photo_sha256=PHOTO), "photo_sha256_exists_in_raw_bottle_photos"),
        ("raw_bottle_events", event(wine_id=None), "acquired_names_its_wine"),
    ],
)
def test_a_line_that_breaks_a_rule_of_the_build_is_refused(lake: Lake, table, row, rule):
    # It could never be taken out again, and no table is updated while a rule is broken.
    with pytest.raises(contracts.ContractError, match=rule):
        lake.append(table, [row])
    assert [p for p in lake.root.rglob("*") if p.is_file()] == []


def test_a_later_write_corrects_a_line_but_one_write_does_not_hold_a_key_twice(lake: Lake):
    # The build keeps the latest line of a key. Of two written together, which one that is would be left to chance.
    with pytest.raises(contracts.ContractError, match="primary_key_unique"):
        lake.append("raw_wine_records", [statement(vintage=2020), statement(vintage=2021)])
    lake.append("raw_wine_records", [statement(vintage=2020)])
    assert lake.append("raw_wine_records", [statement(vintage=2021)])


def photo(**fields):
    now = settings.utcnow()
    uri = f"hf://datasets/someone/cellar/blobs/images/{PHOTO[:2]}/{PHOTO}.jpg"
    row = {"photo_sha256": PHOTO, "hf_blob_uri": uri, "media_type": "image/jpeg", "photo_role": "haul_group"}
    row |= {"captured_at": now, "captured_at_source": "ingest", "ingested_at": now}
    return row | {"extraction_status": "skipped"} | fields


def test_a_line_may_name_a_photo_the_lake_has(lake: Lake):
    lake.append("raw_bottle_photos", [photo()])
    assert lake.append("raw_bottle_events", [event(photo_sha256=PHOTO)])


def test_a_line_too_long_to_be_read_back_is_refused(lake: Lake, monkeypatch):
    monkeypatch.setattr("wine_registry.lake._LONGEST_LINE", 2000)
    with pytest.raises(contracts.ContractError, match="too long to be read back"):
        lake.append("raw_bottle_events", [event(note="x" * 5000)])
    assert lake.files("raw_bottle_events") == []


LABEL = {"producer": "Mas Inventé", "vintage": 2020, "grapes": [], "legibility": "clear"}


@pytest.mark.parametrize(
    ("reading", "problem"),
    [
        (
            {"labels": [LABEL | {"vintage": "two thousand"}], "unread_bottles": 0},
            r"labels\[0\].vintage must be",
        ),
        (
            {"labels": [LABEL | {"vintage": 20215}], "unread_bottles": 0},
            r"labels\[0\].vintage must be at most",
        ),
        ({"labels": [LABEL | {"colour": "blue"}], "unread_bottles": 0}, r"labels\[0\].colour must be one of"),
        ({"labels": [LABEL | {"score": 97}], "unread_bottles": 0}, r"labels\[0\] has no field score"),
        ({"labels": [{"producer": "A"}], "unread_bottles": 0}, r"labels\[0\].legibility is required"),
        ({"labels": []}, "unread_bottles is required"),
        ({"labels": [], "unread_bottles": -1}, "unread_bottles must be at least 0"),
        ('{"labels": [], "unread_bottles": 0}', "extracted_json must be a object, not str"),
        ([1], "extracted_json must be a object, not list"),
    ],
)
def test_a_reading_is_checked_against_its_contract(lake: Lake, reading, problem):
    with pytest.raises(contracts.ContractError, match=problem):
        lake.append("raw_bottle_photos", [photo(extraction_status="read", extracted_json=reading)])


def test_a_reading_that_keeps_its_contract_is_taken(lake: Lake):
    reading = {"labels": [LABEL | {"grapes": ["Testone"]}], "pour_hue": None, "unread_bottles": 1}
    assert lake.append("raw_bottle_photos", [photo(extraction_status="read", extracted_json=reading)])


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


def test_a_broken_rule_names_the_first_rows_that_break_it():
    con = duckdb.connect()
    for table in ("raw_wine_records", "raw_bottle_photos"):
        columns = contracts.load(table).columns
        con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    con.execute(
        "INSERT INTO raw_wine_records (record_id, wine_id, peak_start, peak_end)"
        " SELECT 'r' || i, 'w' || i, 2030, 2020 FROM range(5) AS r (i)"
    )
    [broken] = [b for b in contracts.broken_rules(con, ["raw_wine_records"]) if "peak_in_order" in b]
    assert "5 rows break it" in broken and "record_id 'r2', wine_id 'w2'" in broken and "'r3'" not in broken


def test_a_changed_column_is_a_broken_contract():
    con = duckdb.connect()
    con.execute("CREATE TABLE raw_tasting_notes (note_id VARCHAR)")
    assert "columns are" in contracts.broken_rules(con, ["raw_tasting_notes"])[0]


def test_a_column_of_another_type_is_a_broken_contract():
    con = duckdb.connect()
    columns = contracts.load("raw_wine_records").columns | {"vintage": "DOUBLE"}
    con.execute(f"CREATE TABLE raw_wine_records ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    [problem] = contracts.broken_rules(con, ["raw_wine_records"])
    assert "['vintage DOUBLE']" in problem and "['vintage INTEGER']" in problem


def test_the_allowed_values_are_listed_with_what_they_mean():
    text = contracts.enum_text("raw_bottle_events", "event_type")
    assert text.startswith("acquired: The bottle entered the cellar.; moved: ")
    assert "; opened; consumed; " in text, "a value without a description stands alone"


def test_a_column_that_is_handed_on_is_known_here_as_covenant_knows_it():
    """Its type, description and allowed values stand in the contract below, and here in contracts/full.json."""
    known, told = codegen.tables(), ("physicalType", "logicalType", "description", "enum")
    for name in known:
        for column in contracts.load(name).properties:
            of_covenant = known[name].column(column["name"]).doc
            assert {k: column.get(k) for k in told} == {k: of_covenant.get(k) for k in told}, (
                name,
                column["name"],
            )


def test_the_extraction_model_is_built_from_the_contract():
    model = contracts.pydantic_model("raw_bottle_photos", "extracted_json")
    schema = json.dumps(model.model_json_schema())
    assert "shelf_price_usd" in schema and "pale_lemon" in schema
    fields = contracts.load("raw_bottle_photos").spec("extracted_json")["properties"][0]["items"][
        "properties"
    ]
    label = {p["name"]: None for p in fields} | {"legibility": "clear", "grapes": []}
    model.model_validate({"labels": [label], "pour_hue": None, "unread_bottles": 0})
    for wrong in ({"colour": "blue"}, {"grapes": None}):
        with pytest.raises(ValueError):
            model.model_validate({"labels": [label | wrong], "pour_hue": None, "unread_bottles": 0})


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
    after = lake.fingerprint()
    assert after != before
    # What a killed writer or a person leaves behind is not read by a build.
    folder = lake.files("raw_bottle_events")[0].parent
    (folder / "1.jsonl.ab.partial").write_text("{")
    (lake.root / "raw" / "list.docx").write_text("mine")
    assert lake.fingerprint() == after
    (lake.root / "raw" / "external_snapshots").mkdir()
    (lake.root / "raw" / "external_snapshots" / "invented.parquet").write_bytes(b"1")
    assert lake.fingerprint() != after
