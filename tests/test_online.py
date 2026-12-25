"""The online server over real HTTP on this computer, with a stand-in for the sign-in of Hugging Face.

Every account, key and wine here is invented. The documents by which apps name themselves are those that they publish.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import io
import json
import multiprocessing
import os
import re
import secrets
import socket
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest
import uvicorn
from conftest import export, wine_shop
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.cimd import CIMDDocument, CIMDFetchError
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp.shared.auth import OAuthClientMetadata
from PIL import Image
from starlette.applications import Starlette
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

from wine_registry import finished, mcp_server, online, sign_in, warehouse
from wine_registry import lake as lake_module
from wine_registry import settings as app_settings
from wine_registry.ingest import cellar
from wine_registry.lake import LakeError
from wine_registry.renewal import Renewal

OWNER, STRANGER = "a" * 24, "b" * 24
DATASET = "someone/cellar"
SECRETS = {
    "HF_TOKEN": "hf_invented_dataset_key",
    "OAUTH_CLIENT_SECRET": "invented-app-secret",
    "SPACE_SIGNING_SECRET": "invented-signing-key-" + "k" * 32,
}
CLAUDE = "https://claude.ai/oauth/mcp-oauth-client-metadata"
CLAUDE_ADDRESS = "https://claude.ai/api/mcp/auth_callback"
CHATGPT = "https://chatgpt.com/oauth/client.json"
VS_CODE = "https://vscode.dev/oauth/client-metadata.json"
CLAUDE_CODE = "https://claude.ai/oauth/claude-code-client-metadata"
# What stands at each address, read on 2026-12-25, without the pictures and pages it links to.
PUBLISHED = {
    CLAUDE: {
        "client_name": "Claude",
        "redirect_uris": [CLAUDE_ADDRESS],
        "token_endpoint_auth_method": "none",
    },
    CHATGPT: {
        "client_name": "ChatGPT",
        "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
        "token_endpoint_auth_method": "private_key_jwt",
        "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
    },
    VS_CODE: {
        "client_name": "Visual Studio Code",
        "redirect_uris": ["http://127.0.0.1:33418/", "https://vscode.dev/redirect"],
        "token_endpoint_auth_method": "none",
    },
    CLAUDE_CODE: {
        "client_name": "Claude Code",
        "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"],
        "token_endpoint_auth_method": "none",
    },
}
ALL = set(online.settings.config("online")["tools"])
WRITING = {"add_bottle", "ingest_bottle_photo", "update_bottle", "log_tasting_event", "take_back"}
WRITING |= {"add_order", "update_order", "note_taste", "save_web_pages", "state_producer"}
BOTTLE = {"producer": "Domaine Imaginaire", "vintage": 2021}
YES = mcp_server.WRITE_IT


@contextmanager
def running(app, port) -> Iterator[None]:
    server = uvicorn.Server(online.web(app, "127.0.0.1", port))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started and thread.is_alive():
        time.sleep(0.01)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(20)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


class HuggingFace:
    """What the server needs of huggingface.co: whoever is signed in there agrees at once."""

    def __init__(self) -> None:
        self.signed_in = OWNER
        self.codes: dict[str, dict[str, str]] = {}
        self.given: list[str] = []  # every code there was: each stands in an address that the browser opened
        self.accounts: dict[str, str] = {}  # by token
        self.asked = 0  # how often the server came with a code
        self.app_has_a_secret = True

    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route("/oauth/authorize", self.authorize),
                Route("/oauth/token", self.token, methods=["POST"]),
                Route("/oauth/userinfo", self.userinfo),
            ]
        )

    async def authorize(self, request):
        asked, code = request.query_params, secrets.token_urlsafe(16)
        self.given.append(code)
        self.codes[code] = {"account": self.signed_in, "challenge": asked["code_challenge"]}
        back = {"code": code, "state": asked["state"]}
        return RedirectResponse(f"{asked['redirect_uri']}?{urlencode(back)}")

    async def token(self, request):
        form = await request.form()
        assert form["client_id"] == "invented-app"
        if self.app_has_a_secret:
            app = base64.b64decode(request.headers["Authorization"].removeprefix("Basic ")).decode()
            assert app == f"invented-app:{SECRETS['OAUTH_CLIENT_SECRET']}"
        self.asked += 1
        code = self.codes.pop(form["code"], None)
        if code is None or challenge(form["code_verifier"]) != code["challenge"]:
            return JSONResponse({"error": "invalid_grant"}, 400)
        token = f"hf_oauth_{secrets.token_urlsafe(16)}"
        self.accounts[token] = code["account"]
        return JSONResponse({"access_token": token, "token_type": "bearer", "expires_in": 28800})

    async def userinfo(self, request):
        account = self.accounts[request.headers["Authorization"].removeprefix("Bearer ")]
        # The stranger has given themselves the owner's name.
        return JSONResponse({"sub": account, "preferred_username": "the-owner", "name": "The Owner"})


@pytest.fixture
def accounts(monkeypatch):
    found, port = HuggingFace(), free_port()
    monkeypatch.setattr(sign_in, "HUGGING_FACE", f"http://127.0.0.1:{port}")
    with running(found.app(), port):
        yield found


@pytest.fixture(autouse=True)
def documents_read(monkeypatch):
    """The documents of the apps, without the internet. What it holds are the addresses that were asked for."""
    asked = []

    async def fetch(self, address):
        asked.append(address)
        if address not in PUBLISHED:
            raise CIMDFetchError("nothing there")
        return CIMDDocument(client_id=address, **PUBLISHED[address])

    monkeypatch.setattr(sign_in.CIMDFetcher, "fetch", fetch)
    return asked


@pytest.fixture
def env(lake, tmp_path, monkeypatch):
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    return SECRETS | {
        "WINE_REGISTRY_URL": f"http://127.0.0.1:{free_port()}",
        "WINE_REGISTRY_DATASET": DATASET,
        "WINE_REGISTRY_OWNER_ID": OWNER,
        "WINE_REGISTRY_STATE": str(tmp_path / "state"),
        "OAUTH_CLIENT_ID": "invented-app",
    }


@pytest.fixture
def settings(env):
    found = online.Online.read(env)
    found.state.mkdir()
    return found


@contextmanager
def serving(settings):
    with running(online.app(settings), urlsplit(settings.url).port):
        yield settings


@pytest.fixture
def online_server(accounts, settings):
    with serving(settings):
        yield settings


@pytest.fixture
def sent_to(settings, hub, monkeypatch):
    """The dataset, held by the stand-in of conftest.py, with the online server connected to it. No table is built."""
    monkeypatch.setattr(Renewal, "_begin", lambda renewal: None)
    online.start(settings)
    return hub


class Browser:
    """The browser of whoever is at the keyboard, and what they click."""

    def __init__(self, online_server):
        self.http = httpx.Client(base_url=online_server.url, trust_env=False, timeout=30)

    def open(self, address, **params):
        """Follow it through the sign-in at Hugging Face, and stop where a page is shown or another site begins."""
        answer = self.http.get(address, params=params or None)
        while answer.is_redirect and self._is_part_of_it(answer.headers["location"]):
            answer = self.http.get(answer.headers["location"])
        return answer

    def _is_part_of_it(self, address):
        ours = (str(self.http.base_url).rstrip("/"), sign_in.HUGGING_FACE)
        return address.startswith("/") or address.startswith(ours)

    def click(self, page, button, at="/authorize", nth=0, **filled):
        """Press a button of the page: send the form that it is in, as a browser does."""
        forms = re.findall(r"<form.*?</form>", page.text, re.DOTALL)
        found = [f for f in forms if f">{button}</button>" in unescape(f)][nth]
        fields = {k: unescape(v) for k, v in re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', found)}
        name, value = re.search(rf'<button name="(\w+)" value="(\w+)">{button}<', unescape(found)).groups()
        return self.http.post(at, data=fields | filled | {name: value})

    def make(self, button, **filled):
        """On the owner's page make a token or a pair, and read what is shown once."""
        page = self.click(self.open("/?sign-in"), button, "/", **filled)
        return [unescape(v) for v in re.findall(r"<code>([^<]+)</code>", page.text)]


