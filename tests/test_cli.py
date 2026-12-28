import json

import duckdb
import pytest
from conftest import export
from PIL import Image

from wine_registry import cli, contracts, settings, warehouse
from wine_registry.builds import in_use
from wine_registry.enrichment import embeddings, outside, vivino
from wine_registry.ingest import api_reader, cellar, extract, wines
from wine_registry.lake import Lake, Pull, Sync

KEPT = ("--role", "front_label", "--purpose", "cellar")


@pytest.fixture
def builds(monkeypatch, tables):
    """What was built, or asked to be fresh, in order. The tables are empty."""
    done = []
    monkeypatch.setattr(warehouse, "build", lambda lake: done.append(lake.root) or "tables")
    monkeypatch.setattr(
        warehouse, "ensure_fresh", lambda lake: done.append(lake.root) or export(lake, tables)
    )
    monkeypatch.setattr(warehouse, "connect", lambda lake: tables())
    return done


def tie(lake: Lake, dataset: str = "someone/cellar") -> None:
    (lake.root / ".remote.json").write_text(json.dumps({"dataset": dataset}))


def test_one_bad_photo_does_not_stop_the_others_and_the_rest_is_built(lake, builds, monkeypatch, capsys):
    def ingest(lake, path, role, **details):
        if path.name == "bad.jpg":
            raise ValueError("not a photo")
        return {"role": role, "price": details["price"]}

    monkeypatch.setattr(cellar, "ingest_photo", ingest)
    code = cli.main(["ingest", "bad.jpg", "good.jpg", *KEPT, "--price", "20"])
    out, err = capsys.readouterr()
    assert code == 1 and "bad.jpg: not a photo" in err and len(builds) == 1
    assert json.loads(out[: out.index("built:")]) == {
        "photo": "good.jpg",
        "role": "front_label",
        "price": 20.0,
    }


@pytest.mark.parametrize("asked", [False, True])
def test_a_photo_is_sent_off_only_when_that_is_asked_for(lake, builds, monkeypatch, capsys, asked):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-FAKE")
    monkeypatch.setattr(api_reader, "ApiReader", lambda: "reader")
    answer = {"extraction_status": "ok", "messages": []}
    monkeypatch.setattr(
        cellar, "ingest_photo", lambda *args, extractor, **details: answer | {"reader": extractor}
    )
    option = ["--read-with-api"] if asked else []
    assert cli.main(["ingest", "a.jpg", *KEPT, *option]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[: out.index("built:")])["reader"] == ("reader" if asked else None)


@pytest.mark.parametrize("status", ["failed", "skipped"])
def test_a_photo_that_was_to_be_read_and_was_not_is_a_failure(lake, builds, monkeypatch, capsys, status):
    answer = {"extraction_status": status, "messages": ["The photo is stored but was not read (no answer)."]}
    monkeypatch.setattr(api_reader, "ApiReader", lambda: "reader")
    monkeypatch.setattr(cellar, "ingest_photo", lambda *args, **details: answer)
    assert cli.main(["ingest", "a.jpg", *KEPT, "--read-with-api"]) == 1
    assert "a.jpg: The photo is stored but was not read" in capsys.readouterr().err and builds
    assert cli.main(["ingest", "a.jpg", *KEPT]) == 0, "nobody asked for a reading"


def test_a_photo_without_a_purpose_is_only_stored(lake, builds, capsys, tmp_path):
    photo = tmp_path / "a.png"
    Image.new("RGB", (30, 40), "teal").save(photo)
    command = ["ingest", str(photo), "--role", "front_label"]
    assert cli.main(command) == 0
    out = capsys.readouterr().out
    stored = json.loads(out[: out.index("built:")])
    assert lake.stored_blob(stored["photo_sha256"]) and stored["extraction_status"] == "skipped"
    assert not list(lake.rows("raw_bottle_events"))
    for said in (["--price", "20"], ["--producer", "Mas Essai"], ["--read-with-api"], ["--answer", "1=new"]):
        assert cli.main([*command, *said]) == 1
        assert "--purpose" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main([*command, "--purpose", "looking"])


