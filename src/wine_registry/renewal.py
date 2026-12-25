"""Working the tables out again behind the answers, after a change.

A change is recorded and sent at once; the tables follow, in a thread of their own. A chat app does not wait as long as a
build takes, and a call that it gave up on reads as "not recorded". If this process ends in between, the lines are safe,
the tables are older than they are, and whoever asks next finishes the job (`Renewal.start`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence

from . import finished, warehouse
from .lake import Lake

SETTLES_AFTER = 2.0  # seconds without another change until a build begins, so that several lead to one
TRY_AGAIN_AFTER = 300.0  # seconds after one that did not work
TRIES = 12  # without a change or a question in between
_ROUNDS = 5  # builds in a row, when lines keep arriving from here or from another computer


class Renewal:
    """The one build that may be under way for a lake, and the changes it is for."""

    def __init__(self, lake: Lake) -> None:
        self._lake = lake
        self._state = threading.Condition()
        self._thread: threading.Thread | None = None
        self._waiting: list[str] = []  # what changed and is in no table yet, in words
        self._changed_at = 0.0
        self._waited = False  # a question did, in vain, for the tables that are being worked out now
        self._failed_at = float("-inf")
        self._failures = 0
        self._trouble: str | None = None

    def changed(self, what: str) -> None:
        """Lines were added: `what` they say, for the answers given before the tables hold them."""
        with self._state:
            self._waiting.append(what)
            self._changed_at = time.monotonic()
            self._waited = False
            self._failed_at, self._failures = float("-inf"), 0
        finished.look_again(self._lake)
        self._begin()

    def start(self) -> None:
        """Finish what a process that ended left undone, here or on another computer; nothing when all is done."""
        if time.monotonic() - self._failed_at >= TRY_AGAIN_AFTER and finished.is_behind(self._lake):
            self._begin()

    def wait(self, seconds: float) -> bool:
        """Until the tables hold every change, or the time is up. Whether they do."""
        with self._state:
            return self._state.wait_for(lambda: self._thread is None, seconds)

    def wait_once(self, seconds: float) -> None:
        """The same, but only for the first question after a change: when that waited in vain, the next ones don't."""
        if not self._waited:
            self._waited = not self.wait(seconds)

    def notes(self) -> Sequence[str]:
        """What an answer has to say that is given now."""
        with self._state:
            missing = (
                f"your last change isn't in here yet: {'; '.join(self._waiting)}" if self._waiting else None
            )
            return [note for note in (missing, self._trouble) if note]

    def _begin(self) -> None:
        with self._state:
            if self._thread is None:
                # Not a daemon: a process that is only asked to end finishes the tables first.
                self._thread = threading.Thread(target=self._run, name="tables")
                self._thread.start()

    def _run(self) -> None:
        try:
            trouble = self._renew()
        except Exception as e:  # whatever it is, the lines are recorded and an answer has to say so
            trouble = f"the tables could not be worked out again: {e}"
        with self._state:
            self._trouble = trouble
            if trouble:
                self._failed_at = time.monotonic()
                self._failures += 1
                if self._failures < TRIES:
                    self._try_again()
            else:
                self._failures = 0
            self._thread, self._waited = None, False
            self._state.notify_all()

    def _try_again(self) -> None:
        """Also when nobody asks: lines that were not sent are on this computer alone. Does not keep the program from
        ending."""
        later = threading.Timer(TRY_AGAIN_AFTER, self.start)
        later.daemon = True
        later.start()

    def _renew(self) -> str | None:
        """Build and send until the tables hold every line, those of other computers included. What went wrong, if so."""
        detail = ""
        for _ in range(_ROUNDS):
            while (quiet := time.monotonic() - self._changed_at) < SETTLES_AFTER:
                time.sleep(SETTLES_AFTER - quiet)
            with self._state:
                held = len(self._waiting)
            if self._lake.remote:
                self._lake.pull()
            warehouse.ensure_fresh(self._lake, download=True)
            # Refused when another computer sent lines meanwhile, so tables never replace those made from more lines.
            sync = self._lake.push("The tables, worked out again") if self._lake.remote else None
            finished.look_again(self._lake)
            with self._state:
                del self._waiting[:held]
                more = bool(self._waiting)
            if not more and (sync is None or sync.complete):
                return None
            detail = sync.detail if sync else "more changes came"
        return f"the tables are not in the dataset yet: {detail}"
