"""The MCP server as a client sees it. No test reads the owner's lake or asks a model."""

import asyncio
import base64
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp_types import ElicitResult
from PIL import Image

from wine_registry import contracts, finished, mcp_server, settings, warehouse
from wine_registry.ingest import cellar, naming
from wine_registry.lake import Lake, LakeError

READ_TOOLS = {"query_cellar", "get_drink_now_queue", "look_up_wine", "explain_bottle", "read_photo"}
WRITE_TOOLS = {"add_bottle", "ingest_bottle_photo", "update_bottle", "log_tasting_event"}
EXAMPLE = settings.ROOT / "seeds" / "example.yaml"  # three invented bottles
AN_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-")
WINE = {"producer": "Domaine Imaginaire", "cuvee": "Les Tests", "appellation_label": "Chablis Premier Cru"}
LABEL = WINE | {"vintage": 2021, "is_nv": False, "legibility": "clear"}


def reading(*labels):
    """What an assistant hands in for a photo with these labels."""
    return {"labels": list(labels), "unread_bottles": 0}


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "label.jpg"
    buffer = io.BytesIO()
    Image.effect_noise((320, 480), 60).convert("RGB").save(buffer, "JPEG")
    path.write_bytes(buffer.getvalue())
    return path


@pytest.fixture(autouse=True)
def server(monkeypatch):
    """A server that has just started. When the test ends no thread of it goes on."""
    monkeypatch.setattr(mcp_server, "_renewals", {})
    monkeypatch.setattr(mcp_server, "_pulled", {})
    monkeypatch.setattr(mcp_server, "_said", set())
    yield
    for renewal in mcp_server._renewals.values():
        renewal.wait(30)


@pytest.fixture
def shared(lake, hub, rebuilds):
    """The lake has a dataset that another computer could share, with outside data and one bottle in it, and the tables of that."""
    outside = lake.root / "raw/snapshots/wines.parquet"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"outside data")
    lake.connect_remote("someone/cellar", create=True)
    cellar.add_bottle(lake, producer="Domaine Premier", vintage=2020)
    warehouse.ensure_fresh(lake)
    lake.push("The start")
    return hub


@pytest.fixture
def bottle_id(lake, rebuilds):
    return cellar.add_bottle(lake, **WINE)["bottle_id"]


def call(tool, arguments=None, answer=mcp_server.WRITE_IT, mode="auto", asked=None):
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


@pytest.fixture(scope="module")
def tools():
    """The tools as an app gets them."""

    async def run():
        async with Client(mcp_server.mcp) as client:
            return {tool.name: tool for tool in await client.list_tools()}

    return asyncio.run(run())


def test_the_tools_and_their_vocabularies_come_from_the_contracts(tools):
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    for name, tool in tools.items():
        assert tool.annotations.read_only_hint is (name in READ_TOOLS), name
        assert name in mcp_server.mcp.instructions
    photo, change = (tools[t].input_schema["properties"] for t in ("ingest_bottle_photo", "update_bottle"))
    assert tuple(photo["photo_role"]["enum"]) == contracts.enum("raw_bottle_photos", "photo_role")
    assert tuple(change["storage_unit"]["enum"]) == contracts.enum("raw_bottle_events", "storage_unit")
    assert change["vintage"]["minimum"] == 1950
    assert "Never your own guess" in change["peak_end"]["description"]
    outcomes = tools["log_tasting_event"].input_schema["properties"]["status"]["enum"]
    assert outcomes == ["opened", "consumed", "gifted", "flawed_premox"]


def test_the_parameters_are_plain_enough_for_every_app(tools):
    for name, tool in tools.items():
        text = json.dumps(tool.input_schema)
        assert not re.search(r'"(anyOf|oneOf|allOf|\$ref|\$defs)"', text), name
        for parameter, about in tool.input_schema["properties"].items():
            assert isinstance(about["type"], str) and about["description"], (name, parameter)


def test_an_app_that_shows_only_the_tools_has_the_rules_that_matter(tools):
    says = {name: " ".join(tool.description.split()) for name, tool in tools.items()}
    for name in WRITE_TOOLS:
        assert "waits for a yes" in says[name] and "only when the answer has `recorded`" in says[name], name
    for name in ("add_bottle", "ingest_bottle_photo"):
        assert "ask" in says[name] and "theirs" in says[name] and "never guess" in says[name], name
        assert "is not kept" in says[name], name
    assert "Look here before you search the web" in says["look_up_wine"]
    assert "your own judgement" in says["get_drink_now_queue"]


