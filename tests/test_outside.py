"""Outside data: asked for once, stored as sent, and read from what is stored. Every wine here is invented."""

from __future__ import annotations

import hashlib
import io
import json
import warnings
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
import yaml
from conftest import FakeHub

from wine_registry import settings
from wine_registry.enrichment import EnrichmentError, SnapshotWarning, outside
from wine_registry.lake import Lake, LakeError

CSV = b"id,name\n1,Invented\n2,Made up\n"
RATINGS = b"WineID,UserID,Rating\n1,71,4.5\n1,72,4.5\n1,73,3.0\n2,71,5.0\n"
ADDRESS = "https://example.org/wines"
Catalog = Callable[..., None]
REAL = settings.CATALOG


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def zipped(member: str, data: bytes) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr(member, data)
    return packed.getvalue()


def file(data: bytes, **more: str) -> dict[str, str]:
    return {"url": ADDRESS, "sha256": sha(data), "read": "read_csv({file}, header=true)"} | more


class Publisher:
    """Answers downloads from memory, and remembers who asked for what."""

    def __init__(self) -> None:
        self.answers: dict[str, httpx.Response] = {}
        self.asked: list[str] = []
        self.clients: set[str] = set()

    def sends(self, data: bytes, url: str = ADDRESS) -> None:
        self.answers[url] = httpx.Response(200, content=data)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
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
    """The catalog holds one source, "invented", with one file: `CSV`. Call it to have another one in its place."""
    base = {
        "title": "Invented wines",
        "version": "1",
        "licence": {"id": "cc0-1.0", "name": "CC0 1.0"},
        "citation": "Nobody (2026)",
        "table": "SELECT name FROM wines",
    }

    def write(files: Mapping[str, Any], source: str = "invented", **more: Any) -> None:
        folder = tmp_path / f"catalog-{len(list(tmp_path.glob('catalog-*')))}"
        folder.mkdir()
        entry = {**base, "id": source, "source": {"landing_url": ADDRESS, "files": dict(files)}, **more}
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
    path = outside.table(lake, source)
    assert path, "the source is not here"
    return duckdb.execute("FROM read_parquet(?)", [str(path)]).fetchall()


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
    assert rows(lake) == [("Invented",), ("Made up",)]
    assert outside.refresh(lake, "invented") == {"wines": "was stored already"}
    assert publisher.asked == [ADDRESS] and publisher.clients == {settings.USER_AGENT}


