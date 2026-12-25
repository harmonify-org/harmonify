"""A session's token counts from its AI tool's own log (Claude Code's transcript, Codex's rollout file), read as it
grows and kept beside the session's stream, marked running until the end so a hard kill of harmonify leaves them. At
the end the tool's log moves beside the stream, out of the customer's folder. A log of a shape harmonify doesn't know
counts nothing: never a wrong number."""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import json
import os
import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from harmonify.migration import log
from harmonify.system import files

if TYPE_CHECKING:
    from harmonify.ai.backend import Backend
    from harmonify.migration.layout import Migration

LOG = log.logger("loop")
EVERY = 5.0  # seconds between two reads of a running session's log: a hard kill loses at most these
CLAUDE_TOKENS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
CODEX_TOKENS = ("input_tokens", "cached_input_tokens", "output_tokens")  # cache_write_input_tokens: 0 when missing


@dataclass(frozen=True)
class Counts:
    """A session's sums: its requests, input (cache reads included), cache reads, cache writes, output, turns, and
    the times the tool compacted its context."""
    requests: int = 0
    input: int = 0
    cached: int = 0
    cache_write: int = 0
    output: int = 0
    turns: int = 0
    compactions: int = 0


def _ints(d: object, keys: tuple[str, ...]) -> list[int] | None:
    """`d`'s counts named `keys`, each a whole number >= 0; None when one isn't."""
    out = [d.get(k) for k in keys] if isinstance(d, dict) else [None]
    return out if all(type(v) is int and v >= 0 for v in out) else None  # type: ignore[return-value]


class ClaudeLog:
    """Claude Code's transcript: each `assistant` line is a reply (one line per content block, the counts repeated:
    the largest of each kept per message id); a reply off the main thread (`isSidechain`) is no turn. A compaction
    is its `compact_boundary` system line."""

    def __init__(self) -> None:
        self.replies: dict[str, list[int]] = {}
        self.main: set[str] = set()
        self.compactions = 0
        self.unknown = False

    def feed(self, ev: dict) -> None:
        if ev.get("type") == "system" and ev.get("subtype") == "compact_boundary":
            self.compactions += 1
        if ev.get("type") != "assistant":
            return
        msg = ev.get("message")
        if isinstance(msg, dict) and msg.get("model") == "<synthetic>":  # Claude Code's own (an error), no request
            return
        usage = _ints(msg.get("usage"), CLAUDE_TOKENS) if isinstance(msg, dict) else None
        if not isinstance(msg, dict) or not isinstance(msg.get("id"), str) or usage is None:
            self.unknown = True
            return
        rid = msg["id"]
        self.replies[rid] = [max(a, b) for a, b in zip(self.replies.get(rid, usage), usage)]
        if ev.get("isSidechain") is not True:
            self.main.add(rid)

    def counts(self) -> Counts:
        i, cr, cw, o = (sum(r[k] for r in self.replies.values()) for k in range(4))
        return Counts(len(self.replies), i + cr, cr, cw, o, len(self.main), self.compactions)


def _codex(usage: object) -> list[int] | None:
    """A Codex usage's input (cache reads in it), cache reads, cache writes (0 when missing) and output; None when one
    isn't a whole number >= 0."""
    n, write = _ints(usage, CODEX_TOKENS), usage.get("cache_write_input_tokens", 0) if isinstance(usage, dict) else 0
    return None if n is None or type(write) is not int or write < 0 else [n[0], n[1], write, n[2]]


