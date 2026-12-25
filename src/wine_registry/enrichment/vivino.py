"""Vivino's ratings, prices and taste profiles, through Firecrawl's Alexandria catalogue.

This repository never requests vivino.com: the site refuses automated clients and its terms forbid scraping. Every answer
is stored in the lake as received (raw_vivino_lookups), so nothing is paid for twice and the tables are rebuilt from the
lake alone. Paid calls are made one at a time, also between programs, each with what the others spent in view. Budget,
matching rules and the pages to load are in config/vivino.yaml.

Written from the provider's documentation; not yet tried against the live service.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import sys
import time
import unicodedata
import warnings
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import duckdb
import httpx
import pyarrow as pa
from rapidfuzz import fuzz

from .. import contracts, settings
from ..lake import Lake
from . import EnrichmentError

TABLE = "raw_vivino_lookups"
MART = "dim_vivino_wines"
SEARCH, WINE = "products/search", "products/wine"
ANSWERED, FAILED = "answered", "failed"
# The call was sent and the answer did not arrive whole. Other errors come before anything is sent.
LOST = (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError, httpx.DecodingError)
# What a Bearer header can carry (RFC 6750). The HTTP library quotes the whole header, key included, when it cannot.
_KEY = re.compile(r"[A-Za-z0-9._~+/-]+=*")
_NUMBER = re.compile(r"\b(?:\d+|[ivx]+)\b", re.IGNORECASE)
_HOLDS = {"INTEGER": 2**31 - 1, "BIGINT": 2**63 - 1, "DOUBLE": sys.float_info.max}


_KEPT = (
    "It is kept in the lake as failed and its credits are counted. The service may have changed: compare the answer with"
    " the provider's page before spending more."
)
_MAYBE = "It may have charged the call, so the usual cost is counted; try again later"


class VivinoError(EnrichmentError):
    """A lookup that could not be made or read.

    `why` is the lake's word for it, where the question itself came to nothing. `cost` is what the call took: None when
    it may have been charged and nothing says so. `body` is the answer as it came.
    """

    why: str | None = None
    cost: float | None = 0
    body: str | None = None


class NoKey(VivinoError):
    """No Firecrawl key is set, or what is set cannot be one."""


class AccessRefused(VivinoError):
    """The key, the credits or the plan of the Firecrawl account do not allow the call (401, 402, 403)."""


class TermsNotAccepted(AccessRefused):
    """The account's owner has to read and accept the provider's terms; this code never does it for them."""

    def __init__(self, url: str):
        super().__init__(
            "Firecrawl needs its account's owner to accept the terms of the Vivino provider before it answers."
            f" Read and accept them, if you agree, at {url} and run this again."
        )
        self.url = url


class RateLimited(VivinoError):
    """Too many requests, and the wait asked for is too long to sit out."""


class BudgetSpent(VivinoError):
    """The next call would go over the monthly budget or the limit given for this run."""


class Refused(VivinoError):
    """The service did not accept this request, for example an unknown grape name; others may still work."""

    why = "refused"


class AskedBefore(Refused):
    """The question came to nothing a short while ago, and asking it again would most likely be paid for in vain."""


class Unavailable(VivinoError):
    """The service could not be reached."""


class AnswerLost(Unavailable):
    """The call was sent and the service or a gateway before it failed, so it may have been charged."""

    why = "lost"
    cost = None


class MalformedAnswer(VivinoError):
    """An answer that does not have the documented shape."""

    why = "unreadable"
    cost = None


class LeftOutWarning(UserWarning):
    """Something in the stored answers does not fit its column and is not in the tables."""


@dataclass(frozen=True)
class Lookup:
    """A cellar wine on Vivino: the row of dim_vivino_wines, or None, why, and the wines it might be."""

    wine: dict[str, Any] | None
    reason: str
    candidates: list[dict[str, Any]]


class Client:
    """Cached calls within a budget. `max_credits` limits this client on top of the monthly budget."""

    def __init__(
        self, lake: Lake, *, max_credits: float | None = None, transport: httpx.BaseTransport | None = None
    ):
        self.config = settings.config("vivino")
        self.calls = 0
        self.credits = 0.0
        self._lake = lake
        self._limit = math.inf if max_credits is None else max_credits
        self._http = httpx.Client(transport=transport, timeout=self.config["timeout_seconds"])
        self._last_call: float | None = None
        self._asked = lake.root / ".build" / "vivino.asked"  # the call that is out, until its line is stored
        self._seen: set[Path] = set()
        self._answers: dict[str, dict[str, Any]] = {}
        self._failures: dict[str, dict[str, Any]] = {}
        self._spent: defaultdict[str, float] = defaultdict(float)
        self._look()

    @property
    def month_credits(self) -> float:
        """What the lake says was spent in the month it is now."""
        return self._spent[f"{settings.utcnow():%Y-%m}"]

    @property
    def linked(self) -> set[str]:
        """The cellar wines a lookup was already made for."""
        return {line["wine_id"] for line in self._answers.values() if line["wine_id"]}

    def limit(self, credits: float) -> None:
        """Let this client spend at most so much from here on. A stricter limit it has already stays."""
        self._limit = min(self._limit, self.credits + credits)

    def call(
        self, capability: str, options: Mapping[str, Any], *, wine_id: str | None = None, refresh: bool = True
    ) -> dict[str, Any]:
        """The stored line for this question, asked and paid for only when the lake has no answer to it.

        An answer older than max_age_days is asked for again, unless `refresh` is false. A call that gave nothing to
        use is stored as failed before its error is raised, when it may have cost credits or would only fail again.
        """
        options = {"ship_to": self.config["ship_to"], **options}
        row = {
            "lookup_id": _lookup_id(capability, options),
            "capability": capability,
            "options_json": options,
            "wine_id": wine_id,
        }
        if stored := self._stored(row, refresh):
            return stored
        self._check_budget()
        self._pace()
        with self._alone():  # and look again: another program may have asked the same, or spent the rest
            if stored := self._stored(row, refresh):
                return stored
            self._check_budget()
            return self._buy(row)

    def link(self, line: Mapping[str, Any], wine_id: str) -> dict[str, Any]:
        """Give a stored answer to another wine of the cellar: a corrected label gives a wine a new id. Costs nothing.

        The new line is dated a moment after the old one: it takes its place, and the prices in it keep their day.
        """
        at = _when(line) + timedelta(microseconds=1)
        self._lake.append(TABLE, [{**line, "wine_id": wine_id, "credits_used": 0, "fetched_at": at}])
        self._look()
        return self._answers[line["lookup_id"]]

    # --- what is stored and what was spent ---

    def _look(self) -> None:
        """Take in the lines added since the last look, by this client or by another program."""
        for path in self._lake.files(TABLE):
            if path not in self._seen:
                with path.open(encoding="utf-8") as lines:
                    for line in map(json.loads, lines):
                        self._remember(line)
                self._seen.add(path)

    def _remember(self, line: dict[str, Any]) -> None:
        """Every line counts against its month; only an answer with data in it is an answer to come back to."""
        kept = self._answers if line["outcome"] == ANSWERED else self._failures
        latest = kept.setdefault(line["lookup_id"], line)
        if line["fetched_at"] >= latest["fetched_at"]:
            kept[line["lookup_id"]] = line
        self._spent[line["fetched_at"][:7]] += self._price(line["credits_used"])

    def _price(self, stated: float | None) -> float:
        return self.config["credits_per_call"] if stated is None else stated

    def _stored(self, row: Mapping[str, Any], refresh: bool) -> dict[str, Any] | None:
        """The answer to come back to, if there is one. Raises for a question that came to nothing a short while ago."""
        answer, failure = self._answers.get(row["lookup_id"]), self._failures.get(row["lookup_id"])
        if failure:
            why = failure["response_json"].get("why")
            again = _when(failure) + timedelta(days=self.config["ask_again_after_days"].get(why, 0))
            if settings.utcnow() < again:
                if answer:  # an old answer is better than none
                    return answer
                raise AskedBefore(
                    f"asked on {settings.day_of(_when(failure))} and came to nothing ({why}): not asked again before"
                    f" {settings.day_of(again)}, unless the question changes"
                )
        days = self.config["max_age_days"].get(row["capability"])
        expired = answer and days is not None and _when(answer) + timedelta(days=days) < settings.utcnow()
        return None if refresh and expired else answer

    def _check_budget(self) -> None:
        cost, budget = self.config["credits_per_call"], self.config["monthly_credits"]
        if self.month_credits + cost > budget:
            raise BudgetSpent(
                f"{self.month_credits:g} of the {budget} Firecrawl credits set for this month are used"
                " (monthly_credits in config/vivino.yaml). It starts again next month; what was loaded is kept."
            )
        if self.credits + cost > self._limit:
            raise BudgetSpent(f"the limit of {self._limit:g} credits for this run is reached")

    # --- one paid call ---

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """One paid call at a time for a lake, also between programs, with every line stored so far in view."""
        self._asked.parent.mkdir(parents=True, exist_ok=True)
        with self._asked.with_suffix(".lock").open("w") as handle:
            # The system lets go of the lock when its holder ends, however that ends.
            fcntl.flock(handle, fcntl.LOCK_EX)
            self._settle()
            self._look()
            try:
                yield
            finally:
                self._settle()

    def _settle(self) -> None:
        """Count a call that was sent and never stored: the program that made it was stopped while it waited."""
        if self._asked.exists():
            self._store(json.loads(self._asked.read_text(encoding="utf-8")))

    def _buy(self, row: dict[str, Any]) -> dict[str, Any]:
        """Ask, and store what came of it. The call is noted down first, so that it counts whatever happens next."""
        failed = {**row, "outcome": FAILED, "credits_used": None}
        lost = failed | {"response_json": {"why": AnswerLost.why, "body": None}}
        # What the lake would refuse to store is not asked.
        contracts.complete_row(TABLE, lost | {"fetched_at": settings.utcnow()})
        partial = self._asked.with_suffix(".partial")
        partial.write_text(json.dumps(lost), encoding="utf-8")
        partial.replace(self._asked)
        try:
            data, cost = self._ask(row["capability"], row["options_json"])
        except VivinoError as e:
            if e.why or e.cost:
                answer = {"why": e.why, "body": e.body}
                self._store(failed | {"credits_used": e.cost, "response_json": answer})
                self.credits += self._price(e.cost)
            self._asked.unlink(missing_ok=True)
            raise
        self._store({**row, "outcome": ANSWERED, "credits_used": cost, "response_json": data})
        self.credits += self._price(cost)
        return self._answers[row["lookup_id"]]

    def _store(self, row: Mapping[str, Any]) -> None:
        self._lake.append(TABLE, [{**row, "fetched_at": settings.utcnow()}])
        self._asked.unlink(missing_ok=True)
        self._look()

    # --- the service ---

    def _ask(self, capability: str, options: Mapping[str, Any]) -> tuple[dict[str, Any], float | None]:
        """The provider's data and the credits charged, if it says. Raises when there is no data to use."""
        key = os.environ.get(self.config["key_variable"], "").strip()
        if not key:
            raise NoKey(
                f"set {self.config['key_variable']} to a Firecrawl API key to look wines up on Vivino"
                " (https://www.firecrawl.dev/app/api-keys; the free plan has 1,000 credits a month)"
            )
        if not _KEY.fullmatch(key):
            raise NoKey(
                f"{self.config['key_variable']} has a character inside it that no key has, such as a space or a line"
                " end; copy the key again"
            )
        call = {"provider": self.config["provider"], "capability": capability, "options": dict(options)}
        response = self._post(key, {"alexandria": call})
        if response.status_code == 429:
            self._sit_out(response)
            self._pace()
            response = self._post(key, {"alexandria": call})
        # Without the key, should the service quote it: answers are stored, and shown in errors.
        content = response.content.replace(key.encode(), b"[key]")
        return self._read(capability, httpx.Response(response.status_code, content=content))

    def _pace(self) -> None:
        if self._last_call is not None:
            pause = self._last_call + 60 / self.config["requests_per_minute"] - time.monotonic()
            if pause > 0:
                time.sleep(pause)
        self._last_call = time.monotonic()

    def _post(self, key: str, body: Mapping[str, Any]) -> httpx.Response:
        self.calls += 1
        headers = {"Authorization": f"Bearer {key}", "User-Agent": settings.USER_AGENT}
        # The library's own errors can quote what was sent, so only their names are passed on.
        try:
            return self._http.post(self.config["endpoint"], json=body, headers=headers)
        except LOST as e:
            raise AnswerLost(
                f"Firecrawl was asked and no answer came ({type(e).__name__}). {_MAYBE}"
            ) from None
        except httpx.HTTPError as e:
            raise Unavailable(
                f"Firecrawl could not be reached ({type(e).__name__}); try again later"
            ) from None

    def _sit_out(self, response: httpx.Response) -> None:
        """Wait as long as a 429 asks, once; raise when that is too long."""
        asked = response.headers.get("Retry-After", "")
        seconds = int(asked) if asked.isdigit() else 60
        if seconds > self.config["longest_wait_seconds"]:
            raise RateLimited(f"Firecrawl asks to wait {seconds} seconds; run this again after that")
        time.sleep(seconds)

    def _read(self, capability: str, response: httpx.Response) -> tuple[dict[str, Any], float | None]:
        body = _parse(response)
        result = _result(body)
        cost, data = _cost(result, body), _dict(result.get("data"))
        needed: tuple[str, type] = ("wine_id", int) if capability == WINE else ("results", list)
        error: VivinoError
        if response.status_code >= 400 or _failed(body) or _failed(result):
            error = self._refusal(response.status_code, result if _failed(result) else body)
        elif isinstance(data.get(needed[0]), needed[1]):
            return data, cost
        else:
            error = MalformedAnswer(f"the answer to {capability} is not in the documented shape. {_KEPT}")
        error.cost = error.cost if cost is None else cost
        error.body = response.content.decode("utf-8", "replace")
        raise error

    def _refusal(self, status: int, holder: Mapping[str, Any]) -> VivinoError:
        """The error a refusal stands for."""
        error = holder.get("error")
        detail: Mapping[str, Any] = error if isinstance(error, dict) else {}
        code = str(holder.get("code") or detail.get("code") or "")
        message = _text(detail.get("message") or error) or f"status {status}"
        if "THIRD_PARTY_DATA_TERMS_REQUIRED" in (code, message):
            action = holder.get("requiresAction") or detail.get("requiresAction")
            return TermsNotAccepted(self._terms_url(action))
        if status == 401:
            return AccessRefused(f"Firecrawl refused the key in {self.config['key_variable']}: {message}")
        if status == 402:
            return AccessRefused(f"the Firecrawl account has no credits left: {message}")
        if status == 403 or code == "paid_plan_required":
            return AccessRefused(
                f"the Firecrawl account may not make this call ({code or 'forbidden'}): {message}"
            )
        if status == 429:
            return RateLimited("Firecrawl still limits the requests after a wait; run this again later")
        if status == 408 or status >= 500:
            return AnswerLost(f"Firecrawl failed ({status}): {message}. {_MAYBE}")
        if not holder:
            return MalformedAnswer(f"Firecrawl answered {status} with something that is not JSON. {_KEPT}")
        return Refused(f"Firecrawl did not accept the request: {message}")

    def _terms_url(self, action: Any) -> str:
        """The page the answer names, when it is on the site of config's terms_page, else that page.

        The start is compared as text: where an address leads is read in more than one way, up to its first slash.
        """
        page: str = self.config["terms_page"]
        url = _text(action.get("url")) if isinstance(action, dict) else None
        ours = url and url.startswith(f"https://{urlsplit(page).netloc}/") and " " not in url
        return url if url and ours else page


