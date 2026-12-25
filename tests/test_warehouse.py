"""One small invented cellar, built with dbt a few times; most tests only read what those builds left."""

from __future__ import annotations

import json
import re
import shutil
import uuid
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import cycle
from pathlib import Path
from typing import Any

import duckdb
import jinja2
import numpy as np
import pytest

from wine_registry import contracts, ontology, settings, warehouse
from wine_registry.enrichment import corpora, embeddings, vivino
from wine_registry.lake import Lake

dbt = pytest.mark.dbt
AXES = ("acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice")
AS_OF, LATER = date(2026, 6, 15), date(2035, 6, 15)
NOW = datetime(2026, 6, 1, 12)
Row = dict[str, Any]
stage_ontology = ontology.stage  # the real one: `patched` puts another in its place for the whole file

# --- an invented piece of ontology, added to the real one ------------------------------------------------------------

HILL = {"country": "Testland", "hierarchy": "Testland → Hill of Test", "aliases": [], "source": "ontology"}
NODES = [
    HILL
    | {
        "appellation_id": "tl",
        "name": "Testland",
        "level": "country",
        "colours": [],
        "grapes": [],
        "soils": [],
    },
    HILL
    | {"appellation_id": "tl-hill", "name": "Hill of Test", "level": "appellation", "parent_id": "tl"}
    | {"colours": ["white"], "grapes": ["testone"], "soils": ["chalk"]},
    HILL
    | {"appellation_id": "tl-hill-crag", "name": "Crag", "level": "climat", "parent_id": "tl-hill"}
    | {"colours": ["white"], "grapes": ["testone"], "soils": ["chalk"]},
    HILL
    | {"appellation_id": "tl-vale", "name": "Vale of Test", "level": "appellation", "parent_id": "tl"}
    | {"colours": ["white", "red"], "grapes": ["testone", "testtwo"], "soils": []},
]
NAMES = {
    "Hill of Test": ("tl-hill", 2),
    "Hill of Test Crag": ("tl-hill-crag", 3),
    "Vale of Test": ("tl-vale", 2),
}
GRAPES = [("testone", "white", False), ("testtwo", "red", False), ("testthree", "red", False)]
GRAPES += [("testblend", "white", True)]
WORDS = [("zing", "acidity", 0.5), ("plank", "oak_level", 1.0), ("no plank", "oak_level", -1.0)]


def style(scope: str, id_: str, colour: str, curve: list[int] | None, axes: list[float], text: str) -> Row:
    years = ("drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years")
    served = {"serve_temp_min_c": 10.0, "serve_temp_max_c": 12.0, "decant_minutes": 15, "glass": "ap_white"}
    row = {"scope": scope, "scope_id": id_, "colour": colour, "unlike_grape": False} | served
    row |= dict(zip(AXES, axes, strict=True))
    row |= dict(zip(years, curve, strict=True)) if curve else {}
    return row | {"style_text": text, "text_sha": warehouse._sha256(text.encode())}


STYLES = [
    style("appellation", "tl-hill", "white", [2, 4, 8, 12], [4.5, 4, 2, 0, 0, 2, 1], "quillo marn"),
    style("appellation", "tl-hill-crag", "white", [2, 4, 8, 12], [4.5, 5, 2, 0, 0, 2, 1], "quillo marn"),
    style("grape", "testone", "white", [1, 2, 3, 5], [4, 3, 2, 0, 1, 2, 1], "quillo dorn"),
    style("grape", "testblend", "white", None, [4, 3, 2, 0, 1, 2, 1], "quillo dorn"),
    style("grape", "testtwo", "red", [2, 3, 4, 6], [3, 2, 3, 3, 1, 3, 2], "dask orrel"),
    style("grape", "testthree", "red", None, [2, 1, 5, 5, 4, 5, 2], "vessin clabe"),
]
SHIFTS = [("tl-hill", 2020, 2, "A cold year."), ("tl-hill", 2019, -3, "A hot year.")]


def add(path: Path, rows: list[Row]) -> None:
    """Append rows to a staged file, a column left out being null."""
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t AS SELECT * FROM read_parquet('{path}')")
    for row in rows:
        con.execute(
            f"INSERT INTO t ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values())
        )
    con.execute(f"COPY t TO '{path}' (FORMAT parquet)")


def create(path: Path, columns: dict[str, str], rows: list[Row]) -> None:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    con.execute(f"COPY t TO '{path}' (FORMAT parquet)")
    add(path, rows)


def with_invented(real_stage: Any) -> Any:
    def stage(lake: Lake, staged: Path) -> None:
        real_stage(lake, staged)
        add(staged / "ontology_appellations.parquet", NODES)
        names = [
            {"name_norm": ontology.normalise(n), "appellation_id": i, "depth": d}
            for n, (i, d) in NAMES.items()
        ]
        add(staged / "ontology_names.parquet", names)
        add(staged / "ontology_styles.parquet", STYLES)
        grapes = [{"grape_id": g, "name": g, "colour": c, "is_blend": b} for g, c, b in GRAPES]
        add(staged / "ontology_grapes.parquet", grapes)
        add(staged / "ontology_grape_names.parquet", [{"name_norm": g, "grape_id": g} for g, _, _ in GRAPES])
        shifts = [
            {"appellation_id": i, "colour": "white", "vintage": v, "shift_years": s, "note": n}
            for i, v, s, n in SHIFTS
        ]
        add(staged / "vintage_shifts.parquet", shifts)
        add(staged / "taxonomy_terms.parquet", [{"term": t, "axis": a, "effect": e} for t, a, e in WORDS])

    return stage


# --- invented outside wines ------------------------------------------------------------------------------------------


def outside(id_: str, variety: str, note: str | None = None, **fields: Any) -> Row:
    row = {"reference_id": f"winemag:{id_}", "corpus": "winemag", "title": id_, "producer": f"Maker of {id_}"}
    return (
        row
        | {"variety": variety, "note_text": note, "text_sha": note and warehouse._sha256(note.encode())}
        | fields
    )


CORPUS = [
    outside("close", "Testone", "quillo marn"),
    outside("further", "Testone", "quillo marn", producer="Maker of close"),
    outside("fair", "Testone", "quillo marn brumble tarvic oskin"),
    outside("mute", "Testone", None, acidity=2.8),
    outside("dull", "Testone", "brumble tarvic oskin"),
    outside("zingy", "Testtwo", "zing zing dask", colour="red"),
    outside("no-plank", "Testtwo", "No plank, dask", colour="red"),
    outside("both", "Testtwo", "no plank but plank", colour="red"),
    outside("mine", "Testone", "quillo marn", producer="Château Têst"),
    outside("my-blend", "Testblend", "quillo marn", producer="Two-Grape House"),
    outside("strong", "Testone", "quillo marn", abv=15.5),
    outside("wooden", "Testthree", "plank"),
    outside("strange", "Nobody's Grape", "quillo marn"),
    outside("given", "Testone", "zing", acidity=1.0),
    outside("pink", "Testtwo", None, colour="rose"),
]
# Testthree is a red grape, Testblend a white blend.
TITLED = {
    "Quillo 2015 Dry Rosé of Testthree (Marn)": "rose",
    "Quillo Rose\u0301 (Marn)": "rose",  # the accent as a mark of its own
    "Quillo Rosato": "rose",
    "Quillo Rosado Brut": "rose",
    "Quillo Rose of Testthree": "rose",
    "Quillo NV Brut Rose (Marn)": "rose",
    "Rosé Blanc de Noirs": "rose",
    "Rose Hill": "red",
    "Quillo Red Rose Vineyard Testthree": "red",
    "Rose of Marn": "red",
    "Pierres Rosés": "red",
    "White Quillo": "red",
    "Quillo Blanc de Noirs Brut": "white",
    "Quillo Blanc de Testthree": "white",
}
CORPUS += [outside(title, "Testthree") for title in TITLED]
CORPUS += [
    outside("Rosato 2014 Testthree", "Testthree", producer="ROSATO"),
    outside("Rosé, says the title", "Testthree", colour="red"),
    outside("Quillo Brut Rosé", "Testblend"),
    outside("Quillo Sparkling Red", "Testblend"),
]
EXTRA = [outside("newcomer", "Testone", "quillo marn")]