class CodexLog:
    """Codex's rollout file: a `token_count` event_msg after every request, its `info.total_token_usage` the
    session's sums so far. Codex writes that count only once the request's commands end, but a `token_usage_record`
    as soon as the request ends: records after the last count are added, so a stop during a command still counts the
    request. A foreground compaction gets a record but never reaches the count (compact_remote_v2.rs, 0.167.0), so
    what a count's rise leaves of the records before it stays counted."""

    def __init__(self) -> None:
        self.total = Counts()
        self.since: list[Counts] = []  # the requests recorded after the last count
        self.beyond = Counts()  # recorded tokens no count holds: the foreground compactions'
        self.compactions = 0
        self.largest = 0  # the input of the largest request the service took
        self.unknown = False

    def feed(self, ev: dict) -> None:
        if ev.get("type") == "compacted":
            self.compactions += 1
        payload = ev.get("payload")
        if ev.get("type") == "token_usage_record":
            if (u := _codex(payload.get("usage") if isinstance(payload, dict) else None)) is None:
                self.unknown = True
                return
            self.since.append(Counts(1, *u, 1))
            return
        if ev.get("type") != "event_msg" or not isinstance(payload, dict) or payload.get("type") != "token_count":
            return
        if (info := payload.get("info")) is None:
            return
        if (u := _codex(info.get("total_token_usage") if isinstance(info, dict) else None)) is None:
            self.unknown = True
            return
        if last := _codex(info.get("last_token_usage")):
            self.largest = max(self.largest, last[0])
        now = Counts(self.total.turns, *u, self.total.turns)
        if now != self.total:  # a token_count repeated with the same sums is no new request
            old = dataclasses.astuple(self.total)[1:5]
            got = [sum(c) for c in zip(*(dataclasses.astuple(r)[1:5] for r in self.since))] or [0] * 4
            left = [max(g - (n - o), 0) for g, n, o in zip(got, u, old)]  # recorded, but not in this count's rise
            self.beyond = Counts(0, *(b + x for b, x in zip(dataclasses.astuple(self.beyond)[1:5], left)))
            turns = self.total.turns + max(len(self.since), 1)  # the requests this count holds, compactions too
            self.total = Counts(turns, *u, turns)
            self.since = []

    def counts(self) -> Counts:
        sums = [sum(v) for v in zip(*(dataclasses.astuple(c) for c in (self.total, self.beyond, *self.since)))]
        return dataclasses.replace(Counts(*sums), compactions=self.compactions)


class Counter:
    """One session's log read as it grows: `find` names it once it exists; `read` takes the whole lines written since
    the last read (a line still being written waits for the next)."""

    def __init__(self, parser: ClaudeLog | CodexLog, find: Callable[[], Path | None]):
        self.parser, self.find = parser, find
        self.path: Path | None = None
        self.offset = 0

    def read(self) -> bool:
        """New lines fed to the parser; True when any came. Never raises."""
        try:
            if self.path is None and (found := self.find()) is not None:
                self.path = found
            if self.path is None:
                return False
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return False
        end = data.rfind(b"\n") + 1
        self.offset += end
        for line in data[:end].splitlines():
            try:
                ev = json.loads(line)
            except (ValueError, RecursionError):  # never a half line: a broken one is a shape unknown
                self.parser.unknown = True
                continue
            if isinstance(ev, dict):
                self.parser.feed(ev)
        return end > 0

    def counts(self) -> Counts | None:
        """The sums so far; None when the log wasn't found or holds a shape harmonify doesn't know."""
        return None if self.path is None or self.parser.unknown else self.parser.counts()


def write(m: Migration, stream: Path, counts: Counts, exited: bool, running: bool = False, closed: bool = False) -> None:
    """The session's counts (integers and flags only) in m.sessions/<stream stem>.usage.json, replaced whole (never half
    written). `running`: the counts so far, while the session runs; the end writes its own over them, and those are
    never replaced: the first end, with the real exit, wins. `closed`: counted after harmonify was closed during it."""
    from harmonify.migration import records

    name = records.usage_name(stream)
    data = {"requests": counts.requests, "input": counts.input, "cached": counts.cached,
            "cache_write": counts.cache_write, "output": counts.output, "batches": counts.requests, "unread": 0,
            "turns": counts.turns, "compactions": counts.compactions, "exited": exited,
            **({"running": True} if running else {}), **({"closed": True} if closed else {})}
    try:
        if not running:  # an end's counts already there stay
            old = files.read_beneath(m.sessions, name, 1 << 20)
            with contextlib.suppress(ValueError, RecursionError, AttributeError):
                if old and json.loads(old).get("running") is not True:
                    return
        files.replace_beneath(m.sessions, name, json.dumps(data).encode("utf-8"), 0o600)
    except OSError as e:
        LOG.warning(f"writing the token counts beside {stream.name} failed: {e!r}")


