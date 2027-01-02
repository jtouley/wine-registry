"""The builds on this computer: one is in use, whoever asks holds one, and the ones that nobody holds go."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import duckdb
import pytest
from conftest import export
from covenant.ask import Input, Query

from wine_registry import builds, contracts, finished, portrait, warehouse
from wine_registry.lake import Lake

BOTTLES = "SELECT bottle_id FROM mart_cellar_current"
GIVEN = {portrait.SUBJECTS: Input("given", {"asked": "VARCHAR"})}
type Make = Callable[[str], Path]


@pytest.fixture
def make(lake: Lake, tables, tmp_path: Path) -> Make:
    """A folder as a build with dbt leaves it, with a query: its one bottle is called what it is."""

    def made(name: str) -> Path:
        away = Lake(tmp_path / f"away-{name}")
        away.root.mkdir()
        export(away, tables, name, built_at=name, raw_sha256=lake.fingerprint(), raw_files=[])
        folder = (away.root / "warehouse").rename(away.root / name)
        (folder / builds.QUERIES).mkdir()
        said = {"int_portraits": f"select '{name}' as build from \"__{portrait.SUBJECTS}\""}
        text = Query(portrait.QUERY, name, said, GIVEN, {"build": "VARCHAR"})
        (folder / builds.QUERIES / f"{portrait.QUERY}.json").write_text(text.document())
        manifest = json.loads((away.root / "manifest.json").read_text())
        digest = hashlib.sha256(text.document().encode()).hexdigest()
        manifest["outputs"] = {builds.QUERIES: {portrait.QUERY: digest}}
        (folder / "manifest.json").write_text(json.dumps(manifest))
        return folder

    return made


def use(lake: Lake, folder: Path) -> None:
    builds.put_in_use(lake, folder.rename(builds.folder_of(lake) / folder.name), made_now=True)


def bottles(con: duckdb.DuckDBPyConnection) -> list[str]:
    return [bottle for (bottle,) in con.execute(BOTTLES).fetchall()]


def asked(lake: Lake) -> list[str]:
    with closing(warehouse.connect(lake)) as con:
        return bottles(con)


def there(lake: Lake) -> set[str]:
    return {path.name for path in builds.folder_of(lake).iterdir() if path.is_dir()}


def test_a_question_reads_one_build_from_beginning_to_end(lake: Lake, make: Make):
    use(lake, make("first"))
    with warehouse.connect(lake) as con, finished.tables(lake, build=False) as reading:
        for name in ("second", "third", "fourth"):
            use(lake, make(name))
        for held in (con, reading.con):
            assert bottles(held) == ["first"]
        assert there(lake) == {"first", "third", "fourth"}
    del con, held
    assert asked(lake) == ["fourth"]
    use(lake, make("fifth"))
    assert there(lake) == {"fourth", "fifth"}, "nobody holds the first any more"


def test_questions_asked_while_builds_go_live_never_mix_two(lake: Lake, make: Make):
    use(lake, make("0"))
    made = [make(str(n)) for n in range(1, 9)]
    seen, done, wrong = set[str](), threading.Event(), list[object]()

    def ask() -> None:
        try:
            while not done.is_set():
                with warehouse.connect(lake) as con:
                    [first] = bottles(con)
                    assert bottles(con) == [first]
                    seen.add(first)
        except Exception as e:
            wrong.append(e)

    asking = [threading.Thread(target=ask) for _ in range(3)]
    for thread in asking:
        thread.start()
    for folder in made:
        use(lake, folder)
        now = asked(lake)
        assert now == [folder.name]
    done.set()
    for thread in asking:
        thread.join()
    assert not wrong
    assert len(seen) > 1, "they asked while it changed"


def test_tables_that_an_older_version_wrote_are_read_and_taken_over(lake: Lake, make: Make, tables):
    """It moves its tables into place one by one, and knows nothing of folders."""
    lake.root.mkdir(exist_ok=True)
    export(lake, tables, "old")
    assert asked(lake) == ["old"]
    with warehouse.connect(lake) as con:
        assert portrait.query(con) is None
        assert portrait.of_found(con, [(["winemag:1"], 2020)]) == [None]
    use(lake, make("new"))
    assert asked(lake) == ["new"]
    export(lake, tables, "old again")  # the older version is still running, and builds
    assert asked(lake) == ["old again"]
    (lake.root / "manifest.json").unlink()  # and is about to do so once more
    assert asked(lake) == ["old again"]
    assert builds.the_one_before(lake) is not None


@pytest.mark.usefixtures("no_text_model")
def test_the_tables_from_before_the_folders_can_be_gone_back_to(lake: Lake, tables):
    """Also when nothing read them before the first build here."""
    lake.root.mkdir(exist_ok=True)
    export(lake, tables, "old")
    warehouse.build(lake)
    (lake.root / f"warehouse/queries/{portrait.QUERY}.json").write_text("another")
    warehouse.go_back(lake)
    assert asked(lake) == ["old"]
    with warehouse.connect(lake) as con:
        assert portrait.query(con)  # its own still


def test_an_older_version_that_is_running_reads_the_new_tables(lake: Lake, make: Make):
    for name in ("first", "second"):
        use(lake, make(name))
        # What it reads: these files, by these names, as the manifest beside them describes them.
        manifest = json.loads((lake.root / "manifest.json").read_text())
        assert {*manifest["tables"]} == {*contracts.names("mart")}
        for table, said in manifest["tables"].items():
            assert warehouse.file_sha256(lake.root / "warehouse" / f"{table}.parquet") == said["sha256"]
        cellar = duckdb.read_parquet(str(lake.root / "warehouse/mart_cellar_current.parquet"))
        assert cellar.project("bottle_id").fetchall() == [(name,)]


def test_tables_that_are_no_longer_in_a_build_lose_their_second_name(lake: Lake, make: Make):
    use(lake, make("first"))
    stray = lake.root / "warehouse/mart_of_yesterday.parquet"
    stray.write_bytes(b"")
    use(lake, make("second"))
    assert not stray.exists()


def test_going_back_to_the_build_before(lake: Lake, make: Make):
    with pytest.raises(warehouse.WarehouseError, match="no build before"):
        warehouse.go_back(lake)
    use(lake, make("first"))
    with pytest.raises(warehouse.WarehouseError, match="no build before"):
        warehouse.go_back(lake)
    use(lake, make("second"))
    assert warehouse.go_back(lake) == "first"
    assert asked(lake) == ["first"] and builds.is_whole(lake)
    last = builds.made_last(lake)
    assert last and last.folder.name == "second", "what the next build may leave out is in that one"
    use(lake, make("third"))
    assert asked(lake) == ["third"]
    assert warehouse.go_back(lake) == "first" and warehouse.go_back(lake) == "third"


@pytest.mark.parametrize("cut_at", ["_point", "_name_again", "_clear"])
def test_a_build_that_is_cut_off_while_it_goes_live_leaves_one_whole_build(
    lake: Lake, make: Make, monkeypatch: pytest.MonkeyPatch, cut_at: str
):
    use(lake, make("first"))

    def cut(*_: object, **__: object) -> None:
        raise OSError("no power")

    new = make("second")
    with monkeypatch.context() as patch:
        patch.setattr(builds, cut_at, cut)
        with pytest.raises(OSError, match="no power"):
            use(lake, new)
    assert asked(lake) == ["first" if cut_at == "_point" else "second"]
    assert builds.is_whole(lake) == (cut_at == "_clear"), "else the next question builds once more"
    use(lake, make("third"))
    assert asked(lake) == ["third"] and builds.is_whole(lake)
    assert len(there(lake)) == 2


def test_nobody_else_on_the_computer_can_read_the_builds(lake: Lake, make: Make):
    use(lake, make("first"))
    assert builds.folder_of(lake).stat().st_mode & 0o777 == 0o700


def test_no_tables_are_no_build(lake: Lake):
    assert builds.hold(lake) is None
    with builds.in_use(lake) as build:
        assert build is None
