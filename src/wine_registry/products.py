"""The data products: contracts/products/*.odps.yaml say which tables are there to be read, and what they are made of."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator

import jsonschema

from . import contracts, settings, upstream

JSON_SCHEMA = settings.CONTRACTS / "schemas" / "odps-json-schema-v1.1.0.json"


def problems() -> list[str]:
    """What is wrong with the products: their form, or a port that is not what its contract is."""
    folder = settings.CONTRACTS / "products"
    validator = jsonschema.Draft201909Validator(json.loads(JSON_SCHEMA.read_text(encoding="utf-8")))
    said = [
        f"products/{path.name}: {error.json_path}: {error.message[:200]}"
        for path in sorted(folder.glob("*.odps.yaml"))
        for error in validator.iter_errors(settings.read_yaml(path))
    ]
    return said or [*_port_problems()]


def _port_problems() -> Iterator[str]:
    sources = {
        path.name.removesuffix(".odcs.yaml"): path for path in settings.CONTRACTS.glob("outside/*.odcs.yaml")
    }
    versions = {name: contracts.load(name).doc["version"] for name in contracts.names()}
    versions |= {name: settings.read_yaml(path)["version"] for name, path in sources.items()}
    products = upstream.products()
    for product in products:
        for port in (*product.inputs, *product.outputs):
            if port.version != versions.get(port.contract_id):
                has = versions.get(port.contract_id, "no version: there is no such contract")
                yield f"products/{product.id}: {port.contract_id} is at {has}, not {port.version}"
    read = {port.contract_id for product in products for port in product.inputs}
    given = Counter(port.contract_id for product in products for port in product.outputs)
    yield from (f"products: no product reads the source {name}" for name in sorted(sources.keys() - read))
    for name in sorted({*contracts.names("mart"), *given}):
        if given[name] != 1 or name not in contracts.names("mart"):
            yield f"products: {name} has to be a mart, and an output port of one product, not of {given[name]}"