def kept_name(stream: Path, tool: str) -> str:
    """The name the tool's log of `stream`'s session gets beside it: <stem>.<tool>-log.jsonl (never a stream's name)."""
    return f"{stream.stem}.{tool}-log.jsonl"


def keep(log_file: Path, m: Migration, stream: Path, tool: str) -> None:
    """The tool's log of the session moved beside its stream, never through a link nor into a folder there; from
    another disk copied (open_own) and the original deleted. A move that fails (a locked file, the rights) deletes it
    instead and is logged: never a failure of the session's end. Done only once the original is gone: one that can't
    be deleted (Windows: held open) stays, without a copy, for the next recover."""
    name, copied = kept_name(stream, tool), False
    try:
        try:
            files.rename_beneath(log_file.parent, log_file.name, m.sessions, name)
            return
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
        fd = files.open_own(m.sessions, name)
        copied = True
        with os.fdopen(fd, "wb") as out, open(log_file, "rb") as f:
            shutil.copyfileobj(f, out)
    except OSError as e:
        LOG.warning(f"keeping {tool}'s log of {stream.name} failed, deleted instead: {e!r}")
        if copied:  # a half copy: never kept as the log
            copied = False
            with contextlib.suppress(OSError):
                files.unlink_beneath(m.sessions, name)
    with contextlib.suppress(OSError):
        files.remove_tree(log_file)
    if os.path.lexists(log_file):
        LOG.warning(f"deleting {log_file} failed: it stays for the next run's start")
        if copied:
            with contextlib.suppress(OSError):
                files.unlink_beneath(m.sessions, name)


class Watch:
    """A running session's counter, read every EVERY seconds on its own thread, its counts saved as running when new
    lines came; `end` stops it, reads the rest and saves the end's counts."""

    def __init__(self, m: Migration, stream: Path, counter: Counter):
        self.m, self.stream, self.counter = m, stream, counter
        self.stop = threading.Event()
        self.lock = threading.Lock()  # one read at a time: a join that timed out never reads or writes twice
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"{stream.stem}-counts")

    def _run(self) -> None:
        while not self.stop.wait(EVERY):
            with self.lock:
                if self.stop.is_set():  # `end` reads the rest and writes the end's counts
                    return
                if self.counter.read() and (counts := self.counter.counts()) is not None:
                    write(self.m, self.stream, counts, False, running=True)

    def end(self, exited: bool) -> Path | None:
        """The session's end counts saved (none when its log wasn't found or wasn't readable: the running ones go
        too); returns the log, for `keep`."""
        self.stop.set()
        if self.thread.ident is not None:
            self.thread.join(EVERY + 5)
        if not self.lock.acquire(timeout=1):  # a read stuck (a hung drive): the running counts stay, the end goes on
            LOG.warning(f"{self.stream.name}: its tool's log didn't answer; its running counts stay")
            return self.counter.path
        try:
            self.counter.read()
            if (counts := self.counter.counts()) is not None:
                write(self.m, self.stream, counts, exited)
            else:
                if self.counter.path is not None:
                    LOG.warning(f"{self.counter.path}: a shape harmonify doesn't know; {self.stream.name}'s tokens "
                                "aren't counted from it")
                _drop(self.m, self.stream)
            return self.counter.path
        finally:
            self.lock.release()


def _drop(m: Migration, stream: Path) -> None:
    """The stream's counts file gone: the report counts the session from its stream."""
    from harmonify.migration import records

    with contextlib.suppress(OSError):
        files.unlink_beneath(m.sessions, records.usage_name(stream))


