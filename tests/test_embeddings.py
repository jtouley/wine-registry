"""Vectors of tasting text, with a model made up for the test."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pytest

from wine_registry import contracts, settings
from wine_registry.enrichment import EnrichmentError, embeddings
from wine_registry.lake import Lake

SIZE = contracts.load("mart_wine_embeddings").spec("embedding")["logicalTypeOptions"]["dimensions"]


class Letters:
    """Counts letters: texts with the same letters get the same vector, and a text without any gets zeros."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        self.seen += texts
        vectors = np.zeros((len(texts), SIZE))
        for row, text in zip(vectors, texts, strict=True):
            for letter in filter(str.isalpha, text):
                row[ord(letter) % SIZE] += 1
        return vectors


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Letters:
    made = Letters()
    monkeypatch.setattr(embeddings, "_model", lambda: made)
    return made


def write(folder: Path, **texts: list[str | None]) -> None:
    for name, column in embeddings.TEXTS.items():
        with duckdb.connect() as con:
            con.execute(f"CREATE TABLE t ({column} VARCHAR)")
            con.executemany("INSERT INTO t VALUES (?)", [[t] for t in texts.get(name, [])] or [[None]])
            con.execute(f"COPY t TO '{folder / f'{name}.parquet'}'")


def stored(folder: Path) -> dict[str, dict[str, Any]]:
    rows = duckdb.sql(f"FROM '{folder / 'embeddings.parquet'}'").to_arrow_table().to_pylist()
    assert len({row["text_sha"] for row in rows}) == len(rows)
    return {row["text_sha"]: row for row in rows}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_every_distinct_text_of_every_source_gets_one_vector(
    lake: Lake, tmp_path: Path, model: Letters
) -> None:
    write(
        tmp_path,
        corpus=["cherry", "cherry", None],
        ontology_styles=["chalk"],
        vivino_wines=["cherry", ""],
        raw_tasting_notes=["crisp"],
    )
    embeddings.stage(lake, tmp_path)
    rows = stored(tmp_path)
    assert set(rows) == {sha("cherry"), sha("chalk"), sha("crisp")}
    assert np.linalg.norm(rows[sha("cherry")]["embedding"]) == pytest.approx(1)
    options = contracts.load("mart_wine_embeddings").spec("embedding")["logicalTypeOptions"]
    assert (
        rows[sha("chalk")]["embedding_model"]
        == f"{options['embeddingModel']}@{options['embeddingModelVersion']}"
    )
    assert list(rows[sha("chalk")]) == list(contracts.load("mart_wine_embeddings").columns)


def test_only_new_texts_are_embedded_and_old_ones_go(lake: Lake, tmp_path: Path, model: Letters) -> None:
    write(tmp_path, corpus=["cherry", "chalk"])
    embeddings.stage(lake, tmp_path)
    write(tmp_path, corpus=["cherry", "plum"])
    embeddings.stage(lake, tmp_path)
    assert model.seen == ["chalk", "cherry", "plum"]
    assert set(stored(tmp_path)) == {sha("cherry"), sha("plum")}


def test_another_model_embeds_everything_again(
    lake: Lake, tmp_path: Path, model: Letters, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, corpus=["cherry"])
    embeddings.stage(lake, tmp_path)
    monkeypatch.setattr(embeddings, "model_name", lambda: "invented/model@2")
    embeddings.stage(lake, tmp_path)
    assert model.seen == ["cherry", "cherry"]
    assert stored(tmp_path)[sha("cherry")]["embedding_model"] == "invented/model@2"


def test_batches_give_the_same_vectors(
    lake: Lake, tmp_path: Path, model: Letters, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embeddings, "BATCH", 2)
    texts = ["cherry", "chalk", "plum", "lemon", "12"]
    write(tmp_path, corpus=list(texts))
    embeddings.stage(lake, tmp_path)
    rows = stored(tmp_path)
    assert set(rows) == {sha(t) for t in texts[:4]}, "a text without a known word has no direction"
    np.testing.assert_allclose(rows[sha("plum")]["embedding"], embeddings.embed(["plum"])[0], rtol=1e-6)


def test_without_texts_the_model_is_not_needed(
    lake: Lake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embeddings, "_model", lambda: pytest.fail("the model was loaded"))
    write(tmp_path)
    embeddings.stage(lake, tmp_path)
    assert stored(tmp_path) == {}
    assert embeddings.embed([]).shape == (0, SIZE)


