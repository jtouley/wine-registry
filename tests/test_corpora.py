"""The outside wines: one shape for every corpus, and rules that tell a file which is not as it was."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from conftest import in_table, publish

from wine_registry import contracts, settings, warehouse
from wine_registry.dbt_run import Dbt, DbtFailed
from wine_registry.enrichment import corpora, outside
from wine_registry.lake import Lake

Row = dict[str, Any]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@contextmanager
def dbt(folder: Path) -> Iterator[Dbt]:
    """dbt as a build has it."""
    (folder / "staged").mkdir(parents=True, exist_ok=True)
    with (folder / "lock").open("w") as lock:
        yield Dbt(folder, warehouse._variables(Lake(folder), date(2026, 6, 1)), lock.fileno())


# A row of each source with nothing wrong about it, as its publisher writes one.
REVIEW: Row = {
    "title": "Mas Inventé 2014 Vieilles Vignes Gamay (Val Clair)",
    "winery": "Mas Inventé",
    "designation": "Vieilles Vignes",
    "variety": "Gamay",
    "country": "Testland",
    "province": "Testshire",
    "region_1": "Val Clair",
    "region_2": "Val",
    "description": "Bright cherry.",
    "price": 18.0,
    "points": 90,
}
XWINE: Row = {
    "WineID": 1,
    "WineName": "Cuvée Une",
    "Type": "Red",
    "Elaborate": "Varietal/100%",
    "Grapes": "['Gamay']",
    "Harmonize": "['Pizza']",
    "ABV": "12.5",
    "Body": "Full-bodied",
    "Acidity": "High",
    "Code": "TL",
    "Country": "Testland",
    "RegionID": 7,
    "RegionName": "Val Clair",
    "WineryID": 8,
    "WineryName": "Mas Inventé",
    "Website": "http://www.example.org",
    "Vintages": "[2014, 2013]",
}
COUNTED: Row = {"WineID": 1, "Rating": "4.5", "ratings": 21_013_536}
PROTECTED: Row = {
    "Country": "FR",
    "PDOid": "PDO-FR-A9999",
    "PDOnam": "Val Clair",
    "Registration": "1973-09-18",
    "WineNam": "Val Clair",
    "Color": "Red",
    "Category": "Wine",
    "Main_var": "Gamay N",
    "Second_var": "na",
    "Max_yield_hl": "8,1",
    "Max_yield_kg": "4000",
    "Min_density": "na",
    "Info": "https://example.org/1",
}


# --- one shape ------------------------------------------------------------------------------------------------------


REVIEWS = [
    # Seen twice, once by the older collection, which has no titles.
    REVIEW | {"winery": "Twice", "title": None, "price": None},
    REVIEW | {"winery": "Twice", "title": "Twice 2014 Gamay (Val Clair)"},
    REVIEW
    | {"winery": "Untidy", "title": None, "designation": "Vieilles\x1b Vignes"}
    | {"description": " Red\n\x07 fruit. "},
]
VINTAGES = [
    ("Mas Inventé", "Mas Inventé 2009 Block 1910 Gamay", 2009),
    ("Mas Inventé", "Mas Inventé NV Cuvée 1935 Gamay", None),
    ("Mas Inventé", "Mas Inventé Cuvée 1935 Gamay", None),
    ("Cave 1912", "Cave 1912 2011 Gamay", 2011),
    ("Cave 1912", "Cave 1912 Gamay", None),
    ("Mas Inventé", "Mas Inventé 20145 Gamay", None),
]
REVIEWS += [REVIEW | {"winery": w, "title": t, "designation": t} for w, t, _ in VINTAGES]

XWINES = [
    XWINE,
    XWINE | {"WineID": 2, "WineName": "Bulles", "Type": "Sparkling"},
    XWINE
    | {"WineID": 3, "WineName": "Cuvée Trois", "Type": "White", "ABV": "0.0"}
    | {"Elaborate": "Assemblage/Blend", "Grapes": "['Sauvignon', 'Sémillon']"},
    XWINE
    | {"WineID": 4, "WineName": "Cuvée Quatre"}
    | {"Elaborate": "Assemblage/Bordeaux Red Blend", "Grapes": "['Merlot', 'Malbec']"},
    XWINE | {"WineID": 5, "WineName": "Mas Inventé Rosato", "Type": "Rosé"} | {"Grapes": '["Nero d\'Avola"]'},
    XWINE | {"WineID": 6},  # 1 again, with fewer ratings
]
RATINGS = [{"WineID": 1, "UserID": user, "Rating": rating} for user, rating in enumerate([4.5, 4.5, 3.0])]
RATINGS += [{"WineID": 6, "UserID": 1, "Rating": 5.0}]


def vivino(id_: int, vintage: int | None, **fields: Any) -> Row:
    base = {"vivino_key": f"{id_}:{vintage or 'all'}", "vivino_wine_id": id_, "vintage": vintage}
    more = {"name": "Val Clair", "producer": "Mas Inventé", "wine_type": "red", "grapes": ["Gamay"]}
    return base | more | {"foods": [], "fetched_at": datetime(2026, 1, 1)} | fields


VIVINO = [
    vivino(1, 2020, wine_id="mas-invente-2020"),
    vivino(1, None),
    vivino(2, None),
    vivino(2, 2021, flavour_text="cherry", acidity=4.0, body=2.0, tannin=1.5, price_usd=20.0),
    vivino(3, 2022, wine_type="sparkling"),
    vivino(4, 2022, grapes=["Merlot", "Malbec"]),
]


def write_vivino(folder: Path, rows: list[Row]) -> None:
    columns = contracts.load("dim_vivino_wines").columns
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE t ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        for row in rows:
            con.execute(f"INSERT INTO t VALUES ({', '.join('?' * len(columns))})", [*map(row.get, columns)])
        con.execute(f"COPY t TO '{folder / 'vivino_wines.parquet'}' (FORMAT parquet)")


@pytest.fixture(scope="module")
def staged(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A corpus of three sources. The register is not here, and gives no wine when it is."""
    root = tmp_path_factory.mktemp("corpus")
    lake = Lake(root / "lake")
    lake.root.mkdir()
    with pytest.MonkeyPatch.context() as patch, dbt(root / "build") as run:
        publish(lake, patch, "winemag", train=REVIEWS[:2], test=REVIEWS[2:4], validation=REVIEWS[4:])
        publish(lake, patch, "xwines", wines=XWINES, ratings=RATINGS)
        write_vivino(run.folder / "staged", VIVINO)
        corpora.stage(lake, run.folder / "staged", run)
        yield run.folder / "staged"


