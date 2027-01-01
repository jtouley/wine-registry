"""One small invented cellar, built with dbt a few times; most tests only read what those builds left."""

from __future__ import annotations

import io
import itertools
import json
import os
import pickle
import re
import shutil
import subprocess
import sys
import unicodedata
import uuid
import warnings
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pytest
from conftest import made, store_shops
from PIL import Image

from wine_registry import builds, contracts, ontology, settings, warehouse
from wine_registry.enrichment import corpora, embeddings, vivino
from wine_registry.enrichment import outside as stored
from wine_registry.ingest import cellar, change, mistakes, units, wines
from wine_registry.lake import Lake
from wine_registry.recs import pairing, reminders

dbt = pytest.mark.dbt
AXES = ("acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice")
AS_OF, LATER = date(2026, 6, 15), date(2035, 6, 15)
NOW = datetime(2026, 6, 1, 12)
Row = dict[str, Any]
Rendered = Callable[[str], str]
stage_ontology = ontology.stage  # the real one: `patched` puts another in its place for the whole file

# --- an invented piece of ontology, added to the real one ------------------------------------------------------------

HILL = {"country": "Testland", "hierarchy": "Testland → Hill of Test", "aliases": [], "source": "ontology"}
HILL_RULES = {"prescribed_grapes": ["testone"], "prescribed_unknown": [], "prescribed_is_complete": True}
NODES = [
    HILL
    | {
        "appellation_id": "tl",
        "name": "Testland",
        "level": "country",
        "colours": [],
        "grapes": [],
        "prescribed_grapes": [],
        "prescribed_unknown": [],
        "prescribed_is_complete": False,
        "soils": [],
    },
    HILL
    | {"appellation_id": "tl-hill", "name": "Hill of Test", "level": "appellation", "parent_id": "tl"}
    | {"colours": ["white"], "grapes": ["testone"], "soils": ["chalk"]}
    | HILL_RULES,
    HILL
    | {"appellation_id": "tl-hill-crag", "name": "Crag", "level": "climat", "parent_id": "tl-hill"}
    | {"colours": ["white"], "grapes": ["testone"], "soils": ["chalk"]}
    | HILL_RULES,
    HILL
    | {"appellation_id": "tl-vale", "name": "Vale of Test", "level": "appellation", "parent_id": "tl"}
    | {"colours": ["white", "red"], "grapes": ["testtwo"], "soils": []}
    | {"prescribed_grapes": ["testtwo"], "prescribed_unknown": ["Tset N"], "prescribed_is_complete": False},
    # Its rules name both grapes and leave room for others, and it has no style of its own.
    HILL
    | {"appellation_id": "tl-mere", "name": "Mere of Test", "level": "appellation", "parent_id": "tl"}
    | {"colours": ["white", "red"], "grapes": ["testone", "testtwo"], "soils": []}
    | {
        "prescribed_grapes": ["testone", "testtwo"],
        "prescribed_unknown": [],
        "prescribed_is_complete": False,
    },
    HILL
    | {"appellation_id": "tl-moor", "name": "Moor of Test", "level": "appellation", "parent_id": "tl"}
    | {"colours": ["white", "red"], "grapes": ["testtwo"], "soils": []}
    | {"prescribed_grapes": [], "prescribed_unknown": [], "prescribed_is_complete": False},
]
NAMES = {
    "Hill of Test": ("tl-hill", 2),
    "Hill of Test Crag": ("tl-hill-crag", 3),
    "Vale of Test": ("tl-vale", 2),
    "Mere of Test": ("tl-mere", 2),
    "Moor of Test": ("tl-moor", 2),
}
IMPLIED: list[Row] = [
    {"appellation_id": place, "colour": colour, "grape_id": grape}
    for place, colour, grape in (
        ("tl-hill", "white", "testone"),
        ("tl-hill-crag", "white", "testone"),
        ("tl-mere", "white", "testone"),
        ("tl-mere", "red", "testtwo"),
    )
]
GRAPES = [("testone", "white", False), ("testtwo", "red", False), ("testthree", "red", False)]
GRAPES += [("testlight", "red", False), ("testfizz", "red", False)]
# Testmix is a name for blends of any colour, and in an outside source for a red one.
GRAPES += [("testblend", "white", True), ("testmix", None, True)]
WORDS = [("zing", "acidity", 0.5), ("plank", "oak_level", 1.0), ("no plank", "oak_level", -1.0)]


def style(scope: str, id_: str, colour: str, curve: list[int] | None, axes: list[float], text: str) -> Row:
    years = ("drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years")
    served = {"serve_temp_min_c": 10.0, "serve_temp_max_c": 12.0, "decant_minutes": 15, "glass": "ap_white"}
    row = {"scope": scope, "scope_id": id_, "colour": colour, "unlike_grape": False, "is_sparkling": False}
    row |= served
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
    style("grape", "testlight", "red", [0, 1, 1, 3], [4, 2, 2, 1, 0, 3, 2], "dask") | {"decant_minutes": 0},
    style("grape", "testfizz", "red", [0, 1, 1, 3], [4, 2, 2, 1, 0, 3, 2], "dask")
    | {"decant_minutes": 0, "is_sparkling": True},
]
SHIFTS = [("tl-hill", "white", 2020, 2, "A cold year."), ("tl-hill", "white", 2019, -3, "A hot year.")]
SHIFTS += [("tl-vale", "red", 2021, 0, "A year that moves nothing.")]


def add(path: Path, rows: list[Row]) -> None:
    """Append rows to a staged file, a column left out being null."""
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t AS SELECT * FROM read_parquet({contracts.literal(str(path))})")
    for row in rows:
        con.execute(
            f"INSERT INTO t ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values())
        )
    con.execute(f"COPY t TO {contracts.literal(str(path))} (FORMAT parquet)")


