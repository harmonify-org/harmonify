"""OS probes and services, each behind its own module. `bounded` caps calls that have no timeout of their own; `wait`
is every long main-thread wait."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")


_stuck: dict[str, threading.Thread] = {}  # a call site's (`key`) last call that ran past its time


def bounded(call: Callable[[], T], seconds: float, key: str = "") -> T:
    """`call()`'s result or exception within `seconds`, else TimeoutError. For calls with no timeout of their own
    (D-Bus through secretstorage, a DNS lookup): the call goes on in a daemon thread, which ends with it or with the
    process. With `key` (a call site a long migrate repeats), a call while that site's last late one still runs is a
    TimeoutError at once: never more than one stuck thread (and its socket) per site."""
    if key and (late := _stuck.get(key)) is not None and late.is_alive():
        raise TimeoutError(f"still no answer to the last call ({key})")
    box: dict[str, object] = {}

    def work() -> None:
        try:
            box["value"] = call()
        except BaseException as e:
            box["error"] = e

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(seconds)
    if th.is_alive():
        if key:
            _stuck[key] = th
        raise TimeoutError(f"no answer within {seconds:g} s")
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box["value"]  # type: ignore[return-value]


SLICE = 0.25  # Windows: how long Ctrl+C (interrupt_main) may wait for a wait to notice it


def wait(what: Any, timeout: float | None = None) -> Any:
    """`what.wait(timeout)` (a Popen: its exit code or TimeoutExpired; an Event: whether it was set), or a sleep of
    `what` seconds. One call on POSIX, where a stop's signal handler interrupts it. On Windows a wait of the C library
    isn't interrupted, so it waits in SLICE steps and the handler runs in between."""
    if isinstance(what, (int, float)):
        if os.name != "nt":
            return time.sleep(what)
        end = time.monotonic() + what
        while (left := end - time.monotonic()) > 0:
            time.sleep(min(left, SLICE))
        return None
    if os.name != "nt":
        return what.wait(timeout)
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        over = end is not None and time.monotonic() >= end
        try:
            got = what.wait(SLICE if end is None else max(min(SLICE, end - time.monotonic()), 0))
        except subprocess.TimeoutExpired as e:
            if over:
                raise subprocess.TimeoutExpired(e.cmd, timeout) from None  # type: ignore[arg-type]
            continue
        if got is not False or over:
            return got