def stage_corpus(lake: Lake, staged: Path) -> None:
    columns = contracts.load("dim_reference_wines").columns
    kept = {c: columns[c] for c in settings.config("corpora")["staged_columns"]}
    late = (lake.root / "raw/external_snapshots/later.parquet").exists()
    create(staged / "corpus.parquet", kept, CORPUS + (EXTRA if late else []))


def stage_vivino(lake: Lake, staged: Path) -> None:
    columns = contracts.load("dim_vivino_wines").columns | {"text_sha": "VARCHAR"}
    base = {
        "vivino_wine_id": 1,
        "name": "Red",
        "grapes": [],
        "foods": [],
        "fetched_at": NOW,
        "wine_id": "vivino-window",
    }
    rows = [
        base
        | {
            "vivino_key": "1:2021",
            "vintage": 2021,
            "window_start": 2024,
            "window_end": 2030,
            "price_usd": 40.0,
        },
        base | {"vivino_key": "1:all", "body": 4.5, "price_usd": 99.0, "rating": 4.1},
        base
        | {"vivino_key": "1:2015", "vintage": 2015, "body": 1.0, "window_start": 2016, "window_end": 2017},
    ]
    create(staged / "vivino_wines.parquet", columns, rows)
    warnings.warn("3 invented values do not fit", vivino.LeftOutWarning, stacklevel=2)


def counted(text: str) -> np.ndarray:
    """A vector that only counts words, so that texts sharing words are close."""
    vector = np.zeros(256)
    for word in re.findall("[a-z]+", text.lower()):
        vector[int(warehouse._sha256(word.encode())[:8], 16) % 256] += 1
    return vector / (np.linalg.norm(vector) or 1)


class Words:
    """The text model, made up."""

    def encode(self, texts: list[str]) -> np.ndarray:
        return np.array([counted(text) for text in texts])


REAL_STAGE = embeddings.stage


def stage_embeddings(lake: Lake, staged: Path, download: bool = False) -> None:
    texts: set[str] = set()
    con = duckdb.connect()
    for name, column in embeddings.TEXTS.items():
        found = con.execute(
            f"SELECT DISTINCT {column} FROM read_parquet('{staged / name}.parquet')"
        ).fetchall()
        texts |= {t for (t,) in found if t and t.strip()}
    rows = [
        {"text_sha": sha, "embedding": counted(text).tolist(), "embedding_model": "t@1"}
        for sha, text in sorted((warehouse._sha256(t.encode()), t) for t in texts)
    ]
    create(staged / "embeddings.parquet", contracts.load("mart_wine_embeddings").columns, rows)


# --- the cellar ------------------------------------------------------------------------------------------------------


def bottle(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, name))


def says(wine: str, source: str = "seed", minutes: int = 0, **fields: Any) -> Row:
    at = NOW + timedelta(minutes=minutes)
    return {
        "record_id": bottle(f"{wine}{source}{minutes}"),
        "wine_id": wine,
        "source": source,
        "recorded_at": at,
    } | fields


def event(name: str, kind: str, days: int = 0, wine: str | None = None, **fields: Any) -> Row:
    at = NOW + timedelta(days=days)
    row: Row = {
        "event_id": bottle(f"{name}{kind}{days}"),
        "bottle_id": bottle(name),
        "event_type": kind,
        "wine_id": wine,
    }
    return row | {"occurred_at": at, "recorded_at": at} | fields


def hill(wine: str, **fields: Any) -> Row:
    return says(wine, producer="Château Test", appellation_label="Hill of Test", **fields)


def vale(wine: str, **fields: Any) -> Row:
    return says(wine, producer="Vale House", appellation_label="Vale of Test", colour="red", **fields)


# Wine: what is said of it, and the window it must get (drink_from, peak_start, peak_end, drink_by, source).
WINDOWS: dict[str, tuple[Row, tuple[Any, ...]]] = {
    "hold": (hill("hold", vintage=2025), (2027, 2029, 2033, 2037, "appellation")),
    "early": (hill("early", vintage=2023), (2025, 2027, 2031, 2035, "appellation")),
    "peak": (hill("peak", vintage=2021), (2023, 2025, 2029, 2033, "appellation")),
    "last-peak-year": (hill("last-peak-year", vintage=2018), (2020, 2022, 2026, 2030, "appellation")),
    "soon": (hill("soon", vintage=2015), (2017, 2019, 2023, 2027, "appellation")),
    "past": (hill("past", vintage=2010), (2012, 2014, 2018, 2022, "appellation")),
    "cold-year": (hill("cold-year", vintage=2020), (2024, 2026, 2030, 2034, "appellation")),
    "hot-year": (hill("hot-year", vintage=2019), (2019, 2020, 2024, 2028, "appellation")),
    "owner": (
        hill("owner", vintage=2020, peak_start=2023, peak_end=2041),
        (2023, 2023, 2041, 2041, "owner_override"),
    ),
    "owner-end": (hill("owner-end", vintage=2021, peak_end=2024), (2023, 2024, 2024, 2033, "owner_override")),
    "owner-inside": (
        hill("owner-inside", vintage=2021, peak_start=2026, peak_end=2028),
        (2023, 2026, 2028, 2033, "owner_override"),
    ),
    "nv": (hill("nv", is_nv=True), (None, None, None, None, "none")),
    "nv-owner": (
        hill("nv-owner", is_nv=True, peak_start=2024, peak_end=2028),
        (2024, 2024, 2028, 2028, "owner_override"),
    ),
    "nv-half": (hill("nv-half", is_nv=True, peak_start=2024), (None, None, None, None, "none")),
    "nv-other-half": (hill("nv-other-half", is_nv=True, peak_end=2028), (None, None, None, None, "none")),
    "undated-owner": (
        hill("undated-owner", peak_start=2024, peak_end=2028),
        (2024, 2024, 2028, 2028, "owner_override"),
    ),
    "undated": (hill("undated"), (None, None, None, None, "none")),
    "vivino-window": (vale("vivino-window", vintage=2021), (2024, 2024, 2030, 2030, "vivino")),
    "grape-window": (vale("grape-window", vintage=2021), (2023, 2024, 2025, 2027, "grape")),
}
CLAIMS = [
    *(claim for claim, _ in WINDOWS.values()),
    says(
        "chablis",
        producer="Domaine Testier",
        cuvee="Vaillons",
        appellation_label="Chablis Premier Cru",
    )
    | {"vintage": 2021, "peak_start": 2026, "peak_end": 2046, "oak_regime": "stainless_steel_only"},
    # One wine, four voices: the strongest wins field by field, then the latest.
    says("voices", "extraction", 9, producer="Chateau Tset", vintage=2016, abv=13.0, importer="Read Imports"),
    says("voices", "seed", 1, producer="Château Test", grapes=["Testtwo", "Mystery Grape"], colour="white"),
    says("voices", "owner", 2, vintage=2022, appellation_label="Hill of Test", cuvee="Crag", acidity=3.0),
    says("voices", "owner", 5, is_nv=False, serve_temp_max_c=9.0, oak_regime="unoaked", grapes=[]),
    says("voices", "openfoodfacts", 9, abv=99.0 / 9, barcode="12345678"),
    says("nv-by-owner", "extraction", 9, producer="Fizz", appellation_label="Hill of Test", vintage=2019),
    says("nv-by-owner", "owner", 1, is_nv=True),
    says("blend", producer="Two Grape House", appellation_label="Vale of Test", colour="white", vintage=2022)
    | {"grapes": ["Testone", "Testtwo"]},
    says(
        "nowhere",
        producer="Somebody\u202e",
        appellation_label="Planet of Test",
        vintage=2021,
        grapes=["Testtwo"],
    ),
    says("misread", "extraction", producer="Misread", appellation_label="Hil of Tset"),
    hill("ranked", vintage=2021, classification="Riserva"),
    hill("ranked-twice", vintage=2021, cuvee="Riserva Foo", classification="Riserva"),
    hill("estate", vintage=2021, classification="Grand Cru Classé"),
    says("gone-unnamed", producer="Gone"),
    says(
        "gone", producer="Gone", appellation_label="Planet of Test", grapes=["Mystery Grape"], peak_start=2024
    ),
]
FULL = {"storage_unit": "walk_in_cellar", "merchant": "Shop", "purchase_price_usd": 30.0}
SHOTS = ("label", "again", "failed", "haul", "glass", "gone", "gone-again", "undated", "double")
SHOTS += ("cider", "cider-again")
SHA = {n: warehouse._sha256(n.encode()) for n in SHOTS}
EVENTS = [
    *(event(wine, "acquired", -9, wine, photo_sha256=SHA["label"], **FULL) for wine in WINDOWS),
    *(event(w, "acquired", -9, w, **FULL) for w in ("chablis", "voices", "nv-by-owner", "blend", "nowhere")),
    event("ghost", "acquired", -9, "never-described", **FULL),
    # Carried forward, moved, corrected.
    event("traveller", "acquired", -8, "peak", purchase_price_usd=30.0),
    event("traveller", "moved", -7, storage_unit="basement_fridge_1", rack_slot="A1", storage_temp_c=8.0),
    event("traveller", "corrected", -6, purchase_price_usd=35.0),
    event("traveller", "moved", -5, storage_unit="basement_fridge_2"),
    event("renamed", "acquired", -8, "misread", **FULL),
    event("renamed", "corrected", -7, "early"),
    # Written together, with one time for all three.
    event("drunk", "acquired", -4, "peak", **FULL),
    event("drunk", "opened", -4),
    event("drunk", "consumed", -4),
    event("open", "acquired", -8, "hold", **FULL),
    event("open", "opened", -1),
    event("warm", "acquired", -8, "hold", provenance_risk="retail_warm_shelf", **FULL),
    event("sound", "acquired", -8, "hold", provenance_risk="none", **FULL),
    event("warm-nv", "acquired", -8, "nv", provenance_risk="retail_warm_shelf", **FULL),
    event("warm-past", "acquired", -8, "past", provenance_risk="retail_warm_shelf", **FULL),
    event("cleared", "acquired", -8, "peak", provenance_risk="retail_warm_shelf", **FULL),
    event("cleared", "corrected", -7, provenance_risk="none"),
    # Drunk to the last bottle, with everything about it left open. Of "undated" another bottle is still there.
    event("gone", "acquired", -8, "gone", photo_sha256=SHA["gone"]),
    event("gone", "consumed", -7),
    event("gone-unnamed", "acquired", -8, "gone-unnamed"),
    event("gone-unnamed", "gifted", -7),
    event("gone-copy", "acquired", -8, "gone", photo_sha256=SHA["gone-again"]),
    event("gone-copy", "consumed", -7),
    event("gone-double", "acquired", -8, "gone", photo_sha256=SHA["double"]),
    event("gone-double", "consumed", -7),
    event("undated-drunk", "acquired", -8, "undated", photo_sha256=SHA["undated"], **FULL),
    event("undated-drunk", "consumed", -7),
    event("haul-drunk", "acquired", -8, "gone", photo_sha256=SHA["haul"]),
    event("haul-drunk", "consumed", -7),
]


