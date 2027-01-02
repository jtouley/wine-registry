"""The MCP server for any app that the owner uses: the same tools over HTTP, for one person.

Who gets in is settled in sign_in.py. What an app holds is a token of this server alone, never a key of Hugging Face. The
server does not start while a setting is missing.

Its disk is empty at every start. The dataset is the cellar: a question reads the finished tables from there, and a change
counts as recorded once it is there (mcp_server.py, renewal.py).
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import anyio
import uvicorn
from fastmcp import FastMCP
from fastmcp.server.auth import AuthContext
from fastmcp.server.middleware import AuthMiddleware
from fastmcp.server.transforms import ToolTransform
from fastmcp.tools.tool_transform import ArgTransformConfig, ToolTransformConfig
from mcp.server.transport_security import RequestBodyLimitMiddleware
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import Receive, Scope, Send

from wine_registry import mcp_server, settings, warehouse
from wine_registry.lake import HubError, Lake, LakeError, lacks_key
from wine_registry.renewal import TRY_AGAIN_AFTER
from wine_registry.sign_in import MCP, SAVES, SignIn
from wine_registry.warehouse import WarehouseError

logger = logging.getLogger(__name__)
HEALTH = "/healthz"
PORT = 7860  # what a Space expects, as in space/
# A path names a file on the server's computer, which is not the caller's: online no tool takes one.
PATHS = {"read_photo": "image_path", "ingest_bottle_photo": "image_path"}
_KEY_LENGTH = 32
_BUCKET = "On a Space, attach a bucket at /data: the connected tools are kept there (docs/ONLINE.md)."
_PR_GET_DUMPABLE, _PR_SET_DUMPABLE = 3, 4


class SettingMissing(Exception):
    """A setting is missing or wrong. The message names it and never quotes it."""


@dataclass(frozen=True)
class Online:
    """All that the online server needs to know."""

    url: str
    dataset: str
    owner_id: str
    app_id: str
    app_secret: str | None = field(repr=False)
    signing_key: str = field(repr=False)
    state: Path
    in_space: bool = False

    @classmethod
    def read(cls, env: Mapping[str, str] = os.environ) -> Online:
        """From the environment. Raises SettingMissing with every setting that is missing or wrong, that of the lake too."""
        if host := env.get("SPACE_HOST", ""):  # Hugging Face tells a Space its own address
            env = {"WINE_REGISTRY_URL": f"https://{host.split(',')[0]}", **env}
        lacking = lacks_key()
        wrong = [lacking] if lacking else []

        def need(name: str, shape: str, what: str) -> str:
            value = env.get(name, "").strip()
            if not re.fullmatch(shape, value):
                wrong.append(f"{name} ({what})")
            return value

        local = r"http://127\.0\.0\.1:\d+"
        found = cls(
            url=need("WINE_REGISTRY_URL", rf"https://[\w.-]+|{local}", "https://<host>, no path"),
            dataset=need("WINE_REGISTRY_DATASET", r"[\w.-]+/[\w.-]+", "<owner>/<dataset>, the private one"),
            owner_id=need("WINE_REGISTRY_OWNER_ID", r"[0-9a-f]{24}", "the fixed id of the owner's account"),
            app_id=need("OAUTH_CLIENT_ID", r"\S+", "of the Hugging Face sign-in"),
            app_secret=env.get("OAUTH_CLIENT_SECRET") or None,
            # Hugging Face makes one for every Space. It signs the ids given to apps, and lets nobody in.
            signing_key=need(
                "SPACE_SIGNING_SECRET", rf"\S{{{_KEY_LENGTH},}}", f"{_KEY_LENGTH} characters or more"
            ),
            state=Path(need("WINE_REGISTRY_STATE", r"/.+", "a folder that outlives a restart")),
            in_space=bool(host),
        )
        try:
            settings.owns_tables()
        except ValueError as e:
            wrong.append(str(e))
        if wrong:
            raise SettingMissing("Not started. Missing or wrong: " + "; ".join(wrong))
        return found


async def health(_: Request) -> Response:
    """That it runs, and nothing else: anyone can ask this."""
    return JSONResponse({"status": "ok"})


def _may_use(asked: AuthContext) -> bool:
    """Whether this app gets this tool: config/online.yaml names it, and it reads, or the owner lets the app save."""
    tool, app = asked.tool, asked.token
    if tool is None or app is None or tool.name not in settings.config("online")["tools"]:
        return False
    reads = tool.annotations is not None and tool.annotations.read_only_hint is True
    return reads or app.claims.get(SAVES) is True


def server(online: Online) -> FastMCP:
    """The tools of the stdio server, signed in: those that config/online.yaml names, without the names of files."""
    hidden = {
        tool: ToolTransformConfig(arguments={path: ArgTransformConfig(hide=True, default=None)})
        for tool, path in PATHS.items()
    }
    about = (
        "This server is not on the person's computer: a photo is in the chat, and its file stays there. Call read_photo"
        " without it for the instructions, and pass on what you read.\n"
        "When a tool named here is not among yours, the person lets this app only read. Say so, and never that something was"
        f" saved. They can change it at {online.url}"
    )
    mcp = FastMCP(
        mcp_server.mcp.name,
        instructions=f"{mcp_server.mcp.instructions}\n{about}",
        auth=SignIn(online),
        middleware=[AuthMiddleware(auth=_may_use)],
        mask_error_details=True,
    )
    mcp.mount(mcp_server.mcp)
    mcp.add_transform(ToolTransform(hidden))
    mcp.custom_route(HEALTH, methods=["GET"])(health)
    return mcp


class _FromAnyPage(CORSMiddleware):
    """Lets an app that runs in a browser talk to the tools. It has to bring its token: no cookie counts there."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await (super().__call__ if scope.get("path") == MCP else self.app)(scope, receive, send)


