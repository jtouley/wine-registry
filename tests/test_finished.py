"""Reading the finished tables of the dataset: which commit, which files, and what happens when something is amiss."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from conftest import Tables

from wine_registry import contracts, finished, queries, settings, warehouse
from wine_registry.lake import Held, HubError, Lake

NOTE = "raw/tasting_notes/dt=2026-01-01/010203000000-0123abcd.jsonl"


class Dataset:
    """The dataset, as far as a reader sees it: one commit after another, each a folder. Counts what is asked of it."""

    def __init__(self, folder: Path, tables: Tables) -> None:
        self.folder, self.tables = folder, tables
        self.commit, self.private, self.down = "", True, False
        self.files: dict[str, None] = {NOTE: None}
        self.looks, self.fetched = 0, list[str]()

    def send(self, commit: str, *bottles: str, as_of: date | None = None) -> None:
        """Another computer syncs tables that hold these bottles."""
        self.commit = commit
        con = self.tables(mart_cellar_current=[{"bottle_id": b, "display_name": b} for b in bottles])
        known = {}
        for name in contracts.names("mart"):
            path = self.path(f"warehouse/{name}.parquet")
            con.sql(f"SELECT * FROM {name}").write_parquet(str(path))
            known[name] = {"rows": 1, "sha256": warehouse.file_sha256(path)}
        self.path("manifest.json").write_text(
            json.dumps({"as_of": (as_of or settings.today()).isoformat(), "tables": known})
        )

    def path(self, name: str) -> Path:
        path = self.folder / self.commit / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def look(self) -> Held:
        self.looks += 1
        if self.down:
            raise HubError("someone/cellar: no connection")
        return Held("someone/cellar", self.commit, self.private, self.files)

    def fetch(self, name: str, held: Held, folder: Path) -> Path:
        self.fetched.append(Path(name).stem)
        folder.mkdir(exist_ok=True)
        return Path(shutil.copy(self.folder / held.commit / name, folder))


@pytest.fixture
def elsewhere(lake: Lake, tmp_path: Path, tables: Tables, monkeypatch: pytest.MonkeyPatch) -> Dataset:
    elsewhere = Dataset(tmp_path / "hub", tables)
    elsewhere.send("1", "first")
    (lake.root / ".remote.json").write_text('{"dataset": "someone/cellar"}')
    monkeypatch.setattr(Lake, "look", lambda _: elsewhere.look())
    monkeypatch.setattr(Lake, "fetch", lambda _, *of: elsewhere.fetch(*of))
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda _: pytest.fail("a reader builds nothing"))
    finished.look_again(lake)
    return elsewhere


def bottles(lake: Lake) -> list[str]:
    with finished.tables(lake) as reading:
        return [
            name for (name,) in reading.con.execute("FROM mart_cellar_current SELECT bottle_id").fetchall()
        ]


def notes(lake: Lake) -> list[str]:
    with finished.tables(lake) as reading:
        return list(reading.notes)


def later(lake: Lake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", -1.0)


def test_only_the_table_a_question_names_is_fetched_and_only_once(lake: Lake, elsewhere: Dataset) -> None:
    assert bottles(lake) == bottles(lake) == ["first"]
    assert elsewhere.fetched == ["manifest", "mart_cellar_current"]
    finished.look_again(lake)
    assert bottles(lake) == ["first"]
    assert elsewhere.fetched == ["manifest", "mart_cellar_current"], "a restart finds them here"


def test_the_queries_of_the_package_run_on_it(lake: Lake, elsewhere: Dataset) -> None:
    with finished.tables(lake) as reading:
        assert [b["bottle_id"] for b in queries.query_cellar(reading.con)] == ["first"]
        assert reading.commit == "1"


def test_a_new_commit_is_seen_after_a_while_and_costs_only_what_changed(
    lake: Lake, elsewhere: Dataset, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = "SELECT (SELECT count(*) FROM mart_cellar_current), (SELECT count(*) FROM dim_wines)"

    def counts() -> list[tuple[int, int]]:
        with finished.tables(lake) as reading:
            return reading.con.execute(ask).fetchall()

    assert counts() == [(1, 0)]
    elsewhere.send("2", "first", "second")
    assert counts() == [(1, 0)], "it was looked at a moment ago"
    later(lake, monkeypatch)
    assert counts() == [(2, 0)]
    assert elsewhere.fetched.count("dim_wines") == 1
    kept = {p.name.split("-")[0] for p in (lake.root / ".build/finished").glob("*.parquet")}
    assert len(list((lake.root / ".build/finished").glob("*.parquet"))) == len(kept) == 2, (
        "older ones are gone"
    )


def test_a_question_that_has_begun_keeps_its_commit(
    lake: Lake, elsewhere: Dataset, monkeypatch: pytest.MonkeyPatch
) -> None:
    later(lake, monkeypatch)
    with finished.tables(lake) as reading:
        elsewhere.send("2", "first", "second")
        assert reading.con.execute("FROM mart_cellar_current SELECT bottle_id").fetchall() == [("first",)]


def test_a_table_that_does_not_match_its_checksum_is_not_used(lake: Lake, elsewhere: Dataset) -> None:
    good = elsewhere.path("warehouse/mart_cellar_current.parquet").read_bytes()
    elsewhere.path("warehouse/mart_cellar_current.parquet").write_bytes(good + b" ")
    with pytest.raises(HubError, match="mart_cellar_current did not arrive as"):
        bottles(lake)
    elsewhere.path("warehouse/mart_cellar_current.parquet").write_bytes(good)
    assert bottles(lake) == ["first"], "asked again, it is fetched again"


def test_a_table_that_was_damaged_here_is_fetched_again(lake: Lake, elsewhere: Dataset) -> None:
    assert bottles(lake) == ["first"]
    [kept] = (lake.root / ".build/finished").glob("mart_cellar_current-*.parquet")
    kept.write_bytes(b"damaged")
    assert bottles(lake) == ["first"]


def test_the_tables_built_here_are_used_when_they_are_those_of_the_dataset(
    lake: Lake, elsewhere: Dataset
) -> None:
    shutil.copytree(elsewhere.folder / "1" / "warehouse", lake.root / "warehouse")
    assert bottles(lake) == ["first"]
    assert elsewhere.fetched == ["manifest"]


def test_without_a_connection_the_last_state_is_read_and_it_says_so(
    lake: Lake, elsewhere: Dataset, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert bottles(lake) == ["first"]
    later(lake, monkeypatch)
    elsewhere.down = True
    assert bottles(lake) == ["first"]
    assert "did not answer: someone/cellar: no connection" in notes(lake)[0]


def test_without_a_connection_and_nothing_seen_before_it_is_an_error(lake: Lake, elsewhere: Dataset) -> None:
    elsewhere.down = True
    with pytest.raises(HubError, match="no connection"):
        bottles(lake)


def test_what_was_seen_of_another_dataset_is_not_shown(lake: Lake, elsewhere: Dataset) -> None:
    assert bottles(lake) == ["first"]
    (lake.root / ".remote.json").write_text('{"dataset": "someone/else"}')
    finished.look_again(lake)
    elsewhere.down = True
    with pytest.raises(HubError):
        bottles(lake)


def test_lines_that_were_not_sent_yet_are_in_the_answer(
    lake: Lake, elsewhere: Dataset, tables: Tables, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = settings.utcnow()
    lake.append(
        "raw_tasting_notes",
        [{"note_id": "1", "bottle_id": "b", "opened_at": now, "recorded_at": now, "note_text": "round"}],
    )
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda _: None)
    monkeypatch.setattr(warehouse, "connect", lambda _: tables(mart_cellar_current=[{"bottle_id": "mine"}]))
    (lake.root / "manifest.json").write_text("{}")
    assert bottles(lake) == ["mine"]
    unsent, missing = notes(lake)
    assert unsent.startswith("1 files recorded here are not in the dataset yet")
    assert missing.startswith("1 files of the dataset are not in this answer")


def test_without_a_dataset_the_tables_of_this_computer_are_read(
    lake: Lake, tables: Tables, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        warehouse, "ensure_fresh", lambda lake: (lake.root / "manifest.json").write_text("{}")
    )
    monkeypatch.setattr(warehouse, "connect", lambda _: tables(mart_cellar_current=[{"bottle_id": "mine"}]))
    assert bottles(lake) == ["mine"]


def drop_a_table(elsewhere: Dataset) -> None:
    manifest = json.loads(elsewhere.path("manifest.json").read_text())
    del manifest["tables"]["mart_cellar_current"]
    elsewhere.path("manifest.json").write_text(json.dumps(manifest))


def drop_a_column(elsewhere: Dataset) -> None:
    con, path = elsewhere.tables(), elsewhere.path("warehouse/mart_cellar_current.parquet")
    con.sql("SELECT * EXCLUDE (bottle_id) FROM mart_cellar_current").write_parquet(str(path))
    manifest = json.loads(elsewhere.path("manifest.json").read_text())
    manifest["tables"]["mart_cellar_current"]["sha256"] = warehouse.file_sha256(path)
    elsewhere.path("manifest.json").write_text(json.dumps(manifest))


@pytest.mark.parametrize("change", [drop_a_table, drop_a_column])
def test_tables_of_another_version_are_not_half_read(
    lake: Lake, elsewhere: Dataset, change: Callable[[Dataset], None]
) -> None:
    change(elsewhere)
    with pytest.raises(warehouse.WarehouseError, match="another version of wine-registry"):
        bottles(lake)


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"as_of": "2026-01-01", "tables": {"dim_wines": {}}}'])
def test_a_dataset_without_finished_tables_is_named(lake: Lake, elsewhere: Dataset, text: str) -> None:
    elsewhere.path("manifest.json").write_text(text)
    with pytest.raises(warehouse.WarehouseError, match="holds no finished tables"):
        bottles(lake)


def test_what_the_reader_should_know_comes_along(lake: Lake, elsewhere: Dataset) -> None:
    assert notes(lake) == []
    elsewhere.private, elsewhere.files = False, {NOTE: None, "profile.yaml": None}
    elsewhere.send("2", "first", as_of=date(settings.today().year - 1, 12, 31))
    finished.look_again(lake)
    public, own_settings, last_year = notes(lake)
    assert "is public" in public and "profile.yaml" in own_settings
    assert f"worked out in {settings.today().year - 1}" in last_year
