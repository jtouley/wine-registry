"""One vector per distinct tasting text, made on this computer by a small static model.

Model, revision and size are read from the contract of mart_wine_embeddings, so a change there re-embeds everything.
Vectors already made are kept in <lake>/.build/embeddings.parquet, and only new texts are embedded.
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any

import duckdb
import httpx
import numpy as np
import pyarrow as pa

from .. import contracts
from ..lake import Lake
from . import EnrichmentError

TABLE = "mart_wine_embeddings"
BATCH = 20_000
# Staged file: its column of text.
TEXTS = {
    "corpus": "note_text",
    "ontology_styles": "style_text",
    "vivino_wines": "flavour_text",
    "raw_tasting_notes": "note_text",
}


def _options() -> Mapping[str, Any]:
    return contracts.load(TABLE).spec("embedding")["logicalTypeOptions"]


def model_name() -> str:
    return f"{_options()['embeddingModel']}@{_options()['embeddingModelVersion']}"


@cache
def _model() -> Any:
    """The pinned model, from the local Hugging Face cache or else downloaded once (about 30 MB)."""
    from huggingface_hub import snapshot_download
    from model2vec import StaticModel

    repository, revision = _options()["embeddingModel"], _options()["embeddingModelVersion"]
    failure: Exception | None = None
    for offline in (True, False):
        try:
            folder = snapshot_download(
                repository,
                revision=revision,
                allow_patterns=["*.json", "model.safetensors"],
                local_files_only=offline,
            )
            return StaticModel.from_pretrained(folder)
        except (OSError, ValueError, httpx.HTTPError) as e:
            failure = e
    raise EnrichmentError(
        f"the text model {model_name()} could not be downloaded ({type(failure).__name__})."
        f" With a connection, run `uv run hf download {repository} --revision {revision}` and try again."
    ) from failure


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


def stage(lake: Lake, staged: Path) -> None:
    """Write embeddings.parquet for every distinct text of the other staged files. Runs last.

    A text without a single known word has no direction to compare, so it gets no row.
    """
    kept = lake.root / ".build" / "embeddings.parquet"
    kept.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as con:
        columns = contracts.load(TABLE).columns
        con.execute(f"CREATE TABLE vectors ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        sources = " UNION ALL ".join(
            f"SELECT {column} AS text FROM read_parquet({contracts.literal(str(staged / f'{name}.parquet'))})"
            for name, column in TEXTS.items()
        )
        con.execute(
            "CREATE TABLE texts AS SELECT sha256(text) AS text_sha, any_value(text) AS text"
            f" FROM ({sources}) WHERE trim(text) <> '' GROUP BY ALL"
        )
        if kept.exists():
            con.execute(
                "INSERT INTO vectors SELECT * FROM read_parquet(?) WHERE embedding_model = ?"
                " AND text_sha IN (SELECT text_sha FROM texts)",
                [str(kept), model_name()],
            )
        _add_new(con)
        partial = kept.with_suffix(".partial")
        # In a fixed order, so that a sync sends only the parts of the file that changed.
        con.execute(
            f"COPY (SELECT * FROM vectors ORDER BY text_sha) TO {contracts.literal(str(partial))} (FORMAT parquet)"
        )
    partial.rename(kept)
    shutil.copyfile(kept, staged / "embeddings.parquet")


def _add_new(con: duckdb.DuckDBPyConnection) -> None:
    new = con.execute(
        "SELECT text_sha, text FROM texts ANTI JOIN vectors USING (text_sha) ORDER BY text"
    ).fetchall()
    for start in range(0, len(new), BATCH):
        batch = new[start : start + BATCH]
        vectors = embed([text for _, text in batch])
        known = vectors.any(axis=1)
        shas = [sha for (sha, _), usable in zip(batch, known, strict=True) if usable]
        rows = pa.FixedSizeListArray.from_arrays(vectors[known].ravel(), vectors.shape[1])
        con.register("batch", pa.table({"text_sha": shas, "embedding": rows}))
        con.execute("INSERT INTO vectors SELECT text_sha, embedding, ? FROM batch", [model_name()])
