"""The data products in contracts/products, and the check of their ports."""

from __future__ import annotations

import hashlib
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from wine_registry import contracts, products, settings

Change = Callable[[dict[str, Any]], object]


def test_the_products_are_as_the_contracts_say():
    assert products.problems() == []


@pytest.fixture
def said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[Change], str]:
    """What is said when the product of the reference wines is changed."""

    def change(how: Change) -> str:
        monkeypatch.setattr(
            settings, "CONTRACTS", shutil.copytree(settings.CONTRACTS, tmp_path / "contracts")
        )
        path = settings.CONTRACTS / "products/reference_wines.odps.yaml"
        document = settings.read_yaml(path)
        how(document)
        path.write_text(yaml.safe_dump(document))
        return "\n".join(products.problems())

    return change


@pytest.mark.parametrize(
    ("how", "words"),
    [
        (lambda d: d.pop("status"), "'status' is a required property"),
        (lambda d: d["outputPorts"][0].pop("version"), "'version' is a required property"),
        (lambda d: d.update(id="wines"), r"a DataProduct, in a file named <id>\.odps\.yaml"),
        (
            lambda d: d["outputPorts"][0].update(version="0.0.9"),
            "dim_reference_wines is version .*, not 0.0.9",
        ),
        (lambda d: d["inputPorts"][0].update(contractId="wines"), "names no contract that is there"),
        (lambda d: d["outputPorts"][0].pop("contractId"), "port dim_reference_wines names no contract"),
        (
            lambda d: d["outputPorts"].pop(),
            "dim_appellations has to be an output port of one product, not of 0",
        ),
        (lambda d: d["outputPorts"][0].update(contractId="mart_palate"), "mart_palate has to be .* not of 2"),
        (
            lambda d: d["outputPorts"][0].update(contractId="raw_wine_records"),
            "raw_wine_records is an output port and no mart",
        ),
    ],
)
def test_a_port_that_is_not_what_its_contract_is_is_named(said, how: Change, words: str):
    assert re.search(words, said(how))


def test_a_product_names_what_its_tables_are_made_of():
    models = {p.stem: p.read_text() for p in (settings.DBT / "models").rglob("*.sql")}
    marts, raw = contracts.names("mart"), contracts.names("raw")
    for name, product in products.documents().items():
        given, read = {*products.tables(product, products.OUTPUTS)}, set[str]()
        todo = [*given]
        while todo:
            sql = models[todo.pop()]
            others = {*re.findall(r"ref\('(\w+)'\)", sql)} - given
            read |= {t for t in others if t in marts} | {
                t for t in re.findall(r"staged\('(\w+)'\)", sql) if t in raw
            }
            todo += others.difference(marts)
        assert read <= {*products.tables(product, products.INPUTS)}, name


def test_the_schemas_are_as_they_were_published():
    """A tool that knows the standard reads our files too, so what they are checked against is not ours to change."""
    told = (contracts.CONTRACTS / "schemas/README.md").read_text()
    for schema in contracts.CONTRACTS.glob("schemas/*.json"):
        assert schema.name in told and hashlib.sha256(schema.read_bytes()).hexdigest() in told
