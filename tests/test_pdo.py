"""The register snapshot: pinned, and kept as text."""

from __future__ import annotations

import hashlib

import duckdb
import httpx
import pytest

from wine_registry import settings
from wine_registry.enrichment import pdo, snapshot_path
from wine_registry.lake import Lake

REGISTER = '\ufeffCountry;PDOid;WineNam;Main_var;Max_yield_hl\nFR;PDO-FR-A0001;Val Inventé;"Chardonnay B; Aligoté B";8,1\n'


def test_the_register_is_stored_as_text_with_its_own_column_names(
    lake: Lake, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = REGISTER.encode()
    pinned = settings.config("corpora")["registers"]["eambrosia_pdo"]
    table = pinned["tables"]["register"]
    file = {"url": "https://example.org/register.csv", "sha256": hashlib.sha256(data).hexdigest()}
    spec = pinned | {"tables": {"register": table | {"files": [file]}}}
    monkeypatch.setattr(
        settings, "config", lambda name: {"registers": {"eambrosia_pdo": spec}, "corpora": {}}
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=data)))
    monkeypatch.setattr(httpx, "stream", lambda method, url, **_: client.stream(method, url))

    assert pdo.fetch(lake) == 1

    stored = duckdb.execute("SELECT * FROM read_parquet(?)", [str(snapshot_path(lake, "eambrosia_pdo"))])
    assert [(c[0], str(c[1])) for c in stored.description or []] == [
        (name, "VARCHAR") for name in ("Country", "PDOid", "WineNam", "Main_var", "Max_yield_hl")
    ]
    assert stored.fetchall() == [("FR", "PDO-FR-A0001", "Val Inventé", "Chardonnay B; Aligoté B", "8,1")]
