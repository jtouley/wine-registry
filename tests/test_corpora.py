"""The outside wines: pinned downloads, and one shape for every corpus."""

from __future__ import annotations

import hashlib
import io
import warnings
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest

from wine_registry import contracts, enrichment, settings
from wine_registry.enrichment import EnrichmentError, SnapshotWarning, corpora, snapshot_path
from wine_registry.lake import Lake

CSV = b"id,name\n1,Invented\n2,Made up\n"
Serve = Callable[[dict[str, httpx.Response]], list[str]]
Pin = Callable[[dict[str, Any]], None]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Serve:
    """Answer downloads from memory; returns the list of the addresses that were asked for."""

    def start(answers: dict[str, httpx.Response]) -> list[str]:
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.append(str(request.url))
            return answers[str(request.url)]

        client = httpx.Client(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(httpx, "stream", lambda method, url, **_: client.stream(method, url))
        return asked

    return start


@pytest.fixture
def pin(monkeypatch: pytest.MonkeyPatch) -> Pin:
    """Let the configuration name this source, and no other, as "invented"."""
    return lambda spec: monkeypatch.setattr(
        settings, "config", lambda name: {"registers": {}, "corpora": {"invented": spec}}
    )


def source(data: bytes, **more: str) -> dict[str, Any]:
    file = {"url": "https://example.org/wines", "sha256": sha(data)} | more
    return {
        "tables": {"wines": {"read": "read_csv({files}, header=true)", "files": [file]}},
        "snapshot": "SELECT name FROM wines",
    }


def ok(data: bytes) -> dict[str, httpx.Response]:
    return {"https://example.org/wines": httpx.Response(200, content=data)}


# --- downloads ---


def test_a_snapshot_is_fetched_once(lake: Lake, serve: Serve, pin: Pin) -> None:
    pin(source(CSV))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert enrichment.stored_snapshot(lake, "invented") is None, "never fetched is no reason to warn"
    asked = serve(ok(CSV))
    assert enrichment.fetch_snapshot(lake, "invented") == 2
    assert enrichment.fetch_snapshot(lake, "invented") == 2
    pin(source(CSV, url="https://example.org/moved"))
    assert enrichment.fetch_snapshot(lake, "invented") == 2, "the same file at a new address is the same file"
    assert len(asked) == 1


def test_a_new_pin_is_a_new_file_beside_the_old_one(lake: Lake, serve: Serve, pin: Pin) -> None:
    pin(source(CSV))
    serve(ok(CSV))
    enrichment.fetch_snapshot(lake, "invented")
    old = snapshot_path(lake, "invented")
    before = old.read_bytes()

    longer = CSV + b"3,Newer\n"
    pin(source(longer))
    with pytest.warns(SnapshotWarning, match="wine-registry fetch") as caught:
        assert enrichment.stored_snapshot(lake, "invented") is None
    assert snapshot_path(lake, "invented").name in str(caught[0].message)
    assert old.name in str(caught[0].message)
    serve(ok(longer))
    assert enrichment.fetch_snapshot(lake, "invented") == 3
    new = enrichment.stored_snapshot(lake, "invented")
    assert new is not None and set(new.parent.iterdir()) == {old, new}
    assert old != new and old.read_bytes() == before

    pin(source(longer) | {"snapshot": "SELECT id FROM wines"})
    assert snapshot_path(lake, "invented") not in (old, new), "another query makes another snapshot"


def test_a_zip_is_unpacked(lake: Lake, serve: Serve, pin: Pin) -> None:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("inner.csv", CSV)
    pin(source(packed.getvalue(), member="inner.csv"))
    serve(ok(packed.getvalue()))
    assert enrichment.fetch_snapshot(lake, "invented") == 2


@pytest.mark.parametrize(
    ("answer", "spec", "words"),
    [
        (httpx.Response(200, content=b"<html>quota exceeded</html>"), {}, "checksum"),
        (httpx.Response(200, content=CSV), {"snapshot": "SELECT vintage FROM wines"}, "not in the shape"),
        (httpx.Response(404), {}, "answered 404"),
        (httpx.Response(429), {}, "HF_TOKEN"),
    ],
)
def test_a_failed_download_says_why_and_stores_nothing(
    lake: Lake, serve: Serve, pin: Pin, answer: httpx.Response, spec: dict[str, Any], words: str
) -> None:
    pin(source(CSV) | spec)
    serve({"https://example.org/wines": answer})
    with pytest.raises(EnrichmentError, match=words):
        enrichment.fetch_snapshot(lake, "invented")
    assert not list((lake.root / "raw").rglob("*.*"))
    assert not list((lake.root / ".build").iterdir()), "the half-done download is cleaned up"


def test_the_token_goes_to_hugging_face_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HF_TOKEN", "hf_invented")
    assert "hf_invented" in str(enrichment._headers("https://huggingface.co/datasets/a/b"))
    assert "hf_invented" not in str(enrichment._headers("https://huggingface.co.example.org/a"))


def test_hugging_face_is_not_told_which_assistant_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("huggingface_hub.utils._headers.detect_agent", lambda: "some-assistant")
    assert "some-assistant" not in str(enrichment._headers("https://huggingface.co/datasets/a/b"))


def test_an_unknown_corpus_is_named(lake: Lake) -> None:
    with pytest.raises(EnrichmentError, match="winemag, xwines"):
        corpora.fetch(lake, "vivino")


# --- the configuration ---


def test_every_corpus_is_in_the_contract_and_states_its_licence() -> None:
    config = settings.config("corpora")
    assert set(config["corpora"]) == set(contracts.enum("dim_reference_wines", "corpus"))
    assert set(config["staged_columns"]) <= set(contracts.load("dim_reference_wines").columns)
    for spec in [*config["corpora"].values(), *config["registers"].values()]:
        assert spec["licence"] and spec["home"].startswith("https://")
        assert set(spec.get("columns", {})) <= set(config["staged_columns"])
        for table in spec.get("tables", {}).values():
            for file in table["files"]:
                assert len(file["sha256"]) == 64
                assert "huggingface.co" not in file["url"] or spec["revision"] in file["url"]


# --- one shape ---


def snapshot(lake: Lake, name: str, rows: list[dict[str, Any]], types: dict[str, str]) -> None:
    path = snapshot_path(lake, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, rows, types)


def write(path: Path, rows: list[dict[str, Any]], types: dict[str, str]) -> None:
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE t ({', '.join(f'{c} {t}' for c, t in types.items())})")
        for row in rows:
            con.execute(f"INSERT INTO t VALUES ({', '.join('?' * len(types))})", [row.get(c) for c in types])
        con.execute(f"COPY t TO '{path}' (FORMAT parquet)")


def staged(lake: Lake, folder: Path) -> list[dict[str, Any]]:
    corpora.stage(lake, folder)
    return duckdb.sql(f"FROM '{folder / 'corpus.parquet'}'").to_arrow_table().to_pylist()


REVIEWS = dict.fromkeys(
    ["title", "winery", "designation", "variety", "country", "province", "region_1", "description"], "VARCHAR"
) | {"price": "DOUBLE", "points": "BIGINT"}


def review(**fields: Any) -> dict[str, Any]:
    return {
        "winery": "Mas Inventé",
        "variety": "Gamay",
        "description": "Bright cherry.",
        "points": 90,
    } | fields


def test_a_review_seen_twice_is_one_wine_and_the_title_wins(lake: Lake, tmp_path: Path) -> None:
    title = "Mas Inventé 2014 Gamay (Val Clair)"
    rows = [review(region_1="Val Clair"), review(region_1="Val Clair", title=title, price=18.0)]
    snapshot(lake, "winemag", rows, REVIEWS)
    (wine,) = staged(lake, tmp_path)
    assert (wine["title"], wine["vintage"], wine["price_usd"], wine["rating"]) == (title, 2014, 18.0, 90)
    assert wine["appellation_label"] == "Val Clair"
    assert wine["text_sha"] == sha(b"Bright cherry.")
    assert wine["reference_id"].startswith("winemag:")
    assert [wine[c] for c in ("acidity", "body", "tannin", "abv", "colour")] == [None] * 5


@pytest.mark.parametrize(
    ("winery", "title", "vintage"),
    [
        ("Mas Inventé", "Mas Inventé 2009 Block 1910 Gamay", 2009),
        ("Mas Inventé", "Mas Inventé NV Cuvée 1935 Gamay", None),
        ("Mas Inventé", "Mas Inventé Cuvée 1935 Gamay", None),
        ("Cave 1912", "Cave 1912 2011 Gamay", 2011),
        ("Cave 1912", "Cave 1912 Gamay", None),
        ("Mas Inventé", "Mas Inventé 20145 Gamay", None),
        ("Mas Inventé", None, None),
    ],
)
def test_only_a_year_right_after_the_winery_is_a_vintage(
    lake: Lake, tmp_path: Path, winery: str, title: str | None, vintage: int | None
) -> None:
    snapshot(lake, "winemag", [review(winery=winery, title=title)], REVIEWS)
    assert staged(lake, tmp_path)[0]["vintage"] == vintage


@pytest.mark.parametrize("other", ["winemag-000000000000.parquet", "winemag.parquet"])
def test_another_version_is_left_out_with_a_warning(lake: Lake, tmp_path: Path, other: str) -> None:
    snapshot(lake, "xwines", [xwine(1)], XWINES)
    snapshot(lake, "winemag", [review()], REVIEWS)
    path = snapshot_path(lake, "winemag")
    path.rename(path.with_name(other))
    with pytest.warns(SnapshotWarning, match=f"winemag is left out.*{other}") as caught:
        wines = staged(lake, tmp_path)
    assert [w["reference_id"] for w in wines] == ["xwines:1"], "the other sources are staged"
    assert len(caught) == 1


def test_a_missing_title_is_built_from_the_fields_and_text_is_tidied(lake: Lake, tmp_path: Path) -> None:
    rows = [review(designation="Vieilles\x1b Vignes", region_1="Val Clair", description=" Red\n\x07 fruit. ")]
    snapshot(lake, "winemag", rows, REVIEWS)
    (wine,) = staged(lake, tmp_path)
    assert wine["title"] == "Mas Inventé Vieilles Vignes Gamay (Val Clair)"
    assert wine["note_text"] == "Red fruit."
    assert wine["text_sha"] == sha(b"Red fruit."), "the hash is that of the text that is embedded"


XWINES = dict.fromkeys(
    [
        "WineName",
        "Type",
        "Elaborate",
        "Grapes",
        "Vintages",
        "Body",
        "Acidity",
        "Country",
        "RegionName",
        "WineryName",
    ],
    "VARCHAR",
) | {"WineID": "BIGINT", "ABV": "DOUBLE", "rating": "DOUBLE", "ratings": "BIGINT"}


def xwine(id_: int, **fields: Any) -> dict[str, Any]:
    base = {"WineID": id_, "WineName": f"Cuvée {id_}", "Type": "Red", "Elaborate": "Varietal/100%"}
    more = {"Grapes": "['Gamay']", "Body": "Full-bodied", "Acidity": "High", "WineryName": "Mas Inventé"}
    return base | more | {"ABV": 12.5, "rating": 3.9, "ratings": 40} | fields


def test_xwines_keeps_still_wines_names_blends_and_leaves_the_style_labels_out(
    lake: Lake, tmp_path: Path
) -> None:
    rows = [
        xwine(1, Vintages="[2016, 2015, 'N.V.']"),
        xwine(2, Type="Sparkling"),
        xwine(3, Type="White", Elaborate="Assemblage/Blend", Grapes="['Sauvignon', 'Sémillon']", ABV=0.0),
        xwine(4, Elaborate="Assemblage/Bordeaux Red Blend", Grapes="['Merlot', 'Malbec']"),
        xwine(5, Type="Rosé", Grapes='["Nero d\'Avola"]', WineName="Mas Inventé Rosato"),
        xwine(6, WineName="Cuvée 1", ratings=5),
    ]
    snapshot(lake, "xwines", rows, XWINES)
    wines = {w["reference_id"]: w for w in staged(lake, tmp_path)}
    assert list(wines) == ["xwines:1", "xwines:3", "xwines:4", "xwines:5"], "6 is 1 again, with fewer ratings"
    assert [w["variety"] for w in wines.values()] == [
        "Gamay",
        "White Blend",
        "Bordeaux Red Blend",
        "Nero d'Avola",
    ]
    assert [w["colour"] for w in wines.values()] == ["red", "white", "red", "rose"]
    assert [w["grapes"] for w in wines.values()] == [
        ["Gamay"],
        ["Sauvignon", "Sémillon"],
        ["Merlot", "Malbec"],
        ["Nero d'Avola"],
    ]
    assert (wines["xwines:1"]["vintages"], wines["xwines:3"]["vintages"]) == ([2016, 2015], None)
    assert wines["xwines:1"]["title"] == "Mas Inventé Cuvée 1"
    assert wines["xwines:5"]["title"] == "Mas Inventé Rosato", "the winery is not said twice"
    assert wines["xwines:3"]["abv"] is None
    for wine in wines.values():
        assert [wine[c] for c in ("acidity", "body", "tannin", "note_text", "text_sha")] == [None] * 5


def test_vivino_candidates_leave_out_every_vintage_of_a_cellar_wine(lake: Lake, tmp_path: Path) -> None:
    types = contracts.load("dim_vivino_wines").columns

    def wine(id_: int, vintage: int | None, **fields: Any) -> dict[str, Any]:
        base = {"vivino_key": f"{id_}:{vintage or 'all'}", "vivino_wine_id": id_, "vintage": vintage}
        more = {"name": "Val Clair", "producer": "Mas Inventé", "wine_type": "red", "grapes": ["Gamay"]}
        return base | more | {"foods": [], "fetched_at": "2026-01-01"} | fields

    rows = [
        wine(1, 2020, wine_id="mas-invente-2020"),
        wine(1, None),
        wine(2, None),
        wine(2, 2021, flavour_text="cherry", acidity=4.0, body=2.0, tannin=1.5, price_usd=20.0),
        wine(3, 2022, wine_type="sparkling"),
        wine(4, 2022, grapes=["Merlot", "Malbec"]),
    ]
    write(tmp_path / "vivino_wines.parquet", rows, types)
    wines = {w["reference_id"]: w for w in staged(lake, tmp_path)}
    assert list(wines) == ["vivino:2:2021", "vivino:4:2022"], "one row a wine, the one that says most"
    best = wines["vivino:2:2021"]
    assert (best["title"], best["variety"], best["colour"]) == ("Mas Inventé Val Clair 2021", "Gamay", "red")
    assert (best["acidity"], best["body"], best["tannin"], best["text_sha"]) == (
        4.0,
        2.0,
        1.5,
        sha(b"cherry"),
    )
    assert wines["vivino:4:2022"]["variety"] == "Red Blend"


def test_with_nothing_fetched_the_file_is_there_and_empty(lake: Lake, tmp_path: Path) -> None:
    assert staged(lake, tmp_path) == []
    described = duckdb.sql(f"DESCRIBE FROM '{tmp_path / 'corpus.parquet'}'").fetchall()
    assert [d[0] for d in described] == settings.config("corpora")["staged_columns"]
