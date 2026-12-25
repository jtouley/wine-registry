"""Shared fixtures. Every wine, price and note in the tests is invented."""

from __future__ import annotations

import importlib.util
import socket
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import duckdb
import jinja2
import pytest

from wine_registry import contracts, ontology, settings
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


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lake:
    """An empty lake in a temporary folder, with no remote."""
    root = tmp_path / "lake"
    root.mkdir()
    monkeypatch.setenv("WINE_REGISTRY_LAKE", str(root))
    monkeypatch.delenv("WINE_REGISTRY_AS_OF", raising=False)
    return Lake(root)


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
    }
    names = {"ref": str, "staged": str, "axes": lambda: list(ontology.axes()), "var": variables.__getitem__}

    def render(sql: str) -> str:
        macros = (settings.DBT / "macros" / "text.sql").read_text()
        return jinja2.Environment().from_string(macros + sql).render(names)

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
