"""How a round ended and whether the run goes on. Judged only from harmonify's own facts and the AI tool's own events
and errors, never from the agent's words."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from harmonify.ai.backend import AccountError, Backend, Ended, Event, RateLimit, Retry, ServiceError, Stderr
from harmonify.ai.claude_code import ClaudeCode
from harmonify.migration import features
from harmonify.migration.layout import Migration

Ending = Literal["normal", "usage-limit", "network", "ai-busy", "hang", "crash", "logged-out", "plan-limit",
                 "key-refused", "credit", "model-unavailable", "paused", "stopped", "proxy-login"]
# rounds harmonify itself ended; a low disk ends one as paused: no count moves
# a stall on the network (harmonify.migration.stall): the network pause, or a crash when the host is reachable
HARMONIFY = {"timeout": "hang", "stopped": "stopped", "paused": "paused", "disk": "paused", "network": "network",
             "retrying": "crash"}
SKIP = {"build", "oh_modules", ".hvigor"}  # build output: never a change
# the account's endings that stop a run, first match wins: a refused key, credit, a model it can't use, logged out
STOPS = ("key-refused", "credit", "model-unavailable", "logged-out")


def events(stream: Path, backend: Backend | None = None) -> list[Event]:
    """Round `stream`'s neutral events, as its AI tool's backend reads them."""
    backend = backend or ClaudeCode()
    try:
        text = stream.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [e for line in text.splitlines() for e in backend.events(line)]


def ended(stream: Path, backend: Backend | None = None) -> Ended | None:
    """The round's last end event: a session can print two."""
    return next((e for e in reversed(events(stream, backend)) if isinstance(e, Ended)), None)


def _last_words(evs: list[Event], end: Ended | None) -> str:
    """The AI tool's last error: the failed end's text, else its last error message's, else its last line outside
    its event stream after its last event (its own stderr: a rejected flag, a crash), else "". A line before an event
    isn't why it stopped: Claude Code warns about harmonify's proxy certificate as each session starts."""
    if end is not None and not end.ok and end.text:
        return end.text
    said = [e.text for e in evs if isinstance(e, ServiceError) or (isinstance(e, AccountError) and e.named)]
    if said and said[-1]:
        return said[-1]
    after = itertools.takewhile(lambda e: isinstance(e, Stderr), reversed(evs))
    return next((e.text.strip() for e in after if not e.text.lstrip().startswith("{")), "")


def classify(stream: Path, code: int | str, end: Ended | None, reachable: Callable[[], bool],
             backend: Backend | None = None) -> tuple[Ending, dict]:
    """How round `stream` ended. A rate-limit rejection the round went on from (extra usage: the user's own setting)
    isn't a limit, and a limit read only from the tool's words yields to any error it named. `reachable` is called
    only for an abnormal end that matched nothing before it."""
    if isinstance(code, str):
        return HARMONIFY.get(code, "crash"), {}  # type: ignore[return-value]
    backend = backend or ClaudeCode()
    evs = events(stream, backend)
    abnormal = code != 0 or end is None or not end.ok
    text = _last_words(evs, end)
    for ev in reversed(evs) if abnormal else ():
        if isinstance(ev, RateLimit) and ev.rejected:
            return "usage-limit", {"resets_at": ev.resets_at, "text": text}
    account = [e for e in evs if isinstance(e, AccountError)]
    named = any(e.named for e in account) or any(isinstance(e, ServiceError) for e in evs)
    kinds = {e.kind for e in account if e.named or e.kind != "plan-limit" or not named}
    for stop in (*STOPS, "plan-limit"):
        if stop in kinds:
            return stop, {"text": text}  # type: ignore[return-value]
    if not abnormal:
        return "normal", {}
    if usage := [e for e in account if e.kind == "usage-limit"]:
        return "usage-limit", {"resets_at": usage[-1].resets_at, "text": text}
    if any(isinstance(e, ServiceError) and e.busy for e in evs):
        return "ai-busy", {"text": text}  # the service is busy or down for now: waited out like the network
    return ("crash" if reachable() else "network"), {"text": text, "fix": backend.fix(text), **_gave_up(evs)}


def _gave_up(evs: list[Event]) -> dict:
    """The AI tool's own retries the round ended on: their count, when its last event before its end and its error
    message was one (Claude Code says the error it gave up on after its last retry)."""
    last = next((e for e in reversed(evs) if not isinstance(e, Ended | Stderr | ServiceError | AccountError)), None)
    return {"attempts": last.attempt} if isinstance(last, Retry) and last.attempt else {}