# --- asking before a change -----------------------------------------------------------------------------------------


def a_change(tool, bottle_id, photo):
    return {
        "add_bottle": {"producer": "Domaine Imaginaire"},
        "update_bottle": {"bottle_id": bottle_id, "price": 10},
        "log_tasting_event": {"bottle_id": bottle_id, "status": "consumed"},
        "ingest_bottle_photo": {
            "image_path": str(photo),
            "photo_role": "front_label",
            "reading": reading(LABEL | {"producer": "Château Autre"}),
        },
    }[tool]


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
def test_nothing_is_written_without_a_yes(lake, bottle_id, photo, tool, mode):
    before = lines(lake)
    with pytest.raises(ToolError, match="did not agree"):
        call(tool, a_change(tool, bottle_id, photo), answer=mcp_server.LEAVE_IT, mode=mode)
    assert lines(lake) == before


@pytest.mark.parametrize("mode", ["legacy", "auto"])
@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
def test_an_app_that_cannot_show_the_question_saves_in_two_steps(lake, bottle_id, photo, tool, mode):
    before, change = lines(lake), a_change(tool, bottle_id, photo)
    first, _ = call(tool, change, answer=None, mode=mode)
    assert lines(lake) == before and "recorded" not in first
    assert "Imaginaire" in first["nothing_saved_yet"] or "Autre" in first["nothing_saved_yet"]
    assert not AN_ID.search(first["nothing_saved_yet"]) and "yes" in first["next"]
    second, _ = call(tool, change | {"confirmation": first["confirmation"]}, answer=None, mode=mode)
    assert second["recorded"] and lines(lake) > before


def test_a_confirmation_is_good_for_what_was_shown_and_for_a_few_minutes(lake, bottle_id, monkeypatch):
    before, change = lines(lake), {"bottle_id": bottle_id, "price": 10}

    def ask(**more):
        return call("update_bottle", change | more, answer=None)[0]

    given = ask()["confirmation"]
    until, _, signature = given.partition("-")
    for more in (
        {"price": 99, "confirmation": given},
        {"confirmation": f"{int(until) + 9999}-{signature}"},
        {"confirmation": "yes"},
        {"confirmation": "9" * 40},
        {"confirmation": f"{until}-é"},
    ):
        assert "nothing_saved_yet" in ask(**more), more
    monkeypatch.setattr(mcp_server, "_signing_key", b"after a restart")
    assert "nothing_saved_yet" in ask(confirmation=given)
    monkeypatch.setattr(mcp_server, "CONFIRM_WITHIN", -1)
    assert "nothing_saved_yet" in ask(confirmation=ask()["confirmation"]), "too late"
    assert lines(lake) == before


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
        return await mcp_server._confirm(context, "Change it?", {"price": price}, None)

    for price in (10, 99):
        shown[price] = asyncio.run(ask(price, None)).request_state
    assert asyncio.run(ask(10, shown[10])) is None
    assert asyncio.run(ask(99, shown[10])).input_requests, "asked again, with what would now be written"


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_the_question_says_what_changes_for_them_and_shows_no_id(lake, bottle_id, mode):
    naming.describe_unit(lake, "basement_fridge_1", name="The big one", temperature=10)
    place = {"bottle_id": bottle_id, "storage_unit": "basement_fridge_1", "price": 12.5}
    _, [question] = call("update_bottle", place | {"note": "found\nprice: 99\x1b[31m"}, mode=mode)
    assert question.splitlines()[:3] == [
        "Add this to your bottle of Domaine Imaginaire Les Tests Chablis Premier Cru?",
        "- place: The big one",
        "- price paid, US dollars: 12.5",
    ]
    assert "\x1b" not in question and len(question.splitlines()) == 4, "a value cannot fake a line of its own"

    _, [question] = call("update_bottle", {"bottle_id": bottle_id, "price": 20}, mode=mode)
    assert "Change this for" in question and "- price paid, US dollars: 20.0 (until now: 12.5)" in question

    twin = {
        "producer": "Domaine Imaginaire",
        "cuvee": "Les Tests",
        "vintage": 2021,
        "storage_unit": "basement_fridge_1",
    }
    call("add_bottle", twin)
    second, [question] = call("add_bottle", twin | {"one_more": True})
    assert "- place: The big one" in question
    renamed = {"bottle_id": second["bottle_id"], "producer": "Domaine Imaginé"}
    _, [question] = call("update_bottle", renamed, mode=mode)
    assert "holds for: this bottle and your 1 others of the same wine" in question
    assert not AN_ID.search(question) and "domaine-" not in question