class _SmallForms(RequestBodyLimitMiddleware):
    """Refuses a large or a very slow request everywhere but at the tools, which look at the token before they read on."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == MCP:
            return await self.app(scope, receive, send)
        with anyio.move_on_after(settings.config("online")["form_seconds"]) as limit:
            await super().__call__(scope, receive, send)
        if limit.cancelled_caught:
            hang_up = {"Connection": "close"}
            await PlainTextResponse("That took too long.", 408, hang_up)(scope, receive, send)


def app(online: Online) -> Any:
    """The web application. Requests for another host name are refused, and so are oversized ones, at every address."""
    limits = settings.config("online")["request_bytes"]
    return server(online).http_app(
        path=MCP,
        middleware=[
            Middleware(_SmallForms, max_body_size=limits["form"]),
            Middleware(
                _FromAnyPage,
                allow_origins=["*"],
                allow_methods=["GET", "POST", "DELETE"],
                allow_headers=["*"],
                expose_headers=["www-authenticate"],
            ),
        ],
        stateless_http=True,  # nothing of a chat is kept here, so a restart breaks none
        max_request_body_size=limits["tool_call"],
        host_origin_protection=True,
        allowed_hosts=[urlparse(online.url).netloc],
        allowed_origins=["*"],  # the tools ask for a token and the owner's forms for a proof: see sign_in.py
    )


def web(application: Any, host: str, port: int) -> uvicorn.Config:
    """How it is served. No access log: the address of a sign-in has its one-time code in it."""
    return uvicorn.Config(
        application,
        host=host,
        port=port,
        limit_concurrency=settings.config("online")["connections"],
        access_log=False,
        server_header=False,
        timeout_graceful_shutdown=5,
    )


def close_to_others() -> None:
    """Keep every other process out of this one's memory and environment, where the keys are, also of the same user.

    Taking the keys out of the environment would not do: the system goes on showing what the process was started with.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) or libc.prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0):
        raise SettingMissing("Not started: this system does not keep other processes out of this one.")


def _get_ready() -> None:
    """Fetch what a first question needs, and then all the rest.

    Tables that a stopped server left older than the lines are only finished where the outside data is, and those that an
    older version made stay as they are. A computer may leave that to another one or to the person. This server can't:
    nobody else may be there.
    """
    mcp_server.get_ready()
    while True:
        try:
            Lake().pull()
        except (LakeError, OSError) as e:
            logger.warning("The dataset was not fetched whole, and is tried again: %s", type(e).__name__)
            time.sleep(TRY_AGAIN_AFTER)
        else:
            break
    mcp_server.get_ready(by_the_rules_here=True)
    try:
        warehouse.own_queries(Lake())  # there already when that built; else made before somebody waits for it
    except (WarehouseError, OSError, ValueError) as e:
        logger.warning("No portraits of outside wines yet: %s", type(e).__name__)


def _on_the_disk_of_the_system(folder: Path) -> bool:
    return folder.stat().st_dev == Path("/").stat().st_dev


def _connect(dataset: str) -> None:
    """A moment without a connection is no reason to end: nobody may be there to start the server again."""
    for pause in settings.config("online")["connect_again_after"]:
        try:
            Lake().connect_remote(dataset)
        except HubError as e:
            logger.warning("The dataset was not reached, and is tried again: %s", type(e).__name__)
            time.sleep(pause)
        else:
            return
    Lake().connect_remote(dataset)


def start(online: Online) -> None:
    """Connect this empty disk to the dataset, and fetch the dataset behind the answers."""
    try:
        online.state.mkdir(parents=True, exist_ok=True)
        (online.state / ".written").touch()
    except OSError as e:
        raise SettingMissing(
            f"Not started. WINE_REGISTRY_STATE cannot be written: {e.strerror}. {_BUCKET}"
        ) from None
    if online.in_space and _on_the_disk_of_the_system(online.state):
        raise SettingMissing(f"Not started. WINE_REGISTRY_STATE would be lost at the next restart. {_BUCKET}")
    _connect(online.dataset)
    threading.Thread(target=_get_ready, name="get ready", daemon=True).start()


def main() -> None:
    try:
        close_to_others()
        online = Online.read()
        start(online)
    except (SettingMissing, LakeError) as e:
        raise SystemExit(str(e)) from None
    everywhere = "0.0.0.0"  # noqa: S104 - it runs in a container, which a Space reaches from outside; the sign-in guards it
    uvicorn.Server(web(app(online), everywhere, int(os.environ.get("PORT", PORT)))).run()


if __name__ == "__main__":
    main()