def photo(name: str, role: str, status: str, reading: Any = None, **fields: Any) -> Row:
    uri = f"hf://datasets/o/d/blobs/images/{SHA[name][:2]}/{SHA[name]}.jpg"
    row: Row = {"photo_sha256": SHA[name], "hf_blob_uri": uri, "media_type": "image/jpeg", "photo_role": role}
    row |= {
        "extraction_status": status,
        "extracted_json": reading,
        "captured_at": NOW,
        "captured_at_source": "ingest",
    }
    return row | {"ingested_at": NOW} | fields


def reading(unread: int, *producers: str) -> Row:
    return {
        "labels": [{"producer": p, "grapes": [], "legibility": "clear"} for p in producers],
        "pour_hue": None,
        "unread_bottles": unread,
    }


CIDER = reading(0, "Cidrerie")
CIDER["labels"][0]["not_wine"] = "cider"
PHOTOS = [
    photo("label", "front_label", "read", reading(0, "Château Test")),
    photo("again", "front_label", "read", reading(0, "Château Test"), near_duplicate_of=SHA["label"]),
    photo("failed", "back_label", "failed"),
    photo("haul", "haul_group", "read", reading(2, "A", "B")),
    photo("glass", "pour_color", "read", reading(0), near_duplicate_of=SHA["label"]),
    photo("gone", "front_label", "illegible"),
    photo("gone-again", "front_label", "illegible", near_duplicate_of=SHA["gone"]),
    photo("undated", "front_label", "illegible"),
    photo("double", "front_label", "read", reading(0, "Gone"), near_duplicate_of=SHA["undated"]),
    photo("cider", "front_label", "read", CIDER),
    photo("cider-again", "front_label", "read", CIDER, near_duplicate_of=SHA["cider"]),
]


def note(name: str, about: str, score: float | None, **fields: Any) -> Row:
    row = {
        "note_id": bottle(f"note {name}"),
        "bottle_id": bottle(about),
        "opened_at": NOW,
        "recorded_at": NOW,
    }
    return row | {"personal_score_10": score} | fields


@dataclass
class Built:
    result: warehouse.BuildResult
    tables: dict[str, list[Row]]
    ran: set[str]  # the dbt nodes that ran

    def one(self, table: str, **where: Any) -> Row:
        found = self.all(table, **where)
        assert len(found) == 1, found
        return found[0]

    def all(self, table: str, **where: Any) -> list[Row]:
        return [r for r in self.tables[table] if all(r[k] == v for k, v in where.items())]


@dataclass
class BuiltCellar:
    lake: Lake
    first: Built  # as of AS_OF, no liked tasting yet
    second: Built  # as of LATER, two liked tastings
    copy: Lake  # the lake as the second build left it
    error: warehouse.WarehouseError  # of a third build, over lines that break two contracts
    repaired: Built  # after those lines were superseded, with one more outside wine


def build(lake: Lake, as_of: date) -> Built:
    result = warehouse.build(lake, as_of)
    tables = {}
    with warehouse.connect(lake) as con:
        for name in contracts.names("mart"):
            tables[name] = con.sql(f"FROM {name}").to_arrow_table().to_pylist()
    results = json.loads((lake.root / ".build/target/run_results.json").read_text())["results"]
    return Built(result, tables, {r["unique_id"].split(".")[2] for r in results})


def write_unchecked(lake: Lake, table: str, row: Row) -> None:
    """Write a line straight to its file. Lake.append may refuse one that breaks a rule, but the build has to stop
    such a line too: files also come from other computers and from older versions of this package."""
    folder = lake.root / lake.folder(table) / "dt=2026-06-02"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{uuid.uuid4().hex}.jsonl").write_text(json.dumps(row, default=str) + "\n")


def exported(lake: Lake) -> dict[str, bytes]:
    return {
        p.name: p.read_bytes() for p in [*(lake.root / "warehouse").iterdir(), lake.root / "manifest.json"]
    }


@pytest.fixture(scope="module")
def patched() -> Iterator[pytest.MonkeyPatch]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ontology, "stage", with_invented(ontology.stage))
        patch.setattr(corpora, "stage", stage_corpus)
        patch.setattr(vivino, "stage", stage_vivino)
        patch.setattr(embeddings, "stage", stage_embeddings)
        yield patch


