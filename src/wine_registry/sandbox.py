"""The process in which the owner's own SQL condition runs. `queries.query_cellar` starts it; nothing else does.

    python -P -m wine_registry.sandbox

It is handed all it needs over stdin: a line of JSON with the condition and its limits, then a copy of the cellar's table
as an Arrow stream. It answers with one line of JSON, written when all of it is known: `bottle_ids`, or `failed` with the
reason. When a limit ends it there is no answer, and how it ended says which limit it was.

DuckDB is told to stay away from files and the network, and to keep within the limits. That does not hold inside one
long step or one large value, so the system is told too: no file or connection can be opened, and the time ends with
the process. Memory is limited by the system on Linux. macOS has no such limit that works, so there the process looks
how much it holds, many times a second, and ends itself; it can be somewhat over by then.
"""

from __future__ import annotations

import json
import os
import resource
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa

TABLE = "mart_cellar_current"
TOO_MUCH_MEMORY = 75  # exit code
NOT_ONE_CONDITION = "it must be one condition, as after WHERE, not a statement"
_LOOK_SECONDS = 0.01


def main() -> int:
    request = json.loads(sys.stdin.buffer.readline())
    con = _database(pa.ipc.open_stream(sys.stdin.buffer).read_all(), request)
    known = [row[0] for row in con.execute(f"SELECT bottle_id FROM {TABLE}").fetchall()]
    _limit_memory(request["memory_mb"] * 2**20)
    _open_nothing_more()
    signal.signal(signal.SIGALRM, signal.SIG_DFL)  # ends the process, whatever it is doing
    signal.setitimer(signal.ITIMER_REAL, request["seconds"])
    answer: dict[str, Any]
    try:
        found = _matching(con, request["condition"])
        # Only bottles of the cellar, each once: a condition can close its bracket and add rows of its own.
        answer = {"bottle_ids": [bottle_id for bottle_id in known if bottle_id in found]}
    except (MemoryError, duckdb.OutOfMemoryException):
        return TOO_MUCH_MEMORY
    except (ValueError, duckdb.Error) as e:
        answer = {"failed": (str(e).strip().splitlines() or [type(e).__name__])[0]}
    signal.setitimer(signal.ITIMER_REAL, 0)
    print(json.dumps(answer), flush=True)
    return 0


def _database(cellar: pa.Table, limits: dict[str, Any]) -> duckdb.DuckDBPyConnection:
    """A database in memory that holds one copy of the cellar's table and nothing else."""
    options: dict[str, Any] = {
        "memory_limit": f"{limits['memory_mb']}MB",
        "threads": limits["threads"],
        "temp_directory": "",  # what does not fit in memory is not put on the disk
    }
    con = duckdb.connect(config=options)
    con.register("incoming", cellar)
    con.execute(f"CREATE TABLE {TABLE} AS SELECT * FROM incoming")
    con.unregister("incoming")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


def _matching(con: duckdb.DuckDBPyConnection, condition: str) -> set[str]:
    condition.encode()  # raises for half a character, which the database could not name
    # The newline keeps a trailing comment from swallowing the bracket.
    sql = f"SELECT bottle_id FROM {TABLE} WHERE ({condition}\n)"
    statements = con.extract_statements(sql)
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise ValueError(NOT_ONE_CONDITION)
    return {row[0] for row in con.execute(sql).fetchall()}


# --- what the system is told ----------------------------------------------------------------------------------------


def _open_nothing_more() -> None:
    """No file and no connection from here on, and no picture of the memory on the disk after a crash."""
    for what in (resource.RLIMIT_NOFILE, resource.RLIMIT_FSIZE, resource.RLIMIT_CORE):
        resource.setrlimit(what, (0, 0))


def _limit_memory(more: int) -> None:
    """Hold at most `more` bytes beyond what is held now."""
    if sys.platform == "linux":
        _have_it_refused(more)
    else:
        _end_beyond(more)


def _have_it_refused(more: int) -> None:
    pages = int(Path("/proc/self/statm").read_text().split()[0])
    most = pages * resource.getpagesize() + more
    resource.setrlimit(resource.RLIMIT_AS, (most, most))


def _end_beyond(more: int) -> None:
    most = _most_held() + more

    def look() -> None:
        while _most_held() <= most:
            time.sleep(_LOOK_SECONDS)
        os._exit(TOO_MUCH_MEMORY)

    threading.Thread(target=look, daemon=True).start()


def _most_held() -> int:
    """The most memory this process has held, in bytes; Linux counts it in KiB."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1024 if sys.platform == "linux" else 1)


if __name__ == "__main__":
    sys.exit(main())
