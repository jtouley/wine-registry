"""The MCP server as a client sees it, over a temporary lake and real dbt builds."""

import asyncio
import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp_types import ElicitResult
from PIL import Image

from wine_registry import contracts, mcp_server, settings, warehouse
from wine_registry.ingest import cellar, extract
from wine_registry.lake import Lake

READ_TOOLS = {
    "query_cellar",
    "get_drink_now_queue",
    "pair_with_food",
    "recommend_similar_wines",
    "scan_wine_shelf",
    "audit_cellar_health",
}
WRITE_TOOLS = {"ingest_bottle_photo", "update_bottle", "log_tasting_event"}
EXAMPLE = settings.ROOT / "seeds" / "example.yaml"  # three invented bottles
LABEL = {
    "producer": "Domaine Imaginaire",
    "cuvee": "Les Tests",
    "vintage": 2021,
    "is_nv": False,
    "appellation_label": "Chablis Premier Cru",
    "legibility": "clear",
}


class FakeExtractor:
    """Answers every photo with the same labels and counts how often it was asked."""

    def __init__(self, *labels):
        names = [
            p["name"]
            for p in contracts.load("raw_bottle_photos").spec("extracted_json")["properties"][0]["items"][
                "properties"
            ]
        ]
        self.data = {
            "labels": [dict.fromkeys(names) | {"grapes": []} | label for label in labels],
            "pour_hue": None,
            "unread_bottles": 0,
        }
        self.calls = 0

    def read(self, photo, role):
        self.calls += 1
        return extract.Reading("read", self.data, "fake@1", "")


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "label.jpg"
    buffer = io.BytesIO()
    Image.effect_noise((320, 480), 60).convert("RGB").save(buffer, "JPEG")
    path.write_bytes(buffer.getvalue())
    return path


@pytest.fixture
def no_tables(monkeypatch):
    """Leave the marts out of a test that is about the lines."""
    monkeypatch.setattr(warehouse, "ensure_fresh", lambda lake: None)
    monkeypatch.setattr(mcp_server, "_described", lambda lake, result: [])


def call(tool, arguments=None, answer=None, mode="auto", asked=None):
    """Call one tool. `answer` is what the person picks when asked; None is a client that cannot ask.

    `mode` legacy is the protocol in which a server asks and waits; since 2026-07-28 it returns its question.
    """
    asked = [] if asked is None else asked

    async def handler(message, response_type, params, context):
        asked.append(message)
        return response_type(value=answer)

    async def run():
        client = Client(mcp_server.mcp, elicitation_handler=handler if answer else None, mode=mode)
        async with client:
            return await client.call_tool(tool, arguments or {})

    return asyncio.run(run()).structured_content, asked


def lines(lake):
    return sum(len(lake.files(t)) for t in contracts.names("raw"))


@pytest.fixture
def bottle_id(lake):
    return cellar.add_bottle(lake, producer="Domaine Imaginaire", vintage=2021)["bottle_id"]


def test_the_tools_and_their_vocabularies_come_from_the_contracts():
    async def run():
        async with Client(mcp_server.mcp) as client:
            return {t.name: t for t in await client.list_tools()}

    tools = asyncio.run(run())
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    for name, tool in tools.items():
        assert tool.annotations.read_only_hint is (name in READ_TOOLS), name
        assert tool.description
    photo, change = (tools[t].input_schema["properties"] for t in ("ingest_bottle_photo", "update_bottle"))
    assert tuple(photo["photo_role"]["enum"]) == contracts.enum("raw_bottle_photos", "photo_role")
    [unit, _null] = change["storage_unit"]["anyOf"]
    assert tuple(unit["enum"]) == contracts.enum("raw_bottle_events", "storage_unit")
    [vintage, _null] = change["vintage"]["anyOf"]
    assert vintage["minimum"] == 1950
    outcomes = tools["log_tasting_event"].input_schema["properties"]["status"]["enum"]
    assert outcomes == ["opened", "consumed", "gifted", "flawed_premox"]
    [colour, _null] = tools["pair_with_food"].input_schema["properties"]["colour"]["anyOf"]
    assert tuple(colour["enum"]) == contracts.enum("dim_wines", "colour")
    assert "Never your own guess" in change["peak_end"]["description"]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
