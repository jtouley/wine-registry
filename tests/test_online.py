"""The online server over real HTTP on this computer, with a stand-in for the sign-in of Hugging Face.

Every account, key and wine here is invented. The documents by which apps name themselves are those that they publish.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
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
from contextlib import contextmanager
from dataclasses import replace
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.cimd import CIMDDocument, CIMDFetchError
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp.shared.auth import OAuthClientMetadata
from starlette.applications import Starlette
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

from wine_registry import mcp_server, online, sign_in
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
WRITING = {"add_bottle", "ingest_bottle_photo", "update_bottle", "log_tasting_event"}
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
        self.accounts: dict[str, str] = {}  # by token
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
        self.codes[code] = {"account": self.signed_in, "challenge": asked["code_challenge"]}
        back = {"code": code, "state": asked["state"]}
        return RedirectResponse(f"{asked['redirect_uri']}?{urlencode(back)}")

    async def token(self, request):
        form = await request.form()
        assert form["client_id"] == "invented-app"
        if self.app_has_a_secret:
            app = base64.b64decode(request.headers["Authorization"].removeprefix("Basic ")).decode()
            assert app == f"invented-app:{SECRETS['OAUTH_CLIENT_SECRET']}"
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
def env(lake, tmp_path):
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


def test_an_app_that_opens_its_own_kind_of_link_gets_in(online_server):
    app = App.registered(online_server, "cursor://anysphere.cursor-mcp/oauth/callback", client_name="Cursor")
    assert "which opens cursor: links" in app.open().text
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
    assert "You have not connected this before." not in again.text
    assert "Did you start this yourself" in again.text
    stranger = App.registered(online_server, "https://claude.example/callback", client_name="Claude")
    stranger.browser = app.browser
    page = stranger.open().text
    assert "You have not connected this before." in page and "go by the address" in page
    assert "<b>claude.example</b>" in page
    assert len([f for f in settings.state.iterdir() if f.suffix == ".json"]) == 1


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
        "http://evil.example/callback",
        "javascript:alert(1)",
        "data:text/html,x",
        "https://claude.ai@evil.example/callback",
        "https://claude.ai/callback#x",
    ],
)
def test_an_address_that_is_not_safe_cannot_be_registered(online_server, address):
    about = {"redirect_uris": [address], "client_name": "Claude"}
    answer = httpx.post(f"{online_server.url}/register", json=about, trust_env=False)
    assert answer.status_code == 400 and answer.json()["error"] == "invalid_redirect_uri"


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
    refused = httpx.get(f"{online_server.url}/mcp", trust_env=False)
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


def test_a_renewal_in_two_hands_ends_the_connection(online_server, monkeypatch):
    app, now = App(online_server), time.time
    given = app.connect()
    newer = app.renew(given).json()
    assert app.renew(given).json() == newer  # the answer was lost on the way, and the app asks again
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


@pytest.mark.parametrize("path", ["/", "/token", "/revoke", "/register", "/authorize", "/mcp"])
def test_an_oversized_request_is_refused(online_server, path):
    for body in (b"x" * (5 << 20), iter([b"x" * (1 << 20)] * 5)):  # the second does not say how long it is
        assert httpx.post(f"{online_server.url}{path}", content=body, trust_env=False).status_code == 413
    assert httpx.post(f"{online_server.url}{path}", content=b"x", trust_env=False).status_code < 500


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
        ("SPACE_SIGNING_SECRET", "too-short"),
        *(("WINE_REGISTRY_DATASET", value) for value in ("", "cellar")),
        ("WINE_REGISTRY_OWNER_ID", "the-owner"),  # a name can be given up and taken by another
        ("WINE_REGISTRY_URL", "http://cellar.example"),
    ],
)
def test_it_does_not_start_with_a_setting_missing_or_wrong(env, name, value):
    with pytest.raises(online.SettingMissing, match=name) as error:
        online.Online.read(env | {name: value})
    assert not [s for s in SECRETS.values() if s in str(error.value)]


def test_a_space_knows_its_own_address(env):
    del env["WINE_REGISTRY_URL"]
    env["SPACE_HOST"] = (
        "someone-cellar.hf.space,cellar.example"  # its own name, and then one the owner bought
    )
    assert online.Online.read(env).url == "https://someone-cellar.hf.space"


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
    said = App(online_server).open().text + "".join(capfd.readouterr()) + caplog.text
    kept = "".join(file.read_text() for file in online_server.state.iterdir())
    keys = [code, app.verifier, *SECRETS.values(), token, secret, *accounts.accounts]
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


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_an_app_that_shows_the_servers_question_saves_after_a_yes(online_server, sent_to, mode):
    token = App(online_server).connect()["access_token"]
    with pytest.raises(ToolError, match="did not agree"):
        ask(online_server, token, "add_bottle", BOTTLE, answer=mcp_server.LEAVE_IT, mode=mode)
    assert not lines(sent_to.files)
    said = ask(online_server, token, "add_bottle", BOTTLE, answer=YES, mode=mode)
    assert "commit/1" in said["recorded"] and lines(sent_to.files)


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_any_other_app_saves_with_what_it_was_shown_and_not_without(online_server, sent_to, mode):
    token = App(online_server).connect()["access_token"]
    shown = ask(online_server, token, "add_bottle", BOTTLE, mode=mode)
    assert "Domaine Imaginaire" in shown["nothing_saved_yet"] and not lines(sent_to.files)
    other = BOTTLE | {"vintage": 2020, "confirmation": shown["confirmation"]}
    assert "nothing_saved_yet" in ask(online_server, token, "add_bottle", other, mode=mode)
    assert not lines(sent_to.files)
    agreed = BOTTLE | {"confirmation": shown["confirmation"]}
    assert "recorded" in ask(online_server, token, "add_bottle", agreed, mode=mode)


def test_a_tool_that_may_only_read_neither_sees_nor_can_call_one_that_writes(online_server, sent_to):
    token = App(online_server).connect("Only read")["access_token"]
    assert set(ask(online_server, token)) == ALL - WRITING
    given = {
        "add_bottle": BOTTLE,
        "ingest_bottle_photo": {"photo_role": "front_label", "reading": {}},
        "update_bottle": {"bottle_id": "b", "price": 1},
        "log_tasting_event": {"bottle_id": "b", "status": "consumed"},
    }
    assert set(given) == WRITING
    for tool, arguments in given.items():
        with pytest.raises(ToolError, match="insufficient permissions"):
            ask(online_server, token, tool, arguments, answer=YES)
    assert not lines(sent_to.files)


def test_a_change_that_did_not_reach_the_dataset_is_not_called_recorded(online_server, sent_to):
    sent_to.fails = OSError("the line was cut")
    said = ask(online_server, App(online_server).connect()["access_token"], "add_bottle", BOTTLE, answer=YES)
    assert "recorded" not in said and "lost if the server restarts" in said["not_in_the_dataset_yet"]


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