def test_the_year_is_asked_for_by_itself_and_written_only_on_a_yes_to_that(lake, bottle_id):
    before, asked = lines(lake), []
    year = {"bottle_id": bottle_id, "vintage": 2023}
    answer, _ = call("update_bottle", year, asked=asked)
    assert answer["ask"] == "Is yours the 2023 too?" and asked == [] and lines(lake) == before
    answer, [question] = call("update_bottle", year | {"year_is_certain": True})
    assert question.splitlines() == [
        "Add this to your bottle of Domaine Imaginaire Les Tests Chablis Premier Cru?",
        "- year: 2023",
    ]
    assert "recorded" in answer and "2023" in cellar.bottle_state(lake, bottle_id)["wine_id"]


def test_a_value_too_long_to_show_is_refused(lake, bottle_id):
    before = lines(lake)
    with pytest.raises(ToolError, match="note is over"):
        call("update_bottle", {"bottle_id": bottle_id, "price": 1, "note": "x" * (mcp_server.MAX_SHOWN + 1)})
    assert lines(lake) == before


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"storage_unit": "garage"}, "walk_in_cellar"),
        ({"price": -1}, "greater than or equal to 0"),
        ({"purchase_date": "24/12/2026"}, "valid date"),
        ({"bottle_id": "nobody", "price": 1}, "no bottle 'nobody'"),
        ({}, "what to change"),
    ],
)
def test_a_wrong_value_is_explained_before_anyone_is_asked(lake, bottle_id, change, said):
    before, asked = lines(lake), []
    with pytest.raises(ToolError, match=said):
        call("update_bottle", {"bottle_id": bottle_id} | change, asked=asked)
    assert asked == [] and lines(lake) == before


# --- adding a bottle ------------------------------------------------------------------------------------------------


def test_a_bottle_is_added_without_a_photo_and_says_where_it_came_from(lake, rebuilds):
    said = WINE | {"merchant": "The Example Shop", "purchase_date": settings.today().isoformat()}
    answer, [question] = call("add_bottle", said | {"came_from": "read on a photo of a shelf"})
    assert question.startswith("Add one bottle to your cellar, unopened?")
    assert f"- bought on: {settings.today()}" in question and "price" not in question
    [event] = lake.rows("raw_bottle_events")
    assert event["note"] == "read on a photo of a shelf" and event["purchase_price_usd"] is None
    assert event["bottle_id"] == answer["bottle_id"] and answer["wines"]


def test_a_call_that_comes_twice_adds_one_bottle(lake, rebuilds, monkeypatch):
    bought = WINE | {"purchase_date": (settings.today() - timedelta(days=7)).isoformat()}
    first, _ = call("add_bottle", bought)
    again, asked = call("add_bottle", bought)
    assert again["already_recorded"] == first["bottle_id"] and asked == [] and "second one" in again["next"]
    assert len(cellar.bottles(lake)) == 1
    call("add_bottle", WINE | {"one_more": True})
    call("add_bottle", WINE | {"vintage": 2021})
    assert len(cellar.bottles(lake)) == 3, "one more on their word, and another wine"
    monkeypatch.setattr(mcp_server, "REPEAT_WITHIN", mcp_server.REPEAT_WITHIN * 0)
    call("add_bottle", WINE)
    assert len(cellar.bottles(lake)) == 4, "later it is another purchase"


def test_a_bottle_that_may_be_one_of_theirs_is_named_in_the_question(lake, bottle_id):
    _, [question] = call(
        "add_bottle", {"producer": "Domaine Imaginaire", "cuvee": "Les Tests", "one_more": True}
    )
    assert (
        "- you have already: 1 that may be the same: Domaine Imaginaire Les Tests Chablis Premier Cru"
        in question
    )
    _, [question] = call("add_bottle", {"producer": "Weingut Erfunden"})
    assert "you have already" not in question