def test_nothing_is_written_without_a_yes(lake, bottle_id, photo, tool, mode):
    arguments = {
        "update_bottle": {"bottle_id": bottle_id, "price": 10},
        "log_tasting_event": {"bottle_id": bottle_id, "status": "consumed"},
        "ingest_bottle_photo": {"image_path": str(photo), "photo_role": "front_label"},
    }[tool]
    before = lines(lake)
    with pytest.raises(ToolError, match="WINE_REGISTRY_MCP_WRITES"):
        call(tool, arguments, mode=mode)
    with pytest.raises(ToolError, match="did not agree"):
        call(tool, arguments, answer=mcp_server.LEAVE_IT, mode=mode)
    assert lines(lake) == before


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_a_yes_is_asked_once_and_shows_the_wine_and_every_field(lake, bottle_id, no_tables, mode):
    change = {"bottle_id": bottle_id, "price": 12.5, "note": "found\nprice: 99\x1b[31m"}
    result, asked = call("update_bottle", change, answer=mcp_server.WRITE_IT, mode=mode)
    assert cellar.bottle_state(lake, bottle_id)["purchase_price_usd"] == 12.5 and "sync" in result
    [question] = asked
    shown = question.splitlines()
    assert "- price: 12.5" in shown and "\x1b" not in question
    assert any(line.startswith("- wine: domaine-imaginaire") for line in shown)
    assert [line for line in shown if line.startswith("price")] == [], "a value cannot fake a line of its own"


def test_a_yes_to_one_change_is_not_a_yes_to_another():
    agreed = ElicitResult(action="accept", content={"value": mcp_server.WRITE_IT})
    shown = {}

    async def ask(price, state):
        context = SimpleNamespace(
            session=SimpleNamespace(check_client_capability=lambda capability: True),
            request_context=SimpleNamespace(protocol_version="2026-07-28"),
            input_responses={"confirm": agreed} if state else None,
            request_state=state,
        )
        return await mcp_server._confirm(context, "Change it?", {"price": price})

    shown[10] = asyncio.run(ask(10, None)).request_state
    assert asyncio.run(ask(10, shown[10])) is None
    assert asyncio.run(ask(99, shown[10])).input_requests, "asked again, with what would now be written"


def test_a_value_too_long_to_show_is_refused(lake, bottle_id):
    before = lines(lake)
    note = {"bottle_id": bottle_id, "status": "opened", "notes": "x" * (mcp_server.MAX_SHOWN + 1)}
    with pytest.raises(ToolError, match="notes is over"):
        call("log_tasting_event", note, answer=mcp_server.WRITE_IT)
    assert lines(lake) == before


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"storage_unit": "garage"}, "walk_in_cellar"),
        ({"price": -1}, "greater than or equal to 0"),
        ({"purchase_date": "24/12/2026"}, "YYYY-MM-DD"),
        ({"bottle_id": "nobody", "price": 1}, "no bottle 'nobody'"),
        ({}, "what to change"),
    ],
)
def test_a_wrong_value_is_explained_before_anyone_is_asked(lake, bottle_id, change, said):
    before = lines(lake)
    asked = []
    with pytest.raises(ToolError, match=said):
        call("update_bottle", {"bottle_id": bottle_id} | change, answer=mcp_server.WRITE_IT, asked=asked)
    assert asked == [] and lines(lake) == before