def test_the_purpose_and_the_producer_go_with_the_photo(lake, builds, capsys, tmp_path):
    photo, read = tmp_path / "a.png", tmp_path / "read.json"
    Image.new("RGB", (30, 40), "teal").save(photo)
    read.write_text(
        json.dumps({"labels": [{"cuvee": "Les Tests", "legibility": "clear"}], "unread_bottles": 0})
    )
    command = ["ingest", str(photo), "--role", "front_label", "--reading", str(read)]
    assert cli.main([*command, "--purpose", "past", "--producer", "Mas Essai"]) == 0
    [note] = lake.rows("raw_tasting_notes")
    assert note["own_bottle"] and note["opened_at"] is None and not list(lake.rows("raw_bottle_events"))
    assert wines.on_record(lake)[note["wine_id"]]["producer"] == "Mas Essai"


def test_the_labels_of_one_photo_are_answered_by_number(lake, builds, monkeypatch, capsys):
    monkeypatch.setattr(cellar, "ingest_photo", lambda *args, answers, **details: {"answers": answers})
    answers = ["--purpose", "cellar", "--answer", "1=new", "--answer", "3=some-bottle"]
    assert cli.main(["ingest", "a.jpg", "--role", "haul_group", *answers]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[: out.index("built:")])["answers"] == {"1": "new", "3": "some-bottle"}
    assert cli.main(["ingest", "a.jpg", "b.jpg", "--role", "haul_group", *answers]) == 1
    assert "one photo" in capsys.readouterr().err
    twice = ["--answer", "1=new", "--answer", "1=some-bottle"]
    assert cli.main(["ingest", "a.jpg", "--role", "haul_group", *twice]) == 1
    assert "one label twice" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["ingest", "a.jpg", "--role", "haul_group", "--answer", "new"])


def test_a_reading_from_a_file_goes_with_its_photo_and_nobody_else_is_asked(
    lake, builds, monkeypatch, capsys, tmp_path
):
    monkeypatch.setattr(api_reader, "ApiReader", lambda: pytest.fail("nobody asked for the API"))
    photo, read = tmp_path / "a.png", tmp_path / "read.json"
    Image.new("RGB", (30, 40), "teal").save(photo)
    label = {"producer": "Domaine Imaginaire", "vintage": 2020, "legibility": "clear"}
    read.write_text(json.dumps({"labels": [label], "unread_bottles": 0}))
    command = ["ingest", str(photo), *KEPT, "--reading", str(read)]
    version = extract.prompt_version()
    assert cli.main([*command, "--prompt-version", version]) == 0
    out = capsys.readouterr().out
    answer = json.loads(out[: out.index("built:")])
    assert answer["extraction_model"].endswith(f"@{version}") and len(answer["bottle_ids"]) == 1
    assert lake.stored_blob(answer["photo_sha256"])


@pytest.mark.parametrize(
    ("content", "more", "problem"),
    [
        ("not json", [], "read.json is not a JSON file"),
        ("[]", [], "holds no reading"),
        ('{"labels": [{"vintage": "old"}]}', [], "does not fit its schema"),
        ("{}", ["b.jpg"], "one photo"),
        ("{}", ["--read-with-api"], "not by both"),
        (None, ["--prompt-version", "v5"], "is of a --reading"),
    ],
)
def test_a_reading_that_cannot_be_taken_is_refused(
    lake, builds, monkeypatch, capsys, tmp_path, content, more, problem
):
    monkeypatch.setattr(api_reader, "ApiReader", lambda: "reader")
    photo, read = tmp_path / "a.png", tmp_path / "read.json"
    Image.new("RGB", (30, 40), "teal").save(photo)
    read.write_text(content or "")
    given = ["--reading", str(read)] if content else []
    assert cli.main(["ingest", str(photo), *more, *KEPT, *given]) == 1
    assert problem in capsys.readouterr().err and not list(lake.rows("raw_bottle_photos")) and builds == []


