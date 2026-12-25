"""Who may use the online server: its owner, and the tools that the owner lets in.

Any MCP client can come with nothing but the address. It names itself by a document that it publishes, or registers itself.
Neither gives it anything, and neither is kept: a registration is signed and handed back. What lets a tool in is one click of the
owner, on a page of this server that is shown to the owner alone: whoever has signed in with Hugging Face as the one account
whose fixed id is WINE_REGISTRY_OWNER_ID. A name can be given up and taken by another; the id cannot.

Before that sign-in this server keeps nothing for a caller and looks nothing up for one, so a stranger has no way to make it
fetch an address or fill its disk.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

import httpx
from fastmcp.server.auth import AccessToken, OAuthProvider
from fastmcp.server.auth.auth import ClientAuthenticator, TokenHandler
from fastmcp.server.auth.cimd import CIMDFetcher, CIMDFetchError, CIMDValidationError
from fastmcp.server.auth.redirect_validation import build_client_redirect, is_loopback_host
from mcp.server.auth.handlers.authorize import AuthorizationRequest
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.server.auth.routes import build_metadata, cors_middleware
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull, OAuthMetadata, OAuthToken
from pydantic import AnyHttpUrl, AnyUrl, ValidationError
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from wine_registry import pages, settings
from wine_registry.connections import Connection, Connections

if TYPE_CHECKING:
    from wine_registry.online import Online

HUGGING_FACE = "https://huggingface.co"
MCP, CALLBACK = "/mcp", "/auth/callback"
METADATA = "/.well-known/oauth-authorization-server"
SAVES = "wine_registry_saves"  # in what a tool may do: whether the owner lets it save
THIS_DEVICE = "a program on the device you are using now"
SIGN_IN_WITHIN = 600  # seconds
_LONGEST_NAME, _LONGEST_ID = 60, 1500
_LONGEST_REQUEST = 3500  # a browser keeps a cookie of up to 4096
_REGISTRATION, _REVOCATION = ClientRegistrationOptions(enabled=True), RevocationOptions(enabled=True)
logger = logging.getLogger(__name__)


class Refused(Exception):
    """Something is wrong with what was asked. The message is for the person who sees the page."""


class Kept[T]:
    """Things of the owner's that are good for a short time, in memory: after a restart they begin again."""

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._held: dict[str, tuple[float, T]] = {}

    def add(self, thing: T) -> str:
        now, name = time.time(), secrets.token_urlsafe(32)
        self._held = {n: kept for n, kept in self._held.items() if kept[0] > now}
        self._held[name] = (now + self._seconds, thing)
        return name

    def get(self, name: str | None) -> T | None:
        until, thing = self._held.get(name or "", (0.0, None))
        return thing if until > time.time() else None

    def take(self, name: str | None) -> T | None:
        found = self.get(name)
        self._held.pop(name or "", None)
        return found

    def all(self) -> list[T]:
        return [thing for until, thing in self._held.values() if until > time.time()]


def _signed(online: Online, what: str) -> str:
    """The server's own mark on something that it gives away and gets back, so that it need not keep it."""
    key = hashlib.sha256(online.signing_key.encode()).digest()
    return base64.urlsafe_b64encode(hmac.digest(key, what.encode(), "sha256")).rstrip(b"=").decode()


def where(address: str) -> str:
    """Who gets what is sent to this address, in words for the owner. Raises Refused for one that is never used.

    A link of an app's own kind is only taken when its name has a dot, as RFC 8252 (7.1) asks of every such app, or when
    the maker of the app states it. Others may open a browser at any address: `googlechromes://anywhere.example` does.
    """
    parts = urlsplit(address)
    host = parts.hostname or ""
    # `https:///x` is read as a host of the name x, here and in a browser. No host out there is named by one word.
    nowhere = parts.scheme == "https" and "." not in host and not is_loopback_host(host)
    if nowhere or "@" in parts.netloc or parts.fragment or "\\" in address:
        raise Refused("This tool wants its answer at an address that is not written as it should be.")
    if parts.scheme == "https":
        return parts.netloc
    if parts.scheme == "http" and is_loopback_host(host):
        return THIS_DEVICE
    if "." in parts.scheme or parts.scheme in settings.config("online")["app_schemes"]:
        return f"{THIS_DEVICE}, by a link that begins with {parts.scheme}:"
    raise Refused(
        "This tool wants its answer by a kind of link that could lead anywhere. It can connect if you can set it to an"
        " https address or to this device (localhost). If not, make a token for it on the first page of this server, and"
        " enter that in the tool."
    )