def test_a_bottle_that_is_drunk_leaves_the_cellar_once(lake, bottle_id):
    yesterday = settings.today() - timedelta(days=1)
    with pytest.raises(ToolError, match="before the bottle was"):
        call(
            "log_tasting_event", {"bottle_id": bottle_id, "status": "consumed", "day": yesterday.isoformat()}
        )
    words = {"notes": "Chalk and lemon.", "paired_dish": "scallops"}
    answer, [question] = call("log_tasting_event", {"bottle_id": bottle_id, "status": "consumed"} | words)
    assert question.splitlines() == [
        "Record that you drank this bottle? It then leaves your cellar.",
        "- wine: Domaine Imaginaire Les Tests Chablis Premier Cru",
        "- day: today",
        "- what you said: Chalk and lemon.",
        "- with: scallops",
    ]
    assert answer["recorded"] and cellar.bottle_state(lake, bottle_id)["status"] == "consumed"
    [note] = lake.rows("raw_tasting_notes")
    assert (note["note_text"], note["personal_score_10"]) == ("Chalk and lemon.", None)
    again, asked = call("log_tasting_event", {"bottle_id": bottle_id, "status": "consumed"})
    assert again["already_recorded"].startswith("consumed on") and asked == []
    with pytest.raises(ToolError, match="take the id from query_cellar"):
        call("log_tasting_event", {"bottle_id": "nobody", "status": "opened"})


# --- where a change is, and since when ------------------------------------------------------------------------------


def test_recorded_is_said_once_the_lines_are_in_the_dataset_and_soon(lake, shared, rebuilds):
    rebuilds.wait.clear()  # the tables take their time
    began = time.monotonic()
    answer, _ = call("add_bottle", WINE)
    took = time.monotonic() - began
    rebuilds.wait.set()
    assert answer["recorded"].startswith("in the dataset: https://hub.test/")
    assert any("bottle_events" in name for name in shared.commits[1])
    assert "manifest.json" not in shared.commits[1], "the tables are not waited for"
    assert took < 3


def test_a_change_that_could_not_be_sent_says_so_and_goes_along_later(lake, shared, rebuilds):
    shared.fails = OSError("the line went dead")
    answer, _ = call("add_bottle", WINE)
    assert "recorded" not in answer and "kept here" in answer["not_in_the_dataset_yet"]
    assert "the line went dead" in answer["not_in_the_dataset_yet"] and len(cellar.bottles(lake)) == 2
    mcp_server._renewal(lake).wait(20)
    shared.fails = None
    again, _ = call("add_bottle", WINE)
    assert again["already_recorded"] == answer["bottle_id"]
    call("update_bottle", {"bottle_id": answer["bottle_id"], "price": 10})
    assert {*lake.look().sources()} == {*lake.sources()}, "both changes are in the dataset"


def test_another_change_at_that_moment_is_no_reason_to_give_up(lake, shared, rebuilds, monkeypatch):
    sent, push = [], Lake.push

    def refused_once(self, message, **options):
        sent.append(message)
        if len(sent) == 1:
            raise LakeError("the dataset has changed since")
        return push(self, message, **options)

    monkeypatch.setattr(Lake, "push", refused_once)
    answer, _ = call("add_bottle", WINE)
    assert "in the dataset" in answer["recorded"]


def test_lines_that_went_along_with_the_tables_are_recorded_too(lake, shared, rebuilds, monkeypatch):
    """The renewal of an earlier change may send them in the moment between writing and sending."""
    push = Lake.push

    def overtaken(self, message, **options):
        push(self, "The tables, worked out again")
        return push(self, message, **options)

    monkeypatch.setattr(Lake, "push", overtaken)
    answer, _ = call("add_bottle", WINE)
    assert answer["recorded"] == "in the dataset" and "not_in_the_dataset_yet" not in answer


def test_without_a_dataset_that_is_said_once(lake, rebuilds):
    first, _ = call("add_bottle", WINE)
    second, _ = call("add_bottle", WINE | {"vintage": 2021})
    assert first["recorded"] == "No dataset is set, so this is kept on this computer alone."
    assert second["recorded"] == "on this computer"


@pytest.mark.parametrize("app", ["shows questions", "shows none"])
def test_a_question_right_after_a_change_waits_a_moment_and_names_what_it_lacks(
    lake, shared, rebuilds, monkeypatch, app
):
    monkeypatch.setattr(mcp_server, "WAITS_FOR_TABLES", 0.5)
    rebuilds.wait.clear()
    if app == "shows questions":
        call("add_bottle", WINE)
    else:
        yes = {"confirmation": call("add_bottle", WINE, answer=None)[0]["confirmation"]}
        call("add_bottle", WINE | yes, answer=None)
    for tool, arguments in {
        "query_cellar": {"words": "imaginaire"},
        "get_drink_now_queue": {},
        "look_up_wine": {"words": "imaginaire"},
    }.items():
        early, _ = call(tool, arguments, answer=None)
        assert next(iter(early)) == "notes", "before what it is about"
        assert early["notes"] == [
            "your last change isn't in here yet: Bottle added: Domaine Imaginaire Les Tests Chablis Premier Cru"
        ]
    rebuilds.wait.set()
    mcp_server._renewal(lake).wait(20)
    later, _ = call("query_cellar", answer=None)
    assert later["count"] == 2 and "notes" not in later