def _lookup_id(capability: str, options: Mapping[str, Any]) -> str:
    asked = json.dumps({"capability": capability, "options": options}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(asked.encode()).hexdigest()


def _when(line: Mapping[str, Any]) -> datetime:
    return datetime.fromisoformat(line["fetched_at"])


def _parse(response: httpx.Response) -> dict[str, Any]:
    """The body, or nothing when it is not a JSON object the lake can hold: NaN and half characters are not JSON."""
    try:
        body = response.json()
        json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        return {}
    return _dict(body)


def _result(body: Mapping[str, Any]) -> dict[str, Any]:
    """The provider's result: data.alexandria[0], or the body itself, as the provider's OpenAPI file has it."""
    items = _dict(body.get("data")).get("alexandria")
    if isinstance(items, list) and items:
        return _dict(items[0])
    return dict(body) if "capability" in body else {}


def _cost(result: Mapping[str, Any], body: Mapping[str, Any]) -> float | None:
    stated = (_amount(d.get("creditsCost")) for d in (result, _dict(body.get("data")), body))
    return next((cost for cost in stated if cost is not None), None)


def _failed(item: Mapping[str, Any]) -> bool:
    return item.get("success") is False or bool(item.get("error"))


# --- one cellar wine ------------------------------------------------------------------------------------------------


def lookup_wine(lake: Lake, wine: Mapping[str, Any], client: Client | None = None) -> Lookup:
    """Find a wine of the cellar (a row of dim_wines) on Vivino, by producer, name and vintage. Never a guess.

    Takes two calls at most, a search and the wine's own page, and none when both answers are in the lake.
    """
    client = client or Client(lake)
    producer = wine.get("producer")
    name = wine.get("cuvee") or wine.get("appellation_label")
    if not producer or not name:
        return Lookup(None, "the producer or the name of the wine is not known", [])
    found = _Reader(client.config).rows(client.call(SEARCH, {"query": f"{producer} {name}", "page": 1}))
    ranked = _rank(wine, found, client.config["match"])
    candidates = [row for _, row in ranked] or found[:5]
    if not ranked:
        return Lookup(None, "no wine on Vivino is close enough in producer and name", candidates)
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < client.config["match"]["margin"]:
        return Lookup(None, "several wines on Vivino are equally close", candidates)
    return _confirmed(lake, wine, client, ranked[0][1]["vivino_wine_id"], candidates)


def _confirmed(
    lake: Lake, wine: Mapping[str, Any], client: Client, vivino_id: int, candidates: list[dict[str, Any]]
) -> Lookup:
    """The match with one wine on Vivino, when its own page has that number and the vintage."""
    vintage = wine.get("vintage")
    options = {"wine_id": vivino_id} | ({"year": vintage} if vintage else {})
    line = client.call(WINE, options, wine_id=wine["wine_id"])
    if line["wine_id"] != wine["wine_id"]:
        # The answer was asked for under another id: the one this wine had before a correction, or a second wine's.
        if line["wine_id"] in {w["wine_id"] for w in _cellar(lake) or []}:
            return Lookup(
                None, f"on Vivino it is the same wine as {line['wine_id']} of the cellar", candidates
            )
        line = client.link(line, wine["wine_id"])
    rows = _Reader(client.config).rows(line)
    match = next((row for row in rows if row["wine_id"]), None)
    if match is None:
        if any(row["vivino_wine_id"] == vivino_id for row in rows):
            return Lookup(None, f"Vivino has the wine but not the vintage {vintage}", candidates)
        return Lookup(None, "Vivino's answer is not about the wine that was asked for", candidates)
    if not vintage:
        why = "matched on producer and name; without a vintage, so its figures are for all vintages"
        return Lookup(match, why, candidates)
    return Lookup(match, "matched on producer, name and vintage", candidates)


def _rank(
    wine: Mapping[str, Any], found: Iterable[dict[str, Any]], rules: Mapping[str, Any]
) -> list[tuple[float, dict[str, Any]]]:
    """The wines above both thresholds, the closest name first."""
    still = {"white", "red", "rose"}
    producer = _words(wine["producer"], rules)
    # What the producer, the grape and the colour already say does not tell two wines of one producer apart.
    noise = producer | set(rules["name_noise"]) | set(rules["colour_words"].get(wine.get("colour"), []))
    grapes = wine.get("grapes") or wine.get("usual_grapes") or []
    if len(grapes) == 1:
        noise |= _words(grapes[0], rules)
    name = _words(f"{wine.get('cuvee') or ''} {wine.get('appellation_label') or ''}", rules) - noise
    ranked = []
    for row in found:
        if wine.get("colour") in still and row["wine_type"] in still - {wine["colour"]}:
            continue
        winery = _words(row["producer"] or "", rules)
        if _alike(_core(producer, rules), _core(winery, rules)) < rules["producer"]:
            continue
        # The region is part of the name on some pages and not on others.
        names = (row["name"], f"{row['name']} {row['region'] or ''}")
        score = max(_alike(name, _words(n, rules) - noise) for n in names)
        if score >= rules["name"]:
            ranked.append((score, row))
    return sorted(ranked, key=lambda pair: -pair[0])


def _words(text: str, rules: Mapping[str, Any]) -> set[str]:
    """The words of a name in plain lower case. Brackets hold a classification as a rule: only numbers in them count."""
    text = re.sub(r"\([^)]*\)", lambda found: f" {' '.join(_NUMBER.findall(found[0]))} ", text)
    unaccented = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return {rules["synonyms"].get(w, w) for w in re.findall(r"[a-z0-9]+", unaccented.lower())}


def _core(producer: set[str], rules: Mapping[str, Any]) -> set[str]:
    return producer - set(rules["producer_noise"]) or producer


def _alike(a: set[str], b: set[str]) -> float:
    """0 to 100, and 0 when a number differs: "Lot 4" is close to "Lot 9" in spelling only.

    Two names with nothing left are the same: both are the producer's own name.
    """
    if a == b:
        return 100.0
    if not a or not b or any(re.fullmatch(r".*\d.*|[ivx]+", word) for word in a ^ b):
        return 0.0
    return fuzz.ratio(" ".join(sorted(a)), " ".join(sorted(b)))


# --- many wines -----------------------------------------------------------------------------------------------------


def fill(lake: Lake, max_credits: int, *, client: Client | None = None) -> dict[str, Any]:
    """Load the cellar's wines and then the plan of config/vivino.yaml, until `max_credits` or the month's budget is spent.

    The cellar comes first so that a long plan cannot use up its credits. Pages already in the lake cost nothing, so a
    later run goes on where this one stopped; pages whose offers expired are asked again last. What the service refuses is
    reported and passed over.
    """
    client = client or Client(lake)
    client.limit(max_credits)
    wines = _cellar(lake)
    cellar: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    stopped = "the plan is complete"
    try:
        for wine in wines or []:
            if wine["wine_id"] not in client.linked:
                cellar.append(_looked_up(lake, wine, client))
        _follow_plan(client, refused)
    except BudgetSpent as e:
        stopped = str(e)
    return {
        "calls": client.calls,
        "credits": client.credits,
        "credits_this_month": client.month_credits,
        "stopped": stopped,
        "cellar": cellar if wines is not None else "no tables built yet: run `wine-registry build` first",
        "refused": refused,
    }


def _looked_up(lake: Lake, wine: Mapping[str, Any], client: Client) -> dict[str, Any]:
    try:
        found = lookup_wine(lake, wine, client)
    except Refused as e:
        found = Lookup(None, str(e), [])
    maybe = [] if found.wine else [f"{c['producer']}: {c['name']}" for c in found.candidates]
    return {"wine_id": wine["wine_id"], "found": bool(found.wine), "why": found.reason, "maybe": maybe}


def _follow_plan(client: Client, refused: list[dict[str, Any]]) -> None:
    """Every page of the plan the lake lacks, then the expired ones. What was refused is added to `refused` as it goes."""
    steps = list(client.config["plan"])
    for refresh in (False, True):
        for step in list(steps):
            try:
                _walk(client, step, refresh)
            except Refused as e:
                steps.remove(step)
                refused.append({"options": step["options"], "why": str(e)})


def _walk(client: Client, step: Mapping[str, Any], refresh: bool) -> None:
    for page in range(1, step["pages"] + 1):
        line = client.call(step["capability"], {**step["options"], "page": page}, refresh=refresh)
        if not line["response_json"].get("next"):
            return


def _cellar(lake: Lake) -> list[dict[str, Any]] | None:
    path = lake.root / "warehouse" / "dim_wines.parquet"
    if not path.exists():
        return None
    with duckdb.connect() as con:
        # Those whose place is known come first: the month's credits may not do for all. An unknown producer is no name.
        wines = con.sql(
            "SELECT * REPLACE (nullif(producer, 'Unknown producer') AS producer) FROM read_parquet(?)"
            " ORDER BY appellation_id IS NULL, wine_id",
            params=[str(path)],
        )
        return wines.to_arrow_table().to_pylist()


# --- the table ------------------------------------------------------------------------------------------------------


def stage(lake: Lake, staged: Path) -> None:
    """Write vivino_wines.parquet: one row per Vivino wine and vintage, from the richest and then the latest answer.

    An answer stays in the lake for good, so nothing in one may stop the build: what does not fit is left out, with a
    warning that counts it.
    """
    reader = _Reader(settings.config("vivino"))
    best: dict[str, tuple[tuple[bool, str], dict[str, Any]]] = {}
    links: dict[str, tuple[str, str]] = {}
    for line in lake.rows(TABLE):
        if line["outcome"] != ANSWERED:
            continue
        rank = (line["capability"] == WINE, line["fetched_at"])
        for row in reader.rows(line):
            key = row["vivino_key"]
            if row["wine_id"]:
                links[key] = max(links.get(key, ("", "")), (line["fetched_at"], row["wine_id"]))
            if key not in best or rank >= best[key][0]:
                best[key] = (rank, row)
    if counts := ", ".join(f"{what} {n}" for what, n in sorted(reader.left_out.items()) if n):
        message = f"left out of the stored Vivino answers, because it does not fit its column: {counts}"
        warnings.warn(message, LeftOutWarning, stacklevel=2)
    # The latest match with a cellar wine holds, whichever answer the other fields come from.
    rows = [row | {"wine_id": links[key][1] if key in links else None} for key, (_, row) in best.items()]
    columns = contracts.load(MART).columns
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE wines ({', '.join(f'{c} {t}' for c, t in columns.items())})")
        schema = con.sql("SELECT * FROM wines").to_arrow_table().schema
        con.register("found", pa.Table.from_pylist(rows, schema=schema))
        con.execute("INSERT INTO wines BY NAME SELECT * FROM found")
        out = contracts.literal(str(staged / "vivino_wines.parquet"))
        con.execute(
            "COPY (SELECT *, sha256(flavour_text) AS text_sha FROM wines ORDER BY vivino_key)"
            f" TO {out} (FORMAT parquet, COMPRESSION zstd)"
        )


class _Reader:
    """Stored answers to rows of dim_vivino_wines. A number that does not fit its column becomes null, and is counted."""

    def __init__(self, config: Mapping[str, Any]):
        self.left_out: Counter[str] = Counter()
        self._config = config
        self._columns = {p["name"]: p for p in contracts.load(MART).properties}

    def rows(self, line: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The rows in one stored answer. One without a usable wine number and name is left out, and counted."""
        data = line["response_json"]
        if line["capability"] == WINE:
            found = self._wine_rows(data, line)
        else:
            asked = line["options_json"].get("grapes") or []
            grapes = asked if len(asked) == 1 else []
            items = [_dict(item) for item in _list(data.get("results"))]
            found = [self._row(item, name=item.get("name"), grapes=grapes) for item in items]
        usable = [row for row in found if row["vivino_wine_id"] and row["name"]]
        self.left_out["rows without a wine number or a name"] += len(found) - len(usable)
        return [row | {"fetched_at": _when(line)} for row in usable]

    def _wine_rows(self, data: Mapping[str, Any], line: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The vintage asked for, and the wine across vintages, whose rating is in the same answer."""
        taste = _dict(data.get("taste"))
        structure, window = _dict(taste.get("structure")), _dict(data.get("drinking_window"))
        row = self._row(
            data,
            name=data.get("wine_name") or data.get("name"),
            grapes=_texts(data.get("grapes")),
            foods=_texts(data.get("foods")),
            style=_text(_dict(data.get("style")).get("name")),
            abv=self._number("abv", data.get("alcohol")) or None,
            # The provider names no range. Its examples lie between 1.6 and 4.1, read here as a scale of 1 to 5 and kept.
            acidity=self._number("acidity", structure.get("acidity")),
            body=self._number("body", structure.get("intensity")),
            tannin=self._number("tannin", structure.get("tannin")),
            sweetness=self._number("sweetness", structure.get("sweetness")),
            flavour_text=_flavours(taste.get("flavors"), self._config["flavour"]),
            window_start=self._number("window_start", window.get("start_year")),
            window_end=self._number("window_end", window.get("end_year")),
        )
        overall = {
            "rating": self._number("rating", data.get("wine_rating")) or None,
            "ratings_count": self._number("ratings_count", data.get("wine_ratings_count")),
        }
        if row["vintage"] is None:
            found = [row | {column: value or row[column] for column, value in overall.items()}]
        else:
            of_one_vintage = ("vintage", "price_usd", "window_start", "window_end")
            across = {"vivino_key": f"{row['vivino_wine_id']}:all"} | dict.fromkeys(of_one_vintage)
            found = [row, row | overall | across]
        # An answer about another wine or another vintage than the one asked for is not the cellar's wine.
        asked = line["options_json"].get("wine_id"), line["options_json"].get("year")
        return [
            r | {"wine_id": line["wine_id"] if (r["vivino_wine_id"], r["vintage"]) == asked else None}
            for r in found
        ]

    def _row(self, item: Mapping[str, Any], **fields: Any) -> dict[str, Any]:
        """The fields that listings and wine pages share, in the columns of dim_vivino_wines."""
        wine_id = self._number("vivino_wine_id", item.get("wine_id"))
        vintage = self._number("vintage", item.get("year"))
        country, url = item.get("country"), _text(item.get("url"))
        code = _text(country)
        row = dict.fromkeys(self._columns) | {
            "vivino_key": f"{wine_id}:{vintage or 'all'}",
            "vivino_wine_id": wine_id,
            "producer": _name(item.get("winery")),
            "vintage": vintage,
            "country": _name(country)
            if isinstance(country, dict)
            else self._config["countries"].get(code, code),
            "region": _name(item.get("region")),
            "wine_type": _text(item.get("wine_type")),
            # Zero stands for a wine nobody rated yet, and for a price or a strength that is not known.
            "rating": self._number("rating", item.get("rating")) or None,
            "ratings_count": self._number("ratings_count", item.get("ratings_count")),
            "price_usd": self._price(_dict(item.get("price")), vintage),
            "url": url if url and url.startswith("https://www.vivino.com/") else None,
            "foods": [],
        }
        return row | fields | {"name": _text(fields["name"])}

    def _price(self, offer: Mapping[str, Any], vintage: float | None) -> float | None:
        """The offer in dollars, for one ordinary bottle of the vintage of the row."""
        if offer.get("currency") != "USD" or offer.get("bottle_ml") not in (None, 750):
            return None
        if vintage and offer.get("year") not in (None, vintage):
            return None
        return self._number("price_usd", offer.get("amount")) or None

    def _number(self, column: str, value: Any) -> float | None:
        """The value when its column takes it: a number of its kind, within its contract's limits or else its type's."""
        if value is None:
            return None
        spec = self._columns[column]
        limits, holds = spec.get("logicalTypeOptions", {}), _HOLDS[spec["physicalType"]]
        whole = spec["logicalType"] == "integer"
        fits = isinstance(value, int if whole else int | float) and not isinstance(value, bool)
        if fits and limits.get("minimum", -holds) <= value <= limits.get("maximum", holds):
            return value if whole else float(value)
        self.left_out[column] += 1
        return None


def _flavours(groups: Any, keep: Mapping[str, int]) -> str | None:
    known = [g for g in _list(groups) if isinstance(g, dict)]
    known.sort(key=lambda g: -(_amount(g.get("mentions")) or 0))
    words = [w for g in known[: keep["groups"]] for w in _texts(g.get("keywords"))[: keep["words"]]]
    return ", ".join(dict.fromkeys(words)) or None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _name(value: Any) -> str | None:
    """A winery or region: a plain name in listings, {id, name} on a wine page."""
    return _text(value.get("name") if isinstance(value, dict) else value)


def _text(value: Any) -> str | None:
    """One line of printable text: it came from a web page and is shown to people and models."""
    if not isinstance(value, str):
        return None
    printable = "".join(c if c.isprintable() else " " for c in value)
    return " ".join(printable.split())[:300] or None


def _texts(value: Any) -> list[str]:
    return [t for t in map(_text, _list(value)) if t]


def _amount(value: Any) -> float | None:
    """A number of zero or more, in a size the lake can hold."""
    fits = isinstance(value, int | float) and not isinstance(value, bool) and 0 <= value <= _HOLDS["DOUBLE"]
    return float(value) if fits else None