@pytest.fixture(scope="module")
def of(staged: Path) -> Callable[[str], list[Row]]:
    """The wines of one corpus."""
    wines = duckdb.sql(f"FROM '{staged / 'corpus.parquet'}'").to_arrow_table().to_pylist()
    return lambda corpus: [w for w in wines if w["corpus"] == corpus]


@pytest.mark.dbt
def test_a_review_seen_twice_is_one_wine_and_the_title_wins(of: Callable[[str], list[Row]]) -> None:
    (wine,) = [w for w in of("winemag") if w["producer"] == "Twice"]
    assert wine["title"] == "Twice 2014 Gamay (Val Clair)"
    assert (wine["vintage"], wine["price_usd"], wine["rating"]) == (2014, 18.0, 90)
    assert (wine["appellation_label"], wine["region"]) == ("Val Clair", "Testshire")
    assert wine["text_sha"] == sha(b"Bright cherry.")
    assert wine["reference_id"].startswith("winemag:")
    assert [wine[c] for c in ("acidity", "body", "tannin", "abv", "colour")] == [None] * 5


@pytest.mark.dbt
def test_only_a_year_right_after_the_winery_is_a_vintage(of: Callable[[str], list[Row]]) -> None:
    found = {w["title"]: w["vintage"] for w in of("winemag")}
    assert [found[title] for _, title, _ in VINTAGES] == [vintage for *_, vintage in VINTAGES]


