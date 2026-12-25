import copy
import json
import re
import shutil
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest
import yaml

from wine_registry import codegen, contracts, products, settings, upstream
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
    (lake.root / "raw" / "external_snapshots").mkdir()
    (lake.root / "raw" / "external_snapshots" / "invented.parquet").write_bytes(
        b"an earlier version read these"
    )
    assert lake.fingerprint() == after
    lake.put_outside(b"1")
    assert lake.fingerprint() != after


# --- products --------------------------------------------------------------------------------------------------------


def test_the_products_are_as_the_contracts_say():
    assert products.problems() == []


@pytest.fixture
def product(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Callable[[dict], object]], list[str]]:
    """What is said when the product of the reference wines is changed."""

    def change(how: Callable[[dict], object]) -> list[str]:
        monkeypatch.setattr(settings, "ROOT", tmp_path)
        monkeypatch.setattr(
            settings, "CONTRACTS", shutil.copytree(contracts.CONTRACTS, tmp_path / "contracts")
        )
        path = settings.CONTRACTS / "products/reference_wines.odps.yaml"
        document = settings.read_yaml(path)
        how(document)
        path.write_text(yaml.safe_dump(document))
        return products.problems()

    return change


@pytest.mark.parametrize(
    ("how", "words"),
    [
        (lambda d: d.pop("apiVersion"), "'apiVersion' is a required property"),
        (lambda d: d["outputPorts"][0].update(version="0.0.9"), "dim_reference_wines is at 0.1.0, not 0.0.9"),
        (
            lambda d: d["outputPorts"][0].update(contractId="wines"),
            "wines is at no version: there is no such contract",
        ),
        (lambda d: d["inputPorts"].pop(1), "no product reads the source winemag"),
        (
            lambda d: d["outputPorts"].pop(),
            "dim_appellations has to be a mart, and an output port of one product, not of 0",
        ),
        (lambda d: d["outputPorts"][0].update(contractId="mart_palate"), "mart_palate has to be .* not of 2"),
    ],
)
def test_a_port_that_is_not_what_its_contract_is_is_named(product, how, words: str):
    assert re.search(words, "\n".join(product(how)))


def test_a_product_names_what_its_tables_are_made_of():
    models = {p.stem: p.read_text() for p in (settings.DBT / "models").rglob("*.sql")}
    for one in upstream.products():
        given, inputs = ({port.contract_id for port in ports} for ports in (one.outputs, one.inputs))
        read, todo = set(), list(given)
        while todo:
            sql = models[todo.pop()]
            raw, tables = (set(re.findall(rf"{name}\('(\w+)'\)", sql)) for name in ("staged", "ref"))
            others = {t for t in tables if t in contracts.names("mart")} - given
            read |= others | {name for name in raw if name in contracts.names("raw")}
            todo += tables - others - given
        assert read <= inputs, one.id
