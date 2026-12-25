"""Outside data: asked for once, stored as sent, and read from what is stored. Every wine here is invented."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import warnings
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pyarrow.parquet as pq
import pytest
import yaml
from conftest import FakeHub, zipped

from wine_registry import cli, settings, warehouse
from wine_registry.enrichment import EnrichmentError, SnapshotWarning, outside
from wine_registry.lake import Lake, LakeError

CSV = b"id,name\n1,Invented\n2,Made up\n"
WINES = [("1", "Invented"), ("2", "Made up")]
RATINGS = b"WineID,UserID,Rating\n1,71,4.5\n1,72,4.5\n1,73,3.0\n2,71,5.0\n"
ADDRESS = "https://example.org/wines"
Catalog = Callable[..., None]
REAL = settings.CATALOG


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parquet(query: str) -> bytes:
    out = io.BytesIO()
    pq.write_table(duckdb.sql(query).to_arrow_table(), out)
    return out.getvalue()


def file(data: bytes, **more: str) -> dict[str, str]:
    return {"url": ADDRESS, "sha256": sha(data), "read": "read_csv({file}, header=true)"} | more


class Publisher:
    """Answers downloads from memory, and remembers who asked for what."""

    def __init__(self) -> None:
        self.answers: dict[str, httpx.Response] = {}
        self.asked: list[str] = []
        self.clients: set[str] = set()
        self.takes = 0.0

    def sends(self, data: bytes, url: str = ADDRESS) -> None:
        self.answers[url] = httpx.Response(200, content=data)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        time.sleep(self.takes)
        self.clients.add(request.headers["User-Agent"])
        return self.answers[str(request.url)]


@pytest.fixture
def publisher(monkeypatch: pytest.MonkeyPatch) -> Publisher:
    """One that sends `CSV`, until told otherwise."""
    publisher = Publisher()
    publisher.sends(CSV)
    client = httpx.Client(transport=httpx.MockTransport(publisher.handle))
    monkeypatch.setattr(
        httpx, "stream", lambda method, url, headers, **_: client.stream(method, url, headers=headers)
    )
    return publisher


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Catalog:
    """The catalog holds one source, "invented", with one file: `CSV`. Call it to have another one in its place, or
    `beside` it."""
    base = {
        "title": "Invented wines",
        "version": "1",
        "licence": {"id": "cc0-1.0", "name": "CC0 1.0", "stated_at": "its page"},
        "citation": "Nobody (2026)",
    }

    def write(
        files: Mapping[str, Any], source: str = "invented", *, beside: bool = False, **more: Any
    ) -> None:
        folder = settings.CATALOG if beside else tmp_path / f"catalog-{len(list(tmp_path.glob('catalog-*')))}"
        folder.mkdir(exist_ok=beside)
        entry = {**base, "id": source, "source": {"landing_url": ADDRESS, "files": dict(files)}}
        entry |= {"contracts": {source: [*files]}, **more}
        (folder / f"{source}.yaml").write_text(yaml.safe_dump(entry, sort_keys=False))
        monkeypatch.setattr(settings, "CATALOG", folder)

    write({"wines": file(CSV)})
    return write


@pytest.fixture
def shared(tmp_path: Path, hub: FakeHub) -> tuple[Lake, Lake]:
    """The lakes of two computers, both with nothing in them, and one dataset."""
    lakes = Lake(tmp_path / "first"), Lake(tmp_path / "second")
    for lake in lakes:
        lake.connect_remote("someone/cellar")
    return lakes


def rows(lake: Lake, source: str = "invented") -> list[tuple[Any, ...]]:
    made = outside.records(lake, source)
    assert made, "the source is not here"
    return duckdb.execute("FROM read_parquet(?)", [str(made[source].path)]).fetchall()


def raw_files(lake: Lake) -> set[str]:
    return {p.relative_to(lake.root).as_posix() for p in (lake.root / "raw").rglob("*") if p.is_file()}


# --- asked for once -------------------------------------------------------------------------------------------------


def test_a_file_is_asked_for_once_and_stored_as_sent(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    assert outside.fetch(lake) == {"invented": False} and not publisher.asked, "fetch asks no publisher"
    before = settings.utcnow()
    assert outside.refresh(lake, "invented") == {"wines": f"stored, from {ADDRESS}"}
    assert (lake.root / "raw/outside" / sha(CSV)).read_bytes() == CSV
    [line] = lake.rows("raw_outside_files")
    assert {
        k: v
        for k, v in line.items()
        if v is not None and k not in ("record_id", "recorded_at", "retrieved_at")
    } == {
        "source": "invented",
        "sha256": sha(CSV),
        "size": len(CSV),
        "url": ADDRESS,
        "licence": "cc0-1.0",
        "version": "1",
    }
    assert before.isoformat() <= line["retrieved_at"] <= line["recorded_at"]
    assert rows(lake) == WINES
    assert outside.refresh(lake, "invented") == {"wines": "was stored already"}
    assert publisher.asked == [ADDRESS] and publisher.clients == {settings.USER_AGENT}


def test_another_way_of_reading_is_a_build_and_no_download(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    outside.refresh(lake, "invented")
    first = outside.records(lake, "invented")
    made = first["invented"].path.stat().st_mtime_ns
    assert outside.records(lake, "invented") == first and first["invented"].files == (sha(CSV),)
    catalog({"wines": file(CSV, url="https://example.org/moved")})
    assert outside.records(lake, "invented") == first, "the same file at another address is the same file"
    assert first["invented"].path.stat().st_mtime_ns == made, "made once"
    catalog({"wines": file(CSV, read="read_csv({file}, header=false, all_varchar=true)")})
    assert rows(lake) == [("id", "name"), *WINES]
    assert outside.records(lake, "invented")["invented"].pin != first["invented"].pin
    assert publisher.asked == [ADDRESS] and len(raw_files(lake)) == 2


def test_a_new_pin_is_a_new_file_beside_the_old_one(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    outside.refresh(lake, "invented")
    old = raw_files(lake)

    longer = CSV + b"3,Newer\n"
    catalog({"wines": file(longer)})
    with pytest.warns(SnapshotWarning, match=f"left out.*{sha(CSV)}.*wine-registry refresh invented"):
        assert outside.records(lake, "invented") == {}
    publisher.sends(longer)
    outside.refresh(lake, "invented")
    assert rows(lake)[-1] == ("3", "Newer")
    assert old < raw_files(lake) and (lake.root / "raw/outside" / sha(CSV)).read_bytes() == CSV


def test_a_large_file_is_stored_as_a_cut_that_says_how_it_was_made(
    lake: Lake, publisher: Publisher, catalog: Catalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = zipped("ratings.csv", RATINGS)
    cut = "SELECT WineID, Rating, count(*) AS ratings FROM ratings GROUP BY ALL ORDER BY ALL"
    catalog({"ratings": file(sent, member="ratings.csv", cut=cut)})
    publisher.sends(sent)
    outside.refresh(lake, "invented")
    [line] = lake.rows("raw_outside_files")
    stored = (lake.root / "raw/outside" / line["sha256"]).read_bytes()
    assert stored == b"WineID,Rating,ratings\n1,3.0,1\n1,4.5,2\n2,5.0,1\n", "no number of a user is kept"
    assert (line["cut_from_sha256"], line["cut_from_size"]) == (sha(sent), len(sent))
    assert rows(lake) == [("1", "3.0", "1"), ("1", "4.5", "2"), ("2", "5.0", "1")]

    # Whoever has the publisher's file makes the same cut with the query of the line, and nothing else.
    (tmp_path / "ratings.csv").write_bytes(RATINGS)
    monkeypatch.chdir(tmp_path)
    duckdb.execute(f"COPY ({line['cut_query']}) TO 'again.csv' (FORMAT csv, HEADER)")
    assert (tmp_path / "again.csv").read_bytes() == stored

    catalog(
        {"ratings": file(sent, member="ratings.csv", cut="SELECT DISTINCT WineID FROM ratings")},
    )
    with pytest.warns(SnapshotWarning):
        assert outside.records(lake, "invented") == {}, "another cut is another table"


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        (
            httpx.Response(200, content=b"<html>quota exceeded</html>"),
            "checksum is not the pinned one.*Nothing was stored",
        ),
        (httpx.Response(404), "answered 404$"),
        (
            httpx.Response(429),
            "answered 429. The site .* wait a few minutes and try again; .* another connection",
        ),
    ],
)
def test_a_failed_download_says_why_and_stores_nothing(
    lake: Lake, publisher: Publisher, catalog: Catalog, answer: httpx.Response, words: str
) -> None:
    publisher.answers[ADDRESS] = answer
    with pytest.raises(EnrichmentError, match=words):
        outside.refresh(lake, "invented")
    assert not (lake.root / "raw").exists()
    left = [p.name for p in (lake.root / ".build").rglob("*") if p.is_file()]
    assert left == ["outside.lock"], "the half-done download is cleaned up"


def test_a_cut_of_a_file_that_is_not_packed(lake: Lake, publisher: Publisher, catalog: Catalog) -> None:
    catalog({"wines": file(CSV, cut="SELECT max(id) AS last FROM wines")})
    outside.refresh(lake, "invented")
    assert rows(lake) == [("2",)] and sha(CSV) not in {
        line["sha256"] for line in lake.rows("raw_outside_files")
    }


def test_two_packed_files_may_have_the_same_name_inside(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    sent = {part: zipped("data/wines.csv", b"name\n%s\n" % part.encode()) for part in ("one", "two")}
    files = {
        part: file(data, url=f"{ADDRESS}/{part}", member="data/wines.csv") for part, data in sent.items()
    }
    catalog(files)
    for part, data in sent.items():
        publisher.sends(data, f"{ADDRESS}/{part}")
    outside.refresh(lake, "invented")
    assert rows(lake) == [("one",), ("two",)]


def test_a_file_that_is_on_disk_already_is_taken_from_there(
    lake: Lake, publisher: Publisher, catalog: Catalog, tmp_path: Path
) -> None:
    folder = tmp_path / "downloads"
    (folder / "a folder").mkdir(parents=True)
    (folder / "other.csv").write_bytes(b"id\n")
    with pytest.raises(EnrichmentError, match=f"no file in .*downloads has the checksum {sha(CSV)}"):
        outside.refresh(lake, "invented", folder)
    (folder / "wines (1).csv").write_bytes(CSV)
    outside.refresh(lake, "invented", folder)
    [line] = lake.rows("raw_outside_files")
    assert line["retrieved_at"] is None and rows(lake) and not publisher.asked


@pytest.mark.parametrize("cut", [{}, {"cut": "SELECT max(id) AS last FROM wines"}], ids=["as sent", "cut"])
def test_a_refresh_that_stopped_before_the_line_does_not_ask_again(
    lake: Lake, publisher: Publisher, catalog: Catalog, monkeypatch: pytest.MonkeyPatch, cut: dict[str, str]
) -> None:
    catalog({"wines": file(CSV, **cut)})
    with monkeypatch.context() as patched, pytest.raises(OSError, match="disk full"):
        patched.setattr(Lake, "append", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        outside.refresh(lake, "invented")
    assert outside.records(lake, "invented") == {}, "a file without its line is not taken for a stored one"
    [done] = outside.refresh(lake, "invented").values()
    assert done.startswith("stored, from ") and rows(lake)
    assert publisher.asked == [ADDRESS] and not list((lake.root / ".build/arrived").iterdir())


def test_a_line_without_its_file_does_not_count(lake: Lake, publisher: Publisher, catalog: Catalog) -> None:
    outside.refresh(lake, "invented")
    (lake.root / "raw/outside" / sha(CSV)).unlink()
    assert outside.fetch(lake) == {"invented": False}
    assert outside.refresh(lake, "invented") == {"wines": f"stored, from {ADDRESS}"}
    assert rows(lake) and len(publisher.asked) == 2


def test_two_refreshes_at_once_ask_once(lake: Lake, publisher: Publisher, catalog: Catalog) -> None:
    publisher.takes = 0.3
    done: list[dict[str, str]] = []
    both = [threading.Thread(target=lambda: done.append(outside.refresh(lake, "invented"))) for _ in range(2)]
    for one in both:
        one.start()
    for one in both:
        one.join()
    assert sorted(d["wines"] for d in done) == [f"stored, from {ADDRESS}", "was stored already"]
    assert publisher.asked == [ADDRESS] and len(list(lake.rows("raw_outside_files"))) == 1


def test_a_file_that_changes_while_it_is_read_is_not_stored(
    lake: Lake, publisher: Publisher, catalog: Catalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (changed := tmp_path / "wines.csv").write_bytes(CSV + b"3,Late\n")
    monkeypatch.setattr(outside, "_on_disk", lambda *_: changed)
    with pytest.raises(EnrichmentError, match="changed while it was read; nothing was stored"):
        outside.refresh(lake, "invented", tmp_path)
    assert not (lake.root / "raw").exists()


@pytest.mark.parametrize(
    ("licence", "missing"),
    [
        (None, ["id", "name", "stated_at"]),
        ("CC0 1.0", ["id", "name", "stated_at"]),
        ({"id": "unknown", "name": "Unknown", "stated_at": "nowhere"}, ["id", "name"]),
        ({"id": "cc0-1.0", "name": "CC0 1.0", "stated_at": ""}, ["stated_at"]),
    ],
)
def test_no_stated_licence_no_use(
    lake: Lake,
    publisher: Publisher,
    catalog: Catalog,
    capsys: pytest.CaptureFixture[str],
    licence: Any,
    missing: list[str],
) -> None:
    catalog({"wines": file(CSV)}, "nameless", beside=True, licence=licence)
    assert cli.main(["validate"]) == 1
    told = capsys.readouterr().out
    assert [k for k in ("id", "name", "stated_at") if f"nameless.yaml: licence.{k} is not" in told] == missing
    assert cli.main(["refresh", "invented", "nameless"]) == 1
    assert "nameless.yaml" in capsys.readouterr().err
    with pytest.raises(EnrichmentError, match="nameless.yaml"):
        outside.refresh(lake, "nameless")
    assert not publisher.asked and not (lake.root / "raw").exists()


def test_each_file_is_read_for_one_contract_that_is_there(catalog: Catalog) -> None:
    catalog({"wines": file(CSV), "more": file(CSV)}, contracts={"winemag": ["wines", "wines"], "nothing": []})
    assert [said.partition(".yaml")[2] for said in outside.problems("invented")] == [
        " names contracts/outside/nothing.odcs.yaml, which is not there",
        ": contracts names none of the source's own name, which says how many rows it has",
        ": contracts has to name each file once: ['more', 'wines'], not ['wines', 'wines']",
    ]


def test_an_unknown_source_is_named(lake: Lake) -> None:
    with pytest.raises(EnrichmentError, match="no source called 'vivino': eambrosia_pdo, winemag, xwines"):
        outside.refresh(lake, "vivino")


# --- kept in the owner's dataset ------------------------------------------------------------------------------------


def test_another_computer_gets_it_from_the_dataset(
    shared: tuple[Lake, Lake], publisher: Publisher, catalog: Catalog
) -> None:
    first, second = shared
    assert outside.fetch(second) == {"invented": False}
    outside.refresh(first, "invented")
    assert first.push("Outside data").commit_url
    assert outside.fetch(second) == {"invented": True}
    assert rows(second) == rows(first) and raw_files(second) == raw_files(first)
    assert publisher.asked == [ADDRESS]


def test_a_refresh_looks_in_the_dataset_first(
    shared: tuple[Lake, Lake], publisher: Publisher, catalog: Catalog
) -> None:
    first, second = shared
    outside.refresh(first, "invented")
    first.push("Outside data")
    assert outside.refresh(second, "invented") == {"wines": "was stored already"}
    assert publisher.asked == [ADDRESS]


def test_a_file_the_dataset_has_without_a_line_is_not_asked_for(
    shared: tuple[Lake, Lake], publisher: Publisher, catalog: Catalog, hub: FakeHub
) -> None:
    hub.files[f"raw/outside/{sha(CSV)}"] = CSV
    outside.refresh(shared[0], "invented")
    [line] = shared[0].rows("raw_outside_files")
    assert (line["sha256"], line["retrieved_at"]) == (sha(CSV), None) and not publisher.asked


@pytest.fixture
def three_files(publisher: Publisher, catalog: Catalog, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The source "invented", and beside it "later" with two files. The publisher has all but the last of them."""
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda lake: None)
    sent = {part: f"name\n{part}\n".encode() for part in ("one", "two")}
    files = {part: file(data, url=f"{ADDRESS}/{part}") for part, data in sent.items()}
    catalog(files, "later", beside=True)
    publisher.sends(sent["one"], f"{ADDRESS}/one")
    publisher.answers[f"{ADDRESS}/two"] = httpx.Response(503)
    return {"invented": sha(CSV), **{part: sha(data) for part, data in sent.items()}}