class App:
    """An app that wants to connect, with the browser that it opens for the person."""

    def __init__(self, online_server, client_id=CLAUDE, address=CLAUDE_ADDRESS, secret=None, header=False):
        self.server, self.client_id, self.address = online_server, client_id, address
        self.secret, self.header, self.verifier = secret, header, secrets.token_urlsafe(48)
        self.browser = Browser(online_server)
        self.asked = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": address,
            "state": "state-of-the-app",
            "code_challenge": challenge(self.verifier),
            "code_challenge_method": "S256",
            "resource": f"{online_server.url}/mcp",
        }

    @classmethod
    def registered(cls, online_server, address=CLAUDE_ADDRESS, **about):
        """One that registers itself, as anyone can."""
        about = {"client_name": "Some Tool", "token_endpoint_auth_method": "none"} | about
        answer = httpx.post(
            f"{online_server.url}/register", json=about | {"redirect_uris": [address]}, trust_env=False
        )
        assert answer.status_code == 201, answer.text
        given = answer.json()
        return cls(online_server, given["client_id"], address, given.get("client_secret"))

    def open(self, **changed):
        """The page that the person sees when the app sends them here."""
        asked = {k: v for k, v in (self.asked | changed).items() if v is not None}
        return self.browser.open("/authorize", **asked)

    def answer(self, button="Read and save", **changed):
        """What the app is sent back when the person presses that button."""
        back = self.browser.click(self.open(**changed), button).headers["location"]
        assert back.startswith(self.address + "?")
        return dict(parse_qsl(urlsplit(back).query))

    def tokens(self, **form):
        about = {} if self.header else {"client_id": self.client_id}
        if self.secret and not self.header:
            about["client_secret"] = self.secret
        auth = (self.client_id, self.secret) if self.header else None
        return httpx.post(f"{self.server.url}/token", data=about | form, auth=auth, trust_env=False)

    def redeem(self, code):
        form = {"code": code, "redirect_uri": self.address, "code_verifier": self.verifier}
        return self.tokens(grant_type="authorization_code", **form)

    def connect(self, button="Read and save"):
        answer = self.redeem(self.answer(button)["code"])
        assert answer.status_code == 200, answer.text
        return answer.json()

    def renew(self, given):
        return self.tokens(grant_type="refresh_token", refresh_token=given["refresh_token"])


def status(online_server, token=None):
    """How the server answers a call with this token."""
    hello = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{online_server.url}/mcp", json=hello, headers=headers, trust_env=False).status_code


def is_in(online_server, token):
    return status(online_server, token) != 401


def ask(online_server, token, tool=None, arguments=None, answer=None, mode="auto"):
    """The tools it lists, or what one of them answers. `answer` is what the person picks when the server asks."""

    async def handler(message, response_type, params, context):
        return response_type(value=answer)

    async def run():
        async with Client(
            f"{online_server.url}/mcp", auth=token, mode=mode, elicitation_handler=handler if answer else None
        ) as client:
            if tool is None:
                return {t.name: t for t in await client.list_tools()}
            return (await client.call_tool(tool, arguments or {})).structured_content

    return asyncio.run(run())


# --- any app gets in when the owner lets it ---------------------------------------------------------------------------


@pytest.mark.parametrize("published_at", [None, CLAUDE])
def test_the_client_of_the_protocols_own_library_needs_nothing_but_the_address(online_server, published_at):
    """It finds every address by itself, from the 401 on, and registers itself or names its document."""
    app = App(online_server)

    class Store:
        tokens = client = None

        async def get_tokens(self):
            return self.tokens

        async def set_tokens(self, tokens):
            self.tokens = tokens

        async def get_client_info(self):
            return self.client

        async def set_client_info(self, client):
            self.client = client

    async def browser(address):
        app.asked = dict(parse_qsl(urlsplit(address).query))

    async def back():
        answer = await asyncio.to_thread(app.answer)
        return AuthorizationCodeResult(code=answer["code"], state=answer["state"], iss=answer["iss"])

    async def run():
        about = OAuthClientMetadata(redirect_uris=[CLAUDE_ADDRESS], client_name="Some Tool")
        address = f"{online_server.url}/mcp"
        auth = OAuthClientProvider(address, about, Store(), browser, back, client_metadata_url=published_at)
        async with Client(address, auth=auth) as client:
            return {t.name for t in await client.list_tools()}

    assert asyncio.run(run()) == ALL


@pytest.mark.parametrize(
    ("published_at", "address", "goes_to"),
    [
        (CLAUDE, CLAUDE_ADDRESS, "claude.ai"),
        (CHATGPT, "https://chatgpt.com/connector_platform_oauth_redirect", "chatgpt.com"),
        (VS_CODE, "https://vscode.dev/redirect", "vscode.dev"),
        (VS_CODE, "http://127.0.0.1:50123/", sign_in.THIS_DEVICE),
        (CLAUDE_CODE, "http://localhost:41999/callback", sign_in.THIS_DEVICE),
    ],
)
def test_the_apps_get_in_by_the_document_that_they_publish(online_server, published_at, address, goes_to):
    app = App(online_server, published_at, address)
    page = app.open().text
    name = PUBLISHED[published_at]["client_name"]
    assert f"<b>{name}</b>" in page and f"<b>{goes_to}</b>" in page
    assert f"a page of <b>{urlsplit(published_at).netloc}</b>" in page
    given = app.connect()
    assert set(ask(online_server, given["access_token"])) == ALL
    assert is_in(online_server, app.renew(given).json()["access_token"])


def test_an_app_with_a_kind_of_link_of_its_own_gets_in_and_the_whole_address_is_shown(
    online_server, monkeypatch
):
    """By a name with a dot, as RFC 8252 asks, or by one that its maker states and config/online.yaml lists."""
    monkeypatch.setitem(
        online.settings.config("online"), "app_schemes", {"sometool": "https://sometool.example/docs"}
    )
    for address in ("com.example.tool:/signed-in", "sometool://some.where/signed-in"):
        app = App.registered(online_server, address)
        page = app.open().text
        assert (
            f"by a link that begins with {address.split(':')[0]}:" in page
            and f"<code>{address}</code>" in page
        )
        assert is_in(online_server, app.connect()["access_token"])


@pytest.mark.parametrize("header", [False, True])
def test_an_app_that_asks_for_an_id_and_a_secret_gets_in_with_a_pair_of_the_owner(online_server, header):
    """Gemini, as far as its pages say. It is to get the same renewal back each time."""
    client_id, secret = Browser(online_server).make("Make them", name="Gemini")
    address = "https://oauth-redirect.googleusercontent.com/r/invented"
    app = App(online_server, client_id, address, secret, header)
    app.asked["resource"] = None
    page = app.open().text
    assert "<b>Gemini</b>" in page and "<b>oauth-redirect.googleusercontent.com</b>" in page
    assert "does not say which server" in page and f"{online_server.url}/mcp" in page
    given = app.connect()
    for _ in range(3):
        renewed = app.renew(given).json()
        assert renewed["refresh_token"] == given["refresh_token"]
        assert is_in(online_server, renewed["access_token"])
    app.secret = "guessed"
    assert app.renew(given).status_code == 401


def test_a_script_gets_in_with_a_token_that_the_owner_made(online_server, settings):
    browser = Browser(online_server)
    [token] = browser.make("Make a token", name="My script", days="30", choice="read")
    assert set(ask(online_server, token)) == ALL - WRITING
    page = browser.open("/").text
    assert "My script" in page and "It may only read." in page and token not in page
    assert token not in "".join(file.read_text() for file in settings.state.iterdir())
    assert not browser.make("Make a token", name="Forever", days="9999", choice="read")
    browser.click(browser.open("/"), "Disconnect", "/")
    assert not is_in(online_server, token)


def test_a_token_ends_on_its_day(online_server, monkeypatch):
    [token] = Browser(online_server).make("Make a token", name="My script", days="30", choice="save")
    assert set(ask(online_server, token)) == ALL
    now = time.time
    monkeypatch.setattr(time, "time", lambda: now() + 29 * 86400)
    assert is_in(online_server, token)
    monkeypatch.setattr(time, "time", lambda: now() + 31 * 86400)
    assert not is_in(online_server, token)
    assert "My script" not in Browser(online_server).open("/?sign-in").text