@pytest.fixture(scope="module")
def built_cellar(tmp_path_factory: pytest.TempPathFactory, patched: pytest.MonkeyPatch) -> BuiltCellar:
    root = tmp_path_factory.mktemp("warehouse")
    lake = Lake(root / "lake")
    lake.root.mkdir()
    (lake.root / "profile.yaml").write_text("hard_filters: {max_abv: 14.0}\ndiversity: {per_grape: 3}\n")
    # The photos first: the lake refuses a line that names one it does not have.
    lake.append("raw_bottle_photos", PHOTOS)
    lake.append("raw_wine_records", CLAIMS)
    lake.append("raw_bottle_events", EVENTS)
    lake.append("raw_tasting_notes", [note("meh", "drunk", 6.9, note_text="dask")])
    first = build(lake, AS_OF)

    liked = [
        note("loved", "drunk", 9.0, acidity=5.0, oak_perception=1.0, note_text="marn, quillo"),
        note("liked", "grape-window", 7.0),
    ]
    lake.append("raw_tasting_notes", liked)
    second = build(lake, LATER)
    copy = Lake(root / "copy")
    shutil.copytree(lake.root, copy.root)

    before = exported(lake)
    twice = event("drunk", "consumed", 3)
    write_unchecked(lake, "raw_bottle_events", twice)
    write_unchecked(lake, "raw_wine_records", says("peak", "owner", 1, peak_start=2040, peak_end=2030))
    with pytest.raises(warehouse.WarehouseError) as failure:
        warehouse.build(lake, LATER)
    assert exported(lake) == before, "a failed build changed the exported tables"

    later = twice["recorded_at"] + timedelta(days=1)
    lake.append("raw_bottle_events", [twice | {"event_type": "corrected", "recorded_at": later}])
    lake.append("raw_wine_records", [says("peak", "owner", 2, peak_start=2025, peak_end=2029)])
    snapshots = lake.root / "raw/external_snapshots"
    snapshots.mkdir()
    for name in ("later", "xwines-older"):
        shutil.copyfile(lake.root / "warehouse/mart_palate.parquet", snapshots / f"{name}.parquet")
    return BuiltCellar(lake, first, second, copy, failure.value, build(lake, LATER))


# --- windows and statuses ---------------------------------------------------------------------------------------------


@dbt
@pytest.mark.parametrize("wine", WINDOWS)
def test_drinking_window(built_cellar: BuiltCellar, wine: str):
    row = built_cellar.first.one("dim_wines", wine_id=wine)
    got = tuple(row[c] for c in ("drink_from", "peak_start", "peak_end", "drink_by", "window_source"))
    assert got == WINDOWS[wine][1]


@dbt
def test_an_override_keeps_what_the_curve_gives_beside_it(built_cellar: BuiltCellar):
    owner = built_cellar.first.one("dim_wines", wine_id="owner")
    assert (owner["computed_peak_start"], owner["computed_peak_end"]) == (2026, 2030)
    assert (owner["vintage_shift_years"], owner["window_note"]) == (2, "A cold year.")
    assert built_cellar.first.one("dim_wines", wine_id="vivino-window")["vintage_shift_years"] == 0


@dbt
def test_a_real_curve_and_chart_with_an_owners_peak_over_them(built_cellar: BuiltCellar):
    """Chablis 1er Cru: +4 to +20 and a chart of +2 give 2027 to 2043; the owner states 2026 to 2046."""
    wine = built_cellar.first.one("dim_wines", wine_id="chablis")
    assert (wine["vintage_shift_years"], wine["window_source"]) == (2, "owner_override")
    assert (wine["computed_peak_start"], wine["computed_peak_end"]) == (2027, 2043)
    assert (wine["peak_start"], wine["peak_end"]) == (2026, 2046)
    assert wine["drink_from"] <= 2026 and wine["drink_by"] >= 2046
    assert (wine["grapes"], wine["grapes_basis"], wine["oak_level"]) == (["chardonnay"], "appellation", 0)
    assert "kimmeridgian_limestone" in wine["soils"]
    node = built_cellar.first.one("dim_appellations", appellation_id=wine["appellation_id"])
    assert node["level"] == "climat" and node["hierarchy"].startswith("France → Burgundy")


@dbt
def test_status_follows_the_year_and_the_storage_risk(built_cellar: BuiltCellar):
    now: Row = {
        "hold": "HOLD",
        "early": "EARLY_WINDOW",
        "peak": "PEAK",
        "last-peak-year": "PEAK",
        "soon": "DRINK_SOON",
    }
    now |= {
        "past": "PAST_PEAK",
        "nv": None,
        "warm": "DRINK_SOON",
        "warm-nv": "DRINK_SOON",
        "warm-past": "PAST_PEAK",
    }
    now |= {"cleared": "PEAK"}
    then = {"hold": "DRINK_SOON", "early": "DRINK_SOON", "peak": "PAST_PEAK", "owner": "PEAK"}
    for built, wanted in ((built_cellar.first, now), (built_cellar.second, then)):
        got = {n: built.one("mart_cellar_current", bottle_id=bottle(n))["drink_status"] for n in wanted}
        assert got == wanted


@dbt
def test_a_storage_risk_nobody_stated_stays_unknown_and_changes_nothing(built_cellar: BuiltCellar):
    """Three bottles of one wine: nothing said of the risk, said to be sound, and from a warm shelf."""
    ids = [bottle(name) for name in ("hold", "sound", "warm")]
    stated = [None, "none", "retail_warm_shelf"]
    for table in ("fct_cellar_inventory", "mart_cellar_current"):
        assert [built_cellar.first.one(table, bottle_id=i)["provenance_risk"] for i in ids] == stated
    unsaid, sound, warm = (built_cellar.first.one("mart_drink_now", bottle_id=i) for i in ids)
    own = {"bottle_id", "queue_position"}
    assert {k: v for k, v in unsaid.items() if k not in own} == {
        k: v for k, v in sound.items() if k not in own
    }
    assert (unsaid["drink_status"], unsaid["serving_warning"]) == ("HOLD", None)
    assert (warm["drink_status"], warm["urgency_tier"]) == ("DRINK_SOON", "DRINK_IMMEDIATELY")
    # The queue does not ask for it either.
    items = [r["kind"] for i in ids for r in built_cellar.first.all("mart_review_queue", bottle_id=i)]
    assert set(items) <= {"no_photo"}


@dbt
def test_the_queue_puts_open_bottles_then_risks_then_past_peak_first(built_cellar: BuiltCellar):
    names = {bottle(e): e for e in ("open", "warm", "warm-nv", "warm-past", "past", "soon", "last-peak-year")}
    queue = sorted(built_cellar.first.tables["mart_drink_now"], key=lambda r: r["queue_position"])
    assert [names.get(r["bottle_id"]) for r in queue[:5]] == ["open", "warm-past", "warm", "warm-nv", "past"]
    by = {names[r["bottle_id"]]: r for r in queue if r["bottle_id"] in names}
    assert {n: r["urgency_tier"] for n, r in by.items()} == {
        **dict.fromkeys(("open", "warm", "warm-nv", "warm-past", "past"), "DRINK_IMMEDIATELY"),
        **dict.fromkeys(("soon", "last-peak-year"), "DRINK_WITHIN_A_YEAR"),
    }
    assert (
        "premature oxidation" in by["warm"]["serving_warning"] and "backup" in by["warm"]["serving_warning"]
    )
    assert by["open"]["serving_warning"] is None and "Open since 2026-05-31" in by["open"]["reason"]
    assert (by["past"]["years_left"], by["past"]["serve_temp_min_f"]) == (-4, 50.0)


ESTIMATED = {  # as of 2026: the reason, for a window worked out from a curve
    "hold": "By the estimate it is not ready before 2027.",
    "early": "Ready to drink by the estimate; its estimated peak starts in 2027.",
    "peak": "At its estimated peak until 2029.",
    "last-peak-year": "This is the last year of its estimated peak.",
    "soon": "Its estimated peak ended in 2023 and its estimated window ends in 2027.",
    "past": "Its estimated window ended in 2022.",
    "vivino-window": "At its estimated peak until 2030.",
}


@dbt
def test_a_year_that_was_worked_out_is_called_an_estimate(built_cellar: BuiltCellar):
    def row(built: Built, name: str) -> Row:
        return built.one("mart_drink_now", bottle_id=bottle(name))

    assert {n: row(built_cellar.first, n)["reason"] for n in ESTIMATED} == ESTIMATED
    past, both = row(built_cellar.first, "past"), row(built_cellar.first, "warm-past")
    assert past["serving_warning"].startswith(
        "By the estimate it may have faded: taste it before you serve it"
    )
    assert both["reason"].endswith("and its estimated window ended in 2022.")
    assert (past["window_source"], row(built_cellar.first, "vivino-window")["window_source"]) == (
        "appellation",
        "vivino",
    )


