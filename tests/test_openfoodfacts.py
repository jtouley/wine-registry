import httpx
import pytest

from wine_registry import contracts, settings
from wine_registry.enrichment import openfoodfacts

WINE = {
    "categories_tags": [
        "en:beverages",
        "en:alcoholic-beverages",
        "en:wines",
        "en:wines-from-france",
        "en:red-wines",
    ],
    "nutriments": {"alcohol_value": 13, "alcohol_unit": "% vol"},
}


@pytest.fixture
def answers(monkeypatch):
    """Make the service answer with a response or an exception; returns the requests it got."""
    asked = []

    def set_answer(answer):
        def get(url, **options):
            asked.append((url, options))
            if isinstance(answer, Exception):
                raise answer
            answer.request = httpx.Request("GET", url)
            return answer

        monkeypatch.setattr(httpx, "get", get)
        return asked

    return set_answer


def found(**product):
    return httpx.Response(200, json={"status": 1, "product": WINE | product})


def test_a_wine_gives_only_what_a_wine_record_can_hold(answers):
    asked = answers(found(brands="A Supermarket", product_name="Red wine 2019"))
    fields = openfoodfacts.lookup("4006381333931")
    assert fields == {"colour": "red", "country_label": "France", "abv": 13.0}
    assert set(fields) <= set(contracts.load("raw_wine_records").columns)
    [(url, options)] = asked
    assert url.endswith("/4006381333931.json") and options["timeout"] > 0
    assert options["headers"] == {"User-Agent": settings.USER_AGENT}


def test_the_most_specific_place_the_ontology_knows_is_the_appellation(answers):
    answers(found(categories_tags=["en:wines", "fr:meursault", "en:cabernet-sauvignon", "en:getranke"]))
    assert openfoodfacts.lookup("4006381333931")["appellation_label"] == "meursault"


def test_champagne_is_sparkling_and_two_colours_are_none(answers):
    answers(found(categories_tags=["en:wines", "en:champagnes", "en:white-wines", "en:rose-wines"]))
    fields = openfoodfacts.lookup("4006381333931")
    assert fields["is_sparkling"] is True and "colour" not in fields


@pytest.mark.parametrize(
    "nutriments",
    [None, {}, {"alcohol_value": 0, "alcohol_unit": "% vol"}, {"alcohol_value": 9, "alcohol_unit": "g"}],
)
def test_alcohol_is_taken_only_as_percent_by_volume(answers, nutriments):
    answers(found(nutriments=nutriments))
    assert "abv" not in openfoodfacts.lookup("4006381333931")


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"status": 0, "status_verbose": "no code or invalid code"}),
        httpx.Response(404, json={"status": 0}),
        found(categories_tags=["en:spreads"]),
        found(categories_tags=["en:wines", "en:condiments"]),
        found(categories_tags=None),
    ],
)
def test_an_unknown_barcode_or_another_product_is_none(answers, answer):
    answers(answer)
    assert openfoodfacts.lookup("4006381333931") is None


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503, text="<html>"),
        httpx.Response(302, headers={"location": "https://example.com"}),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"status": 1}),
        httpx.ConnectError("no route"),
        httpx.ReadTimeout("slow"),
    ],
)
def test_no_usable_answer_is_a_typed_failure_after_one_attempt(answers, answer):
    asked = answers(answer)
    with pytest.raises(openfoodfacts.OpenFoodFactsError):
        openfoodfacts.lookup("4006381333931")
    assert len(asked) == 1


def test_a_malformed_proxy_is_a_typed_failure_that_does_not_quote_it(answers):
    answers(httpx.InvalidURL("Invalid port: 'FAKE'"))
    with pytest.raises(openfoodfacts.OpenFoodFactsError) as error:
        openfoodfacts.lookup("4006381333931")
    assert "FAKE" not in str(error.value)


def test_only_digits_go_into_the_address(answers):
    asked = answers(found())
    with pytest.raises(ValueError, match="digits"):
        openfoodfacts.lookup("../../secret")
    assert not asked
