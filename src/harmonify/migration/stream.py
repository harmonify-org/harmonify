"""A round's stream read live into the migration's log, through its AI tool's backend (neutral events)."""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from harmonify.ai.backend import (
    Background, Backend, Block, Ended, Event, RateLimit, Retry, Started, Stderr, ToolResult, ToolUse,
)
from harmonify.ai.claude_code import ClaudeCode

CUT = {"cut": 500}  # the log handler cuts these lines, after masking (harmonify.migration.log)
SESSION, AGENT = logging.getLogger("harmonify.session"), logging.getLogger("harmonify.agent")
COMPACTED = 3.0  # seconds the line says a compaction is over
TAIL = 4 << 20  # bytes of a stream's end another process reads: a long round's stream is 100s of MB
Kind = Literal["starting", "waiting", "thinking", "answering", "tool", "background", "compacting", "compacted",
               "retrying", "rate_limit", "network", "done"]


@dataclass(frozen=True)
class Status:
    """What a session's AI does now: "starting" (no line yet), "waiting" (its request is out), "thinking" (the model
    streams its thinking), "answering" (the model writes its answer or a tool call), "tool" (a command of the AI's
    runs), "background" (only commands it left running), "compacting" or "compacted" (its AI tool makes room in the
    context), "retrying", "rate_limit" or "network" (its AI tool retries a failed request, `retry` its newest notice),
    "done" (the session gave its result). `since`: seconds in this state, None when not known."""
    kind: Kind
    since: float | None
    retry: Retry | None = None
    background: int = 0  # the commands left running in the background
    took: float | None = None  # "compacted": how long the compaction took


class Steady:
    """What the status line shows, kept calm: a new state shows once it has lasted SHOW seconds (its own time), and
    once shown it stays at least HOLD seconds, its time counting on. A tool use with another word is another
    state."""

    SHOW, HOLD = 0.5, 3.0

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.clear()

    def clear(self) -> None:
        """Nothing shown (a pause, the session's end): the next state that lasted shows at once."""
        self._shown: tuple[Status, str, float, float] | None = None  # the status, its word, shown at, last fed

    def show(self, s: Status, word: str) -> tuple[Status, str] | None:
        """The status and word to show now for `s` and `word`; None while nothing lasted long enough."""
        now, shown, word = self.clock(), self._shown, word if s.kind == "tool" else ""
        lasted = s.since is None or s.since >= self.SHOW
        if shown is not None and (shown[0].kind, shown[1]) == (s.kind, word):
            self._shown = (s, word, shown[2], now)
        elif lasted and (shown is None or now - shown[2] >= self.HOLD):
            self._shown = (s, word, now, now)
        elif shown is not None:  # held: its time goes on
            held, word, _, fed = shown
            return (replace(held, since=held.since + now - fed) if held.since is not None else held), word
        else:
            return None
        return s, word


