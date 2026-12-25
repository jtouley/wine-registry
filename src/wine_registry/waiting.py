"""Work that nobody waits for longer than it is worth."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future


def in_the_background[T](work: Callable[[], T], name: str) -> Future[T]:
    """Do it in a thread of its own, which does not keep the program from ending. `result(seconds)` waits that long."""
    answer: Future[T] = Future()

    def run() -> None:
        try:
            answer.set_result(work())
        except BaseException as e:
            answer.set_exception(e)

    threading.Thread(target=run, name=name, daemon=True).start()
    return answer
