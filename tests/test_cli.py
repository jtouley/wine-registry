import json

import pytest

from wine_registry import cli, warehouse
from wine_registry.ingest import cellar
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


def test_a_day_is_written_year_first(lake, capsys):
    with pytest.raises(SystemExit):
        cli.main(["ingest", "a.jpg", "--role", "front_label", "--purchase-date", "24/12/2026"])
    assert "'24/12/2026' is not a day written YYYY-MM-DD" in capsys.readouterr().err


def test_a_lake_is_set_up_on_this_computer_only_unless_a_dataset_is_named(lake, capsys):
    assert cli.main(["init"]) == 0
    assert lake.remote is None and "this computer only" in capsys.readouterr().out
