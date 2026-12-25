"""Vivino through the catalogue: nothing paid twice, nothing guessed, nothing over budget. No network, no real wine."""

from __future__ import annotations

import fcntl
import json
import traceback
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest

from wine_registry import contracts, settings
from wine_registry.enrichment import vivino
from wine_registry.enrichment.vivino import Client
from wine_registry.lake import Lake

Handler = Callable[[dict[str, Any]], httpx.Response]
WINE = {
    "wine_id": "mas-invente-clos-haut-2020",
    "producer": "Mas Inventé",
    "cuvee": "Clos Haut",
    "appellation_label": "Val Clair",
    "vintage": 2020,
    "colour": "white",
}


def answered(call: dict[str, Any], data: Any, cost: int | None = 5) -> httpx.Response:
    result = {"success": True, "provider": "vivino-com", "capability": call["capability"], "data": data}
    if cost is not None:
        result["creditsCost"] = cost
    return httpx.Response(200, json={"success": True, "data": {"alexandria": [result]}})


def listed(wine_id: int, name: str = "Val Clair Clos Haut", **fields: Any) -> dict[str, Any]:
    base = {"wine_id": wine_id, "name": name, "winery": "Domaine Mas Inventé", "wine_type": "white"}
    return base | {"country": "FR", "region": "Val Clair", "year": None, "rating": 4.1} | fields


def page(*results: dict[str, Any], more: bool = False) -> dict[str, Any]:
    return {"results": list(results), "next": {"page": 2} if more else None}


def detail(wine_id: int, year: int | None = 2020, **fields: Any) -> dict[str, Any]:
    base = {
        "wine_id": wine_id,
        "year": year,
        "wine_name": "Val Clair Clos Haut (Premier Cru)",
        "winery": {"id": 1, "name": "Mas Inventé"},
        "region": {"id": 2, "name": "Val Clair"},
        "country": {"code": "FR", "name": "France"},
        "grapes": ["Chardonnay"],
        "rating": 4.2,
        "ratings_count": 30,
        "wine_rating": 4.0,
        "wine_ratings_count": 900,
        "drinking_window": {"start_year": 2024, "end_year": 2032},
        "price": {"amount": 31.0, "currency": "USD", "bottle_ml": 750, "year": year},
        "taste": {
            "structure": {"acidity": 4.4, "intensity": 2.1, "tannin": None, "sweetness": 1.2},
            "flavors": [
                {"group": "oak", "keywords": ["butter"], "mentions": 3},
                {"group": "citrus_fruit", "keywords": ["lemon", "lime"], "mentions": 40},
            ],
        },
    }
    return base | fields


