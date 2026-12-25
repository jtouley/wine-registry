"""Open Food Facts: what its volunteers recorded for a barcode.

Data: Open Food Facts (https://world.openfoodfacts.org), under the Open Database License (ODbL) 1.0. Its records for
wine are thin: the brand is often the shop's, the product name often a grape or nothing, and one barcode usually covers
many vintages. So only colour, sparkling, country, alcohol and an appellation the ontology knows are taken, never a
producer, a cuvée or a vintage, and every other source outranks them.
"""

from __future__ import annotations

from typing import Any

import httpx

from .. import ontology, settings


class OpenFoodFactsError(RuntimeError):
    """The lookup got no usable answer. It says nothing about the product."""


def lookup(barcode: str) -> dict[str, Any] | None:
    """Fields of raw_wine_records for a wine, or None when the barcode is unknown or is not a wine's. One attempt."""
    config = settings.config("extraction")["openfoodfacts"]
    if not (barcode.isascii() and barcode.isdigit()):
        raise ValueError(f"a barcode is digits only, not {barcode[:20]!r}")
    try:
        response = httpx.get(
            config["url"].format(barcode=barcode),
            params={"fields": ",".join(config["fields"])},
            headers={"User-Agent": settings.USER_AGENT},
            timeout=config["timeout_seconds"],
        )
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        response.raise_for_status()
        answer = response.json()
        product = answer["product"] if answer["status"] else None
        return _wine_fields(product, config) if product else None
    except httpx.HTTPStatusError as e:
        raise OpenFoodFactsError(f"Open Food Facts answered {e.response.status_code}") from e
    except httpx.HTTPError as e:
        raise OpenFoodFactsError(f"Open Food Facts could not be reached ({type(e).__name__})") from e
    except (
        httpx.InvalidURL,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as e:  # the first: a malformed proxy
        raise OpenFoodFactsError(f"Open Food Facts gave no usable answer ({type(e).__name__})") from e


def _wine_fields(product: dict[str, Any], config: dict[str, Any]) -> dict[str, Any] | None:
    tags = product.get("categories_tags") or []
    if config["wine"] not in tags or set(tags) & set(config["not_wine"]):
        return None
    colours = [colour for colour, names in config["colour"].items() if set(names) & set(tags)]
    countries = [country for country, name in config["country"].items() if name in tags]
    # Tags run from the broadest to the most specific.
    places = [name for tag in tags if ontology.resolve(name := tag.partition(":")[2].replace("-", " "))]
    nutriments = product.get("nutriments") or {}
    abv = nutriments.get("alcohol_value") if nutriments.get("alcohol_unit") == "% vol" else None
    fields = {
        "colour": colours[0] if len(colours) == 1 else None,
        "is_sparkling": True if set(config["sparkling"]) & set(tags) else None,
        "country_label": countries[0] if len(countries) == 1 else None,
        "appellation_label": places[-1] if places else None,
        "abv": float(abv) if isinstance(abv, int | float) and abv > 0 else None,
    }
    return {k: v for k, v in fields.items() if v is not None}
