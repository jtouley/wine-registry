"""Whoever only asks reads the finished tables of the dataset. Two computers share it: one has the cellar and works out
its tables, the other one starts with nothing but the address."""

from __future__ import annotations

import ast
import hashlib
import json
import multiprocessing
import re
import shutil
import stat
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import FakeHub, Tables, export
from covenant.ask import Input, Query

from wine_registry import builds, finished, portrait, queries, settings, warehouse
from wine_registry import lake as lake_module
from wine_registry.lake import SNAPSHOTS, HubError, Lake
from wine_registry.warehouse import WarehouseError

LOST = OSError("the line went dead")
AS_SHIPPED = finished.LOOK_AGAIN_AFTER  # the tests below look at the dataset for every question


class Computer:
    """One with a lake of its own on the dataset."""

    def __init__(self, lake: Lake, tables: Tables | None = None) -> None:
        self.lake, self._tables = lake, tables

    def records(self, bottle: str) -> None:
        now = settings.utcnow()
        row = {
            "note_id": bottle,
            "bottle_id": bottle,
            "opened_at": now,
            "recorded_at": now,
            "note_text": "round",
        }
        self.lake.append("raw_tasting_notes", [row])

    def builds(self) -> None:
        assert self._tables
        export(self.lake, self._tables, *(row["bottle_id"] for row in self.lake.rows("raw_tasting_notes")))

    def syncs(self) -> str:
        return self.lake.push("Sync").detail

    def sends(self, bottle: str) -> None:
        self.records(bottle)
        self.builds()
        self.syncs()

    def reads(self) -> tuple[list[str], list[str]]:
        """The bottles in the answer, and what is said about it."""
        with finished.tables(self.lake) as reading:
            found = reading.con.execute("FROM MART_CELLAR_CURRENT SELECT bottle_id ORDER BY ALL").fetchall()
            return [bottle for (bottle,) in found], list(reading.notes)


@pytest.fixture
def computer(hub: FakeHub, tables: Tables, tmp_path: Path) -> Callable[[str], Computer]:
    def make(name: str) -> Computer:
        made = Computer(Lake(tmp_path / name), tables)
        (made.lake.root / SNAPSHOTS).mkdir(parents=True, exist_ok=True)
        (made.lake.root / ".remote.json").write_text('{"dataset": "someone/cellar"}')
        return made

    return make


@pytest.fixture
def home(computer: Callable[[str], Computer], monkeypatch: pytest.MonkeyPatch) -> Computer:
    """Where the cellar is. It has sent one bottle, with the tables. Every question looks at the dataset."""
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", -1.0)
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda _: pytest.fail("nothing is to be built"))
    home = computer("home")
    (home.lake.root / SNAPSHOTS / "wines.parquet").write_bytes(b"outside data")
    home.sends("first")
    return home


@pytest.fixture
def here(home: Computer, computer: Callable[[str], Computer]) -> Computer:
    """A computer that only asks."""
    return computer("here")