@pytest.fixture
def client(lake: Lake, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Client]:
    """A client whose service is a function of the call; the calls it got are in `client.asked`."""
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-invented")
    monkeypatch.setattr(vivino.time, "sleep", lambda seconds: None)

    def make(handler: Handler, **options: Any) -> Client:
        asked: list[dict[str, Any]] = []

        def respond(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "api.firecrawl.dev"
            assert request.headers["Authorization"] == "Bearer fc-invented"
            call = json.loads(request.content)["alexandria"]
            asked.append(call)
            return handler(call)

        made = Client(lake, transport=httpx.MockTransport(respond), **options)
        made.asked = asked  # type: ignore[attr-defined]
        return made

    return make


def rows(lake: Lake, folder: Path) -> dict[str, dict[str, Any]]:
    vivino.stage(lake, folder)
    found = duckdb.sql(f"FROM '{folder / 'vivino_wines.parquet'}'").to_arrow_table().to_pylist()
    return {row["vivino_key"]: row for row in found}


@pytest.fixture
def pass_days(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """Set the clock so many days ahead of now."""
    start = settings.utcnow()

    def ahead(days: float) -> None:
        monkeypatch.setattr(settings, "utcnow", lambda: start + timedelta(days=days))

    return ahead


def in_the_cellar(lake: Lake, *wines: dict[str, Any]) -> None:
    """The table a build leaves behind, with these wines in it."""
    columns = contracts.load("dim_wines").columns
    path = lake.root / "warehouse" / "dim_wines.parquet"
    path.parent.mkdir(exist_ok=True)
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE w ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        for wine in wines:
            marks = ", ".join("?" * len(wine))
            con.execute(f"INSERT INTO w ({', '.join(wine)}) VALUES ({marks})", list(wine.values()))
        con.execute(f"COPY w TO '{path}'")


def refusal(error: str, **fields: Any) -> httpx.Response:
    result = {"success": False, "error": error} | fields
    return httpx.Response(200, json={"success": True, "data": {"alexandria": [result]}})


def shown(error: BaseException) -> str:
    """All that a log or a terminal can show of an error, the errors behind it included."""
    return "".join(traceback.format_exception(error, chain=True))


def broken_rules(folder: Path) -> list[Any]:
    """The rules of the contract that the staged file breaks."""
    with duckdb.connect() as con:
        staged = f"read_parquet('{folder / 'vivino_wines.parquet'}')"
        con.execute(f"CREATE TABLE {vivino.MART} AS SELECT * EXCLUDE (text_sha) FROM {staged}")
        return list(contracts.broken_rules(con, [vivino.MART]))


def store(
    lake: Lake, data: Any, *, capability: str = "products/search", days_ago: float = 0, **fields: Any
) -> None:
    now = settings.utcnow() - timedelta(days=days_ago)
    options = fields.pop("options_json", {"query": f"{data}"[:40]})
    row = {
        "lookup_id": vivino._lookup_id(capability, options),
        "capability": capability,
        "options_json": options,
    }
    row |= {"outcome": vivino.ANSWERED, "response_json": data, "fetched_at": now}
    lake.append(vivino.TABLE, [row | fields])


# --- the cache and the budget ---


def test_an_answer_is_stored_as_received_and_never_paid_for_again(lake: Lake, client: Any) -> None:
    data = page(listed(7), more=True) | {"something_new": {"kept": True}}
    first = client(lambda call: answered(call, data))
    first.call("products/search", {"query": "val clair", "page": 1})
    first.call("products/search", {"page": 1, "query": "val clair"})
    assert len(first.asked) == 1, "the order of the options does not matter"
    assert first.asked[0]["options"]["ship_to"] == "US"

    later = client(lambda call: pytest.fail("asked again"))
    line = later.call("products/search", {"query": "val clair", "page": 1})
    assert line["response_json"] == data
    (stored,) = lake.rows(vivino.TABLE)
    assert (stored["outcome"], stored["credits_used"]) == ("answered", 5)
    assert contracts.load(vivino.TABLE).columns.keys() == stored.keys()


def test_stored_answers_need_no_key(lake: Lake, client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client(lambda call: answered(call, page())).call("products/search", {"query": "a"})
    monkeypatch.delenv("FIRECRAWL_API_KEY")
    without = client(lambda call: pytest.fail("asked"))
    without.call("products/search", {"query": "a"})
    with pytest.raises(vivino.NoKey, match="FIRECRAWL_API_KEY"):
        without.call("products/search", {"query": "b"})


@pytest.mark.parametrize("key", ["fc-invented\n", " fc-invented\r\n", "\tfc-invented "])
def test_blanks_around_the_key_are_not_part_of_it(
    client: Any, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    asking = client(lambda call: answered(call, page()))
    monkeypatch.setenv("FIRECRAWL_API_KEY", key)
    asking.call("products/search", {"query": "a"})
    assert len(asking.asked) == 1, "the service checks the header it gets"


@pytest.mark.parametrize(
    "key", ["fc-inv\nented", "fc-inv ented", "fc-inv\x07ented", "fc-inv\u00e9nted", " \n"]
)
def test_what_cannot_be_a_key_is_refused_unsent_and_unquoted(
    lake: Lake, client: Any, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    asking = client(shop)
    monkeypatch.setenv("FIRECRAWL_API_KEY", key)
    with pytest.raises(vivino.NoKey, match="FIRECRAWL_API_KEY") as refused:
        asking.call("products/search", {"query": "a"})
    assert "fc-inv" not in shown(refused.value)
    assert (asking.asked, list(lake.rows(vivino.TABLE))) == ([], [])


def quoted(status: int, content: str) -> Handler:
    return lambda call: httpx.Response(status, text=content)


def raised(error: type[httpx.TransportError]) -> Handler:
    def fail(call: dict[str, Any]) -> httpx.Response:
        raise error("Illegal header value b'Bearer fc-invented'")

    return fail


@pytest.mark.parametrize(
    ("handler", "lines"),
    [
        (raised(httpx.LocalProtocolError), 0),
        (raised(httpx.RemoteProtocolError), 1),
        (quoted(401, '{"error": "Invalid token fc-invented"}'), 0),
        (quoted(401, '{"error": "Invalid token fc-invented", "creditsCost": 5}'), 1),
        (quoted(200, "<p>Bearer fc-invented</p>"), 1),
    ],
)
def test_the_key_is_in_no_error_and_no_stored_line(
    lake: Lake, client: Any, handler: Handler, lines: int
) -> None:
    with pytest.raises(vivino.VivinoError) as failed:
        client(handler).call("products/search", {"query": "a"})
    assert "fc-invented" not in shown(failed.value)
    stored = list(lake.rows(vivino.TABLE))
    assert len(stored) == lines
    assert "fc-invented" not in str(stored)


def test_a_key_quoted_in_a_good_answer_is_not_stored(lake: Lake, client: Any) -> None:
    client(lambda call: answered(call, page(listed(9, name="fc-invented")))).call("products/search", {})
    (line,) = lake.rows(vivino.TABLE)
    assert line["response_json"]["results"][0]["name"] == "[key]"


def test_only_listings_of_offers_grow_old(lake: Lake, client: Any) -> None:
    for capability in ("products/explore", "products/search"):
        store(lake, page(), capability=capability, days_ago=400, options_json={"page": 1, "ship_to": "US"})
    asking = client(lambda call: answered(call, page()))
    asking.call("products/search", {"page": 1})
    asking.call("products/explore", {"page": 1}, refresh=False)
    assert asking.asked == []
    asking.call("products/explore", {"page": 1})
    assert len(asking.asked) == 1


def test_the_monthly_budget_counts_the_lake_and_this_month_only(lake: Lake, client: Any) -> None:
    budget = settings.config("vivino")["monthly_credits"]
    store(lake, page(), credits_used=budget, days_ago=40)
    store(lake, page(listed(1)), credits_used=budget - 8)
    asking = client(lambda call: answered(call, page(), cost=None))
    asking.call("products/search", {"query": "one"})
    with pytest.raises(vivino.BudgetSpent, match="this month"):
        asking.call("products/search", {"query": "two"})
    assert len(asking.asked) == 1, "a call without a stated cost counts as the usual price"


def test_two_clients_share_one_budget(lake: Lake, client: Any) -> None:
    budget = settings.config("vivino")["monthly_credits"]
    store(lake, page(), credits_used=budget - 15)
    first, second = (client(lambda call: answered(call, page())) for _ in range(2))
    first.call("products/search", {"query": "one"})
    second.call("products/search", {"query": "two"})
    first.call("products/search", {"query": "three"})
    for asking in (first, second):
        with pytest.raises(vivino.BudgetSpent, match="this month"):
            asking.call("products/search", {"query": "four"})
    assert sum(line["credits_used"] for line in lake.rows(vivino.TABLE)) == budget


def test_what_another_client_asked_is_not_paid_for_again(client: Any) -> None:
    first, second = (client(lambda call: answered(call, page())) for _ in range(2))
    first.call("products/search", {"query": "one"})
    assert second.call("products/search", {"query": "one"})["response_json"] == page()
    assert second.asked == []


def test_a_new_month_starts_a_new_budget_that_is_counted_too(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 23, 59)
    monkeypatch.setattr(settings, "utcnow", lambda: now)
    monkeypatch.setitem(settings.config("vivino"), "monthly_credits", 10)
    asking = client(lambda call: answered(call, page()))
    for query in ("one", "two"):
        asking.call("products/search", {"query": query})
    now = datetime(2027, 1, 1, 0, 1)
    assert asking.month_credits == 0
    for query in ("three", "four"):
        asking.call("products/search", {"query": query})
    with pytest.raises(vivino.BudgetSpent, match="10 of the 10"):
        asking.call("products/search", {"query": "five"})


def test_a_paid_call_is_made_alone_also_between_programs(lake: Lake, client: Any) -> None:
    """The system keeps such a lock for whole processes; a second handle is refused as another process would be."""

    def respond(call: dict[str, Any]) -> httpx.Response:
        with (lake.root / ".build" / "vivino.lock").open("w") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return answered(call, page())

    asking = client(respond)
    asking.call("products/search", {"query": "one"})
    asking.call("products/search", {"query": "two"})
    assert len(asking.asked) == 2, "it is let go of after each call"


def test_clients_at_work_together_stay_within_the_budget(lake: Lake, client: Any) -> None:
    budget = settings.config("vivino")["monthly_credits"]
    store(lake, page(), credits_used=budget - 40)

    def spend(name: str) -> int:
        asking = client(lambda call: answered(call, page()))
        with pytest.raises(vivino.BudgetSpent):
            for n in range(99):
                asking.call("products/search", {"query": f"{name}{n}"})
        return len(asking.asked)

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(spend, "abcd")) == 8
    assert client(shop).month_credits == budget


def test_calls_are_paced(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(vivino.time, "sleep", waits.append)
    asking = client(lambda call: answered(call, page()))
    asking.call("products/search", {"query": "one"})
    asking.call("products/search", {"query": "two"})
    assert len(waits) == 1 and 5 < waits[0] <= 6, "10 requests a minute"


# --- refusals ---


@pytest.mark.parametrize(
    ("status", "body", "error", "words"),
    [
        (401, {"error": "Unauthorized: Invalid token"}, vivino.AccessRefused, "FIRECRAWL_API_KEY"),
        (402, {"error": "Payment Required"}, vivino.AccessRefused, "no credits"),
        (
            403,
            {"error": "Licensed", "code": "paid_plan_required"},
            vivino.AccessRefused,
            "paid_plan_required",
        ),
        (429, {"error": "Rate limit exceeded"}, vivino.RateLimited, "limits"),
    ],
)
def test_a_refused_account_is_told_what_to_do_and_nothing_is_stored(
    lake: Lake, client: Any, status: int, body: dict[str, Any], error: type[Exception], words: str
) -> None:
    asking = client(lambda call: httpx.Response(status, json={"success": False} | body))
    with pytest.raises(error, match=words) as raised:
        asking.call("products/search", {"query": "a"})
    assert "fc-invented" not in str(raised.value)
    assert list(lake.rows(vivino.TABLE)) == []
    with pytest.raises(error, match=words):
        asking.call("products/search", {"query": "a"})  # at once: what was wrong was not the question


def test_a_refused_question_is_kept_and_not_soon_asked_again(
    lake: Lake, client: Any, pass_days: Callable[[float], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse = client(
        lambda call: httpx.Response(400, json={"success": False, "error": "Unknown grape: Invented"})
    )
    with pytest.raises(vivino.Refused, match="Unknown grape"):
        refuse.call("products/search", {"query": "a"})
    (line,) = lake.rows(vivino.TABLE)
    assert (line["outcome"], line["credits_used"], line["response_json"]["why"]) == ("failed", 0, "refused")
    assert "Unknown grape" in line["response_json"]["body"]

    days = settings.config("vivino")["ask_again_after_days"]["refused"]
    asking = client(lambda call: answered(call, page()))
    pass_days(days - 1)
    at = datetime.fromisoformat(line["fetched_at"])
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):  # it is never the same day in both
        monkeypatch.setenv("WINE_REGISTRY_TIME_ZONE", zone)
        asked, again = settings.day_of(at), settings.day_of(at + timedelta(days=days))
        with pytest.raises(
            vivino.AskedBefore, match=f"asked on {asked}.*refused.*not asked again before {again}"
        ):
            asking.call("products/search", {"query": "a"})
    asking.call("products/search", {"query": "another question"})
    assert len(asking.asked) == 1
    pass_days(days + 1)
    asking.call("products/search", {"query": "a"})
    assert len(asking.asked) == 2


def test_a_short_limit_is_waited_out(client: Any) -> None:
    answers = [httpx.Response(429, headers={"Retry-After": "2"}, json={}), None]
    asking = client(lambda call: answers.pop(0) or answered(call, page()))
    assert asking.call("products/search", {"query": "a"})["response_json"] == page()


def test_a_long_limit_is_not(client: Any) -> None:
    asking = client(lambda call: httpx.Response(429, headers={"Retry-After": "3600"}, json={}))
    with pytest.raises(vivino.RateLimited, match="3600"):
        asking.call("products/search", {"query": "a"})
    assert len(asking.asked) == 1


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://www.firecrawl.dev/app/terms/vivino", "https://www.firecrawl.dev/app/terms/vivino"),
        ("https://firecrawl.dev.example.org/accept", None),
        ("https://evil.example\\@www.firecrawl.dev/terms", None),
        ("https://evil.example/@www.firecrawl.dev/terms", None),
        ("https://www.firecrawl.dev@evil.example/terms", None),
        ("https://www.firecrawl.dev:8443/terms", None),
        ("https://www.firecrawl.dev.evil.example/terms", None),
        ("https://other.firecrawl.dev/terms", None),
        ("http://www.firecrawl.dev/terms", None),
        ("https://www.firecrawl.dev/terms or https://evil.example", None),
        ("https://[bad", None),
        ("https://www.firecrawl.dev", None),
        (7, None),
        (None, None),
    ],
)
@pytest.mark.parametrize("in_the_result", [True, False])
def test_the_owner_is_sent_to_the_terms_and_nothing_is_accepted(
    client: Any, url: str | None, shown: str | None, in_the_result: bool
) -> None:
    terms = {"code": "THIRD_PARTY_DATA_TERMS_REQUIRED", "requiresAction": {"url": url}}
    asking = client(
        lambda call: (
            refusal("Terms", **terms)
            if in_the_result
            else httpx.Response(403, json={"success": False, "error": "Terms"} | terms)
        )
    )
    with pytest.raises(vivino.TermsNotAccepted) as raised:
        asking.call("products/search", {"query": "a"})
    assert raised.value.url == (shown or settings.config("vivino")["terms_page"])
    assert raised.value.url in str(raised.value)
    assert len(asking.asked) == 1


@pytest.mark.parametrize(
    ("body", "stated"),
    [
        ("<html>\x00", None),
        ("", None),
        ("[]", None),
        ('{"success": true, "data": {}}', None),
        ('{"success": true, "data": {"alexandria": [], "creditsCost": 5}}', 5),
        ('{"data": {"alexandria": [{"creditsCost": 7, "data": {"results": "none"}}]}}', 7),
        (
            '{"data": {"alexandria": [{"creditsCost": 0, "data": {"wine_id": 9, "wine_name": "Val Clair"}}]}}',
            0,
        ),
        ('{"data": {"alexandria": [{"creditsCost": 5, "data": {"results": [NaN]}}]}}', None),
        ('{"data": {"alexandria": [{"creditsCost": 5, "data": {"results": ["\\ud800"]}}]}}', None),
    ],
)
def test_an_unreadable_answer_is_kept_and_counted_but_is_not_wine_data(
    lake: Lake,
    client: Any,
    tmp_path: Path,
    pass_days: Callable[[float], None],
    body: str,
    stated: int | None,
) -> None:
    counted = 5 if stated is None else stated
    asking = client(lambda call: httpx.Response(200, content=body.encode()))
    with pytest.raises(vivino.MalformedAnswer, match="kept in the lake"):
        asking.call("products/search", {"query": "a"}, wine_id="mine")
    assert (asking.credits, asking.month_credits) == (counted, counted)

    (line,) = lake.rows(vivino.TABLE)
    assert (line["outcome"], line["credits_used"], line["response_json"]) == (
        "failed",
        stated,
        {"why": "unreadable", "body": body},
    )
    after_a_restart = client(lambda call: answered(call, page()))
    assert after_a_restart.month_credits == counted
    assert after_a_restart.linked == set()
    assert rows(lake, tmp_path) == {}
    assert lake.stage(vivino.TABLE, tmp_path / "raw.parquet") == 1, "the build can read the line back"
    with pytest.raises(vivino.AskedBefore, match="unreadable"):
        after_a_restart.call("products/search", {"query": "a"})
    pass_days(settings.config("vivino")["ask_again_after_days"]["unreadable"] + 1)
    after_a_restart.call("products/search", {"query": "a"})
    assert len(after_a_restart.asked) == 1, "a failure is not an answer to come back to"


def test_failures_use_up_the_budget_of_the_month(lake: Lake, client: Any) -> None:
    budget = settings.config("vivino")["monthly_credits"]
    store(lake, {"body": "<html>"}, outcome=vivino.FAILED, credits_used=budget - 4)
    with pytest.raises(vivino.BudgetSpent, match="this month"):
        client(lambda call: pytest.fail("asked")).call("products/search", {"query": "a"})


def test_a_failure_does_not_take_the_place_of_an_older_answer(
    lake: Lake, client: Any, tmp_path: Path
) -> None:
    options = {"page": 1, "ship_to": "US"}
    store(lake, page(listed(9)), capability="products/explore", days_ago=400, options_json=options)
    asking = client(lambda call: httpx.Response(200, text="<html>"))
    with pytest.raises(vivino.MalformedAnswer):
        asking.call("products/explore", {"page": 1})
    for refresh in (False, True):
        assert asking.call("products/explore", {"page": 1}, refresh=refresh)["outcome"] == "answered"
    assert len(asking.asked) == 1
    assert list(rows(lake, tmp_path)) == ["9:all"]


def test_a_refusal_that_states_a_cost_is_counted(lake: Lake, client: Any) -> None:
    asking = client(lambda call: refusal("Unknown grape: Invented", creditsCost=5))
    with pytest.raises(vivino.Refused, match="Unknown grape"):
        asking.call("products/search", {"query": "a"})
    assert client(shop).month_credits == 5
    assert [line["outcome"] for line in lake.rows(vivino.TABLE)] == ["failed"]


def test_the_outcomes_are_those_of_the_contract() -> None:
    assert set(contracts.enum(vivino.TABLE, "outcome")) == {vivino.ANSWERED, vivino.FAILED}


def test_the_unwrapped_answer_of_the_openapi_file_is_read_too(client: Any) -> None:
    def respond(call: dict[str, Any]) -> httpx.Response:
        body = {"success": True, "capability": call["capability"], "creditsCost": 5, "data": page()}
        return httpx.Response(200, json=body)

    assert client(respond).call("products/search", {"query": "a"})["credits_used"] == 5


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.RemoteProtocolError])
def test_a_call_that_was_sent_and_not_answered_counts_as_spent(
    lake: Lake, client: Any, tmp_path: Path, error: type[Exception]
) -> None:
    def lost(call: dict[str, Any]) -> httpx.Response:
        raise error("no answer")

    with pytest.raises(vivino.AnswerLost, match="may have charged"):
        client(lost).call("products/search", {"query": "a"})
    (line,) = lake.rows(vivino.TABLE)
    assert (line["outcome"], line["response_json"]) == ("failed", {"why": "lost", "body": None})
    assert client(shop).month_credits == 5
    assert rows(lake, tmp_path) == {}


@pytest.mark.parametrize("status", [408, 500, 502, 503, 504, 524])
def test_an_error_of_the_service_or_a_gateway_counts_as_spent(
    lake: Lake, client: Any, pass_days: Callable[[float], None], status: int
) -> None:
    broken = client(lambda call: httpx.Response(status, text="<html>Invented gateway"))
    with pytest.raises(vivino.Unavailable, match=f"{status}.*may have charged"):
        broken.call("products/search", {"query": "a"})
    (line,) = lake.rows(vivino.TABLE)
    assert (line["credits_used"], line["response_json"]) == (
        None,
        {"why": "lost", "body": "<html>Invented gateway"},
    )
    asking = client(lambda call: answered(call, page()))
    assert (broken.credits, broken.month_credits, asking.month_credits) == (5, 5, 5)
    with pytest.raises(vivino.AskedBefore, match="lost"):
        asking.call("products/search", {"query": "a"})
    pass_days(settings.config("vivino")["ask_again_after_days"]["lost"] + 0.1)
    asking.call("products/search", {"query": "a"})
    assert len(asking.asked) == 1


def interrupted(call: dict[str, Any]) -> httpx.Response:
    raise KeyboardInterrupt


def test_a_wait_that_is_interrupted_counts_as_spent(lake: Lake, client: Any) -> None:
    with pytest.raises(KeyboardInterrupt):
        client(interrupted).call("products/search", {"query": "a"})
    assert client(shop).month_credits == 5


def test_a_call_whose_program_was_killed_is_counted_by_the_next_one(
    lake: Lake, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as killed, pytest.raises(KeyboardInterrupt):
        killed.setattr(Client, "_settle", lambda self: None)  # nothing of the program runs any more
        client(interrupted).call("products/search", {"query": "a"})
    assert list(lake.rows(vivino.TABLE)) == []
    later = client(lambda call: answered(call, page()))
    later.call("products/search", {"query": "b"})
    assert (later.credits, later.month_credits) == (5, 10)
    later.call("products/search", {"query": "c"})
    assert later.month_credits == 15, "it is counted once"


def test_an_answer_the_lake_refuses_is_counted(
    lake: Lake, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("wine_registry.lake._LONGEST_LINE", 2000)
    with pytest.raises(contracts.ContractError, match="too long"):
        client(lambda call: answered(call, page(listed(1, name="x" * 3000)))).call("products/search", {})
    assert client(shop).month_credits == 5


def test_a_call_that_was_never_sent_costs_nothing(lake: Lake, client: Any) -> None:
    def unreachable(call: dict[str, Any]) -> httpx.Response:
        raise httpx.ConnectTimeout("no connection")

    with pytest.raises(vivino.Unavailable, match="could not be reached"):
        client(unreachable).call("products/search", {"query": "a"})
    assert list(lake.rows(vivino.TABLE)) == []


# --- one cellar wine ---


def service(*found: dict[str, Any], **details: dict[str, Any]) -> Handler:
    def respond(call: dict[str, Any]) -> httpx.Response:
        if call["capability"] == "products/search":
            return answered(call, page(*found))
        return answered(call, details[f"w{call['options']['wine_id']}"])

    return respond


def test_a_wine_is_matched_and_linked(lake: Lake, client: Any, tmp_path: Path) -> None:
    found = [listed(1, "Val Clair"), listed(2), listed(3, winery="Mas Voisin")]
    asking = client(service(*found, w2=detail(2)))
    result = vivino.lookup_wine(lake, WINE, asking)
    assert result.wine is not None and result.wine["vivino_key"] == "2:2020"
    assert asking.asked[1]["options"] == {"ship_to": "US", "wine_id": 2, "year": 2020}

    staged = rows(lake, tmp_path)
    assert staged["2:2020"]["wine_id"] == WINE["wine_id"]
    assert staged["2:all"]["wine_id"] is None
    assert vivino.lookup_wine(lake, WINE, client(lambda call: pytest.fail("asked"))).wine is not None


@pytest.mark.parametrize(
    ("change", "found", "why"),
    [
        ({}, [listed(1, "Val Clair"), listed(2, "Val Clair Clos Bas")], "close enough"),
        ({}, [listed(1, winery="Mas Invention Lurton")], "close enough"),
        ({"colour": "red"}, [listed(1)], "close enough"),
        ({}, [listed(1), listed(2)], "equally close"),
        ({}, [], "close enough"),
        ({"vintage": 2019}, [listed(1)], "not the vintage 2019"),
        ({"producer": None}, [listed(1)], "not known"),
        ({"cuvee": None, "appellation_label": None}, [listed(1)], "not known"),
    ],
)
def test_a_doubtful_match_is_no_match(
    lake: Lake, client: Any, tmp_path: Path, change: dict[str, Any], found: list[dict[str, Any]], why: str
) -> None:
    result = vivino.lookup_wine(lake, WINE | change, client(service(*found, w1=detail(1), w2=detail(2))))
    assert result.wine is None
    assert why in result.reason
    assert bool(result.candidates) == bool(found and "not known" not in why), "the owner can choose from them"
    assert all(row["wine_id"] is None for row in rows(lake, tmp_path).values())


def test_an_answer_about_another_wine_is_not_linked(lake: Lake, client: Any, tmp_path: Path) -> None:
    other = detail(99, wine_name="Autre Vin", winery={"id": 5, "name": "Mas Voisin"})
    result = vivino.lookup_wine(lake, WINE, client(service(listed(2), w2=other)))
    assert result.wine is None and "not about the wine" in result.reason
    staged = rows(lake, tmp_path)
    assert set(staged) == {"2:all", "99:2020", "99:all"}
    assert all(row["wine_id"] is None for row in staged.values())


def test_a_corrected_wine_is_linked_again_and_nothing_is_paid(
    lake: Lake, client: Any, tmp_path: Path, pass_days: Callable[[float], None]
) -> None:
    asking = client(service(listed(2), w2=detail(2)))
    vivino.lookup_wine(lake, WINE, asking)
    before = rows(lake, tmp_path)["2:2020"]
    pass_days(3)
    corrected = WINE | {"wine_id": "mas-invente-clos-haut-val-clair-2020"}
    for wine in (corrected, WINE, corrected):
        in_the_cellar(lake, wine)
        result = vivino.lookup_wine(lake, wine, asking)
        assert result.wine is not None and result.wine["wine_id"] == wine["wine_id"]
        assert result.reason == "matched on producer, name and vintage"
        assert asking.linked == client(shop).linked == {wine["wine_id"]}
        after = rows(lake, tmp_path)["2:2020"]
        assert after["wine_id"] == wine["wine_id"]
        assert after["fetched_at"] - before["fetched_at"] < timedelta(seconds=1), (
            "its prices are as old as before"
        )
    assert (len(asking.asked), client(shop).month_credits) == (2, 10)


def test_a_link_stays_with_the_first_of_two_wines_of_the_cellar(
    lake: Lake, client: Any, tmp_path: Path
) -> None:
    twin = WINE | {"wine_id": "clos-haut-again"}
    in_the_cellar(lake, WINE, twin)
    asking = client(service(listed(2), w2=detail(2)))
    vivino.lookup_wine(lake, WINE, asking)
    result = vivino.lookup_wine(lake, twin, asking)
    assert result.wine is None and WINE["wine_id"] in result.reason
    assert rows(lake, tmp_path)["2:2020"]["wine_id"] == WINE["wine_id"]


@pytest.mark.parametrize("year", [None, 2021])
def test_a_wine_without_a_vintage_gets_the_figures_of_all_and_is_told_so(
    lake: Lake, client: Any, tmp_path: Path, year: int | None
) -> None:
    result = vivino.lookup_wine(
        lake, WINE | {"vintage": None}, client(service(listed(2), w2=detail(2, year)))
    )
    assert result.wine is not None and result.wine["vivino_key"] == "2:all"
    assert "producer, name and vintage" not in result.reason and "all vintages" in result.reason
    linked = [key for key, row in rows(lake, tmp_path).items() if row["wine_id"]]
    assert linked == ["2:all"]


def test_the_main_wine_of_an_estate_goes_by_the_estate_name(lake: Lake, client: Any) -> None:
    wine = WINE | {"producer": "Château Inventé", "cuvee": None, "appellation_label": "Inventé"}
    found = [
        listed(1, "Château Inventé (Grand Cru)", winery="Château Inventé", region="Inventé"),
        listed(2, "Pavillon du Château Inventé", winery="Château Inventé", region="Inventé"),
    ]
    assert vivino.lookup_wine(lake, wine, client(service(*found, w1=detail(1)))).wine is not None


@pytest.mark.parametrize(
    ("cuvee", "grapes", "listing", "same"),
    [
        ("Clos Haut", ["chardonnay"], "Clos Haut Chardonnay", True),
        ("Clos Haut", ["chardonnay"], "Clos Haut Aligoté", False),
        ("Clos Haut", ["chardonnay", "aligote"], "Clos Haut Aligoté", False),
        ("Clos Haut", [], "Val Clair 'Clos Haut' Blanc", True),
        ("Clos Haut", [], "Val Clair Clos Hauts", True),
        ("Clos Haut", [], "Val Clair Clos Haut Réserve", False),
        ("Lot IV", [], "Val Clair Lot VI", False),
        ("Lot 4", [], "Val Clair Lot 4", True),
        ("Clos Haut (Lot 4)", [], "Val Clair Clos Haut (Lot 9)", False),
        ("Clos Haut (Lot 4)", [], "Val Clair Clos Haut (Lot 4)", True),
        ("Clos Haut Lot 4", [], "Val Clair Clos Haut (Lot IV)", False),
        ("Clos Haut Vieille Réserve n°4", [], "Val Clair Clos Haut Vieille Réserve n°9", False),
        ("Clos Haut", [], "Val Clair Clos Haut (1er Cru)", True),
        ("Clos Haut 1er Cru", [], "Val Clair Premier Cru 'Clos Haut'", True),
    ],
)
def test_grape_and_colour_say_nothing_and_numbers_say_a_lot(
    cuvee: str, grapes: list[str], listing: str, same: bool
) -> None:
    row = {"producer": "Mas Inventé", "name": listing, "region": "Val Clair", "wine_type": "white"}
    # Also a grape nobody stated, when it is the only one the place is planted with.
    for known in ({"grapes": grapes}, {"grapes": [], "usual_grapes": grapes}):
        wine = WINE | {"cuvee": cuvee} | known
        assert bool(vivino._rank(wine, [row], settings.config("vivino")["match"])) == same


# --- the bulk load ---


@pytest.fixture
def plan(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    steps = [
        {"capability": "products/explore", "options": {"grapes": ["Unknown"]}, "pages": 2},
        {"capability": "products/explore", "options": {"grapes": ["Gamay"]}, "pages": 3},
        {"capability": "products/search", "options": {"query": "val clair"}, "pages": 5},
    ]
    config = settings.config("vivino") | {"plan": steps}
    monkeypatch.setattr(settings, "config", lambda name: config)
    return steps


def shop(call: dict[str, Any]) -> httpx.Response:
    options = call["options"]
    if options.get("grapes") == ["Unknown"]:
        return httpx.Response(400, json={"success": False, "error": "Unknown grape: Unknown"})
    if call["capability"] == "products/search":
        return answered(call, page(more=options["page"] < 2))
    return answered(call, page(listed(options["page"], year=2022), more=True))


def test_a_load_stops_at_its_limit_and_goes_on_later(lake: Lake, client: Any, plan: Any) -> None:
    first = client(shop, max_credits=12)
    report = vivino.fill(lake, 12, client=first)
    assert report["credits"] == 10 and "12 credits" in report["stopped"]
    assert "Unknown grape" in report["refused"][0]["why"]
    assert "wine-registry build" in report["cellar"]

    second = client(shop, max_credits=100)
    report = vivino.fill(lake, 100, client=second)
    assert report["stopped"] == "the plan is complete"
    assert [c["options"].get("page") for c in second.asked] == [3, 1, 2], "pages 1 and 2 are in the lake"
    assert "not asked again before" in report["refused"][0]["why"]

    third = client(shop, max_credits=100)
    assert vivino.fill(lake, 100, client=third)["credits"] == 0


def test_a_load_keeps_to_its_limit_with_a_client_of_its_own_too(lake: Lake, client: Any, plan: Any) -> None:
    asking = client(shop)
    asking.call("products/search", {"query": "before"} | {"page": 1})
    report = vivino.fill(lake, 10, client=asking)
    assert (len(asking.asked), report["credits_this_month"]) == (4, 15), "one was refused at no cost"
    assert "limit" in report["stopped"]
    stricter = client(shop, max_credits=5)
    assert vivino.fill(lake, 100, client=stricter)["credits"] == 5


def test_expired_offers_are_asked_again_after_the_new_pages(lake: Lake, client: Any, plan: Any) -> None:
    del plan[0]
    options = {"grapes": ["Gamay"], "page": 1, "ship_to": "US"}
    store(lake, page(more=True), capability="products/explore", days_ago=400, options_json=options)
    asking = client(shop, max_credits=100)
    vivino.fill(lake, 100, client=asking)
    asked = [(c["capability"], c["options"]["page"]) for c in asking.asked]
    assert asked[-1] == ("products/explore", 1) and len(asked) == 5


def test_the_cellar_comes_first(lake: Lake, client: Any, plan: Any) -> None:
    in_the_cellar(lake, WINE)
    asking = client(service(listed(1), w1=detail(1)), max_credits=10)
    report = vivino.fill(lake, 10, client=asking)
    assert report["cellar"] == [
        {
            "wine_id": WINE["wine_id"],
            "found": True,
            "why": "matched on producer, name and vintage",
            "maybe": [],
        }
    ]
    assert vivino.fill(lake, 5, client=client(shop, max_credits=0))["cellar"] == [], "it has its row"


def test_a_wine_without_a_place_is_asked_for_last_and_one_without_a_producer_never(
    lake: Lake, client: Any, plan: Any
) -> None:
    lost = WINE | {"wine_id": "a-lost", "cuvee": "Perdu", "appellation_id": None}
    unread = WINE | {"wine_id": "b-unread", "producer": "Unknown producer", "appellation_id": None}
    in_the_cellar(lake, lost, unread, WINE | {"appellation_id": "somewhere"})
    one_wine = service(listed(1), w1=detail(1))
    asking = client(lambda call: shop(call) if call["capability"].endswith("explore") else one_wine(call))
    report = vivino.fill(lake, 100, client=asking)
    assert [wine["wine_id"] for wine in report["cellar"]] == [WINE["wine_id"], "a-lost", "b-unread"]
    assert report["cellar"][-1]["why"] == "the producer or the name of the wine is not known"
    assert not any("Unknown" in call["options"].get("query", "") for call in asking.asked)


REFUSED = WINE | {"wine_id": "a-first", "producer": "Mas Refusé"}


def test_a_refused_wine_does_not_stop_a_load_and_is_paid_for_once(
    lake: Lake, client: Any, plan: Any, pass_days: Callable[[float], None]
) -> None:
    def respond(call: dict[str, Any]) -> httpx.Response:
        if "Refusé" in call["options"].get("query", ""):
            return refusal("Query not accepted", creditsCost=5)
        return shop(call) if call["options"].get("page") else answered(call, detail(1))

    in_the_cellar(lake, REFUSED, WINE)
    first = client(respond)
    report = vivino.fill(lake, 100, client=first)
    assert [(wine["wine_id"], wine["found"]) for wine in report["cellar"]] == [
        ("a-first", False),
        (WINE["wine_id"], False),
    ]
    assert "Query not accepted" in report["cellar"][0]["why"]
    assert report["stopped"] == "the plan is complete"

    second = client(respond)
    report = vivino.fill(lake, 100, client=second)
    assert (second.asked, report["stopped"]) == ([], "the plan is complete")
    assert "not asked again before" in report["cellar"][0]["why"]

    in_the_cellar(lake, REFUSED | {"producer": "Mas Refusé Corrigé"})
    third = client(respond)
    vivino.fill(lake, 100, client=third)
    assert len(third.asked) == 1, "a corrected label is another question"
    pass_days(settings.config("vivino")["ask_again_after_days"]["refused"] + 1)
    in_the_cellar(lake, REFUSED)
    fourth = client(respond)
    vivino.fill(lake, 100, client=fourth)
    assert fourth.asked[0]["options"]["query"].startswith("Mas Refusé Clos")


@pytest.mark.parametrize("broken", [httpx.Response(200, json={}), httpx.Response(504)])
def test_a_load_that_an_answer_stopped_does_not_begin_with_it_again(
    lake: Lake, client: Any, plan: Any, broken: httpx.Response
) -> None:
    def respond(call: dict[str, Any]) -> httpx.Response:
        return broken if "Refusé" in call["options"].get("query", "") else shop(call)

    in_the_cellar(lake, REFUSED, WINE)
    with pytest.raises(vivino.VivinoError):
        vivino.fill(lake, 100, client=client(respond))
    after = client(respond)
    assert vivino.fill(lake, 100, client=after)["stopped"] == "the plan is complete"
    assert not any("Refusé" in call["options"].get("query", "") for call in after.asked)


def test_the_plan_of_the_repository_can_be_asked() -> None:
    config = settings.config("vivino")
    allowed = {
        "products/explore": {
            "countries",
            "grapes",
            "wine_types",
            "sort",
            "min_rating",
            "price_min",
            "price_max",
        },
        "products/search": {"query"},
    }
    for step in config["plan"]:
        assert step["capability"] in contracts.enum(vivino.TABLE, "capability")
        assert set(step["options"]) <= allowed[step["capability"]]
        assert all(isinstance(c, str) for c in step["options"].get("countries", []))
    pages = sum(step["pages"] for step in config["plan"])
    assert pages * config["credits_per_call"] <= config["monthly_credits"], "one month loads the plan"


# --- the table ---


def test_a_wine_page_gives_the_vintage_and_the_wine_across_vintages(lake: Lake, tmp_path: Path) -> None:
    store(
        lake, detail(9), capability="products/wine", options_json={"wine_id": 9, "year": 2020}, wine_id="mine"
    )
    staged = rows(lake, tmp_path)
    vintage, across = staged["9:2020"], staged["9:all"]
    assert (vintage["rating"], vintage["ratings_count"], vintage["price_usd"]) == (4.2, 30, 31.0)
    assert (vintage["acidity"], vintage["body"], vintage["tannin"], vintage["sweetness"]) == (
        4.4,
        2.1,
        None,
        1.2,
    )
    assert (vintage["window_start"], vintage["window_end"], vintage["wine_id"]) == (2024, 2032, "mine")
    assert vintage["flavour_text"] == "lemon, lime, butter", "the most mentioned group first"
    assert (across["rating"], across["ratings_count"], across["price_usd"]) == (4.0, 900, None)
    assert (across["vintage"], across["window_start"], across["wine_id"]) == (None, None, None)
    columns = duckdb.sql(f"DESCRIBE FROM '{tmp_path / 'vivino_wines.parquet'}'").fetchall()
    assert {c[0]: c[1] for c in columns} == contracts.load("dim_vivino_wines").columns | {
        "text_sha": "VARCHAR"
    }


def test_the_richest_answer_wins_then_the_latest(lake: Lake, tmp_path: Path) -> None:
    store(lake, page(listed(9, rating=3.0)), days_ago=3)
    store(lake, page(listed(9, rating=3.5)), days_ago=1)
    assert rows(lake, tmp_path)["9:all"]["rating"] == 3.5
    store(lake, detail(9), capability="products/wine", days_ago=9, options_json={"wine_id": 9})
    assert rows(lake, tmp_path)["9:all"]["rating"] == 4.0


def test_a_match_holds_when_a_later_answer_without_it_wins(lake: Lake, tmp_path: Path) -> None:
    options = {"wine_id": 9, "year": 2020}
    store(lake, detail(9), capability="products/wine", days_ago=9, options_json=options, wine_id="mine")
    store(lake, detail(9), capability="products/wine", options_json=options | {"ship_to": "FR"})
    assert rows(lake, tmp_path)["9:2020"]["wine_id"] == "mine"


@pytest.mark.parametrize(
    ("price", "dollars"),
    [
        ({"amount": 20.5, "currency": "USD", "bottle_ml": None}, 20.5),
        ({"amount": 20.5, "currency": "EUR", "bottle_ml": 750}, None),
        ({"amount": 45.0, "currency": "USD", "bottle_ml": 1500}, None),
        ({"amount": 20.5, "currency": "USD", "bottle_ml": 750, "year": 2018}, None),
        ({"amount": 0, "currency": "USD"}, None),
        (None, None),
    ],
)
def test_a_price_is_for_one_bottle_of_that_vintage_in_dollars(
    lake: Lake, tmp_path: Path, price: Any, dollars: float | None
) -> None:
    store(lake, page(listed(9, year=2021, price=price)))
    assert rows(lake, tmp_path)["9:2021"]["price_usd"] == dollars


def test_what_is_out_of_range_or_of_another_type_is_null(lake: Lake, tmp_path: Path) -> None:
    odd = listed(9, name="Val\x1b[31m Clair\n", rating=48, ratings_count="many", country="ZZ", year="old")
    store(
        lake, page(odd | {"url": "javascript:alert(1)", "region": 5}, listed(8, name=None), {"wine_id": "x"})
    )
    store(lake, {"results": ["text", None]})
    with pytest.warns(vivino.LeftOutWarning, match="rating 1, ratings_count 1, rows without .* 4, vintage 1"):
        staged = rows(lake, tmp_path)
    assert list(staged) == ["9:all"], "a wine without a name or a number is left out"
    row = staged["9:all"]
    assert "\x1b" not in row["name"] and row["name"].startswith("Val") and row["name"].endswith("Clair")
    assert [row[c] for c in ("rating", "ratings_count", "region", "url", "vintage")] == [None] * 5
    assert (row["country"], row["grapes"], row["foods"]) == ("ZZ", [], [])


def test_a_number_beyond_64_bits_costs_a_value_or_a_wine_and_never_the_build(
    lake: Lake, tmp_path: Path
) -> None:
    store(lake, page(listed(9, ratings_count=10**20), listed(10**20), listed(8)))
    store(lake, detail(7, wine_ratings_count=10**400), capability="products/wine")
    with pytest.warns(vivino.LeftOutWarning, match="ratings_count 2, rows without .* 1, vivino_wine_id 1"):
        staged = rows(lake, tmp_path)
    assert set(staged) == {"9:all", "8:all", "7:2020", "7:all"}
    assert (staged["9:all"]["ratings_count"], staged["9:all"]["rating"]) == (None, 4.1)
    assert lake.stage(vivino.TABLE, tmp_path / "raw.parquet") == 2, (
        "the raw table takes the lines as they are"
    )


def variants(value: Any) -> Iterator[Any]:
    """The value with each part of it, at any depth, replaced by each of the things nobody expects there."""
    yield from (None, True, -1, 0, 0.5, 10**20, 10**400, 1e308, "", "x\x00", [], [None], {}, {"name": 10**20})
    if isinstance(value, dict):
        yield from (value | {key: odd} for key, part in value.items() for odd in variants(part))
    if isinstance(value, list):
        yield from ([odd] for part in value for odd in variants(part))


@pytest.mark.filterwarnings("ignore::wine_registry.enrichment.vivino.LeftOutWarning")
def test_no_stored_answer_can_stop_a_build(lake: Lake, tmp_path: Path) -> None:
    now = settings.utcnow()
    base = {"outcome": vivino.ANSWERED, "fetched_at": now}
    answers = [("products/wine", d) for d in variants(detail(9)) if isinstance(d, dict)]
    answers += [("products/search", d) for d in variants(page(listed(9))) if isinstance(d, dict)]
    answers.append(("products/wine", detail(1)))
    lines = [
        base | {"lookup_id": f"{n:064x}", "capability": capability, "options_json": {}, "response_json": data}
        for n, (capability, data) in enumerate(answers)
    ]
    lake.append(vivino.TABLE, lines)
    assert len(lines) > 500
    staged = rows(lake, tmp_path)
    assert staged["1:2020"]["rating"] == 4.2, "the good answer is there"
    assert broken_rules(tmp_path) == []
    lake.stage(vivino.TABLE, tmp_path / "raw.parquet")


def test_the_grape_filtered_on_is_the_grape_of_the_listing(lake: Lake, tmp_path: Path) -> None:
    store(lake, page(listed(1)), capability="products/explore", options_json={"grapes": ["Gamay"]})
    store(
        lake, page(listed(2)), capability="products/explore", options_json={"grapes": ["Gamay", "Pinot Noir"]}
    )
    staged = rows(lake, tmp_path)
    assert (staged["1:all"]["grapes"], staged["2:all"]["grapes"]) == (["Gamay"], [])
    assert staged["1:all"]["country"] == "France"


def test_the_rows_keep_the_contract(lake: Lake, tmp_path: Path) -> None:
    store(lake, page(listed(1), listed(2, year=2021)))
    store(lake, detail(9), capability="products/wine", options_json={"wine_id": 9, "year": 2020})
    staged = rows(lake, tmp_path)
    assert broken_rules(tmp_path) == []
    assert isinstance(staged["9:2020"]["fetched_at"], datetime)


def test_with_no_lookups_the_file_is_there_and_empty(lake: Lake, tmp_path: Path) -> None:
    assert rows(lake, tmp_path) == {}