@pytest.mark.dbt
def test_a_missing_title_is_built_from_the_fields_and_text_is_tidied(of: Callable[[str], list[Row]]) -> None:
    (wine,) = [w for w in of("winemag") if w["producer"] == "Untidy"]
    assert wine["title"] == "Untidy Vieilles Vignes Gamay (Val Clair)" and wine["vintage"] is None
    assert wine["note_text"] == "Red fruit."
    assert wine["text_sha"] == sha(b"Red fruit."), "the hash is that of the text that is embedded"


@pytest.mark.dbt
def test_xwines_keeps_still_wines_names_blends_and_leaves_the_style_labels_out(
    of: Callable[[str], list[Row]],
) -> None:
    wines = {w["reference_id"]: w for w in of("xwines")}
    assert list(wines) == ["xwines:1", "xwines:3", "xwines:4", "xwines:5"], "6 is 1 again, with fewer ratings"
    assert [w["variety"] for w in wines.values()] == [
        "Gamay",
        "White Blend",
        "Bordeaux Red Blend",
        "Nero d'Avola",
    ]
    assert [w["colour"] for w in wines.values()] == ["red", "white", "red", "rose"]
    assert [w["rating"] for w in wines.values()] == [4.0, None, None, None], "the average of what was given"
    assert wines["xwines:1"]["title"] == "Mas Inventé Cuvée Une"
    assert wines["xwines:5"]["title"] == "Mas Inventé Rosato", "the winery is not said twice"
    assert (wines["xwines:1"]["abv"], wines["xwines:3"]["abv"]) == (12.5, None)
    for wine in wines.values():
        assert [wine[c] for c in ("acidity", "body", "tannin", "note_text", "text_sha")] == [None] * 5


@pytest.mark.dbt
def test_vivino_candidates_leave_out_every_vintage_of_a_cellar_wine(of: Callable[[str], list[Row]]) -> None:
    wines = {w["reference_id"]: w for w in of("vivino")}
    assert list(wines) == ["vivino:2:2021", "vivino:4:2022"], "one row a wine, the one that says most"
    best = wines["vivino:2:2021"]
    assert (best["title"], best["variety"], best["colour"]) == ("Mas Inventé Val Clair 2021", "Gamay", "red")
    assert (best["acidity"], best["body"], best["tannin"]) == (4.0, 2.0, 1.5)
    assert best["text_sha"] == sha(b"cherry")
    assert wines["vivino:4:2022"]["variety"] == "Red Blend"


def test_with_nothing_fetched_the_file_is_there_and_empty(lake: Lake, tmp_path: Path) -> None:
    write_vivino(tmp_path, [])
    corpora.stage(lake, tmp_path, Dbt(tmp_path, {}, 0))
    made = pq.read_table(tmp_path / "corpus.parquet")
    assert made.column_names == [*contracts.load(corpora.CORPUS).columns] and made.num_rows == 0
    assert corpora.failed_checks(tmp_path) == []


# --- rules that can fail --------------------------------------------------------------------------------------------


def rules() -> set[str]:
    """The rules that the contracts of the outside sources state, by the name of their tests, but for two.

    A key that is there twice stops the build, see below. That staging has as many rows as the file is no rule about the
    file: it catches a mistake of the generator."""
    found = set()
    for path in (settings.CONTRACTS / "outside").glob("*.yaml"):
        document = settings.read_yaml(path)
        [table] = document["schema"]
        stated = [*table["quality"], *(q for p in table["properties"] for q in p.get("quality", []))]
        found |= {f"{document['id']}_{rule['id']}" for rule in stated if rule["id"] != "rows_raw_to_staging"}
        found |= {
            f"stg_{document['id']}_{p['name']}_not_null" for p in table["properties"] if p.get("required")
        }
        found.add(f"{document['id']}_values_are_read")
    return found