def test_what_is_stored_is_sent_although_a_later_file_fails(
    lake: Lake, hub: FakeHub, publisher: Publisher, three_files: dict[str, str], tmp_path: Path
) -> None:
    lake.connect_remote("someone/cellar")
    assert cli.main(["refresh", "invented", "later"]) == 1
    there = {name for name in hub.files if name.startswith("raw/outside/")}
    assert there == {f"raw/outside/{three_files[name]}" for name in ("invented", "one")}
    assert hub.commits[0][-1].startswith("raw/outside_files/") and len(hub.commits) == 2, (
        "one for each source"
    )

    # Another computer asks for the one that is missing, and for nothing else.
    other = Lake(tmp_path / "other")
    other.connect_remote("someone/cellar")
    publisher.asked.clear()
    publisher.sends(b"name\ntwo\n", f"{ADDRESS}/two")
    outside.refresh(other, "invented")
    outside.refresh(other, "later")
    assert publisher.asked == [f"{ADDRESS}/two"] and rows(other, "later") == [("one",), ("two",)]


def test_every_name_is_checked_before_the_first_is_asked_for(
    lake: Lake, publisher: Publisher, three_files: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["refresh", "invented", "latter"]) == 1
    assert "no source called 'latter'" in capsys.readouterr().err and not publisher.asked