def test_fetch_brings_the_data_even_when_the_text_model_does_not_arrive(lake, monkeypatch, capsys):
    here = {"reviews": True, "register": True}
    monkeypatch.setattr(outside, "fetch", lambda lake: here)
    monkeypatch.setattr(embeddings, "fetch", lambda: "invented/model@1")
    assert cli.main(["fetch"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "reviews: here",
        "register: here",
        "text model: invented/model@1",
    ]
    assert cli.main(["fetch", "model"]) == 0
    assert capsys.readouterr().out == "text model: invented/model@1\n"

    here["register"] = False
    assert cli.main(["fetch", "data"]) == 1
    assert "register: not stored yet: `wine-registry refresh register`" in capsys.readouterr().out

    def fails():
        raise embeddings.ModelMissing("the text model could not be downloaded")

    monkeypatch.setattr(embeddings, "fetch", fails)
    assert cli.main(["fetch"]) == 1
    out, err = capsys.readouterr()
    assert "reviews: here" in out and "could not be downloaded" in err


def test_a_refresh_sends_what_it_stored(lake, hub, monkeypatch, capsys, tmp_path):
    def refresh(lake, source, folder):
        lake.put_outside(f"{source} from {folder}".encode())
        return {"wines": "stored"}

    monkeypatch.setattr(outside, "refresh", refresh)
    monkeypatch.setattr(outside, "check", lambda sources: None)
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda lake: None)
    assert cli.main(["refresh", "reviews", "--from", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "reviews, wines: stored",
        "on this computer only: no dataset is set",
    ]
    lake.connect_remote("someone/cellar")
    assert cli.main(["refresh", "reviews", "register"]) == 0
    assert "register, wines: stored" in capsys.readouterr().out
    assert set(hub.files.values()) == {
        f"{name}".encode() for name in (f"reviews from {tmp_path}", "reviews from None", "register from None")
    }


def test_nothing_is_built_when_no_photo_was_taken_in(lake, builds, capsys):
    assert cli.main(["ingest", "missing.jpg", "--role", "front_label"]) == 1
    assert builds == [] and "missing.jpg" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("sync", "code"),
    [
        (Sync("https://hub.test/commit/1", "3 new files", complete=True), 0),
        (Sync(None, "nothing to sync; left out, not files of the lake: raw/.DS_Store", complete=True), 0),
        (
            Sync("https://hub.test/commit/1", "1 new files; 3 files of the dataset are not on this computer"),
            1,
        ),
        (Sync(None, "not synced (someone/cellar: down)"), 1),
    ],
)
def test_a_sync_that_left_something_to_do_is_a_failure(lake, builds, monkeypatch, capsys, sync, code):
    asked = []
    monkeypatch.setattr(
        Lake, "push", lambda self, message, **options: asked.append((message, options)) or sync
    )
    tie(lake)
    assert cli.main(["sync"]) == code
    assert sync.detail in capsys.readouterr().out and builds == [lake.root], "with tables as new as the lines"
    cli.main(["sync", "--message", "Christmas", "--replace-settings", "--replace-tables"])
    assert asked == [
        ("Sync", {"replace_settings": False, "replace_tables": False}),
        ("Christmas", {"replace_settings": True, "replace_tables": True}),
    ]


def test_new_files_are_sent_even_when_the_tables_cannot_be_built(lake, monkeypatch, capsys):
    def broken(lake):
        raise warehouse.WarehouseError("a rule broke")

    monkeypatch.setattr(warehouse, "ensure_fresh", broken)
    monkeypatch.setattr(Lake, "push", lambda self, message, **options: Sync("https://hub.test/1", "sent"))
    tie(lake)
    assert cli.main(["sync"]) == 1
    said = capsys.readouterr()
    assert "https://hub.test/1: sent" in said.out and "could not be rebuilt: a rule broke" in said.err


def test_a_pull_rebuilds_the_tables_and_passes_on_what_to_know(lake, builds, monkeypatch, capsys):
    monkeypatch.setattr(Lake, "pull", lambda self: Pull(2, ["someone/cellar is public"]))
    assert cli.main(["sync", "--pull"]) == 0 and builds == [lake.root]
    said = capsys.readouterr()
    assert "2 new raw files" in said.out and said.err == "someone/cellar is public\n"