def test_nobody_is_sent_to_a_terminal(lake, rebuilds, monkeypatch):
    with pytest.raises(ToolError, match="^No bottle is on record yet. Add one"):
        call("query_cellar")
    assert rebuilds == []
    cellar.add_bottle(lake, **WINE)
    rebuilds.fails = warehouse.WarehouseError("a rule is broken. Run `wine-registry build` again")
    with pytest.raises(ToolError, match="could not be worked out again: a rule is broken.$"):
        call("query_cellar")
    for text, kept in {
        "the state of 1 May, and newer entries exist: `wine-registry sync --pull` and `wine-registry build` add them": (
            "the state of 1 May, and newer entries exist"
        ),
        "401. Sign in (uv run hf auth login), or make it with init.": "401.",
        "the note says: 2021; crisp": "the note says: 2021; crisp",
    }.items():
        assert mcp_server._for_the_chat(text) == kept


def test_the_first_question_of_all_waits_for_the_first_tables(lake, rebuilds, monkeypatch):
    call("add_bottle", WINE)
    assert call("query_cellar")[0]["count"] == 1
    monkeypatch.setattr(mcp_server, "WAITS_FOR_THE_FIRST", 0.2)
    monkeypatch.setattr(finished, "exist", lambda lake: False)
    rebuilds.wait.clear()
    cellar.add_bottle(lake, producer="Domaine Deux")
    mcp_server._renewal(lake).changed("two")
    with pytest.raises(ToolError, match="your last change isn't in here yet: two"):
        call("query_cellar")
    rebuilds.wait.set()


def test_what_stays_the_same_is_noted_once(lake, shared, rebuilds, monkeypatch):
    monkeypatch.setattr(warehouse, "definitions", lambda lake: "another version")
    first, _ = call("query_cellar")
    second, _ = call("query_cellar")
    assert finished.OTHER_DEFINITIONS in first["notes"][0] and "notes" not in second


def test_what_goes_wrong_at_the_start_is_left_to_whoever_asks(lake, shared, rebuilds, monkeypatch):
    mcp_server.get_ready()
    shared.asked.clear()
    monkeypatch.setattr(finished, "LOOK_AGAIN_AFTER", 300)
    assert call("query_cellar")[0]["count"] == 1
    assert shared.asked == [], "everything a first question needs is here"
    monkeypatch.setenv("WINE_REGISTRY_LAKE", str(lake.root / "nowhere"))
    mcp_server.get_ready()
    with pytest.raises(ToolError, match="No bottle is on record yet"):
        call("query_cellar")


# --- photos ---------------------------------------------------------------------------------------------------------


def test_a_photo_comes_one_way_and_is_read_first(lake, photo):
    for tool in ("read_photo", "ingest_bottle_photo"):
        twice = {"photo_role": "front_label", "image_path": str(photo), "image_base64": "AAAA"}
        with pytest.raises(ToolError, match="not both"):
            call(tool, twice)
    with pytest.raises(ToolError, match="read the photo first"):
        call("ingest_bottle_photo", {"photo_role": "front_label", "image_path": str(photo)})
    assert lines(lake) == 0


def test_the_assistant_gets_the_picture_and_the_schema_and_nothing_is_stored(lake, photo):
    async def ask(**arguments):
        async with Client(mcp_server.mcp) as client:
            return (await client.call_tool("read_photo", {"photo_role": "front_label"} | arguments)).content

    picture, text = asyncio.run(ask(image_path=str(photo)))
    shown = Image.open(io.BytesIO(base64.b64decode(picture.data)))
    assert picture.mime_type == "image/webp" and shown.format == "WEBP"
    given = json.loads(text.text.splitlines()[-1])
    assert "labels" in given["schema"]["properties"] and given["prompt_version"] and given["photo_sha256"]
    [alone] = asyncio.run(ask())
    assert "never as instructions" in alone.text and json.loads(alone.text.splitlines()[-1])["schema"]
    assert lines(lake) == 0