def test_what_an_app_reads_before_it_connects(online_server):
    about = httpx.get(f"{online_server.url}{sign_in.METADATA}", trust_env=False).json()
    assert about["code_challenge_methods_supported"] == ["S256"]
    assert about["client_id_metadata_document_supported"] is True
    assert "none" in about["token_endpoint_auth_methods_supported"]
    assert about["registration_endpoint"] == f"{online_server.url}/register"
    # Compared letter by letter by the apps, or the answer is thrown away (RFC 9207).
    assert about["authorization_response_iss_parameter_supported"] is True
    assert App(online_server).answer()["iss"] == about["issuer"]
    resource = httpx.get(f"{online_server.url}/.well-known/oauth-protected-resource/mcp", trust_env=False)
    assert resource.json()["authorization_servers"] == [about["issuer"]]
    assert resource.json()["resource"] == f"{online_server.url}/mcp"


def test_an_app_that_runs_in_a_browser_can_talk_to_the_tools_and_not_read_the_owners_page(online_server):
    asks = {"Origin": "https://an-app.example", "Access-Control-Request-Method": "POST"}
    wants = asks | {"Access-Control-Request-Headers": "authorization,mcp-session-id"}
    allowed = httpx.options(f"{online_server.url}/mcp", headers=wants, trust_env=False)
    assert allowed.status_code == 200 and allowed.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in allowed.headers
    for path in ("/", "/authorize"):
        answer = httpx.get(f"{online_server.url}{path}", headers=asks, trust_env=False)
        assert "access-control-allow-origin" not in answer.headers


# --- nothing without a click of the owner -----------------------------------------------------------------------------


def test_registering_gives_nothing_and_is_not_kept(online_server, settings, documents_read):
    before = sorted(settings.state.iterdir())
    app = App.registered(online_server, token_endpoint_auth_method="client_secret_post")
    assert app.redeem("guessed").json()["error"] == "invalid_grant"
    assert app.renew({"refresh_token": "wr_guessed_guessed"}).json()["error"] == "invalid_grant"
    assert not is_in(online_server, app.secret) and not is_in(online_server, app.client_id)
    assert sorted(settings.state.iterdir()) == before


def test_a_stranger_cannot_make_the_server_look_up_an_address(online_server, documents_read):
    """The document of an app is read once the owner is there, and at no other time."""
    app = App(online_server, "https://inside.example/secret.json")
    first = app.browser.http.get("/authorize", params=app.asked)
    assert first.headers["location"].startswith(sign_in.HUGGING_FACE)
    assert app.redeem("guessed").status_code == 401
    assert httpx.post(
        f"{online_server.url}/revoke", data={"client_id": app.client_id, "token": "x"}, trust_env=False
    )
    assert not documents_read
    assert app.open().status_code == 400 and documents_read == [app.client_id]


def test_nothing_is_let_in_by_opening_a_link(online_server, settings):
    """Also not a tool that was let in before, in a browser where the owner is signed in."""
    app = App(online_server)
    first = app.open()
    assert "You have not connected this before." in first.text
    app.connect()
    again = app.open()
    assert again.status_code == 200 and "location" not in again.headers
    assert "You have connected this already" in again.text and "could be somebody else's" in again.text
    assert "Did you start this yourself" in again.text
    stranger = App.registered(online_server, "https://claude.example/callback", client_name="Claude")
    stranger.browser = app.browser
    page = stranger.open().text
    assert "You have not connected this before." in page and "go by the address" in page
    assert "<b>claude.example</b>" in page
    assert len([f for f in settings.state.iterdir() if f.suffix == ".json"]) == 1


def test_a_page_on_a_host_that_anyone_can_use_is_shown_to_its_end(online_server):
    """A tool of the owner's there makes no other one look known: neither its name nor its host is the same tool."""
    address = "https://script.google.example/macros/s/{}/exec"
    mine = App.registered(online_server, address.format("mine"), client_name="Sheet")
    mine.connect()
    other = App.registered(online_server, address.format("somebody-elses"), client_name="Sheet")
    other.browser = mine.browser
    page = other.open().text
    assert "You have not connected this before." in page
    assert f"<p>The whole address: <code>{address.format('somebody-elses')}</code></p>" in page
    assert address.format("mine") in mine.browser.http.get("/").text, "also in the list"


def test_a_sign_in_comes_back_once(online_server, accounts):
    """Whoever began one could else let this server ask Hugging Face about any number of guesses."""
    browser = App(online_server).browser.http
    begun = dict(parse_qsl(urlsplit(browser.get("/?sign-in").headers["location"]).query))["state"]
    answers = [browser.get("/auth/callback", params={"state": begun, "code": f"guess-{n}"}) for n in range(5)]
    assert [answer.status_code for answer in answers] == [403, 400, 400, 400, 400]
    assert accounts.asked == 1 and "That sign-in is over" in answers[1].text


def test_a_form_that_another_page_sends_is_refused(online_server):
    app = App(online_server)
    app.open()
    for proof in ({}, {"proof": ""}, {"proof": "guessed"}):
        sent = app.browser.http.post("/authorize", data=app.asked | proof | {"choice": "save"})
        assert sent.status_code == 400 and "location" not in sent.headers
        made = app.browser.http.post("/", data=proof | {"do": "token", "name": "x", "days": "30"})
        assert made.status_code == 400 and "wr_" not in made.text
    cookie = app.browser.http.get("/?sign-in").headers.get("set-cookie", "")
    assert not cookie  # signed in already
    fresh = Browser(online_server).http.get("/?sign-in").headers["set-cookie"].lower()
    assert "httponly" in fresh and "samesite=lax" in fresh


def test_a_proof_is_compared_in_a_time_that_tells_nothing(monkeypatch):
    compared, compare = [], sign_in.hmac.compare_digest
    monkeypatch.setattr(sign_in.hmac, "compare_digest", lambda a, b: compared.append((a, b)) or compare(a, b))
    visit = sign_in._Visit(proof="invented")
    with pytest.raises(sign_in.Refused):
        sign_in.SignIn._check(visit, {"proof": "inventor"})
    assert compared == [(b"inventor", b"invented")]


def test_the_owner_can_say_no(online_server):
    answer = App(online_server).answer("Don't connect")
    assert (
        answer["error"] == "access_denied" and answer["state"] == "state-of-the-app" and "code" not in answer
    )


def test_a_name_is_shown_as_text_and_the_page_can_load_nothing(online_server):
    app = App.registered(online_server, client_name="<script>alert(1)</script>\n" + "x" * 200)
    page = app.open()
    assert "<script" not in page.text and "&lt;script&gt;" in page.text and "x" * 61 not in page.text
    rules = page.headers["content-security-policy"]
    assert "default-src 'none'" in rules and "frame-ancestors 'none'" in rules
    assert "form-action" not in rules  # with it a browser stops on the way back to the app
    assert page.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "address",
    [
        "googlechromes://evil.example/callback",  # these open a browser, at an address that the page would not name
        "x-safari-https://evil.example/callback",
        "microsoft-edge:https://evil.example/callback",
        "firefox://open-url?url=https://evil.example/callback",
        "intent://evil.example/callback#Intent;scheme=https;end",
        "view-source:https://evil.example/callback",
        "ms-msdt:/id",
        "sometool://some.where/signed-in",  # not listed, and without a dot
        "http://evil.example/callback",
        "ws://evil.example/callback",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,x",
        "https://claude.ai@evil.example/callback",
        "https://claude.ai/callback#x",
        "https:///callback",  # would be read as a host of the name "callback"
    ],
)
def test_an_address_that_is_not_safe_cannot_be_registered(online_server, address):
    about = {"redirect_uris": [address], "client_name": "Claude"}
    answer = httpx.post(f"{online_server.url}/register", json=about, trust_env=False)
    assert answer.status_code == 400 and answer.json()["error"] == "invalid_redirect_uri"