@dbt
def test_a_year_the_owner_stated_is_not_called_an_estimate(built_cellar: BuiltCellar):
    owner = built_cellar.first.one("mart_drink_now", bottle_id=bottle("owner"))
    assert (owner["reason"], owner["window_source"]) == ("At its peak until 2041.", "owner_override")
    gone = built_cellar.second.one("mart_drink_now", bottle_id=bottle("nv-owner"))
    assert gone["reason"] == "Its window ended in 2028."
    assert gone["serving_warning"].startswith("It may have faded: taste it before you serve it")
    # The owner stated the last peak year alone; the end of the window is still the curve's.
    half = built_cellar.first.one("mart_drink_now", bottle_id=bottle("owner-end"))
    assert half["reason"] == "Its peak ended in 2024 and its estimated window ends in 2033."


@dbt
@pytest.mark.parametrize(
    "name, estimated",
    [
        ("hold", (True, True, True, True)),
        ("vivino-window", (True, True, True, True)),
        ("owner", (False, False, False, False)),
        ("nv-owner", (False, False, False, False)),  # no curve at all
        ("owner-end", (True, True, False, True)),
        (
            "owner-inside",
            (True, False, False, True),
        ),  # the curve opens earlier and closes later than that peak
        ("nv", (None, None, None, None)),
        ("nv-half", (None, None, None, None)),  # one year was stated, and there is still no window
    ],
)
def test_each_year_of_a_window_says_whether_it_is_an_estimate(
    built_cellar: BuiltCellar, name: str, estimated: tuple[bool | None, ...]
):
    row = built_cellar.first.one("mart_cellar_current", bottle_id=bottle(name))
    years = ("drink_from", "peak_start", "peak_end", "drink_by")
    assert tuple(row[f"{year}_is_estimate"] for year in years) == estimated


# --- bottles ----------------------------------------------------------------------------------------------------------


@dbt
def test_a_field_is_carried_forward_until_an_event_changes_it(built_cellar: BuiltCellar):
    history = sorted(
        built_cellar.first.all("fct_cellar_inventory", bottle_id=bottle("traveller")),
        key=lambda r: r["event_seq"],
    )
    assert [r["purchase_price_usd"] for r in history] == [30, 30, 35, 35]
    assert [r["storage_unit"] for r in history] == [
        None,
        "basement_fridge_1",
        "basement_fridge_1",
        "basement_fridge_2",
    ]
    # The slot and the temperature belong to the fridge it left.
    assert [r["rack_slot"] for r in history] == [None, "A1", "A1", None]
    assert [r["storage_temp_c"] for r in history] == [11, 8, 8, 11]
    assert [r["is_current"] for r in history] == [False, False, False, True]


@dbt
def test_a_corrected_bottle_is_the_other_wine(built_cellar: BuiltCellar):
    assert built_cellar.first.one("mart_cellar_current", bottle_id=bottle("renamed"))["wine_id"] == "early"
    # The wine it was taken for has no appellation anybody knows, but no bottle is that wine any more.
    assert "misread" not in {r["wine_id"] for r in built_cellar.first.tables["mart_review_queue"]}
    history = built_cellar.first.all("fct_cellar_inventory", bottle_id=bottle("renamed"))
    assert sorted((r["event_seq"], r["wine_id"]) for r in history) == [(1, "misread"), (2, "early")]


@dbt
def test_a_bottle_that_was_drunk_leaves_the_cellar_and_keeps_its_history(built_cellar: BuiltCellar):
    assert built_cellar.first.all("mart_cellar_current", bottle_id=bottle("drunk")) == []
    history = sorted(
        built_cellar.first.all("fct_cellar_inventory", bottle_id=bottle("drunk")),
        key=lambda r: r["event_seq"],
    )
    assert [r["status"] for r in history] == ["in_cellar", "opened", "consumed"]
    assert built_cellar.first.one("fct_tasting_notes", bottle_id=bottle("drunk"))["wine_id"] == "peak"


# --- wines ------------------------------------------------------------------------------------------------------------


@dbt
def test_the_strongest_then_the_latest_statement_wins_for_each_field(built_cellar: BuiltCellar):
    wine = built_cellar.first.one("dim_wines", wine_id="voices")
    assert (wine["producer"], wine["vintage"], wine["abv"]) == ("Château Test", 2022, 13.0)
    assert (wine["importer"], wine["barcode"]) == ("Read Imports", "12345678")
    assert wine["appellation_id"] == "tl-hill-crag"  # the label and the cuvée together go deeper
    assert wine["display_name"] == "2022 Château Test Hill of Test Crag"
    assert (wine["acidity"], wine["minerality"], wine["oak_level"]) == (3, 5, 0)
    assert wine["structure_basis"] == "stated"
    assert (wine["serve_temp_min_c"], wine["serve_temp_max_c"]) == (9, 9)
    assert built_cellar.first.one("dim_wines", wine_id="nv-by-owner")["vintage_status"] == "non_vintage"


@dbt
def test_a_classification_tells_two_wines_apart_and_is_not_said_twice(built_cellar: BuiltCellar):
    names = {r["wine_id"]: r["display_name"] for r in built_cellar.first.tables["dim_wines"]}
    assert names["peak"] == names["estate"] == "2021 Château Test Hill of Test"
    assert names["ranked"] == "2021 Château Test Hill of Test Riserva"
    assert names["ranked-twice"] == "2021 Château Test Hill of Test Riserva Foo"
    assert built_cellar.first.one("dim_wines", wine_id="estate")["classification"] == "Grand Cru Classé"


@dbt
def test_what_nobody_stated_comes_from_vivino_the_appellation_or_the_grape(built_cellar: BuiltCellar):
    red = built_cellar.first.one("dim_wines", wine_id="vivino-window")
    # Vivino's body comes from the wine across vintages, never from another vintage.
    assert (red["body"], red["tannin"], red["structure_basis"]) == (4.5, 3, "vivino")
    assert (red["grapes"], red["grapes_basis"]) == (
        ["testtwo"],
        "appellation",
    )  # its own colour's grapes only
    in_cellar = built_cellar.first.one("mart_cellar_current", bottle_id=bottle("vivino-window"))
    assert (in_cellar["market_price_usd"], in_cellar["vivino_rating"]) == (40, 4.1)
    assert built_cellar.first.one("dim_wines", wine_id="grape-window")["structure_basis"] == "grape"
    assert built_cellar.first.one("dim_wines", wine_id="peak")["structure_basis"] == "appellation"


@dbt
def test_an_unresolved_wine_waits_in_the_queue_and_its_bottle_stays_listed(built_cellar: BuiltCellar):
    assert built_cellar.first.all("dim_wines", wine_id="nowhere") == []
    assert (
        built_cellar.first.one("mart_review_queue", item_id="unmatched_appellation:nowhere")["severity"]
        == "blocks_enrichment"
    )
    row = built_cellar.first.one("mart_cellar_current", bottle_id=bottle("nowhere"))
    assert (row["needs_review"], row["appellation"], row["producer"]) == (True, "Planet of Test", "Somebody")
    assert row["window_source"] == "grape"
    ghost = built_cellar.first.one("mart_cellar_current", bottle_id=bottle("ghost"))
    assert (ghost["display_name"], ghost["needs_review"], ghost["drink_status"]) == (
        "never-described",
        True,
        None,
    )