def first_id(stream: Path, of: Callable[[dict], str]) -> str:
    """The session id `of` finds in the first events of `stream` (its tool's start event); "" when none."""
    try:
        with open(stream, encoding="utf-8", errors="replace") as f:
            for _, line in zip(range(50), f):
                with contextlib.suppress(ValueError, RecursionError):
                    if isinstance(ev := json.loads(line), dict) and (found := of(ev)):
                        return found
    except OSError:
        pass
    return ""


def read(m: Migration, stream: Path) -> Counts | None:
    """The session's counts from the stream's counts file; None when it has none (its tool's log not read) or one
    that isn't whole numbers."""
    from harmonify.migration import records

    raw = files.read_beneath(m.sessions, records.usage_name(stream), 1 << 20)
    with contextlib.suppress(ValueError, RecursionError, AttributeError):
        d = json.loads(raw) if raw else None
        n = _ints(d, tuple(f.name for f in dataclasses.fields(Counts)))
        return Counts(*n) if n is not None else None
    return None


def _ended(m: Migration, stream: Path) -> bool:
    """True when the stream's counts file holds a session end's counts (never replaced: `write`)."""
    from harmonify.migration import records

    raw = files.read_beneath(m.sessions, records.usage_name(stream), 1 << 20)
    with contextlib.suppress(ValueError, RecursionError, AttributeError):
        return bool(raw) and json.loads(raw).get("running") is not True
    return False


def one_log(found: Iterable[Path]) -> Path | None:
    """A session's log among the paths named by its id: the only one, a regular file and never a link; else None."""
    found = list(found)
    return found[0] if len(found) == 1 and not files.is_link(found[0]) and found[0].is_file() else None


def listing(backends: list) -> dict[str, dict[str, list[Path]]]:
    """Each tool's folder listed once, by name only (Backend.left), for `recover`: per tool, the session ids it still
    keeps anything for, each with its log's paths. A listing that fails is empty (nothing recovered). Never raises."""
    out: dict[str, dict[str, list[Path]]] = {}
    for b in backends:
        try:
            out[_folder(b)] = b.left()
        except Exception as e:  # counting never stops a run
            LOG.warning(f"listing {b.tool}'s folder failed: {e!r}")
            out[_folder(b)] = {}
    return out


def _folder(b: Backend) -> str:
    """One name per folder a tool keeps sessions in: a custom service's tools have folders of their own."""
    return f"{b.name}:{b.driver}"


def _session(stream: Path, backends: list[Backend], left: dict[str, dict[str, list[Path]]]) -> tuple[Backend, str] | None:
    """The tool whose start event `stream` holds in its first events and whose folder (`left`) still keeps anything
    for that session, with the session id; None when none."""
    try:
        with open(stream, encoding="utf-8", errors="replace") as f:
            for _, line in zip(range(50), f):
                with contextlib.suppress(ValueError, RecursionError):
                    if isinstance(ev := json.loads(line), dict) and any(b.log_id(ev) for b in backends):
                        return next(((b, sid) for b in backends
                                     if (sid := b.log_id(ev)) and sid in left.get(_folder(b), {})), None)
    except OSError:
        pass
    return None


def _finished(stream: Path) -> bool:
    """True when the stream's last event is its tool's final result (Claude Code's `result`, Codex's
    `turn.completed`): harmonify was closed after the session ended by itself."""
    try:
        with open(stream, "rb") as f:
            f.seek(max(f.seek(0, os.SEEK_END) - (1 << 16), 0))
            tail = f.read()
    except OSError:
        return False
    for line in reversed(tail.splitlines()):
        with contextlib.suppress(ValueError, RecursionError):
            if isinstance(ev := json.loads(line), dict):
                return ev.get("type") in ("result", "turn.completed")
    return False