def test_a_build_can_be_taken_back(lake, tables, capsys):
    for bottle in ("one", "two"):
        export(lake, tables, bottle, built_at=bottle)
        with warehouse.connect(lake):
            pass
    assert cli.main(["build", "--back"]) == 0
    assert capsys.readouterr().out == "in use again: the tables built at one\n"
    with warehouse.connect(lake) as con:
        assert con.execute("SELECT bottle_id FROM mart_cellar_current").fetchall() == [("one",)]


def test_a_build_names_what_blocks_something_or_looks_wrong(lake, builds, monkeypatch, capsys, tables):
    def item(kind, severity, detail, n):
        return {"item_id": f"{kind}-{n:02}", "kind": kind, "severity": severity, "detail": detail}

    items = [item("missing_price", "missing_detail", "no price", 0)]
    items += [item("unknown_vintage", "blocks_enrichment", f"wine {n}", n) for n in range(12)]
    monkeypatch.setattr(warehouse, "connect", lambda lake: tables(mart_review_queue=items))
    assert cli.main(["build"]) == 0
    out = capsys.readouterr().out
    assert "to look at, unknown_vintage:\n  - wine 0\n" in out and out.endswith("  - and 2 more\n")
    assert "missing_price" not in out


def test_what_went_wrong_is_said_in_one_line(lake, monkeypatch, capsys):
    def broken(lake):
        raise warehouse.WarehouseError("dim_wines.window_monotonicity: 1 rows break it")

    monkeypatch.setattr(warehouse, "build", broken)
    assert cli.main(["build"]) == 1
    assert capsys.readouterr().err == "wine-registry build: dim_wines.window_monotonicity: 1 rows break it\n"

    def interrupted(lake):
        raise KeyboardInterrupt

    monkeypatch.setattr(warehouse, "build", interrupted)
    assert cli.main(["build"]) == 130 and capsys.readouterr().err == "wine-registry build: stopped\n"


def test_the_queue_is_as_new_as_the_lines_and_an_empty_one_says_so(lake, builds, capsys):
    assert cli.main(["drink-now"]) == 0 and builds == [lake.root]
    assert "no bottle here yet" in capsys.readouterr().err
    assert cli.main(["drink-now", "--style", "Purple"]) == 0
    assert "no bottle here goes by 'Purple'" in capsys.readouterr().err
    assert cli.main(["drink-now", "--limit", "9" * 20]) == 1
    assert "limit must be from 1 to" in capsys.readouterr().err


def test_what_an_answer_lacks_is_said_beside_it(lake, hub, builds, tables, capsys):
    lake.connect_remote("someone/cellar")
    export(lake, tables)
    lake.push("Sync")
    now = settings.utcnow()
    line = {"note_id": "1", "bottle_id": "b", "opened_at": now, "recorded_at": now, "note_text": "round"}
    lake.append("raw_tasting_notes", [line])
    assert cli.main(["drink-now"]) == 0 and builds == [lake.root]
    out, err = capsys.readouterr()
    assert json.loads(out)["queue"] == []
    assert "1 files recorded here are not in the dataset yet" in err


def test_the_most_credits_to_spend_are_passed_on(lake, monkeypatch, capsys):
    monkeypatch.setattr(vivino, "fill", lambda lake, max_credits: {"most": max_credits})
    assert cli.main(["vivino-fill", "--max-credits", "7"]) == 0
    assert json.loads(capsys.readouterr().out) == {"most": 7}
    with pytest.raises(SystemExit):
        cli.main(["vivino-fill"])


def test_a_cellar_file_is_named(lake, capsys):
    with pytest.raises(SystemExit):
        cli.main(["seed"])
    assert "required: file" in capsys.readouterr().err
    assert cli.main(["seed", "seeds/example.yaml", "--check"]) == 0
    seen = json.loads(capsys.readouterr().out)
    assert [b["name"] for b in seen["bottles"]][1:] == [
        "2016 Bodega Inventada Rioja Reserva",
        "Casa Fittizia Prosecco",
    ]
    assert not lake.files("raw_bottle_events") and not lake.files("raw_wine_records")
    assert cli.main(["seed", "seeds/example.yaml"]) == 0
    loaded = json.loads(capsys.readouterr().out)
    assert loaded["added"] == 3 and loaded["bottles"] == seen["bottles"]