def _same(asked: str, registered: str) -> bool:
    """Whether an address is the registered one. On the person's own device the port is a new one every time (RFC 8252)."""
    if asked == registered:
        return True
    a, r = urlsplit(asked), urlsplit(registered)
    if not (a.scheme == r.scheme == "http" and is_loopback_host(a.hostname)):
        return False
    return (a.hostname, a.path, a.query) == (r.hostname, r.path, r.query)


class Tool(OAuthClientInformationFull):
    """A tool that asks to be let in."""

    vouched_by: str = ""  # the host whose document it named itself by
    any_address: bool = False  # for an id that the owner made: only the app knows where its answer goes

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        known = [str(uri) for uri in self.redirect_uris or []]
        if redirect_uri is None and len(known) != 1:
            raise InvalidRedirectUriError("This tool does not say where its answer goes.")
        asked = AnyUrl(known[0]) if redirect_uri is None else redirect_uri
        if not self.any_address and not any(_same(str(asked), uri) for uri in known):
            raise InvalidRedirectUriError(
                "This tool wants its answer at an address that it did not register."
            )
        return asked


@dataclass
class _Visit:
    """The owner's browser, signed in. `proof` is in every form: a page elsewhere cannot send one in the owner's name."""

    proof: str = field(default_factory=lambda: secrets.token_urlsafe(32))


@dataclass
class _Granted:
    """What the owner agreed to, until the tool comes for its token."""

    code: AuthorizationCode
    connection: Connection