def _elsewhere(log_file: Path, m: Migration) -> bool:
    """True when the tool's own log of a session says it started outside `m`'s folder (Claude Code's first `cwd`,
    Codex's session_meta `cwd`): `m` is a copy of the migration that ran it, which may still be running it. A log
    that names no folder: False."""
    from harmonify.system import host

    try:
        with open(log_file, encoding="utf-8", errors="replace") as f:
            for _, line in zip(range(50), f):
                with contextlib.suppress(ValueError, RecursionError):
                    if not isinstance(ev := json.loads(line), dict):
                        continue
                    payload = ev.get("payload") if ev.get("type") == "session_meta" else None
                    cwd = payload.get("cwd") if isinstance(payload, dict) else ev.get("cwd")
                    if isinstance(cwd, str) and cwd:
                        a, b = (host.fold(os.path.realpath(x)) for x in (cwd, m.folder))
                        try:
                            return os.path.commonpath([a, b]) != b
                        except ValueError:  # another drive
                            return True
    except OSError:
        pass
    return False


def recover(m: Migration, backends: list, left: dict[str, dict[str, list[Path]]] | None = None) -> None:
    """At a run's start, and before a migration is removed, under its run lock: every session stream whose tool still
    keeps anything for the session id it names (harmonify was closed during the session, or its end couldn't clean
    up). Its log is counted to its end when the stream has no end's counts, moved beside the stream, and the rest the
    tool kept for the session deleted. Nothing not named by that id is touched. Never raises."""
    left = listing(backends) if left is None else left
    if not any(left.values()):  # the tools keep no session at all: no stream needs a look
        return
    try:
        names = sorted(n for n in os.listdir(m.sessions) if n.endswith(".jsonl"))
    except OSError:  # no sessions yet
        return
    kept = tuple(f".{b.log_name}-log.jsonl" for b in backends if b.log_name)
    for name in names:
        stream = m.sessions / name
        if name.endswith(kept) or (found := _session(stream, backends, left)) is None:
            continue  # no session's stream, or its tool keeps nothing for it: done
        b, sid = found
        ids = left[_folder(b)]
        try:
            path, parser = one_log(ids[sid]), b.log_parser()
            if path is not None and _elsewhere(path, m):  # a copied migration's stream: never another's log
                LOG.info(f"{stream.name}'s session ran in another folder: its log stays")
                continue
            if path is not None and parser is not None and not _ended(m, stream):
                counter = Counter(parser, lambda path=path: path)
                counter.read()
                if (counts := counter.counts()) is not None:
                    ended = _finished(stream)
                    write(m, stream, counts, ended, closed=not ended)
                else:  # a shape harmonify doesn't know: no count from it, never a wrong one
                    _drop(m, stream)
            b.after_round(m, None, stream)  # moves the log in, and deletes the rest the tool kept for the session
            if path is not None and os.path.lexists(path):  # after_round wouldn't (Claude Code's cleanup on a doubt)
                keep(path, m, stream, b.log_name)
                if not os.path.lexists(path):  # kept: the rest named by our own stream's id goes too
                    b.forget(sid, path)
        except Exception as e:  # counting never stops a run
            LOG.warning(f"recovering {stream.name}'s session log failed: {e!r}")


def sweep(folders: Iterable[Path], backends: list, own: Path | None = None, wait: float = 0) -> None:
    """`recover` for every migration in `folders`, each tool's folder listed once for all: `own` (the run's, under
    the caller's run lock) first, the others each under its run lock, waited for up to `wait` seconds (a running
    migration, a gone one, or one that can't be locked, is skipped: never a live session's log). Never raises."""
    from harmonify.migration import layout

    left = listing(backends)
    if own is not None:
        recover(layout.Migration(own), backends, left)
    mine = os.path.realpath(own) if own is not None else None
    for folder in folders:
        if os.path.realpath(folder) == mine:
            continue
        m = layout.Migration(folder)
        try:
            with layout.take_run_lock(m, "session logs", wait=wait):
                recover(m, backends, left)
        except (SystemExit, OSError):  # its run lock busy, the migration gone, or its lock file unreadable
            continue