def test_a_correction_shows_old_and_new_and_is_recorded_once_agreed(lake, monkeypatch, capsys):
    bottle_id = cellar.add_bottle(lake, producer="Maison Inventée", vintage=2023, price=30)["bottle_id"]
    cellar.add_bottle(lake, producer="Maison Inventée", vintage=2023)
    lines = [*lake.rows("raw_wine_records"), *lake.rows("raw_bottle_events")]
    correct = ["correct", bottle_id, "producer=Maison Trouvée", "price=35"]
    monkeypatch.setattr("builtins.input", lambda question: "")
    assert cli.main(correct) == 1
    said = capsys.readouterr()
    assert "producer: Maison Inventée -> Maison Trouvée\nprice: 30 -> 35\n" in said.out
    assert "this holds for 1 more of its bottles" in said.out and "nothing was written" in said.err

    def nobody(question):
        raise EOFError

    monkeypatch.setattr("builtins.input", nobody)
    assert cli.main(correct) == 130
    assert [*lake.rows("raw_wine_records"), *lake.rows("raw_bottle_events")] == lines
    monkeypatch.setattr("builtins.input", lambda question: "y")
    assert cli.main(correct) == 0
    after = [*lake.rows("raw_wine_records"), *lake.rows("raw_bottle_events")]
    assert len(after) == len(lines) + 2 and all(line in after for line in lines), (
        "nothing on record was changed"
    )
    assert cellar.bottle_state(lake, bottle_id)["purchase_price_usd"] == 35


def test_a_bottle_is_corrected_with_the_words_of_a_cellar_file(lake, capsys):
    bottle_id = cellar.add_bottle(lake, producer="Maison Inventée", vintage=2023)["bottle_id"]
    changed = ["vintage=2022", "grapes=[Merlot]", "purchase_date=2025-01-15", "merchant=The Example Shop"]
    assert cli.main(["correct", bottle_id, *changed, "--yes"]) == 0
    out = capsys.readouterr().out
    assert "vintage: 2023 -> 2022" in out
    state = json.loads(out[out.index("{") :])["state"]
    assert (state["purchase_date"], state["merchant"]) == ("2025-01-15", "The Example Shop")
    assert wines.on_record(lake)[state["wine_id"]]["vintage"] == 2022
    for wrong in ("vintage", "=2022", "grapes=[Merlot"):
        with pytest.raises(SystemExit):
            cli.main(["correct", bottle_id, wrong])


@pytest.mark.dbt
def test_the_tables_of_a_lake_are_checked_once_there_are_any(lake, no_text_model, capsys):
    assert cli.main(["validate"]) == 0 and "no tables built yet" in capsys.readouterr().out
    assert cli.main(["seed", "seeds/example.yaml"]) == 0 and cli.main(["build"]) == 0
    capsys.readouterr()
    assert cli.main(["validate"]) == 0
    assert "the lake's tables" in capsys.readouterr().out
    with in_use(lake) as build:
        bottles = build.table("fct_cellar_inventory")
    with duckdb.connect() as con:
        con.read_parquet(str(bottles)).project("* REPLACE ('elsewhere' AS wine_id)").create("changed")
        con.table("changed").write_parquet(str(bottles))
    assert cli.main(["validate"]) == 1
    assert "wine_is_known_or_queued" in capsys.readouterr().out
    bottles.write_bytes(b"not a table")
    assert cli.main(["validate"]) == 1
    assert capsys.readouterr().err.startswith("wine-registry validate: ")


