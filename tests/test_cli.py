import json

import duckdb
import pytest

from wine_registry import cli, warehouse
from wine_registry.enrichment import corpora, embeddings, pdo
from wine_registry.ingest import cellar, extract
from wine_registry.lake import Lake, Sync


@pytest.fixture
def builds(monkeypatch):
    done = []
    monkeypatch.setattr(warehouse, "build", lambda lake: done.append(lake.root) or "tables")
    return done


def test_one_bad_photo_does_not_stop_the_others_and_the_rest_is_built(lake, builds, monkeypatch, capsys):
    def ingest(lake, path, role, **details):
        if path.name == "bad.jpg":
            raise ValueError("not a photo")
        return {"role": role, "price": details["price"]}

    monkeypatch.setattr(cellar, "ingest_photo", ingest)
    code = cli.main(["ingest", "bad.jpg", "good.jpg", "--role", "front_label", "--price", "20"])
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
    monkeypatch.setattr(extract, "default", lambda: "reader")
    monkeypatch.setattr(cellar, "ingest_photo", lambda *args, extractor, **details: {"reader": extractor})
    option = ["--read-with-api"] if asked else []
    assert cli.main(["ingest", "a.jpg", "--role", "front_label", *option]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[: out.index("built:")])["reader"] == ("reader" if asked else None)


def test_the_labels_of_one_photo_are_answered_by_number(lake, builds, monkeypatch, capsys):
    monkeypatch.setattr(cellar, "ingest_photo", lambda *args, answers, **details: {"answers": answers})
    answers = ["--answer", "1=new", "--answer", "3=some-bottle"]
    assert cli.main(["ingest", "a.jpg", "--role", "haul_group", *answers]) == 0
    out = capsys.readouterr().out
    assert json.loads(out[: out.index("built:")])["answers"] == {"1": "new", "3": "some-bottle"}
    assert cli.main(["ingest", "a.jpg", "b.jpg", "--role", "haul_group", *answers]) == 1
    assert "one photo" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["ingest", "a.jpg", "--role", "haul_group", "--answer", "new"])


def test_fetch_gets_the_datasets_even_when_the_text_model_does_not_arrive(lake, monkeypatch, capsys):
    monkeypatch.setattr(pdo, "fetch", lambda lake: "register")
    monkeypatch.setattr(corpora, "fetch", lambda lake: "reviews")
    monkeypatch.setattr(embeddings, "fetch", lambda: "invented/model@1")
    assert cli.main(["fetch"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "pdo: register",
        "corpora: reviews",
        "text model: invented/model@1",
    ]
    assert cli.main(["fetch", "model"]) == 0
    assert capsys.readouterr().out == "text model: invented/model@1\n"

    def fails():
        raise embeddings.ModelMissing("the text model could not be downloaded")

    monkeypatch.setattr(embeddings, "fetch", fails)
    assert cli.main(["fetch"]) == 1
    out, err = capsys.readouterr()
    assert "corpora: reviews" in out and "could not be downloaded" in err


def test_nothing_is_built_when_no_photo_was_taken_in(lake, builds, capsys):
    assert cli.main(["ingest", "missing.jpg", "--role", "front_label"]) == 1
    assert builds == [] and "missing.jpg" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("sync", "code"),
    [
        (Sync("https://hub.test/commit/1", "3 new files"), 0),
        (Sync(None, "nothing to sync"), 0),
        (Sync(None, "not synced (someone/cellar: down)"), 1),
    ],
)
def test_a_sync_that_did_not_happen_is_a_failure(lake, monkeypatch, capsys, sync, code):
    monkeypatch.setattr(Lake, "push", lambda self, message: sync)
    assert cli.main(["sync"]) == code
    assert sync.detail in capsys.readouterr().out


def test_a_pull_rebuilds_the_tables(lake, builds, monkeypatch):
    monkeypatch.setattr(Lake, "pull", lambda self: 2)
    assert cli.main(["sync", "--pull"]) == 0 and builds == [lake.root]


def test_what_went_wrong_is_said_in_one_line(lake, monkeypatch, capsys):
    def broken(lake):
        raise warehouse.WarehouseError("dim_wines.window_monotonicity: 1 rows break it")

    monkeypatch.setattr(warehouse, "build", broken)
    assert cli.main(["build"]) == 1
    assert capsys.readouterr().err == "wine-registry build: dim_wines.window_monotonicity: 1 rows break it\n"


def test_a_cellar_file_is_named(lake, capsys):
    with pytest.raises(SystemExit):
        cli.main(["seed"])
    assert "required: file" in capsys.readouterr().err
    assert cli.main(["seed", "seeds/example.yaml"]) == 0
    assert json.loads(capsys.readouterr().out)["added"] == 3


@pytest.fixture
def no_text_model(monkeypatch):
    """A computer without the text model, whatever is in the cache of this one: a build would go and get it."""

    def missing(offline):
        raise FileNotFoundError("no model")

    monkeypatch.setattr(embeddings, "_snapshot", missing)
    embeddings._model.cache_clear()
    yield
    embeddings._model.cache_clear()


@pytest.mark.dbt
def test_the_tables_of_a_lake_are_checked_once_there_are_any(lake, no_text_model, capsys):
    assert cli.main(["validate"]) == 0 and "no tables built yet" in capsys.readouterr().out
    assert cli.main(["seed", "seeds/example.yaml"]) == 0 and cli.main(["build"]) == 0
    capsys.readouterr()
    assert cli.main(["validate"]) == 0
    assert "the lake's tables" in capsys.readouterr().out
    bottles = lake.root / "warehouse" / "fct_cellar_inventory.parquet"
    with duckdb.connect() as con:
        con.read_parquet(str(bottles)).project("* REPLACE ('elsewhere' AS wine_id)").create("changed")
        con.table("changed").write_parquet(str(bottles))
    assert cli.main(["validate"]) == 1
    assert "wine_is_known_or_queued" in capsys.readouterr().out
    bottles.write_bytes(b"not a table")
    assert cli.main(["validate"]) == 1
    assert capsys.readouterr().err.startswith("wine-registry validate: ")


def test_a_day_is_written_year_first(lake, capsys):
    with pytest.raises(SystemExit):
        cli.main(["ingest", "a.jpg", "--role", "front_label", "--purchase-date", "24/12/2026"])
    assert "'24/12/2026' is not a day written YYYY-MM-DD" in capsys.readouterr().err


def test_a_lake_is_set_up_on_this_computer_only_unless_a_dataset_is_named(lake, capsys):
    assert cli.main(["init"]) == 0
    assert lake.remote is None and "this computer only" in capsys.readouterr().out