def test_a_source_is_here_when_all_its_files_are(
    lake: Lake, publisher: Publisher, three_files: dict[str, str]
) -> None:
    with pytest.raises(EnrichmentError, match="503"):
        outside.refresh(lake, "later")
    assert outside.fetch(lake) == {"invented": False, "later": False}
    with pytest.warns(SnapshotWarning, match="later is left out"):
        assert outside.records(lake, "later") == {}


def test_a_public_dataset_is_told_of(
    shared: tuple[Lake, Lake],
    hub: FakeHub,
    publisher: Publisher,
    catalog: Catalog,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub.private = False
    outside.fetch(shared[0])
    assert "someone/cellar is public" in capsys.readouterr().err
    outside.refresh(shared[0], "invented")
    assert "someone/cellar is public" in capsys.readouterr().err


def test_fetch_brings_the_outside_files_and_nothing_else(
    shared: tuple[Lake, Lake], publisher: Publisher, catalog: Catalog, hub: FakeHub
) -> None:
    hub.files |= {
        "profile.yaml": b"{}",
        "raw/tasting_notes/dt=2026-01-01/010203000000-0123abcd.jsonl": b"{}\n",
        "raw/external_snapshots/invented-1.parquet": b"a table from before the files were stored",
    }
    outside.fetch(shared[1])
    assert not (shared[1].root / "raw").exists() and not (shared[1].root / "profile.yaml").exists()


def test_nothing_is_made_from_a_damaged_file(lake: Lake, publisher: Publisher, catalog: Catalog) -> None:
    outside.refresh(lake, "invented")
    (lake.root / "raw/outside" / sha(CSV)).write_bytes(CSV.replace(b"Made up", b"Changed"))
    with pytest.raises(LakeError, match=f"damaged: raw/outside/{sha(CSV)}. Delete that"):
        outside.records(lake, "invented")


def test_a_damaged_file_is_neither_called_stored_nor_sent_and_there_is_a_way_out(
    shared: tuple[Lake, Lake], hub: FakeHub, publisher: Publisher, catalog: Catalog
) -> None:
    first, second = shared
    outside.refresh(first, "invented")
    kept = first.root / "raw/outside" / sha(CSV)
    kept.write_bytes(CSV[:-3])
    way_out = "damaged: .* Delete that, then run `wine-registry refresh invented`"
    for asks in (lambda: outside.fetch(first), lambda: outside.refresh(first, "invented")):
        with pytest.raises(LakeError, match=way_out):
            asks()
    said = first.push("Sync")
    assert not said.complete and "not sent, nor the tables: damaged" in said.detail
    assert [name.split("/")[1] for name in hub.files] == ["outside_files"], "the rest is sent"

    assert first.put_outside(CSV) == sha(CSV) and kept.read_bytes() == CSV, "storing it again repairs it"
    assert first.push("Sync").complete
    outside.fetch(second)
    kept = second.root / "raw/outside" / sha(CSV)
    kept.write_bytes(b"")
    with pytest.raises(LakeError, match=way_out):
        outside.refresh(second, "invented")
    kept.unlink()
    assert outside.refresh(second, "invented") == {"wines": "was stored already"}
    assert publisher.asked == [ADDRESS], "the dataset had it"


# --- what is read ---------------------------------------------------------------------------------------------------


def test_a_table_from_before_the_files_were_stored_is_not_read(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert outside.records(lake, "invented") == {}, "never stored is no reason to warn"
    (older := lake.root / "raw/external_snapshots/invented-0123456789ab.parquet").parent.mkdir(parents=True)
    older.write_bytes(b"a table")
    with pytest.warns(SnapshotWarning, match=f"left out.*{older.name}.*wine-registry refresh invented"):
        assert outside.records(lake, "invented") == {}


def test_each_contract_gets_the_files_it_names(lake: Lake, publisher: Publisher, catalog: Catalog) -> None:
    sent = {"old": b"name\nOld\n", "new": b"name,vintage\nNew,2020\n", "makers": b"maker\nMas Invente\n"}
    files = {name: file(data, url=f"{ADDRESS}/{name}") for name, data in sent.items()}
    catalog(files, contracts={"invented": ["old", "new"], "invented_makers": ["makers"]})
    for name, data in sent.items():
        publisher.sends(data, f"{ADDRESS}/{name}")
    outside.refresh(lake, "invented")
    made = outside.records(lake, "invented")
    assert list(made) == ["invented", "invented_makers"]
    assert rows(lake) == [("Old", None), ("New", "2020")], "a column that one file lacks is empty in its rows"
    assert duckdb.read_parquet(str(made["invented_makers"].path)).fetchall() == [("Mas Invente",)]
    assert made["invented"].files == (sha(sent["old"]), sha(sent["new"]))


@pytest.mark.parametrize(
    ("sent", "words"), [(b"no zip", "not a zip"), (zipped("other.csv", CSV), "no item named")]
)
@pytest.mark.parametrize("cut", [{}, {"cut": "FROM wines"}], ids=["as sent", "cut"])
def test_a_zip_of_another_form_says_which_entry_is_wrong(
    lake: Lake, publisher: Publisher, catalog: Catalog, sent: bytes, words: str, cut: dict[str, str]
) -> None:
    catalog({"wines": file(sent, member="wines.csv", **cut)})
    publisher.sends(sent)
    with pytest.raises(EnrichmentError, match=f"not in the shape catalog/invented.yaml says: .*{words}"):
        outside.refresh(lake, "invented")
        outside.records(lake, "invented")


def test_a_cut_that_was_written_wrong_does_not_need_the_file_again(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    catalog({"wines": file(CSV, cut="SELECT vintage FROM wines")})
    with pytest.raises(EnrichmentError, match="vintage"):
        outside.refresh(lake, "invented")
    catalog({"wines": file(CSV, cut="SELECT id FROM wines")})
    assert outside.refresh(lake, "invented") == {"wines": "stored, from an earlier download"}
    assert publisher.asked == [ADDRESS] and rows(lake) == [("1",), ("2",)]


def test_files_of_another_shape_say_which_entry_is_wrong(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    catalog({"wines": file(CSV, read="read_parquet({file})")})
    outside.refresh(lake, "invented")
    with pytest.raises(
        EnrichmentError, match="not in the shape catalog/invented.yaml says: .*No magic bytes"
    ):
        outside.records(lake, "invented")


def test_the_manifest_can_say_where_the_data_came_from(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    sent = zipped("ratings.csv", RATINGS)
    ratings = file(
        sent, url="https://example.org/ratings", member="ratings.csv", cut="SELECT count(*) AS n FROM ratings"
    )
    named = {"invented": ["wines"], "invented_ratings": ["ratings"]}
    catalog({"wines": file(CSV), "ratings": ratings}, contracts=named)
    assert outside.provenance(lake, "invented") is None
    publisher.sends(CSV)
    publisher.sends(sent, "https://example.org/ratings")
    outside.refresh(lake, "invented")
    said = outside.provenance(lake, "invented")
    assert said and json.dumps(said)
    assert (said["title"], said["licence"], said["attribution"]) == (
        "Invented wines",
        "CC0 1.0",
        "Nobody (2026)",
    )
    assert (said["url"], said["rows"]) == (ADDRESS, 2)
    assert [(f["role"], f["cut_from_sha256"]) for f in said["files"]] == [
        ("original", None),
        ("cut", sha(sent)),
    ]
    assert said["retrieved_at"] == max(f["retrieved_at"] for f in said["files"])
    assert said["retrieved_at"].endswith("+00:00"), "whoever has only the manifest knows it is UTC"


# --- the catalog ----------------------------------------------------------------------------------------------------


def test_every_source_is_pinned_and_states_its_licence() -> None:
    documented = [
        line for line in (settings.ROOT / "docs/DATA_SOURCES.md").read_text().splitlines() if line[:2] == "| "
    ]
    assert {"eambrosia_pdo", "winemag", "xwines"} == set(outside.sources())
    for source in outside.sources():
        entry = outside.entry(source)
        assert (
            entry["id"] == source
            and entry["title"]
            and entry["publisher"]
            and entry["grain"]
            and entry["citation"]
        )
        assert not outside.problems(source) and entry["licence"]["terms_url"].startswith("https://")
        [told] = [line for line in documented if entry["source"]["landing_url"] in line]
        assert entry["licence"]["name"] in told, "the documentation gives the same licence"
        for name, sent in entry["source"]["files"].items():
            assert name.isidentifier() and len(sent["sha256"]) == 64 and sent["url"].startswith("https://")
            assert "huggingface.co" not in sent["url"] or entry["version"] in sent["url"]


@pytest.mark.parametrize(
    ("source", "sent", "expected"),
    [
        (
            "eambrosia_pdo",
            {
                "register": "\ufeffCountry;PDOid;Main_var;Max_yield_hl;Max_yield_kg\n"
                'FR;PDO-FR-A0001;"Aligoté B; Gamay N";8,1;4000\n'.encode()
            },
            {
                "eambrosia_pdo": [
                    {
                        "Country": "FR",
                        "PDOid": "PDO-FR-A0001",
                        "Main_var": "Aligoté B; Gamay N",
                        "Max_yield_hl": "8,1",
                        "Max_yield_kg": "4000",
                    }
                ]
            },
        ),
        (
            "xwines",
            {
                "wines": zipped("XWines_Full_100K_wines.csv", b"WineID,WineName,ABV\n1,Invented,12.50\n"),
                "ratings": zipped("XWines_Full_21M_ratings.csv", RATINGS),
            },
            {
                "xwines": [{"WineID": "1", "WineName": "Invented", "ABV": "12.50"}],
                "xwines_ratings": [
                    {"WineID": "1", "Rating": "3.0", "ratings": "1"},
                    {"WineID": "1", "Rating": "4.5", "ratings": "2"},
                    {"WineID": "2", "Rating": "5.0", "ratings": "1"},
                ],
            },
        ),
        (
            "winemag",
            {
                "train": parquet("SELECT 'Mas Invente' AS winery, 90::BIGINT AS points, 18::DOUBLE AS price"),
                "test": parquet("SELECT 'Test' AS winery, 91::BIGINT AS points, NULL::DOUBLE AS price"),
                "validation": parquet("SELECT 'Last' AS winery, 92::BIGINT AS points, 7.5::DOUBLE AS price"),
            },
            {
                "winemag": [
                    {"winery": "Mas Invente", "points": "90", "price": "18.0"},
                    {"winery": "Test", "points": "91", "price": None},
                    {"winery": "Last", "points": "92", "price": "7.5"},
                ]
            },
        ),
    ],
)
def test_each_way_of_reading_gives_what_the_file_says(
    lake: Lake,
    publisher: Publisher,
    catalog: Catalog,
    source: str,
    sent: dict[str, bytes],
    expected: dict[str, list[dict[str, str]]],
) -> None:
    """The entries of the real catalog, on invented files of the publisher's form: every value as it was written."""
    entry = settings.read_yaml(REAL / f"{source}.yaml")
    files = {name: {**spec, "sha256": sha(sent[name])} for name, spec in entry["source"]["files"].items()}
    catalog(files, source, contracts=entry["contracts"])
    for name, spec in files.items():
        publisher.sends(sent[name], spec["url"])
    outside.refresh(lake, source)
    made = outside.records(lake, source)
    assert {
        c: duckdb.read_parquet(str(r.path)).to_arrow_table().to_pylist() for c, r in made.items()
    } == expected
    if source == "xwines":
        cuts = [line["sha256"] for line in lake.rows("raw_outside_files") if line["cut_query"]]
        assert [lake.outside(cut).read_bytes() for cut in cuts] == [
            b"WineID,Rating,ratings\n1,3.0,1\n1,4.5,2\n2,5.0,1\n"
        ], "no number of a user is stored"
