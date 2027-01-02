"""Shared fixtures. Every wine, price and note in the tests is invented."""

from __future__ import annotations

import hashlib
import importlib.util
import itertools
import json
import re
import shutil
import socket
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import httpx2
import huggingface_hub
import jinja2
import pytest
import yaml
from huggingface_hub.errors import RemoteEntryNotFoundError
from PIL import Image

from wine_registry import contracts, finished, renewal, settings, warehouse
from wine_registry import lake as lake_module
from wine_registry.enrichment import embeddings, openfoodfacts, outside
from wine_registry.ingest import cellar
from wine_registry.ingest.change import NEVER_HERE
from wine_registry.lake import Lake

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


@pytest.fixture(autouse=True)
def model_only_when_said(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A test that builds the tables says `no_text_model`, or has a hub of its own. Otherwise the build gets the model from
    the cache of this computer, or from the module that was tested before, and fails where neither has it."""

    def hub() -> tuple[Any, ...]:
        return embeddings._snapshot, huggingface_hub.snapshot_download, huggingface_hub.constants.HF_HUB_CACHE

    get, real, went = embeddings.fetch, hub(), []

    def fetch() -> str:
        if hub() == real:
            went.append(True)
            raise embeddings.ModelMissing("a test went for the text model")
        return get()

    monkeypatch.setattr(embeddings, "fetch", fetch)
    yield
    assert not went, "a test went for the text model: give it `no_text_model`"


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
def rendered() -> Callable[..., str]:
    """The SQL of a model or macro, reading tables of the same names as the models and staged files; `others` are settings
    in the place of the project's."""
    variables = {
        "name_steps": settings.ontology("name_normalisation")["steps"],
        "same_wine_without": settings.config("search")["same_wine_without"],
        "review_colours": settings.ontology("colour_words")["reviews"],
        "main_grape_from": settings.ontology("grapes")["main_grape_from"],
        "taste_steps": settings.ontology("tasting_taxonomy")["negation"]["steps"],
        "not_tastes": settings.ontology("tasting_taxonomy")["portrait"]["not_tastes"],
        "web_facts": settings.config("web_facts"),
        "recommendations": settings.config("recommendations"),
        "portrait": settings.config("search")["portrait"],
        "page_mentions": settings.ontology("tasting_taxonomy")["mentions"],
        "title_colours": settings.ontology("colour_words")["titles"],
    }

    def render(sql: str, **others: Any) -> str:
        names = {
            "execute": True,
            "modules": {"re": re},  # dbt gives it, and covenant's macros read a setting with it
            "ref": str,
            "staged": str,
            "var": {**variables, **others}.__getitem__,
        }
        macros = "".join(
            (settings.DBT / "macros" / f"{name}.sql").read_text()
            for name in (
                "text",
                "review_terms",
                "grapes",
                "structure",
                "portrait",
                "covenant/setting",
                "covenant/setting_or_null",
                "covenant/setting_list",
            )
        )
        # An HTML file would be escaped. This is SQL from a string, in which a < has to stay one.
        of_sql = jinja2.Environment(
            autoescape=jinja2.select_autoescape(default_for_string=False, default=False)
        )
        return of_sql.from_string(macros + sql).render(names)

    return render


def made(
    con: duckdb.DuckDBPyConnection, rendered: Callable[[str], str], *models: str
) -> list[dict[str, Any]]:
    """The rows of the last of these models, each built on the ones before it. A model between them that the test
    neither names nor gives is built too."""
    paths = {path.stem: path for path in (settings.DBT / "models").rglob("*.sql")}
    held = (
        "SELECT table_name, comment FROM duckdb_tables() UNION ALL SELECT view_name, NULL FROM duckdb_views()"
    )
    given = {name for name, comment in con.execute(held).fetchall() if comment is None}
    done = set()

    def build(model: str) -> None:
        sql = paths[model].read_text()
        for below in re.findall(r"ref\('(\w+)'\)", sql):
            if below not in given | done | {*models}:
                build(below)
        con.execute(f"CREATE OR REPLACE TABLE {model} AS {rendered(sql)}")
        con.execute(f"COMMENT ON TABLE {model} IS 'made'")
        done.add(model)

    for model in models:
        build(model)
    return con.table(models[-1]).to_arrow_table().to_pylist()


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
    words: Iterable[Mapping[str, Any]] = (),
    **manifest: Any,
) -> None:
    """What a build leaves behind: tables with these bottles in the cellar, made of the lines that are there now."""
    cellar = [{"bottle_id": b, "display_name": b} for b in bottles]
    con = tables(mart_cellar_current=cellar, dim_wine_shops=[*shops], mart_review_words=[*words])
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

    rebuilds = Builds()
    rebuilds.wait.set()
    monkeypatch.setattr(warehouse, "own_queries", lambda lake, make=True: {})  # which would start dbt

    def ensure_fresh(lake):
        made_of = {"raw_sha256": lake.fingerprint(), "raw_files": [*lake.sources()]}
        bottles = sorted(b for b, of in cellar.bottles(lake).items() if of["status"] not in NEVER_HERE)
        assert rebuilds.wait.wait(20)
        if rebuilds.fails:
            raise rebuilds.fails
        rebuilds.append(bottles)
        export(lake, tables, *bottles, **made_of)

    monkeypatch.setattr(warehouse, "ensure_fresh", ensure_fresh)
    monkeypatch.setattr(renewal, "SETTLES_AFTER", 0.2)
    monkeypatch.setattr(renewal.Renewal, "_try_again", lambda self: None)
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", -1.0)
    return rebuilds