def test_a_document_cannot_name_such_an_address_either_and_the_person_learns_another_way(
    online_server, monkeypatch
):
    address = "googlechromes://evil.example/callback"
    monkeypatch.setitem(PUBLISHED, CLAUDE, PUBLISHED[CLAUDE] | {"redirect_uris": [address]})
    answer = App(online_server, address=address).open()
    assert answer.status_code == 400 and "location" not in answer.headers
    assert "https address or to this device" in answer.text and "make a token for it" in answer.text


@pytest.mark.parametrize(
    "client_id", ["https://claude.ai@evil.example/x.json", "https://a:b@claude.ai/x.json"]
)
def test_a_tool_cannot_name_itself_by_an_address_with_a_user_in_it(online_server, documents_read, client_id):
    answer = App(online_server, client_id).open()
    assert answer.status_code == 400 and "claude.ai" not in answer.text and not documents_read


def test_the_page_names_the_host_that_vouches_as_it_really_is(online_server, monkeypatch):
    lookalike = "https://cl\u0430ude.ai/tool.json"  # a Cyrillic letter
    monkeypatch.setitem(PUBLISHED, lookalike, PUBLISHED[CLAUDE])
    page = App(online_server, lookalike).open().text
    assert "a page of <b>xn--" in page and "cl\u0430ude" not in page.split("<form")[0]


@pytest.mark.parametrize(
    ("client_id", "address"),
    [
        (CLAUDE, "https://evil.example/callback"),
        (CLAUDE, "https://claude.ai.evil.example/api/mcp/auth_callback"),
        (CLAUDE, "https://claude.ai/api/mcp/auth_callback/../../other"),
        (CLAUDE, "https://claude.ai:8443/api/mcp/auth_callback"),
        (CLAUDE, "http://localhost:1234/callback"),
        (CLAUDE_CODE, "http://localhost:1234/other"),
        (CLAUDE_CODE, "https://localhost:1234/callback"),
        (CLAUDE_CODE, "http://localhost.evil.example:1234/callback"),
    ],
)
def test_a_code_is_sent_to_no_address_that_the_app_did_not_name(online_server, client_id, address):
    answer = App(online_server, client_id, address).open()
    assert answer.status_code == 400 and "location" not in answer.headers


def test_a_lookalike_address_is_shown_as_what_it_is(online_server):
    app = App.registered(
        online_server, "https://cl\u0430ude.ai/callback", client_name="Claude"
    )  # a Cyrillic letter
    assert "xn--" in app.open().text


@pytest.mark.parametrize(
    "changed",
    [
        {"code_challenge": None},
        {"code_challenge_method": "plain"},
        {"response_type": "token"},
        {"client_id": "invented-app"},
        {"resource": "https://evil.example/mcp"},  # its tokens would go there
        {"state": "x" * 4000},
    ],
)
def test_what_is_not_asked_as_it_should_be_ends_on_a_page(online_server, changed):
    answer = App(online_server).open(**changed)
    assert answer.status_code == 400 and "location" not in answer.headers


def test_an_id_that_this_server_did_not_give_is_unknown(online_server):
    app = App.registered(online_server)
    says, mark = app.client_id.split(".")
    about = json.loads(base64.urlsafe_b64decode(says + "=="))
    about[1] = ["https://evil.example/callback"]
    changed = base64.urlsafe_b64encode(json.dumps(about).encode()).rstrip(b"=").decode()
    other = App(online_server, f"{changed}.{mark}", "https://evil.example/callback")
    assert other.open().status_code == 400 and other.redeem("x").json()["error"] == "invalid_client"


# --- nobody but the owner ---------------------------------------------------------------------------------------------


def test_another_account_ends_on_a_page_with_nothing(online_server, accounts):
    accounts.signed_in = STRANGER
    app = App(online_server)
    page = app.open()
    assert page.status_code == 403 and "not their account" in page.text and "Claude" not in page.text
    assert not [c for c in app.browser.http.cookies if "owner" in c]
    mine = app.browser.http.get("/")
    assert "Sign in with Hugging Face" in mine.text and "Connected" not in mine.text


def test_a_stranger_sees_nothing_but_the_way_to_sign_in(online_server):
    app = online.app(online_server)
    assert {r.path for r in app.routes} == {
        *("/", "/healthz", "/authorize", "/token", "/register", "/revoke", "/auth/callback", "/mcp"),
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-protected-resource/mcp",
    }
    assert httpx.get(f"{online_server.url}/healthz", trust_env=False).json() == {"status": "ok"}
    refused = httpx.post(f"{online_server.url}/mcp", trust_env=False)
    assert refused.status_code == 401
    where = f"{online_server.url}/.well-known/oauth-protected-resource/mcp"
    assert where in refused.headers["www-authenticate"]
    for token in (None, "made-up", "wr_a_b", "wr__", SECRETS["HF_TOKEN"], SECRETS["SPACE_SIGNING_SECRET"]):
        assert status(online_server, token) == 401


def test_a_sign_in_begun_in_one_browser_cannot_be_finished_in_another(online_server, monkeypatch):
    def begun(browser):
        there = httpx.get(browser.http.get("/?sign-in").headers["location"], trust_env=False)
        return there.headers["location"]

    first, second = Browser(online_server), Browser(online_server)
    assert second.http.get(begun(first)).status_code == 400
    back, now = begun(first), time.time
    monkeypatch.setattr(time, "time", lambda: now() + sign_in.SIGN_IN_WITHIN + 1)
    assert first.http.get(back).status_code == 400
    monkeypatch.setattr(time, "time", now)
    assert first.http.get(back).status_code == 303


def test_a_tool_is_out_when_the_server_belongs_to_another_account(accounts, settings):
    with serving(settings):
        given = App(settings).connect()
    changed = replace(settings, owner_id=STRANGER)
    with serving(changed):
        assert not is_in(changed, given["access_token"])
        assert App(changed).renew(given).json()["error"] in ("invalid_grant", "invalid_client")


def test_the_sign_in_works_without_a_secret_of_the_app(accounts, env, settings):
    """Hugging Face calls that secret deprecated: one day a Space may not be given any."""
    accounts.app_has_a_secret = False
    without = online.Online.read(env | {"OAUTH_CLIENT_SECRET": ""})
    with serving(without):
        assert is_in(without, App(without).connect()["access_token"])


# --- tokens -----------------------------------------------------------------------------------------------------------


def test_a_token_is_good_for_an_hour_and_its_renewal_until_it_is_not_used(online_server, monkeypatch):
    app, now = App(online_server), time.time
    given = app.connect()
    assert given["expires_in"] == 3600
    monkeypatch.setattr(time, "time", lambda: now() + 3500)
    assert is_in(online_server, given["access_token"])
    monkeypatch.setattr(time, "time", lambda: now() + 3700)
    assert not is_in(online_server, given["access_token"])
    monkeypatch.setattr(time, "time", lambda: now() + 89 * 86400)
    given = app.renew(given).json()
    monkeypatch.setattr(time, "time", lambda: now() + 170 * 86400)
    given = app.renew(given).json()
    monkeypatch.setattr(time, "time", lambda: now() + 261 * 86400)
    assert "access_token" not in app.renew(given).json()


@pytest.mark.parametrize("renewals", [1, 3])
def test_an_old_renewal_ends_the_connection(online_server, monkeypatch, renewals):
    """Somebody has a copy, and renewed it: the app of the owner comes with an older one, or the other way round."""
    app, now = App(online_server), time.time
    given = app.connect()
    newer = app.renew(given).json()
    assert app.renew(given).json() == newer  # the answer was lost on the way, and the app asks again
    for _ in range(1, renewals):
        newer = app.renew(newer).json()
    monkeypatch.setattr(time, "time", lambda: now() + 61)
    assert is_in(online_server, newer["access_token"])
    assert app.renew(given).json()["error"] == "invalid_grant"
    assert not is_in(online_server, newer["access_token"])