def test_another_way_of_reading_is_a_build_and_no_download(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    outside.refresh(lake, "invented")
    first = outside.table(lake, "invented")
    assert outside.table(lake, "invented") == first, "made once"
    catalog({"wines": file(CSV, url="https://example.org/moved")})
    assert outside.table(lake, "invented") == first, "the same file at another address is the same file"
    catalog({"wines": file(CSV)}, table="SELECT id * 10 AS tenfold FROM wines ORDER BY id")
    assert rows(lake) == [(10,), (20,)]
    catalog(
        {"wines": file(CSV, read="read_csv({file}, header=false, all_varchar=true)")},
        table="SELECT column0 FROM wines",
    )
    assert rows(lake) == [("id",), ("1",), ("2",)]
    assert publisher.asked == [ADDRESS] and len(raw_files(lake)) == 2


def test_a_new_pin_is_a_new_file_beside_the_old_one(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    outside.refresh(lake, "invented")
    old = raw_files(lake)

    longer = CSV + b"3,Newer\n"
    catalog({"wines": file(longer)})
    with pytest.warns(SnapshotWarning, match=f"left out.*{sha(CSV)}.*wine-registry refresh invented"):
        assert outside.table(lake, "invented") is None
    publisher.sends(longer)
    outside.refresh(lake, "invented")
    assert rows(lake)[-1] == ("Newer",)
    assert old < raw_files(lake) and (lake.root / "raw/outside" / sha(CSV)).read_bytes() == CSV


def test_a_large_file_is_stored_as_a_cut_that_says_how_it_was_made(
    lake: Lake, publisher: Publisher, catalog: Catalog, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = zipped("ratings.csv", RATINGS)
    cut = "SELECT WineID, Rating, count(*) AS ratings FROM ratings GROUP BY ALL ORDER BY ALL"
    catalog({"ratings": file(sent, member="ratings.csv", cut=cut)}, table="FROM ratings")
    publisher.sends(sent)
    outside.refresh(lake, "invented")
    [line] = lake.rows("raw_outside_files")
    stored = (lake.root / "raw/outside" / line["sha256"]).read_bytes()
    assert stored == b"WineID,Rating,ratings\n1,3.0,1\n1,4.5,2\n2,5.0,1\n", "no number of a user is kept"
    assert (line["cut_from_sha256"], line["cut_from_size"]) == (sha(sent), len(sent))
    assert rows(lake) == [(1, 3.0, 1), (1, 4.5, 2), (2, 5.0, 1)]

    # Whoever has the publisher's file makes the same cut with the query of the line, and nothing else.
    (tmp_path / "ratings.csv").write_bytes(RATINGS)
    monkeypatch.chdir(tmp_path)
    duckdb.execute(f"COPY ({line['cut_query']}) TO 'again.csv' (FORMAT csv, HEADER)")
    assert (tmp_path / "again.csv").read_bytes() == stored

    catalog(
        {"ratings": file(sent, member="ratings.csv", cut="SELECT DISTINCT WineID FROM ratings")},
        table="FROM ratings",
    )
    with pytest.warns(SnapshotWarning):
        assert outside.table(lake, "invented") is None, "another cut is another table"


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
    assert not list((lake.root / ".build").iterdir()), "the half-done download is cleaned up"


def test_a_cut_of_a_file_that_is_not_packed(lake: Lake, publisher: Publisher, catalog: Catalog) -> None:
    catalog({"wines": file(CSV, cut="SELECT max(id) AS last FROM wines")}, table="FROM wines")
    outside.refresh(lake, "invented")
    assert rows(lake) == [(2,)] and sha(CSV) not in {
        line["sha256"] for line in lake.rows("raw_outside_files")
    }


def test_two_packed_files_may_have_the_same_name_inside(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    sent = {part: zipped("data/wines.csv", b"name\n%s\n" % part.encode()) for part in ("one", "two")}
    files = {
        part: file(data, url=f"{ADDRESS}/{part}", member="data/wines.csv") for part, data in sent.items()
    }
    catalog(files, table="FROM one UNION ALL FROM two")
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


def test_fetch_brings_no_file_of_the_cellar(
    shared: tuple[Lake, Lake], publisher: Publisher, catalog: Catalog, hub: FakeHub
) -> None:
    hub.files |= {
        "profile.yaml": b"{}",
        "raw/tasting_notes/dt=2026-01-01/010203000000-0123abcd.jsonl": b"{}\n",
    }
    outside.fetch(shared[1])
    assert not (shared[1].root / "raw").exists() and not (shared[1].root / "profile.yaml").exists()


def test_nothing_is_made_from_a_damaged_file(lake: Lake, publisher: Publisher, catalog: Catalog) -> None:
    outside.refresh(lake, "invented")
    (lake.root / "raw/outside" / sha(CSV)).write_bytes(CSV.replace(b"Made up", b"Changed"))
    with pytest.raises(LakeError, match="is damaged: delete it"):
        outside.table(lake, "invented")


# --- what is read ---------------------------------------------------------------------------------------------------


def test_a_table_from_before_the_files_were_stored_is_read_until_they_are(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    catalog({"wines": file(CSV)}, snapshot="invented-0123456789ab.parquet")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert outside.table(lake, "invented") is None, "never stored is no reason to warn"
    older = outside.snapshot_path(lake, "invented")
    assert older
    older.parent.mkdir(parents=True)
    duckdb.execute(f"COPY (SELECT 'Older' AS name) TO '{older}' (FORMAT parquet)")
    assert rows(lake) == [("Older",)]
    said = outside.provenance(lake, "invented")
    assert said and (said["pin"], said["rows"]) == ("0123456789ab", 1)
    assert said["files"] == [{"role": "snapshot", "name": older.name, "size": older.stat().st_size}]
    outside.refresh(lake, "invented")
    assert rows(lake) == [("Invented",), ("Made up",)] and older.exists()


def test_files_of_another_shape_say_which_entry_is_wrong(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    catalog({"wines": file(CSV)}, table="SELECT vintage FROM wines")
    outside.refresh(lake, "invented")
    with pytest.raises(EnrichmentError, match=r"not in the shape catalog/invented.yaml says: .*vintage"):
        outside.table(lake, "invented")


def test_the_manifest_can_say_where_the_data_came_from(
    lake: Lake, publisher: Publisher, catalog: Catalog
) -> None:
    sent = zipped("ratings.csv", RATINGS)
    ratings = file(
        sent, url="https://example.org/ratings", member="ratings.csv", cut="SELECT count(*) AS n FROM ratings"
    )
    catalog({"wines": file(CSV), "ratings": ratings})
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


# --- the catalog ----------------------------------------------------------------------------------------------------


def test_every_source_is_pinned_and_states_its_licence() -> None:
    assert {"eambrosia_pdo", "winemag", "xwines"} == set(outside.sources())
    corpora = settings.config("corpora")["corpora"]
    assert {name for name, spec in corpora.items() if "staged" not in spec} < set(outside.sources())
    for source in outside.sources():
        entry = outside.entry(source)
        assert (
            entry["id"] == source
            and entry["title"]
            and entry["publisher"]
            and entry["grain"]
            and entry["citation"]
        )
        assert entry["licence"]["id"] and entry["licence"]["terms_url"].startswith("https://")
        for name, sent in entry["source"]["files"].items():
            assert name.isidentifier() and len(sent["sha256"]) == 64 and sent["url"].startswith("https://")
            assert "huggingface.co" not in sent["url"] or entry["version"] in sent["url"]


@pytest.mark.parametrize(
    ("source", "sent", "expected"),
    [
        (
            "eambrosia_pdo",
            {
                "register": '\ufeffCountry;PDOid;Main_var;Max_yield_hl\nFR;PDO-FR-A0001;"Aligoté B; Gamay N";8,1\n'.encode()
            },
            [
                {
                    "Country": "FR",
                    "PDOid": "PDO-FR-A0001",
                    "Main_var": "Aligoté B; Gamay N",
                    "Max_yield_hl": "8,1",
                }
            ],
        ),
        (
            "xwines",
            {
                "wines": zipped("XWines_Full_100K_wines.csv", b"WineID,WineName\n1,Invented\n3,Unrated\n"),
                "ratings": zipped("XWines_Full_21M_ratings.csv", RATINGS),
            },
            [
                {"WineID": 1, "WineName": "Invented", "rating": 4.0, "ratings": 3},
                {"WineID": 3, "WineName": "Unrated", "rating": None, "ratings": None},
            ],
        ),
    ],
)
def test_each_way_of_reading_gives_what_the_file_says(
    lake: Lake,
    publisher: Publisher,
    catalog: Catalog,
    source: str,
    sent: dict[str, bytes],
    expected: list[dict[str, Any]],
) -> None:
    """The entries of the real catalog, on invented files of the publisher's form."""
    entry = settings.read_yaml(REAL / f"{source}.yaml")
    files = {name: {**spec, "sha256": sha(sent[name])} for name, spec in entry["source"]["files"].items()}
    catalog(files, source, table=entry["table"])
    for name, spec in files.items():
        publisher.sends(sent[name], spec["url"])
    outside.refresh(lake, source)
    path = outside.table(lake, source)
    assert duckdb.sql(f"FROM '{path}'").to_arrow_table().to_pylist() == expected
