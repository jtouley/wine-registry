"""Working the tables out again behind the answers, after a change.

A change is recorded and sent at once; the tables follow, in a thread of their own. A chat app does not wait as long as a
build takes, and a call that it gave up on reads as "not recorded". Until then an answer names what it lacks
(`in_no_table`). If this process ends in between, the lines are safe, the tables are older than they are, and whoever asks
next finishes the job (`Renewal.start`).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from . import finished, settings, warehouse
from .enrichment import outside
from .ingest import wines
from .lake import HubError, Lake, Sync
from .taste import remarks
from .taste.vocabulary import READINGS, REMARKS

SETTLES_AFTER = 2.0  # seconds without another change until a build begins, so that several lead to one
TRY_AGAIN_AFTER = 300.0  # seconds after one that did not work
TRIES = 12  # without a change or a question in between
_log = logging.getLogger(__name__)
_ROUNDS = 5  # builds in a row, when lines keep arriving from here or from another computer


class Renewal:
    """The one build that may be under way for a lake, and the changes it is for."""

    def __init__(self, lake: Lake) -> None:
        self._lake = lake
        self._state = threading.Condition()
        self._thread: threading.Thread | None = None
        self._changes = 0  # that no build has begun for
        self._changed_at = 0.0
        self._failed_at = float("-inf")
        self._failures = 0
        self._trouble: str | None = None
        self._left_here: str | None = None  # of which lines the tables here must not replace the dataset's

    def changed(self) -> None:
        """Lines were added."""
        with self._state:
            self._changes += 1
            self._changed_at = time.monotonic()
            self._failed_at, self._failures = float("-inf"), 0
        finished.look_again(self._lake)
        self._begin()

    def start(self, *, by_the_rules_here: bool = False) -> None:
        """Finish what a process that ended left undone, here or on another computer; nothing when all is done.

        `by_the_rules_here`: also when another version of the program made the tables. For the one server that has nobody to
        run a build; two computers with different versions would undo each other's work.
        """
        if (
            time.monotonic() - self._failed_at < TRY_AGAIN_AFTER
            or self._left_here == self._lake.fingerprint()
        ):
            return
        other_rules = by_the_rules_here and finished.follow_other_rules(self._lake)
        if self._trouble or other_rules or finished.is_behind(self._lake):
            self._begin()

    def wait(self, seconds: float) -> bool:
        """Until the tables hold every change, or the time is up. Whether they do."""
        with self._state:
            return self._state.wait_for(lambda: self._thread is None, seconds)

    def trouble(self) -> Sequence[str]:
        """What went wrong with the last tables, for whoever asks now."""
        with self._state:
            return [self._trouble] if self._trouble else []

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
            self._thread = None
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
            held = self._settled()
            unreachable = self._fetched()
            if lost := finished.would_lose(self._lake):
                return self._left_as_they_are(lost, unreachable)
            warehouse.ensure_fresh(self._lake)
            sync = self._sent(unreachable)
            finished.look_again(self._lake)
            with self._state:
                self._changes -= held
                more = bool(self._changes)
            if unreachable:
                detail = unreachable
                break
            if not more and (sync is None or sync.complete or self._stay_here(sync)):
                return None
            # Refused when another computer sent lines meanwhile, so tables never replace those made from more lines.
            detail = "more changes came" if more or sync is None else sync.detail
            if self._waits_for_somebody(sync) and not more:
                break
        return f"the tables are not in the dataset yet: {detail}"

    def _sent(self, unreachable: str | None) -> Sync | None:
        if unreachable or not self._lake.remote:
            return None
        sync = self._lake.push("The tables, worked out again", replace_tables=settings.owns_tables())
        if sync.overruled:
            _log.warning("the tables in the dataset were replaced, although %s", sync.overruled)
        return sync

    def _waits_for_somebody(self, sync: Sync | None) -> bool:
        """Whether another push would end the same way until somebody has put something right."""
        return sync is not None and sync.tables_stay is not None

    def _settled(self) -> int:
        """Wait until no change has come for a moment. How many are waiting then."""
        while (quiet := time.monotonic() - self._changed_at) < SETTLES_AFTER:
            time.sleep(SETTLES_AFTER - quiet)
        with self._state:
            return self._changes

    def _stay_here(self, sync: Sync) -> bool:
        """Whether trying again is no use: the tables hold every line there is, and stay here for another reason. The lines
        are safe, and these tables answer everything here; another computer can send its own."""
        lines = {*self._lake.sources()}
        if not sync.arrived or not finished.made_of(self._lake) == lines >= {*self._lake.look().sources()}:
            return False
        _log.warning("the tables stay on this computer: %s", sync.detail)
        self._left_here = self._lake.fingerprint()
        return True

    def _left_as_they_are(self, lost: Sequence[str], unreachable: str | None) -> str:
        """Outside data comes from the owner's dataset; without it these tables would be worse than the ones there are.
        A publisher is never asked here. The lines are sent all the same."""
        titles = ", ".join(outside.entry(source)["title"] for source in lost)
        said = (
            f"the tables were left as they are, since outside data in them is not on this computer ({titles})"
        )
        if unreachable:
            return f"{said} and the dataset could not be read: {unreachable}"
        if self._lake.remote:
            self._lake.push("Lines, without new tables", tables=False)
            return f"{said} nor in the dataset"
        return said

    def _fetched(self) -> str | None:
        """Get what other computers sent. When the dataset cannot be reached: why not, and the tables are then worked out
        from what is here, so that a change made here is found here."""
        try:
            if self._lake.remote:
                self._lake.pull()
        except HubError as e:
            return str(e)
        return None


# --- what the tables lack -------------------------------------------------------------------------------------------

_MOST_NAMED = 10
_WORDS_SHOWN = 80  # characters of a remark
_DID = {
    "ordered": "ordered",
    "acquired": "added",
    "arrived_broken": "arrived broken",
    "cancelled": "order cancelled",
    "moved": "placed",
    "corrected": "changed",
    "opened": "opened",
    "consumed": "drunk",
    "gifted": "given away",
    "flawed_premox": "found faulty",
    "entered_by_mistake": "taken back",
}


def in_no_table(lake: Lake, manifest: Mapping[str, Any]) -> list[str]:
    """What was recorded on this computer and is not in these tables yet, in words: also by another program, or before
    this one was started. An answer without it reads as if the person did not have the wine."""
    made_of = {*manifest.get("raw_files", lake.sources())}
    new = [name for name in lake.sources() if name not in made_of and name.endswith(".jsonl")]
    if not new:
        return []
    known = wines.on_record(lake)
    bottled = {e["bottle_id"]: e["wine_id"] for e in lake.rows("raw_bottle_events") if e["wine_id"]}

    def called(line: Mapping[str, Any]) -> str:
        wine_id = line["wine_id"] or bottled.get(line.get("bottle_id"))
        return wines.name(known.get(wine_id or "", {})) or line.get("wine_name") or "a wine without a name"

    said = Counter(f"{called(line)} ({did})" for line, did in _new_lines(lake, new, bottled))
    said.update(_new_remarks(lake, new))
    lines = [f"{count} x {what}" if count > 1 else what for what, count in said.items()]
    return [
        *lines[:_MOST_NAMED],
        *([f"and {len(lines) - _MOST_NAMED} more"] if len(lines) > _MOST_NAMED else []),
    ]


def _new_remarks(lake: Lake, files: Sequence[str]) -> Iterator[str]:
    """What was said, taken back or read anew, each remark once. What was put otherwise since no longer stands."""
    new = {
        line["remark_id"]
        for name in files
        if name.startswith((lake.folder(REMARKS), lake.folder(READINGS)))
        for line in map(json.loads, (lake.root / name).read_text(encoding="utf-8").splitlines())
    }
    stands = remarks.standing(lake) if new else {}
    for remark_id, line in wines.latest(lake, REMARKS).items() if new else ():
        if remark_id in new:
            became = "taken back" if line["taken_back"] else "replaced since"
            yield f"“{_in_short(line['words'])}” ({'what they said' if remark_id in stands else became})"


def _in_short(words: str) -> str:
    """The start of what they said, on one line: it stands among the server's own notes."""
    line = " ".join(words.split())
    return line if len(line) <= _WORDS_SHOWN else f"{line[:_WORDS_SHOWN].rstrip()} …"


def _new_lines(
    lake: Lake, files: Sequence[str], bottled: Mapping[str, str]
) -> Iterator[tuple[dict[str, Any], str]]:
    """The lines of these files, each with what it did. A wine is named by itself only when nothing happened to a bottle
    of it."""
    lines: dict[str, list[dict[str, Any]]] = {}
    for name in files:
        of = lines.setdefault(name.rpartition("/dt=")[0], [])
        of += map(json.loads, (lake.root / name).read_text(encoding="utf-8").splitlines())
    events = lines.get(lake.folder("raw_bottle_events"), [])
    yield from ((event, _DID[event["event_type"]]) for event in events)
    named = {event["wine_id"] or bottled.get(event["bottle_id"]) for event in events}
    for table, did in (
        ("raw_tasting_notes", "tasted"),
        ("raw_wine_records", "described"),
        ("raw_web_facts", "read about"),
    ):
        for line in lines.get(lake.folder(table), []):
            wine = line["wine_id"] or line.get("wine_name")
            if wine not in named:
                named.add(wine)
                yield line, did
