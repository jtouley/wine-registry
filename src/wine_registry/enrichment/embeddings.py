"""One vector per distinct tasting text, made on this computer by a small static model.

Model, revision and size are read from the contract of mart_wine_embeddings, so a change there re-embeds everything.
Vectors already made are kept in <lake>/.build/embeddings.parquet, and only new texts are embedded.

The model is downloaded by `fetch` alone, and by a build that is told it may. Everything else uses the copy on this
computer, and raises ModelMissing without trying the network when there is none.
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pyarrow as pa

from .. import contracts
from ..lake import Lake
from . import LIMITED, EnrichmentError

TABLE = "mart_wine_embeddings"
BATCH = 20_000
# Staged file: its column of text.
TEXTS = {
    "corpus": "note_text",
    "ontology_styles": "style_text",
    "vivino_wines": "flavour_text",
    "raw_tasting_notes": "note_text",
}


class ModelMissing(EnrichmentError):
    """The text model is not on this computer, or cannot be read. The message says how to get it."""


class NoVectorWarning(UserWarning):
    """Texts have no vector, for want of the model."""


def _options() -> Mapping[str, Any]:
    return contracts.load(TABLE).spec("embedding")["logicalTypeOptions"]


def model_name() -> str:
    return f"{_options()['embeddingModel']}@{_options()['embeddingModelVersion']}"


def _snapshot(offline: bool) -> str:
    """The folder of the model: from the cache of this computer, or downloaded anew, without the owner's key."""
    from huggingface_hub import snapshot_download

    return snapshot_download(
        _options()["embeddingModel"],
        revision=_options()["embeddingModelVersion"],
        allow_patterns=["*.json", "model.safetensors"],
        local_files_only=offline,
        force_download=not offline,
        token=False,
    )


@cache
def _model() -> Any:
    """The pinned model, from the Hugging Face cache of this computer."""
    from model2vec import StaticModel

    try:
        # It hands `token` on to the client of the Hub, which takes False as well.
        return StaticModel.from_pretrained(_snapshot(offline=True), token=False)  # type: ignore[arg-type]
    except (
        Exception
    ) as e:  # the libraries that read a damaged file raise their own errors, some a bare Exception
        raise _missing("could not be loaded", e) from e


def fetch() -> str:
    """Download the pinned model, about 30 MB, unless there is one that works; returns its name."""
    try:
        _model()
    except ModelMissing:
        try:
            _snapshot(offline=False)
        except Exception as e:  # its client also lets the errors of its HTTP library through
            answer = getattr(e.__cause__ or e, "response", None)  # it wraps what the site answered
            if getattr(answer, "status_code", None) == 429:
                raise ModelMissing(
                    f"the text model {model_name()} could not be downloaded. Hugging Face {LIMITED}"
                    " The commands are `wine-registry fetch model`, then `wine-registry build`."
                ) from e
            raise _missing("could not be downloaded", e) from e
        _model()
    return model_name()


def _missing(what: str, reason: Exception) -> ModelMissing:
    return ModelMissing(
        f"the text model {model_name()} {what} ({type(reason).__name__}). With a connection, run"
        " `wine-registry fetch model`, then `wine-registry build`."
    )


def embed(texts: Sequence[str]) -> np.ndarray:
    """One row per text, of length 1; a text without a single known word is a row of zeros."""
    size = _options()["dimensions"]
    if not texts:
        return np.zeros((0, size), dtype=np.float32)
    vectors = np.asarray(_model().encode(list(texts)), dtype=np.float32)
    if vectors.shape != (len(texts), size):
        raise EnrichmentError(
            f"{model_name()} gave vectors of shape {vectors.shape}, the contract says {size}"
        )
    lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
    return np.divide(vectors, lengths, out=np.zeros_like(vectors), where=lengths > 0)


def stage(lake: Lake, staged: Path, download: bool = False) -> None:
    """Write embeddings.parquet for every distinct text of the other staged files. Runs last.

    A text without a single known word has no direction to compare, so it gets no row. Without the model the file holds
    the vectors kept from before, and ModelMissing is raised once it is written.
    """
    missing: ModelMissing | None = None
    kept = lake.root / ".build" / "embeddings.parquet"
    kept.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as con:
        columns = contracts.load(TABLE).columns
        con.execute(f"CREATE TABLE vectors ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        sources = " UNION ALL ".join(
            f"SELECT {column} AS text FROM read_parquet({contracts.literal(str(staged / f'{name}.parquet'))})"  # noqa: S608 - fixed names, quoted path
            for name, column in TEXTS.items()
        )
        con.execute(
            "CREATE TABLE texts AS SELECT sha256(text) AS text_sha, any_value(text) AS text"  # noqa: S608 - the query above
            f" FROM ({sources}) WHERE trim(text) <> '' GROUP BY ALL"
        )
        if kept.exists():
            con.execute(
                "INSERT INTO vectors SELECT * FROM read_parquet(?) WHERE embedding_model = ?"
                " AND text_sha IN (SELECT text_sha FROM texts)",
                [str(kept), model_name()],
            )
        try:
            _add_new(con, download)
        except ModelMissing as e:
            missing = e
        partial = kept.with_suffix(".partial")
        # In a fixed order, so that a sync sends only the parts of the file that changed.
        con.execute(
            f"COPY (SELECT * FROM vectors ORDER BY text_sha) TO {contracts.literal(str(partial))} (FORMAT parquet)"  # noqa: S608 - quoted path
        )
    partial.rename(kept)
    shutil.copyfile(kept, staged / "embeddings.parquet")
    if missing:
        raise missing


def _add_new(con: duckdb.DuckDBPyConnection, download: bool) -> None:
    new = con.execute(
        "SELECT text_sha, text FROM texts ANTI JOIN vectors USING (text_sha) ORDER BY text"
    ).fetchall()
    if new and download:
        fetch()
    for start in range(0, len(new), BATCH):
        batch = new[start : start + BATCH]
        vectors = embed([text for _, text in batch])
        known = vectors.any(axis=1)
        shas = [sha for (sha, _), usable in zip(batch, known, strict=True) if usable]
        rows = pa.FixedSizeListArray.from_arrays(vectors[known].ravel(), vectors.shape[1])
        con.register("batch", pa.table({"text_sha": shas, "embedding": rows}))
        con.execute("INSERT INTO vectors SELECT text_sha, embedding, ? FROM batch", [model_name()])