def broken(folder: Path, **files: list[Row]) -> set[str]:
    """The rules that these files of the publishers break."""
    here = {}
    folder.mkdir()
    for contract, rows in files.items():
        table, path = in_table(rows, contract), folder / f"{contract}.parquet"
        pq.write_table(pa.table({c: table[c].cast(pa.string()) for c in table.column_names}), path)
        here[contract] = outside.Records(
            path, "0123456789ab", (sha(contract.encode()),), datetime(2026, 1, 1)
        )
    with dbt(folder / "build") as run:
        write_vivino(run.folder / "staged", [])
        (work := run.folder / "outside_work").mkdir()
        failed = corpora._transform(work, here, run)
    return {name for sentence in failed for name in re.findall(r"failed, (\w+)\.", sentence)}


@pytest.mark.dbt
def test_files_with_nothing_wrong_break_no_rule(tmp_path: Path) -> None:
    found = broken(
        tmp_path / "sound",
        winemag=[REVIEW, REVIEW],
        xwines=[XWINE],
        xwines_ratings=[COUNTED],
        eambrosia_pdo=[PROTECTED | {"Second_var": "Aligoté B", "Min_density": "3000"}],
    )
    assert found == set()


@pytest.mark.dbt
def test_every_rule_fails_on_a_file_that_breaks_it(tmp_path: Path) -> None:
    wrong = broken(
        tmp_path / "wrong",
        winemag=[REVIEW, REVIEW | {"points": 101}, REVIEW | {"price": 0.0}, {"variety": "Gamay"}],
        xwines=[
            XWINE | {"ABV": "125"},
            XWINE | {"WineID": 2, "Type": "Rose"},
            XWINE | {"WineID": 3, "Elaborate": "Gamay"},
            XWINE | {"WineID": 4, "Grapes": "Gamay"},
            {},
        ],
        xwines_ratings=[COUNTED, COUNTED | {"Rating": "4.2"}, COUNTED | {"Rating": "5.0", "ratings": 0}, {}],
        eambrosia_pdo=[
            PROTECTED,
            PROTECTED | {"PDOnam": "Another name"},
            PROTECTED | {"Country": "ES", "PDOid": "PDO-ES-A0001"},
            PROTECTED | {"Color": "Rose"},
            {},
        ],
    )
    missing = broken(
        tmp_path / "missing",
        winemag=[],
        xwines=[XWINE | {"ABV": "strong"}],
        xwines_ratings=[COUNTED],
        eambrosia_pdo=[PROTECTED | {"Main_var": "na"}],
    )
    assert rules() - wrong - missing == set(), "a rule that nothing here breaks"
    present = {name for name in rules() if name.endswith("_present")}
    assert present and not present & wrong and present <= missing
    assert {"winemag_has_rows", "xwines_values_are_read"} <= missing


@pytest.mark.dbt
def test_a_wine_that_is_there_twice_or_a_rule_with_nothing_to_judge_stops_the_build(tmp_path: Path) -> None:
    """The tables would be wrong and not only poorer: the number of a wine stands for one wine everywhere after."""
    files = {"xwines": [XWINE, XWINE], "xwines_ratings": [COUNTED, COUNTED], "eambrosia_pdo": []}
    with pytest.raises(DbtFailed) as told:
        broken(tmp_path / "twice", **files)
    for rule in (
        "stg_xwines_one_row_per_wine_id",
        "stg_xwines_ratings_one_row_per_wine_id_rating",
        "eambrosia_pdo_colours_known",
    ):
        assert rule in str(told.value)


@pytest.mark.dbt
def test_a_failed_rule_is_told_and_takes_no_wine_away(staged: Path, of: Callable[[str], list[Row]]) -> None:
    (said,) = corpora.failed_checks(staged)
    assert "xwines_ratings_every_rating_counted" in said and "21,013,536" in said, "these files are smaller"
    assert len(of("xwines")) == 4