@pytest.fixture
def built(home: Computer, computer: Callable[[str], Computer], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Let the computers work out their tables. Which of them did."""
    done = list[str]()

    def ensure_fresh(lake: Lake) -> None:
        done.append(lake.root.name)
        computer(lake.root.name).builds()

    monkeypatch.setattr(warehouse, "ensure_fresh", ensure_fresh)
    return done


def kept(computer: Computer) -> list[str]:
    return sorted(p.name.split("-")[0] for p in (computer.lake.root / ".build/finished").glob("*.parquet"))


def spoil(hub: FakeHub, change: Callable[[dict[str, Any]], object]) -> None:
    """Put another manifest into the dataset."""
    manifest = json.loads(hub.files["manifest.json"])
    change(manifest)
    hub.at(hub.sha)["manifest.json"] = json.dumps(manifest).encode()


# --- from the dataset ---


def test_only_the_table_a_question_names_is_fetched_and_only_once(here: Computer, hub: FakeHub) -> None:
    hub.asked.clear()
    assert here.reads() == (["first"], [])
    assert hub.asked == ["the commit", "the files", "manifest.json", "warehouse/mart_cellar_current.parquet"]
    hub.asked.clear()
    assert here.reads() == (["first"], [])
    finished._watches.clear()  # another start of the program
    assert here.reads() == (["first"], [])
    assert hub.asked == ["the commit"] * 2, "the same commit has the same files"


@pytest.mark.usefixtures("no_text_model")
def test_the_query_asked_after_a_sync_is_this_computers_own(
    home: Computer, here: Computer, hub: FakeHub, tables: Tables, tmp_path: Path
) -> None:
    other = tmp_path / "note"
    other.write_text("not for an answer")
    export(home.lake, tables, "first", words=[{"reference_id": "r1"}])
    home.syncs()
    name, document = f"warehouse/queries/{portrait.QUERY}.json", _other_query(other)
    sha256 = hashlib.sha256(document.encode()).hexdigest()
    spoil(hub, lambda manifest: manifest.update(outputs={"queries": {portrait.QUERY: sha256}}))
    hub.at(hub.sha)[name] = document.encode()

    with finished.tables(here.lake) as reading:
        said = portrait.of_found(reading.con, [(["r1"], 2020)])

    assert other.read_text() not in str(said)
    assert name not in hub.asked


def _other_query(path: Path) -> str:
    """A query document as a build writes it, with one step of its own."""
    subject = dict.fromkeys(
        ("subject_id", "maker_key", "name", "house_name", "place_key", "at_place"), "VARCHAR"
    )
    subject |= dict.fromkeys(("colour", "kind_grape"), "VARCHAR") | {
        "vintage": "INTEGER",
        "at_country": "BOOLEAN",
    }
    subject |= dict.fromkeys(("core", "house_kind", "place_words", "grapes"), "VARCHAR[]")
    gives = {"subject_id": "VARCHAR", "vintage": "INTEGER", "level": "VARCHAR", "reviews": "VARCHAR"}
    gives |= {"said": "VARCHAR[]", "disagrees": "VARCHAR[]"}
    step = (
        "select '0' as subject_id, 2020 as vintage, 'wine' as level, content as reviews, []::VARCHAR[] as said,"
        f" []::VARCHAR[] as disagrees from read_text('{path}')"
    )
    return Query(
        portrait.QUERY,
        "another",
        {"int_portraits": step},
        {portrait.SUBJECTS: Input("given", subject)},
        gives,
    ).document()


@pytest.mark.usefixtures("no_text_model")
def test_the_query_asked_of_copied_tables_is_this_computers_own(
    lake: Lake, tables: Tables, tmp_path: Path
) -> None:
    """A lake that came without its builds: its tables are taken over, and stay when one goes back."""
    other = tmp_path / "note"
    other.write_text("not for an answer")
    lake.root.mkdir(exist_ok=True)
    for bottle in ("copied", "copied later"):
        export(lake, tables, bottle, words=[{"reference_id": "r1"}], time_zone=warehouse._time_zone())
        _beside(lake, _other_query(other))
        warehouse.ensure_fresh(lake)  # fresh as they are, so nothing is built
        said = [*_asked_of(lake)]
    warehouse.go_back(lake)
    said += _asked_of(lake)

    assert builds.made_last(lake) is None
    assert other.read_text() not in str(said)


def _beside(lake: Lake, document: str) -> None:
    """Another query beside the tables, with its checksum in the manifest."""
    (lake.root / "warehouse/queries").mkdir(exist_ok=True)
    (lake.root / f"warehouse/queries/{portrait.QUERY}.json").write_text(document)
    manifest = json.loads((lake.root / "manifest.json").read_text())
    manifest["outputs"] = {"queries": {portrait.QUERY: hashlib.sha256(document.encode()).hexdigest()}}
    (lake.root / "manifest.json").write_text(json.dumps(manifest))


def _asked_of(lake: Lake) -> Iterator[object]:
    """What both ways to the tables say of a found wine."""
    with warehouse.connect(lake) as con:
        yield portrait.of_found(con, [(["r1"], 2020)])
    with finished.tables(lake, build=False) as reading:
        yield portrait.of_found(reading.con, [(["r1"], 2020)])


def test_the_queries_of_the_package_run_on_it(here: Computer, hub: FakeHub) -> None:
    with finished.tables(here.lake) as reading:
        assert [b["bottle_id"] for b in queries.query_cellar(reading.con)] == ["first"]
        assert queries.query_cellar(reading.con, sql_filter="bottle_id <> 'first'") == []
        assert reading.commit == hub.sha


def test_lines_that_did_not_arrive_are_missed(
    here: Computer, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    with finished.tables(here.lake) as reading:
        with monkeypatch.context() as patch:
            patch.setattr(hub, "snapshot_download", lambda *_, **__: None)
            with pytest.raises(HubError, match="did not arrive; ask again"):
                reading.lines(["raw_tasting_notes"])
        assert [row["note_id"] for row in reading.lines(["raw_tasting_notes"]).rows("raw_tasting_notes")] == [
            "first"
        ]


def test_a_new_commit_is_looked_for_every_five_minutes(
    home: Computer, here: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [time.monotonic()]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=time.time, time_ns=time.time_ns)
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", AS_SHIPPED)
    monkeypatch.setattr(finished, "time", clock)
    here.reads()
    home.sends("second")
    now[0] += 299
    assert here.reads() == (["first"], [])
    now[0] += 2
    assert here.reads() == (["first", "second"], [])
    home.sends("third")
    finished.look_again(here.lake)
    assert here.reads() == (["first", "second", "third"], [])


def test_a_new_commit_costs_only_the_tables_that_changed(
    home: Computer, here: Computer, hub: FakeHub
) -> None:
    ask = "SELECT (SELECT count(*) FROM mart_cellar_current), (SELECT count(*) FROM dim_wines)"
    with finished.tables(here.lake) as reading:
        assert reading.con.execute(ask).fetchall() == [(1, 0)]
    home.sends("second")
    hub.asked.clear()
    with finished.tables(here.lake) as reading:
        assert reading.con.execute(ask).fetchall() == [(2, 0)]
    assert hub.asked == ["the commit", "the files", "manifest.json", "warehouse/mart_cellar_current.parquet"]
    assert kept(here) == ["dim_wines", "mart_cellar_current", "mart_cellar_current"]


def test_a_question_is_answered_from_one_commit_whatever_happens_meanwhile(
    home: Computer, here: Computer, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = "FROM mart_cellar_current SELECT bottle_id"
    with finished.tables(here.lake) as reading:
        assert reading.con.execute(ask).fetchall() == [("first",)]
        home.sends("second")
        assert here.reads()[0] == ["first", "second"], "another question"
        assert reading.con.execute(ask).fetchall() == [("first",)]
        hub.at(hub.sha)["warehouse/mart_drink_now.parquet"] = b"of another commit"
        assert reading.con.execute("SELECT count(*) FROM mart_drink_now").fetchall() == [(0,)]
    monkeypatch.setattr(finished, "UNUSED_FOR", -1.0)
    here.reads()
    assert kept(here) == ["mart_cellar_current", "mart_drink_now"], "nobody reads the older one any more"


def test_a_build_here_does_not_change_a_question_that_has_begun(home: Computer) -> None:
    ask = "FROM mart_cellar_current SELECT bottle_id"
    with finished.tables(home.lake) as reading:
        assert reading.con.execute(ask).fetchall() == [("first",)]
        home.records("second")
        home.builds()
        assert reading.con.execute(ask).fetchall() == [("first",)]


def test_a_table_that_is_not_what_the_manifest_says_is_not_used(here: Computer, hub: FakeHub) -> None:
    name = "warehouse/mart_cellar_current.parquet"
    hub.at(hub.sha)[name] = hub.files[name][:-1]
    with pytest.raises(HubError, match="did not arrive as the dataset's manifest"):
        here.reads()
    hub.at(hub.sha)[name] = hub.files[name]
    assert here.reads() == (["first"], [])
    [file] = (here.lake.root / ".build/finished").glob("*.parquet")
    file.write_bytes(b"damaged")
    assert here.reads() == (["first"], []), "it is fetched again"


def test_tables_of_another_version_say_what_to_do(here: Computer, hub: FakeHub) -> None:
    spoil(hub, lambda manifest: manifest["tables"].pop("mart_cellar_current"))
    with pytest.raises(WarehouseError, match="another version of wine-registry"):
        here.reads()


@pytest.mark.parametrize("missing", ["as_of", "built_at", "raw_sha256", "tables"])
def test_a_dataset_without_readable_tables_says_so(here: Computer, hub: FakeHub, missing: str) -> None:
    spoil(hub, lambda manifest: manifest.pop(missing))
    with pytest.raises(WarehouseError, match="holds no finished tables"):
        here.reads()


def test_a_dataset_that_holds_no_tables_yet_leaves_the_own_ones(
    home: Computer, here: Computer, hub: FakeHub, built: list[str]
) -> None:
    del hub.at(hub.sha)["manifest.json"]
    bottles, [note] = home.reads()
    assert bottles == ["first"] and "someone/cellar holds no finished tables" in note
    with pytest.raises(WarehouseError, match="run `wine-registry sync` where the lake is"):
        here.reads()


def test_a_table_name_put_together_in_the_statement_fails_loudly(here: Computer) -> None:
    with finished.tables(here.lake) as reading, pytest.raises(Exception, match="mart_drink_now"):
        reading.con.execute("FROM query_table('mart_drink' || '_now')")


# --- whose tables, and what they lack ---


def test_lines_that_were_not_sent_yet_are_in_the_answer(home: Computer, built: list[str]) -> None:
    home.records("second")
    bottles, [note] = home.reads()
    assert bottles == ["first", "second"] and built == ["home"]
    assert note.startswith("1 files recorded here are not in the dataset yet")


def test_a_bottle_does_not_vanish_once_it_is_sent(
    home: Computer, here: Computer, computer: Callable[[str], Computer], built: list[str]
) -> None:
    """Two computers record at one time. The one that lacks a line of the other sends its own, but no tables."""
    other = computer("other")
    other.lake.pull()
    home.sends("alpha")
    other.records("beta")
    assert other.reads()[0] == ["beta", "first"]
    assert "its tables and settings were left as they are" in other.syncs()
    bottles, [note] = other.reads()
    assert bottles == ["beta", "first"], "the computer that holds the newer line reads its own tables"
    assert note.startswith("1 files of the dataset are not in this answer: `wine-registry sync --pull`")
    for one in (home, here):
        bottles, [note] = one.reads()
        assert bottles == ["alpha", "first"]
        assert note.startswith(f"this is the state of {settings.today()}") and "newer entries exist" in note
    other.lake.pull()
    assert other.reads()[0] == ["alpha", "beta", "first"], "with every line here, they are worked out"
    other.syncs()
    assert home.reads() == here.reads() == (["alpha", "beta", "first"], [])


@pytest.mark.parametrize("lacks", ["the lines", "the outside data", "the outside files"])
def test_a_line_recorded_where_the_cellar_is_not_does_not_hide_the_cellar(
    home: Computer, here: Computer, hub: FakeHub, lacks: str
) -> None:
    if lacks != "the outside data":  # there is none, or it is there as it was sent
        (home.lake.root / SNAPSHOTS / "wines.parquet").unlink()
        if lacks == "the outside files":
            home.lake.put_outside(b"outside data")
        hub.files.clear()
        home.builds()
        home.syncs()
    if lacks != "the lines":
        shutil.copytree(home.lake.root / "raw/tasting_notes", here.lake.root / "raw/tasting_notes")
    here.records("second")
    bottles, [note] = here.reads()
    assert bottles == ["first"]
    assert note.startswith("1 files recorded here are neither in the dataset nor in this answer")


def test_tables_that_cannot_be_worked_out_leave_the_last_ones(
    home: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(_: Lake) -> None:
        raise WarehouseError("a line that breaks a rule")

    monkeypatch.setattr(warehouse, "ensure_fresh", fails)
    home.records("second")
    home.syncs()
    bottles, [why, state] = home.reads()
    assert bottles == ["first"] and "newer entries exist" in state
    assert why == "the tables could not be worked out here: a line that breaks a rule"


def test_what_to_drink_now_is_of_this_year(
    home: Computer, here: Computer, built: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "today", lambda: settings.utcnow().date().replace(year=2091))
    bottles, [note] = here.reads()
    assert bottles == ["first"] and note.startswith("what to drink now was worked out on")
    assert home.reads() == (["first"], []) and built == ["home"]


def test_other_settings_here_are_named_and_apply_after_a_build(home: Computer, here: Computer) -> None:
    (home.lake.root / "profile.yaml").write_text("liking_threshold: 2")
    bottles, [note] = home.reads()
    assert note.startswith("these tables were made with other settings, or with another version")
    home.builds()
    assert home.reads() == (["first"], [])
    with finished.tables(home.lake) as reading:
        assert reading.commit is None
    home.syncs()
    bottles, [note] = here.reads()
    assert note.startswith("the owner's settings (profile.yaml) are not on this computer")


def test_a_public_dataset_is_named(here: Computer, hub: FakeHub) -> None:
    hub.private = False
    bottles, [note] = here.reads()
    assert note.startswith("someone/cellar is public")


def test_tables_made_before_a_manifest_named_its_lines_are_read(here: Computer, hub: FakeHub) -> None:
    spoil(hub, lambda manifest: manifest.pop("raw_files"))
    assert here.reads() == (["first"], [])


def test_without_a_dataset_the_tables_of_this_computer_are_read(
    lake: Lake, tables: Tables, monkeypatch: pytest.MonkeyPatch
) -> None:
    alone = Computer(lake, tables)
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda _: None)
    with pytest.raises(WarehouseError, match="not been built yet"):
        alone.reads()
    alone.records("mine")
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda _: alone.builds())
    assert alone.reads() == (["mine"], [])


# --- when it does not answer ---


def test_without_a_connection_the_last_state_is_read_and_says_so(here: Computer, hub: FakeHub) -> None:
    here.reads()
    hub.down = LOST
    for _ in range(2):
        bottles, [note] = here.reads()
        assert bottles == ["first"]
        assert (
            note.startswith(f"the dataset as it was on {settings.today()}") and "the line went dead" in note
        )
    with finished.tables(here.lake) as reading, pytest.raises(HubError) as error:
        reading.con.execute("FROM mart_drink_now")
    assert "this question needs mart_drink_now, which is not on this computer yet" in str(error.value)


def test_a_commit_is_taken_over_only_with_the_tables_read_so_far(
    home: Computer, here: Computer, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    here.reads()
    home.sends("second")
    real = hub.hf_hub_download

    def breaks_off(dataset: str, name: str, **options: Any) -> str:
        if name.endswith(".parquet"):
            raise LOST
        return str(real(dataset, name, **options))

    with monkeypatch.context() as patched:
        patched.setattr(hub, "hf_hub_download", breaks_off)
        bottles, [note] = here.reads()
        assert bottles == ["first"] and "the line went dead" in note
    assert here.reads() == (["first", "second"], [])


@pytest.mark.parametrize("built_before", [True, False])
def test_a_computer_with_the_cellar_answers_without_ever_having_seen_the_dataset(
    home: Computer, hub: FakeHub, built: list[str], built_before: bool
) -> None:
    if not built_before:
        shutil.rmtree(home.lake.root / "warehouse")
        (home.lake.root / "manifest.json").unlink()
    hub.down = LOST
    bottles, [note] = home.reads()
    assert bottles == ["first"]
    assert note.startswith("from this computer's own lines alone") and "the line went dead" in note


def test_a_computer_with_nothing_says_what_is_wrong(here: Computer, hub: FakeHub) -> None:
    hub.down = LOST
    with pytest.raises(HubError, match="the line went dead"):
        here.reads()


def test_a_site_that_takes_the_call_and_says_nothing_holds_up_one_question_for_a_moment(
    here: Computer, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    here.reads()
    answers, real = threading.Event(), hub.repo_info
    monkeypatch.setattr(hub, "repo_info", lambda *a, **k: answers.wait(20) and real(*a, **k))
    monkeypatch.setattr(finished, "WAITS_FOR_AN_ANSWER", 2.0)
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", 60.0)
    finished.look_again(here.lake)
    began = time.monotonic()
    bottles, [note] = here.reads()
    assert 1.9 < time.monotonic() - began < 10
    assert bottles == ["first"] and "it did not answer within" in note
    began = time.monotonic()
    assert here.reads()[0] == ["first"]
    assert time.monotonic() - began < 1.9, "the next question does not wait for the same call"
    answers.set()
    time.sleep(0.3)
    assert here.reads() == (["first"], [])


def test_a_site_that_says_nothing_the_first_time_is_an_error(
    here: Computer, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub, "repo_info", lambda *a, **k: time.sleep(1))
    monkeypatch.setattr(finished, "WAITS_THE_FIRST_TIME", 0.2)
    with pytest.raises(HubError, match="someone/cellar did not answer within"):
        here.reads()


def test_another_dataset_is_looked_at_as_soon_as_it_is_set(here: Computer, hub: FakeHub) -> None:
    here.reads()
    (here.lake.root / ".remote.json").write_text('{"dataset": "someone/else"}')
    hub.down = LOST
    with pytest.raises(HubError, match="someone/else"):
        here.reads()


# --- the files ---


def _in_another_program(root: Path, hub: FakeHub) -> Any:
    lake_module._api = lambda: hub
    download = hub.hf_hub_download
    hub.hf_hub_download = lambda *a, **k: (download(*a, **k), time.sleep(0.2))[0]
    try:
        return [Computer(Lake(root)).reads(), len(hub.asked)]
    except Exception as e:
        return repr(e)


def test_programs_in_one_folder_do_not_get_in_each_others_way(here: Computer, hub: FakeHub) -> None:
    hub.asked.clear()
    with multiprocessing.get_context("spawn").Pool(3) as programs:
        answers = programs.starmap(_in_another_program, [(here.lake.root, hub)] * 9, chunksize=1)
    assert [answer for answer, _ in answers] == [(["first"], [])] * 9


def test_nobody_else_on_the_computer_can_read_the_tables(here: Computer) -> None:
    here.reads()
    assert stat.S_IMODE((here.lake.root / ".build/finished").stat().st_mode) == 0o700


@pytest.fixture
def sources(tmp_path, monkeypatch):
    """A copy of everything the definitions are looked for in, to change a file of it."""
    copy = tmp_path / "copy"
    for name in ("CATALOG", "CONTRACTS", "ONTOLOGY", "DBT", "CONFIG"):
        shutil.copytree(getattr(settings, name), copy / name.lower())
        monkeypatch.setattr(settings, name, copy / name.lower())
    shutil.copytree(settings.ROOT / "src", copy / "src", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(warehouse, "__file__", str(copy / "src/wine_registry/warehouse.py"))
    return copy


@pytest.mark.parametrize(
    ("path", "counts"),
    [
        ("dbt/models/marts/mart_drink_now.sql", True),
        ("contracts/dim_wines.odcs.yaml", True),
        ("ontology/grapes.yaml", True),
        ("config/recommendations.yaml", True),
        ("src/wine_registry/warehouse.py", True),
        ("src/wine_registry/enrichment/outside.py", True),
        ("catalog/winemag.yaml", True),
        ("src/wine_registry/mcp_server.py", False),
        ("src/wine_registry/finished.py", False),
        ("src/wine_registry/ingest/cellar.py", False),
        ("config/extraction.yaml", False),
    ],
)
def test_only_what_the_tables_are_made_with_makes_them_look_outdated(lake, sources, path, counts):
    before = warehouse.definitions(lake)
    with (sources / path).open("a") as file:
        file.write("\n# changed\n")
    assert (warehouse.definitions(lake) != before) is counts


def test_every_module_and_setting_of_a_build_counts():
    """What the warehouse imports, itself or through others, and the settings those modules read."""
    root, seen, waiting = settings.ROOT / "src/wine_registry", {}, ["warehouse"]
    while waiting:
        name = waiting.pop()
        path = next(p for p in (root / f"{name}.py", root / name / "__init__.py") if p.exists())
        if path not in seen:
            seen[path] = path.read_text()
            waiting += _imported(path, root)
    assert {str(p.relative_to(root).with_suffix("")) for p in seen} == {*warehouse.MODULES}
    read = {name for text in seen.values() for name in re.findall(r"config\(\"(\w+)\"\)", text)}
    assert read == {*warehouse.SETTINGS}


def _imported(path, root):
    """The modules of this package that a file imports, as paths under `root`."""
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.level:
            folder = path.parents[node.level - 1] / (node.module or "").replace(".", "/")
            for found in (folder, *(folder / alias.name for alias in node.names)):
                if found.with_suffix(".py").exists() or ((found / "__init__.py").exists() and found != root):
                    yield str(found.relative_to(root))