def _link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _hash_file(h: "hashlib._Hash", path: str) -> None:
    """The file's bytes into `h`; opened without following a link or blocking (swapped for a FIFO since lstat)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))  # BINARY: Windows reads the bytes
    except PermissionError as e:
        if os.name == "nt" and getattr(e, "winerror", None) is None:  # the C runtime keeps only EACCES: Windows asked again
            from harmonify.system import win32

            win32.held_by_another(path)
        raise
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            while block := os.read(fd, 1 << 20):
                h.update(block)
    finally:
        os.close(fd)


def snapshot(m: Migration) -> str:
    """A hash of what counts as a change: migrated/'s contents (minus build output) and each feature row's id, name,
    state and reason. Never follows a link and never opens anything but a regular file."""
    h = hashlib.sha256()
    _tree(h, m.work / "migrated")
    try:
        rows = features.load(m.data)["rows"]
    except OSError:
        rows = []
    h.update(json.dumps([[r["id"], r["name"], r["state"], r["reason"]] for r in rows]).encode())
    return h.hexdigest()


def project_snapshot(project: Path) -> str:
    """A hash of the project folder's contents minus build output: what the final build and install were made
    from."""
    h = hashlib.sha256()
    _tree(h, project)
    return h.hexdigest()


def _tree(h: "hashlib._Hash", top: Path) -> None:
    for folder, dirs, names in os.walk(top):
        # a link or a Windows junction to a folder is hashed as an entry (its target), never walked into
        links = [d for d in dirs if _link(os.path.join(folder, d))]
        dirs[:] = sorted(d for d in dirs if d not in SKIP and d not in links)
        for name in sorted(names + links):
            path = os.path.join(folder, name)
            h.update(os.path.relpath(path, top).encode(errors="surrogateescape") + b"\0")
            try:
                st = os.lstat(path)
                if _link(path):
                    h.update(b"link " + os.fsencode(os.readlink(path)))
                elif stat.S_ISREG(st.st_mode):
                    _hash_file(h, path)
            except OSError as e:
                h.update(f"unreadable {e.errno}".encode())
            h.update(b"\0")


BACKSTOP = 3  # normal rounds in a row without a first-time close end the run (no-progress)
# minutes waited after each crash in a row, so an AI service outage of up to 20 minutes passes; the next crash stops
# the run (crash-loop)
CRASH_WAITS = (1, 1, 2, 3, 5, 8)
HANGS = 3  # hung rounds in a row without a change that stop the run: each one already took SESSION_SECONDS


class Progress:
    """The counts of one run: a change resets the quiet and crash counts; once the feature list is settled, two quiet
    normal rounds in a row or BACKSTOP normal rounds without a first-time close end the run (no-progress), and failed
    rounds without a change between them stop it (crash-loop)."""

    def __init__(self) -> None:
        self.quiet = self.crashes = self.hangs = self.dry = 0
        self.rule = ""  # "quiet" or "backstop", set when after() returns no-progress
        self.held = False  # a no-progress the DONE won over: a second failed final build after it ends the run

    def after(self, ending: Ending, changed: bool, first_closes: int = 1, settled: bool = True) -> str | None:
        """The run-end reason when the run must end now, else None. The defaults (the build-fix loop, which has no
        feature list) count quiet rounds only."""
        if ending in (*STOPS, "plan-limit"):
            return ending
        if changed:
            self.quiet = self.crashes = self.hangs = 0
        if ending == "normal":
            if settled:
                self.quiet += 0 if changed else 1
                self.dry = 0 if first_closes else self.dry + 1
                if self.quiet >= 2 or self.dry >= BACKSTOP:
                    self.rule = "quiet" if self.quiet >= 2 else "backstop"
                    return "no-progress"
        elif ending in ("crash", "hang") and not changed:
            self.crashes += ending == "crash"
            self.hangs += ending == "hang"
            if self.crashes > len(CRASH_WAITS) or self.hangs >= HANGS:
                return "crash-loop"
        return None

    def crash_wait(self, ending: Ending) -> int:
        """Seconds to wait before the next round after a crashed round `after` counted, else 0."""
        return CRASH_WAITS[self.crashes - 1] * 60 if ending == "crash" and self.crashes else 0
