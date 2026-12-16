"""A round's stream read live into the migration's log, through its AI tool's backend (neutral events)."""

from __future__ import annotations

import contextlib
import logging
import re
import time

from harmonify.ai.backend import Backend, Ended, Event, RateLimit, Retry, Started, Stderr, ToolResult, ToolUse
from harmonify.ai.claude_code import ClaudeCode

CUT = {"cut": 500}  # the log handler cuts these lines, after masking (harmonify.migration.log)
SESSION, AGENT = logging.getLogger("harmonify.session"), logging.getLogger("harmonify.agent")


class StreamLog:
    """One session's stream into the log, a line at a time: what the AI tool ran, how it ended, what it cost. The
    AI's own text isn't logged: it is in the stream."""

    def __init__(self, backend: Backend | None = None) -> None:
        self.backend = backend or ClaudeCode()
        self._uses: dict[str, tuple[str, float, bool]] = {}  # tool use id: (tool, when it was seen, a shell command)
        self._done: list[tuple[float, float]] = []  # the tool calls that got their result: (start, end), monotonic
        self.started: Started | None = None  # the first start event, raw: the saved stream is the masked copy
        self.began: float | None = None  # the round's start (the loop sets it), on the tool calls' monotonic clock
        self.connect_ms: int | None = None  # the time to open a connection to `connect_host` before the round
        self.connect_host = ""
        self.quiet_since = time.monotonic()  # the last line that was progress (not a retry notice or stderr)
        self.notice_last: float | None = None  # the latest network retry notice since then
        self.notice = ""  # the latest retry notice's text

    def times(self) -> dict[str, object]:
        """The round record's timing: its span so far and the union of its tool calls' intervals (a call without a
        result counts to now), both on one monotonic clock, and the connection time measured before it."""
        now = time.monotonic()
        total, end = 0.0, float("-inf")
        for a, b in sorted(self._done + [(t0, now) for _, t0, _ in list(self._uses.values())]):
            if b > end:
                total, end = total + b - max(a, end), b
        return {"span_s": round(now - self.began, 1) if self.began is not None else None, "tools_s": round(total, 1),
                "connect_ms": self.connect_ms, "connect_host": self.connect_host}

    def session_times(self) -> dict[str, object]:
        """A feature list, code check or build fix session's span and tool calls' time, for its record."""
        t = self.times()
        return {"span_s": t["span_s"], "tools_s": t["tools_s"]}

    def feed(self, line: str) -> None:
        events = self.backend.events(line)
        if line.strip() and not any(isinstance(e, (Retry, Stderr)) for e in events):
            self.quiet_since, self.notice_last = time.monotonic(), None
        for ev in events:
            if isinstance(ev, Retry):
                self.notice = ev.text
                if ev.network:
                    self.notice_last = time.monotonic()
            self._event(ev)

    def _event(self, ev: Event) -> None:
        if isinstance(ev, Stderr):  # the tool's own stderr (stderr=STDOUT)
            SESSION.warning(f"{self.backend.name}: {ev.text}", extra=CUT)
        elif isinstance(ev, Started):
            self.started = self.started or ev
            SESSION.info(f"{ev.detail or self.backend.tool}, session {ev.session_id or '?'}, cwd {ev.cwd or '?'}")
        elif isinstance(ev, RateLimit):
            when = "?"
            with contextlib.suppress(TypeError, ValueError, OverflowError, OSError):  # not a time
                when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ev.resets_at))  # type: ignore[arg-type]
            SESSION.log(logging.WARNING if ev.rejected else logging.INFO, f"rate limit {ev.kind}, resets {when}")
        elif isinstance(ev, Ended):
            SESSION.info(f"result {'ok' if ev.ok else 'error'}, {ev.turns if ev.turns is not None else '?'} turns, "
                         f"{ev.tokens}" + (f", cost estimate ${ev.cost_usd:.2f}" if ev.cost_usd is not None else ""))
        elif isinstance(ev, ToolUse):
            self._uses[ev.id] = (ev.name, time.monotonic(), bool(ev.command))
            AGENT.debug(f"{ev.name}: {ev.command or (ev.paths[0] if ev.paths else '') or ev.query}", extra=CUT)
        elif isinstance(ev, ToolResult):
            name, t0, shell = self._uses.pop(ev.id, ("?", None, False))
            how = "refused" if ev.refused else "error" if ev.error else "ok"
            now = time.monotonic()
            if t0 is not None:
                self._done.append((t0, now))
            took = f" in {now - t0:.1f} s" if t0 is not None else ""
            # a lone surrogate: a result cut inside an emoji; nothing returned (a file change): no size at all
            size = f", {len(ev.text.encode(errors='surrogatepass'))} B" if ev.measured else ""
            first = ""
            if shell and how != "refused" or how == "error":  # a failed call's first line is its reason
                lines = [s for s in ev.text.splitlines() if s.strip()]
                # Claude Code puts "Exit code N" before a failed command's output: its first line too
                first = "; ".join(lines[:2] if lines and re.fullmatch(r"Exit code \d+", lines[0]) else lines[:1])
            AGENT.log(logging.WARNING if ev.error else logging.INFO,
                      f"{name} {how}{took}{size}" + (f": {first}" if first else ""), extra=CUT)
