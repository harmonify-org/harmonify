"""A network stall told from a healthy quiet round. Two failed probes in a row: "network". A reachable host never
ends a round for quiet, unless the AI tool's network notices keep coming NETWORK_STALL after a passing probe
("retrying")."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Literal

from harmonify.migration import phones

if TYPE_CHECKING:
    from collections.abc import Callable

    from harmonify.migration.stream import StreamLog

NETWORK_STALL = phones.GONE  # seconds of quiet before the probe runs, as for a missing phone
PROBE_AGAIN = 30  # seconds to the next probe after a failed one
PROBE_EVERY = 60  # seconds to the next probe after a passing one
# a network notice this recent means the notices are still coming: 2 x the longest interval measured (Codex 0.164.0's
# "waiting for network" backoff tops out at 63 s; Claude Code 2.1.312's api_retry delays at 39 s)
NOTICE_GAP = 126


class StallCheck:
    """Asked every wait step of one stream; level-triggered. A progress line (quiet_since moving on) clears it."""

    def __init__(self, streamlog: StreamLog, reachable: Callable[[], bool],
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.streamlog, self.reachable, self.clock = streamlog, reachable, clock
        self._seen = streamlog.quiet_since
        self._clear()

    def _clear(self) -> None:
        self.down = False  # two failed probes in a row since the last progress line
        self.back_since: float | None = None  # the first passing probe while down
        self.reachable_since: float | None = None  # the first passing probe while network notices still come
        self._fails, self._next = 0, 0.0

    def _coming(self, now: float) -> bool:
        last = self.streamlog.notice_last
        return last is not None and now - last <= NOTICE_GAP

    def probe(self) -> bool:
        """Runs the probe now and records it (the inventory pause's done())."""
        now, ok = self.clock(), self.reachable()
        self._next = now + (PROBE_EVERY if ok else PROBE_AGAIN)
        if ok:
            self._fails = 0
            if self.down and self.back_since is None:
                self.back_since = now
            if self.reachable_since is None and self._coming(now):
                self.reachable_since = now
        else:
            self._fails += 1
            self.down = self.down or self._fails >= 2
            self.back_since = self.reachable_since = None
        return ok

    def __call__(self) -> Literal["", "network", "retrying"]:
        s, now = self.streamlog, self.clock()
        if s.quiet_since != self._seen:
            self._seen = s.quiet_since
            self._clear()
        if now - s.quiet_since < NETWORK_STALL:
            return ""
        if now >= self._next:
            self.probe()
        if not self._coming(now):
            self.reachable_since = None
        if self.down and self.back_since is None:
            return "network"
        if self.reachable_since is not None and now - self.reachable_since >= NETWORK_STALL:
            return "retrying"
        return ""