class OwnersBrowser:
    """The owner signs in on the pages of this server with their Hugging Face account.

    A sign-in that is under way is held by the browser that began it, in a signed cookie, and not by this server.
    """

    def __init__(self, online: Online, minutes: float) -> None:
        self._online = online
        self._visits: Kept[_Visit] = Kept(minutes * 60)
        self._secure = online.url.startswith("https://")
        self._prefix = "__Host-" if self._secure else ""
        self._back = online.url + CALLBACK
        self._seconds = int(minutes * 60)
        self._ended: dict[str, float] = {}  # sign-ins that came back, the oldest first, and when they run out

    def visit(self, request: Request) -> _Visit | None:
        return self._visits.get(request.cookies.get(f"{self._prefix}owner"))

    def begin(self, then: str) -> Response:
        """Send the browser to Hugging Face, and from there to `then`, a path of this server."""
        if len(then) > _LONGEST_REQUEST:
            raise Refused("The tool asked for more than fits.")
        state, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
        asked = {
            "client_id": self._online.app_id,
            "redirect_uri": self._back,
            "response_type": "code",
            "scope": "openid profile",
            "state": state,
            "code_challenge": challenge.decode(),
            "code_challenge_method": "S256",
        }
        begun = f"{int(time.time()) + SIGN_IN_WITHIN} {verifier} {then}"
        answer = RedirectResponse(f"{HUGGING_FACE}/oauth/authorize?{urlencode(asked)}", 303)
        mark = _signed(self._online, f"sign-in {state} {begun}")
        self._set(answer, f"began-{state}", f"{mark} {begun}", SIGN_IN_WITHIN)
        return answer

    def _begun(self, request: Request, state: str) -> tuple[str, str] | None:
        """The verifier and where to go on, if this browser began this sign-in, and not too long ago."""
        mark, _, begun = request.cookies.get(f"{self._prefix}began-{state}", "").partition(" ")
        if not hmac.compare_digest(mark.encode(), _signed(self._online, f"sign-in {state} {begun}").encode()):
            return None
        until, verifier, then = begun.split(" ", 2)
        return (verifier, then) if int(until) > time.time() else None

    async def finish(self, request: Request) -> Response:
        """Where Hugging Face sends the browser back to. Whoever is not the owner ends here, with nothing."""
        state, code = (request.query_params.get(name, "") for name in ("state", "code"))
        if (begun := self._begun(request, state)) is None or not code:
            raise Refused("That sign-in ran out, or was begun in another browser. Begin again.")
        self._end(state)
        verifier, then = begun
        if not await self._is_the_owner(code, verifier):
            logger.warning("Refused a sign-in: not the owner's account")
            return pages.message("This is the wine cellar of one person, and this is not their account.", 403)
        answer = RedirectResponse(then, 303)
        self._set(answer, f"began-{state}", "", 0)
        self._set(answer, "owner", self._visits.add(_Visit()), self._seconds)
        return answer

    def _end(self, state: str) -> None:
        """A sign-in comes back once, so that nobody can make this server ask Hugging Face about one guess after another."""
        now = time.time()
        while self._ended and next(iter(self._ended.values())) < now:
            del self._ended[next(iter(self._ended))]
        if state in self._ended:
            raise Refused("That sign-in is over. Go to the first page, and sign in again if it asks you to.")
        self._ended[state] = now + SIGN_IN_WITHIN

    async def _is_the_owner(self, code: str, verifier: str) -> bool:
        """Asks Hugging Face whose sign-in this was. Its token is used for that one question, and not kept."""
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._back,
            "client_id": self._online.app_id,
            "code_verifier": verifier,
        }
        # Hugging Face calls this secret deprecated, and takes the proof of who began the sign-in (PKCE) alone.
        secret = self._online.app_secret
        app = httpx.BasicAuth(self._online.app_id, secret) if secret else None
        async with httpx.AsyncClient(timeout=15) as http:
            try:
                given = await http.post(
                    f"{HUGGING_FACE}/oauth/token", data=form, auth=app or httpx.USE_CLIENT_DEFAULT
                )
                headers = {"Authorization": f"Bearer {given.raise_for_status().json()['access_token']}"}
                who = await http.get(f"{HUGGING_FACE}/oauth/userinfo", headers=headers)
                account = who.raise_for_status().json().get("sub")
            except (httpx.HTTPError, ValueError, KeyError) as e:
                logger.warning("Hugging Face did not say whose sign-in it was: %s", type(e).__name__)
                return False
        return isinstance(account, str) and hmac.compare_digest(
            account.encode(), self._online.owner_id.encode()
        )

    def _set(self, answer: Response, name: str, value: str, seconds: int) -> None:
        answer.set_cookie(
            self._prefix + name, value, seconds, path="/", secure=self._secure, httponly=True, samesite="lax"
        )