@dbt
def test_the_review_queue_covers_every_kind(built_cellar: BuiltCellar):
    items = {r["item_id"]: r for r in built_cellar.first.tables["mart_review_queue"]}
    traveller = bottle("traveller")
    for id_ in (
        "unknown_vintage:undated",
        "grape_not_authorised:voices",
        f"missing_merchant:{traveller}",
        f"no_photo:{traveller}",
        f"near_duplicate_photo:{SHA['again']}",
        f"unread_photo:{SHA['failed']}",
        f"unread_photo:{SHA['haul']}",
    ):
        assert id_ in items
    # No list of grapes is broken by a blend, and two photos of a glass say nothing about bottles.
    assert "grape_not_authorised:blend" not in items and f"near_duplicate_photo:{SHA['glass']}" not in items
    detail = items["grape_not_authorised:voices"]["detail"]
    assert "Mystery Grape" in detail and "testtwo" in detail
    # Without a vintage there is no window, unless the owner stated one: then the item must not deny it.
    assert items["unknown_vintage:undated"]["detail"].endswith("so it has no drinking window.")
    stated_window = items["unknown_vintage:undated-owner"]["detail"]
    assert "no drinking window" not in stated_window
    assert stated_window.endswith("the peak years the owner stated cannot be compared with an ageing curve.")
    # One peak year alone is no window; which one to ask for is said.
    for wine, missing, stated in (("nv-half", "last", 2024), ("nv-other-half", "first", 2028)):
        item = items[f"missing_peak_year:{wine}"]
        assert (item["severity"], item["wine_id"]) == ("blocks_enrichment", wine)
        assert f"The {missing} year of the peak" in item["detail"] and f"only {stated} was" in item["detail"]
    assert not {"missing_peak_year:nv", "missing_peak_year:owner-end"} & set(items)
    kinds = {r["kind"] for r in items.values()} | {"unplaced_bottle", "missing_price"}
    assert kinds == set(contracts.enum("mart_review_queue", "kind"))


@dbt
def test_nothing_is_asked_about_a_wine_whose_last_bottle_is_gone(built_cellar: BuiltCellar):
    asked = {r["item_id"]: r for r in built_cellar.first.tables["mart_review_queue"]}
    gone = {bottle(b) for b in ("gone", "gone-unnamed", "gone-copy", "gone-double", "haul-drunk")}
    gone |= {"gone", "gone-unnamed"}
    # Nobody knows whether the unread bottles of the group are gone too, or whether the other bottle was real.
    still = {f"unread_photo:{SHA['haul']}", f"near_duplicate_photo:{SHA['double']}"}
    # The ontology can learn a name without the bottle.
    still.add("unmatched_appellation:gone")
    assert {i for i, r in asked.items() if gone & {r["wine_id"], r["bottle_id"]}} == still <= set(asked)
    assert not {
        f"{kind}:{SHA[p]}"
        for kind in ("unread_photo", "near_duplicate_photo")
        for p in ("gone", "gone-again")
    } & set(asked)
    # One bottle of this wine was drunk, and another is there to look at.
    assert {"unknown_vintage:undated", f"unread_photo:{SHA['undated']}"} <= set(asked)


@dbt
def test_a_drink_that_is_not_wine_is_not_asked_about(built_cellar: BuiltCellar):
    asked = built_cellar.first.tables["mart_review_queue"]
    assert [r["item_id"] for r in asked if r["photo_sha256"] in (SHA["cider"], SHA["cider-again"])] == []


# --- outside wines, palate, recommendations ---------------------------------------------------------------------------


@dbt
def test_the_words_of_a_review_move_the_axes_once_and_a_pair_uses_up_its_words(built_cellar: BuiltCellar):
    def wine(name: str) -> Row:
        return built_cellar.first.one("dim_reference_wines", reference_id=f"winemag:{name}")

    assert wine("zingy")["acidity"] == 3.5  # said twice, counted once
    assert wine("no-plank")["oak_level"] == 0  # 1 less 1, without plank's own 1
    assert wine("both")["oak_level"] == 1  # each said on its own
    assert wine("wooden")["oak_level"] == 5
    assert (wine("given")["acidity"], wine("given")["structure_basis"]) == (1, "source")
    assert (wine("strange")["structure_basis"], wine("strange")["structure_vector"]) == ("unknown", None)
    assert wine("pink")["colour"] == "rose"  # as the source says, not as the grape is
    assert wine("close")["structure_vector"] == [1.5, 0.5, -0.5, -2.5, -1.5, -0.5, -1.5]


@dbt
def test_the_title_states_the_colour_before_the_grape_does_and_after_the_source(built_cellar: BuiltCellar):
    wines = {w["title"]: w for w in built_cellar.first.all("dim_reference_wines")}
    assert {title: wines[title]["colour"] for title in TITLED} == TITLED
    assert wines["Rosato 2014 Testthree"]["colour"] == "red"  # its maker is called so
    assert wines["Rosé, says the title"]["colour"] == "red"
    assert wines["Quillo Sparkling Red"]["colour"] == "red"
    # A rosé of a white blend keeps the structure of the blend; no other colour is given another's.
    pink, red = wines["Quillo Brut Rosé"], wines["Quillo Sparkling Red"]
    assert (pink["colour"], pink["structure_basis"], pink["acidity"]) == ("rose", "grape", 4)
    assert (red["structure_basis"], red["acidity"]) == ("unknown", None)
    assert settings.ontology("colour_words")["titles"].keys() <= set(
        contracts.enum("dim_reference_wines", "colour")
    )


@dbt
def test_the_palate_starts_from_what_was_bought_and_moves_to_what_was_liked(built_cellar: BuiltCellar):
    cold, warm = (b.one("mart_palate") for b in (built_cellar.first, built_cellar.second))
    owned = {r["wine_id"] for r in built_cellar.first.all("fct_cellar_inventory", is_current=True)}
    assert (cold["basis"], cold["wines_used"]) == ("cold_start", len(owned))
    assert (warm["basis"], warm["wines_used"]) == ("scored_tastings", 2)
    # The 9 weighs 3 and the 7 weighs 1. Acidity and oak were perceived in the first glass, the rest is the wine's.
    assert warm["acidity"] == pytest.approx((3 * 5 + 3) / 4)
    assert warm["oak_level"] == pytest.approx((3 * 1 + 1) / 4)
    assert warm["body"] == pytest.approx((3 * 2 + 3) / 4)
    assert warm["structure_vector"][0] == pytest.approx(warm["acidity"] - 2.5)
    assert len(warm["note_vector"]) == 256


@dbt
def test_recommendations_keep_the_filters_and_the_caps(built_cellar: BuiltCellar):
    for built in (built_cellar.first, built_cellar.second):
        ranked = sorted(built.tables["mart_recommendations"], key=lambda r: r["rank"])
        titles = [r["title"] for r in ranked]
        assert titles[0] == "close" and "further" not in titles  # one per producer
        # Owned, a blend of a house whose blend is owned, too strong, too much oak, grape not known.
        assert not {"mine", "my-blend", "strong", "wooden", "strange"} & set(titles)
        assert sum(r["grape_id"] == "testone" for r in ranked) == 3  # the owner's profile says 3
        assert [r["rank"] for r in ranked] == list(range(1, len(ranked) + 1))


@dbt
def test_a_wine_without_a_review_does_not_win_by_having_none(built_cellar: BuiltCellar):
    """A structure cosine runs higher than a note cosine, so structure alone would put it above a better match."""
    ranked = {r["title"]: r for r in built_cellar.second.tables["mart_recommendations"]}
    mute, fair = ranked["mute"], ranked["fair"]
    assert mute["note_similarity"] is None
    assert fair["structure_similarity"] > mute["structure_similarity"] > fair["score"]
    assert fair["score"] > mute["score"]

    # The stand-in is the mean over every wine that passes the filters, owned ones included.
    passed = [
        r["reference_id"]
        for r in built_cellar.second.tables["dim_reference_wines"]
        if r["structure_vector"] and (r["abv"] or 0) <= 14 and r["oak_level"] <= 4
    ]
    with warehouse.connect(built_cellar.copy) as con:
        row = con.execute(
            "SELECT avg(array_cosine_similarity(e.embedding, p.note_vector)) FROM dim_reference_wines"
            " JOIN mart_wine_embeddings AS e USING (text_sha), mart_palate AS p WHERE list_contains(?, reference_id)",
            [passed],
        ).fetchone()
    assert row and mute["score"] == pytest.approx(0.5 * mute["structure_similarity"] + 0.5 * row[0], abs=1e-6)


# --- the build itself --------------------------------------------------------------------------------------------------


@dbt
def test_a_failed_build_names_the_broken_rules(built_cellar: BuiltCellar):
    message = str(built_cellar.error)
    assert "fct_cellar_inventory.inventory_conservation: 1 rows" in message
    assert "dim_wines.window_monotonicity: 1 rows" in message