@pytest.mark.dbt
def test_validate_judges_the_line_of_a_key_that_the_tables_keep(
    lake, no_text_model, photo, capsys, monkeypatch
):
    cellar.store_photo(lake, photo, "front_label")
    label = {"producer": "Domaine Invente", "vintage": 2020, "legibility": "clear"}
    reading = {"labels": [label], "unread_bottles": 0}
    cellar.ingest_photo(lake, photo, "front_label", purpose="cellar", reading=reading)
    assert len(list(lake.rows("raw_bottle_photos"))) == 2
    [first, *_] = lake.files("raw_bottle_photos")
    # Lines written at one time: the base model picks one of them by their other values.
    for name, model in [("tied-1", "b"), ("tied-2", "a"), ("tied-3", "c")]:
        tied = json.loads(first.read_text()) | {
            "extraction_model": model,
            "ingested_at": "2098-01-01T00:00:00",
        }
        first.with_name(f"{name}.jsonl").write_text(json.dumps(tied) + "\n")
    assert cli.main(["build"]) == 0
    capsys.readouterr()
    judged: list[tuple] = []
    broken_rules = contracts.broken_rules

    def look(con, tables):
        judged.extend(con.execute("SELECT * FROM raw_bottle_photos").fetchall())
        return broken_rules(con, tables)

    monkeypatch.setattr(contracts, "broken_rules", look)
    assert cli.main(["validate"]) == 0, capsys.readouterr().out
    with duckdb.connect(str(lake.root / ".build/registry.duckdb"), read_only=True) as con:
        assert judged == con.execute("SELECT * FROM raw_bottle_photos").fetchall()
    # A later line that breaks a rule is the one that counts. `append` refuses such a line, so it is written by hand.
    later = json.loads(first.read_text()) | {"media_type": "text/plain", "ingested_at": "2099-01-01T00:00:00"}
    first.with_name("later.jsonl").write_text(json.dumps(later) + "\n")
    capsys.readouterr()
    assert cli.main(["validate"]) == 1
    out = capsys.readouterr().out
    assert "media_type_allowed_values" in out and "primary_key_unique" not in out


@pytest.mark.dbt
def test_a_bottle_without_a_vintage_asks_for_a_photo(lake, no_text_model, capsys):
    assert cli.main(["seed", "seeds/example.yaml"]) == 0 and cli.main(["build"]) == 0
    capsys.readouterr()
    assert cli.main(["reminders"]) == 0
    [asked] = json.loads(capsys.readouterr().out)
    assert "neck label" in asked["text"]
    assert cli.main(["drink-now"]) == 0
    answer = json.loads(capsys.readouterr().out)
    [undated] = answer["without_a_window"]
    assert [r["wine_id"] for r in answer["reminders"]] == [asked["wine_id"]] == [undated["wine_id"]]


def test_a_day_is_written_year_first(lake, capsys):
    with pytest.raises(SystemExit):
        cli.main(["ingest", "a.jpg", "--role", "front_label", "--purchase-date", "24/12/2026"])
    assert "'24/12/2026' is not a day written YYYY-MM-DD" in capsys.readouterr().err


def test_setting_up_says_what_the_lake_syncs_with(lake, monkeypatch, capsys):
    asked, missing = [], 0

    def connect(self, dataset, *, create):
        asked.append((dataset, create))
        tie(self, dataset)
        return missing

    monkeypatch.setattr(Lake, "connect_remote", connect)
    assert cli.main(["init"]) == 0
    assert lake.remote is None and "this computer only" in capsys.readouterr().out
    assert cli.main(["init", "--create"]) == 1 and "--remote" in capsys.readouterr().err
    assert cli.main(["init", "--remote", "someone/first", "--create"]) == 0
    assert capsys.readouterr().out == f"{lake.root} syncs with someone/first\n"
    assert cli.main(["init"]) == 0 and "syncs with someone/first" in capsys.readouterr().out
    missing = 3
    assert cli.main(["init", "--remote", "someone/second"]) == 0
    said = capsys.readouterr().out
    assert "until now it synced with someone/first" in said and "3 files" in said and "sync --pull" in said
    assert asked == [("someone/first", True), ("someone/second", False)]
    (lake.root / ".remote.json").write_text("{")
    assert cli.main(["init"]) == 1 and "damaged" in capsys.readouterr().err
    assert cli.main(["init", "--remote", "someone/second"]) == 0
