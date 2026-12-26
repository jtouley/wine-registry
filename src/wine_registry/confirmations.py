"""A yes of the person: good for exactly what was shown, for a few minutes, and once.

An app that got no answer in time sends its call again, and some send one several times at once. The first call with a
confirmation does the work; the others wait for it and get its answer.

The key and what was used are kept together, in memory alone, and are made anew at every start. So neither can outlive
the other: whatever was confirmed before a restart is asked again.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import anyio

GOOD_FOR = 900  # seconds
A_DAY = 86400  # for what somebody may answer when they next look at the chat


class Confirmations:
    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)
        self._used: dict[str, tuple[str, dict[str, Any]]] = {}  # the call it was used for, and the answer
        self._locks: dict[str, anyio.Lock] = {}
        self._from: dict[str, str] = {}  # by value: who said what was shown, where that was not the person

    def give(self, shown: str, good_for: int | None = None) -> str:
        """A value that stands for a yes to what is shown, should the person give one. No two are alike."""
        self._forget_the_old()
        start = f"{int(time.time()) + (good_for or GOOD_FOR)}-{secrets.token_hex(4)}"
        return f"{start}-{self._signed(start, shown)}"

    def holds(self, value: str, shown: str) -> bool:
        """Whether this was given for just that, not long ago, and nothing was saved with it yet."""
        start, _, signature = value.rpartition("-")
        if value in self._used or _until(start) < time.time():
            return False
        return hmac.compare_digest(signature.encode(), self._signed(start, shown).encode())

    def note_source(self, value: str, came_from: str) -> None:
        self._from[value] = came_from

    def source_of(self, value: str) -> str | None:
        """Where what was shown for this yes came from, for a second call that leaves it out."""
        return self._from.get(value)

    def use(self, value: str, call: str, answer: Mapping[str, Any]) -> None:
        """Something was saved with it: `answer` is what the same call gets from now on."""
        self._used[value] = (call, dict(answer))

    def answer_to(self, value: str, call: str) -> dict[str, Any] | None:
        """What this very call was answered before. Another one with a used confirmation gets nothing by it."""
        of, answer = self._used.get(value, ("", {}))
        return dict(answer) if of == call else None

    @asynccontextmanager
    async def one_at_a_time(self, value: str) -> AsyncIterator[None]:
        """Calls with one confirmation go one after the other."""
        lock = self._locks.setdefault(value, anyio.Lock())
        try:
            async with lock:
                yield
        finally:
            if not lock.statistics().tasks_waiting:
                self._locks.pop(value, None)

    def _signed(self, start: str, shown: str) -> str:
        return hmac.new(self._key, f"{start}\n{shown}".encode(), "sha256").hexdigest()[:20]

    def _forget_the_old(self) -> None:
        for value in [value for value in self._used if _until(value) < time.time()]:
            del self._used[value]
        for value in [value for value in self._from if _until(value) < time.time()]:
            del self._from[value]


def _until(value: str) -> int:
    until = value.partition("-")[0]
    return int(until) if until.isascii() and until.isdecimal() and len(until) <= 12 else 0


def named(tool: str, arguments: Mapping[str, Any]) -> str:
    """A call in short: the same one has the same values, whatever their order, and may leave out what is null."""
    given = {k: v for k, v in arguments.items() if v is not None and k != "confirmation"}
    return hashlib.sha256(json.dumps([tool, given], sort_keys=True, default=str).encode()).hexdigest()
