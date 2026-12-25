"""The tools that the owner has let in to the online server, and what each may do.

One small file for each in WINE_REGISTRY_STATE, which outlives a restart. It holds no token, only the SHA-256 of one: whoever
reads the folder cannot come in with it. What is asked at every request is asked here, so a disconnected tool is out at once.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

DAY = 86400
AGAIN_WITHIN = 60  # seconds in which a renewal that is asked for twice gets the same answer twice
logger = logging.getLogger(__name__)


@dataclass
class Connection:
    """One tool that the owner let in."""

    name: str
    where: str = ""  # who got its first token, in words; empty for a token that the owner made
    address: str = ""  # and the whole address that it went to
    saves: bool = False  # whether it may save, or only read
    client_id: str = ""
    scope: str = ""  # what it asked for, said back to it. It means nothing here: `saves` does
    owner_id: str = ""
    ends: float = 0
    made: str = ""
    used: str = ""
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    tokens: dict[str, float] = field(default_factory=dict)  # the hash of each, and until when it is good
    renewal: str = ""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_token(id: str) -> str:
    return f"wr_{id}_{secrets.token_urlsafe(32)}"


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


class Connections:
    """All of them. `owner_id` is the fixed id of the one account whose tools are let in."""

    def __init__(self, folder: Path, owner_id: str, token_seconds: int, unused_days: int) -> None:
        self._folder, self._owner_id = folder, owner_id
        self._token_seconds, self._unused = token_seconds, unused_days * DAY
        self._all: dict[str, Connection] = {}
        self._answers: dict[str, tuple[float, tuple[str, str]]] = {}  # to renewals, by their hash
        for file in folder.glob("*.json"):
            try:
                found = Connection(**json.loads(file.read_text(encoding="utf-8")))
            except (ValueError, TypeError):
                logger.warning("Left out a connection that cannot be read: it has to be made again")
                continue
            self._all[found.id] = found

    def all(self) -> list[Connection]:
        """Those that are still good, the newest first."""
        for ended in [c for c in self._all.values() if not self._is_good(c)]:
            self.disconnect(ended.id)
        return sorted(self._all.values(), key=lambda c: (c.made, c.id), reverse=True)

    def add(self, new: Connection) -> tuple[str, str]:
        """Let a tool in. Its first token, and the one to renew it with."""
        new.owner_id, new.made = self._owner_id, _today()
        return self._issue(new, renewal=True)

    def add_token(self, name: str, saves: bool, days: int) -> str:
        """A token for something that can only send a header. It is not renewed."""
        ends = time.time() + days * DAY
        new = Connection(name=name, saves=saves, owner_id=self._owner_id, ends=ends, made=_today())
        token = _new_token(new.id)
        new.tokens[_hash(token)] = ends
        self._keep(new)
        return token

    def by_token(self, token: str) -> Connection | None:
        """Whose token this is, if it is good now."""
        found = self._named_in(token)
        if found is None or found.tokens.get(_hash(token), 0) < time.time():
            return None
        if found.used != _today():
            found.used = _today()
            self._keep(found)
        return found

    def by_renewal(self, token: str) -> Connection | None:
        """Whose renewal this is. One that was replaced, however long ago, is in two hands: its tool is thrown out."""
        found, hashed = self._named_in(token), _hash(token)
        if found is None:
            return None
        if secrets.compare_digest(hashed, found.renewal) or self._answer_to(hashed):
            return found
        # The name of a connection stands in its tokens and nowhere else, so this was one of them.
        logger.warning("Disconnected a tool: an old renewal of it was used")
        self.disconnect(found.id)
        return None

    def renew(self, connection: Connection, token: str, once: bool) -> tuple[str, str]:
        """New tokens for a renewal that `by_renewal` found. `once`: the renewal is replaced too.

        A tool whose answer was lost on the way asks again: within a minute it gets that same answer.
        """
        if (again := self._answer_to(_hash(token))) is not None:
            return again
        if not once:
            return self._issue(connection)[0], token
        given = self._issue(connection, renewal=True)
        self._answers[_hash(token)] = (time.time() + AGAIN_WITHIN, given)
        return given

    def _answer_to(self, hashed: str) -> tuple[str, str] | None:
        self._answers = {h: kept for h, kept in self._answers.items() if kept[0] > time.time()}
        return self._answers[hashed][1] if hashed in self._answers else None

    def let_save(self, id: str, saves: bool) -> None:
        if (found := self._all.get(id)) is not None:
            found.saves = saves
            self._keep(found)

    def disconnect(self, id: str) -> None:
        if self._all.pop(id, None) is not None:
            (self._folder / f"{id}.json").unlink(missing_ok=True)

    def _named_in(self, token: str) -> Connection | None:
        found = self._all.get(token.split("_", 2)[1]) if token.count("_") >= 2 else None
        return found if found is not None and self._is_good(found) else None

    def _is_good(self, connection: Connection) -> bool:
        return connection.owner_id == self._owner_id and connection.ends > time.time()

    def _issue(self, connection: Connection, renewal: bool = False) -> tuple[str, str]:
        now, token, renew_with = time.time(), _new_token(connection.id), ""
        connection.tokens = {h: until for h, until in connection.tokens.items() if until > now}
        connection.tokens[_hash(token)] = now + self._token_seconds
        connection.ends = now + self._unused
        if renewal:
            renew_with = _new_token(connection.id)
            connection.renewal = _hash(renew_with)
        self._keep(connection)
        return token, renew_with

    def _keep(self, connection: Connection) -> None:
        """Written before it counts. On a Space's bucket a file is safe once it is closed."""
        file = self._folder / f"{connection.id}.json"
        file.write_text(json.dumps(asdict(connection)), encoding="utf-8")
        self._all[connection.id] = connection