@dbt
def test_the_outside_wines_are_only_rebuilt_when_their_files_change(built_cellar: BuiltCellar):
    reference = {"int_reference_words", "dim_reference_wines", "dim_reference_wines_keeps_its_contract"}
    assert reference <= built_cellar.first.ran
    assert not reference & built_cellar.second.ran
    assert "mart_recommendations_keeps_its_contract" in built_cellar.second.ran
    assert "mart_wine_embeddings_keeps_its_contract" in built_cellar.second.ran  # a note was added
    assert reference <= built_cellar.repaired.ran
    assert built_cellar.repaired.one("dim_reference_wines", title="newcomer")


@dbt
def test_the_manifest_says_what_was_built(built_cellar: BuiltCellar):
    manifest = json.loads((built_cellar.copy.root / "manifest.json").read_text())
    assert (
        manifest["as_of"] == LATER.isoformat() and manifest["raw_sha256"] == built_cellar.copy.fingerprint()
    )
    assert manifest["sha256"] == built_cellar.second.result.sha256
    for name, table in manifest["tables"].items():
        path = built_cellar.copy.root / "warehouse" / f"{name}.parquet"
        assert table == {
            "rows": len(built_cellar.second.tables[name]),
            "sha256": warehouse._file_sha256(path),
        }


@dbt
def test_a_build_says_which_outside_sources_it_used(built_cellar: BuiltCellar):
    result = built_cellar.repaired.result
    used = {name: count for name, count in result.sources.items() if count is not None}
    assert used == {"winemag": len(CORPUS + EXTRA), "vivino": 3}
    assert {"xwines", "eambrosia_pdo"} <= set(result.sources) - set(used)
    # What was left out is said in the result, and for as long as it is true: the corpora are not staged every time.
    unfit = "3 invented values do not fit"
    assert built_cellar.first.result.warnings == built_cellar.second.result.warnings == [unfit]
    assert len(result.warnings) == 2 and result.warnings[0] == unfit
    assert "xwines-older.parquet" in result.warnings[1]
    assert warehouse._left_out(built_cellar.lake) == result.warnings[1:]
    assert f"absent: eambrosia_pdo, xwines\nwarning: {unfit}\nwarning: xwines" in str(result)
    manifest = json.loads((built_cellar.lake.root / "manifest.json").read_text())
    assert (manifest["sources"], manifest["warnings"]) == (result.sources, result.warnings)