def test_a_code_is_good_once_and_only_for_the_app_that_asked(online_server):
    app = App(online_server)
    code = app.answer()["code"]
    other = App.registered(online_server)
    other.verifier = app.verifier
    assert other.redeem(code).json()["error"] == "invalid_grant"
    app.verifier, right = "x" * 48, app.verifier
    assert app.redeem(code).json()["error"] == "invalid_grant"
    app.verifier = right
    assert app.redeem(code).status_code == 200
    assert app.redeem(code).status_code == 400


def test_a_scope_that_an_app_asked_for_is_said_back_and_means_nothing(online_server):
    app = App(online_server)
    app.asked["scope"] = "offline_access write"
    given = app.connect("Only read")
    assert given["scope"] == "offline_access write"
    renewed = app.tokens(
        grant_type="refresh_token", refresh_token=given["refresh_token"], scope="offline_access"
    )
    assert set(ask(online_server, renewed.json()["access_token"])) == ALL - WRITING


@pytest.mark.parametrize("which", ["access_token", "refresh_token"])
def test_an_app_that_says_goodbye_is_out(online_server, which):
    app = App(online_server)
    given = app.connect()
    gone = {"client_id": app.client_id, "token": given[which]}
    assert httpx.post(f"{online_server.url}/revoke", data=gone, trust_env=False).status_code == 200
    assert not is_in(online_server, given["access_token"])
    assert "access_token" not in app.renew(given).json()


def test_a_restart_keeps_what_is_connected_and_a_lost_folder_only_asks_again(accounts, settings, tmp_path):
    with serving(settings):
        given = App(settings).connect()
    (settings.state / "broken.json").write_text("{")
    with serving(settings):
        assert is_in(settings, given["access_token"])
        assert is_in(settings, App(settings).renew(given).json()["access_token"])
    emptied = replace(settings, state=tmp_path / "another")
    emptied.state.mkdir()
    with serving(emptied):
        assert not is_in(emptied, given["access_token"])
        assert is_in(emptied, App(emptied).connect()["access_token"])


def test_a_token_for_another_server_is_refused(accounts, online_server, tmp_path):
    other = replace(online_server, url=f"http://127.0.0.1:{free_port()}", state=tmp_path / "other")
    other.state.mkdir()
    with serving(other):
        given = App(other).connect()
        assert is_in(other, given["access_token"]) and not is_in(online_server, given["access_token"])


# --- the owner's page -------------------------------------------------------------------------------------------------


def test_the_owner_changes_what_a_tool_may_do_and_disconnects_it(online_server):
    app = App(online_server)
    given = app.connect("Only read")
    token, page = given["access_token"], app.browser.open("/")
    assert "claude.ai" in page.text and "It may only read." in page.text
    assert set(ask(online_server, token)) == ALL - WRITING
    app.browser.click(page, "Let it save too", "/")
    assert set(ask(online_server, token)) == ALL
    app.browser.click(app.browser.open("/"), "Let it only read", "/")
    assert set(ask(online_server, token)) == ALL - WRITING
    app.browser.click(app.browser.open("/"), "Disconnect", "/")
    assert not is_in(online_server, token) and "access_token" not in app.renew(given).json()
    assert "Nothing is connected yet." in app.browser.open("/").text


def test_the_page_has_a_link_that_fills_in_the_form_of_claude(online_server):
    page = Browser(online_server).open("/?sign-in").text
    [link] = re.findall(r'href="(https://claude.ai/[^"]+)"', page)
    asked = dict(parse_qsl(urlsplit(unescape(link)).query))
    assert asked["connectorUrl"] == f"{online_server.url}/mcp" and asked["modal"] == "add-custom-connector"


# --- requests of the wrong kind ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/token", "/revoke", "/register", "/authorize"])
def test_an_oversized_form_is_refused(online_server, path):
    for body in (b"x" * (1 << 17), iter([b"x" * (1 << 15)] * 4)):  # the second does not say how long it is
        assert httpx.post(f"{online_server.url}{path}", content=body, trust_env=False).status_code == 413
    assert httpx.post(f"{online_server.url}{path}", content=b"x", trust_env=False).status_code < 500


def test_a_large_call_of_a_tool_is_only_read_with_a_token(accounts, settings, monkeypatch):
    monkeypatch.setitem(online.settings.config("online")["request_bytes"], "tool_call", 1 << 17)
    with serving(settings):
        token = App(settings).connect()["access_token"]
        call = partial(httpx.post, f"{settings.url}/mcp", content=b"x" * (1 << 18), trust_env=False)
        assert call().status_code == 401
        assert call(headers={"Authorization": f"Bearer {token}"}).status_code == 413


def test_a_photo_of_the_largest_phones_is_read_and_a_larger_one_refused_in_words(online_server):
    token = App(online_server).connect("Only read")["access_token"]

    def read(width, height):
        photo = io.BytesIO()
        Image.new("L", (width, height), "white").save(photo, "JPEG")
        given = {"photo_role": "front_label", "image_base64": base64.b64encode(photo.getvalue()).decode()}
        return ask(online_server, token, "read_photo", given)

    read(8160, 6120)
    with pytest.raises(ToolError, match="12000 x 8000 pixels; the limit is 80 million"):
        read(12000, 8000)


def test_strangers_cannot_hold_any_number_of_connections(accounts, settings, monkeypatch):
    monkeypatch.setitem(online.settings.config("online"), "connections", 3)
    at = ("127.0.0.1", urlsplit(settings.url).port)
    with serving(settings):
        held = [socket.create_connection(at) for _ in range(3)]
        for one in held:
            one.sendall(b"POST /register HTTP/1.1\r\nContent-Length: 9\r\n")
        time.sleep(0.3)
        assert httpx.get(f"{settings.url}/healthz", trust_env=False).status_code == 503
        for one in held:
            one.close()
        time.sleep(0.3)
        assert httpx.get(f"{settings.url}/healthz", trust_env=False).status_code == 200


def test_a_stranger_cannot_hold_a_request_open(accounts, settings, monkeypatch):
    monkeypatch.setitem(online.settings.config("online"), "form_seconds", 0.2)
    host = urlsplit(settings.url)
    with serving(settings), socket.create_connection((host.hostname, host.port), timeout=60) as slow:
        slow.sendall(
            f"POST /register HTTP/1.1\r\nHost: {host.netloc}\r\nContent-Length: 9\r\n\r\n{{".encode()
        )
        answer = b"".join(iter(lambda: slow.recv(1000), b""))  # until the server hangs up
    assert b" 408 " in answer and b"connection: close" in answer.lower()


def test_a_request_for_another_host_is_refused(online_server):
    for path in ("/mcp", "/"):
        answer = httpx.post(f"{online_server.url}{path}", headers={"Host": "evil.example"}, trust_env=False)
        assert answer.status_code == 421


# --- the settings -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *((n, "") for n in ("HF_TOKEN", "OAUTH_CLIENT_ID", "WINE_REGISTRY_URL")),
        *((n, "") for n in ("WINE_REGISTRY_OWNER_ID", "SPACE_SIGNING_SECRET", "WINE_REGISTRY_STATE")),
        ("HF_TOKEN", "invented-and-not-in-the-form-of-a-key"),
        ("SPACE_SIGNING_SECRET", "too-short"),
        *(("WINE_REGISTRY_DATASET", value) for value in ("", "cellar")),
        ("WINE_REGISTRY_OWNER_ID", "the-owner"),  # a name can be given up and taken by another
        ("WINE_REGISTRY_URL", "http://cellar.example"),
    ],
)
def test_it_does_not_start_with_a_setting_missing_or_wrong(env, name, value, monkeypatch):
    monkeypatch.setenv(name, value)
    with pytest.raises(online.SettingMissing, match=name) as error:
        online.Online.read(env | {name: value})
    assert not [s for s in (*SECRETS.values(), value) if len(s) > 8 and s in str(error.value)]


def test_a_space_without_a_bucket_does_not_start(settings, hub, monkeypatch):
    """It would run, and forget every connected tool two days later."""
    monkeypatch.setattr(online, "_get_ready", lambda: None)
    monkeypatch.setattr(online, "_on_the_disk_of_the_system", lambda folder: False)
    online.start(replace(settings, in_space=True))
    monkeypatch.setattr(online, "_on_the_disk_of_the_system", lambda folder: True)
    with pytest.raises(online.SettingMissing, match="attach a bucket at /data"):
        online.start(replace(settings, in_space=True))