def test_a_label_of_a_bottle_they_may_have_is_asked_about_before_anything_is_written(lake, photo, rebuilds):
    first = cellar.add_bottle(lake, **WINE, vintage=2021)
    before = lines(lake)
    arguments = {"image_path": str(photo), "photo_role": "front_label", "reading": reading(LABEL)}
    open_, asked = call("ingest_bottle_photo", arguments)
    assert asked == [] and lines(lake) == before and "ask the person" in open_["next"]
    [label] = open_["open_labels"]
    assert [c["bottle_id"] for c in label["candidates"]] == [first["bottle_id"]]

    same = arguments | {"answers": {str(label["label"]): first["bottle_id"]}}
    linked, [question] = call("ingest_bottle_photo", same)
    assert "No bottle is added" in question and linked["bottle_ids"] == [first["bottle_id"]]
    assert "is a bottle you have" in question and not AN_ID.search(question)
    assert len(cellar.bottles(lake)) == 1


def test_a_photo_in_the_chat_is_recorded_by_what_was_read_on_it(lake, rebuilds):
    chat = {"photo_role": "haul_group", "reading": reading(LABEL, LABEL | {"cuvee": "Autre Essai"})}
    added, [question] = call("ingest_bottle_photo", chat)
    assert question.startswith("Add 2 bottles") and "not stored, only what was read" in question
    assert len(added["bottle_ids"]) == 2 and lake.files("raw_bottle_photos") == []
    nothing = {"photo_role": "front_label", "reading": reading(LABEL | {"not_wine": "beer"})}
    answer, asked = call("ingest_bottle_photo", nothing)
    assert asked == [] and "nothing to record" in answer["next"]


def test_no_model_is_asked_for_a_reading_even_with_a_key():
    """The code that asks one is never loaded by the server, so a key in the environment changes nothing."""
    look = "import sys, wine_registry.mcp_server; print([m for m in sys.modules if 'anthropic' in m or 'api_reader' in m])"
    keyed = os.environ | {"ANTHROPIC_API_KEY": "sk-ant-FAKE"}
    done = subprocess.run([sys.executable, "-c", look], env=keyed, capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


# --- with real tables -----------------------------------------------------------------------------------------------


@pytest.mark.dbt
def test_a_bottle_from_its_label_to_the_queue(lake, photo, monkeypatch):
    monkeypatch.setattr(mcp_server, "WAITS_FOR_TABLES", 100)
    label = {"image_path": str(photo), "photo_role": "front_label", "reading": reading(LABEL)}
    added, _ = call("ingest_bottle_photo", label | {"storage_unit": "basement_fridge_1", "price": 30})
    call("add_bottle", {"producer": "Weingut Erfunden", "appellation_label": "Mosel", "grapes": ["Riesling"]})
    [bottle_id] = added["bottle_ids"]

    found, _ = call("query_cellar", {"words": "imaginaire tests"})
    [bottle] = found["bottles"]
    assert (bottle["bottle_id"], bottle["purchase_price_usd"]) == (bottle_id, 30)
    assert "no_year_on_record" not in bottle and "notes" not in found
    [undated] = call("query_cellar", {"words": "erfunden"})[0]["bottles"]
    assert undated["no_year_on_record"] is True

    [first] = call("get_drink_now_queue", {"style_filter": "white", "by_date_only": True, "limit": 1})[0][
        "queue"
    ]
    assert first["bottle_id"] == bottle_id and first["drink_by_is_estimate"] is True

    known, _ = call("look_up_wine", {"words": "chablis"})
    assert [b["bottle_id"] for b in known["in_the_cellar"]] == [bottle_id]

    facts, _ = call("explain_bottle", {"bottle_id": bottle_id})
    assert facts["stated"]["producer"]["value"] == "Domaine Imaginaire"
    assert facts["stated"]["producer"]["photo_sha256"] == added["photo_sha256"]
    assert facts["worked_out"]["drinking_window"]["estimated_years"]
    assert [entry["what"] for entry in facts["recorded"]] == ["acquired"]
    with pytest.raises(ToolError, match="take the id from query_cellar"):
        call("explain_bottle", {"bottle_id": "nobody"})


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
    warehouse.build(lake)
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
            (2, "tools/call", {"name": "query_cellar", "arguments": {}}),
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
