"""Shared fixtures. Every wine, price and note in the tests is invented."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from wine_registry import settings
from wine_registry.lake import Lake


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