class SignIn(OAuthProvider):
    """The sign-in of the MCP specification, for tools; and the owner's page, which lists them."""

    def __init__(self, online: Online) -> None:
        rules = settings.config("online")["sign_in"]
        super().__init__(
            base_url=online.url, client_registration_options=_REGISTRATION, revocation_options=_REVOCATION
        )
        self._online, self._rules = online, rules
        self._owner = OwnersBrowser(online, rules["owner_page_minutes"])
        self._published = CIMDFetcher()
        self._granted: Kept[_Granted] = Kept(300)
        self.connections = Connections(
            online.state, online.owner_id, rules["access_token_minutes"] * 60, rules["unused_days"]
        )

    # --- who a tool is ---

    def _new_id(self, name: str, addresses: list[str] | None, method: str) -> str:
        """An id that says by itself whom it was given to, and that this server gave it."""
        about = [name, addresses, method, secrets.token_hex(4)]
        text = json.dumps(about, ensure_ascii=False, separators=(",", ":"))
        says = base64.urlsafe_b64encode(text.encode()).rstrip(b"=").decode()
        return f"{says}.{_signed(self._online, f'id {says}')}"

    def _secret(self, client_id: str) -> str:
        return _signed(self._online, f"secret {client_id}")

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """Anyone can call this. It keeps nothing and gives nothing: the owner has yet to let the tool in."""
        try:
            addresses = [str(uri) for uri in client_info.redirect_uris or []]
            for address in addresses:
                where(address)
        except Refused as e:
            raise RegistrationError("invalid_redirect_uri", str(e)) from None
        name = " ".join((client_info.client_name or "").split())[:_LONGEST_NAME] or "A tool without a name"
        client_info.client_id = self._new_id(name, addresses, str(client_info.token_endpoint_auth_method))
        if len(client_info.client_id) > _LONGEST_ID:
            raise RegistrationError("invalid_client_metadata", "Too many addresses, or too long ones.")
        client_info.client_name = name
        if client_info.client_secret is not None:
            client_info.client_secret = self._secret(client_info.client_id)

    async def get_client(self, client_id: str) -> Tool | None:
        """One that has an id of this server, or that was let in. Never looks one up elsewhere: strangers can ask this."""
        says, _, signature = client_id.rpartition(".")
        if says and hmac.compare_digest(signature.encode(), _signed(self._online, f"id {says}").encode()):
            name, addresses, method, _ = json.loads(base64.urlsafe_b64decode(says + "=" * (-len(says) % 4)))
            return Tool(
                client_id=client_id,
                client_name=name,
                redirect_uris=addresses,
                token_endpoint_auth_method=method,
                client_secret=None if method == "none" else self._secret(client_id),
                any_address=addresses is None,
            )
        let_in = [*(g.connection for g in self._granted.all()), *self.connections.all()]
        if any(c.client_id == client_id for c in let_in):
            return Tool(client_id=client_id, token_endpoint_auth_method="none")  # noqa: S106 - the word for "it has no secret"
        return None

    async def _who_asks(self, client_id: str) -> Tool:
        """For the owner's eyes: also reads the document of a tool that names itself by one."""
        if not client_id.startswith("https://"):
            if (known := await self.get_client(client_id)) is None:
                raise Refused(
                    "This tool is not registered here. In the tool, remove the server and add it again."
                )
            return known
        host = urlsplit(str(AnyUrl(client_id))).hostname or ""
        if "@" in urlsplit(client_id).netloc:
            raise Refused("The address by which this tool names itself is not written as it should be.")
        try:
            about = await self._published.fetch(client_id)
        except (CIMDFetchError, CIMDValidationError):
            raise Refused(
                "What this tool says about itself could not be read. Try again in a minute."
            ) from None
        return Tool(
            client_id=client_id,
            client_name=" ".join((about.client_name or host).split())[:_LONGEST_NAME],
            # On the person's own device any port will do, with or without ":*".
            redirect_uris=[AnyUrl(uri.replace(":*", "")) for uri in about.redirect_uris],
            token_endpoint_auth_method="none",  # noqa: S106 - the word for "it has no secret"
            vouched_by=host,
        )

    # --- letting a tool in ---

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """What the library would send a browser on with. Here that takes a click of the owner: see `_authorize`."""
        raise AuthorizeError("access_denied")

    async def _authorize(self, request: Request) -> Response:
        """The page on which the owner lets a tool in, or does not. Nobody else sees it."""
        given = request.query_params if request.method == "GET" else await request.form()
        asked = {
            k: v for k, v in given.items() if k in AuthorizationRequest.model_fields and isinstance(v, str)
        }
        visit = self._owner.visit(request)
        if visit is None:
            return self._owner.begin(f"/authorize?{urlencode(asked)}")
        try:
            wants = AuthorizationRequest.model_validate({k: v for k, v in asked.items() if v})
            tool = await self._who_asks(wants.client_id)
            address = tool.validate_redirect_uri(wants.redirect_uri)
        except InvalidRedirectUriError as e:
            raise Refused(str(e.message)) from None
        except ValidationError:
            raise Refused("The tool did not ask in the way that the MCP specification says.") from None
        if wants.resource and wants.resource.rstrip("/") != self._online.url + MCP:
            raise Refused("This tool wants to come in here for another server. That is not let in.")
        new = Connection(
            name=str(tool.client_name),
            where=where(str(address)),
            address=str(address),
            client_id=wants.client_id,
            scope=wants.scope or "",
        )
        if request.method == "GET":
            same = (
                c for c in self.connections.all() if c.client_id == new.client_id or c.address == new.address
            )
            return pages.let_in(
                new,
                asked | {"proof": visit.proof},
                vouched_by=tool.vouched_by,
                before=next(same, None),
                server=None if wants.resource else self._online.url + MCP,
            )
        self._check(visit, given)
        return self._answer(new, wants, address, str(given.get("choice")))

    def _answer(self, new: Connection, wants: AuthorizationRequest, address: AnyUrl, choice: str) -> Response:
        """Back to the tool: with a code that it can use once, or with a no."""
        state = {"state": wants.state} if wants.state else {}
        if choice in ("save", "read"):
            new.saves = choice == "save"
            code = AuthorizationCode(
                code="",
                scopes=[],
                expires_at=time.time() + 300,
                client_id=wants.client_id,
                code_challenge=wants.code_challenge,
                redirect_uri=address,
                redirect_uri_provided_explicitly=wants.redirect_uri is not None,
                resource=wants.resource,
            )
            result = {"code": self._granted.add(_Granted(code, new))}
        else:
            result = {"error": "access_denied"}
        return RedirectResponse(
            build_client_redirect(str(address), result | state, iss=str(self.issuer_url)), 303
        )

    @staticmethod
    def _check(visit: _Visit, form: Mapping[str, Any]) -> None:
        if not hmac.compare_digest(str(form.get("proof", "")).encode(), visit.proof.encode()):
            raise Refused("This page is out of date. Open it again.")

    # --- its tokens ---

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        if (granted := self._granted.get(authorization_code)) is None:
            return None
        return granted.code.model_copy(update={"code": authorization_code})

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if (granted := self._granted.take(authorization_code.code)) is None:
            raise TokenError("invalid_grant", "This code was used already.")
        return self._given(granted.connection, *self.connections.add(granted.connection))

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        if (found := self.connections.by_renewal(refresh_token)) is None:
            return None
        return RefreshToken(token=refresh_token, client_id=found.client_id, scopes=found.scope.split())

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        """The renewal of a tool without a secret is good once (OAuth 2.1). One with a secret may keep it, and Google asks
        for that: https://developers.google.com/connected-apps/mcp/oauth (read 2026-12-25)."""
        if (found := self.connections.by_renewal(refresh_token.token)) is None:
            raise TokenError("invalid_grant", "This tool was disconnected.")
        once = client.client_secret is None
        return self._given(found, *self.connections.renew(found, refresh_token.token, once))

    def _given(self, connection: Connection, token: str, renewal: str) -> OAuthToken:
        seconds = self._rules["access_token_minutes"] * 60
        return OAuthToken(
            access_token=token, refresh_token=renewal, expires_in=seconds, scope=connection.scope or None
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        """Asked at every request: whether the tool is still let in, by this owner, and what it may do."""
        if (found := self.connections.by_token(token)) is None:
            return None
        # Without the token itself: no tool of ours needs it, and what is not there cannot be shown.
        return AccessToken(
            token="",
            client_id=found.client_id or found.id,
            subject=found.id,  # so that no two of them share a session
            scopes=[],
            claims={"sub": found.id, SAVES: found.saves},
        )

    async def revoke_token(self, token: Any) -> None:
        """The tool says goodbye by itself, as Google does when the owner unlinks it there."""
        if (
            isinstance(token, RefreshToken)
            and (found := self.connections.by_renewal(token.token)) is not None
        ):
            self.connections.disconnect(found.id)
        elif isinstance(token, AccessToken) and token.subject:
            self.connections.disconnect(token.subject)

    # --- the owner's page ---

    async def _page(self, request: Request) -> Response:
        """What is connected, and how to connect more. A stranger sees a button to sign in, and nothing else."""
        visit = self._owner.visit(request)
        if visit is None:
            return self._owner.begin("/") if "sign-in" in request.query_params else pages.sign_in()
        if request.method == "POST":
            form = await request.form()
            self._check(visit, form)
            return self._do({k: v for k, v in form.items() if isinstance(v, str)})
        return pages.overview(
            self.connections.all(), visit.proof, self._online.url + MCP, settings.config("online")
        )

    def _do(self, form: Mapping[str, str]) -> Response:
        what, saves = form.get("do"), form.get("choice") == "save"
        name = " ".join(form.get("name", "").split())[:_LONGEST_NAME] or "Without a name"
        if what == "token":
            days = form.get("days", "")
            if days not in map(str, self._rules["token_days"]):
                raise Refused("Choose one of the end dates.")
            return pages.shown_once(name, {"Token": self.connections.add_token(name, saves, int(days))})
        if what == "pair":
            id = self._new_id(name, None, "client_secret_post")
            return pages.shown_once(name, {"Client ID": id, "Client secret": self._secret(id)})
        if what == "disconnect":
            self.connections.disconnect(form.get("id", ""))
        elif what == "change":
            self.connections.let_save(form.get("id", ""), saves)
        return RedirectResponse("/", 303)

    # --- the addresses ---

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        own = {
            "/authorize": Route("/authorize", _in_words(self._authorize), methods=["GET", "POST"]),
            "/token": Route(
                "/token", cors_middleware(self._token, ["POST", "OPTIONS"]), methods=["POST", "OPTIONS"]
            ),
            METADATA: Route(
                METADATA,
                cors_middleware(MetadataHandler(self._metadata()).handle, ["GET", "OPTIONS"]),
                methods=["GET", "OPTIONS"],
            ),
        }
        return [
            *(own.get(route.path, route) for route in super().get_routes(mcp_path)),
            Route("/", _in_words(self._page), methods=["GET", "POST"]),
            Route(CALLBACK, _in_words(self._owner.finish), methods=["GET"]),
        ]

    def _metadata(self) -> OAuthMetadata:
        """What a tool reads before it connects."""
        address = AnyHttpUrl(self._online.url)
        about = build_metadata(address, None, _REGISTRATION, _REVOCATION)
        about.issuer = self.issuer_url or address
        about.client_id_metadata_document_supported = True
        about.authorization_response_iss_parameter_supported = True
        return about

    async def _token(self, request: Request) -> Response:
        """FastMCP's answer, but with 400 for a grant that is refused: RFC 6749, 5.2, and Google asks for it."""
        answer: Response = await TokenHandler(
            provider=self, client_authenticator=_SecretEitherWay(self)
        ).handle(request)
        if answer.status_code == 401 and json.loads(bytes(answer.body)).get("error") == "invalid_grant":
            answer.status_code = 400
        return answer


class _SecretEitherWay(ClientAuthenticator):
    """Takes the secret of a tool that has one from the form or from the header, whichever it said that it would use."""

    async def authenticate_request(self, request: Request) -> OAuthClientInformationFull:
        by_header = request.headers.get("Authorization", "").startswith("Basic ")
        return await ClientAuthenticator(_AskedFor(self.provider, by_header)).authenticate_request(request)  # type: ignore[arg-type]


class _AskedFor:
    def __init__(self, provider: Any, by_header: bool) -> None:
        self._provider, self._method = provider, f"client_secret_{'basic' if by_header else 'post'}"

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        client = await self._provider.get_client(client_id)
        if client is None or client.client_secret is None:
            return client
        return client.model_copy(update={"token_endpoint_auth_method": self._method})


def _in_words(page: Callable[[Request], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
    """What went wrong, as a page. It never sends the browser on: that takes a click of the owner."""

    async def answer(request: Request) -> Response:
        try:
            return await page(request)
        except Refused as e:
            return pages.message(str(e), 400)

    return answer