@dbt
def test_it_is_only_rebuilt_when_something_changed(
    built_cellar: BuiltCellar, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    lake = Lake(tmp_path / "lake")
    shutil.copytree(built_cellar.copy.root, lake.root)
    built: list[date] = []
    # Called without leave to download: a question or a new bottle does not wait for the network.
    monkeypatch.setattr(warehouse, "_build", lambda _, as_of: built.append(as_of))
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", LATER.isoformat())
    warehouse.ensure_fresh(lake)
    assert built == []
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", "2035-06-16")
    warehouse.ensure_fresh(lake)
    assert built == [date(2035, 6, 16)]
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", LATER.isoformat())
    (lake.root / "profile.yaml").write_text("liking_threshold: 8.0\n")
    warehouse.ensure_fresh(lake)
    (lake.root / "profile.yaml").write_bytes((built_cellar.copy.root / "profile.yaml").read_bytes())
    lake.append("raw_bottle_events", [event("another", "acquired", 0, "peak")])
    warehouse.ensure_fresh(lake)
    assert len(built) == 3


@dbt
def test_without_the_text_model_the_cellar_is_built_and_a_later_build_adds_the_vectors(
    lake: Lake, patched: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
):
    def missing(offline: bool) -> str:
        assert offline, "a rebuild tried the network"
        raise FileNotFoundError("no model")

    monkeypatch.setattr(embeddings, "stage", REAL_STAGE)
    monkeypatch.setattr(embeddings, "_snapshot", missing)
    embeddings._model.cache_clear()
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", AS_OF.isoformat())
    lake.append("raw_wine_records", [WINDOWS["peak"][0]])
    lake.append("raw_bottle_events", [event("mine", "acquired", -9, "peak", **FULL)])
    warehouse.ensure_fresh(lake)
    [vivino_said, model_said] = json.loads((lake.root / "manifest.json").read_text())["warnings"]
    assert (
        "recommendations are missing or incomplete" in model_said
        and "`wine-registry fetch model`" in model_said
    )
    with warehouse.connect(lake) as con:
        counts = {name: con.table(name).count("*").fetchall()[0][0] for name in contracts.names("mart")}
    assert (counts["mart_cellar_current"], counts["mart_drink_now"], counts["mart_palate"]) == (1, 1, 1)
    # Structure alone is not passed off as the full score.
    assert (
        counts["dim_reference_wines"] > 0 == counts["mart_wine_embeddings"] == counts["mart_recommendations"]
    )

    monkeypatch.setattr(embeddings, "_model", Words)
    after = build(lake, AS_OF)
    assert after.result.warnings == [vivino_said]
    assert any(r["note_similarity"] is not None for r in after.tables["mart_recommendations"])


@dbt
def test_an_empty_lake_builds_and_dbt_prints_nothing(
    lake: Lake, patched: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
):
    empty = build(lake, AS_OF)
    assert capfd.readouterr().out == ""
    for name in ("mart_cellar_current", "mart_palate", "mart_recommendations", "mart_review_queue"):
        assert empty.tables[name] == []


def test_a_reader_without_tables_is_told_what_to_run(lake: Lake):
    with pytest.raises(warehouse.WarehouseError, match="wine-registry build"):
        warehouse.connect(lake)


@pytest.fixture
def outdated(built_cellar: BuiltCellar, tmp_path: Path) -> Lake:
    """A lake whose tables were built before the contract had one of its columns."""
    lake = Lake(tmp_path / "lake")
    shutil.copytree(built_cellar.copy.root, lake.root)
    table, whole = lake.root / "warehouse/mart_cellar_current.parquet", tmp_path / "whole.parquet"
    table.rename(whole)
    lacking = f"SELECT * EXCLUDE (drink_by_is_estimate) FROM read_parquet('{whole}')"
    duckdb.execute(f"COPY ({lacking}) TO '{table}' (FORMAT parquet)")
    return lake


@dbt
def test_a_reader_of_tables_of_another_version_is_told_what_to_run(outdated: Lake):
    with pytest.raises(warehouse.WarehouseError, match="another version.*wine-registry build"):
        warehouse.connect(outdated)


@dbt
def test_tables_of_another_version_are_rebuilt_before_they_are_read(
    outdated: Lake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", LATER.isoformat())
    newer = shutil.copytree(settings.CONTRACTS, tmp_path / "contracts")
    with (newer / "mart_cellar_current.odcs.yaml").open("a") as contract:
        contract.write("# a new column\n")
    monkeypatch.setattr(settings, "CONTRACTS", newer)
    table = outdated.root / "warehouse/mart_cellar_current.parquet"
    monkeypatch.setattr(warehouse, "_build", lambda *_: shutil.copyfile(tmp_path / "whole.parquet", table))
    warehouse.ensure_fresh(outdated)
    with warehouse.connect(outdated) as con:
        assert con.execute("SELECT count(drink_by_is_estimate) FROM mart_cellar_current").fetchone() != (0,)


def test_a_second_build_waits_and_then_gives_up(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(warehouse, "LOCK_SECONDS", 0.2)
    with warehouse._lock(lake), pytest.raises(warehouse.WarehouseError, match="another build"):
        warehouse.build(lake, AS_OF)


def test_a_wrong_profile_is_reported_as_a_build_that_failed(lake: Lake):
    (lake.root / "profile.yaml").write_text("liking_treshold: 8\n")
    with pytest.raises(warehouse.WarehouseError, match="liking_treshold"):
        warehouse.build(lake, AS_OF)


def test_the_kept_marts_name_every_staged_file_they_read():
    """A file missing from KEPT would leave a mart stale when it changes."""
    for models, files in warehouse.KEPT.values():
        found = {p.stem: p.read_text() for p in (settings.DBT / "models").rglob("*.sql")}
        read, todo = set(), list(models)
        while todo:
            sql = found[todo.pop()]
            read |= set(re.findall(r"staged\('(\w+)'\)", sql))
            upstream = set(re.findall(r"ref\('(\w+)'\)", sql))
            todo += upstream
            # A model that is not skipped with them must be a view: it would be rebuilt under them.
            assert all(u in models or f"/staging/{u}.sql" in _path(u) for u in upstream)
        assert read == set(files)


def _path(model: str) -> str:
    return next(p.as_posix() for p in (settings.DBT / "models").rglob(f"{model}.sql"))


def rendered(sql: str) -> str:
    """The SQL of a model or macro, reading tables of the same names as the models and staged files."""
    macros = (settings.DBT / "macros" / "text.sql").read_text()
    steps = settings.ontology("name_normalisation")["steps"]
    names = {"ref": str, "staged": str, "axes": lambda: list(ontology.axes()), "var": lambda _: steps}
    return jinja2.Environment().from_string(macros + sql).render(names)


def test_names_are_normalised_alike_in_python_and_in_sql(tmp_path: Path, lake: Lake):
    stage_ontology(lake, tmp_path)
    con = duckdb.connect()
    names = con.execute(
        f"SELECT unnest([name, hierarchy, pdo_id] || aliases) FROM read_parquet('{tmp_path}/ontology_appellations.parquet')"
        f" UNION SELECT name FROM read_parquet('{tmp_path}/ontology_grapes.parquet')"
    ).fetchall()
    texts = sorted(
        {n for (n,) in names if n} | {"L'Étoile  1ER CRU «Œuf»", "Saint-Aubin Ier cru", "Côte-d’Or & Cie."}
    )
    assert len(texts) > 100
    sql = rendered("{{ normalise('t') }}").strip()
    got = con.execute(f"SELECT t, {sql} FROM (SELECT unnest(?::VARCHAR[]) AS t)", [texts]).fetchall()
    assert dict(got) == {t: ontology.normalise(t) for t in texts}


LABELS = [
    ("Chablis", "Les Inconnus Premier Cru", "fr-burgundy-chablis-1er-cru"),
    ("Chablis Premier Cru", "1er Cru Les Inconnus", "fr-burgundy-chablis-1er-cru"),
    ("Alsace", "Inconnu Grand Cru", "fr-alsace-grand-cru"),
    ("Alsace", "Sommerberg Grand Cru", "fr-alsace-grand-cru-sommerberg"),
    ("Beaujolais", "Les Inconnus Premier Cru", "fr-beaujolais"),
    ("Rioja Gran Reserva", None, "es-rioja"),
    ("Champagne Extra Brut", "Foo", "fr-champagne"),
    ("Barolo", "Cannubi Riserva", "it-piedmont-langhe-barolo-cannubi"),
    ("Sancerre", None, "fr-loire-centre-loire-sancerre"),
    ("Reserva", None, None),
    ("Nowhere Riserva", "Premier Cru", None),
    (None, "Chablis", None),
]


def test_a_label_names_the_same_place_in_python_and_in_sql(tmp_path: Path, lake: Lake):
    """Every name of the ontology as a label, with cuvées that state a tier, a climat, an ageing word or nothing."""
    stage_ontology(lake, tmp_path)
    con = duckdb.connect()
    for table in ("ontology_names", "ontology_label_words"):
        con.execute(f"CREATE TABLE {table} AS FROM read_parquet('{tmp_path}/{table}.parquet')")
    names = [n for (n,) in con.execute("SELECT name_norm FROM ontology_names ORDER BY name_norm").fetchall()]
    cuvees = [None, "Premier Cru", "Foo Grand Cru", "Riserva Foo", "Grand Cru Foo 1er Cru", *names[::7]]
    pairs = [(label, cuvee) for label, cuvee, _ in LABELS]
    pairs += list(zip(names, cycle(cuvees), strict=False))
    # A climat behind the place it lies in, with its tier.
    pairs += [(a, f"{b} Premier Cru") for n in names for a, _, b in [n.partition(" ")] if b]
    con.execute("CREATE TABLE int_wine_claims (wine_id INTEGER, appellation_label VARCHAR, cuvee VARCHAR)")
    con.execute(
        "INSERT INTO int_wine_claims SELECT unnest(range(len($1))), unnest($1), unnest($2)",
        [[label for label, _ in pairs], [cuvee for _, cuvee in pairs]],
    )
    got = dict(con.execute(rendered(Path(_path("int_wine_appellations")).read_text())).fetchall())
    assert [got.get(i) for i in range(len(LABELS))] == [node for *_, node in LABELS]
    for i, pair in enumerate(pairs):
        assert got.get(i) == ontology.resolve(*pair), pair


def test_a_grape_says_nothing_about_a_place_that_makes_another_kind_of_wine(tmp_path: Path, lake: Lake):
    stage_ontology(lake, tmp_path)
    cask = {"scope": "appellation", "scope_id": "tl-cask", "colour": "white", "unlike_grape": True}
    add(tmp_path / "ontology_styles.parquet", [*STYLES, cask])
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE int_wine_traits AS SELECT unnest(['plain', 'cask']) AS wine_id,"
        " unnest(['tl-other', 'tl-cask']) AS appellation_id, 'white' AS colour, ['testone'] AS grapes"
    )
    con.execute(f"CREATE TABLE ontology_styles AS FROM read_parquet('{tmp_path}/ontology_styles.parquet')")
    sql = rendered(Path(_path("int_wine_styles")).read_text())
    found = {row["wine_id"]: row for row in con.sql(sql).to_arrow_table().to_pylist()}
    assert (found["plain"]["structure_basis"], found["plain"]["curve"]) == ("grape", [1, 2, 3, 5])
    assert {k: v for k, v in found["cask"].items() if v is not None} == {"wine_id": "cask"}


DENIED = [
    "It isn't at all crisp.",
    "not sweet, spicy",
    "low in acidity",
    "no overt oak",
    "not without oak",
    "without firm tannins",
    "not big tannins",
    "never crisp or tart",
    "Spicy at first, but not spicy later, never spicy",
    "crisp, not",
    "not",
    "not very",
]


def test_a_text_moves_the_axes_alike_in_python_and_in_sql(tmp_path: Path, lake: Lake):
    """Every term of the taxonomy alone, next to every kind of neighbour, denied, and written in awkward ways."""
    stage_ontology(lake, tmp_path)
    con = duckdb.connect()
    for table in ("taxonomy_terms", "taxonomy_negation"):
        con.execute(f"CREATE TABLE {table} AS FROM read_parquet('{tmp_path}/{table}.parquet')")
    terms = [term for (term,) in con.execute("SELECT term FROM taxonomy_terms ORDER BY term").fetchall()]
    texts = [*terms, *(f"{a} {b}" for a, b in zip(terms, terms[1:] + terms[:1], strict=True))]
    texts += [f"{t.replace(' ', '-').upper()}, not {t}!" for t in terms] + [
        " ".join(terms),
        "Crème brûlée, 2 oz.",
    ]
    negation = settings.ontology("tasting_taxonomy")["negation"]
    texts += [f"{word} {term}" for word in negation["negating"] for term in terms]
    texts += [f"not {word} {term}" for word, term in zip(cycle(negation["passed_over"]), terms, strict=False)]
    texts += [f"{word} crisp" for word in negation["passed_over"]] + negation["passed_over"]
    texts += DENIED
    con.execute("CREATE TABLE notes_in AS SELECT unnest(?::VARCHAR[]) AS note_text", [texts])
    con.execute("CREATE TABLE corpus AS SELECT note_text AS reference_id, note_text FROM notes_in")
    con.execute("CREATE VIEW stg_reference_corpus AS FROM corpus")
    sql = rendered(Path(_path("int_reference_words")).read_text())
    moved = {row["reference_id"]: row for row in con.sql(sql).to_arrow_table().to_pylist()}
    for text in texts:
        got = {a: min(5, max(0, 2.5 + (moved[text][a] if text in moved else 0))) for a in ontology.axes()}
        assert got == pytest.approx({a: ontology.text_axes(text).get(a, 2.5) for a in ontology.axes()}), text