class StreamLog:
    """One session's stream into the log, a line at a time: what the AI tool ran, how it ended, what it cost, and
    what the session waits on now (`status`). The AI's own text isn't logged: it is in the stream."""

    def __init__(self, backend: Backend | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.backend, self.clock = backend or ClaudeCode(), clock
        self._uses: dict[str, tuple[str, float, bool]] = {}  # tool use id: (tool, when it was seen, a shell command)
        self._done: list[tuple[float, float]] = []  # the tool calls that got their result: (start, end), monotonic
        self.started: Started | None = None  # the first start event, raw: the saved stream is the masked copy
        self.began: float | None = None  # the round's start (the loop sets it), on the tool calls' monotonic clock
        self.connect_ms: int | None = None  # the time to open a connection to `connect_host` before the round
        self.connect_host = ""
        self.quiet_since = clock()  # the last line that was progress (not a retry notice or stderr)
        self.notice_last: float | None = None  # the latest network retry notice since then
        self.notice = ""  # the latest retry notice's text
        self.replies = 0  # the lines that were progress
        self.retry: Retry | None = None  # the newest retry notice since the last progress line, and the first's time
        self.retry_since: float | None = None
        self.notices = 0  # the retry notices since the last progress line
        self.healed: tuple[str, float] | None = None  # the newest retry's error (its notice when it says none), when
        # what the status line says, on the log's clock: the tool uses without a result yet and when each was seen;
        # the block the model streams and since when; the last compaction's start and end; the commands left running
        # and since when there were any; when the session last turned to waiting for the model (made, before any line)
        self._tools: dict[str, float] = {}
        self._block: str | None = None
        self._block_since = 0.0
        self._compacted: tuple[float, float] | None = None
        self._background, self._background_since = 0, 0.0
        self._waiting_since = clock()
        self._over = False  # the session gave its result, and nothing it does came after it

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
        events, now = self.backend.events(line), self.clock()
        before = self._doing()
        progress = bool(line.strip()) and not any(isinstance(e, (Retry, Stderr)) for e in events)
        if progress:
            self.quiet_since, self.notice_last, self.retry, self.retry_since = now, None, None, None
            self.replies, self.notices = self.replies + 1, 0
        for ev in events:
            if isinstance(ev, Retry):
                self.notice, self.retry, self.notices = ev.text, ev, self.notices + 1
                self.retry_since = now if self.retry_since is None else self.retry_since
                self.healed = (ev.cause or ev.text, now)
                if ev.network:
                    self.notice_last = now
            self._said(ev, now)
            self._event(ev)
        if progress and before is not None and self._doing() is None:
            self._waiting_since = now

    def _said(self, ev: Event, now: float) -> None:
        """What an event changes in what the AI does."""
        if isinstance(ev, ToolUse):
            self._tools[ev.id] = now
        elif isinstance(ev, ToolResult):
            self._tools.pop(ev.id, None)
        elif isinstance(ev, Block) and ev.kind is None:
            if self._block == "compaction":
                self._compacted = (self._block_since, now)
            self._block = None
        elif isinstance(ev, Block) and ev.kind != self._block:
            self._block, self._block_since = ev.kind, now
        elif isinstance(ev, Background):
            if ev.count and not self._background:
                self._background_since = now
            self._background = ev.count
        elif isinstance(ev, Started | Ended):
            self._tools, self._block = {}, None
        if isinstance(ev, Ended | Started | ToolUse | Block):
            self._over = isinstance(ev, Ended)

    def _doing(self) -> str | None:
        """What the AI does, or None while it waits for the model (a command it left running counts only when the
        model doesn't think): a wait starts as this turns None."""
        if self._over:
            return "done"
        if not self.replies:
            return "starting"
        if self._block in ("compaction", "answer"):
            return self._block
        if _shows_tool(self._block, self._block_since, list(self._tools.values())):
            return "tool"
        return "background" if self._background and self._block != "thinking" else self._block

    def status(self, now: float | None = None) -> Status:
        """What the session's AI does at `now` (on its clock; now by default)."""
        now = self.clock() if now is None else now
        # read once: the stream's thread changes them
        r, since, notices, block, tools = self.retry, self.retry_since, self.notices, self._block, list(self._tools.values())
        background, block_since = self._background, self._block_since
        said = functools.partial(Status, retry=r, background=background)
        if self._over:
            return Status("done", None)
        if r is not None and since is not None:
            kind = "network" if r.network else "rate_limit" if r.status == 429 else \
                "retrying" if notices >= 2 or (r.attempt or 0) >= 2 else None
            if kind is not None:
                return said(kind, now - since)
        if block == "compaction":
            return said("compacting", now - block_since)
        if (c := self._compacted) is not None and now - c[1] < COMPACTED:
            return said("compacted", now - c[1], took=c[1] - c[0])
        if _shows_tool(block, block_since, tools):
            return said("tool", now - max(tools))
        if block == "answer":
            return said("answering", now - block_since)
        if block == "thinking":
            return said("thinking", now - block_since)
        if background:
            return said("background", now - self._background_since)
        return said("starting" if not self.replies else "waiting", now - self._waiting_since)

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


def _shows_tool(block: str | None, block_since: float, tools: list[float]) -> bool:
    """Whether a tool use that runs is what the AI does: not while the model streams a block it started after the
    newest one (Codex's model goes on while a command it left runs)."""
    return bool(tools) and (block is None or block_since < max(tools))


def status_of(stream: Path, backend: Backend, also: Callable[[str], None] = lambda _: None) -> Status | None:
    """An open session's status read from its saved stream's last TAIL bytes, from their first whole line, by
    another process (harmonify status): every line counts as said when the file last changed, so neither a retry's
    length nor a thinking's is known (the model's lines renew the file's time). `also` reads each line too (the
    Activity that names the open tool's word). None when the stream can't be read."""
    try:
        said = stream.stat().st_mtime
        log = StreamLog(backend, clock=lambda: said)
        with stream.open("rb") as f:
            if (start := f.seek(0, os.SEEK_END) - TAIL) > 0:
                f.seek(start - 1)
                f.readline()  # the line the cut falls in
            else:
                f.seek(0)
            for raw in f:
                log.feed(line := raw.decode("utf-8", errors="replace").rstrip("\r\n"))
                also(line)
    except OSError:
        return None
    s = log.status(time.time())
    return replace(s, since=None) if s.kind in ("thinking", "retrying", "rate_limit", "network") else s
