"""Shared fixtures. Every wine, price and note in the tests is invented."""

from __future__ import annotations

import importlib.util
import socket
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import jinja2
import pytest

from wine_registry import ontology, settings
from wine_registry.lake import Lake


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches another computer, not even through a proxy on this one."""
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    look_up = socket.getaddrinfo

    def here_only(host: Any, *args: Any, **options: Any) -> Any:
        if host not in (None, "127.0.0.1", "::1", "localhost"):
            raise OSError(f"a test tried to reach {host}")
        return look_up(host, *args, **options)

    monkeypatch.setattr(socket, "getaddrinfo", here_only)


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lake:
    """An empty lake in a temporary folder, with no remote."""
    root = tmp_path / "lake"
    root.mkdir()
    monkeypatch.setenv("WINE_REGISTRY_LAKE", str(root))
    monkeypatch.delenv("WINE_REGISTRY_AS_OF", raising=False)
    return Lake(root)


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