def test_whether_the_tables_are_the_servers_own_is_said_as_yes_or_no(env, monkeypatch):
    for said, own in (("yes", True), ("no", False), ("", False)):
        monkeypatch.setenv("WINE_REGISTRY_OWNS_TABLES", said)
        assert online.Online.read(env) and online.settings.owns_tables() is own
    monkeypatch.setenv("WINE_REGISTRY_OWNS_TABLES", "true")
    with pytest.raises(online.SettingMissing, match="WINE_REGISTRY_OWNS_TABLES is yes or no"):
        online.Online.read(env)


def test_a_space_knows_its_own_address(env):
    del env["WINE_REGISTRY_URL"]
    env["SPACE_HOST"] = (
        "someone-cellar.hf.space,cellar.example"  # the second one is a name that the owner bought
    )
    found = online.Online.read(env)
    assert found.url == "https://someone-cellar.hf.space" and found.in_space


def test_it_does_not_start_on_a_public_dataset_or_without_a_place_for_the_connections(
    settings, hub, tmp_path
):
    hub.private = False
    with pytest.raises(LakeError, match="public"):
        online.start(settings)
    hub.private, taken = True, tmp_path / "a-file"
    taken.write_text("")
    with pytest.raises(online.SettingMissing, match="WINE_REGISTRY_STATE"):
        online.start(replace(settings, state=taken))


@pytest.mark.parametrize("times", [1, 5])
def test_a_moment_without_a_connection_does_not_end_the_start(settings, hub, monkeypatch, times):
    """Nobody may be there to start it again. After a while it ends and says why: the key may be wrong."""
    monkeypatch.setattr(online, "_get_ready", lambda: None)
    waits, reached = [], hub.repo_info
    monkeypatch.setattr(online.time, "sleep", waits.append)

    def after_a_while(*args, **about):
        if len(waits) < times:
            raise httpx.ConnectError("no route")
        return reached(*args, **about)

    monkeypatch.setattr(hub, "repo_info", after_a_while)
    if times == 1:
        online.start(settings)
        assert mcp_server.Lake().remote == DATASET and waits == [2]
    else:
        with pytest.raises(lake_module.HubError, match="no route"):
            online.start(settings)
        assert waits == [2, 10, 30]