def create(path: Path, columns: dict[str, str], rows: list[Row]) -> None:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t ({', '.join(f'{c} {t}' for c, t in columns.items())})")
    con.execute(f"COPY t TO {contracts.literal(str(path))} (FORMAT parquet)")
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
        grapes = [
            {"grape_id": g, "name": g, "colour": c, "is_blend": b, "colour_in_reviews": None if c else "red"}
            for g, c, b in GRAPES
        ]
        add(staged / "ontology_grapes.parquet", grapes)
        add(staged / "ontology_grape_names.parquet", [{"name_norm": g, "grape_id": g} for g, _, _ in GRAPES])
        add(staged / "ontology_implied_grapes.parquet", IMPLIED)
        # A label may say Testthree for short, and mean Testone.
        add(staged / "ontology_short_names.parquet", [{"grape_id": "testthree", "may_mean": "testone"}])
        shifts = [
            {"appellation_id": i, "colour": c, "vintage": v, "shift_years": s, "note": n}
            for i, c, v, s, n in SHIFTS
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
    outside("new-of-them", "Testblend", "quillo marn", producer="Year House"),
    outside("a-had-one", "Testone", "quillo marn", producer="Had House"),
    outside("awaited", "Testone", "quillo marn", producer="Order House"),
    outside("called-off", "Testtwo", "quillo marn", producer="Called Off House", colour="red"),
    outside("my-blend", "Testblend", "quillo marn", producer="Two-Grape House"),
    outside("riddle", "Testone", "quillo marn", producer="Riddle House", colour="white"),
    outside("my-mix", "Testblend", "quillo marn", producer="Mix House"),
    outside("unsaid", "Testmix", "quillo"),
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
    "Quillo Brut Rosat": "rose",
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
    outside("told by its review", "Testthree", "A crisp, dry rosé."),
    outside("Quillo White Port", "Testthree", "This is a rosé."),
    outside("said by its source", "Testthree", "This is a rosé.", colour="red"),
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
        # A window for no vintage in particular is no window for this one.
        base
        | {"vivino_key": "2:all", "vivino_wine_id": 2, "wine_id": "grape-window"}
        | {"window_start": 2022, "window_end": 2039},
        # A window and no taste profile.
        base
        | {"vivino_key": "3:2021", "vivino_wine_id": 3, "wine_id": "only-a-window", "vintage": 2021}
        | {"window_start": 2023, "window_end": 2027},
        base
        | {"vivino_key": "4:2021", "vivino_wine_id": 4, "wine_id": "a-critic-too", "vintage": 2021}
        | {"window_start": 2023, "window_end": 2027},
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
            f"SELECT DISTINCT {column} FROM read_parquet({contracts.literal(f'{staged / name}.parquet')})"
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


def mere(wine: str, **fields: Any) -> Row:
    return says(wine, producer="Mere House", appellation_label="Mere of Test", colour="red", **fields)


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
        hill("owner-inside", vintage=2021, peak_start=2026, peak_end=2028)
        | {"window_override_reason": "Tasted it"},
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
    "vivino-window": (mere("vivino-window", vintage=2021), (2024, 2024, 2030, 2030, "vivino")),
    "grape-window": (
        vale("grape-window", vintage=2021, grapes=["Testtwo"]),
        (2023, 2024, 2025, 2027, "grape"),
    ),
    # Nobody stated a grape: the place tells how the wine ages only where its rules name grapes.
    "implied": (mere("implied", vintage=2021), (2023, 2024, 2025, 2027, "appellation")),
    "no-grape": (
        vale("no-grape", vintage=2021) | {"appellation_label": "Moor of Test"},
        (None, None, None, None, "none"),
    ),
    "only-a-window": (
        vale("only-a-window", vintage=2021) | {"appellation_label": "Moor of Test"},
        (2023, 2023, 2027, 2027, "vivino"),
    ),
    "a-critic-too": (
        vale("a-critic-too", vintage=2021) | {"appellation_label": "Moor of Test"},
        (2025, 2025, 2032, 2032, "published"),
    ),
    # Nothing stands in for a stated grape that is not known. Another stated one does, and so does the place's own curve.
    "unread-grape": (
        mere("unread-grape", vintage=2021, grapes=["Mystery Grape"]),
        (None, None, None, None, "none"),
    ),
    "half-read": (
        mere("half-read", vintage=2021, grapes=["Mystery Grape", "Testtwo"]),
        (2023, 2024, 2025, 2027, "grape"),
    ),
    "riddle": (
        says("riddle", producer="Riddle House", appellation_label="Hill of Test", grapes=["Mystery Grape"])
        | {"vintage": 2021},
        (2023, 2025, 2029, 2033, "appellation"),
    ),
    "decant-stated": (
        vale("decant-stated", vintage=2021, decant_minutes=20, grapes=["Testtwo"]),
        (2023, 2024, 2025, 2027, "grape"),
    ),
    "grape-last-peak-year": (
        vale("grape-last-peak-year", vintage=2022, grapes=["Testtwo"]),
        (2024, 2025, 2026, 2028, "grape"),
    ),
    "red-owner-end": (
        vale("red-owner-end", vintage=2021, peak_end=2024, grapes=["Testtwo"]),
        (2023, 2024, 2024, 2027, "owner_override"),
    ),
    "light-red": (vale("light-red", vintage=2024, grapes=["Testlight"]), (2024, 2025, 2025, 2027, "grape")),
    "sparkling-red": (
        vale("sparkling-red", vintage=2024, grapes=["Testfizz"], is_sparkling=True),
        (2024, 2025, 2025, 2027, "grape"),
    ),
}
CLAIMS = [
    *(claim for claim, _ in WINDOWS.values()),
    says(
        "chablis",
        producer="Domaine Testier",
        cuvee="Vaillons",
        appellation_label="Chablis Premier Cru",
        region_label="Loire",
    )
    | {"vintage": 2021, "peak_start": 2026, "peak_end": 2046, "oak_regime": "stainless_steel_only"},
    # One wine, four voices: the strongest wins field by field, then the latest.
    says("voices", "extraction", 9, producer="Chateau Tset", vintage=2016, abv=13.0, importer="Read Imports"),
    says("voices", "seed", 1, producer="Château Test", colour="white")
    | {"grapes": ["Testtwo", "Testthree", "Testblend", "Mystery Grape"]},
    says("voices", "owner", 2, vintage=2022, appellation_label="Hill of Test", cuvee="Crag", acidity=3.0),
    says("voices", "owner", 5, is_nv=False, serve_temp_max_c=9.0, oak_regime="unoaked", grapes=[]),
    says("voices", "openfoodfacts", 9, abv=99.0 / 9, barcode="12345678"),
    says("nv-by-owner", "extraction", 9, producer="Fizz", appellation_label="Hill of Test", vintage=2019),
    says("nv-by-owner", "owner", 1, is_nv=True),
    # Read on a sticker, the owner says; and a year found out later.
    says(
        "yearless", "extraction", 9, producer="No Year House", appellation_label="Hill of Test", vintage=2019
    ),
    says("yearless", "owner", 1, no_year_on_label=True),
    says("year-found", producer="Year House", appellation_label="Hill of Test", no_year_on_label=True),
    says("year-found", "owner", 1, vintage=2021),
    says("blend", producer="Two Grape House", appellation_label="Vale of Test", colour="white", vintage=2022)
    | {"grapes": ["Testone", "Testtwo"]},
    says("mix", producer="Mix House", appellation_label="Vale of Test", colour="white", vintage=2022)
    | {"grapes": ["Testmix"]},
    says(
        "nowhere",
        producer="Somebody\u202e",
        appellation_label="Planet of Test",
        region_label="Orbit of Test",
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
    # Never in the cellar: drunk elsewhere and liked, drunk elsewhere without a word, and one of their own, long gone.
    says("abroad", producer="Abroad House", appellation_label="Hill of Test", vintage=2020)
    | {"acidity": 1.0, "body": 1.0, "oak_level": 1.0},
    says("unsaid", "extraction", producer="Unsaid House", appellation_label="Planet of Nobody"),
    says("had", "extraction", producer="Had House", appellation_label="Hill of Test"),
    # Ordered and never here: one is awaited, the order of the other was cancelled.
    says("awaited", producer="Order House", appellation_label="Hill of Test", vintage=2022),
    says("called-off", producer="Called Off House", appellation_label="Vale of Test", vintage=2022)
    | {"colour": "red", "grapes": ["Testtwo"]},
]
FULL = {"storage_unit": "walk_in_cellar", "merchant": "Shop", "purchase_price_usd": 30.0}
SHOTS = ("label", "again", "failed", "haul", "glass", "gone", "gone-again", "undated", "double")
SHOTS += ("cider", "cider-again", "too-big", "no-list", "had", "nameless", "like-failed")
SHA = {n: warehouse._sha256(n.encode()) for n in SHOTS}
EVENTS = [
    *(event(wine, "acquired", -9, wine, photo_sha256=SHA["label"], **FULL) for wine in WINDOWS),
    *(
        event(w, "acquired", -9, w, **FULL)
        for w in ("chablis", "voices", "nv-by-owner", "yearless", "year-found", "blend", "mix", "nowhere")
    ),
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
    event("warm-red", "acquired", -8, "grape-window", provenance_risk="retail_warm_shelf", **FULL),
    event("open-red", "acquired", -8, "grape-window", **FULL),
    event("open-red", "opened", 0),
    event("cleared", "acquired", -8, "peak", provenance_risk="retail_warm_shelf", **FULL),
    event("cleared", "corrected", -7, provenance_risk="none"),
    # Drunk to the last bottle, with everything about it left open. Of "undated" another bottle is still there.
    event("gone", "acquired", -8, "gone", photo_sha256=SHA["gone"]),
    event("gone", "consumed", -7),
    event("gone-unnamed", "acquired", -8, "gone-unnamed"),
    event("gone-unnamed", "gifted", -7),
    event("gone-copy", "acquired", -8, "gone", photo_sha256=SHA["gone-again"]),
    event("gone-copy", "corked", -7),
    event("gone-double", "acquired", -8, "gone", photo_sha256=SHA["double"]),
    event("gone-double", "flawed_other", -7),
    event("undated-drunk", "acquired", -8, "undated", photo_sha256=SHA["undated"], **FULL),
    event("undated-drunk", "consumed", -7),
    event("haul-drunk", "acquired", -8, "gone", photo_sha256=SHA["haul"]),
    event("haul-drunk", "consumed", -7),
    event("tasted", "acquired", -8, "grape-window", **FULL),
    event("tasted", "consumed", -7),
    *(event(wine, "ordered", -8, wine, order_id=bottle("order")) for wine in ("awaited", "called-off")),
    event("called-off", "cancelled", -7),
    event("awaited", "corrected", -7, expected_arrival="2026-05"),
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
    photo("had", "haul_group", "read", reading(1, "Had House"), near_duplicate_of=SHA["label"]),
    photo("cider", "front_label", "read", CIDER),
    photo("cider-again", "front_label", "read", CIDER, near_duplicate_of=SHA["cider"]),
]


def note(name: str, about: str | None, score: float | None, **fields: Any) -> Row:
    row = {
        "note_id": bottle(f"note {name}"),
        "bottle_id": about and bottle(about),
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
    second: Built  # as of LATER, three liked tastings
    copy: Lake  # the lake as the second build left it
    error: warehouse.WarehouseError  # of a third build, over lines that break their contracts
    repaired: Built  # after those lines were superseded, with one more outside wine


def build(lake: Lake, as_of: date) -> Built:
    result = warehouse.build(lake, as_of)
    tables = {}
    with warehouse.connect(lake) as con:
        for name in contracts.names("mart"):
            tables[name] = con.sql(f"FROM {name}").to_arrow_table().to_pylist()
    results = json.loads((lake.root / ".build/target/run_results.json").read_text())["results"]
    return Built(result, tables, {r["unique_id"].split(".")[2] for r in results})


def made_once[Cellar](factory: pytest.TempPathFactory, name: str, make: Callable[[Path], Cellar]) -> Cellar:
    """What `make` gives over an empty folder. With pytest-xdist one process makes it while the others wait, as its
    documentation shows. Each then has a copy of its own, so that a test may write in it."""
    own = factory.mktemp(name)
    if not os.environ.get("PYTEST_XDIST_WORKER"):
        return make(own)
    shared = factory.getbasetemp().parent / name
    done = shared.with_suffix(".pickle")
    with warehouse.locked(shared.with_suffix(".lock"), 900, f"another process has been making {name}"):
        if not done.exists():
            shared.mkdir()  # fails after a process that could not make it: that one says why
            with done.with_suffix(".new").open("wb") as handle:
                pickler = pickle.Pickler(handle)
                # A path in the folder is kept as one in any copy of it.
                pickler.persistent_id = lambda it: (  # type: ignore[method-assign]
                    str(it.relative_to(shared))
                    if isinstance(it, Path) and it.is_relative_to(shared)
                    else None
                )
                pickler.dump(make(shared))
            done.with_suffix(".new").rename(done)
    shutil.copytree(shared, own, dirs_exist_ok=True)
    with done.open("rb") as handle:
        unpickler = pickle.Unpickler(handle)
        unpickler.persistent_load = own.joinpath  # type: ignore[method-assign]
        return unpickler.load()


def write_unchecked(lake: Lake, table: str, row: Row) -> None:
    """Write a line straight to its file. Lake.append may refuse one that breaks a rule, but the build has to stop
    such a line too: files also come from other computers and from older versions of this package."""
    folder = lake.root / lake.folder(table) / "dt=2026-06-02"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{uuid.uuid4().hex}.jsonl").write_text(json.dumps(row, default=str) + "\n")


CRITICS_PAGE = {
    "reading_id": "critic",
    "finding_id": "c" * 64,
    "wine_id": "a-critic-too",
    "outcome": "found",
    "url": "https://review.example/1",
    "publisher": "Probe Review",
    "publisher_kind": "other",
    "read_as": "page",
    "about": "this_wine",
    "page_vintage": 2021,
    "read_on": NOW.date(),
    "quote": "Drink 2025 to 2032",
    "windows": [{"stated_by": "A. Critic", "voice": "critic", "first_year": 2025, "last_year": 2032}],
    "recorded_at": NOW,
}


def exported(lake: Lake) -> dict[str, bytes]:
    return {
        p.name: p.read_bytes() for p in [*(lake.root / "warehouse").rglob("*.*"), lake.root / "manifest.json"]
    }


@pytest.fixture(scope="module")
def patched() -> Iterator[pytest.MonkeyPatch]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ontology, "stage", with_invented(ontology.stage))
        patch.setattr(corpora, "stage", stage_corpus)
        patch.setattr(vivino, "stage", stage_vivino)
        patch.setattr(embeddings, "stage", stage_embeddings)
        yield patch


# Shops of a release of Overture Maps, and what becomes of each: its name, listed_as, state and ZIP code, or None. Then which of
# them somebody states to be open: the first Quill Wines by its other entry.
QUILL = ("9 Mill St.", "Quillhaven", "05999-1234", "US-VT", "US")
SHOPS: dict[str, tuple[Row, tuple[Any, ...] | None]] = {
    "quill": ({"name": "Quill\nWines", "address": QUILL}, ("Quill Wines", "liquor_store", "VT", "05999")),
    "quill-again": (
        {"name": "QUILL WINES", "address": ("9 mill st", *QUILL[1:])}
        | {"confidence": 0.4, "operating_status": "open"},
        None,
    ),
    "quill-second-shop": (
        {"name": "Quill Wines", "address": ("80 Hill St", "Quillhaven", "5999", "VT", "US")},
        ("Quill Wines", "liquor_store", "VT", None),
    ),
    "grocer": (
        {"name": "Plum", "category": "grocery_store", "alternates": ["deli", "beer_wine_spirits_store"]},
        ("Plum", "beer_wine_spirits_store", "VT", "05999"),
    ),
    "by-name": ({"name": "Little Wine Shop", "category": None}, ("Little Wine Shop", "name", "VT", "05999")),
    "bar": (
        {"name": "Plum Wine Market", "category": "wine_bar", "under": "food_and_drink"},
        ("Plum Wine Market", "name", "VT", "05999"),
    ),
    "gifts": (
        {"name": "Quill Wine Cellar", "category": "gift_shop"},
        ("Quill Wine Cellar", "name", "VT", "05999"),
    ),
    "winery": ({"name": "Osprey Wine Cellars", "category": "winery", "under": "food_and_drink"}, None),
    "cellar-of-nobody": ({"name": "Osprey Wine Cellar", "category": None}, None),
    "builder": (
        {"name": "Fine Wine Shop Fitters", "category": "contractor", "under": "services_and_business"},
        None,
    ),
    "machine": (
        {
            "name": "Dram Bitcoin ATM (Quill Wine & Spirits)",
            "category": "atm",
            "under": "services_and_business",
        },
        None,
    ),
    "machine-as-shop": ({"name": "Dram Bitcoin ATM (Open Wines)"}, None),
    "gone": ({"name": "Gone Wines", "operating_status": "permanently_closed", "confidence": 0.0}, None),
    "closed-for-now": ({"name": "Later Wines", "operating_status": "temporarily_closed"}, None),
    "open": (
        {"name": "Open Wines", "operating_status": "open", "confidence": None},
        ("Open Wines", "liquor_store", "VT", "05999"),
    ),
}
STATED_OPEN = {"quill", "open"}
# The first of these is not a page of the shop's.
QUILL_PAGES = {"websites": ["https://www.bytefederal.com/quill", "https://quill.example/wines"]}
LISTED = [
    {"id": shop_id, **place, **(QUILL_PAGES if shop_id == "quill" else {})}
    for shop_id, (place, _) in SHOPS.items()
]


@pytest.fixture(scope="module")
def built_cellar(tmp_path_factory: pytest.TempPathFactory, patched: pytest.MonkeyPatch) -> BuiltCellar:
    cellar = made_once(tmp_path_factory, "warehouse", partial(make_built_cellar, patched))
    # The catalog with the invented shops (store_shops), also for a process that did not make the cellar itself.
    patched.setattr(settings, "CATALOG", cellar.lake.root.parent / "catalog")
    return cellar


def make_built_cellar(patched: pytest.MonkeyPatch, root: Path) -> BuiltCellar:
    lake = Lake(root / "lake")
    lake.root.mkdir()
    (lake.root / "profile.yaml").write_text("diversity: {per_grape: 3}\n")
    # The photos first: the lake refuses a line that names one it does not have.
    lake.append("raw_bottle_photos", PHOTOS)
    lake.append("raw_wine_records", CLAIMS)
    lake.append("raw_bottle_events", EVENTS)
    unsaid = {"wine_id": "unsaid", "own_bottle": False, "venue": "A bar", "menu_price_usd": 9.0}
    had = {"wine_id": "had", "own_bottle": True, "opened_at": None, "photo_sha256": SHA["had"]}
    drunk = [
        note("meh", "drunk", 6.9, note_text="dask"),
        *(note(w["wine_id"], None, None, **w) for w in (unsaid, had)),
    ]
    lake.append("raw_tasting_notes", drunk)
    lake.append("raw_web_facts", [CRITICS_PAGE])
    store_shops(lake, root, patched, *LISTED)
    first = build(lake, AS_OF)

    liked = [
        note("loved", "drunk", 9.0, acidity=5.0, oak_perception=1.0, note_text="marn, quillo"),
        note("liked", "tasted", 7.0),
        note("abroad", None, 8.0, wine_id="abroad", own_bottle=False),
        note("cork", "gone-copy", 10.0),
    ]
    lake.append("raw_tasting_notes", liked)
    second = build(lake, LATER)
    copy = Lake(root / "copy")
    shutil.copytree(lake.root, copy.root)

    before = exported(lake)
    unnamed = event("nameless", "acquired", 3)
    crossed = says("peak", "owner", 1, peak_start=2040, peak_end=2030)
    write_unchecked(lake, "raw_bottle_events", unnamed)
    write_unchecked(lake, "raw_wine_records", crossed)
    with pytest.raises(warehouse.WarehouseError) as failure:
        warehouse.build(lake, LATER)
    assert exported(lake) == before, "a failed build changed the exported tables"

    later = {"recorded_at": unnamed["recorded_at"] + timedelta(days=1)}
    lake.append("raw_bottle_events", [unnamed | later | {"wine_id": "peak"}])
    lake.append("raw_wine_records", [crossed | later | {"peak_start": 2025, "peak_end": 2029}])
    snapshots = lake.root / "raw/external_snapshots"
    snapshots.mkdir()
    for name in ("later", "xwines-older", Path(stored.entry("winemag")["snapshot"]["name"]).stem):
        shutil.copyfile(lake.root / "warehouse/mart_palate.parquet", snapshots / f"{name}.parquet")
    return BuiltCellar(lake, first, second, copy, failure.value, build(lake, LATER))


# --- a second cellar: labels that tell a colour or do not, and lines that contradict each other -----------------------

CONTRADICTORY = "contradictory_event"
NO_COLOUR, NO_CURVE = {"unknown_colour"}, {"no_ageing_curve"}
# Wine: what is said of it, then its colour, how that is known, whether it sparkles, its status in 2026, what is asked.
TOLD: dict[str, tuple[Row, tuple[Any, ...]]] = {
    "provence-label": (
        {"appellation_label": "Côtes de Provence Rosé", "grapes": ["Grenache"], "vintage": 2025},
        ("rose", "label", False, "PEAK", set()),
    ),
    "provence-cuvee": (
        {"appellation_label": "CÔTES DE PROVENCE", "cuvee": "Essai Rosé", "vintage": 2025}
        | {"grapes": ["Grenache", "Cinsault"]},
        ("rose", "label", False, "PEAK", set()),
    ),
    "provence-alone": (
        {"appellation_label": "Côtes de Provence", "cuvee": "ROSE", "vintage": 2025},
        ("rose", "label", False, "PEAK", set()),
    ),
    # Without its accent and among other words it may be a name, and it keeps the grape from being believed.
    "provence-flower": (
        {"appellation_label": "Côtes de Provence", "cuvee": "La Rose d'Essai", "vintage": 2025}
        | {"grapes": ["Grenache"]},
        (None, "unknown", False, None, NO_COLOUR),
    ),
    "provence-untold": (
        {"appellation_label": "Côtes de Provence", "vintage": 2025},
        (None, "unknown", False, None, NO_COLOUR),
    ),
    # Red or rosé: too much of both is made there of these grapes.
    "provence-black-grapes": (
        {"appellation_label": "Côtes de Provence", "vintage": 2025, "grapes": ["Grenache", "Cinsault"]},
        (None, "unknown", False, None, NO_COLOUR),
    ),
    "champagne-rose": (
        {"appellation_label": "Champagne Brut Rosé", "vintage": 2012, "grapes": ["Pinot Noir"]},
        ("rose", "label", True, "PEAK", set()),
    ),
    # Made of black grapes, and no red wine: it is white or rosé.
    "champagne-black-grapes": (
        {"appellation_label": "Champagne", "vintage": 2012, "grapes": ["Pinot Noir"]},
        (None, "unknown", True, None, NO_COLOUR),
    ),
    "champagne-blanc-de-noirs": (
        {"appellation_label": "Champagne", "cuvee": "Blanc de Noirs", "vintage": 2012}
        | {"grapes": ["Pinot Noir"], "is_sparkling": False, "source": "extraction"},
        ("white", "label", True, "PEAK", set()),
    ),
    "burgundy": (
        {"appellation_label": "Bourgogne Blanc", "vintage": 2022},
        ("white", "label", False, "PEAK", set()),
    ),
    "etna": (
        {"appellation_label": "Etna Bianco", "vintage": 2022},
        ("white", "label", False, "PEAK", set()),
    ),
    "sancerre": (
        {"appellation_label": "Sancerre Rouge", "vintage": 2022},
        ("red", "label", False, "PEAK", set()),
    ),
    "rioja-white": (
        {"appellation_label": "Rioja", "cuvee": "Essai Reserva Blanco", "vintage": 2022},
        ("white", "label", False, "PEAK", set()),
    ),
    "rioja": ({"appellation_label": "Rioja", "vintage": 2022}, (None, "unknown", False, None, NO_COLOUR)),
    "rioja-of-grapes": (
        {"appellation_label": "Rioja", "vintage": 2022, "grapes": ["Tempranillo"]},
        ("red", "grape", False, "PEAK", set()),
    ),
    "rioja-rosado": (
        {"appellation_label": "Rioja Rosado", "vintage": 2025, "grapes": ["Tempranillo"]},
        ("rose", "label", False, "PEAK", set()),
    ),
    "rioja-of-both": (
        {"appellation_label": "Rioja", "vintage": 2022, "grapes": ["Macabeo", "Tempranillo"]},
        (None, "unknown", False, None, NO_COLOUR),
    ),
    # A vineyard of a place that makes red only. Its name is no colour.
    "clos-blanc": (
        {"appellation_label": "Pommard", "cuvee": "Clos Blanc", "vintage": 2020},
        ("red", "appellation", False, "EARLY_WINDOW", set()),
    ),
    "chablis-of-black-grapes": (
        {"appellation_label": "Chablis", "vintage": 2022, "grapes": ["Pinot Noir"]},
        (None, "unknown", False, None, NO_COLOUR),
    ),
    "tavel": (
        {"appellation_label": "Tavel", "vintage": 2024, "grapes": ["Grenache"]},
        ("rose", "appellation", False, "PEAK", set()),
    ),
    "stated": (
        {"appellation_label": "Bourgogne Blanc", "colour": "red", "vintage": 2022},
        ("red", "stated", False, "PEAK", set()),
    ),
    "no-curve": (
        {"appellation_label": "Vin de France", "colour": "red", "vintage": 2023},
        ("red", "stated", False, None, {"grape_not_stated"}),
    ),
    # The place has a curve for each colour, so the colour alone would tell.
    "burgundy-of-the-unknown": (
        {"appellation_label": "Bourgogne", "vintage": 2022, "grapes": ["Essaiard"]},
        (None, "unknown", False, None, {"unknown_colour", "unknown_grape"}),
    ),
    # Its style is only that it is mineral.
    "alsace": (
        {"appellation_label": "Alsace Grand Cru", "colour": "white", "vintage": 2022},
        ("white", "stated", False, "PEAK", {"grape_not_stated"}),
    ),
    "half-a-peak": (
        {"appellation_label": "Vin de France", "colour": "red", "vintage": 2023, "peak_start": 2026},
        ("red", "stated", False, None, {"grape_not_stated"}),
    ),
    "vouvray": (
        {"appellation_label": "Vouvray", "vintage": 2016},
        ("white", "appellation", False, "PEAK", set()),
    ),
    "vouvray-brut": (
        {"appellation_label": "Vouvray Brut", "vintage": 2016},
        ("white", "appellation", True, None, NO_CURVE),
    ),
    "vouvray-sparkling": (
        {"appellation_label": "Vouvray", "vintage": 2016, "is_sparkling": True},
        ("white", "appellation", True, None, NO_CURVE),
    ),
    # A non-vintage wine has no window, and nothing is missing.
    "nv": ({"appellation_label": "Bourgogne Blanc", "is_nv": True}, ("white", "label", False, None, set())),
    "peak-only": (
        {"appellation_label": "Rioja", "vintage": 2020, "peak_start": 2025, "peak_end": 2028},
        (None, "unknown", False, "PEAK", NO_COLOUR),
    ),
}
NO_WINDOW = {
    "provence-untold": "its colour is not known.",
    "champagne-black-grapes": "its colour is not known.",
    "undated-uncoloured": "its vintage and its colour are not known.",
    "no-curve": "nobody stated its grape.",
    "vouvray-brut": "no ageing curve covers this sparkling wine.",
    "nv": "it is a non-vintage wine.",
    "placeless": "it has no appellation on record.",
}
# What is said of a wine whose grape the ontology does not know, and what then says how it ages and is served.
MERITAGE: Row = {"appellation_label": "Sonoma County", "vintage": 2016, "classification": "Meritage"}
NO_GRAPE: dict[str, tuple[Row, str]] = {
    "meritage": (MERITAGE | {"colour": "red", "cuvee": "Essai"}, "label"),
    "white-meritage": (MERITAGE | {"colour": "white"}, "label"),
    "meritage-of-the-unknown": (MERITAGE | {"colour": "red", "grapes": ["Essaiard"]}, "label"),
    "bordeaux-style": (
        {"appellation_label": "Napa Valley", "vintage": 2020, "cuvee": "Essai Bordeaux-Style Red Blend"}
        | {"colour": "red"},
        "label",
    ),
    # A blend, but of what?
    "just-a-blend": (
        {"appellation_label": "Napa Valley", "vintage": 2020, "cuvee": "Essai Blend", "colour": "red"},
        "none",
    ),
    # At the end of a name it says what the wine is.
    "old-claret": (
        {
            "appellation_label": "Napa Valley",
            "vintage": 2020,
            "cuvee": "Essai Claret Reserve",
            "colour": "red",
        },
        "label",
    ),
    "white-bordeaux-blend": (MERITAGE | {"colour": "white", "cuvee": "Bordeaux Blend"}, "label"),
    # Inside one it is only a name, and beside a grape it does not count.
    "claret-vineyard": (
        {"appellation_label": "Napa Valley", "vintage": 2020, "cuvee": "Claret Vineyard", "colour": "red"},
        "none",
    ),
    "merlot-claret": (
        {"appellation_label": "Napa Valley", "vintage": 2020, "cuvee": "Merlot Claret", "colour": "red"},
        "none",
    ),
    # Of any grape and any place, also one that is not known to make such wine.
    "pink": ({"appellation_label": "Mendocino", "vintage": 2024, "colour": "rose"}, "colour"),
    "pink-of-barolo": ({"appellation_label": "Barolo", "vintage": 2024, "colour": "rose"}, "colour"),
    "pink-of-the-unknown": (
        {"appellation_label": "Mendocino", "vintage": 2024, "colour": "rose", "grapes": ["Essaiard"]},
        "colour",
    ),
    "from-an-amphora": ({"appellation_label": "Barolo", "vintage": 2021, "colour": "orange"}, "colour"),
    "amphora-of-the-unknown": (
        {"appellation_label": "Napa Valley", "vintage": 2021, "colour": "orange", "grapes": ["Essaiard"]},
        "colour",
    ),
    "chablis-called-meritage": (  # the place has a curve of its own
        {"appellation_label": "Chablis", "vintage": 2022, "cuvee": "White Meritage"},
        "appellation",
    ),
}
MIXED: Row = {"appellation_label": "Vin de France", "vintage": 2020, "colour": "red"}
# The grapes and shares that were stated of a red wine, those on record, and whose years they are said to be.
SHARES: dict[str, tuple[Row, Row, str | None]] = {
    "of-three": (
        {"grapes": ["Petite Sirah", "Charbono", "Merlot"], "grape_shares": [23, 38, 20]},
        {"grapes": ["bonarda", "petite_sirah", "merlot"], "grape_shares": [38, 23, 20]},
        "The years are those of Charbono, 38 % of the wine.",
    ),
    "half-and-half": (
        {"grapes": ["Merlot", "Charbono"], "grape_shares": [50, 50]},
        {"grapes": ["merlot", "bonarda"], "grape_shares": [50, 50]},
        "The years are those of Merlot, 50 % of the wine. There is as much of Charbono.",
    ),
    "three-alike": (
        {"grapes": ["Merlot", "Charbono", "Syrah"], "grape_shares": [30, 30, 30]},
        {"grapes": ["merlot", "bonarda", "syrah"], "grape_shares": [30, 30, 30]},
        "The years are those of Merlot, 30 % of the wine. There is as much of Charbono and of Syrah.",
    ),
    "said-twice": (
        {"grapes": ["Merlot", "Syrah", "Shiraz"], "grape_shares": [40, 30, 25.5]},
        {"grapes": ["syrah", "merlot"], "grape_shares": [55.5, 40]},
        "The years are those of Syrah, 55.5 % of the wine.",
    ),
    # Which one is the largest is not said, so the order stands. Of the Syrah there may be more than 30.
    "share-of-one-name": (
        {"grapes": ["Syrah", "Merlot", "Shiraz"], "grape_shares": [30, 40, None]},
        {"grapes": ["syrah", "merlot"], "grape_shares": [None, 40]},
        None,
    ),
    "one-share": (
        {"grapes": ["Merlot", "Charbono"], "grape_shares": [None, 38]},
        {"grapes": ["merlot", "bonarda"], "grape_shares": [None, 38]},
        None,
    ),
    "more-than-half": (
        {"grapes": ["Merlot", "Charbono"], "grape_shares": [None, 60]},
        {"grapes": ["bonarda", "merlot"], "grape_shares": [60, None]},
        "The years are those of Charbono, 60 % of the wine.",
    ),
    # Of the Syrah there are 25 at most.
    "more-than-is-left": (
        {"grapes": ["Merlot", "Charbono", "Syrah"], "grape_shares": [35, 40, None]},
        {"grapes": ["bonarda", "merlot", "syrah"], "grape_shares": [40, 35, None]},
        "The years are those of Charbono, 40 % of the wine.",
    ),
    # What a stronger or a weaker line says as well (SAID_TOO). The same grapes once more take no share away, and a label adds
    # the shares to what the owner said; but whoever names fewer grapes, or others, doesn't get the longer list back.
    "said-anew": (
        {"grapes": ["Charbono", "Merlot"], "grape_shares": [38, 20]},
        {"grapes": ["bonarda", "merlot"], "grape_shares": [38, 20]},
        "The years are those of Charbono, 38 % of the wine.",
    ),
    "label-adds": (
        {"grapes": ["Merlot"]},
        {"grapes": ["syrah", "merlot"], "grape_shares": [60, 40]},
        "The years are those of Shiraz, 60 % of the wine.",
    ),
    # The label's order counts for nothing where the owner has named the grapes and no share decides.
    "label-turns-round": (
        {"grapes": ["Charbono", "Merlot"]},
        {"grapes": ["bonarda", "merlot"], "grape_shares": [50, 50]},
        "The years are those of Charbono, 50 % of the wine. There is as much of Merlot.",
    ),
    "label-adds-one-share": (
        {"grapes": ["Charbono", "Merlot"]},
        {"grapes": ["bonarda", "merlot", "syrah"], "grape_shares": [38, None, None]},
        "The years are those of Bonarda, 38 % of the wine.",
    ),
    "shortened": (
        {"grapes": ["Syrah", "Merlot"], "grape_shares": [60, 40]},
        {"grapes": ["merlot"], "grape_shares": None},
        None,
    ),
    "said-otherwise": (
        {"grapes": ["Merlot", "Syrah"]},
        {"grapes": ["merlot", "syrah"], "grape_shares": None},
        None,
    ),
    "unknown-first": (
        {"grapes": ["Essaiard", "Charbono"]},
        {"grapes": ["bonarda"], "grape_shares": None},
        'The years are those of Charbono, because its main grape, "Essaiard", is not known.',
    ),
    "unknown-and-smaller": (
        {"grapes": ["Essaiard", "Merlot", "Charbono"], "grape_shares": [None, 45, 30]},
        {"grapes": ["merlot", "bonarda"], "grape_shares": [45, 30]},
        "The years are those of Merlot, 45 % of the wine.",
    ),
    "without-years": (
        {"grapes": ["Braquet", "Merlot"]},
        {"grapes": ["braquet", "merlot"], "grape_shares": None},
        "The years are those of Merlot, because none are on file for a red wine of its main grape, Braquet.",
    ),
    "unknown-largest": (
        {"grapes": ["Charbono", "Essaiard"], "grape_shares": [30, 65]},
        {"grapes": ["bonarda"], "grape_shares": [30]},
        'The years are those of Charbono, 30 % of the wine, because its main grape, "Essaiard", is not known.',
    ),
    "unknown-last": (
        {"grapes": ["Essaiard", "Charbono"], "grape_shares": [20, 80]},
        {"grapes": ["bonarda"], "grape_shares": [80]},
        "The years are those of Charbono, 80 % of the wine.",
    ),
}
# One peak year is the owner's; the others come from the curve.
HALF_THEIRS: Row = {"grapes": ["Charbono", "Merlot"], "grape_shares": [38, 32], "peak_start": 2022}
SAID_TOO: dict[str, tuple[str, Row]] = {
    "half-and-half": ("extraction", {"grapes": ["Zinfandel"], "grape_shares": [99.0]}),
    "said-anew": ("owner", {"grapes": ["Merlot", "Bonarda"]}),
    "label-adds": ("extraction", {"grapes": ["Shiraz", "Merlot"], "grape_shares": [60, 40]}),
    "label-turns-round": ("extraction", {"grapes": ["Merlot", "Charbono"], "grape_shares": [50, 50]}),
    "label-adds-one-share": (
        "extraction",
        {"grapes": ["Syrah", "Merlot", "Bonarda"], "grape_shares": [None, None, 38]},
    ),
    "shortened": ("owner", {"grapes": ["Merlot"]}),
    "said-otherwise": ("extraction", {"grapes": ["Merlot", "Malbec"], "grape_shares": [90, 10]}),
}
PEAKS: dict[str, tuple[Row, Row, tuple[int, int, int, int]]] = {
    # Two sound lines that cross: the later and stronger one stands, and the curve gives the other year.
    "crossed": (
        {"vintage": 2016, "peak_start": 2030, "peak_end": 2035},
        {"peak_end": 2028},
        (2022, 2026, 2028, 2051),
    ),
    "before-the-vintage": (
        {"vintage": 2010, "peak_start": 2018, "peak_end": 2030},
        {"vintage": 2020},
        (2026, 2030, 2030, 2055),
    ),
}
# Bottle: what is recorded after it was acquired, in days and in the order it was written, and the status it has.
HISTORIES: dict[str, tuple[list[tuple[str, float]], str]] = {
    "drunk-twice": ([("consumed", 3), ("consumed", 4)], "consumed"),
    "drunk-though-corked": ([("corked", 3), ("consumed", 4)], "corked"),
    "drunk-though-faulty": ([("flawed_other", 3), ("consumed", 4)], "flawed_other"),
    "faulty-though-oxidised": ([("flawed_premox", 3), ("flawed_other", 4)], "flawed_premox"),
    "given-then-drunk": ([("gifted", 3), ("opened", 4), ("consumed", 5)], "gifted"),
    "opened-too-early": ([("opened", -1)], "opened"),
    "acquired-twice": ([("moved", 1), ("acquired", 2)], "in_cellar"),
}
# Bottles entered by mistake, one of them of a wine that has no other. The last was brought back.
MISTAKES = {"mistaken": "only-a-mistake", "mistaken-twin": "burgundy", "brought-back": "burgundy"}
# Another one, of which more was written after it was taken back: by a computer that did not know of that yet.
IN_DOUBT = "mistaken-and-opened"
# What is said of a wine, and the name it is shown by. Its maker is Mas Essai unless said otherwise.
SHOWN_AS: dict[str, tuple[Row, str]] = {
    # One maker, and only the grape, the year or the vineyard is another.
    "lagrein": (
        {"appellation_label": "Alto Adige", "vintage": 2015, "grapes": ["Lagrein"]},
        "2015 Mas Essai Alto Adige Lagrein",
    ),
    "merlot": (
        {"appellation_label": "Alto Adige", "vintage": 2015, "grapes": ["MERLOT"]},
        "2015 Mas Essai Alto Adige MERLOT",
    ),
    "merlot-later": (
        {"appellation_label": "Alto Adige", "vintage": 2016, "grapes": ["Merlot"]},
        "2016 Mas Essai Alto Adige Merlot",
    ),
    "merlot-old": (
        {"appellation_label": "Alto Adige", "vintage": 1979, "grapes": ["Merlot"]},
        "1979 Mas Essai Alto Adige Merlot",
    ),
    "merlot-plot": (
        {"appellation_label": "Alto Adige", "vintage": 2015, "grapes": ["Merlot"], "cuvee": "Prova"},
        "2015 Mas Essai Alto Adige Prova Merlot",
    ),
    "lagrein-plot": (
        {"appellation_label": "Alto Adige", "vintage": 2015, "grapes": ["Lagrein"], "cuvee": "Prova"},
        "2015 Mas Essai Alto Adige Prova Lagrein",
    ),
    "blend-of-the-plot": (
        {
            "appellation_label": "Alto Adige",
            "vintage": 2015,
            "grapes": ["Merlot", "Lagrein"],
            "cuvee": "Prova",
        },
        "2015 Mas Essai Alto Adige Prova",
    ),
    "merlot-riserva": (
        {
            "appellation_label": "Alto Adige",
            "vintage": 2015,
            "grapes": ["Merlot"],
            "classification": "Riserva",
        },
        "2015 Mas Essai Alto Adige Riserva Merlot",
    ),
    "merlot-nv": (
        {"appellation_label": "Alto Adige", "is_nv": True, "grapes": ["Merlot"]},
        "NV Mas Essai Alto Adige Merlot",
    ),
    "merlot-undated": (
        {"appellation_label": "Alto Adige", "grapes": ["Merlot"]},
        "Mas Essai Alto Adige Merlot",
    ),
    "merlot-nowhere": ({"vintage": 2015, "grapes": ["Merlot"]}, "2015 Mas Essai Merlot"),
    "cut-off": (  # it can only be that grape, so these are one
        {"appellation_label": "Alto Adige", "vintage": 2017, "grapes": ["Sauvignon Bl", "Sauvignon Blanc"]},
        "2017 Mas Essai Alto Adige Sauvignon Bl",
    ),
    "middle-dot": (
        {"appellation_label": "Alto Adige", "vintage": 2018, "grapes": ["Xarel·lo"]},
        "2018 Mas Essai Alto Adige Xarel·lo",
    ),
    # The place says it already, in whole or in part, or the maker does.
    "barbera": (
        {"appellation_label": "Barbera d'Asti", "vintage": 2020, "grapes": ["Barbera"]},
        "2020 Mas Essai Barbera d'Asti",
    ),
    "pelaverga": (
        {"appellation_label": "Verduno Pelaverga", "vintage": 2022, "grapes": ["Pelaverga Piccolo"]},
        "2022 Mas Essai Verduno Pelaverga",
    ),
    "bordeaux-blanc": (
        {"appellation_label": "Bordeaux Blanc", "vintage": 2022, "grapes": ["Sauvignon Blanc"]},
        "2022 Mas Essai Bordeaux Blanc Sauvignon Blanc",
    ),
    # A colour or a small word that many grapes share does not say which grape it is, whoever's name it stands in.
    "loire-chenin": (
        {"appellation_label": "Val de Loire Blanc", "vintage": 2022, "grapes": ["Chenin Blanc"]},
        "2022 Mas Essai Val de Loire Blanc Chenin Blanc",
    ),
    "loire-sauvignon": (
        {"appellation_label": "Val de Loire Blanc", "vintage": 2022, "grapes": ["Sauvignon Blanc"]},
        "2022 Mas Essai Val de Loire Blanc Sauvignon Blanc",
    ),
    "st-somebody": (
        {"producer": "Weingut St. Erfunden", "appellation_label": "Burgenland", "vintage": 2021}
        | {"grapes": ["St. Laurent"]},
        "2021 Weingut St. Erfunden Burgenland St. Laurent",
    ),
    "petit-jardin": (
        {"appellation_label": "Bordeaux", "vintage": 2019, "cuvee": "Le Petit Jardin"}
        | {"grapes": ["Petit Verdot"]},
        "2019 Mas Essai Bordeaux Le Petit Jardin Petit Verdot",
    ),
    "said-as-cuvee": (
        {"appellation_label": "Alto Adige", "vintage": 2019, "cuvee": "Pinot Noir", "grapes": ["Pinot Noir"]},
        "2019 Mas Essai Alto Adige Pinot Noir",
    ),
    "petit-rouge": (  # made of such words only: the whole name tells it
        {"appellation_label": "Valle d'Aosta", "vintage": 2019, "cuvee": "Petit Rouge"}
        | {"grapes": ["Petit Rouge"]},
        "2019 Mas Essai Valle d'Aosta Petit Rouge",
    ),
    "classified-barbera": (
        {"appellation_label": "Piemonte", "vintage": 2020, "grapes": ["Barbera"]}
        | {"classification": "Barbera Superiore"},
        "2020 Mas Essai Piemonte Barbera Superiore",
    ),
    "house-of-merlot": (
        {
            "producer": "Merlot House",
            "appellation_label": "Alto Adige",
            "vintage": 2015,
            "grapes": ["Merlot"],
        },
        "2015 Merlot House Alto Adige",
    ),
    "vecchia-barbera": (
        {"appellation_label": "Piemonte", "vintage": 2020, "grapes": ["Barbera"], "cuvee": "Vecchia Barbera"},
        "2020 Mas Essai Piemonte Vecchia Barbera",
    ),
    "old-manseng": (  # by its last word alone
        {
            "appellation_label": "Jurançon",
            "vintage": 2020,
            "grapes": ["Gros Manseng"],
            "cuvee": "Vieux Manseng",
        },
        "2020 Mas Essai Jurançon Vieux Manseng",
    ),
    # A small word inside the grape's name is no repetition.
    "nero-d-avola": (
        {"producer": "Cantina d'Essai", "appellation_label": "Sicilia", "vintage": 2021}
        | {"grapes": ["Nero d'Avola"]},
        "2021 Cantina d'Essai Sicilia Nero d'Avola",
    ),
    # Several grapes are a blend, and nobody stated the one that a place implies.
    "blend-of-two": (
        {"appellation_label": "Alto Adige", "vintage": 2014, "grapes": ["Lagrein", "Merlot"]},
        "2014 Mas Essai Alto Adige",
    ),
    "blend-in-one-text": (
        {"appellation_label": "Barossa Valley", "vintage": 2014, "grapes": ["Shiraz, Grenache, Mourvèdre"]},
        "2014 Mas Essai Barossa Valley",
    ),
    # Two names of one grape are one grape, as in the column `grapes`.
    "one-by-two-names": (
        {"appellation_label": "Barossa Valley", "vintage": 2017, "grapes": ["Shiraz", "Syrah"]},
        "2017 Mas Essai Barossa Valley Shiraz",
    ),
    "implied": ({"appellation_label": "Barolo", "vintage": 2015}, "2015 Mas Essai Barolo"),
    "other-alphabet": (
        {"producer": "Δοκιμή", "vintage": 2015, "grapes": [" Ξινό\u202eμαυρο "]},
        "2015 Δοκιμή Ξινό μαυρο",
    ),
    "said-in-greek": (
        {"appellation_label": "Naoussa", "vintage": 2018, "cuvee": "Ξινόμαυρο", "grapes": ["ΞΙΝΌΜΑΥΡΟ"]},
        "2018 Mas Essai Naoussa Ξινόμαυρο",
    ),
    # Nothing but the grape: the id keeps two such wines apart.
    "only-merlot": ({"producer": None, "grapes": ["Merlot"]}, "only-merlot Merlot"),
}
# Line by line what is said of the storage units. Two of them get one name, as when it is given on two computers.
UNIT_LINES: list[Row] = [
    {"storage_unit": "walk_in_cellar", "storage_name": "Kéller", "storage_temp_c": 13.0},
    {
        "storage_unit": "basement_fridge_2",
        "storage_name": "Cubby",
    },  # named first, but not with the name that counts
    {"storage_unit": "basement_fridge_1", "storage_name": "Old Bess"},
    {"storage_unit": "walk_in_cellar", "storage_name": "The Vault"},
    {"storage_unit": "basement_fridge_2", "storage_name": "old-béss", "storage_temp_c": 0.0},
    {"storage_unit": "kitchen_fridge", "storage_temp_c": 4.0},
    {"storage_unit": "kitchen_fridge", "storage_temp_c": 5.0},
    # Another alphabet, and a name that is free again.
    {"storage_unit": "upstairs_pantry_fridge", "storage_name": "Κελάρι"},
    {"storage_unit": "kitchen_fridge", "storage_name": "KELLER"},
    # Two lines of one time: the one with the later id counts, wherever it stands.
    {"storage_unit": "upstairs_pantry_fridge", "storage_temp_c": 16.0, "record_id": "f", "recorded_at": NOW},
    {"storage_unit": "upstairs_pantry_fridge", "storage_temp_c": 15.0, "record_id": "e", "recorded_at": NOW},
]
ITS_OWN: Row = {"storage_temp_c": 9.0, "rack_slot": "B2"}
LATE_AT_NIGHT = datetime(2026, 6, 16, 1, 30)  # in UTC; in New York it is still the 15th


def odd_events() -> list[Row]:
    wines = [*TOLD, *PEAKS, *NO_WINDOW, *SHOWN_AS, *NO_GRAPE, *SHARES, "greek", "short", "meritage-of-merlot"]
    wines += ["yearless-uncoloured", "half-theirs", "half-with-a-reason"]
    found = [event(wine, "acquired", -9, wine, **FULL) for wine in dict.fromkeys(wines)]
    for name, (history, _) in HISTORIES.items():
        bought = {"purchase_date": NOW.date()} if name == "opened-too-early" else {}
        found.append(event(name, "acquired", 0, "burgundy", **bought))
        found += [event(name, kind, days, "etna" if kind == "acquired" else None) for kind, days in history]
    # Entered late: what happened first was written last.
    found += [
        event("late-entry", "acquired", -9, "burgundy"),
        event("late-entry", "moved", -3, storage_unit="basement_fridge_2"),
        event("late-entry", "moved", -5, storage_unit="basement_fridge_1", recorded_at=NOW),
    ]
    found += [
        event(
            "own-temperature", "acquired", -9, "burgundy", storage_unit="walk_in_cellar", storage_temp_c=9.0
        ),
        event("in-the-kitchen", "acquired", -9, "burgundy", storage_unit="kitchen_fridge"),
        event("in-the-pantry", "acquired", -9, "burgundy", storage_unit="upstairs_pantry_fridge"),
        event("on-the-old-shelf", "acquired", -9, "burgundy", storage_unit="basement_fridge_1"),
        event("unplaced", "acquired", -9, "burgundy"),
        # There and back again: what was said of it there is over.
        event("back-again", "acquired", -9, "burgundy", **ITS_OWN, storage_unit="walk_in_cellar"),
        event("back-again", "moved", -8, storage_unit="kitchen_fridge"),
        event("back-again", "moved", -7, storage_unit="walk_in_cellar"),
        # Said while it stood nowhere, so not of its first unit.
        event("placed-later", "acquired", -9, "burgundy", **ITS_OWN),
        event("placed-later", "moved", -8, storage_unit="kitchen_fridge"),
    ]
    found.append(event("late-night", "acquired", -9, "burgundy"))
    found.append(event("late-night", "opened", occurred_at=LATE_AT_NIGHT, recorded_at=LATE_AT_NIGHT))
    unknown = {"occurred_at": None}
    found += [
        event(name, "acquired", 0, "burgundy") for name in ("open-some-day", "gone-some-day", "drunk-before")
    ]
    found += [
        event("open-some-day", "opened", 1, **unknown),
        event("gone-some-day", "consumed", 1, **unknown),
        event("gone-some-day", "opened", 2),
        event("drunk-before", "consumed", -5),  # before it was entered, which is not when it was bought
    ]
    for name, wine in MISTAKES.items():
        found += [
            event(name, "acquired", 0, wine, photo_sha256=SHA["failed"] if name == "mistaken" else None),
            event(name, "opened", 1),
            event(name, "entered_by_mistake", 2),
        ]
    found += [
        event(IN_DOUBT, "acquired", 0, "etna"),
        event(IN_DOUBT, "entered_by_mistake", 2),
        event(IN_DOUBT, "moved", 3, storage_unit="kitchen_fridge"),
        event(IN_DOUBT, "opened", 1, recorded_at=NOW + timedelta(days=4)),
    ]
    return [*found, event("never-acquired", "opened", 1), event("never-acquired", "consumed", 2)]


def odd_claims() -> list[Row]:
    told = {wine: said for wine, (said, _) in [*TOLD.items(), *SHOWN_AS.items(), *NO_GRAPE.items()]}
    told["meritage-of-merlot"] = MERITAGE | {"colour": "red", "grapes": ["Merlot"]}
    found = [says(wine, **({"producer": "Mas Essai"} | said)) for wine, said in told.items()]
    for wine, (made_of, _, _) in SHARES.items():
        found.append(says(wine, producer="Mas Essai", **MIXED | made_of))
    in_napa = MIXED | {"appellation_label": "Napa Valley"}  # where the vintage chart has a note too
    found.append(says("half-theirs", producer="Mas Essai", **in_napa | HALF_THEIRS))
    found.append(says("half-with-a-reason", **MIXED | HALF_THEIRS | {"window_override_reason": "Tasted it"}))
    found += [says(wine, source, 5, **said) for wine, (source, said) in SAID_TOO.items()]
    for wine, (said, corrected, _) in PEAKS.items():
        found.append(says(wine, producer="Mas Essai", appellation_label="Barolo", **said))
        found.append(says(wine, "owner", 5, **corrected))
    rioja = {"producer": "Mas Essai", "appellation_label": "Rioja"}
    found += [
        says("undated-uncoloured", **rioja),
        says("yearless-uncoloured", **rioja, no_year_on_label=True),
    ]
    for wine in ("only-a-mistake", "tasting-taken-back"):
        found.append(says(wine, producer="Mas Erreur", appellation_label="Planet of Nobody"))
    found.append(says("placeless", producer="Mas Essai", colour="red", vintage=2020))
    found.append(
        says("greek", producer="Mas Essai", appellation_label="Naoussa", cuvee="Δοκιμή", vintage=2018)
    )
    found.append(says("short", producer="Mas Essai", appellation_label="Chablis", cuvee="Is", vintage=2022))
    return found


def odd_units() -> list[Row]:
    return [
        {"record_id": bottle(f"unit {n}"), "recorded_at": NOW + timedelta(minutes=n)} | line
        for n, line in enumerate(UNIT_LINES)
    ]


def odd_photos() -> list[Row]:
    """Readings with numbers no column can hold, and one whose labels are no list."""
    huge = reading(10**20, "Mas Essai")
    huge["labels"][0]["vintage"] = 10**20
    return [
        photo("label", "front_label", "read", reading(0, "Mas Essai")),
        photo("too-big", "haul_group", "read", huge, near_duplicate_of=SHA["label"]),
        photo("no-list", "front_label", "read", {"labels": "none", "pour_hue": None}),
        photo("nameless", "front_label", "read", reading(0, "")),
        photo("failed", "front_label", "failed"),
        photo("like-failed", "front_label", "read", reading(0, "Mas Essai"), near_duplicate_of=SHA["failed"]),
    ]


@dataclass
class OddCellar:
    lake: Lake
    built: Built
    views: list[str]  # the SQL of the views in the database that is kept for the next build


@pytest.fixture(scope="module")
def odd_cellar(tmp_path_factory: pytest.TempPathFactory, patched: pytest.MonkeyPatch) -> OddCellar:
    return made_once(tmp_path_factory, "odd", make_odd_cellar)


def make_odd_cellar(root: Path) -> OddCellar:
    """Built twice, and moved in between to a folder with an apostrophe in its name."""
    first = Lake(root / "lake")
    first.root.mkdir()
    for row in odd_photos():
        write_unchecked(first, "raw_bottle_photos", row)
    first.append("raw_wine_records", odd_claims())
    first.append(units.UNITS, reversed(odd_units()))
    they_had_it = {"photo_sha256": SHA["nameless"], "photo_label": 1, "purpose": "past", "recorded_at": NOW}
    first.append("raw_label_purposes", [they_had_it])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(warehouse, "_time_zone", lambda: "America/New_York")
        warehouse.build(first, AS_OF)
        first.append("raw_bottle_events", odd_events())
        first.append("raw_web_facts", [CRITICS_PAGE | {"finding_id": "d" * 64, "wine_id": "only-a-mistake"}])
        back = event("brought-back", "entered_by_mistake", 2) | {"event_type": "corrected"}
        first.append("raw_bottle_events", [back | {"recorded_at": NOW + timedelta(days=3)}])
        about = {"note_text": "marn"}
        first.append(
            "raw_tasting_notes",
            [
                note(n, b, 8, **about)
                for n, b in (("lost", "nowhere"), ("kept", "drunk-twice"), ("no", "mistaken"))
            ]
            + [
                note("late", IN_DOUBT, 8, recorded_at=NOW + timedelta(days=5)),
                note("of no record", None, 8, wine_id="nobody-named-it", own_bottle=True),
            ],
        )
        late = NOW + timedelta(days=5)
        for days, taken_back in enumerate((None, True)):
            at = {"recorded_at": NOW + timedelta(days=days), "taken_back": taken_back}
            of_a_wine = note("undone", None, 9, wine_id="tasting-taken-back", own_bottle=False, **at)
            of_a_bottle = note("undone too", "unplaced", 9, **at)
            nowhere = note("undone nowhere", "nowhere either", 9, **at)
            of_a_mistake = note(
                "undone late", "mistaken-twin", 9, **at | {"recorded_at": late + timedelta(days=days)}
            )
            first.append("raw_tasting_notes", [of_a_wine, of_a_bottle, nowhere, of_a_mistake])
        lake = Lake(first.root.rename(root / "l'autre lake"))
        built = build(lake, AS_OF)
    with duckdb.connect(str(lake.root / ".build/registry.duckdb"), read_only=True) as con:
        views = con.execute("SELECT sql FROM duckdb_views() WHERE NOT internal").fetchall()
    return OddCellar(lake, built, [sql for (sql,) in views])


@dbt
def test_a_number_in_a_reading_that_is_too_big_is_empty_and_stops_nothing(odd_cellar: OddCellar):
    unread = odd_cellar.built.one("mart_review_queue", item_id=f"unread_photo:{SHA['too-big']}")
    assert unread["detail"] == "Some of the bottles in this group photo had no label that could be read."
    alike = odd_cellar.built.one("mart_review_queue", item_id=f"near_duplicate_photo:{SHA['too-big']}")
    assert alike["detail"].startswith("The photo of Mas Essai looks like an earlier one")
    assert not odd_cellar.built.all("mart_review_queue", photo_sha256=SHA["no-list"])


@dbt
@pytest.mark.parametrize("wine", TOLD)
def test_the_label_and_the_place_tell_a_colour_before_the_grape_and_a_missing_one_is_asked_for(
    odd_cellar: OddCellar, wine: str
):
    colour, basis, sparkling, status, asked = TOLD[wine][1]
    row = odd_cellar.built.one("dim_wines", wine_id=wine)
    assert (row["colour"], row["colour_basis"], row["is_sparkling"]) == (colour, basis, sparkling)
    here = odd_cellar.built.one("mart_cellar_current", wine_id=wine, bottle_id=bottle(wine))
    assert (here["drink_status"], here["needs_review"]) == (status, bool(asked))
    items = odd_cellar.built.all("mart_review_queue", wine_id=wine, severity="blocks_enrichment")
    assert {item["kind"] for item in items} == asked


@dbt
@pytest.mark.parametrize("wine", NO_WINDOW)
def test_the_reason_for_having_no_window_is_the_true_one(odd_cellar: OddCellar, wine: str):
    row = odd_cellar.built.one("mart_drink_now", bottle_id=bottle(wine))
    assert row["reason"] == f"No drinking window: {NO_WINDOW[wine]}"
    assert (row["drink_by"], row["drink_by_is_estimate"], row["window_source"]) == (None, None, "none")


@dbt
@pytest.mark.parametrize("wine", NO_GRAPE)
def test_without_a_known_grape_the_label_or_the_place_or_nothing_says_how_it_ages(
    odd_cellar: OddCellar, wine: str
):
    row, told_by = odd_cellar.built.one("dim_wines", wine_id=wine), NO_GRAPE[wine][1]
    assert (row["grapes"], row["window_source"]) == ([], told_by)
    assert row["structure_basis"] == (told_by if told_by != "none" else "unknown")
    assert row["serve_temp_basis"] == (told_by if told_by != "none" else "colour")
    asked = {i["kind"] for i in odd_cellar.built.all("mart_review_queue", wine_id=wine)}
    assert ("grape_not_stated" in asked) == (told_by == "none")


@dbt
def test_a_meritage_ages_and_is_served_as_the_blend_it_is_not_as_the_usual_grape_of_its_place(
    odd_cellar: OddCellar,
):
    columns = ("drink_from", "drink_by", "glass", "serve_temp_min_c", "decant_minutes")

    def told(wine: str) -> list[Any]:
        row = odd_cellar.built.one("dim_wines", wine_id=wine)
        return [row[c] for c in columns]

    blend = ontology.style(None, ["bordeaux_red_blend"], "red")
    assert blend and told("meritage") == [
        2016 + blend["drink_from_years"],
        2016 + blend["drink_by_years"],
        *(blend[c] for c in columns[2:]),
    ]
    assert told("white-meritage") != told("meritage") == told("meritage-of-the-unknown")
    assert told("white-bordeaux-blend") == told("white-meritage")
    # A stated grape says more than the name of the blend.
    merlot = odd_cellar.built.one("dim_wines", wine_id="meritage-of-merlot")
    assert (merlot["grapes"], merlot["window_source"]) == (["merlot"], "grape")


@dbt
@pytest.mark.parametrize("wine", SHARES)
def test_the_largest_grape_gives_the_years_and_is_named_when_it_is_not_the_main_part(
    odd_cellar: OddCellar, wine: str
):
    _, on_record, note = SHARES[wine]
    row = odd_cellar.built.one("dim_wines", wine_id=wine)
    assert {k: row[k] for k in ("grapes", "grape_shares")} == on_record
    style = ontology.style(None, on_record["grapes"], "red")
    assert style and (row["window_source"], row["peak_start"]) == ("grape", 2020 + style["peak_start_years"])
    assert row["window_note"] == note
    reason = odd_cellar.built.one("mart_drink_now", wine_id=wine)["reason"]
    assert reason.endswith(f" {note}") if note else "The years are" not in reason
    # The queue says it where it asks for the grape that isn't known.
    asked = [
        i["detail"] for i in odd_cellar.built.all("mart_review_queue", wine_id=wine, kind="unknown_grape")
    ]
    assert all(f" {note} " in detail for detail in asked)
    assert len(asked) == ("Essaiard" in SHARES[wine][0]["grapes"])


@dbt
def test_the_years_beside_a_peak_year_of_the_owners_are_told_too(odd_cellar: OddCellar):
    others = "The other years are those of Charbono, 38 % of the wine."
    half = odd_cellar.built.one("dim_wines", wine_id="half-theirs")
    assert (half["window_source"], half["peak_start"]) == ("owner_override", 2022)
    assert half["window_note"].startswith("Fires from") and half["window_note"].endswith(f". {others}")
    assert odd_cellar.built.one("mart_drink_now", wine_id="half-theirs")["reason"].endswith(f" {others}")
    reasoned = odd_cellar.built.one("dim_wines", wine_id="half-with-a-reason")
    assert reasoned["window_note"] == f"Tasted it. {others}"
    assert reasoned["window_override_reason"] == "Tasted it"


@dbt
def test_the_queue_says_which_word_is_missing(odd_cellar: OddCellar):
    def detail(item: str) -> str:
        return odd_cellar.built.one("mart_review_queue", item_id=item)["detail"]

    assert detail("unknown_colour:rioja") == (
        "The colour of 2022 Mas Essai Rioja is not on record, and its label does not tell: Rioja can be white, red or"
        " rosé. Until it or the grape is stated, the wine has no structure and no drinking window."
    )
    assert "can be white or rosé" in detail("unknown_colour:champagne-black-grapes")
    assert ": Chablis makes only white wine, of other grapes." in detail(
        "unknown_colour:chablis-of-black-grapes"
    )
    assert "drinking window" not in detail("unknown_colour:peak-only")  # it has one, of the owner's years
    # A colour would give it no window either, as its label states no year.
    assert detail("unknown_colour:yearless-uncoloured").endswith("the wine has no structure.")
    assert detail("no_ageing_curve:vouvray-brut") == (
        "No ageing curve covers 2016 Mas Essai Vouvray Brut (sparkling white), so it has no drinking window."
        " State the first and the last year of its peak."
    )
    assert detail("grape_not_stated:no-curve") == (
        "Nobody stated the grape of 2023 Mas Essai Vin de France (red), and Vin de France does not tell it, so the wine"
        " has no structure and no drinking window."
    )
    assert detail("grape_not_stated:half-a-peak").endswith(
        "no drinking window. The last year of its peak would give a window too."
    )
    assert detail("grape_not_stated:alsace").endswith("so the wine has only a part of its structure.")


@dbt
def test_a_sparkling_wine_gets_nothing_of_a_still_one(odd_cellar: OddCellar):
    still = odd_cellar.built.one("dim_wines", wine_id="vouvray")
    assert still["glass"] and still["acidity"] is not None
    for wine in ("vouvray-brut", "vouvray-sparkling"):
        row = odd_cellar.built.one("dim_wines", wine_id=wine)
        assert [row[c] for c in ("glass", "serve_temp_min_c", "acidity", "drink_by")] == [None] * 4
    assert odd_cellar.built.one("dim_wines", wine_id="champagne-rose")["glass"] == "tulip"


@dbt
@pytest.mark.parametrize("wine", SHOWN_AS)
def test_a_wine_is_called_by_its_grape_when_the_name_does_not_say_it(odd_cellar: OddCellar, wine: str):
    row = odd_cellar.built.one("mart_cellar_current", bottle_id=bottle(wine))
    assert row["display_name"] == SHOWN_AS[wine][1]


@dbt
def test_a_wine_is_called_alike_in_python_and_in_sql(odd_cellar: OddCellar, built_cellar: BuiltCellar):
    for lake, built in ((odd_cellar.lake, odd_cellar.built), (built_cellar.copy, built_cellar.second)):
        known = wines.on_record(lake)
        shown = {r["wine_id"]: r["display_name"] for r in built.tables["dim_wines"]}
        assert shown and shown == {wine: wines.name(known.get(wine, {}), wine) for wine in shown}


@dbt
def test_a_wine_far_past_its_window_is_said_to_be(odd_cellar: OddCellar):
    row = odd_cellar.built.one("mart_drink_now", bottle_id=bottle("merlot-old"))
    assert (row["drink_status"], row["urgency_tier"]) == ("PAST_PEAK", "DRINK_IMMEDIATELY")
    assert row["years_left"] < -20 and row["reason"].startswith("Its estimated window ended in 199")


@dbt
def test_a_cuvee_is_only_left_out_of_the_name_when_the_place_says_it(odd_cellar: OddCellar):
    names = [odd_cellar.built.one("dim_wines", wine_id=w)["display_name"] for w in ("greek", "short")]
    assert names == ["2018 Mas Essai Naoussa Δοκιμή", "2022 Mas Essai Chablis Is"]


@dbt
@pytest.mark.parametrize("wine", PEAKS)
def test_peak_years_that_contradict_each_other_are_settled_and_asked_about(odd_cellar: OddCellar, wine: str):
    row = odd_cellar.built.one("dim_wines", wine_id=wine)
    assert tuple(row[c] for c in ("drink_from", "peak_start", "peak_end", "drink_by")) == PEAKS[wine][2]
    assert (row["peak_start_is_estimate"], row["peak_end_is_estimate"]) == (True, False)
    item = odd_cellar.built.one("mart_review_queue", item_id=f"contradictory_peak:{wine}")
    assert f"Left out: {PEAKS[wine][0]['peak_start']}. State both years again." in item["detail"]


def test_a_peak_that_cannot_be_is_refused_when_it_is_written(lake: Lake):
    for wrong in ({"peak_start": 2030, "peak_end": 2020}, {"vintage": 2015, "peak_end": 2010}):
        with pytest.raises(contracts.ContractError, match="peak_"):
            lake.append("raw_wine_records", [says("wine", "owner", **wrong)])


@dbt
@pytest.mark.parametrize("name", HISTORIES)
def test_an_event_that_cannot_have_happened_is_left_out_and_asked_about(odd_cellar: OddCellar, name: str):
    events, status = HISTORIES[name]
    last = odd_cellar.built.one("fct_cellar_inventory", bottle_id=bottle(name), is_current=True)
    assert (last["status"], last["wine_id"]) == (status, "burgundy")
    item = odd_cellar.built.one("mart_review_queue", item_id=f"{CONTRADICTORY}:{bottle(name)}")
    kind, days = events[-1]
    assert "2022 Mas Essai Bourgogne Blanc" in item["detail"] and bottle(name) in item["detail"]
    assert bottle(f"{name}{kind}{days}") in item["detail"] and "under the same event_id" in item["detail"]


@dbt
def test_what_belongs_to_no_bottle_is_in_no_table_but_asked_about(odd_cellar: OddCellar):
    assert odd_cellar.built.all("fct_cellar_inventory", bottle_id=bottle("never-acquired")) == []
    item = odd_cellar.built.one("mart_review_queue", item_id=f"{CONTRADICTORY}:{bottle('never-acquired')}")
    assert "It was never acquired" in item["detail"]
    notes = {n["note_id"]: n["bottle_id"] for n in odd_cellar.built.tables["fct_tasting_notes"]}
    assert notes.pop(bottle("note of no record")) is None, (
        "a tasting without a bottle, which is no bottle that is lost"
    )
    assert list(notes.values()) == [bottle("drunk-twice")]
    lost = odd_cellar.built.one("mart_review_queue", item_id=f"note_without_bottle:{bottle('nowhere')}")
    assert bottle("note lost") in lost["detail"]


@dbt
def test_what_was_entered_by_mistake_is_nowhere_and_nothing_is_asked_about_it(odd_cellar: OddCellar):
    built = odd_cellar.built
    names = {bottle("mistaken"), bottle("mistaken-twin"), "only-a-mistake", SHA["failed"]}
    names |= {
        "tasting-taken-back",
        bottle("note undone"),
        bottle("note undone too"),
        bottle("nowhere either"),
    }
    for table, rows in built.tables.items():
        assert not [r for r in rows if names & {str(v) for v in r.values()}], table
    assert not [r for r in built.tables["mart_review_queue"] if "Mas Erreur" in r["detail"]]
    assert not built.all("mart_review_queue", item_id=f"near_duplicate_photo:{SHA['like-failed']}")
    back = built.one("fct_cellar_inventory", bottle_id=bottle("brought-back"), is_current=True)
    assert (back["status"], back["wine_id"]) == ("opened", "burgundy")


@dbt
def test_a_tasting_of_a_wine_that_is_not_on_record_stops_nothing(odd_cellar: OddCellar):
    row = odd_cellar.built.one("fct_tasting_notes", note_id=bottle("note of no record"))
    assert row["wine_id"] == "nobody-named-it"


@dbt
def test_what_was_written_of_a_bottle_after_it_was_taken_back_is_asked_about_and_does_not_count(
    odd_cellar: OddCellar,
):
    built = odd_cellar.built
    asked = built.one("mart_review_queue", bottle_id=bottle(IN_DOUBT))
    assert (asked["kind"], asked["severity"]) == ("mistake_in_doubt", "check")
    assert ": opened, a tasting. None of it counts." in asked["detail"], "and it was only moved before that"
    assert len(built.all("mart_review_queue", kind="mistake_in_doubt")) == 1
    for table in ("fct_cellar_inventory", "fct_tasting_notes", "mart_cellar_current", "mart_drink_now"):
        assert not built.all(table, bottle_id=bottle(IN_DOUBT)), table


@dbt
def test_a_day_nobody_named_contradicts_nothing_and_counts_as_no_day(odd_cellar: OddCellar):
    built = odd_cellar.built
    now = {r["bottle_id"]: r for r in built.all("fct_cellar_inventory", is_current=True)}
    names = {"open-some-day": "opened", "gone-some-day": "consumed", "drunk-before": "consumed"}
    assert {name: now[bottle(name)]["status"] for name in names} == names
    asked = {r["item_id"] for r in built.tables["mart_review_queue"]}
    assert not asked & {f"{CONTRADICTORY}:{bottle(name)}" for name in names}
    opened = [r for r in built.tables["mart_drink_now"] if r["reason"].startswith("Open")]
    undated = built.one("mart_drink_now", bottle_id=bottle("open-some-day"))
    assert undated["reason"] == "Open, nobody said since when: finish it first."
    assert undated["queue_position"] == max(r["queue_position"] for r in opened) > 1, "after those with a day"


@dbt
def test_events_count_in_the_order_they_happened_not_in_the_order_they_were_written(odd_cellar: OddCellar):
    history = odd_cellar.built.all("fct_cellar_inventory", bottle_id=bottle("late-entry"))
    places = [r["storage_unit"] for r in sorted(history, key=lambda r: r["event_seq"])]
    assert places == [None, "basement_fridge_1", "basement_fridge_2"]


@dbt
def test_the_event_log_is_replayed_alike_in_python_and_in_sql(
    odd_cellar: OddCellar, built_cellar: BuiltCellar
):
    fields = ("wine_id", "status", "storage_unit", "storage_temp_c", "rack_slot", "purchase_price_usd")
    fields += ("storage_temp_basis",)
    fields += ("photo_sha256",)
    for lake, built in ((odd_cellar.lake, odd_cellar.built), (built_cellar.copy, built_cellar.second)):
        now = built.all("fct_cellar_inventory", is_current=True)
        assert {r["bottle_id"]: [r[f] for f in fields] for r in now} == {
            id_: [state.get(f) for f in fields] for id_, state in change.bottles(lake).items()
        }


@dbt
def test_the_storage_units_are_named_alike_in_python_and_in_sql(odd_cellar: OddCellar):
    known = units.on_record(odd_cellar.lake)
    assert {unit: said["storage_name"] for unit, said in known.items()} == {
        "upstairs_pantry_fridge": "Κελάρι",
        "basement_fridge_1": None,
        "basement_fridge_2": "old-béss",
        "walk_in_cellar": "The Vault",
        "kitchen_fridge": "KELLER",
    }
    with duckdb.connect(str(odd_cellar.lake.root / ".build/registry.duckdb"), read_only=True) as con:
        rows = con.sql("FROM int_storage_units").to_arrow_table().to_pylist()
    assert {r["storage_unit"]: (r["storage_name"], r["storage_temp_c"]) for r in rows} == {
        unit: (said["storage_name"], said["storage_temp_c"]) for unit, said in known.items()
    }


@dbt
@pytest.mark.parametrize(
    ("name", "place"),
    [
        ("burgundy", ("walk_in_cellar", "The Vault", 13, "storage_unit")),
        ("own-temperature", ("walk_in_cellar", "The Vault", 9, "bottle")),
        ("in-the-kitchen", ("kitchen_fridge", "KELLER", 5, "storage_unit")),
        ("late-entry", ("basement_fridge_2", "old-béss", 0, "storage_unit")),
        ("in-the-pantry", ("upstairs_pantry_fridge", "Κελάρι", 16, "storage_unit")),
        ("on-the-old-shelf", ("basement_fridge_1", None, 11, "assumed")),
        ("back-again", ("walk_in_cellar", "The Vault", 13, "storage_unit")),
        ("placed-later", ("kitchen_fridge", "KELLER", 5, "storage_unit")),
        ("unplaced", (None, None, 11, "assumed")),
    ],
)
def test_a_bottle_is_as_cold_as_its_unit_unless_it_has_a_temperature_of_its_own(
    odd_cellar: OddCellar, name: str, place: tuple[Any, ...]
):
    row = odd_cellar.built.one("mart_cellar_current", bottle_id=bottle(name))
    columns = ("storage_unit", "storage_name", "storage_temp_c", "storage_temp_basis")
    assert tuple(row[c] for c in columns) == place
    drink = odd_cellar.built.one("mart_drink_now", bottle_id=bottle(name))
    assert (drink["storage_temp_c"], drink["storage_temp_basis"]) == place[2:]


@dbt
def test_a_temperature_nobody_stated_gives_no_time_in_any_answer(odd_cellar: OddCellar):
    with warehouse.connect(odd_cellar.lake) as con:
        queue = reminders.with_queue(con, limit=99)
        paired = pairing.pair(con, "roast chicken", limit=99)
    rows = [b for k in ("queue", "past_their_window", "without_a_window") for b in queue[k]]
    waits = {b["bottle_id"] for b in rows if b["storage_temp_basis"] == "assumed"}
    assert bottle("on-the-old-shelf") in waits
    assert {b["lead_time"] for b in rows if b["bottle_id"] in waits} == {None}
    assert any(b["lead_time"] for b in rows if b["bottle_id"] not in waits)
    actions = [
        (b["bottle_id"] in waits, b["lead_time"]["action"] == "unknown")
        for b in (*paired["pairings"], *paired["past_their_window"])
    ]
    assert (True, True) in actions and (True, False) not in actions


@dbt
def test_what_was_said_of_a_place_holds_for_every_event_there(odd_cellar: OddCellar):
    def history(name: str) -> list[tuple[Any, ...]]:
        rows = odd_cellar.built.all("fct_cellar_inventory", bottle_id=bottle(name))
        return [
            (r["storage_temp_c"], r["storage_temp_basis"], r["rack_slot"])
            for r in sorted(rows, key=lambda r: r["event_seq"])
        ]

    unit, own = "storage_unit", (9, "bottle", "B2")
    assert history("back-again") == [own, (5, unit, None), (13, unit, None)]
    assert history("placed-later") == [own, (5, unit, None)]


@dbt
def test_a_name_given_to_two_units_is_asked_about(odd_cellar: OddCellar):
    item = odd_cellar.built.one("mart_review_queue", kind="storage_name_taken")
    assert item["item_id"] == "storage_name_taken:basement_fridge_1"
    assert item["detail"] == (
        'basement_fridge_1 and basement_fridge_2 were both named "Old Bess". basement_fridge_2 got the name last and'
        " has it; give basement_fridge_1 another one."
    )


@dbt
def test_open_since_is_a_day_of_the_clock_that_says_what_today_is(odd_cellar: OddCellar):
    row = odd_cellar.built.one("mart_drink_now", bottle_id=bottle("late-night"))
    assert (row["as_of"], row["reason"]) == (AS_OF, "Open since 2026-06-15: finish it first.")


def test_the_clock_is_that_of_this_computer():
    ask = "from wine_registry import warehouse; print(warehouse._time_zone())"
    there = os.environ | {"TZ": "Asia/Tokyo"}
    done = subprocess.run([sys.executable, "-c", ask], env=there, capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "Asia/Tokyo"


@dbt
def test_the_database_that_is_kept_names_no_folder_of_this_computer(odd_cellar: OddCellar):
    assert any("staged/embeddings.parquet" in sql for sql in odd_cellar.views)
    assert not [
        sql for sql in odd_cellar.views if re.search(r"'/|autre|" + str(odd_cellar.lake.root.parent), sql)
    ]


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
    assert owner["window_override_reason"] is None, "the chart said that, not the owner"
    reasoned = built_cellar.first.one("dim_wines", wine_id="owner-inside")
    assert (reasoned["window_override_reason"], reasoned["window_note"]) == ("Tasted it", "Tasted it")
    assert built_cellar.first.one("dim_wines", wine_id="vivino-window")["vintage_shift_years"] == 0


@dbt
def test_a_line_on_the_season_stands_only_next_to_a_window_from_a_curve(built_cellar: BuiltCellar):
    notes = {
        wine: built_cellar.first.one("dim_wines", wine_id=wine)["window_note"]
        for wine in ("grape-window", "vivino-window")
    }
    assert notes == {"grape-window": "A year that moves nothing.", "vivino-window": None}


@dbt
def test_a_real_curve_and_chart_with_an_owners_peak_over_them(built_cellar: BuiltCellar):
    """Chablis 1er Cru: +4 to +20 and a chart of +2 give 2027 to 2043; the owner states 2026 to 2046."""
    wine = built_cellar.first.one("dim_wines", wine_id="chablis")
    assert (wine["vintage_shift_years"], wine["window_source"]) == (2, "owner_override")
    assert (wine["computed_peak_start"], wine["computed_peak_end"]) == (2027, 2043)
    assert (wine["peak_start"], wine["peak_end"]) == (2026, 2046)
    assert wine["drink_from"] <= 2026 and wine["drink_by"] >= 2046
    # This lake has no register, so no rule of a place is known, and nobody stated the grape.
    assert (wine["grapes"], wine["usual_grapes"], wine["grapes_basis"]) == ([], [], "unknown")
    assert wine["oak_level"] == 0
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
    risen = ("open", "open-red", "warm-past", "warm-red", "warm", "warm-nv", "past")
    names = {bottle(e): e for e in (*risen, "soon", "last-peak-year")}
    queue = sorted(built_cellar.first.tables["mart_drink_now"], key=lambda r: r["queue_position"])
    assert [names.get(r["bottle_id"]) for r in queue[: len(risen)]] == [*risen]
    by = {names[r["bottle_id"]]: r for r in queue if r["bottle_id"] in names}
    assert {n: r["urgency_tier"] for n, r in by.items()} == {
        **dict.fromkeys(risen, "DRINK_IMMEDIATELY"),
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
    "no-grape": "No drinking window: nobody stated its grape.",
    "unread-grape": 'No drinking window: the grape on record, "Mystery Grape", is not one the ontology knows.',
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
def test_a_red_wine_after_its_peak_is_served_as_an_old_one(built_cellar: BuiltCellar):
    def served(built: Built, name: str) -> tuple[int | None, str | None]:
        row = built.one("mart_drink_now", bottle_id=bottle(name))
        return row["decant_minutes"], row["serving_warning"]

    now, later = built_cellar.first, built_cellar.second
    advice = settings.ontology("serving")["after_peak"]["advice"]
    estimated = f"By the estimate its peak is over. {advice}"
    # Its peak ended last year, its window has not.
    assert served(now, "grape-window") == (None, estimated)
    assert served(now, "red-owner-end") == (None, f"Its peak is over. {advice}")
    assert served(now, "grape-last-peak-year") == (15, None)
    assert served(now, "vivino-window") == (15, None)  # at its peak
    assert served(now, "soon") == (15, None)  # after its peak, and white
    assert served(now, "open-red") == (None, None)
    for built, name, first in (
        (now, "warm-red", "Watch for premature oxidation"),
        (later, "grape-window", "By the estimate it may have faded"),
    ):
        time, warning = served(built, name)
        assert time is None and warning is not None
        assert warning.startswith(first) and warning.endswith(f" {estimated}")
    assert now.one("dim_wines", wine_id="grape-window")["decant_minutes"] == 15


@dbt
@pytest.mark.parametrize(
    ("name", "minutes"),
    # What somebody stated stands, and a light or sparkling red is not decanted at any age.
    [("decant-stated", 20), ("light-red", 0), ("sparkling-red", 0)],
)
def test_a_time_that_holds_at_any_age_has_no_other_advice_beside_it(
    built_cellar: BuiltCellar, name: str, minutes: int
):
    now, later = (
        built.one("mart_drink_now", bottle_id=bottle(name))
        for built in (built_cellar.first, built_cellar.second)
    )
    assert (now["drink_status"], later["drink_status"]) == ("DRINK_SOON", "PAST_PEAK")
    assert now["decant_minutes"] == later["decant_minutes"] == minutes
    assert now["serving_warning"] is None
    assert later["serving_warning"].endswith("have a backup bottle.")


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
    assert [r["storage_temp_basis"] for r in history] == ["assumed", "bottle", "bottle", "assumed"]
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


@dbt
def test_a_wine_that_never_was_in_the_cellar_is_a_tasting_and_no_bottle(built_cellar: BuiltCellar):
    built, never_here = built_cellar.second, {"abroad", "unsaid", "had"}
    about_bottles = [
        t for t, rows in built.tables.items() if rows and {"bottle_id", "wine_id"} <= rows[0].keys()
    ]
    assert {"mart_cellar_current", "mart_drink_now", "mart_review_queue"} <= set(about_bottles)
    for table in about_bottles:
        found = {r["wine_id"] for r in built.tables[table]} & never_here
        assert found == (never_here if table == "fct_tasting_notes" else set()), table
    unsaid, had = (built.one("fct_tasting_notes", wine_id=wine) for wine in ("unsaid", "had"))
    assert (unsaid["bottle_id"], unsaid["venue"], unsaid["menu_price_usd"]) == (None, "A bar", 9.0)
    assert (had["own_bottle"], had["opened_at"], had["display_name"]) == (
        True,
        None,
        "Had House Hill of Test",
    )
    assert "Unsaid House" in unsaid["display_name"], "also when dim_wines lacks it"
    assert not built.all("mart_review_queue", photo_sha256=SHA["had"]), "its photo is of no bottle"


# --- wines ------------------------------------------------------------------------------------------------------------


@dbt
def test_the_strongest_then_the_latest_statement_wins_for_each_field(built_cellar: BuiltCellar):
    wine = built_cellar.first.one("dim_wines", wine_id="voices")
    assert (wine["producer"], wine["vintage"], wine["abv"]) == ("Château Test", 2022, 13.0)
    assert (wine["importer"], wine["barcode"]) == ("Read Imports", "12345678")
    assert wine["appellation_id"] == "tl-hill-crag"  # the label and the cuvée together go deeper
    assert wine["display_name"] == "2022 Château Test Hill of Test Crag"
    assert (wine["acidity"], wine["minerality"], wine["oak_level"]) == (3, 5, 0)
    # One axis was stated, and that it saw no oak. The other five are typical of its place.
    assert (wine["structure_basis"], wine["stated_axes"]) == ("stated", ["acidity", "oak_level"])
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
def test_the_years_of_vivino_beside_published_ones_are_called_vivinos(built_cellar: BuiltCellar):
    note = built_cellar.first.one("dim_wines", wine_id="a-critic-too")["window_note"]
    assert (
        note.endswith("https://review.example/1). Vivino has 2023 to 2027.") and "Worked out here" not in note
    )


@dbt
def test_what_nobody_stated_comes_from_vivino_the_appellation_or_the_grape(built_cellar: BuiltCellar):
    red = built_cellar.first.one("dim_wines", wine_id="vivino-window")
    # Vivino's body comes from the wine across vintages, never from another vintage.
    assert (red["body"], red["tannin"], red["structure_basis"], red["stated_axes"]) == (4.5, 3, "vivino", [])
    # Of the grapes usual in the place those of its colour, and never as if somebody had stated them.
    assert (red["grapes"], red["usual_grapes"], red["grapes_basis"]) == ([], ["testtwo"], "appellation")
    in_cellar = built_cellar.first.one("mart_cellar_current", bottle_id=bottle("vivino-window"))
    assert (in_cellar["market_price_usd"], in_cellar["vivino_rating"]) == (40, 4.1)
    assert built_cellar.first.one("dim_wines", wine_id="grape-window")["structure_basis"] == "grape"
    assert built_cellar.first.one("dim_wines", wine_id="peak")["structure_basis"] == "appellation"


# Wine: its grapes and how they are known, where its structure and its serving temperature come from, and what is asked.
GRAPES_KNOWN: dict[str, tuple[Any, ...]] = {
    "grape-window": (["testtwo"], "stated", "grape", "grape", None),
    "implied": ([], "appellation", "appellation", "appellation", None),
    "no-grape": ([], "unknown", "unknown", "colour", ("grape_not_stated", "blocks_enrichment")),
    "only-a-window": ([], "unknown", "unknown", "colour", ("grape_not_stated", "blocks_enrichment")),
    "unread-grape": ([], "unknown", "unknown", "colour", ("unknown_grape", "blocks_enrichment")),
    "half-read": (["testtwo"], "stated", "grape", "grape", ("unknown_grape", "check")),
    "riddle": ([], "unknown", "appellation", "appellation", ("unknown_grape", "check")),
}


@dbt
@pytest.mark.parametrize("name", GRAPES_KNOWN)
def test_a_grape_nobody_can_tell_is_not_guessed_and_asked_for_once(built_cellar: BuiltCellar, name: str):
    *known, asked = GRAPES_KNOWN[name]
    wine = built_cellar.first.one("dim_wines", wine_id=name)
    columns = ("grapes", "grapes_basis", "structure_basis", "serve_temp_basis")
    assert [wine[c] for c in columns] == known
    if wine["serve_temp_basis"] == "colour":
        assert [wine["serve_temp_min_c"], wine["serve_temp_max_c"]] == (
            settings.ontology("grapes")["serve_c_by_colour"]["red"]
        )
    about_the_wine = built_cellar.first.all("mart_review_queue", wine_id=name, bottle_id=None)
    assert [(r["kind"], r["severity"]) for r in about_the_wine] == ([asked] if asked else [])


@dbt
def test_an_unknown_grape_is_named_with_what_is_missing_because_of_it(built_cellar: BuiltCellar):
    def detail(wine: str) -> str:
        return built_cellar.first.one("mart_review_queue", item_id=f"unknown_grape:{wine}")["detail"]

    settle = ". State the grape again as the label spells it, or add the name to the ontology."
    unread = "is not a grape the ontology knows"
    assert detail("unread-grape") == (
        f'"Mystery Grape" (2021 Mere House Mere of Test Mystery Grape) {unread}, so the wine has no structure and no'
        f" drinking window{settle}"
    )
    assert detail("half-read") == (
        f'"Mystery Grape" (2021 Mere House Mere of Test) {unread}. The years are those of Testtwo, because its main'
        f' grape, "Mystery Grape", is not known{settle}'
    )


@dbt
def test_a_bottle_without_a_window_is_offered_before_one_that_is_not_ready(built_cellar: BuiltCellar):
    queue = sorted(built_cellar.first.tables["mart_drink_now"], key=lambda r: r["queue_position"])
    on_hold = [r["drink_status"] == "HOLD" for r in queue if r["bottle_id"] != bottle("open")]
    assert on_hold == sorted(on_hold)
    assert {bottle("no-grape"), bottle("nv")} <= {r["bottle_id"] for r in queue}


@dbt
def test_an_unresolved_wine_waits_in_the_queue_and_its_bottle_stays_listed(built_cellar: BuiltCellar):
    assert built_cellar.first.all("dim_wines", wine_id="nowhere") == []
    assert (
        built_cellar.first.one("mart_review_queue", item_id="unmatched_appellation:nowhere")["severity"]
        == "blocks_enrichment"
    )
    row = built_cellar.first.one("mart_cellar_current", bottle_id=bottle("nowhere"))
    assert (row["needs_review"], row["appellation"], row["producer"]) == (True, "Planet of Test", "Somebody")
    assert (row["region"], row["region_label"], row["window_source"]) == ("Orbit of Test",) * 2 + ("grape",)
    ghost = built_cellar.first.one("mart_cellar_current", bottle_id=bottle("ghost"))
    assert (ghost["display_name"], ghost["needs_review"], ghost["drink_status"]) == (
        "never-described",
        True,
        None,
    )
    assert [ghost[c] for c in ("structure_basis", "stated_axes", "grapes_basis", "unknown_grapes")] == [
        "unknown",
        [],
        "unknown",
        [],
    ]


@dbt
def test_a_bottle_says_where_its_wines_facts_come_from(built_cellar: BuiltCellar, odd_cellar: OddCellar):
    same = (
        "grapes",
        "usual_grapes",
        "grapes_basis",
        "structure_basis",
        "stated_axes",
        "region",
        "computed_peak_start",
        "computed_peak_end",
        "window_override_reason",
    )
    for built in (built_cellar.first, odd_cellar.built):
        wines = {wine["wine_id"]: wine for wine in built.tables["dim_wines"]}
        bottles = [b for b in built.tables["mart_cellar_current"] if b["wine_id"] in wines]
        assert {b["structure_basis"] for b in bottles} > {"unknown"}
        for here in bottles:
            assert {c: here[c] for c in same} == {c: wines[here["wine_id"]][c] for c in same}
    # Only the two columns together tell a grape nobody stated from one that is stated and not known.
    first = built_cellar.first
    told = {
        wine: (here["grapes_basis"], here["unknown_grapes"])
        for wine in ("no-grape", "unread-grape")
        for here in first.all("mart_cellar_current", wine_id=wine)
    }
    assert told == {"no-grape": ("unknown", []), "unread-grape": ("unknown", ["Mystery Grape"])}
    # The region somebody stated stands beside that of the place, also where it is another.
    placed = first.one("mart_cellar_current", bottle_id=bottle("chablis"))
    assert (placed["region"], placed["region_label"]) == ("Burgundy", "Loire")


@dbt
def test_the_review_queue_covers_every_kind(built_cellar: BuiltCellar, odd_cellar: OddCellar):
    items = {r["item_id"]: r for r in built_cellar.first.tables["mart_review_queue"]}
    traveller = bottle("traveller")
    for id_ in (
        "unknown_vintage:undated",
        "unknown_grape:voices",
        f"missing_merchant:{traveller}",
        f"no_photo:{traveller}",
        f"near_duplicate_photo:{SHA['again']}",
        f"unread_photo:{SHA['failed']}",
        f"unread_photo:{SHA['haul']}",
    ):
        assert id_ in items
    # A list with a gap speaks against no grape, and two photos of a glass say nothing about bottles.
    assert "grape_not_authorised:blend" not in items and f"near_duplicate_photo:{SHA['glass']}" not in items
    # Testtwo is a grape, and not one of the hill's. The other one is not known to be anything.
    detail = items["grape_not_authorised:voices"]["detail"]
    assert "testtwo is not in the EU register's list" in detail and "Mystery Grape" not in detail
    assert "testthree" not in detail  # by which a label may mean another grape
    assert "testblend" not in detail  # no list names a blend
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
    queues = [cellar.tables["mart_review_queue"] for cellar in (built_cellar.first, odd_cellar.built)]
    kinds = {r["kind"] for queue in queues for r in queue}
    # tests/test_web.py has them
    of_pages = {
        "published_windows_disagree",
        "page_of_another_producer",
        "pages_disagree",
        "page_contradicts",
    }
    assert kinds == set(contracts.enum("mart_review_queue", "kind")) - of_pages


@dbt
def test_a_label_without_a_year_is_asked_about_no_more_and_gets_no_window(built_cellar: BuiltCellar):
    yearless, found = (
        built_cellar.first.one("dim_wines", wine_id=wine) for wine in ("yearless", "year-found")
    )
    assert (yearless["vintage"], yearless["is_nv"], yearless["vintage_status"]) == (
        None,
        False,
        "not_on_label",
    )
    assert (yearless["window_source"], yearless["drink_by"]) == ("none", None)
    assert (found["vintage"], found["vintage_status"]) == (2021, "stated") and found["drink_by"]
    asked = {r["item_id"] for r in built_cellar.first.tables["mart_review_queue"]}
    assert "unknown_vintage:yearless" not in asked and "unknown_vintage:undated" in asked
    waits = built_cellar.first.one("mart_drink_now", wine_id="yearless")
    assert waits["reason"] == "No drinking window: its label states no year."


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
def test_the_title_and_the_review_state_the_colour_before_the_grape_does_and_after_the_source(
    built_cellar: BuiltCellar,
):
    wines = {w["title"]: w for w in built_cellar.first.all("dim_reference_wines")}
    assert {title: wines[title]["colour"] for title in TITLED} == TITLED
    assert wines["Rosato 2014 Testthree"]["colour"] == "red"  # its maker is called so
    assert wines["unsaid"]["colour"] == "red"
    assert wines["Rosé, says the title"]["colour"] == "red"
    assert wines["Quillo Sparkling Red"]["colour"] == "red"
    # The review comes after the title and before the grape.
    assert wines["told by its review"]["colour"] == "rose"
    assert wines["Quillo White Port"]["colour"] == "white"
    assert wines["said by its source"]["colour"] == "red"
    # A rosé of a white blend keeps the structure of the blend; no other colour is given another's.
    pink, red = wines["Quillo Brut Rosé"], wines["Quillo Sparkling Red"]
    assert (pink["colour"], pink["structure_basis"], pink["acidity"]) == ("rose", "grape", 4)
    assert (red["structure_basis"], red["acidity"]) == ("unknown", None)
    words, colours = settings.ontology("colour_words"), set(contracts.enum("dim_reference_wines", "colour"))
    assert words["titles"].keys() | words["reviews"]["states"].keys() <= colours
    assert words["reviews"]["outright"].keys() <= words["reviews"]["states"].keys()


@dbt
def test_the_palate_starts_from_what_was_bought_and_moves_to_what_was_liked(built_cellar: BuiltCellar):
    cold, warm = (b.one("mart_palate") for b in (built_cellar.first, built_cellar.second))
    current = built_cellar.first.all("fct_cellar_inventory", is_current=True)
    owned = {r["wine_id"] for r in current if r["status"] not in change.NEVER_HERE}
    assert len(owned) == len({r["wine_id"] for r in current}) - 2, "what never arrived says nothing"
    assert (cold["basis"], cold["wines_used"]) == ("cold_start", len(owned))
    assert (warm["basis"], warm["wines_used"]) == ("scored_tastings", 3)
    cork = built_cellar.second.one("fct_tasting_notes", note_id=bottle("note cork"))
    assert cork["is_faulty"] and cork["personal_score_10"] == 10, "it is on record, and counts for nothing"
    # The 9 weighs 3, the 7 weighs 1, and the 8 of a wine that never was in the cellar weighs 2. Acidity and oak were
    # perceived in the first glass, the rest is the wine's.
    assert warm["acidity"] == pytest.approx((3 * 5 + 3 + 2 * 1) / 6, abs=0.001)
    assert warm["oak_level"] == pytest.approx((3 * 1 + 1 + 2 * 1) / 6, abs=0.001)
    assert warm["body"] == pytest.approx((3 * 2 + 3 + 2 * 1) / 6, abs=0.001)
    assert warm["structure_vector"][0] == pytest.approx(warm["acidity"] - 2.5)
    assert len(warm["note_vector"]) == 256


@dbt
def test_recommendations_keep_the_filters_and_the_caps(built_cellar: BuiltCellar):
    for built in (built_cellar.first, built_cellar.second):
        ranked = sorted(built.tables["mart_recommendations"], key=lambda r: r["rank"])
        titles = [r["title"] for r in ranked]
        assert titles[0] == "close" and "further" not in titles  # one per producer
        # Owned, owned once, a blend of a house whose blend is owned, grape not known.
        # Of a house whose bottle has a grape nobody can tell, every wine of its colour.
        assert not {"mine", "a-had-one", "my-blend", "my-mix", "strange", "riddle"} & set(titles)
        # Nobody stated the grape of their bottle, but its place has a usual one: another grape of the house is new.
        assert "new-of-them" in titles
        # On order is bought already; one whose order was cancelled is not.
        assert "awaited" not in titles and "called-off" in titles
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
        r["reference_id"] for r in built_cellar.second.tables["dim_reference_wines"] if r["structure_vector"]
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
    assert "raw_bottle_events.acquired_names_its_wine: 1 rows break it" in message
    assert "raw_wine_records.peak_in_order: 1 rows break it" in message
    # Which lines they are, and so what to write again.
    assert f"event_id '{bottle('nameless' + 'acquired' + '3')}', bottle_id '{bottle('nameless')}'" in message
    assert f"record_id '{bottle('peak' + 'owner' + '1')}', wine_id 'peak'" in message


@dbt
def test_the_outside_wines_are_only_rebuilt_when_their_files_change(built_cellar: BuiltCellar):
    reference = {"int_reference_words", "dim_reference_wines", "odcs__dim_reference_wines"}
    reference |= {"int_review_colours", "mart_wine_names", "mart_wine_words", "odcs__mart_wine_names"}
    assert reference <= built_cellar.first.ran
    assert not reference & built_cellar.second.ran and "raw_vivino_lookups" not in built_cellar.second.ran
    assert "odcs__mart_recommendations" in built_cellar.second.ran
    assert "odcs__mart_wine_embeddings" in built_cellar.second.ran  # a note was added
    assert reference <= built_cellar.repaired.ran
    assert built_cellar.repaired.one("dim_reference_wines", title="newcomer")


@dbt
def test_a_build_that_left_models_out_holds_what_a_full_one_does(built_cellar: BuiltCellar, tmp_path: Path):
    full = Lake(tmp_path / "lake")
    shutil.copytree(built_cellar.copy.root, full.root, ignore=shutil.ignore_patterns(".build"))
    built = build(full, LATER)
    assert built_cellar.second.ran < built.ran, "the second build left something out, and this one nothing"
    tables = built.result.rows
    assert (tables, built.result.sha256) == (
        built_cellar.second.result.rows,
        built_cellar.second.result.sha256,
    )


@pytest.mark.parametrize("folder", ["CATALOG", "CONTRACTS", "ONTOLOGY", "CONFIG", "DBT"])
def test_a_build_rests_on_every_file_that_shapes_the_tables(
    lake: Lake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
):
    before = warehouse.definitions(lake)
    monkeypatch.setattr(settings, folder, shutil.copytree(getattr(settings, folder), tmp_path / folder))
    assert warehouse.definitions(lake) == before
    files = [p for p in getattr(settings, folder).rglob("*") if p.suffix in (".yaml", ".yml", ".sql")]
    changed = next(p for p in files if folder != "CONFIG" or p.stem in warehouse.SETTINGS)
    changed.write_text(changed.read_text() + "\n")
    assert warehouse.definitions(lake) != before


class DbtWouldRun(Exception):
    """Raised in place of running dbt, with what it would be told to leave out."""


@pytest.mark.parametrize(
    "change_one, kept, staged",
    [("nothing", True, 0), ("a definition", False, 1), ("the list of what is kept", False, 0)],
)
@dbt
def test_the_outside_wines_are_kept_until_the_code_that_makes_them_changes(
    built_cellar: BuiltCellar,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change_one: str,
    kept: bool,
    staged: int,
):
    lake, read = Lake(tmp_path / "lake"), []
    shutil.copytree(built_cellar.copy.root, lake.root)
    if change_one == "a definition":
        monkeypatch.setattr(settings, "DBT", shutil.copytree(settings.DBT, tmp_path / "dbt"))
        with (settings.DBT / "models/marts/dim_reference_wines.sql").open("a") as model:
            model.write("-- changed\n")
    if change_one == "the list of what is kept":  # cut off by a full disk or a loss of power
        (lake.root / ".build/kept.json").write_text('{"dim_reference_wines": {"key"')

    def run(folder: Path, database: Path, variables: Row, flags: list[str], lock: int) -> None:
        raise DbtWouldRun(flags)

    def stage(*args: Any) -> None:
        read.append(args)
        stage_corpus(*args)

    monkeypatch.setattr(warehouse, "_run_dbt", run)
    monkeypatch.setattr(warehouse.Unchanged, "without_dbt", lambda *_, **__: False)  # dbt is asked, to see
    monkeypatch.setattr(corpora, "stage", stage)
    with pytest.raises(DbtWouldRun) as would:
        warehouse.build(lake, LATER)
    [flags] = would.value.args
    left_out = {name.rpartition(".")[2] for name in flags}
    assert (
        {"dim_reference_wines", "mart_wine_embeddings", "mart_drink_now", "raw_bottle_events"} <= left_out
    ) == kept
    assert bool(flags) == kept
    assert len(read) == staged


@dbt
def test_a_new_bottle_is_built_without_dbt(
    built_cellar: BuiltCellar, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    lake = Lake(tmp_path / "lake")
    shutil.copytree(built_cellar.copy.root, lake.root)
    lake.append("raw_bottle_events", [event("another", "acquired", 0, "peak")])

    def run(*_: Any) -> None:
        raise DbtWouldRun

    monkeypatch.setattr(warehouse, "_run_dbt", run)
    rows = warehouse.build(lake, LATER).rows
    assert rows["mart_cellar_current"] == built_cellar.second.result.rows["mart_cellar_current"] + 1


@dbt
def test_tables_that_were_moved_halfway_are_not_taken_for_a_finished_build(
    built_cellar: BuiltCellar, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    lake, link = Lake(tmp_path / "lake"), builds.link
    shutil.copytree(built_cellar.copy.root, lake.root)
    assert warehouse._is_fresh(lake, LATER)

    def full(there: Path, name: Path) -> None:
        if name == lake.root / "warehouse/mart_palate.parquet":
            raise OSError("no space left")
        link(there, name)

    with monkeypatch.context() as patch:
        patch.setattr(warehouse, "_run_dbt", lambda *_: None)
        patch.setattr(builds, "link", full)
        with pytest.raises(OSError, match="no space left"):
            warehouse.build(lake, LATER)
    assert not warehouse._is_fresh(lake, LATER)
    with warehouse.connect(lake) as con:  # and whoever asks reads the build, which is whole
        assert con.table("mart_palate").count("*").fetchall() == [
            (built_cellar.second.result.rows["mart_palate"],)
        ]


@dbt
def test_the_manifest_says_what_was_built(built_cellar: BuiltCellar):
    manifest = json.loads((built_cellar.copy.root / "manifest.json").read_text())
    assert (
        manifest["as_of"] == LATER.isoformat() and manifest["raw_sha256"] == built_cellar.copy.fingerprint()
    )
    assert manifest["raw_files"] == [*built_cellar.copy.sources()] != []
    assert manifest["sha256"] == built_cellar.second.result.sha256
    for name, table in manifest["tables"].items():
        path = built_cellar.copy.root / "warehouse" / f"{name}.parquet"
        assert table == {
            "rows": len(built_cellar.second.tables[name]),
            "sha256": warehouse.file_sha256(path),
        }


def test_the_date_of_the_code_comes_from_git_or_from_a_file_beside_it(tmp_path: Path, monkeypatch):
    assert warehouse._code_date()  # this folder is a clone
    copy = tmp_path / "project" / "copy"
    copy.mkdir(parents=True)
    git = ["git", "-C", str(copy.parent), "-c", "user.name=x", "-c", "user.email=x@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "--no-verify", "-m", "x"], check=True)
    monkeypatch.setattr(settings, "ROOT", copy)
    assert warehouse._code_date() is None, "the commits of another project say nothing"
    (copy / "CODE_DATE").write_text("2026-01-02T03:04:05+02:00\n")
    assert warehouse._code_date() == "2026-01-02T01:04:05+00:00"
    (copy / "CODE_DATE").write_text("yesterday")
    assert warehouse._code_date() is None


@dbt
def test_a_build_says_which_outside_sources_it_used(built_cellar: BuiltCellar):
    result = built_cellar.repaired.result
    used = {name: count for name, count in result.sources.items() if count is not None}
    assert used == {"winemag": len(CORPUS + EXTRA), "vivino": 6, "overture_shops": len(SHOPS)}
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
    assert manifest["code_date"] == warehouse._code_date()
    assert manifest["all_vectors"] is True and manifest["columns"].keys() == manifest["tables"].keys()
    assert manifest["columns"]["dim_wines"] == [*contracts.load("dim_wines").columns]
    pins = {name: said["pin"] for name, said in manifest["outside"].items()}
    assert pins.pop("overture_shops") and pins == {"winemag": "df95e59727a2"}


@dbt
def test_each_open_shop_is_listed_once(built_cellar: BuiltCellar):
    listed = {row["shop_id"]: row for row in built_cellar.second.tables["dim_wine_shops"]}
    said = {i: tuple(row[c] for c in ("name", "listed_as", "state", "zip")) for i, row in listed.items()}
    assert said == {shop_id: expected for shop_id, (_, expected) in SHOPS.items() if expected}
    assert {i for i, row in listed.items() if row["is_open_stated"]} == STATED_OPEN
    assert {i: row["website"] for i, row in listed.items() if row["website"]} == {
        "quill": "https://quill.example/wines"
    }


def builds_noted(
    built_cellar: BuiltCellar, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Lake, list[date]]:
    """A copy of the lake on the day it was built, and the day of every build that is asked for from now on."""
    lake, built = Lake(tmp_path / "lake"), list[date]()
    shutil.copytree(built_cellar.copy.root, lake.root)
    # Called without leave to download: a question or a new bottle does not wait for the network.
    monkeypatch.setattr(warehouse, "_build", lambda _, as_of, lock: built.append(as_of))
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", LATER.isoformat())
    return lake, built


@dbt
def test_it_is_only_rebuilt_when_something_changed(
    built_cellar: BuiltCellar, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    lake, built = builds_noted(built_cellar, tmp_path, monkeypatch)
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


def test_the_build_that_somebody_went_back_to_stays_until_something_changes(
    built_cellar: BuiltCellar, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    lake, built = builds_noted(built_cellar, tmp_path, monkeypatch)
    with builds.in_use(lake) as new:
        assert new
        older = builds.folder_of(lake) / "older"
        shutil.copytree(new.folder, older)
        older.joinpath("manifest.json").write_text(
            json.dumps({**new.manifest, "raw_sha256": "of fewer lines", "built_at": "before"})
        )
        builds._point(lake, new.folder.name, "older")
        assert warehouse.go_back(lake) == "before"
        warehouse.ensure_fresh(lake)
        assert built == [], "nothing changed since"
        assert warehouse.go_back(lake) == new.manifest["built_at"]
        warehouse.ensure_fresh(lake)
        assert built == []
        assert warehouse.go_back(lake) == "before"
        lake.append("raw_bottle_events", [event("another", "acquired", 0, "peak")])
        warehouse.ensure_fresh(lake)
        assert built == [LATER]
        # A build that this version can't read is not put in use: every question would fail.
        warehouse.go_back(lake)
        (older / "mart_drink_now.parquet").unlink()
        with pytest.raises(warehouse.WarehouseError, match="another version"):
            warehouse.go_back(lake)
        with builds.in_use(lake) as still:
            assert still and still.folder == new.folder


def test_tables_of_another_zone_are_not_fresh(
    built_cellar: BuiltCellar, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """They say since which day a bottle is open, by the zone they were made in."""
    lake, built = Lake(tmp_path / "lake"), []
    shutil.copytree(built_cellar.copy.root, lake.root)
    monkeypatch.setattr(warehouse, "_build", lambda *_: built.append(settings.time_zone()))
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", LATER.isoformat())
    warehouse.ensure_fresh(lake)
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", "Asia/Tokyo")
    warehouse.ensure_fresh(lake)
    assert [str(zone) for zone in built] == ["Asia/Tokyo"]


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
    manifest = json.loads((lake.root / "manifest.json").read_text())
    [vivino_said, model_said] = manifest["warnings"]
    assert manifest["all_vectors"] is False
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


def one_photo(turned: int = 0) -> bytes:
    """Turned by a quarter, it looks like another photo."""
    file = io.BytesIO()
    Image.linear_gradient("L").rotate(90 * turned).save(file, "PNG")
    return file.getvalue()


ONE_WINE: Row = {"producer": "Mas Essai", "appellation_label": "Chablis", "vintage": 2015}
NO_NAME: Row = ONE_WINE | {"producer": None, "cuvee": "Les Essais"}


def past(lake: Lake, *labels: Row, turned: int = 0, **said: Any) -> None:
    role = "front_label" if len(labels) == 1 else "haul_group"
    read = {"labels": [label | {"legibility": "clear"} for label in labels], "unread_bottles": 0}
    cellar.ingest_photo(lake, one_photo(turned), role, purpose="past", reading=read, **said)


def labels_that_are_settled(lake: Lake) -> None:
    past(lake, NO_NAME, producer="Mas Essai")
    past(lake, NO_NAME, producer="Mas Essai", turned=1)  # the same wine once more
    past(lake, ONE_WINE | {"vintage": 2016}, NO_NAME, turned=2, purpose_by_label={2: "looking"})


SMALLEST: dict[str, Callable[[Lake], Any]] = {
    "a past wine": lambda lake: cellar.add_past_wines(lake, [ONE_WINE]),
    "a wine drunk elsewhere": lambda lake: cellar.log_drunk_elsewhere(lake, **ONE_WINE),
    "a tasting taken back": lambda lake: mistakes.take_back_tasting(
        lake, cellar.log_drunk_elsewhere(lake, **ONE_WINE)["note_id"], confirmed=True
    ),
    "a bottle without a year": lambda lake: cellar.add_bottle(lake, **ONE_WINE | {"vintage": None}),
    "a photo nobody has read": lambda lake: cellar.store_photo(lake, one_photo(), "front_label"),
    "a label without a producer": lambda lake: past(lake, NO_NAME),
    "labels that are settled": labels_that_are_settled,
}


@dbt
@pytest.mark.parametrize(
    ("only", "wines", "notes", "bottles", "asked"),
    [
        ("a past wine", 1, 1, 0, set()),
        ("a wine drunk elsewhere", 1, 1, 0, set()),
        ("a tasting taken back", 0, 0, 0, set()),
        (
            "a bottle without a year",
            1,
            0,
            1,
            {"unknown_vintage", "no_photo", "missing_price", "missing_merchant", "unplaced_bottle"},
        ),
        ("a photo nobody has read", 0, 0, 0, {"unread_photo"}),
        ("a label without a producer", 0, 0, 0, {"missing_producer"}),
        ("labels that are settled", 2, 2, 0, set()),
    ],
)
def test_the_smallest_lakes_build(
    lake: Lake, patched: pytest.MonkeyPatch, only: str, wines: int, notes: int, bottles: int, asked: set[str]
):
    SMALLEST[only](lake)
    built = build(lake, AS_OF)
    counted = [len(built.tables[t]) for t in ("dim_wines", "fct_tasting_notes", "mart_cellar_current")]
    assert counted == [wines, notes, bottles]
    assert {r["kind"] for r in built.tables["mart_review_queue"]} == asked


def photo_of(lake: Lake, name: str, *labels: Row, role: str = "haul_group", **said: Any) -> str:
    """Send a picture of its own for each name. Without labels it is sent again by its number alone."""
    file = io.BytesIO()
    Image.new("RGB", (30, 40), f"#{zlib.crc32(name.encode()) % 2**24:06x}").save(file, "PNG")
    if not labels:
        sha = warehouse._sha256(file.getvalue())
        return cellar.ingest_photo(lake, None, role, photo_sha256=sha, **said)["photo_sha256"]
    read = {"labels": [{"legibility": "clear"} | label for label in labels], "unread_bottles": 0}
    return cellar.ingest_photo(lake, file.getvalue(), role, reading=read, **said)["photo_sha256"]


@dbt
def test_who_made_it_is_asked_until_that_label_is_answered(lake: Lake, patched: pytest.MonkeyPatch):
    def named(name: str) -> Row:
        return {"producer": f"Mas {name}", "cuvee": name}

    def nameless(name: str) -> Row:
        """Of another wine than the named one."""
        return {"cuvee": f"{name}{name}", "vintage": 2015}

    asked, settled = set(), set()
    for name, purpose in (("Alpha", "past"), ("Bravo", "cellar"), ("Charlie", "elsewhere")):
        asked.add(photo_of(lake, name, named(name), nameless(name), purpose=purpose))
    for name, purpose in (("Delta", "past"), ("Echo", "cellar")):
        photo_of(lake, name, named(name), nameless(name), purpose=purpose)
        settled.add(photo_of(lake, name, purpose=purpose, producer_by_label={2: "Mas Essai"}))
    for name, purpose in (("Foxtrot", "looking"), ("Golf", "ordered")):
        other = {"purpose_by_label": {2: purpose}}
        settled.add(photo_of(lake, name, named(name), nameless(name), purpose="past", **other))
    # The front and the back of one bottle in one picture: the back is of the wine that was drunk.
    photo_of(lake, "Hotel", named("Hotel"), {"cuvee": "Hotel", "importer": "Test"}, purpose="past")
    [note] = [n["note_id"] for n in lake.rows("raw_tasting_notes") if n["wine_id"].startswith("mas-hotel")]
    settled.add(photo_of(lake, "Hotel", purpose="past", answers={2: note}))
    # Sent as one of a bottle, all that is on it is of that bottle.
    here = cellar.add_bottle(lake, **named("India"))["bottle_id"]
    of_it = {"role": "back_label", "bottle_id": here, "purpose": "cellar"}
    settled.add(photo_of(lake, "India", named("India"), nameless("India"), **of_it))
    # Read again with the labels the other way round: what was recorded of the first is not of this one.
    photo_of(lake, "Juliett", named("Juliett"), nameless("Juliett"), purpose="past")
    again = {"purpose": "past", "replace_reading": True}
    asked.add(photo_of(lake, "Juliett", nameless("Juliett"), named("Juliett"), **again))
    # Read again, and no wine at all.
    photo_of(lake, "Kilo", named("Kilo"), nameless("Kilo"), purpose="past")
    cider = nameless("Kilo") | {"not_wine": "cider"}
    settled.add(photo_of(lake, "Kilo", named("Kilo"), cider, **again))

    items = build(lake, AS_OF).all("mart_review_queue", kind="missing_producer")
    assert {item["photo_sha256"] for item in items} == asked and len(asked | settled) == 11
    assert all("2015" in item["detail"] and ";" not in item["detail"] for item in items)


@dbt
def test_nobody_is_asked_about_the_photo_of_a_wine_they_said_more_of(lake: Lake, patched: pytest.MonkeyPatch):
    """An app that sends a picture on makes another file of it, which looks like the first one."""

    def sent(name: str, purpose: str, quality: int, **said: Any) -> Row:
        file, wine = io.BytesIO(), {"legibility": "clear", "producer": f"Mas {name}", "vintage": 2019}
        pictures[name].save(file, "JPEG", quality=quality)
        read = {"labels": [wine], "unread_bottles": 0}
        return cellar.ingest_photo(
            lake, file.getvalue(), "front_label", purpose=purpose, reading=read, **said
        )

    grey = Image.linear_gradient("L")
    pictures = {"Alpha": Image.radial_gradient("L"), "Bravo": grey.rotate(90), "Charlie": grey.rotate(270)}
    # Once by hand, and two remarks since.
    cellar.add_past_wines(lake, [{"producer": "Mas Alpha", "vintage": 2019}])
    for quality, words in ((90, "Stony."), (50, "Lovely.")):
        sent("Alpha", "past", quality, tasting={"notes": words})
    # One of two bottles is gone, and what is said now is of that one.
    [gone] = sent("Bravo", "cellar", 90)["bottle_ids"]
    cellar.add_bottle(lake, producer="Mas Bravo", vintage=2019)
    cellar.log_tasting(lake, gone, "consumed")
    assert sent("Bravo", "past", 50, tasting={"notes": "Lovely."}, answers={1: gone})["near_duplicate_of"]
    # Two that were added are asked about.
    sent("Charlie", "cellar", 90)
    twice = sent("Charlie", "cellar", 50, answers={1: "new"})["photo_sha256"]

    items = build(lake, AS_OF).all("mart_review_queue", kind="near_duplicate_photo")
    assert [item["photo_sha256"] for item in items] == [twice]


# What may be known of a bottle. The last place is planted with one grape by its rules, and the vale has its own curve.
KNOWN: dict[str, tuple[Row, ...]] = {
    "place": tuple(
        {"appellation_label": place}
        for place in (
            None,
            "Planet of Nobody",
            "Napa Valley",
            "Alsace Grand Cru",
            "Vale of Test",
            "Mere of Test",
        )
    ),
    "grape": (
        {},
        {"grapes": ["Merlot"]},
        {"grapes": ["Chardonnay"]},
        {"grapes": ["Essaiard"]},
        {"grapes": ["Grenache", "Essaiard"]},
        {"classification": "Meritage"},
    ),
    "colour": tuple({"colour": colour} for colour in (None, *contracts.enum("dim_wines", "colour"))),
    "year": ({"vintage": 2021}, {"is_nv": True}, {"no_year_on_label": True}, {}),
    "peak": ({}, {"peak_start": 2025}, {"peak_end": 2028}, {"peak_start": 2025, "peak_end": 2028}),
    "sparkles": ({}, {"is_sparkling": True}),
}


@dbt
def test_no_bottle_stops_the_others_whatever_is_known_of_it(lake: Lake, patched: pytest.MonkeyPatch):
    """One lake with every combination: the rules of the contracts refuse all tables when one bottle breaks them."""
    said: dict[str, Row] = {}
    for n, facts in enumerate(itertools.product(*KNOWN.values())):
        stated = {k: v for fact in facts for k, v in fact.items() if v is not None}
        said[f"wine-{n}"] = {"producer": f"Mas {n}"} | stated
    lake.append("raw_wine_records", [says(wine, **stated) for wine, stated in said.items()])
    lake.append("raw_bottle_events", [event(wine, "acquired", 0, wine) for wine in said])
    tables = build(lake, AS_OF).tables
    here = {row["wine_id"]: row for row in tables["mart_cellar_current"]}
    offered = {row["wine_id"] for row in tables["mart_drink_now"]}
    assert here.keys() == offered == said.keys()

    asked: dict[str, list[str]] = {wine: [] for wine in said}
    for item in tables["mart_review_queue"]:
        if item["severity"] == "blocks_enrichment":
            asked[item["wine_id"]].append(item["kind"])
    of_the_window = {"unknown_grape", "grape_not_stated", "no_ageing_curve", "missing_peak_year"}
    for wine, stated in said.items():
        about = f"{stated}: {here[wine]['window_source']}, asked {asked[wine]}"
        assert here[wine]["needs_review"] == bool(asked[wine]), about
        assert len(of_the_window & {*asked[wine]}) <= 1, about
        if stated.get("vintage"):
            assert asked[wine] or here[wine]["window_source"] != "none", about
            if stated.get("colour") in {"rose", "orange"} and not stated.get("is_sparkling"):
                assert here[wine]["window_source"] != "none", about
        if not here[wine]["grapes"]:
            assert here[wine]["window_source"] != "grape", about


def test_a_reader_without_tables_is_told_what_to_run(lake: Lake):
    with pytest.raises(warehouse.WarehouseError, match="wine-registry build"):
        warehouse.connect(lake)


@pytest.fixture
def outdated(built_cellar: BuiltCellar, tmp_path: Path) -> Lake:
    """A lake whose tables were built before the contract had one of its columns, and before a build had a folder."""
    lake = Lake(tmp_path / "lake")
    shutil.copytree(built_cellar.copy.root, lake.root, ignore=shutil.ignore_patterns("builds"))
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

    def build(*_: object) -> None:
        with builds.in_use(outdated) as there:
            assert there
            shutil.copyfile(tmp_path / "whole.parquet", there.table("mart_cellar_current"))

    monkeypatch.setattr(warehouse, "_build", build)
    warehouse.ensure_fresh(outdated)
    with warehouse.connect(outdated) as con:
        assert con.execute("SELECT count(drink_by_is_estimate) FROM mart_cellar_current").fetchone() != (0,)


def test_a_second_build_waits_and_then_gives_up(lake: Lake, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(warehouse, "LOCK_SECONDS", 0.2)
    with warehouse._lock(lake), pytest.raises(warehouse.WarehouseError, match="another build"):
        warehouse.build(lake, AS_OF)


def test_a_build_waits_for_the_dbt_of_one_that_was_stopped(
    lake: Lake, patched: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
):
    left: list[subprocess.Popen[str]] = []

    def stopped(command: list[str], pass_fds: tuple[int, ...], **_: Any) -> None:
        wait = [sys.executable, "-c", "input()"]
        left.append(subprocess.Popen(wait, stdin=subprocess.PIPE, text=True, pass_fds=pass_fds))
        raise KeyboardInterrupt

    monkeypatch.setattr(warehouse, "LOCK_SECONDS", 0.2)
    monkeypatch.setattr(warehouse.subprocess, "run", stopped)
    with pytest.raises(KeyboardInterrupt):
        warehouse.build(lake, AS_OF)
    with pytest.raises(warehouse.WarehouseError, match="another build"):
        warehouse.build(lake, AS_OF)
    left[0].communicate("\n")
    with pytest.raises(KeyboardInterrupt):  # its turn has come
        warehouse.build(lake, AS_OF)
    left[1].communicate("\n")


def test_a_dbt_that_ends_without_a_word_is_reported_with_its_log(
    lake: Lake, patched: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
):
    silent = subprocess.CompletedProcess([], 2, stdout="")
    monkeypatch.setattr(warehouse.subprocess, "run", lambda *_, **__: silent)
    with pytest.raises(warehouse.WarehouseError, match="code 2 and gave no reason.*dbt.log"):
        warehouse.build(lake, AS_OF)


def test_a_wrong_profile_is_reported_as_a_build_that_failed(lake: Lake):
    (lake.root / "profile.yaml").write_text("liking_treshold: 8\n")
    with pytest.raises(warehouse.WarehouseError, match="liking_treshold"):
        warehouse.build(lake, AS_OF)


def test_a_damaged_outside_file_is_reported_as_a_build_that_failed(lake: Lake):
    [register] = stored.entry("eambrosia_pdo")["source"]["files"].values()
    line = {"record_id": "1", "source": "eambrosia_pdo", "sha256": register["sha256"], "url": register["url"]}
    line |= {"size": 7, "licence": "cc-by-4.0", "version": "2", "recorded_at": NOW}
    lake.append("raw_outside_files", [line])
    (kept := lake.root / "raw/outside" / register["sha256"]).parent.mkdir()
    kept.write_bytes(b"damaged")
    with pytest.raises(warehouse.WarehouseError, match="could not be prepared: damaged: raw/outside/"):
        warehouse.build(lake, AS_OF)


def test_names_are_normalised_alike_in_python_and_in_sql(tmp_path: Path, lake: Lake, rendered: Rendered):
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


# What a review states of its own wine, a red grape called Oskin.
REVIEWED = {
    "This is a brisk, chalky dry rosé grown on a slope.": "rose",
    "A bright, dry rose\u0301.": "rose",
    "Pale and quick. It's an easygoing Rosato": "rose",
    "“Ember” on a jug means a light rosé.": "rose",
    "Served cold, this copper rosato tastes of plums.": "rose",
    "Here is a still white Oskin, tasting of pear.": "white",
    "A sparkler of the plains. A Blanc de Noirs pressed from Oskin, it has bite.": "white",
    "Oskin, vinified as a white wine behind the barn.": "white",
    "This is a rosé, not a white wine.": "rose",
    "This no-frills white wine has bite.": "white",
    # Another wine, a comparison, a shade, or a flower.
    "This jug sits well with the rosé upstairs.": None,
    "Like its rosé twin, the jug is square.": None,
    "This jug, and its rosé twin, are sold out.": None,
    "This jug is almost a rosé.": None,
    "This jug isn't a rosé.": None,
    "This is not rosé at all.": None,
    "This is no rosé: it is black and tannic.": None,
    "This was never rosé.": None,
    "This isn't quite rosé.": None,
    "This jug pours unlike any rosé.": None,
    "A blend halfway between rosé and red.": None,
    "A rosé-coloured red. This rosé hue is lovely. This rosé tint fades.": None,
    "This has a rose scent and some white pepper.": None,
    "A jug for white wine lovers, sold by this white wine producer.": None,
    "This has a chalky core, square tannins and more bite than any other rosé.": None,
    "There is a rosé hiding in this jug.": None,
    # Said of the next sentence's wine, or after the text has called this one red.
    "This is a dark red. Rosé is what the house is known for.": None,
    "This is tannic; rosé is made next door.": None,
    "This red, beside any rosé, is black.": None,
    "This jug is one rosé fans adore.": None,
    "This saw white wine barrels for a year.": None,
    "This jug is a red wine.": None,
}


def _colours_of_reviews(rendered: Rendered, reviews: list[str], variety: str) -> dict[str, str]:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE corpus AS SELECT t AS reference_id, t AS note_text, $variety AS variety"
        " FROM (SELECT unnest($reviews::VARCHAR[]) AS t)",
        {"reviews": reviews, "variety": variety},
    )
    return {row["reference_id"]: row["colour"] for row in made(con, rendered, "int_review_colours")}


def test_a_review_only_states_the_colour_of_its_own_wine(rendered: Rendered):
    got = _colours_of_reviews(rendered, list(REVIEWED), "Oskin")
    assert got == {review: colour for review, colour in REVIEWED.items() if colour}


def test_a_white_zinfandel_is_a_rose_in_a_review_as_in_a_title(rendered: Rendered):
    titles = settings.ontology("colour_words")["titles"]["rose"]
    for grape in ("Zinfandel", "Merlot"):
        assert f"white {grape.lower()}" in titles
        review = f"This white {grape} is sweet and pink."
        assert _colours_of_reviews(rendered, [review], grape) == {review: "rose"}


def test_the_names_of_storage_units_are_compared_alike_in_python_and_in_sql(rendered: Rendered):
    letters = [
        f"a{chr(n)}b" for n in range(32, 0x323B0) if unicodedata.category(chr(n)) not in ("Cn", "Cs", "Co")
    ]
    texts = ["ΟΙΝΟΣ", "Οίνος", "Old  BÉSS!", "_a_", "सोमा", *letters]
    sql = rendered("{{ name_key('t') }}").strip()
    got = duckdb.execute(f"SELECT t, trim({sql}) FROM (SELECT unnest(?::VARCHAR[]) AS t)", [texts]).fetchall()
    assert [(t, k) for t, k in got if wines.key(t) != k] == []
    assert wines.key("ΟΙΝΟΣ") == wines.key("Οίνος")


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


def test_a_label_names_the_same_place_in_python_and_in_sql(tmp_path: Path, lake: Lake, rendered: Rendered):
    """Every name of the ontology as a label, with cuvées that state a tier, a climat, an ageing word or nothing."""
    stage_ontology(lake, tmp_path)
    con = duckdb.connect()
    for table in ("ontology_names", "ontology_label_words", "ontology_grape_names", "taxonomy_negation"):
        con.execute(f"CREATE TABLE {table} AS FROM read_parquet('{tmp_path}/{table}.parquet')")
    names = [n for (n,) in con.execute("SELECT name_norm FROM ontology_names ORDER BY name_norm").fetchall()]
    cuvees = [None, "Premier Cru", "Foo Grand Cru", "Riserva Foo", "Grand Cru Foo 1er Cru", *names[::7]]
    pairs = [(label, cuvee) for label, cuvee, _ in LABELS]
    pairs += list(zip(names, itertools.cycle(cuvees), strict=False))
    # A climat behind the place it lies in, with its tier.
    pairs += [(a, f"{b} Premier Cru") for n in names for a, _, b in [n.partition(" ")] if b]
    con.execute("CREATE TABLE int_wine_facts (wine_id VARCHAR, appellation_label VARCHAR, cuvee VARCHAR)")
    con.execute(
        "INSERT INTO int_wine_facts SELECT unnest(range(len($1))), unnest($1), unnest($2)",
        [[label for label, _ in pairs], [cuvee for _, cuvee in pairs]],
    )
    found = made(
        con,
        rendered,
        *("int_listed_words", "int_word_lists", "int_label_readings", "int_label_names", "int_label_places"),
        "int_wine_appellations",
    )
    got = {int(row["wine_id"]): row["appellation_id"] for row in found}
    assert [got.get(i) for i in range(len(LABELS))] == [node for *_, node in LABELS]
    for i, pair in enumerate(pairs):
        assert got.get(i) == ontology.resolve(*pair), pair


def test_the_grapes_of_a_wine_are_put_together_alike_in_python_and_in_sql(
    tmp_path: Path, lake: Lake, rendered: Rendered
):
    stage_ontology(lake, tmp_path)
    nothing = dict.fromkeys(contracts.load("raw_wine_records").columns)
    lines = [nothing | says(wine, **made_of) for wine, (made_of, _, _) in SHARES.items()]
    lines += [nothing | says(wine, source, 5, **said) for wine, (source, said) in SAID_TOO.items()]
    con = duckdb.connect()
    for table in ("ontology_grape_names", "ontology_cut_grape_names", "statement_sources"):
        con.execute(f"CREATE TABLE {table} AS FROM read_parquet('{tmp_path}/{table}.parquet')")
    for table in ("raw_wine_records", "raw_bottle_events", "raw_tasting_notes", "raw_web_facts"):
        types = ", ".join(f'"{name}" {kind}' for name, kind in contracts.load(table).columns.items())
        con.execute(f"CREATE TABLE {table} ({types})")
    con.execute("CREATE TABLE int_bottle_events AS FROM raw_bottle_events")
    con.executemany(
        f"INSERT INTO raw_wine_records VALUES ({', '.join('?' * len(nothing))})",
        [[*r.values()] for r in lines],
    )
    claims = made(
        con,
        rendered,
        *("int_mistaken_bottles", "int_wine_mentions", "int_mistaken_wines"),
        *("int_grape_lists", "int_grapes_written", "int_grape_names", "int_grape_spellings"),
        *("int_wine_statements", "int_wine_statement_grapes", "int_wine_statement_blends"),
        *("int_wine_blend_lines", "int_wine_blend_choices", "int_wine_blend_grapes", "int_wine_blends"),
        *("int_stated_claims", "int_wine_lines", "int_wines_on_record", "int_wine_claims"),
    )
    want = {wine: (told["grapes"], told.get("grape_shares")) for wine, told in wines.merged(lines).items()}
    assert {row["wine_id"]: (row["grapes"], row["grape_shares"]) for row in claims} == want


def styled(rendered: Rendered, lake: Lake, folder: Path, styles: list[Row], *wines: Row) -> dict[str, Row]:
    """What int_wine_styles makes of still white wines, each given by what is known of it."""
    stage_ontology(lake, folder)
    add(folder / "ontology_styles.parquet", styles)
    add(folder / "ontology_implied_grapes.parquet", IMPLIED)
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE int_wine_traits (wine_id VARCHAR, appellation_id VARCHAR, colour VARCHAR DEFAULT 'white',"
        " grapes VARCHAR[] DEFAULT [], grapes_basis VARCHAR DEFAULT 'appellation', label_blend VARCHAR,"
        " unknown_grapes VARCHAR[] DEFAULT [], told_sparkling BOOLEAN, is_sparkling BOOLEAN DEFAULT false);"
        # What it is made of is another test's.
        "CREATE TABLE int_wine_grapes (wine_id VARCHAR,"
        " stated STRUCT(grape_id VARCHAR, name VARCHAR, share DOUBLE, place INTEGER)[])"
    )
    for wine in wines:
        con.execute(
            f"INSERT INTO int_wine_traits ({', '.join(wine)}) VALUES ({', '.join('?' * len(wine))})",
            list(wine.values()),
        )
    for table in ("ontology_styles", "ontology_implied_grapes", "ontology_made_as", "ontology_serving"):
        con.execute(f"CREATE TABLE {table} AS FROM read_parquet('{folder}/{table}.parquet')")
    found = made(
        con,
        rendered,
        *(
            "int_styles",
            "int_wine_place_styles",
            "int_grape_hints",
            "int_grape_hints_stated",
            "int_grape_candidates",
        ),
        *("int_wine_grape_styles", "int_speaking_grapes", "int_wine_styles"),
    )
    return {row["wine_id"]: row for row in found}


def test_a_grape_says_nothing_about_a_place_that_makes_another_kind_of_wine(
    tmp_path: Path, lake: Lake, rendered: Rendered
):
    cask = {"scope": "appellation", "scope_id": "tl-cask", "colour": "white", "unlike_grape": True}
    stated = {"grapes": ["testone"], "grapes_basis": "stated"}
    found = styled(
        rendered,
        lake,
        tmp_path,
        [*STYLES, cask],
        {"wine_id": "plain", "appellation_id": "tl-other"} | stated,
        {"wine_id": "cask", "appellation_id": "tl-cask"} | stated,
    )
    assert (found["plain"]["structure_basis"], found["plain"]["curve"]) == ("grape", [1, 2, 3, 5])
    # What is told of a wine, without the columns that lead there.
    told = ("wine_id", *AXES, "decant_minutes", "glass", "text_sha", "structure_basis")
    told += ("place_has_a_curve", "curve_source", "curve", "whose_years", "lacks_grape")
    told += ("serve_temp_min_c", "serve_temp_max_c", "serve_temp_basis")
    # Not even the serving temperature of its colour, and no grape is asked for: it would not help.
    assert {k: v for k in told if (v := found["cask"][k]) is not None} == {
        "wine_id": "cask",
        "place_has_a_curve": False,
        "lacks_grape": False,
    }


def test_the_main_grape_of_the_place_adds_nothing_to_a_blend_the_label_names(
    tmp_path: Path, lake: Lake, rendered: Rendered
):
    found = styled(
        rendered,
        lake,
        tmp_path,
        STYLES,
        {"wine_id": "untold", "appellation_id": "tl-mere"},
        {"wine_id": "blend", "appellation_id": "tl-mere", "label_blend": "testblend"},
        {"wine_id": "blend-of-red", "appellation_id": "tl-mere", "label_blend": "testtwo"},
    )
    assert (found["untold"]["curve_source"], found["untold"]["curve"]) == ("appellation", [1, 2, 3, 5])
    # No ageing curve of that blend is known.
    assert (found["blend"]["structure_basis"], found["blend"]["curve"]) == ("label", None)
    # This one is never white, as the wine is: still not a matter for the grape of the place.
    assert (found["blend-of-red"]["structure_basis"], found["blend-of-red"]["curve"]) == (None, None)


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
    "Far from crisp; too soft to be racy.",
    "little more than crisp, more round than crisp",
    "short on acidity, low on oak",
    "It could do with a little more acidity.",
    "The acidity fades",
    "lacking fruit and freshness, it misses real acidity",
    "The acidity isn't all that high, the tannins are quite soft",
    "There is no. Oak comes later.",  # where a sentence ends makes no difference
    "no oak, no oak driven finish; oak",
]


def test_a_text_moves_the_axes_alike_in_python_and_in_sql(tmp_path: Path, lake: Lake, rendered: Rendered):
    """Every term of the taxonomy alone, next to every kind of neighbour, denied, and written in awkward ways."""
    stage_ontology(lake, tmp_path)
    con = duckdb.connect()
    for table in (
        "taxonomy_terms",
        "taxonomy_words",
        "taxonomy_negation",
        "ontology_label_words",
        "ontology_grape_names",
    ):
        con.execute(f"CREATE TABLE {table} AS FROM read_parquet('{tmp_path}/{table}.parquet')")
    terms = [term for (term,) in con.execute("SELECT term FROM taxonomy_terms ORDER BY term").fetchall()]
    texts = [*terms, *(f"{a} {b}" for a, b in zip(terms, terms[1:] + terms[:1], strict=True))]
    texts += [f"{t.replace(' ', '-').upper()}, not {t}!" for t in terms] + [
        " ".join(terms),
        "Crème brûlée, 2 oz.",
    ]
    negation = settings.ontology("tasting_taxonomy")["negation"]
    texts += [f"{word} {term}" for word in negation["negating"] for term in terms]
    texts += [
        f"not {word} {term}"
        for word, term in zip(itertools.cycle(negation["passed_over"]), terms, strict=False)
    ]
    texts += [f"{word} crisp" for word in negation["passed_over"]] + negation["passed_over"]
    texts += DENIED
    con.execute("CREATE TABLE notes_in AS SELECT unnest(?::VARCHAR[]) AS note_text", [texts])
    con.execute("CREATE TABLE corpus AS SELECT note_text AS reference_id, note_text FROM notes_in")
    models = (
        "int_tasting_terms",
        "int_listed_words",
        "int_word_lists",
        "int_review_texts",
        "int_reference_terms",
        "int_reference_moves",
        "int_reference_words",
    )
    moved = {row["reference_id"]: row for row in made(con, rendered, *models)}
    for text in texts:
        got = {a: min(5, max(0, 2.5 + (moved[text][a] if text in moved else 0))) for a in ontology.axes()}
        assert got == pytest.approx({a: ontology.text_axes(text).get(a, 2.5) for a in ontology.axes()}), text
