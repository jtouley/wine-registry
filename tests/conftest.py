"""Shared fixtures. Every wine, price and note in the tests is invented."""

from __future__ import annotations

import hashlib
import importlib.util
import itertools
import json
import shutil
import socket
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import httpx2
import jinja2
import pytest
import yaml
from huggingface_hub.errors import RemoteEntryNotFoundError
from PIL import Image

from wine_registry import contracts, finished, ontology, renewal, settings, warehouse
from wine_registry import lake as lake_module
from wine_registry.enrichment import embeddings, openfoodfacts, outside
from wine_registry.ingest import cellar
from wine_registry.ingest.change import NEVER_HERE
from wine_registry.lake import Lake
from wine_registry.recs import AXES

Tables = Callable[..., duckdb.DuckDBPyConnection]


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test reaches another computer, not even through a proxy on this one. One that tries fails, also when the code
    under test makes nothing of the error."""
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    look_up, tried = socket.getaddrinfo, []

    def here_only(host: Any, *args: Any, **options: Any) -> Any:
        if host not in (None, "127.0.0.1", "::1", "localhost"):
            tried.append(host)
            raise OSError(f"a test tried to reach {host}")
        return look_up(host, *args, **options)

    monkeypatch.setattr(socket, "getaddrinfo", here_only)
    yield
    assert not tried, "a test tried to reach another computer"


@pytest.fixture
def no_lookups(monkeypatch: pytest.MonkeyPatch) -> None:
    """A barcode that nobody knows."""
    monkeypatch.setattr(openfoodfacts, "lookup", lambda code: None)


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lake:
    """An empty lake in a temporary folder, with no remote."""
    root = tmp_path / "lake"
    root.mkdir()
    monkeypatch.setenv("WINE_REGISTRY_LAKE", str(root))
    monkeypatch.delenv("WINE_REGISTRY_AS_OF", raising=False)
    return Lake(root)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Set the time, as in "2026-10-01T21:30", where the owner lives: in the evening it is the next day in UTC."""
    zone = "America/New_York"
    monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", zone)

    def at(text: str) -> None:
        there = datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone))
        now = there.astimezone(UTC).replace(tzinfo=None)
        ticks = itertools.count()  # no two lines at one moment
        monkeypatch.setattr(settings, "utcnow", lambda: now + timedelta(microseconds=next(ticks)))

    return at