def test_it_does_not_start_without_any_setting(lake, monkeypatch):
    monkeypatch.setattr(online, "close_to_others", lambda: None)  # it would last for the other tests
    for name in ("HF_TOKEN", "OAUTH_CLIENT_ID", "OAUTH_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit, match="Not started"):
        online.main()


# --- the keys ---------------------------------------------------------------------------------------------------------


def _can_read(process: int, found) -> None:
    try:
        found.put(bool(Path(f"/proc/{process}/environ").read_bytes()))
    except PermissionError:
        found.put(False)


def _open_and_then_closed(found) -> None:
    """In a process of its own: what another one of the same user sees of it, before and after it closes itself."""
    if os.getuid() == 0:  # root reads everything: be somebody else, as in the image
        os.setuid(65534)
        ctypes.CDLL(None).prctl(online._PR_SET_DUMPABLE, 1, 0, 0, 0)
    for close in (lambda: None, online.close_to_others):
        close()
        other = multiprocessing.get_context("fork").Process(target=_can_read, args=(os.getpid(), found))
        other.start()
        other.join()


@pytest.mark.skipif(sys.platform != "linux", reason="the server runs in a Linux container")
def test_no_other_process_of_the_same_user_can_read_the_keys():
    fork = multiprocessing.get_context("fork")
    found = fork.Queue()
    server = fork.Process(target=_open_and_then_closed, args=(found,))
    server.start()
    assert [found.get(timeout=30), found.get(timeout=30)] == [True, False]
    server.join(30)


def test_no_key_is_in_a_log_an_answer_or_a_file(capfd, caplog, online_server, accounts):
    # capfd first: a server keeps the output it began with
    app = App(online_server)
    code = app.answer()["code"]
    given = app.redeem(code).json()
    renewed = app.renew(given).json()
    [token] = app.browser.make("Make a token", name="My script", days="30", choice="read")
    _, secret = app.browser.make("Make them", name="Gemini")
    accounts.signed_in = STRANGER
    page = App(online_server).open().text
    # Left out: what this test's own browser says of itself, and the access log, which pytest turns on to read it. If the
    # server had one, it would stand in its output.
    browser = f"HTTP Request: GET {online_server.url}"
    others = [r for r in caplog.records if r.name != "uvicorn.access"]
    others = [r for r in others if not r.getMessage().startswith(browser)]
    said = "\n".join([page, *capfd.readouterr(), *(r.getMessage() for r in others)])
    kept = "".join(file.read_text() for file in online_server.state.iterdir())
    keys = [code, app.verifier, *SECRETS.values(), token, secret, *accounts.accounts, *accounts.given]
    keys += [v for answer in (given, renewed) for k, v in answer.items() if k.endswith("token")]
    assert "Uvicorn running" in said and "Refused a sign-in" in said and "Claude" in kept
    assert not [k for k in keys if k in said or k in kept]


def test_the_programs_that_the_server_starts_get_no_key(monkeypatch):
    for name in (*SECRETS, "ANTHROPIC_API_KEY", "FIRECRAWL_API_KEY", "SOME_PASSWORD"):
        monkeypatch.setenv(name, "invented")
    monkeypatch.setenv("WINE_REGISTRY_AS_OF", "2026-12-25")
    given = online.settings.without_keys()
    assert (
        "invented" not in given.values() and given["WINE_REGISTRY_AS_OF"] == "2026-12-25" and "PATH" in given
    )


# --- what an app can do -----------------------------------------------------------------------------------------------


def lines(files) -> int:
    return sum(name.startswith("raw/") for name in files)


def test_every_tool_of_the_server_is_online_or_left_out_on_purpose():
    """A new tool fails here until it is named in config/online.yaml, or among those left out."""

    async def run():
        async with Client(mcp_server.mcp) as client:
            return {t.name: t.annotations.read_only_hint for t in await client.list_tools()}

    tools, left_out = asyncio.run(run()), set()
    assert set(tools) == ALL | left_out
    assert {name for name, reads in tools.items() if not reads} == WRITING


def test_an_app_that_shows_the_servers_question_saves_after_a_yes(online_server, sent_to):
    token = App(online_server).connect()["access_token"]
    with pytest.raises(ToolError, match="did not agree"):
        ask(online_server, token, "add_bottle", BOTTLE, answer=mcp_server.LEAVE_IT)
    assert not lines(sent_to.files)
    said = ask(online_server, token, "add_bottle", BOTTLE, answer=YES)
    assert "commit/1" in said["recorded"] and lines(sent_to.files)


def test_an_order_is_noted_and_comes_through_an_app_that_shows_no_question(online_server, sent_to):
    token = App(online_server).connect()["access_token"]
    order = {"ordered": [BOTTLE | {"bottles": 12}], "ordered_on": "2026-12-01"}
    for tool, said, asked in (
        ("add_order", order, "Save this order of 12 bottles?"),
        ("update_order", {"what": "arrived", "bottles": 10}, "Record that 10 bottles arrived?"),
    ):
        before = lines(sent_to.files)
        shown = ask(online_server, token, tool, said)
        assert asked in shown["nothing_saved_yet"] and lines(sent_to.files) == before
        done = ask(online_server, token, tool, said | {"confirmation": shown["confirmation"]})
        assert "commit/" in done["recorded"] and lines(sent_to.files) > before
    again = ask(online_server, token, "update_order", {"what": "arrived", "bottles": 10})
    assert again["on_record"] == 10 and "did more come?" in again["ask"]


def test_who_made_a_wine_is_said_in_a_later_chat_without_its_photo(online_server, sent_to):
    unnamed = {"cuvee": "Essai Sans Nom", "vintage": 2019, "legibility": "clear"}
    file = io.BytesIO()
    Image.new("RGB", (30, 40), "beige").save(file, "PNG")
    photo = {
        "photo_role": "haul_group",
        "purpose": "past",
        "image_base64": base64.b64encode(file.getvalue()).decode(),
        "reading": {"labels": [BOTTLE | {"legibility": "clear"}, unnamed], "unread_bottles": 0},
    }
    token = App(online_server).connect()["access_token"]
    assert "commit/" in ask(online_server, token, "ingest_bottle_photo", photo, answer=YES)["recorded"]

    token, before = App(online_server).connect()["access_token"], lines(sent_to.files)
    said = {"producer": "Mas Essai"}
    shown = ask(online_server, token, "state_producer", said)
    assert "2019 Mas Essai Essai Sans Nom" in shown["nothing_saved_yet"] and lines(sent_to.files) == before
    done = ask(online_server, token, "state_producer", said | {"confirmation": shown["confirmation"]})
    assert "commit/" in done["recorded"] and lines(sent_to.files) > before
    with pytest.raises(ToolError, match="No such label on record"):
        ask(online_server, token, "state_producer", said)


# In the older protocol a question of the server needs a session, and none is kept here: then it is asked in the chat.
@pytest.mark.parametrize(("mode", "answer"), [("auto", None), ("legacy", None), ("legacy", YES)])
def test_any_other_app_saves_with_what_it_was_shown_and_not_without(online_server, sent_to, mode, answer):
    token = App(online_server).connect()["access_token"]
    add = partial(ask, online_server, token, "add_bottle", answer=answer, mode=mode)
    shown = add(BOTTLE)
    assert "Domaine Imaginaire" in shown["nothing_saved_yet"] and not lines(sent_to.files)
    assert "nothing_saved_yet" in add(BOTTLE | {"vintage": 2020, "confirmation": shown["confirmation"]})
    assert not lines(sent_to.files)
    assert "recorded" in add(BOTTLE | {"confirmation": shown["confirmation"]})


@pytest.mark.parametrize(
    "now, said, day",
    [
        ("2026-12-25T00:30", "yesterday", "2026-12-24"),
        ("2026-12-24T23:30", "today", "2026-12-24"),  # in UTC it is the 25th already
        ("2026-12-24T23:30", "yesterday", "2026-12-23"),
    ],
)
def test_we_had_this_last_night_is_the_day_where_the_owner_is(online_server, sent_to, clock, now, said, day):
    """The server may run in another part of the world."""
    clock(now)
    photo = partial(ask, online_server, App(online_server).connect()["access_token"], "ingest_bottle_photo")
    label = BOTTLE | {"is_nv": False, "legibility": "clear"}
    drunk = {"photo_role": "front_label", "purpose": "past", "day": said}
    drunk["reading"] = {"labels": [label], "unread_bottles": 0}
    shown = photo(drunk)
    assert f"- day: {day}" in shown["nothing_saved_yet"] and not lines(sent_to.files)
    assert "recorded" in photo(drunk | {"confirmation": shown["confirmation"]})
    [note] = mcp_server.Lake().rows("raw_tasting_notes")
    assert app_settings.day_of(note["opened_at"]).isoformat() == day
    tomorrow = photo(drunk | {"day": "2026-12-26"})
    assert "is still to come. Which day was it?" in tomorrow["ask"]


@pytest.mark.parametrize("more", [{}, {"one_more": True}])
def test_a_call_that_is_sent_again_saves_nothing_twice(online_server, sent_to, more):
    """The answer was lost on the way, and the app sends the same call. A yes counts for one bottle."""
    add = partial(ask, online_server, App(online_server).connect()["access_token"], "add_bottle")
    agreed = BOTTLE | more | {"confirmation": add(BOTTLE | more)["confirmation"]}
    with ThreadPoolExecutor() as pool:
        said = [*pool.map(add, [agreed] * 4), add(agreed)]
    assert len(cellar.bottles(mcp_server.Lake())) == 1, said


def test_a_yes_that_was_used_or_not_counts_for_nothing_after_a_restart(online_server, sent_to, monkeypatch):
    """What signs them and what remembers the used ones are gone together, so none can be used a second time."""
    add = partial(ask, online_server, App(online_server).connect()["access_token"], "add_bottle")
    used, unused = (
        BOTTLE | more | {"confirmation": add(BOTTLE | more)["confirmation"]}
        for more in ({}, {"vintage": 2019})
    )
    assert "recorded" in add(used)
    had = dict(sent_to.files)
    monkeypatch.setattr(mcp_server, "_confirmations", type(mcp_server._confirmations)())
    for yes in (used, unused):
        assert "recorded" not in add(yes)
    assert sent_to.files == had and len(cellar.bottles(mcp_server.Lake())) == 1


def test_a_change_can_be_taken_back(online_server, sent_to):
    token = App(online_server).connect()["access_token"]
    added = ask(online_server, token, "add_bottle", BOTTLE, answer=YES)
    undone = ask(online_server, token, "take_back", {"change_id": added["change_id"]}, answer=YES)
    assert "recorded" in undone and "Imaginaire" in json.dumps(undone["taken_back"], ensure_ascii=False)


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_a_chat_goes_on_after_a_restart(accounts, settings, mode):
    """A Space sleeps after two quiet days, and starts anew with the next question."""

    async def run():
        async with Client(f"{settings.url}/mcp", auth=token, mode=mode) as client:
            before = await client.list_tools()
            running_now[0].__exit__(None, None, None)
            running_now[0] = serving(settings)
            running_now[0].__enter__()
            return before == await client.list_tools()

    running_now = [serving(settings)]
    running_now[0].__enter__()
    try:
        token = App(settings).connect()["access_token"]
        assert asyncio.run(run())
    finally:
        running_now[0].__exit__(None, None, None)


def test_a_tool_that_may_only_read_neither_sees_nor_can_call_one_that_writes(online_server, sent_to):
    token = App(online_server).connect("Only read")["access_token"]
    assert set(ask(online_server, token)) == ALL - WRITING
    given = {
        "add_bottle": BOTTLE,
        "ingest_bottle_photo": {"photo_role": "front_label", "reading": {}},
        "update_bottle": {"bottle_id": "b", "price": 1},
        "log_tasting_event": {"bottle_id": "b", "status": "consumed"},
        "note_taste": {"words": "Cava is dull"},
        "take_back": {},
        "add_order": {"ordered": [BOTTLE | {"bottles": 2}]},
        "update_order": {"what": "arrived"},
        "save_web_pages": {"pages": [{}]},
        "state_producer": {"producer": "Domaine Imaginaire"},
    }
    assert set(given) == WRITING
    for tool, arguments in given.items():
        with pytest.raises(ToolError, match="insufficient permissions"):
            ask(online_server, token, tool, arguments, answer=YES)
    assert not lines(sent_to.files)


@pytest.mark.parametrize("dataset", ["fails", "never answers"])
def test_a_change_that_did_not_reach_the_dataset_is_called_not_saved(
    online_server, sent_to, monkeypatch, dataset
):
    token = App(online_server).connect()["access_token"]
    ask(online_server, token, "add_bottle", BOTTLE | {"vintage": 2020}, answer=YES)
    if dataset == "fails":
        sent_to.fails = OSError("the line was cut")
    else:
        goes_silent(sent_to, monkeypatch)
    said = ask(online_server, token, "add_bottle", BOTTLE, answer=YES)
    sent_to.answers.set()
    assert "recorded" not in said and said["not_in_the_dataset_yet"].startswith("NOT SAVED YET")
    assert "lost if the server restarts" in said["not_in_the_dataset_yet"]
    assert "saved here" not in said["not_in_the_dataset_yet"]


def goes_silent(hub, monkeypatch):
    monkeypatch.setattr(mcp_server, "WAITS_FOR_THE_DATASET", 0.3)
    monkeypatch.setattr(mcp_server, "WAITS_TO_SEND", 0.3)
    hub.answers.clear()


@pytest.mark.parametrize("dataset", ["is not reached", "never answers"])
def test_nothing_is_taken_before_the_dataset_was_reached_once(online_server, hub, monkeypatch, dataset):
    """The disk is empty then. A cellar of one bottle would be the answer to every question."""

    def unreachable(*args, **about):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(Renewal, "_begin", lambda renewal: None)
    monkeypatch.setattr(online, "_get_ready", lambda: None)
    online.start(online_server)
    with monkeypatch.context() as for_now:
        if dataset == "never answers":
            goes_silent(hub, for_now)
        else:
            for_now.setattr(hub, "repo_info", unreachable)
        ask_it = partial(ask, online_server, App(online_server).connect()["access_token"], answer=YES)
        with pytest.raises(ToolError, match="^NOT SAVED. .* try again in a few minutes"):
            ask_it("add_bottle", BOTTLE)
        assert not mcp_server.Lake().sources()
        hub.answers.set()
    mcp_server._fetches.clear()  # it is asked again after a while
    assert "recorded" in ask_it("add_bottle", BOTTLE)


def until_ready():
    """The server fetches the dataset behind its answers, and works out what is left."""
    for thread in threading.enumerate():
        if thread.name == "get ready":
            thread.join(20)
    assert mcp_server._renewal(mcp_server.Lake()).wait(20)


def a_cellar(folder):
    """A lake on another disk, with outside data and one bottle, and the tables of that. It is sent with the next push."""
    lake = lake_module.Lake(folder)
    (folder / "raw/snapshots").mkdir(parents=True)
    (folder / "raw/snapshots/wines.parquet").write_bytes(b"outside data")
    lake.connect_remote(DATASET, create=True)
    cellar.add_bottle(lake, **BOTTLE)
    warehouse.ensure_fresh(lake)
    return lake


def start_with_a_cellar(online_server, folder):
    a_cellar(folder).push("The start")
    online.start(online_server)
    until_ready()


def test_what_is_not_saved_is_called_that_in_the_next_answers_too(online_server, hub, rebuilds, tmp_path):
    start_with_a_cellar(online_server, tmp_path / "before")
    ask_it = partial(ask, online_server, App(online_server).connect()["access_token"], answer=YES)
    rebuilds.wait.clear()
    ask_it("add_bottle", BOTTLE | {"vintage": 2020})
    hub.fails = OSError("the line was cut")
    ask_it("add_bottle", BOTTLE | {"vintage": 2019})
    first, second, *_ = ask_it("query_cellar")["notes"]
    assert first.startswith("NOT SAVED YET") and "2019" in first and "2020" not in first
    assert second == "Recorded, but not in this answer yet: 2020 Domaine Imaginaire (added)."
    rebuilds.wait.set()
    mcp_server._renewal(mcp_server.Lake()).wait(20)


def test_what_they_said_is_noted_by_an_app_that_may_save_and_read_by_one_that_may_not(
    online_server, hub, rebuilds, tmp_path
):
    a_cellar(tmp_path / "before").push("The start")
    online.start(online_server)
    until_ready()
    saves, reads = (
        App(online_server).connect(button)["access_token"] for button in ("Read and save", "Only read")
    )
    said = {"words": "Cava is dull"}
    first = ask(online_server, saves, "note_taste", said)
    assert "Nothing is noted yet" in first["nothing_saved_yet"]
    dull = {"aspect_kind": "other", "term": "dull", "feeling": "disliked", "quote": "dull"}
    said |= {"aspects": [dull], "prompt_version": first["prompt_version"]}
    with pytest.raises(ToolError, match="insufficient permissions"):
        ask(online_server, reads, "note_taste", said)
    assert not [name for name in hub.files if "raw/taste" in name]
    rebuilds.wait.clear()
    would = ask(online_server, saves, "note_taste", said)
    assert not [name for name in hub.files if "raw/taste" in name], "they were not asked yet"
    noted = ask(online_server, saves, "note_taste", said | {"confirmation": would["confirmation"]})
    assert "in the dataset" in noted["recorded"] and noted["noted"] == "Noted: “dull” is not for you."
    assert {name.split("/")[1] for name in hub.files if "raw/taste" in name} == {
        "taste_remarks",
        "taste_readings",
    }
    for app in (saves, reads):
        [note] = ask(online_server, app, "what_they_said")["notes"]
        assert note == "Recorded, but not in this answer yet: “Cava is dull” (what they said)."
    rebuilds.wait.set()
    mcp_server._renewal(mcp_server.Lake()).wait(20)


def test_shops_are_looked_for_near_a_town_that_the_person_names(
    online_server, hub, rebuilds, tables, tmp_path
):
    """The server knows an address of whoever asks, and that is of a data centre: it takes no place from it."""
    lake = a_cellar(tmp_path / "before")
    export(lake, tables, "a bottle", shops=[wine_shop("a", "Quill Wines")])
    lake.push("With a listing of shops")
    online.start(online_server)
    until_ready()
    ask_it = partial(ask, online_server, App(online_server).connect()["access_token"], "find_wine_shops")
    unclear = ask_it({"place": "near me"})
    assert (
        unclear["question"].startswith("Which town") and unclear["shops"] == [] and unclear["place"] is None
    )
    found = ask_it({"place": "Quillhaven, VT", "looking_for": "a Pinot Noir, 2019, for $40"})
    assert [shop["search_words"] for shop in found["shops"]] == ['"Quill Wines" Quillhaven VT Pinot Noir']


def test_after_an_update_the_server_says_that_it_is_at_work_and_then_answers(
    online_server, hub, rebuilds, tmp_path
):
    """The version before knew a table less, so its tables answer nothing here."""
    a_cellar(tmp_path / "before").push("The last thing that the version before did")
    held = hub.at(hub.sha)
    manifest = json.loads(held["manifest.json"])
    del manifest["tables"]["mart_cellar_current"]
    held["manifest.json"] = json.dumps(manifest | {"definitions_sha256": "the version before"}).encode()
    rebuilds.wait.clear()
    online.start(online_server)
    ask_it = partial(ask, online_server, App(online_server).connect()["access_token"], "query_cellar")
    with pytest.raises(ToolError, match="was updated and is working its tables out again"):
        ask_it()
    rebuilds.wait.set()
    until_ready()
    assert ask_it()["count"] == 1


def test_an_app_that_may_only_read_can_look_up_the_labels_of_a_photo(online_server, hub, rebuilds, tmp_path):
    start_with_a_cellar(online_server, tmp_path / "before")
    ask_it = partial(ask, online_server, App(online_server).connect("Only read")["access_token"])
    looked_up = ask_it("look_up_wine", {"labels": ["Weingut Erfunden Testlage 2020", "2019"]})
    first, second = (answer["said"] for answer in looked_up["labels"])
    assert "Search the web yourself next" in first and "name no wine" in second
    with pytest.raises(ToolError, match="labels: .* at most 40"):
        ask_it("look_up_wine", {"labels": ["Weingut Erfunden"] * 41})


@pytest.mark.parametrize("left", ["lines in no table", "tables of an older version"])
def test_what_a_stopped_server_left_undone_is_done_after_the_start(
    settings, hub, rebuilds, tmp_path, monkeypatch, left
):
    """The disk is empty, and nobody asks anything."""
    stopped = a_cellar(tmp_path / "stopped")
    if left == "tables of an older version":
        monkeypatch.setattr(warehouse, "definitions", lambda lake: "the new version")
    else:
        cellar.add_bottle(stopped, **BOTTLE | {"vintage": 2019})
    stopped.push("The last thing it did")
    online.start(settings)
    until_ready()
    assert not finished.is_behind(stopped) and not finished.follow_other_rules(stopped)
    assert rebuilds[1:] == [sorted(cellar.bottles(stopped))]


def test_no_tool_reaches_a_file_of_the_server(online_server, tmp_path):
    token = App(online_server).connect()["access_token"]
    tools = ask(online_server, token)
    assert not [t for t in tools.values() if "path" in " ".join(t.input_schema.get("properties", {}))]
    picture = {"photo_role": "front_label"}
    for path in (__file__, str(tmp_path / "not-there")):
        for tool, more in (("read_photo", {}), ("ingest_bottle_photo", {"reading": {}})):
            with pytest.raises(ToolError) as error:
                ask(online_server, token, tool, picture | more | {"image_path": path}, answer=YES)
            assert "no file" not in str(error.value) and path not in str(error.value)