class Hub:
    """Stands in for the Hugging Face cache and the network behind it."""

    def __init__(self) -> None:
        self.here = self.online = False
        self.downloads = 0

    def snapshot_download(self, *args: Any, local_files_only: bool, **kwargs: Any) -> str:
        if not local_files_only:
            self.downloads += 1
            if not self.online:
                raise RuntimeError("no network")  # the client lets errors of its HTTP library through
            self.here = True
        if not self.here:
            raise FileNotFoundError("not in the cache")
        return "a folder"


@pytest.fixture
def model_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[Hub]:
    made = Hub()
    monkeypatch.setattr("huggingface_hub.snapshot_download", made.snapshot_download)
    monkeypatch.setattr("model2vec.StaticModel.from_pretrained", lambda folder, token: Letters())
    embeddings._model.cache_clear()
    yield made
    embeddings._model.cache_clear()


def test_without_the_model_the_old_vectors_stay_and_the_command_is_named(
    lake: Lake, tmp_path: Path, model_cache: Hub
) -> None:
    write(tmp_path, corpus=["cherry"])
    for _ in range(2):
        with pytest.raises(embeddings.ModelMissing, match="run `wine-registry fetch model`"):
            embeddings.stage(lake, tmp_path)
        assert stored(tmp_path) == {}
    assert model_cache.downloads == 0, "only a build that may download does"

    model_cache.here = True
    embeddings.stage(lake, tmp_path)
    embeddings._model.cache_clear()
    model_cache.here = False
    write(tmp_path, corpus=["cherry", "plum"])
    with pytest.raises(embeddings.ModelMissing, match="then `wine-registry build`"):
        embeddings.stage(lake, tmp_path)
    assert set(stored(tmp_path)) == {sha("cherry")}


def test_a_build_that_may_download_gets_the_model_once(lake: Lake, tmp_path: Path, model_cache: Hub) -> None:
    write(tmp_path, corpus=["cherry"])
    with pytest.raises(embeddings.ModelMissing, match=r"could not be downloaded \(RuntimeError\)"):
        embeddings.stage(lake, tmp_path, download=True)
    assert stored(tmp_path) == {}
    model_cache.online = True
    embeddings.stage(lake, tmp_path, download=True)
    assert set(stored(tmp_path)) == {sha("cherry")}
    assert embeddings.fetch() == embeddings.model_name()
    assert model_cache.downloads == 2


def test_a_damaged_model_is_downloaded_again(model_cache: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    def damaged(folder: str, token: bool) -> Letters:
        if not model_cache.downloads:
            raise Exception("incomplete metadata")  # what the reader of the file raises
        return Letters()

    monkeypatch.setattr("model2vec.StaticModel.from_pretrained", damaged)
    model_cache.here = model_cache.online = True
    with pytest.raises(embeddings.ModelMissing, match="could not be loaded"):
        embeddings.embed(["cherry"])
    embeddings.fetch()
    assert model_cache.downloads == 1 and embeddings.embed(["cherry"]).any()


def test_a_model_of_another_size_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    class Small:
        def encode(self, texts: Sequence[str]) -> np.ndarray:
            return np.ones((len(texts), 8))

    monkeypatch.setattr(embeddings, "_model", Small)
    with pytest.raises(EnrichmentError, match="shape"):
        embeddings.embed(["cherry"])


def test_a_test_that_builds_says_that_it_needs_no_model(tmp_path: Path) -> None:
    """Otherwise it passes where the model is in the cache, and fails elsewhere."""
    (tmp_path / "test_two.py").write_text("""
import pytest
from wine_registry import warehouse
from wine_registry.ingest import cellar

def said_of(lake, folder):
    bottle = cellar.add_bottle(lake, producer="Quillo", vintage=2021)["bottle_id"]
    cellar.log_tasting(lake, bottle, "corked", notes="Awful after all")
    warehouse.stage_all(lake, folder, download=True)

def test_silent(lake, tmp_path): said_of(lake, tmp_path)

@pytest.mark.usefixtures("no_text_model")
def test_said(lake, tmp_path): said_of(lake, tmp_path)
""")
    run = [sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider"]
    env = os.environ | {"PYTHONPATH": str(settings.ROOT / "tests")}
    done = subprocess.run(
        [*run, f"--basetemp={tmp_path / 'runs'}"], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert "ERROR at teardown of test_silent" in done.stdout and "2 passed" in done.stdout
    assert "AssertionError: a test went for the text model: give it `no_text_model`" in done.stdout