@pytest.fixture(params=["HF_TOKEN", "a saved login"])
def signed_in(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The owner's Hugging Face key, in either of the places where its client looks, with a line end after it."""
    key, login = "hf_invented", tmp_path / "token"
    monkeypatch.setattr("huggingface_hub.constants.HF_TOKEN_PATH", str(login))
    monkeypatch.setattr("huggingface_hub.constants.HF_STORED_TOKENS_PATH", str(tmp_path / "stored_tokens"))
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    if request.param == "HF_TOKEN":
        monkeypatch.setenv("HF_TOKEN", f"{key}\n")
    else:
        login.write_text(f"{key}\n")
    return key


@pytest.fixture
def no_text_model(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A computer without the text model, whatever is in the cache of this one: a build would go and get it."""

    def missing(offline: bool) -> None:
        raise FileNotFoundError("no model")

    monkeypatch.setattr(embeddings, "_snapshot", missing)
    embeddings._model.cache_clear()
    yield
    embeddings._model.cache_clear()


@pytest.fixture
def script() -> Callable[[str], ModuleType]:
    """Load a file of scripts/ by its name: that folder is not a package."""

    def load(name: str) -> ModuleType:
        spec = importlib.util.spec_from_file_location(name, settings.ROOT / "scripts" / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return load


@pytest.fixture
def rendered() -> Callable[[str], str]:
    """The SQL of a model or macro, reading tables of the same names as the models and staged files."""
    variables = {
        "name_steps": settings.ontology("name_normalisation")["steps"],
        "same_wine_without": settings.config("search")["same_wine_without"],
        "review_colours": settings.ontology("colour_words")["reviews"],
        "main_grape_from": settings.ontology("grapes")["main_grape_from"],
        "sources": list(contracts.enum("raw_wine_records", "source")),
        "taste_steps": settings.ontology("tasting_taxonomy")["negation"]["steps"],
        "web_facts": settings.config("web_facts"),
    }
    names = {"ref": str, "staged": str, "axes": lambda: list(ontology.axes()), "var": variables.__getitem__}

    def render(sql: str) -> str:
        macros = (settings.DBT / "macros" / "text.sql").read_text()
        # An HTML file would be escaped. This is SQL from a string, in which a < has to stay one.
        of_sql = jinja2.Environment(
            autoescape=jinja2.select_autoescape(default_for_string=False, default=False)
        )
        return of_sql.from_string(macros + sql).render(names)

    return render


@pytest.fixture
def tables() -> Tables:
    """Build an in-memory database holding every mart, empty but for the rows given.

    `tables(dim_wines=[{...}])`: a column left out is null, whatever its contract says, so a test states only what
    it is about.
    """

    def build(**rows: list[Mapping[str, Any]]) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        for name in contracts.names("mart"):
            columns = contracts.load(name).columns
            con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in columns.items())})")
            for row in rows.pop(name, []):
                marks = ", ".join(f"CAST(? AS {columns[c]})" for c in row)
                con.execute(f"INSERT INTO {name} ({', '.join(row)}) VALUES ({marks})", list(row.values()))
        assert not rows, f"not marts: {list(rows)}"
        return con

    return build


def export(
    lake: Lake,
    tables: Tables,
    *bottles: str,
    shops: Iterable[Mapping[str, Any]] = (),
    others: Mapping[str, Any] | None = None,
    **manifest: Any,
) -> None:
    """What a build leaves behind: tables with these bottles in the cellar, made of the lines that are there now. `others`
    are the rows of other tables."""
    here = [{"bottle_id": b, "display_name": b} for b in bottles]
    con = tables(mart_cellar_current=here, dim_wine_shops=[*shops], **(others or {}))
    (lake.root / "manifest.json").unlink(missing_ok=True)
    (lake.root / "warehouse").mkdir(exist_ok=True)
    known = {}
    for name in contracts.names("mart"):
        path = lake.root / "warehouse" / f"{name}.parquet"
        con.sql(f"SELECT * FROM {name}").write_parquet(f"{path}.new")
        Path(f"{path}.new").replace(path)
        known[name] = {"rows": 1, "sha256": warehouse.file_sha256(path)}
    about = {
        "as_of": settings.today().isoformat(),
        "built_at": settings.utcnow().isoformat(),
        "raw_sha256": lake.fingerprint(),
        "raw_files": [*lake.sources()],
        "definitions_sha256": warehouse.definitions(lake),
        "tables": known,
    }
    (lake.root / "manifest.json").write_text(json.dumps(about | manifest))


class FakeHub:
    """Stands in for HfApi: holds the files of a dataset, and remembers what each commit sent."""

    answers = threading.Event()  # cleared, it takes a call and says nothing
    answers.set()  # here, since another program gets a copy of the hub without it

    def __init__(self):
        self.private, self.files, self.fails = True, {}, None
        self.commits, self.created, self.down = [], [], None
        self.asked, self._as_of = [], {}
        self.answers.set()

    @property
    def sha(self):
        return f"{len(self.commits):040}"

    def repo_info(self, dataset, repo_type):
        self.asked.append("the commit")
        self.answers.wait(20)
        if self.down:
            raise self.down
        return SimpleNamespace(private=self.private, sha=self.sha)

    def create_repo(self, dataset, repo_type, private, exist_ok):
        self.created.append((dataset, private))

    def list_repo_tree(self, dataset, recursive, revision, repo_type):
        assert recursive and revision == self.sha
        self.asked.append("the files")
        folders = {str(folder) for name in self.files for folder in Path(name).parents} - {"."}
        return [
            *(SimpleNamespace(path=folder, tree_id="0" * 40) for folder in sorted(folders)),
            *(
                SimpleNamespace(path=name, size=len(data), blob_id=git_sha(data), lfs=None)
                for name, data in self.files.items()
            ),
        ]

    def hf_hub_download(self, dataset, name, repo_type, revision, local_dir):
        self.asked.append(name)
        if self.down:
            raise self.down
        path = local_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name not in self.at(revision):
            asked = httpx2.Request("GET", f"https://hub.test/{name}")
            raise RemoteEntryNotFoundError("404", response=httpx2.Response(404, request=asked))
        path.write_bytes(self.at(revision)[name])
        return str(path)

    def at(self, revision):
        """The files of a commit, to read them or to spoil them."""
        return self._as_of.setdefault(revision, dict(self.files))

    def snapshot_download(self, dataset, repo_type, revision, local_dir, allow_patterns):
        for name in allow_patterns:
            (local_dir / name).parent.mkdir(parents=True, exist_ok=True)
            (local_dir / name).write_bytes(self.files[name])

    def create_commit(self, dataset, operations, commit_message, repo_type, parent_commit):
        self.answers.wait(20)
        if self.fails:
            raise self.fails
        if parent_commit != self.sha:
            raise ValueError("412: the dataset has changed since")
        self.commits.append([o.path_in_repo for o in operations])
        self.files |= {o.path_in_repo: Path(o.path_or_fileobj).read_bytes() for o in operations}
        self._as_of[self.sha] = dict(self.files)
        return SimpleNamespace(commit_url=f"https://hub.test/{dataset}/commit/{len(self.commits)}")


def git_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> FakeHub:
    """The dataset of every lake that names one, held in memory."""
    hub = FakeHub()
    monkeypatch.setattr(lake_module, "_api", lambda: hub)
    return hub


SHOPS_RELEASE = "2031-05-21.0"


def wine_shop(
    shop_id: str, name: str, *, miles: float = 0, town: str = "Quillhaven", **more: Any
) -> dict[str, Any]:
    """A shop so many miles north of the middle of Quillhaven."""
    return {
        "shop_id": shop_id,
        "name": name,
        "listed_as": "beer_wine_spirits_store",
        "address": f"{len(shop_id)} Invented St",
        "town": town,
        "state": "VT",
        "zip": "05999",
        "latitude": 44.5 + miles / 69.09,
        "longitude": -73.2,
        "is_open_stated": True,
        "confidence": 0.9,
        "release": SHOPS_RELEASE,
        **more,
    }


def taste_aspect(words: str, *, said_on: str = "2026-08-14", **more: Any) -> dict[str, Any]:
    """A row of fct_taste_aspects: the owner's own words about a wine they liked, unless `more` says otherwise."""
    return {
        "aspect_id": f"{words}{sorted(more.items())}",
        "remark_id": words,
        "said_on": said_on,
        "noted_at": f"{said_on} 18:00:00",
        "words": words,
        "quote": words,
        "is_own": True,
        "kind": "opinion",
        "meant_for": "themselves",
        "about_kind": "wine",
        "wineries": [],
        "wine_ids": [],
        "aspect_kind": "whole",
        "feeling": "liked",
        "strength": "plain",
        "sureness": "clear",
        "is_faulty": False,
        **more,
    }


def store_shops(lake: Lake, folder: Path, patch: pytest.MonkeyPatch, *places: Mapping[str, Any]) -> Path:
    """Store a release of Overture Maps with these places: the file that config/shops.yaml says how to make, with an entry
    for it beside those of the catalog. Returns that file."""
    config, release, files = settings.config("shops"), folder / "release.parquet", folder / "files"
    files.mkdir()
    write_overture(release, *places)
    kept = files / "kept.parquet"
    duckdb.sql(config["made_with"].format(files=contracts.literal(str(release)))).write_parquet(str(kept))
    file = {
        "url": "https://example.org/places",
        "read": "read_parquet({file})",
        "sha256": warehouse.file_sha256(kept),
    }
    entry = {
        "id": config["source"],
        "title": "Invented places",
        "version": SHOPS_RELEASE,
        "licence": {"id": "cc0-1.0", "name": "CC0 1.0", "stated_at": "its page"},
        "citation": "Nobody (2031)",
        "source": {"landing_url": "https://example.org", "files": {"shops": file}},
        "table": "FROM shops",
    }
    shutil.copytree(settings.CATALOG, folder / "catalog")
    (folder / "catalog" / f"{config['source']}.yaml").write_text(yaml.safe_dump(entry))
    patch.setattr(settings, "CATALOG", folder / "catalog")
    outside.refresh(lake, config["source"], files)
    return kept


def write_overture(path: Path, *places: Mapping[str, Any]) -> None:
    """A file in the layout of a release of Overture Maps places, with these and nothing else. Every shop is invented."""
    columns = {
        "id": "VARCHAR",
        "version": "INTEGER",
        "names": 'STRUCT("primary" VARCHAR)',
        "taxonomy": 'STRUCT("primary" VARCHAR, hierarchy VARCHAR[], alternates VARCHAR[])',
        "addresses": "STRUCT(freeform VARCHAR, locality VARCHAR, postcode VARCHAR, region VARCHAR, country VARCHAR)[]",
        "phones": "VARCHAR[]",
        "websites": "VARCHAR[]",
        "emails": "VARCHAR[]",
        "operating_status": "VARCHAR",
        "confidence": "DOUBLE",
        "sources": "STRUCT(dataset VARCHAR, license VARCHAR)[]",
        "bbox": "STRUCT(xmin FLOAT, xmax FLOAT, ymin FLOAT, ymax FLOAT)",
    }
    usual = {
        "version": 1,
        "category": "liquor_store",
        "under": "shopping",
        "alternates": None,
        "address": ("1 Invented St", "Quillhaven", "05999", "VT", "US"),
        "at": (44.5, -73.2),
        "confidence": 0.9,
    }
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE places ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        for given in places:
            place = usual | given
            freeform, locality, postcode, region, country = place["address"]
            north, east = place["at"]
            row = {c: place.get(c) for c in columns} | {
                "names": {"primary": place["name"]},
                "taxonomy": {
                    "primary": place["category"],
                    "hierarchy": [place["under"], place["category"]] if place["category"] else None,
                    "alternates": place["alternates"],
                },
                "addresses": [
                    {
                        "freeform": freeform,
                        "locality": locality,
                        "postcode": postcode,
                        "region": region,
                        "country": country,
                    }
                ],
                "bbox": {"xmin": east, "xmax": east, "ymin": north, "ymax": north},
            }
            con.execute(f"INSERT INTO places VALUES ({', '.join('?' * len(row))})", list(row.values()))
        con.sql("FROM places").write_parquet(str(path))


@pytest.fixture
def photo(tmp_path: Path) -> Path:
    path = tmp_path / "label.jpg"
    Image.effect_noise((320, 480), 60).convert("RGB").save(path)
    return path


@pytest.fixture
def rebuilds(tables, monkeypatch):
    """The bottles in each build, in order. `rebuilds.wait` holds one back until it is set."""

    class Builds(list):
        wait = threading.Event()
        fails = None
        others: Mapping[str, Any] = {}  # rows of other tables

    rebuilds = Builds()
    rebuilds.wait.set()

    def ensure_fresh(lake):
        made_of = {"raw_sha256": lake.fingerprint(), "raw_files": [*lake.sources()]}
        bottles = sorted(b for b, of in cellar.bottles(lake).items() if of["status"] not in NEVER_HERE)
        assert rebuilds.wait.wait(20)
        if rebuilds.fails:
            raise rebuilds.fails
        rebuilds.append(bottles)
        export(lake, tables, *bottles, others=rebuilds.others, **made_of)

    monkeypatch.setattr(warehouse, "ensure_fresh", ensure_fresh)
    monkeypatch.setattr(renewal, "SETTLES_AFTER", 0.2)
    monkeypatch.setattr(renewal.Renewal, "_try_again", lambda self: None)
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", -1.0)
    return rebuilds


# --- outside wines ---------------------------------------------------------------------------------------------------

# place: country, grapes, colour, usual price, and what a review of its wines says
KINDS_OF_WINE: dict[str, tuple[str, list[str], str, int, str]] = {
    "Chablis": ("France", ["chardonnay"], "white", 40, "crisp"),
    "Montagny": ("France", ["chardonnay"], "white", 45, "crisp"),
    "Quincy": ("France", ["sauvignon_blanc"], "white", 32, "crisp"),
    "Muscadet Sèvre et Maine": ("France", ["melon"], "white", 18, "crisp"),
    "Condrieu": ("France", ["viognier"], "white", 70, "rich"),
    "Beaujolais": ("France", ["gamay"], "red", 18, "juicy"),
    "Pauillac": ("France", ["bordeaux_red_blend"], "red", 80, "firm"),
    "Champagne": ("France", ["champagne_blend"], "white", 60, "crisp"),
    "Rías Baixas": ("Spain", ["albarino"], "white", 24, "crisp"),
    "Bierzo": ("Spain", ["mencia"], "red", 26, "earthy"),
    "Rioja": ("Spain", ["tempranillo"], "red", 28, "oaky"),
    "Barbera d'Alba": ("Italy", ["barbera"], "red", 25, "juicy"),
    "Barolo": ("Italy", ["nebbiolo"], "red", 70, "firm"),
    "Soave": ("Italy", ["garganega"], "white", 18, "crisp"),
    "Mosel": ("Germany", ["riesling"], "white", 28, "crisp"),
    "Willamette Valley": ("United States", ["pinot_noir"], "red", 45, "earthy"),
    "Napa Valley": ("United States", ["cabernet_sauvignon"], "red", 80, "oaky"),
}


def place_id(name: str) -> str:
    return str(ontology.place_meant(name) or ontology.resolve(name))


def outside_wines(*others: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    """The tables of those kinds and their places, with a review of each kind for each of three makers. `others` are rows of
    `reviews_of`."""
    names = (*KINDS_OF_WINE, *(r["appellation_label"] for r in others))
    ids = dict.fromkeys(p for name in names for p in ontology.path(place_id(name)))
    places = [
        {"appellation_id": p, "name": e["name"], "level": e["level"], "parent_id": e["parent_id"]}
        | {k: e.get(k) or [] for k in ("aliases", "colours", "grapes")}
        | {"country": ontology.name("place", ontology.path(p)[0])}
        for p in ids
        if (e := ontology.entry("place", p))
    ]
    those = [
        row
        for place, (_, grapes, colour, price, says) in KINDS_OF_WINE.items()
        for row in reviews_of(place, grapes[0], colour, price, says)
    ]
    return {"dim_appellations": places, "dim_reference_wines": [*those, *others]}


def reviews_of(
    place: str, grape: str, colour: str, price: int | None, says: str = "", makers: int = 3, called: str = ""
) -> Iterator[Mapping[str, Any]]:
    """A review for each maker. `called` stands behind the name of the place, as "Brut"."""
    of_today = settings.config("recommendations")["prices"]["winemag"]["factor"]
    axes = ontology.style(place_id(place), [grape], colour) or {}
    for maker in ("Vole", "Merle", "Loriot")[:makers]:
        yield {
            "reference_id": f"winemag:{place}{grape}{colour}{called}{maker}",
            "corpus": "winemag",
            "title": f"{maker} 2013 {place} {called}".strip(),
            "producer": f"{maker} {place.split()[0]}",
            "country": ontology.name("place", ontology.path(place_id(place))[0]),
            "appellation_label": place,
            "grape_id": grape,
            "variety": ontology.name("grape", grape),
            "colour": colour,
            "price_usd": None if price is None else price / of_today,
            "note_text": f"{says} and long" if maker == "Vole" else says,
            "structure_basis": "grape",
        } | {a: axes.get(a) for a in AXES}


# --- somebody who buys wine ------------------------------------------------------------------------------------------


@pytest.fixture
def person(tables, lake, monkeypatch):
    """The tables of somebody: `bottles` are (count, status, producer, place, vintage, price), those to be drunk first in
    front, and `known` is what else is on record, by the number of the wine."""
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", "2026-06-01")
    rule = {"case": {"min_wines": 3, "min_makers": 3}}  # the outside wines here are few
    (lake.root / "profile.yaml").write_text(yaml.safe_dump(rule), encoding="utf-8")

    def build(*bottles, said=(), habits=(), known=None, pages=(), others=()):
        found = {name: [] for name in OF_THE_CELLAR}
        for number, bottle in enumerate(bottles):
            _put_in(found, number, bottle, (known or {}).get(number, {}))
        return tables(
            **outside_wines(*others),
            fct_taste_aspects=[aspect(n, **s) for n, s in enumerate(said)],
            fct_buying_habits=list(habits),
            mart_wine_descriptions=list(pages),
            **found,
        )

    return build


OF_THE_CELLAR = (
    "dim_wines",
    "fct_cellar_inventory",
    "mart_cellar_current",
    "mart_drink_now",
    "mart_on_order",
)


def _put_in(found, number, bottle, more):
    """The rows of `count` bottles of one wine."""
    count, status, producer, place, vintage, price = bottle
    _, grapes, colour, *_ = KINDS_OF_WINE[place]
    style = ontology.style(place_id(place), grapes, colour)
    of_the_place = {"appellation_id": place_id(place), "structure_basis": "appellation"}
    here = {
        "wine_id": f"w{number}",
        "display_name": f"{vintage} {producer} {place}",
        "producer": producer,
        "vintage": vintage,
        "colour": colour,
        "is_sparkling": place == "Champagne",
        "grapes": more.get("grapes", grapes),
        "usual_grapes": [],
    }
    found["dim_wines"].append(
        here | {k: more.get(k, v) for k, v in of_the_place.items()} | {a: style[a] for a in AXES}
    )
    window = {"drink_status": "PEAK"} | {k: v for k, v in more.items() if k not in of_the_place}
    for bottle_id in (f"b{number}-{i}" for i in range(count)):
        one = here | {"bottle_id": bottle_id}
        if status == "on_order":
            columns = contracts.load("mart_on_order").columns
            found["mart_on_order"].append({k: v for k, v in one.items() if k in columns})
            continue
        event = {"event_id": bottle_id, "bottle_id": bottle_id, "wine_id": f"w{number}", "status": status}
        paid = {"purchase_price_usd": price, "purchase_date": date(2025, 5, 1)}
        found["fct_cellar_inventory"].append(
            event | paid | {"is_current": True, "occurred_at": datetime(2026, 3, 1)}
        )
        if status in ("in_cellar", "opened"):
            found["mart_cellar_current"].append(one | {"status": status} | window)
        if status == "in_cellar":
            own = {k: one[k] for k in ("bottle_id", "wine_id", "display_name", "colour")}
            place_in_it = {"queue_position": len(found["mart_drink_now"]) + 1}
            found["mart_drink_now"].append(own | place_in_it | {"reason": "Its peak ends."})


def aspect(number, **fields):
    own = {"kind": "opinion", "meant_for": "themselves", "is_own": True, "said_on": date(2026, 3, 1)}
    words = {"words": "invented", "quote": "invented", "strength": "plain", "sureness": "clear"}
    return {"aspect_id": f"a{number}", "wineries": [], "wine_ids": []} | own | words | fields


def loved(wine, name, quote="gorgeous", **more):
    given = {"feeling": "liked", "strength": "strong"} | more
    return {
        "aspect_kind": "whole",
        "wine_ids": [wine] if wine else [],
        "subject": name,
        "quote": quote,
    } | given


def habit(words, **parts):
    """One statement; a part is a list of (place, grape, colour, sparkling), the end of which may be left out."""
    kinds = [(name, *(*kind, None, None, None)[:4]) for name, kinds in parts.items() for kind in kinds]
    return [
        {"habit_id": f"{words}{n}", "statement_id": words, "said_on": date(2026, 2, 1), "words": words}
        | {"part": 1, "position": n, "habit": name, "place": place and place_id(place)}
        | {"grape": grape and ontology.grape_id(grape), "colour": colour, "is_sparkling": sparkling}
        for n, (name, place, grape, colour, sparkling) in enumerate(kinds, 1)
    ]


def kept(answer):
    return [f"{line['bottles']} {line['kind']}" for line in answer["case"]]


def of(answer, word):
    return next((line for line in answer["case"] if word in line["kind"]), None)


def countries(answer):
    return {(line["from"] or line["kind"]).split(", ")[-1] for line in answer["case"]}