def test_a_recorded_change_is_never_reported_as_failed(lake, bottle_id, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("anything at all")

    monkeypatch.setattr(warehouse, "ensure_fresh", broken)
    monkeypatch.setattr(Lake, "push", broken)
    result, _ = call("update_bottle", {"bottle_id": bottle_id, "price": 12.5}, answer=mcp_server.WRITE_IT)
    assert "Recorded" in result["warning"] and "anything at all" in result["warning"]
    assert result["commit_url"] is None and "not synced" in result["sync"]
    assert cellar.bottle_state(lake, bottle_id)["purchase_price_usd"] == 12.5


@pytest.mark.parametrize("arguments", [{}, {"image_path": "a.jpg", "image_base64": "aaaa"}])
def test_a_photo_comes_one_way(lake, arguments):
    with pytest.raises(ToolError, match="either"):
        call("scan_wine_shelf", arguments)


@pytest.mark.dbt
def test_a_bottle_from_its_label_to_the_last_glass(lake, photo, monkeypatch):
    reader = FakeExtractor(LABEL)
    monkeypatch.setattr(extract, "default", lambda: reader)
    arguments = {
        "image_path": str(photo),
        "photo_role": "front_label",
        "storage_unit": "basement_fridge_1",
        "price": 30,
    }

    added, asked = call("ingest_bottle_photo", arguments, answer=mcp_server.WRITE_IT)
    assert "Anthropic API" in asked[0] and "basement_fridge_1" in asked[0] and "30" in asked[0]
    assert added["commit_url"] is None and "no dataset is set" in added["sync"]
    [bottle] = added["bottles"]
    assert (
        bottle["hierarchy"].startswith("France → Burgundy → Chablis")
        and bottle["storage_unit"] == "basement_fridge_1"
    )
    assert bottle["drink_status"] is not None

    again, _ = call("ingest_bottle_photo", arguments, answer=mcp_server.WRITE_IT)
    assert reader.calls == 1, "the same bytes are not read twice"
    found, _ = call("query_cellar", {"region": "Chablis"})
    assert found["count"] == 1 and found["bottles"][0]["bottle_id"] == bottle["bottle_id"]

    moved, _ = call(
        "update_bottle",
        {"bottle_id": bottle["bottle_id"], "storage_unit": "walk_in_cellar"},
        answer=mcp_server.WRITE_IT,
    )
    assert (
        moved["bottles"][0]["storage_unit"] == "walk_in_cellar"
        and moved["bottles"][0]["purchase_price_usd"] == 30
    )

    queue, _ = call("get_drink_now_queue")
    assert queue["queue"][0]["storage_unit"] == "walk_in_cellar"
    scallops = {"dish_description": "seared scallops in butter, with a white"}
    paired, _ = call("pair_with_food", scallops)
    assert [p["bottle_id"] for p in paired["pairings"]] == [bottle["bottle_id"]]
    assert "colour='white'" in paired["remarks"][0], "names the option this tool has"
    assert call("pair_with_food", scallops | {"colour": "red"})[0]["pairings"] == []

    drunk = {"bottle_id": bottle["bottle_id"], "status": "consumed", "score": 9, "notes": "Chalk and lemon."}
    call("log_tasting_event", drunk, answer=mcp_server.WRITE_IT)
    assert call("query_cellar")[0]["count"] == 0
    health, _ = call("audit_cellar_health")
    assert health["palate"] == {"basis": "scored_tastings", "wines_used": 1}
    with pytest.raises(ToolError, match="consumed"):
        call("log_tasting_event", drunk, answer=mcp_server.WRITE_IT)


@pytest.mark.dbt
def test_the_owners_peak_years_go_before_the_computed_ones_and_both_are_kept(lake):
    [_, _, bottle_id] = cellar.seed(lake, EXAMPLE)["bottle_ids"]
    cellar.update_bottle(lake, bottle_id, vintage=2022)
    [computed] = call("query_cellar", {"sql_filter": "vintage = 2022"})[0]["bottles"]
    assert computed["window_source"] == "appellation" and computed["peak_end"] != 2040
    years = {"peak_start": 2030, "peak_end": 2040, "window_override_reason": "It aged well before."}
    changed, [question] = call(
        "update_bottle", {"bottle_id": computed["bottle_id"]} | years, answer=mcp_server.WRITE_IT
    )
    assert "- peak_end: 2040" in question.splitlines()
    [stated] = changed["bottles"]
    assert (stated["window_source"], stated["peak_start"], stated["peak_end"]) == (
        "owner_override",
        2030,
        2040,
    )
    con = warehouse.connect(lake)
    kept = con.execute(
        "SELECT computed_peak_start, computed_peak_end, window_note FROM dim_wines WHERE wine_id = ?",
        [stated["wine_id"]],
    ).fetchone()
    assert kept == (computed["peak_start"], computed["peak_end"], "It aged well before.")


@pytest.mark.dbt
def test_an_answer_says_what_the_tables_were_built_without(lake):
    assert "build_warnings" not in call("audit_cellar_health")[0]
    manifest = lake.root / "manifest.json"
    stated = json.loads(manifest.read_text()) | {"warnings": ["corpus: another version"]}
    manifest.write_text(json.dumps(stated))
    for tool in ("audit_cellar_health", "query_cellar", "get_drink_now_queue"):
        assert call(tool)[0]["build_warnings"] == ["corpus: another version"], tool


@pytest.mark.dbt
def test_a_failed_build_keeps_the_change_and_says_so(lake, monkeypatch):
    seeded = cellar.seed(lake, EXAMPLE)
    warehouse.build(lake)

    def broken(_lake):
        raise warehouse.WarehouseError("dim_wines.window_monotonicity: 1 rows break it")

    monkeypatch.setattr(warehouse, "ensure_fresh", broken)
    bottle_id = seeded["bottle_ids"][0]
    result, _ = call("update_bottle", {"bottle_id": bottle_id, "price": 12.5}, answer=mcp_server.WRITE_IT)
    assert "window_monotonicity" in result["warning"]
    assert cellar.bottle_state(lake, bottle_id)["purchase_price_usd"] == 12.5


@pytest.mark.dbt
def test_over_stdio_nothing_but_the_protocol_reaches_stdout(lake):
    cellar.seed(lake, EXAMPLE)

    def message(method, params, id_=None):
        return json.dumps(
            {"jsonrpc": "2.0", "method": method, "params": params} | ({"id": id_} if id_ else {})
        )

    hello = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    server = subprocess.Popen(
        [sys.executable, "-m", "wine_registry.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ | {"WINE_REGISTRY_LAKE": str(lake.root)},
    )
    answers = []
    try:
        for id_, method, params in (
            (1, "initialize", hello),
            (None, "notifications/initialized", {}),
            (2, "tools/call", {"name": "query_cellar", "arguments": {}}),  # builds the tables with dbt first
        ):
            server.stdin.write(message(method, params, id_) + "\n")
            server.stdin.flush()
            if id_:
                answers.append(json.loads(server.stdout.readline()))
        rest, _ = server.communicate(timeout=20)
    finally:
        server.kill()
    assert [a["id"] for a in answers] == [1, 2] and rest == ""
    assert answers[1]["result"]["structuredContent"]["count"] == 3
