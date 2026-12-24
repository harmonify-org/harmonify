"""The report's facts, as plain data (no HTML): from harmonify's run records, the rounds' streams and the work folder.
Every read is tolerant: a missing, unreadable or malformed source means "not known", never an error."""

from __future__ import annotations

import functools
import json
import math
import os
import re
import stat
from collections import Counter, defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import urlsplit

from harmonify import config, consent, masking, messages
from harmonify.ai import backend as ai
from harmonify.ai import codex
from harmonify.ai.backend import Backend
from harmonify.ai.codex.errors import RETRY
from harmonify.migration import (agent_loop, features, finish, fix, inspection, inventory, issues, needs_you,
                                 own_project, pause, records, rules, secrets, source_platform, translation)
from harmonify.migration.app_identity import template_values_left
from harmonify.migration.layout import DATA, Migration
from harmonify.toolchain import huawei
from harmonify.system.files import is_link, read_beneath
from harmonify.ai.claude_code import DENIED, PATH_KEYS, TOKENS, _num, _text
from harmonify.ai.claude_code import arg as _arg
from harmonify.system import host
from harmonify.report import source_size, zh

# the language of the page being rendered: "en", or "zh" while render builds a Chinese page
LANG: ContextVar[Literal["en", "zh"]] = ContextVar("report_lang", default="en")


def tr(text: str) -> str:
    """One of the report's English texts in the page's language (report/zh.py); English when it has no Chinese yet."""
    return zh.TEXT.get(text, text) if text and LANG.get() == "zh" else text


# the AI's own words in Chinese (migration.translation), by key; while ai_texts renders: every one of them seen; while a
# copy renders: the ones it shows that have no Chinese
AI_ZH: ContextVar[dict[str, str]] = ContextVar("report_ai_zh", default={})
SEEN: ContextVar[list[str] | None] = ContextVar("report_ai_seen", default=None)
MISSED: ContextVar[list[str] | None] = ContextVar("report_ai_missed", default=None)


def ai_text(text: str) -> str:
    """The AI's own words, as it wrote them, in the page's language: their stored translation on a Chinese page."""
    if not text.strip():
        return text
    if (seen := SEEN.get()) is not None:
        seen.append(text)
    if LANG.get() != "zh":
        return text
    if (own := translation.fixed(text)) is not None:
        return own
    if (done := AI_ZH.get().get(translation.key(text))) is not None:
        return done
    if (missed := MISSED.get()) is not None:
        missed.append(text)
    return text


MEMO: ContextVar[dict | None] = ContextVar("report_memo", default=None)


def once[T](fn: Callable[..., T]) -> Callable[..., T]:
    """`fn` computed once per page (while render sets MEMO): both copies share its reads of the disk, the records and
    the streams. Only for language-free values, which callers never change."""
    @functools.wraps(fn)
    def memo(*args: object, **kw: object) -> T:
        if (seen := MEMO.get()) is None:
            return fn(*args, **kw)
        if (k := (fn.__name__, args, tuple(sorted(kw.items())))) not in seen:
            seen[k] = fn(*args, **kw)
        return seen[k]
    return memo


measure = once(source_size.measure)


@once
def _read(m: Migration) -> list[dict]:
    """Read once per page: the report never changes the records."""
    return records.read(m)


# a record's reason: harmonify's own words in the copy's language; a tool's or the system's text after them stays
OWN_PREFIXES = ("it ended with an error: ", "harmonify couldn't start it: ", "harmonify couldn't copy the project: ",
                "the rows couldn't be merged: ")


def own(why: str) -> str:
    return next((tr(p) + tr(why[len(p):]) for p in OWN_PREFIXES if why.startswith(p)), tr(why))


def ai_translations(m: Migration) -> dict[str, str]:
    return translation.stored(m)


def count(n: int, word: str) -> str:
    """"1 file", "3 files"; in Chinese the word's own form ("3 个文件")."""
    if LANG.get() == "zh":
        return f"{n:,} {tr(word)}"
    return f"{n:,} {word}" if n == 1 else f"{n:,} {word}s"


REPORT_WIDTH = 600  # characters per item of the AI's list
JOURNAL = "the AI's notes (harmonify-data/work/JOURNAL.md)"  # a section's first mention of JOURNAL.md
KEPT_OUT = ("The AI left a placeholder marked \"harmonify: needs you\" at each place that needs one of your keys or "
            "service settings. Search the project for those words and fill in your own values. For service settings "
            "files, use your app's values from AppGallery Connect.")
OUTSIDE_SHOWN = 20
BUILD_COPY = os.sep + os.path.join(DATA, "build-copy")  # a migration's build root, below its folder
OUTSIDE = "Files and folders outside the work folder the AI read or searched:"
SIDECAR_MAX = 1 << 20  # bytes: a long round's per-request input series still fits
SPEED_LEAST = 10  # seconds: a shorter basis isn't timed (a round that ended at once)
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")  # never %b (locale)
PAUSED = "{time}, {wait}: {cause}."
PAUSED_OPEN = "{time}, {wait}: {cause} (the run ended during the pause)."
PAUSED_CUT = "{time}: {cause} (the run ended during the pause)."  # harmonify closed in it, its length unknown
LIST_STREAM = re.compile(r"inventory-(maker|missing)-(\d+)(?:-\d+)?\.jsonl")

# full: the AI tool's final count covers all of it; partly: work went on after its last final count (Claude Code
# streamed more, or Codex's turn failed after one that completed); none: no count at all
Counted = Literal["full", "partly", "none"]
# tool: the AI tool's own final count in the stream; requests: the requests the AI tool finished, from the stream's
# sidecar (read from the tool's own log of the session, harmonify.ai.session_log); replies: no log read, so Claude
# Code's input and cache counts from its last final count (if any) and the replies it streamed after it, its output not
# counted (a reply's output count is the one at its start)
Source = Literal["tool", "requests", "replies"]
# a Claude Code reply's input and cache counts, in TOKENS' order
REPLY_TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


@dataclass
class Round:
    n: int
    start: datetime | None
    seconds: float | None
    turns: int | None
    input: int
    cache_write: int
    cache_read: int
    output: int | None
    counted: Counted
    cost: float | None
    api_key: bool | None  # None: no init event, so not known
    models: list[str]
    cc_versions: list[str]
    span_s: float | None = None  # the round's span and its tool calls' time, on harmonify's one clock
    tools_s: float | None = None
    connect_ms: float | None = None  # the connection time to `connect_host` before the round; None: not measured
    connect_host: str = ""  # "": the round record has no connection field (made before harmonify measured it)
    speed_basis: float | None = None  # the seconds the output is divided by; None: no output/s figure
    codex: bool = False  # Codex's stream
    old: bool = False  # a round recorded before harmonify timed tool calls
    failed: bool = False  # Codex reported turn.failed
    failed_text: str = ""  # its error (or a non-retry error event's)
    source: Source = "tool"
    # counted from requests: it ended while the AI tool worked, some token use maybe not counted; "stopped" (harmonify
    # ended it) or "crashed" (the tool exited by itself with no final report); "": neither
    ended_early: str = ""
    unread: bool = False  # counted from requests: some token counts couldn't be read (an older harmonify's sidecar)
    closed: bool = False  # counted from requests: harmonify was closed while the AI tool worked
    unended: bool = False  # no end record: timed up to its stream's last change (records.with_unended)
    turns_result: bool = False  # its turns are Claude Code's result's num_turns, not its log's replies


@dataclass
class ListPass:
    name: str  # "maker" or "missing"; "build" for a build-fix round
    tried: int  # a build-fix round's number
    counted: Counted
    failed: bool
    failed_text: str
    source: Source = "tool"
    ended_early: str = ""
    unread: bool = False
    closed: bool = False
    codex: bool = False  # Codex's stream


@dataclass
class ListUsage:
    """The feature list passes (or the build-fix rounds): tokens (input, cache write, cache read, output) of the passes
    with a final count, turns of the passes that count them (None when none does), `counted` None when there is no pass
    stream at all, the passes not fully counted or failed (a failed pass may be `full`), the API-key cost estimate,
    and the passes' first start and summed time."""
    tokens: list[int]
    turns: int | None
    counted: Counted | None
    short: list[ListPass]
    cost: float | None
    start: datetime | None
    seconds: float | None
    speed_basis: float | None = None  # the seconds the output is divided by; None: no output/s figure
    whole: bool = False  # passes recorded before harmonify timed their tool calls: over their whole time
    speed_output: int = 0  # the output of the timed sessions, over `speed_basis`
    unended: bool = False  # a session with no end record: timed up to its stream's last change
    no_output: bool = False  # no session's output is counted (each from its replies): the row's output isn't either
    turns_result: bool = False  # a session's turns are Claude Code's result's num_turns (Round.turns_result)


@dataclass
class Pause:
    start: datetime | None
    seconds: float | None  # None: not readable
    cause: str
    after: int | None  # the round it came after
    ended: bool = True  # False: no resume (the run ended during it), so its length runs to its run's end


@dataclass
class Row:
    label: str
    lines: list[str]
    action: str | None = None  # several actions: one per line
    ai: int = 0  # the first `ai` lines are the AI's own words: shown as plain text, its marks taken away
    # a to-do list, no lines: (what, how many, why, the features that wait for it: each one's name and own why,
    # Huawei's guides for it: each one's label and URL)
    parts: list[tuple[str, str, str, list[tuple[str, str]], list[tuple[str, str]]]] = field(default_factory=list)
    guides: list[list[tuple[str, str]]] = field(default_factory=list)  # one per AI line: Huawei's guides it asks for
    count: str = ""  # beside the label of such a list: its total
    folded: bool = False  # Needs your setup shows it closed: a long list with nothing to decide


@dataclass
class ToolUse:
    web_searches: int
    fetch_hosts: dict[str, int]
    hulistmi: int
    outside: list[str]
    searches_by: dict[str, int] = field(default_factory=dict)  # by the company of the AI whose rounds searched
    outside_by: dict[tuple[str, str], list[str]] = field(default_factory=dict)  # by the AI whose rounds read them


@dataclass
class Ending:
    finished: bool
    why: str  # "": nothing recorded, the row is left out
    summary: str | None
    final_build: str = ""  # harmonify's own final build: "passed", "failed (3 errors)", "" before one


@dataclass
class RunInfo:
    effort: list[str]
    harmonify: list[str]
    phones: list[str]
    max_rounds: int | None
    tools: list[str] = field(default_factory=list)


@dataclass
class _Stream:
    """One round's stream, read once: only what the report needs (a Write's content would be megabytes)."""
    api_key: bool | None = None
    cwd: str | None = None  # the session's working folder (init)
    init_models: list[str] = field(default_factory=list)
    cc_versions: list[str] = field(default_factory=list)
    results: int = 0
    turns: int = 0
    usage: list[int] = field(default_factory=lambda: [0, 0, 0, 0])  # the last result's modelUsage, all models
    models: list[str] = field(default_factory=list)
    cost: float | None = None
    text: str | None = None  # the last result's text
    late: bool = False  # Claude Code: a reply (assistant message with usage) after the last result
    streamed: list[int] = field(default_factory=lambda: [0, 0, 0, 0])  # those replies' input and cache counts
    failed: bool = False  # Codex: turn.failed
    unended: bool = False  # Codex: a turn began after the last one that ended (a message's own turn, cut off)
    failed_text: str = ""
    uses: list[tuple[str, str]] = field(default_factory=list)  # counted tool uses: (name, path or URL)
    codex: bool = False  # Codex's stream: no turn count, model or version in it (the run's record names them)
    started: set[str] = field(default_factory=set)  # Codex's item ids seen at item.started


def _add(seen: list[str], v: object) -> None:
    if isinstance(v, str) and v and v not in seen:
        seen.append(v)


def _time(v: object) -> datetime | None:
    """A record's UTC time; None when unreadable, or one the local clock can't show (west of UTC, year 1 is before
    year 1 locally; the Windows clock shows nothing before 1970): the report shows times locally."""
    try:
        d = datetime.strptime(str(v), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        d.astimezone()
        return d
    except (ValueError, OverflowError, OSError):
        return None


def _amount(v: object) -> float | None:
    """A recorded number: finite and not negative (a bool, a text or a NaN isn't one)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0:
        return float(v)
    return None


def _speed_basis(output: int | None, counted: Counted, basis: float | None) -> float | None:
    """A partly counted round or pass is timed too: its finished requests leave out only the one in flight when it
    ended."""
    return basis if output is not None and counted != "none" and basis is not None and basis >= SPEED_LEAST else None


def _counted(s: _Stream) -> Counted:
    return "none" if not s.results else "partly" if s.late or s.failed or s.unended else "full"


def _claude_counts(s: _Stream) -> tuple[list[int], Counted, Source]:
    """A Claude Code stream's tokens with no log read: its last result's modelUsage (cumulative) when nothing came after
    it; else the result's input and cache counts plus the replies' after it, partly and its output not counted
    (`replies`)."""
    if s.results and not s.late:
        return s.usage, "full", "tool"
    if not s.late:  # no result, no reply
        return s.usage, "none", "tool"
    return [s.usage[0] + s.streamed[0], s.usage[1] + s.streamed[1], s.usage[2] + s.streamed[2], 0], "partly", "replies"


def _counts(s: _Stream, p: Path) -> tuple[list[int], Counted, Source, str, bool, bool, int | None, bool]:
    """A stream's tokens (new input, cache writes, cache reads, output), how fully counted, from what, how it ended
    early, whether counts were unreadable or harmonify was closed during it, its turns, and whether those are Claude
    Code's num_turns. The stream's full final count wins (it has requests the tool's log leaves out, like web page
    summaries) unless the sidecar counts more. New values: the cached `_Stream` is never changed."""
    side = _sidecar(p)
    # a log read with no request finished still counts its turns (never in an older Codex receiver's files)
    side = side if side is not None and (side.requests >= 1 and side.batches >= 1 or side.turns is not None) else None
    usage, counted, source = _codex_counts(s) if s.codex else _claude_counts(s)
    logged = [max(side.input - side.cached, 0), side.cache_write, side.cached, side.output] if side else []
    if side is not None and (counted != "full" or sum(logged) > sum(usage)):
        # an end in the stream; none (or a turn begun after it): killed or crashed, some token use maybe lost
        ended = (s.failed or s.results > 0) and not s.unended
        closed = side.running or side.closed
        full = side.exited and side.unread == 0 and ended and not closed
        early = "" if closed or side.exited and ended else "crashed" if side.exited else "stopped"
        return logged, "full" if full else "partly", "requests", early, side.unread > 0, closed, side.turns, False
    turns = side.turns if side is not None and side.turns is not None else None if s.codex or not s.results \
        else s.turns
    logged_turns = side is not None and side.turns is not None
    return usage, counted, source, "", False, False, turns, turns is not None and not logged_turns


@dataclass(frozen=True)
class _Sidecar:
    """A stream's token counts file (harmonify.ai.session_log): sums of the requests the AI tool finished, batches
    read (one per request, except an older Codex receiver's) and lost, whether the tool exited by itself, whether these
    are running counts (harmonify was closed while it worked) or were read after such a close, and its turns."""
    requests: int
    input: int
    cached: int
    cache_write: int
    output: int
    batches: int
    unread: int
    exited: bool
    running: bool = False
    closed: bool = False
    turns: int | None = None


_SIDECAR_COUNTS = ("requests", "input", "cached", "cache_write", "output", "batches", "unread")


def _sidecar(stream: Path) -> _Sidecar | None:
    """The counts file beside `stream`, read fresh (never cached: a round still running rewrites nothing, but a
    report must never keep a stale one); None when missing, empty or malformed."""
    raw = read_beneath(stream.parent, records.usage_name(stream), SIDECAR_MAX)
    try:
        d = json.loads(raw) if raw else None
    except (ValueError, RecursionError):
        return None
    if not isinstance(d, dict) or not isinstance(d.get("exited"), bool) \
            or not all(isinstance(d.get(k, False), bool) for k in ("running", "closed")) \
            or not all(isinstance(d.get(k), int) and not isinstance(d.get(k), bool) and d[k] >= 0
                       for k in _SIDECAR_COUNTS):
        return None
    turns = d.get("turns")
    return _Sidecar(**{k: d[k] for k in (*_SIDECAR_COUNTS, "exited")}, running=d.get("running", False),
                    closed=d.get("closed", False),
                    turns=turns if isinstance(turns, int) and not isinstance(turns, bool) and turns >= 0 else None)


def _codex_counts(s: _Stream) -> tuple[list[int], Counted, Source]:
    """A Codex stream's tokens with no log read: the sum of its completed turns."""
    return (s.usage if s.results else [0, 0, 0, 0]), _counted(s), "tool"


def _local(t: datetime) -> datetime:
    """A time in the zone offset the report's footer names (today's), so a run across a clock change reads as one
    zone."""
    return t.astimezone(datetime.now().astimezone().tzinfo)


def when(t: datetime) -> str:
    """A date and time as the report shows it: "Oct 29 02:16", local."""
    return f"{day(t)} {_local(t):%H:%M}"


def day(t: datetime) -> str:
    d = _local(t)
    return f"{d.month}月{d.day}日" if LANG.get() == "zh" else f"{MONTHS[d.month - 1]} {d.day}"


def _duration(seconds: float) -> str:
    return messages.rounded_duration(seconds, LANG.get())


def _wait(seconds: float) -> str:
    """A pause's length: "30 s" under a minute (`_duration` would say "under 1 min")."""
    return tr("{s} s").format(s=round(seconds)) if seconds < 60 else _duration(seconds)


def _net(name: str) -> bool:
    return name in ("WebSearch", "WebFetch") or name.startswith("mcp__")


@functools.lru_cache(maxsize=64)
def _read_stream(path: str, mtime_ns: int, size: int) -> _Stream:
    """One stream read (Claude Code's or Codex's). Claude Code's replies (sub-agents' too): each one's input and cache
    counts once (it streams one copy per content block, the counts repeated; the largest of each is kept), those after
    the last result (whose modelUsage already counts the ones before it) summed into `streamed`. Their output counts
    are the ones at each reply's start, far below the real ones: never read."""
    s, pending = _Stream(), {}
    replies: dict[str, list[int]] = {}  # reply id -> its input and cache counts
    counted: set[str] = set()  # the reply ids the last result counts
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return s
    with f:
        for k, line in enumerate(f):
            try:
                ev = json.loads(line)
            except (ValueError, RecursionError):  # a cut last line, a stray print, nesting too deep to parse
                continue
            if not isinstance(ev, dict):
                continue
            kind = ev.get("type")
            if isinstance(kind, str) and (kind.startswith(("thread.", "turn.", "item.")) or (kind == "error" and s.codex)):
                _codex_event(s, kind, ev)
                continue
            if kind == "system" and ev.get("subtype") == "init":
                if isinstance(ev.get("apiKeySource"), str):
                    s.api_key = bool(s.api_key) or ev["apiKeySource"] != "none"
                s.cwd = s.cwd or (ev["cwd"] if isinstance(ev.get("cwd"), str) and ev["cwd"] else None)
                _add(s.init_models, ev.get("model"))
                _add(s.cc_versions, ev.get("claude_code_version"))
            elif kind == "result":
                # modelUsage and total_cost_usd are cumulative over the round; num_turns counts only this part
                s.results += 1
                s.turns += _num(ev.get("num_turns"))
                usage = ev.get("modelUsage") if isinstance(ev.get("modelUsage"), dict) else {}
                s.usage = [sum(_num(u.get(k)) for u in usage.values() if isinstance(u, dict)) for k in TOKENS]
                for m in usage:
                    _add(s.models, m)
                cost = ev.get("total_cost_usd")
                s.cost = float(cost) if isinstance(cost, (int, float)) else s.cost
                s.text = ev["result"] if isinstance(ev.get("result"), str) and ev["result"].strip() else s.text
                counted = set(replies)
            msg = ev.get("message")
            if kind in ("assistant", "user") and isinstance(msg, dict):
                if kind == "assistant" and isinstance(msg.get("usage"), dict):
                    rid = msg["id"] if isinstance(msg.get("id"), str) and msg["id"] else f"#{k}"
                    usage = [_num(msg["usage"].get(t)) for t in REPLY_TOKENS]
                    replies[rid] = [max(a, b) for a, b in zip(replies.get(rid, usage), usage)]
                for b in msg.get("content") if isinstance(msg.get("content"), list) else ():
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_use" and isinstance(b.get("input"), dict):
                        name = str(b.get("name"))
                        pending[b.get("id")] = (name, _arg(name, b["input"]))
                    elif b.get("type") == "tool_result" and (use := pending.pop(b.get("tool_use_id"), None)):
                        # a denied use always gets an error result; a network request that failed still left the
                        # computer (a timeout, a 403), unless Claude Code refused it
                        if not b.get("is_error") or (_net(use[0]) and not DENIED.match(_text(b.get("content")))):
                            s.uses.append(use)
    s.uses += [u for u in pending.values() if _net(u[0])]  # no result (the round was killed): it may have gone out
    late = [r for r in replies if r not in counted]  # work the next result would count; none came: a partial count
    s.late, s.streamed = bool(late), [sum(replies[r][i] for r in late) for i in range(len(REPLY_TOKENS))]
    return s


def _codex_event(s: _Stream, kind: str, ev: dict) -> None:
    """One event of Codex's --json stream into `s`: each turn's tokens add up (Codex counts per turn, cached input
    inside its input), a failed turn keeps its error, the last agent message is the summary, and its tool uses count
    under the names the report reads (a file change as an Edit of each path, a web search, a hulistmi call)."""
    s.codex = True
    item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
    # the Reader's rule: an item counts once, at its start, or at its end when it never started
    first = kind == "item.started" or (kind == "item.completed" and str(item.get("id")) not in s.started)
    if kind == "item.started":
        s.started.add(str(item.get("id")))
    if kind in ("turn.started", "turn.completed", "turn.failed"):
        s.unended = kind == "turn.started"
    if kind == "turn.completed":
        u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
        cached = _num(u.get("cached_input_tokens"))
        add = [max(_num(u.get("input_tokens")) - cached, 0), _num(u.get("cache_write_input_tokens")), cached,
               _num(u.get("output_tokens"))]
        s.results += 1
        s.usage = [a + b for a, b in zip(s.usage, add)]
    elif kind == "turn.failed":
        err = ev.get("error") if isinstance(ev.get("error"), dict) else {}
        s.failed, s.failed_text = True, str(err.get("message") or ev.get("message") or s.failed_text)
    elif kind == "error":
        text = str(ev.get("message") or "")
        if not RETRY.match(text) and not (s.failed and s.failed_text):  # a retry the live Reader skips too
            s.failed_text = text
    elif kind == "item.completed" and item.get("type") == "agent_message" and str(item.get("text") or "").strip():
        s.text = str(item["text"])
    elif kind == "item.completed" and item.get("type") == "file_change":
        changes = item.get("changes") if isinstance(item.get("changes"), list) else []
        s.uses += [("Edit", str(c["path"])) for c in changes if isinstance(c, dict) and c.get("path")]
    elif first:
        if item.get("type") == "web_search":
            s.uses.append(("WebSearch", str(item.get("query") or "")))
        elif item.get("type") == "mcp_tool_call" and item.get("server") == codex.MCP:
            s.uses.append((f"mcp__hulistmi__{item.get('tool', '')}", ""))


@once
def _streams(m: Migration) -> list[tuple[int, _Stream]]:
    return [(n, s) for n, p in records.round_streams(m.sessions) if (s := _stat_stream(p)) is not None]


def _stat_stream(p: Path) -> _Stream | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return _read_stream(str(p), st.st_mtime_ns, st.st_size)


def _usage(m: Migration, passes: list[tuple[str, int, Path]], recs: list[dict], ended: bool = True) -> ListUsage:
    """The feature list's or the build fix's streams (each named by its pass and try) and their records, summed into
    one row's usage; `ended` False: a stream has no record, so the row's time isn't known (never a partial sum)."""
    use, turns, states, short, costs = [0, 0, 0, 0], 0, [], [], []
    # each session's output over its own record's time outside tool calls, as a round's; a session with no count, or
    # no such time, is in neither sum
    known, turns_result = False, False  # a pass whose turns are counted; one from its result
    by_stream = {r["stream"]: r for r in recs if isinstance(r.get("stream"), str)}
    own, runs = _backend(m), _stream_runs(m)
    timed_output, basis, any_timed, replied, known_output = 0, 0.0, False, False, False
    for name, tried, p in passes:
        if (s := _stat_stream(p)) is None:
            if name == "build" and p.name in by_stream:  # its record says it ran: counted as not counted
                states.append("none")
                short.append(ListPass(name, tried, "none", False, "",
                                      codex=_run_backend(own, runs.get(p.name)).tool == "Codex"))
            continue
        usage, counted, source, early, unread, closed, n_turns, from_result = _counts(s, p)
        turns_result = turns_result or from_result
        states.append(counted)
        turns, known = turns + (n_turns or 0), known or n_turns is not None
        # from its replies: its output is a reply's at its start, never counted; the other sessions' still are
        no_out = source == "replies"
        replied = replied or no_out or counted == "none"  # its output unknown: never in an untimed row's output/s
        if counted != "none":
            known_output = known_output or not no_out
            use = [a + b for a, b in zip(use, [*usage[:3], 0 if no_out else usage[3]])]
            rec = by_stream.get(p.name, {})
            a, b = _amount(rec.get("span_s")), _amount(rec.get("tools_s"))
            spent = max(a - b, 0) if a is not None and b is not None and not no_out else None
            if spent is not None:
                timed_output, basis, any_timed = timed_output + usage[3], basis + spent, True
        if counted != "full" or s.failed:
            short.append(ListPass(name, tried, counted, s.failed, s.failed_text, source, early, unread, closed,
                                  _on_codex(own, s, runs.get(p.name))))
        if s.api_key is True and s.cost is not None:
            costs.append(s.cost)
    counted: Counted | None = None if not states else "full" if all(c == "full" for c in states) else \
        "none" if all(c == "none" for c in states) else "partly"
    spans = [(_time(r.get("start")), _time(r.get("end")) if ended else None) for r in recs]
    starts = [a for a, _ in spans if a]
    timed = [(b - a).total_seconds() for a, b in spans if a and b]
    seconds = sum(timed) if timed else None
    # records made before harmonify named a session's stream: the counted output over the row's whole time
    whole = bool(recs) and not by_stream
    if whole:  # a session whose output isn't counted is in the row's time: no output/s
        timed_output, basis, any_timed = use[3], seconds or 0.0, seconds is not None and not replied
    return ListUsage(use, turns if known else None, counted, short, sum(costs) if costs else None, starts[0] if starts else None,
                     seconds, _speed_basis(timed_output if any_timed else None, counted or "none", basis), whole,
                     timed_output, any(r.get("unended") is True for r in recs), replied and not known_output,
                     turns_result)


@once
def _records(m: Migration) -> list[dict]:
    """The run records, with an end made up for each session harmonify was closed during (records.with_unended)."""
    return records.with_unended(m, _read(m))


@once
def list_usage(m: Migration) -> ListUsage:
    """The feature list passes, from sessions/inventory-<pass>-<try>[-<k>].jsonl and the `inventory` records."""
    passes = [(name[1], int(name[2]), p) for p in sorted(m.sessions.glob("inventory-*.jsonl"))
              if (name := LIST_STREAM.fullmatch(p.name))]
    return _usage(m, passes, [r for r in _records(m) if r.get("type") == "inventory"])


@once
def build_usage(m: Migration) -> ListUsage:
    """The build-fix rounds, from sessions/build-<n>.jsonl and the `build-fix-round` records of the same n. An empty
    stream with no record is not a round: a hard kill before the round started left it."""
    recs = [r for r in _records(m) if r.get("type") == "build-fix-round" and isinstance(r.get("n"), int)]
    ns = {r["n"] for r in recs}
    passes = []
    for n, p in records.build_streams(m.sessions):
        try:
            if n not in ns and p.stat().st_size == 0:
                continue
        except OSError:
            continue
        if p.name in _in_sitting(m):  # a sitting's start built the original again: that sitting's, not the migration's
            continue
        passes.append(("build", n, p))
    have = {n for _, n, _ in passes}
    # a round whose record says it ran but whose log is gone: its tokens aren't known, never "no build fix"
    lost = [("build", r["n"], m.sessions / str(r.get("stream") or f"build-{r['n']}.jsonl")) for r in recs
            if r["n"] not in have and str(r.get("stream") or "") not in _in_sitting(m)]
    passes += list({n: (k, n, p) for k, n, p in lost}.values())
    have = {n for _, n, _ in passes}
    # a round with no record: its time isn't known, so the row's isn't either
    return _usage(m, passes, [r for r in recs if r["n"] in have], ended=not have - ns)


@once
def resort_usage(m: Migration) -> ListUsage:
    """A fix's re-sort sessions (migration.resort), from sessions/resort-<k>.jsonl and the `resort` records."""
    passes = sorted((int(name[1]), p) for p in m.sessions.glob("resort-*.jsonl") if (name := RESORT_STREAM.fullmatch(p.name)))
    return _usage(m, [("resort", k, p) for k, p in passes], [r for r in _records(m) if r.get("type") == "resort"])


@once
def before_rounds(m: Migration) -> str:
    """The state of a migration with no round yet whose AI already worked in a build-fix round: "building" while the
    original's build is still to end (no ending recorded and no original app saved, the customer's own APK on a
    continue too), "built" once it did, "" otherwise. Its report is the short one: no migrated app, no phone check."""
    from harmonify.android.build import ORIGINAL_APK, ORIGINAL_APP

    if records.last_round(m) or build_usage(m).counted is None:
        return ""
    built = _record(m).get("android_build")
    ended = isinstance(built, dict) and built.get("outcome") in ("built", "source-only")
    return "built" if ended or (m.records / ORIGINAL_APK).is_file() or (m.records / ORIGINAL_APP).is_dir() \
        else "building"


def early_ai(m: Migration) -> tuple[list[str], dict[str, list[str]]]:
    """The models, and each AI tool's versions, of the runs that held a session, from their run-start records: before
    round 1 no round names them, and a build-fix or feature-list stream's own figures aren't kept."""
    own = _backend(m)
    models: list[str] = []
    versions: dict[str, list[str]] = {}
    for run in _stream_runs(m).values():
        _add(models, run.get("model"))
        seen = versions.setdefault(_run_backend(own, run).tool, [])
        if run.get("tool_version") != "?":  # the tool didn't say
            _add(seen, run.get("tool_version"))
    return models, versions


@once
def _follow_rounds(m: Migration) -> dict[int, dict]:
    """The rounds that were steps of the interactive fix mode, each with its step's start record."""
    return {r["round"]: r for r in records.read(m, issues.FILE)
            if r.get("type") == "step-start" and isinstance(r.get("round"), int)}


@once
def _migration_records(m: Migration) -> list[dict]:
    """The run records without the time of the interactive fix mode's sittings (records.without_follow_up)."""
    return records.without_follow_up(_records(m))


@once
def _sitting_streams(m: Migration) -> list[tuple[dict, set[str]]]:
    """Each sitting of the interactive fix mode (its `fix` record) with the streams of the sessions started in it:
    the code check it runs when the customer leaves, and that check's translation, are that sitting's."""
    out: list[tuple[dict, set[str]]] = []
    sitting = False
    for r in _read(m):
        if r.get("type") == "fix":
            sitting = r.get("interactive") is True
            if sitting:
                out.append((r, set()))
        elif sitting and r.get("type") == "session-start" and isinstance(r.get("stream"), str):
            out[-1][1].add(r["stream"])
        if r.get("type") == "run-end" and r.get("reason") in finish.ENDINGS:
            sitting = False
    return out


def _in_sitting(m: Migration) -> set[str]:
    return {s for _, streams in _sitting_streams(m) for s in streams}


def rounds(m: Migration) -> list[Round]:
    """The migration's own rounds: the interactive fix mode's steps are the Follow-up section's (`follow_up`)."""
    return [r for r in _every_round(m) if r.n not in _follow_rounds(m)]


@once
def _every_round(m: Migration) -> list[Round]:
    times, recs, runs, own = {}, {}, _stream_runs(m), _backend(m)
    for r in _records(m):
        # a stop signal during a normal end writes two: the last counts
        if r.get("type") == "round" and isinstance(r.get("n"), int):
            times[r.get("n")] = (_time(r.get("start")), _time(r.get("end")))
            recs[r.get("n")] = r
    out = []
    for n, p in records.round_streams(m.sessions):
        if (s := _stat_stream(p)) is None:
            continue
        usage, counted, source, early, unread, closed, turns, turns_result = _counts(s, p)
        start, end = times.get(n, (None, None))
        rec = recs.get(n, {})
        timing = {"span_s": _amount(rec.get("span_s")), "tools_s": _amount(rec.get("tools_s")),
                  "connect_ms": _amount(rec.get("connect_ms")),
                  "connect_host": rec["connect_host"] if isinstance(rec.get("connect_host"), str) else ""}
        seconds = (end - start).total_seconds() if start and end else None
        unended = rec.get("unended") is True  # harmonify was closed during it: timed to its stream's last change
        # the requests the tool's own log recorded (its sidecar), else Claude Code's last result (cumulative) or the sum
        # of Codex's completed turns; Claude Code's replies count no output
        output = usage[3] if counted != "none" and source != "replies" else None
        tokens = {"input": usage[0], "cache_write": usage[1], "cache_read": usage[2], "output": output}
        run = runs.get(p.name)  # its run's model and tool version: Codex's stream names neither
        codex = _on_codex(own, s, run)
        run = run or {}
        span, tools = timing["span_s"], timing["tools_s"]
        # a round recorded before harmonify timed tool calls: over its whole time (never an unended one: untimed)
        old = bool(rec) and tools is None and not unended
        basis = max(span - tools, 0) if span is not None and tools is not None else seconds if old else None
        models = [x for x in [run.get("model")] if isinstance(x, str) and x] if codex else s.models or s.init_models
        versions = [x for x in [run.get("tool_version")] if isinstance(x, str) and x] if codex else s.cc_versions
        out.append(Round(
            n=n, start=start, seconds=seconds, turns=turns, **tokens, counted=counted,
            cost=s.cost if s.api_key is True else None, api_key=s.api_key, models=models,
            cc_versions=versions, speed_basis=_speed_basis(output, counted, basis), codex=codex, old=old,
            failed=s.failed, failed_text=s.failed_text, source=source, ended_early=early, unread=unread, closed=closed,
            unended=unended, turns_result=turns_result, **timing))  # type: ignore[arg-type]
    return out


def pauses(m: Migration) -> list[Pause]:
    """The run's waits in record order: each after the round recorded last before it, its length to its resume, or
    to its run's end (records.pause_spans); a time in its cause in the report's language, "today" being the pause's
    own day."""
    recs, out, after = _migration_records(m), [], None
    spans = {id(r): (a, b) for r, a, b in records.pause_spans(recs)}
    for r in recs:
        if r.get("type") == "round" and isinstance(r.get("n"), int):
            after = r["n"]
        elif r.get("type") == "pause":
            t0 = _time(r.get("t"))
            # its own resume (same id): pauses nest, and a killed run leaves its pause without one
            resumed = any(x.get("type") == "resume" and x.get("id") == r.get("id") for x in recs)
            a, b = spans.get(id(r), (None, None))
            out.append(Pause(t0, b - a if t0 and a is not None and b is not None else None,
                             pause.cause_text(str(r.get("cause")), _short_ids(r.get("params")), LANG.get(),
                                              _local(t0).date() if t0 else None), after, ended=resumed))
    return out


def run_time(m: Migration) -> records.RunTime:
    return records.run_time(_migration_records(m))


@dataclass(frozen=True)
class Followed:
    """One issue in a sitting of the interactive fix mode, as the report's Follow-up section shows it."""
    name: str
    by: str  # who raised it
    agreed: str  # the way the customer said yes to, or their own words; "" when nothing was agreed yet
    chip: tuple[str, str]  # the result's CSS class and words
    note: str  # what the AI said it did and saw, and what the features were before
    seconds: float
    tokens: int


@dataclass(frozen=True)
class Sitting:
    day: str
    issues: tuple[Followed, ...]
    seconds: float
    tokens: int
    check_seconds: float = 0  # the code check run when the customer left, and its translation
    check_tokens: int = 0


RESULT_CHIPS = {"works": ("ok", "Seen on the phone"), "your_way": ("better", "Done your way"),
                "platform": ("part", "Differs because of HarmonyOS"), "blocked": ("na", "Could not be checked"),
                "differs": ("bad", "Still differs"), "plan": ("code", "A plan waits for you"),
                "left": ("na", "Left as it is"), "undone": ("na", "Taken back"), "open": ("na", "Still open"),
                "builds": ("ok", "The app builds again"), "no_build": ("bad", "The app still does not build"),
                "installs": ("ok", "The app installs again"),
                "answered": ("code", "Answered")}


def follow_up(m: Migration) -> tuple[Sitting, ...]:
    """The interactive fix mode's sittings, oldest first: for each issue worked on in one, who raised it,
    what was agreed, its result from harmonify's own records of the features, and its AI time and tokens. A sitting
    is the steps between one interactive `fix` record and the next."""
    try:
        data = features.load(m.data)
    except (SystemExit, OSError):
        return ()
    recs = records.read(m, issues.FILE)
    found = {i.id: i for i in issues.issues(data, recs)}
    by_round = {r.n: r for r in _every_round(m)}
    starts = [r for r in _read(m) if r.get("type") == "fix" and r.get("interactive") is True]
    agreed_rows = {r["id"] for r in data["rows"] if r.get("agreed")}
    out = []
    for k, start in enumerate(starts):
        lo = start.get("round") if isinstance(start.get("round"), int) else 0
        hi = starts[k + 1].get("round") if k + 1 < len(starts) and isinstance(starts[k + 1].get("round"), int) else 1 << 60
        rows = []
        for issue in found.values():
            steps = [r for r in issue.thread if r.get("type") in ("step-start", "step-end", "closed", "undone")
                     and (lo < r["round"] <= hi if isinstance(r.get("round"), int) else
                          records.seconds(start.get("t")) <= records.seconds(r.get("t"))
                          and (k + 1 == len(starts) or records.seconds(r.get("t")) < records.seconds(starts[k + 1].get("t"))))]
            if not steps:
                continue
            ends = [r for r in steps if r.get("type") == "step-end" and r.get("ok") is True]
            # a fix, a check, or what the customer asked for when it changed the code
            work = [r for r in ends if r.get("step") in ("fix", "check") or r.get("after")]
            changed = {r.get("round") for r in work if r.get("step") == "do"}
            said = [r for r in steps if r.get("type") == "step-start"
                    and (r.get("step") == "fix" or r.get("step") == "do" and r.get("round") in changed)]
            plan = next((r.get("answer") for r in reversed(issue.thread)
                         if r.get("type") == "step-end" and r.get("ok") is True
                         and (r.get("step") == "plan" or issues.ways(r))), None) or {}
            agreed = ""
            if said and isinstance(said[-1].get("agreed"), str):  # as it read when the customer said yes
                agreed = said[-1]["agreed"]
            elif said:  # a record made before the step kept it
                way, ways = said[-1].get("way"), plan.get("ways") or []
                agreed = str(ways[way - 1]) if isinstance(way, int) and 0 < way <= len(ways) else str(said[-1].get("words") or "")
            last = steps[-1].get("type")
            states = set((work[-1].get("states") or {}).values()) if work else set()
            ids = set(work[-1].get("states") or {}) if work else set()
            key = "undone" if last == "undone" else "left" if last == "closed" else \
                ("builds" if work[-1].get("builds") is True else "no_build") if work and issue.build else \
                ("installs" if issues.went_in(issue) else "open") if work and issue.install and not issue.rows else \
                "your_way" if work and states <= {"works", "platform"} and ids & agreed_rows else \
                "works" if states == {"works"} else "platform" if states and states <= {"works", "platform"} else \
                "blocked" if "blocked" in states else "differs" if work else \
                "plan" if any(issues.ways(r) for r in ends) else \
                "answered" if ends else "open"
            first = next((r for r in steps if r.get("type") == "step-start"), {})
            before = first.get("before") if isinstance(first.get("before"), dict) else {}
            was = sorted({str(before[i][0]) for i in issue.rows if isinstance(before.get(i), list) and before[i]})
            done = (work[-1].get("answer") or {}) if work else {}
            summary = "" if key == "undone" else str(done.get("summary") or done.get("answer") or "") if work else \
                str(plan.get("found") or plan.get("answer") or "") if key == "plan" else \
                str((ends[-1].get("answer") or {}).get("answer") or (ends[-1].get("answer") or {}).get("found") or "") \
                if key == "answered" else ""
            used = [by_round[r["round"]] for r in steps if r.get("type") == "step-start" and r.get("round") in by_round]
            rows.append(Followed(
                name=issue.name + (tr(" ({n} features)").format(n=len(issue.rows)) if len(issue.rows) > 1 else ""),
                by=tr("You") if not issue.install and (issue.typed or any(r.get("type") == "message" for r in issue.thread[:1])) else tr("The migration"),
                agreed=agreed, chip=RESULT_CHIPS[key],
                note=" ".join(x for x in (summary, tr("Before: {states}.").format(states=tr(", ").join(was)) if was else "") if x),
                seconds=sum(r.seconds or 0 for r in used),
                tokens=sum((r.input or 0) + (r.cache_write or 0) + (r.cache_read or 0) + (r.output or 0) for r in used)))
        if rows:
            at = _time(start.get("t"))
            mine = next((streams for rec, streams in _sitting_streams(m) if rec is start or rec == start), set())
            check = _usage(m, [("inspect", 0, m.sessions / s) for s in sorted(mine) if INSPECT_STREAM.fullmatch(s)
                               or TRANSLATE_STREAM.fullmatch(s) or records.BUILD_STREAM.fullmatch(s)],
                           [r for r in _records(m) if r.get("type") in ("inspect", "translate", "build-fix-round")
                            and r.get("stream") in mine])
            out.append(Sitting(day(_local(at)) + f", {_local(at).year}" if at else "", tuple(rows),
                               sum(r.seconds for r in rows), sum(r.tokens for r in rows),
                               check.seconds or 0, sum(check.tokens)))
    return tuple(out)


def _short_ids(params: object) -> object:
    """A pause's params with a phone's serial and device ID cut to their last digits, as everywhere in the report."""
    if not isinstance(params, dict):
        return params
    p = dict(params)
    for key, text in (("serial", "serial ending {end}"), ("udid", "device ID ending {end}")):
        if isinstance(p.get(key), str) and p[key]:
            p[key] = tr(text).format(end=_serial_end(p[key]))
    return p


def pauses_row(m: Migration) -> Row | None:
    lines = [tr(PAUSED if p.ended else PAUSED_OPEN if p.seconds else PAUSED_CUT).format(time=when(p.start), wait=_wait(p.seconds or 0), cause=p.cause)
             for p in pauses(m) if p.start]
    return Row(tr("Pauses"), lines) if lines else None


def dates(m: Migration) -> str:
    """The migration's dates for the hero, from its first run-start to its last run's end (as `run_time`): "Oct 29,
    2026", "Oct 28 to 29, 2026", "Oct 31 to Nov 1, 2026", "Dec 31, 2026 to Jan 1, 2027"; "" with no readable start."""
    recs = _migration_records(m)
    starts = [i for i, r in enumerate(recs) if r.get("type") == "run-start"]
    if not starts or not (a := _time(recs[starts[0]].get("t"))):
        return ""
    run = recs[starts[-1]:]
    a, b = _local(a), _local(_time(next((r for r in run if r.get("type") == "run-end"), run[-1]).get("t")) or a)
    if LANG.get() == "zh":
        first = f"{a.year}年{a.month}月{a.day}日"
        return first if a.date() == b.date() else f"{first}至{b.day}日" if (a.year, a.month) == (b.year, b.month) \
            else f"{first}至{b.month}月{b.day}日" if a.year == b.year else f"{first}至{b.year}年{b.month}月{b.day}日"
    first = f"{MONTHS[a.month - 1]} {a.day}"
    if a.date() == b.date():
        return f"{first}, {a.year}"
    if (a.year, a.month) == (b.year, b.month):
        return f"{first} to {b.day}, {a.year}"
    if a.year == b.year:
        return f"{first} to {day(b)}, {a.year}"
    return f"{first}, {a.year} to {day(b)}, {b.year}"


def _norm(p: Path | str) -> set[str]:
    """`p` as written and resolved: the agent's paths are compared lexically, never resolved themselves."""
    return {os.path.normpath(p), os.path.normpath(Path(p).resolve())}


def _under(path: str, roots: set[str]) -> bool:
    path = host.fold(path)  # Windows and macOS: the agent may name a folder in another case
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in map(host.fold, roots))


def _real(p: str) -> str:
    """Where `p` leads now: only links are read (lstat, readlink), the file is never opened."""
    if len(p) > 4096:  # PATH_MAX: no real file has a longer path, and realpath slows down on huge ones
        return p
    try:
        return os.path.realpath(p)
    except (OSError, ValueError):  # a NUL in the name the agent wrote
        return p


def tool_use(m: Migration) -> ToolUse:
    try:
        tools = _norm(config.harmonyos_tools_dir())
    except config.ConfigError:  # no tools folder: nothing counts as harmonify's HarmonyOS tools
        tools = set()
    searches = hulistmi = 0
    hosts: Counter[str] = Counter()
    by: Counter[str] = Counter()
    outside_by: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    own, runs = _backend(m), _stream_runs(m)
    # the build-fix rounds read too: their copy is the build copy, not the work folder
    sessions = [(f"{n}.jsonl", s, m.work, False) for n, s in _streams(m)] + [
        (p.name, s, m.build_root, True) for _, p in records.build_streams(m.sessions)
        if p.name not in _in_sitting(m) and (s := _stat_stream(p)) is not None]
    mine = os.sep + m.folder.name + BUILD_COPY  # this migration's build root, wherever its folder is
    for stream, s, home, fixing in sessions:
        # the session's own folder too: a work folder moved after the run still has its old paths in the streams
        cwd = s.cwd or str(home)  # a relative Grep path starts there
        inside = _norm(home) | {os.path.normpath(cwd)}
        if fixing and not s.cwd:  # Codex's stream names no folder: this migration's build copy, moved since, is
            # known by its place (another migration's stays outside)
            inside |= {p[:at + len(mine)] for _, arg in s.uses
                       if (at := (p := os.path.normpath(arg)).find(mine + os.sep)) >= 0}
        real_inside, resolved = inside | {_real(r) for r in inside}, set()
        # Claude Code's own saved tool output: sent once already, so not listed
        saved = {os.path.join(Path.home(), ".claude/projects", re.sub(r"[^A-Za-z0-9]", "-", w)) for w in inside}
        b = _run_backend(own, runs.get(stream))
        read = outside_by[(b.name, b.provider)]
        for name, arg in s.uses:
            if name == "WebSearch":
                searches += 1
                by[b.provider] += 1
            elif name == "WebFetch":
                hosts[urlsplit(arg).hostname or arg] += 1
            elif name.startswith("mcp__hulistmi__"):
                hulistmi += 1
            elif name in PATH_KEYS and arg:
                p = os.path.normpath(os.path.join(cwd, os.path.expanduser(arg)))  # lexical: never resolved
                if _under(p, tools):  # the HarmonyOS tools harmonify installed: the Sent row names them
                    continue
                if not _under(p, inside):
                    if not any(_under(p, {r}) and p[len(r):].lstrip(os.sep).split(os.sep)[1:2] == ["tool-results"]
                               for r in saved):
                        read.add(p)
                elif p not in resolved:  # a link in the work folder that leads out; each path resolved once
                    resolved.add(p)
                    if not _under(real := _real(p), real_inside):
                        read.add(tr("{path} (a link to {real})").format(path=p, real=real))
    return ToolUse(searches, dict(hosts.most_common()), hulistmi, sorted(set().union(*outside_by.values())), dict(by),
                   {k: sorted(v) for k, v in outside_by.items() if v})


WHY = {
    "done": "The AI marked the migration done in round {n}.",
    "done-listed": "The AI gave a result for every feature on its list{blocked}, so harmonify ended the run after "
                   "round {n}.",
    "cap": "This run reached its limit of {max_rounds} rounds.",
    "usage-limit": "The {tool} usage limit was reached.",
    "round-failed": "Round {n} ended with an error: {text}",
    "no-change": "Round {n} changed nothing, so harmonify stopped.",
    "stopped": "It was stopped.",
    "interrupted": "It was interrupted: the window was closed or harmonify was ended from outside.",
    "error": "harmonify stopped on an error: {text}",
    "no-progress": "The AI stopped making progress: two rounds in a row changed nothing, or three in a row closed no new "
                   "feature, so the run ended.",
    "final-build-failed": "The final build failed after the AI stopped making progress, so nothing was installed.",
    "crash-loop": "The AI tool failed several rounds in a row: {text}",
    "crash-loop-early": "The AI tool failed several times in a row: {text}",
    "logged-out": "{tool} was logged out.",
    "plan-limit": "{provider} refused: {text}",
    "key-refused": "{provider} refused the API key: {text}",
    "credit": "{provider} refused: {text}. Check your credit or spending limit.",
    "model-unavailable": "{tool} couldn't use the model {model}: {text}",
    "disk-full": "The disk was almost full, so the run stopped.",
    "codex-check": "harmonify stopped the migration before its next round: {text}",
    "codex-config": "Codex didn't accept harmonify's settings ({text}).",
}
KILLED = "harmonify didn't record how the last run ended: it was stopped from outside."


def customer_paths(text: str, project: str) -> str:
    """The AI's paths as the customer's folders: `./migrated`, `migrated/...` and `` `migrated` `` become the project
    folder's name, a leading `source/` before a path goes (the AI's copy of the source has the project's own layout). The word
    "migrated" in prose stays."""
    text = re.sub(r"(?<![\w./-])\./migrated(?![\w-])|(?<![\w./-])migrated(?=/)|(?<=`)migrated(?=`)", project, text)
    return re.sub(r"(?<![\w./-])source/(?=[\w-]*\.\w|[\w.-]+/)", "", text)  # only before a path: "open source/free" stays


def _feature_rows(m: Migration) -> list[dict]:
    try:
        return features.load(m.data)["rows"]
    except OSError:
        return []


def ending(m: Migration) -> Ending:
    recs = _read(m)
    starts = [i for i, r in enumerate(recs) if r.get("type") == "run-start"]
    last = recs[starts[-1]] if starts else {}
    end = next((r for r in reversed(recs[starts[-1] if starts else 0:]) if r.get("type") == "run-end"), None)
    if end is None:
        why = tr(KILLED) if starts else ""
    else:
        b = _backend(m)
        reason, rows = str(end.get("reason")), _feature_rows(m)
        if reason == "done" and rows:  # a run with a feature list: harmonify wrote DONE, not the AI
            reason = "done-listed"
        blocked = sum(r["state"] == "blocked" for r in rows)
        if reason == "crash-loop" and before_rounds(m):  # no round yet, so none failed
            reason = "crash-loop-early"
        why = tr(WHY.get(reason, "")).format(n=end.get("n"), text=end.get("text") or "",
                                         max_rounds=last.get("max_rounds", "?"), tool=b.tool,
                                         provider=b.provider, model=last.get("model") or "?",
                                         blocked=tr(" ({b} of them couldn't be checked)").format(b=blocked)
                                         if blocked else "")
    summary = next((s.text for _, s in reversed(_streams(m)) if s.text), None)
    build = next((r for r in reversed(recs) if r.get("type") == "final-build"), None)
    final = "" if build is None else tr("passed") if build.get("ok") is True else \
        tr("failed ({n} errors)").format(n=build.get('errors', '?'))
    # done only after harmonify's own finish: a DONE in JOURNAL.md alone isn't finished
    return Ending(end is not None and end.get("reason") == "done", why, summary, final)


# each count-taking text has its form for 1 beside it
FEATURES = "The AI's results for the {n} features on its list: {parts}."
FEATURES_ONE = "The AI's result for the one feature on its list: {parts}."
STATES = (("works", "work", "works"), ("platform", "differ because of HarmonyOS", "differs because of HarmonyOS"),
          ("blocked", "couldn't be checked", "couldn't be checked"), ("dropped", "left out", "left out"),
          ("differs", "don't work like the original yet", "doesn't work like the original yet"),
          ("open", "not tried yet", "not tried yet"))  # (state, several, one)
BLOCKED = ("Couldn't be checked (blocked): the AI couldn't try these, for example because they need a login, a service "
           "key or another phone. Its notes say why for each one.")
BLOCKED_TOOL = "{t} of them because harmonify's phone commands couldn't do it."
BLOCKED_TOOL_ONE = "1 of them because harmonify's phone commands couldn't do it."
DROPPED = "Left out (dropped): the AI took these off the list, for example because one repeats another feature."
DROPPED_ALL = " All {d} were features the AI had added itself."
DROPPED_ALL_ONE = " It was a feature the AI had added itself."
DROPPED_SOME = " {a} of them were features the AI had added itself."
DROPPED_SOME_ONE = " 1 of them was a feature the AI had added itself."
OWN = ("These results are the AI's own. Before it accepted \"works\", harmonify checked only that the AI had looked at "
       "the HarmonyOS screen (and at the original app, when it was installed) since its last install.")
ORIGINS = (("list", "{} features found in the source app"), ("missing", "{} more found by a second look for missing ones"),
           ("ai", "{} added by the AI during the run"))
ORIGIN_LIST_ONE = "1 feature found in the source app"
QUIET = ("For {k} of {n} features, the AI gave its last result without using a phone since its previous result for "
         "that feature (left-out features aren't counted).")
QUIET_ONE = ("For {k} of 1 feature, the AI gave its last result without using a phone since its previous result for "
             "that feature (left-out features aren't counted).")
OLDER = ("{k} of {w} features the AI marked as working were checked before its last code changes and weren't checked "
         "again on the final version.")
OLDER_ONE = ("1 of {w} features the AI marked as working was checked before its last code changes and wasn't checked "
             "again on the final version.")  # k = 1
OLDER_ONLY = ("The one feature the AI marked as working was checked before its last code changes and wasn't checked "
              "again on the final version.")  # k = w = 1
OLDER_NONE = "The AI checked all {w} features it marked as working on the final version's code."
OLDER_NONE_ONE = "The AI checked the one feature it marked as working on the final version's code."
PASS_FAILED = {"maker": "The feature list failed: {why}",
               "missing": "The second look for missing features failed: {why}"}
INSTALLED = "The HarmonyOS phone{serial}{time}."  # serial ", serial ending 0530", time ", Oct 29 02:16"
AI_INSTALLED = "By the AI on the HarmonyOS phone{serial}, {time}. harmonify's final version wasn't installed."


def _quiet(m: Migration) -> dict[str, int]:
    """Per row id: the phone commands in records/hmfy.jsonl between its last ok verdict and the one before it (the
    log's start for its first). A batch verdict counts for each of its ids, never just the first."""
    total, seen, last = 0, {}, {}
    for e in records.read(m, "hmfy.jsonl"):
        if e.get("phone"):
            total += 1
        elif e.get("cmd") == "verdict" and e.get("ok"):
            args = e["args"] if isinstance(e.get("args"), list) else []
            for i in features.split_ids([str(x) for x in args])[0]:
                last[i], seen[i] = total - seen.get(i, 0), total
    return last


def features_row(m: Migration) -> Row | None:
    """"Features": the AI's results by state, what blocked and dropped mean, how the score is made and what is outside
    it, the code check, where the rows came from, how they were checked, a list pass that failed. None for a run with
    no feature list."""
    try:
        d = features.load(m.data)
    except OSError:
        return None
    rows, lst = d["rows"], d["list"]
    if not rows and all(lst[p].get("state", "waiting") == "waiting" for p in features.PASSES):
        return None
    by, origin = Counter(r["state"] for r in rows), Counter(r.get("origin") for r in rows)
    lines = []
    if rows:
        parts = tr(", ").join(_works_part(rows, by[k]) if k == "works" else _form(("{} " + several, "1 " + one), by[k])
                              for k, several, one in STATES if by[k])
        lines.append(tr(FEATURES_ONE).format(parts=parts) if len(rows) == 1 else
                     tr(FEATURES).format(n=len(rows), parts=parts))
    if by["blocked"]:
        lines.append(tr(BLOCKED))
        if tool := features.blocked_reasons(rows, [])["tool"]:
            lines.append(tr(BLOCKED_TOOL_ONE) if tool == 1 else tr(BLOCKED_TOOL).format(t=tool))
    if dropped := by["dropped"]:
        a = sum(r["state"] == "dropped" and r.get("origin") == "ai" for r in rows)
        if a == dropped:
            lines.append(tr(DROPPED) + tr(DROPPED_ALL_ONE if a == 1 else DROPPED_ALL).format(d=a))
        else:
            lines.append(tr(DROPPED) + (tr(DROPPED_SOME_ONE) if a == 1 else tr(DROPPED_SOME).format(a=a) if a else ""))
    if rows:
        lines.append(tr(OWN))
    lines += _score_lines(m)
    if rows:
        lines.append(tr("Where the list came from: {parts}.").format(parts=tr(", ").join(
            tr(ORIGIN_LIST_ONE) if k == "list" and origin[k] == 1 else tr(t).format(origin[k])
            for k, t in ORIGINS if origin[k])))
    last = _quiet(m)
    judged = [r["id"] for r in rows if r["state"] in features.RESULTS - {"dropped"} and r["id"] in last]
    if judged:
        k = sum(last[i] == 0 for i in judged)
        if k:  # "For 0 of 104 features" reads as a failure
            lines.append(tr(QUIET_ONE).format(k=k) if len(judged) == 1 else tr(QUIET).format(k=k, n=len(judged)))
    build = next((r for r in reversed(_read(m)) if r.get("type") == "final-build"), None)
    works = [(r["verdicts"][-1] if r["verdicts"] else {}) for r in rows if r["state"] == "works"]
    # only when the final build and every works verdict name the code they saw ("" or none: never hashed, or older);
    # a verdict's code is the one its install was built from, else the one in ./migrated at the install
    def code(v: dict) -> str:
        return v.get("built") or v.get("snapshot") or ""

    if build is not None and build.get("snapshot") and works and all(code(v) for v in works):
        final = (build["snapshot"], build.get("unformatted"))  # formatting it changed no code
        k = sum(code(v) not in final for v in works)
        w = len(works)
        lines.append(tr(OLDER_ONLY if k == w == 1 else OLDER_ONE if k == 1 else OLDER if k
                        else OLDER_NONE_ONE if w == 1 else OLDER_NONE).format(k=k, w=w))
    lines += [tr(PASS_FAILED[p]).format(why=own(str(lst[p].get("why", "")))) for p in features.PASSES
              if lst[p].get("state") == "failed"]
    return Row(tr("Features"), lines)


# The comparable score: the hero, the Features section and the Features row's score lines.
NO_SCORE_NEW = "None of the {n} main features could be fully checked on the phone, and no other feature was checked."
NO_SCORE_NEW_ONE = "The one main feature couldn't be fully checked on the phone, and no other feature was checked."
NO_SCORE_NOTHING = "Nothing on the feature list made from the source app was checked on the phone."
NO_SCORE_MAKER_FAILED = ("The feature list failed, so no list made from the source app was checked. Features the AI "
                         "added during the run are listed under Features.")
NO_SCORE_UNFINISHED = "The feature list wasn't finished before the run ended."
# the hero's row: every number a share of all the features, each (label, (the count under it: several, 1))
MIGRATED = ("migrated", ("{a} of {n} features", "{a} of 1 feature"))
MATCH = ("match the original", ("{m} of {n} features", "{m} of 1 feature"),
         ("{m} of {n} features: {p} on the phone, {c} in the source code only",
          "{m} of 1 feature: {p} on the phone, {c} in the source code only"))
SEEN_WORKING = ("seen working on the phone", ("{w} of {n} features", "{w} of 1 feature"))
NOT_MIGRATED = ("not migrated", ("{x} of {n} features", "{x} of 1 feature"),
                ("{x} of {n} features, each named below", "{x} of 1 feature, named below"))
# the table under the row: (label, text) rows
ROW_NOT_CHECKED = ("Not checked", ("{u}%, {c} features.", "{u}%, 1 feature."))
NOT_CHECKED_CANT_TELL = ("harmonify can't tell whether they were migrated.", "harmonify can't tell whether it was migrated.")
NOT_CHECKED_PART = "{k} because {why}"
NOT_CHECKED_WHY = {"untried": "the run ended before the phone check",
                   "time": "the source code check ran out of time",
                   "short": "the source code check stopped early",
                   "cant": "the source code check couldn't tell",
                   "discarded": "the source code check's results were discarded",
                   "ended": "the source code check ended without results",
                   "not_run": "the source code check didn't run"}
ROW_PHONE = ("On the phone", ("{r} of {n} features could be reached: {parts}.", "{r} of 1 feature could be reached: {parts}."),
             ("None of the {n} features could be reached.", "The 1 feature couldn't be reached."))
PHONE_PARTS = (("{} work", "1 works"), ("{} differ", "1 differs"))
ROW_CODE = ("In the source code only", ("{k} features read: {parts}.", "1 feature read: {parts}."))
CODE_PARTS = (("{} match", "1 matches"), ("{} differ", "1 differs"), ("{} are missing", "1 is missing"))
ROW_LIMITS = ("HarmonyOS limits", ("{k} features the AI marked as something HarmonyOS can't provide the same way: {parts}.",
                                   "1 feature the AI marked as something HarmonyOS can't provide the same way: {parts}."))
LIMIT_PARTS = {"matches": CODE_PARTS[0], "differs": CODE_PARTS[1], "missing": CODE_PARTS[2],
               "failed": ("{} still count as differing on the phone", "1 still counts as differing on the phone"),
               "nothing to migrate": ("{} have nothing to migrate", "1 has nothing to migrate")}
ROW_MAIN = "Main features"
ROW_NOTHING = ("Nothing to migrate", ("{c} features had nothing to migrate and are left out, each named below.",
                                      "1 feature had nothing to migrate and is left out, named below."))
MAIN_PHONE = ("{w} of {n} seen working on the phone.", "{w} of 1 seen working on the phone.")
MAIN_NO_PHONE = ("0 of {n} could be run on the phone.", "0 of 1 could be run on the phone.")
MAIN_CODE = "In the source code, {parts}."
MAIN_CODE_OF = {"code_matches": "matches", "phone_and_code": "matches", "code_differs": "differs", "missing": "missing"}
OLD_LIST = "This list was made before harmonify had main features."
NO_MAIN = "The feature list named no main features."
FEATURES_LEGEND = ("Main features first: what the app's description promises, or what it's useless without. Open a row "
                   "to compare each feature on {platform} and HarmonyOS. Features the phone couldn't reach were checked in "
                   "the source code where possible. That is a reading of the code only, not a run on the phone, so it "
                   "counts in \"migrated\", \"match the original\" and \"not migrated\", never in \"seen working on the phone\".")
FEATURES_LEGEND_FLAT = "Open a group to compare each feature on {platform} and HarmonyOS."
MAIN_INTRO_NO_DESCRIPTION = "The app has no store text or README, so its main features were chosen from the code."
SOURCE_QUOTE = "From the app's description: \"{quote}\""
SOURCE_USELESS = "The app is useless without it."
COUNTS = {"no_row": "no feature on the list checks it", "differs": ("{f} of {k} differ", "1 of {k} differs"),
          "code_differs": ("{d} differ (code only)", "1 differs (code only)"),
          "missing": ("{x} not migrated (code only)", "1 not migrated (code only)"), "works": "{k} on the phone",
          "phone_and_code": "{p} on the phone, {c} in the code only", "code_matches": "{c} in the code only",
          "not_tried": "{t} of {k} not tried", "built": "{t} of {k} built, not checked", "partly": "{a} of {k} checked", "no_answer": "no answer"}
GROUPS = (("works", "Work like the original"), ("better", "Better than the original"),
          ("native", "Follows HarmonyOS's own design"), ("code", "Checked in the source code only"), ("differs", "Differ"),
          ("missing", "Not migrated"), ("nothing", "Nothing to migrate"), ("not_checked", "Not checked"),
          ("built", "Built, not checked"), ("not_tried", "Not tried"))
ANDROID_FALLS_SHORT = "Falls short on the Android test phone."
ANDROID_STOCK = "Uses Android's own stock look."
IOS_FALLS_SHORT = "Falls short in the iOS Simulator."
IPHONE_FALLS_SHORT = "Falls short on your iPhone."
IOS_STOCK = "Uses iOS's own stock look."
ROW_SAME = "Same as the original, on the phone"
ROW_NATIVE = "HarmonyOS's own design: {why}"
ROW_EXISTING = "Already in your app: {why}"
ROW_TRIGGERED = "harmonify started this scheduled work itself; the system's own timing wasn't checked"
ROW_CODE_MATCHES = "Checked in the source code only: it matches the original."
ROW_CODE_DIFFERS = "Checked in the source code only: {how}."
ROW_CODE_MISSING = "The source code check found it missing from the migrated app: {how}."
ROW_CODE_REPLACED = "Checked in the source code only: done HarmonyOS's own way, {how}."
ROW_CODE_NOTHING = "Nothing to migrate, by the source code check: {how}."
ROW_CODE_CANT = "The code check couldn't tell: {how}."
ROW_LIMIT = "The AI marked it as something HarmonyOS can't provide the same way: {why}."
ROW_AGAIN = "Not checked on the phone again because {blocked}."  # a row blocked after a difference, after it
ROW_AGAIN_REASON = "Not checked on the phone again because {blocked}: {why}."
ROW_AGAIN_CODE_MATCHES = "In the source code it matches the original."
ROW_AGAIN_CODE_DIFFERS = "In the source code: {how}."
ROW_AGAIN_CODE_MISSING = "In the source code it's missing from the migrated app: {how}."
ROW_AGAIN_CODE_REPLACED = "In the source code it's done HarmonyOS's own way: {how}."
ROW_AGAIN_CODE_NOTHING = "In the source code there is nothing to migrate: {how}."
ROW_BLOCKED = "Not run on the phone because {blocked}."  # after the code check's sentence, if any
ROW_BLOCKED_REASON = "Not run on the phone because {blocked}: {why}."  # with the AI's own words
NO_DETAILS = "no details given"
ROW_UNTRIED = "Not tried before the run ended."
ROW_BUILT = "The AI marked it as built, but it was not checked before the run ended."  # hmfy feature built
ROW_BLOCKED_WHY = {"account": "it needs a login, a key or an ID",  # written before kinds
                   "login": "it needs a login", "key": "it's waiting for {name}, a key or an ID only you have",
                   "real": "checking it would reach real people or cost money",
                   "agc": "it needs {name} set up in AppGallery Connect",
                   "system-only": "{name} is open only to Huawei's own system apps, so it needs another service",
                   "backend": "it needs a server only the original app's developer has ({name})",
                   "phone": "the test phones lack it", "tool": "harmonify's phone commands can't do it",
                   "release": "it runs only in a release build",
                   "failure": "it's a failure case harmonify doesn't cause on the phone",
                   "existing": "harmonify's code check found it already in your app",
                   "other": "of something else"}  # each follows "Not run on the phone because"
AGREEMENT = "How far to trust code checks in this run: on features the phone could reach, {worked_part}, and {broken_part}."
AGREEMENT_WORKED = ("they confirmed {a} of {b} that worked",
                    "there were no features the phone found working to test them on",
                    "they didn't get to the features the phone found working")  # counted, none drawn, none reached
AGREEMENT_BROKEN = ("they caught {c} of {d} that didn't", "there were no features the phone found broken to test them on",
                    "they didn't get to the features the phone found broken",
                    "the differences the phone found were all things HarmonyOS can't provide, so there was none to test them on",
                    "the phone found differences, but none the code check could be tested on")  # counted, none drawn, none reached; none drawn: all platform, or some blocked after
AGREEMENT_OUTSIDE = "The code check read files it shouldn't, so its agreement with the phone wasn't measured."
SCORE_HOW_FLAT = ("How the numbers are made: each is a share of all the features found in the source app. Seen working "
                  "on the phone counts those the phone saw working; match the original adds those the source code check "
                  "found matching; migrated counts every feature in the new app, matching or with differences; not "
                  "migrated counts those the source code check found missing. Each feature counts once: what the phone "
                  "saw first, else the source code check's answer. A feature the AI marked as something HarmonyOS "
                  "can't provide the same way counts by the source code check's answer when there is one, except when the check "
                  "only says it matches: then it still counts as differing. A feature done HarmonyOS's own way where the original "
                  "uses something only its platform has counts as matching. Duplicates and features with nothing to "
                  "migrate are left out, and only features found in the source app count, not those the AI added "
                  "itself.")
SCORE_HOW = SCORE_HOW_FLAT + " Main features count once too; they are named on their own above."
ANCHORS_FOUND = ("harmonify found {n} places in the source code where a user can do or see something. The feature list "
                 "checks {c} of them.")
ANCHORS_CUT = " (the app is very large: harmonify looked at the first {n})"
ANCHORS_LEFT_OUT = ("{} were left out as not user-facing", "1 was left out as not user-facing")
ANCHORS_NOT_COVERED = ("{} weren't covered", "1 wasn't covered")
ANCHORS_ABORTED = "harmonify couldn't count the places in the source code this time."
SCORE_OUT = ("Left out: {} features, as duplicates.", "Left out: 1 feature, as a duplicate.")
NOT_CHECKED = "Not checked on the phone: {reasons}."
SCORE_OUT_REASONS = {"tool": ("{} need something harmonify's phone commands can't do",
                              "1 needs something harmonify's phone commands can't do"),
                     "phone": ("{} need something the phones lack", "1 needs something the phones lack"),
                     "account": ("{} need a login, a key or an ID",
                                 "1 needs a login, a key or an ID"),
                     "real": ("{} would reach real people or cost money to check",
                              "1 would reach real people or cost money to check"),
                     "agc": ("{} need something set up in AppGallery Connect",
                             "1 needs something set up in AppGallery Connect"),
                     "backend": ("{} need a server only the original app's developer has",
                                 "1 needs a server only the original app's developer has"),
                     "release": ("{} run only in a release build", "1 runs only in a release build"),
                     "failure": ("{} are failure cases harmonify doesn't cause on the phone",
                                 "1 is a failure case harmonify doesn't cause on the phone"),
                     "existing": ("{} were already in your app, by harmonify's code check",
                                  "1 was already in your app, by harmonify's code check"),
                     "other": ("{} for other reasons", "1 for other reasons")}
CHECK_AGREEMENT = ("Code check: on features the phone could reach, {worked_part}, and {broken_part}. Its results are a "
                   "reading of the source code only, not a run on the phone.")
CHECK_NOTHING_BLOCKED = "Code check: no feature found in the source app was blocked, so it didn't run."
CHECK_NO_RESULT = "Code check: no result: {why}."
CHECK_NOT_YET = "Code check: the run ended before it."
CHECK_OUTSIDE = "Code check: it read files it shouldn't, so its agreement wasn't measured."
CHECK_READ_LIST = ("Code check: it read the feature list, which holds the phone results, so its results were "
                   "discarded.")
CHECK_CHANGED_LIST = "Code check: it changed the feature list, so harmonify put the list back and discarded its results."
CHECK_CHANGED_PROJECT = "Code check: it changed the project after the final build, so its results were discarded."
CHECK_NO_FINAL_BUILD = "Code check: it runs only after a final build that passes, and this run had none."
CHECK_DISCARDED = {"read": CHECK_READ_LIST, "list": CHECK_CHANGED_LIST, "project": CHECK_CHANGED_PROJECT}
CHECK_DETAILS = ("Checked in the source code only, not on the phone: of the {n} other features that couldn't be checked "
                 "on the phone, {parts}.", "Checked in the source code only, not on the phone: of the 1 other feature "
                 "that couldn't be checked on the phone, {parts}.")
CHECK_DETAILS_PARTS = (("{} match the original", "1 matches the original"), ("{} differ", "1 differs"),
                       ("{} are missing from the migrated app", "1 is missing from the migrated app"),
                       ("{} are done HarmonyOS's own way", "1 is done HarmonyOS's own way"),
                       ("{} have nothing to migrate", "1 has nothing to migrate"),
                       ("the code check couldn't tell for {}", "the code check couldn't tell for 1"))
CHECK_DETAILS_UNREACHED = "; it didn't get to {r}"
CHECK_DETAILS_NONE = ("Checked in the source code only, not on the phone: the code check didn't get to the {n} other "
                      "features that couldn't be checked on the phone.", "Checked in the source code only, not on the "
                      "phone: the code check didn't get to the 1 other feature that couldn't be checked on the phone.")
WORKS_BETTER = (("{} of them better than the original", "1 of them better than the original"),
                ("{} following HarmonyOS's own design", "1 following HarmonyOS's own design"),
                ("{} of them following HarmonyOS's own design", "1 of them following HarmonyOS's own design"))
INSPECT_STREAM = re.compile(r"inspect-(\d+)\.jsonl")
TRANSLATE_STREAM = re.compile(r"translate-(\d+)\.jsonl")
RESORT_STREAM = re.compile(r"resort-(\d+)\.jsonl")


def _form(forms: tuple[str, str], n: int) -> str:
    """A (several, one) pair's form for `n`, the count filled in."""
    return tr(forms[1]) if n == 1 else tr(forms[0]).replace("{}", str(n))


def _and(parts: list[str]) -> str:
    """"A", "A and B", "A, B and C"; in Chinese "A、B和C"."""
    if len(parts) == 1:
        return parts[0]
    return f"{'、'.join(parts[:-1])}和{parts[-1]}" if LANG.get() == "zh" else f"{', '.join(parts[:-1])} and {parts[-1]}"


@dataclass
class Agreement:
    """The code check against the phone on its drawn sample: `worked`/`failed` are the drawn rows it reached."""
    confirmed: int
    worked: int
    caught: int
    failed: int
    worked_drawn: int
    failed_drawn: int
    outside: bool


@dataclass(frozen=True)
class Compared:
    id: str
    name: str
    expected: str
    android_note: str
    chip: str
    note: str


@dataclass(frozen=True)
class MainView:
    name: str
    chip: str
    count: str
    source: str
    rows: tuple[Compared, ...]


@dataclass(frozen=True)
class Place:
    """A place in the source code where a user can do or see something (an anchor); `code`: why it was left out."""
    name: str
    label: str
    where: str  # file:line
    code: str


@dataclass(frozen=True)
class FeaturesView:
    legend: str
    main: tuple[MainView, ...]
    groups: tuple[tuple[str, tuple[Compared, ...]], ...]
    trust: str
    places: str = ""  # how many places the list checks, or that harmonify couldn't count them
    place_lists: tuple[tuple[str, tuple[Place, ...]], ...] = ()  # left out, not covered: only non-empty


def _dict(v: object) -> dict:
    return v if isinstance(v, dict) else {}


def _strs(v: object) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def agreement(rec: dict | None) -> Agreement | None:
    """How the code check agreed with the phone on the rows drawn from each side; only from a `done` record. A drawn
    row it never reached is left out; `can't tell` is a miss on both sides."""
    if not isinstance(rec, dict) or rec.get("state") != "done":
        return None
    sample, reached, answers = _dict(rec.get("sample")), set(_strs(rec.get("reached"))), _dict(rec.get("answers"))

    def side(key: str, hit: tuple[str, ...]) -> tuple[int, int, int]:
        drawn = _strs(sample.get(key))
        got = [i for i in drawn if i in reached]
        return sum(_dict(answers.get(i)).get("result") in hit for i in got), len(got), len(drawn)

    (a, b, bd), (c, d, dd) = side("worked", ("matches", "replaced")), side("failed", ("differs", "missing"))
    return Agreement(a, b, c, d, bd, dd, rec.get("outside") is True)


def _agreement_parts(a: Agreement, failed: list[str]) -> dict[str, str]:
    """`failed`: the last phone verdict of each counted row that doesn't work; the sample never draws a platform one
    or one blocked after a difference."""
    def part(texts: tuple[str, ...], hit: int, reached: int, drawn: int, keys: str) -> str:
        return tr(texts[2]) if drawn and not reached else tr(texts[1]) if not drawn else \
            tr(texts[0]).format(**{keys[0]: hit, keys[1]: reached})

    broken = part(AGREEMENT_BROKEN, a.caught, a.failed, a.failed_drawn, "cd") if not failed or a.failed_drawn else \
        tr(AGREEMENT_BROKEN[3] if set(failed) == {"platform"} else AGREEMENT_BROKEN[4])
    return {"worked_part": part(AGREEMENT_WORKED, a.confirmed, a.worked, a.worked_drawn, "ab"), "broken_part": broken}


def agreement_text(rec: dict, failed: list[str]) -> str:
    """The Features section's trust line; "" unless the record is `done`."""
    if (a := agreement(rec)) is None:
        return ""
    return tr(AGREEMENT_OUTSIDE) if a.outside else tr(AGREEMENT).format(**_agreement_parts(a, failed))


@dataclass(frozen=True)
class _Main:
    res: features.MainResult
    chip: str
    count: str
    rows: tuple[dict, ...]


@dataclass(frozen=True)
class _Scored:
    data: dict
    score: features.Score
    rec: dict | None  # the inspect record of the last passing final build
    answers: dict  # from a `done` record only
    mains: tuple[_Main, ...]

    @property
    def sampled(self) -> frozenset[str]:
        """The working rows the code check drew: only these carry its doubt in their note."""
        return frozenset(_strs(_dict(_dict(self.rec).get("sample")).get("worked")))


def _inspect_record(m: Migration) -> dict | None:
    builds = [r for r in _read(m) if r.get("type") == "final-build" and r.get("ok") is True]
    return inspection.record_for(m, str(builds[-1].get("snapshot"))) if builds else None


def _code_answer(row: dict, answers: dict) -> str:
    """A blocked row's code answer (an inspection.RESULTS), or a platform limit's that places it; "" for any
    other row or none."""
    answer = str(_dict(answers.get(row["id"])).get("result") or "")
    return answer if features.checked(row, answer) == "unchecked" else ""


def _main(res: features.MainResult, rows: tuple[dict, ...], answers: dict) -> _Main:
    """A main feature's result from its linked rows (the first rule that matches)."""
    code = [_code_answer(r, answers) for r in rows]
    k, groups = len(rows), [features.checked(r, c) for r, c in zip(rows, code)]
    worked, differs, missing = groups.count("worked"), code.count("differs"), code.count("missing")
    matches = code.count("matches") + code.count("replaced") + code.count("nothing to migrate")
    failed, untried = groups.count("failed"), groups.count("untried")
    open_ = sum(g == "unchecked" and c in ("", "can't tell") for g, c in zip(groups, code))
    if not k:
        chip, count = "not_checked", tr(COUNTS["no_row"])
    elif failed:
        chip, count = "differs", tr(COUNTS["differs"][failed == 1]).format(f=failed, k=k)
    elif missing:
        chip, count = "missing", tr(COUNTS["missing"][missing == 1]).format(x=missing)
    elif differs:
        chip, count = "code_differs", tr(COUNTS["code_differs"][differs == 1]).format(d=differs)
    elif worked == k:
        chip, count = "works", tr(COUNTS["works"]).format(k=k)
    elif worked + matches == k:
        chip = "phone_and_code" if worked else "code_matches"
        count = tr(COUNTS[chip]).format(p=worked, c=matches)
    elif untried and not open_:
        chip = "built" if all(features.is_built(r) for r, g in zip(rows, groups) if g == "untried") else "not_tried"
        count = tr(COUNTS[chip]).format(t=untried, k=k)
    elif worked + matches:
        chip, count = "partly", tr(COUNTS["partly"]).format(a=worked + matches, k=k)
    else:
        chip, count = "not_checked", tr(COUNTS["no_answer"])
    return _Main(res, chip, count, rows)


def _scored(m: Migration) -> _Scored | None:
    try:
        d = features.load(m.data)
    except OSError:
        return None
    rec = _inspect_record(m)
    answers = _dict(rec.get("answers")) if rec is not None and rec.get("state") == "done" else {}
    s = features.score(d, {k: str(_dict(v).get("result") or "") for k, v in answers.items()})
    by = {r["id"]: r for r in d["rows"]}
    mains = sorted(s.main, key=lambda x: int(x.id[1:]))
    return _Scored(d, s, rec, answers, tuple(_main(x, tuple(by[i] for i in x.rows), answers) for x in mains))


def _failed(data: dict) -> list[str]:
    """The last phone verdict of each counted row that doesn't work (its state when it has none)."""
    return [(features._last_phone(r) or {"result": r["state"]})["result"] for r in data["rows"]
            if r.get("origin") in features.SCORED and features.group(r) == "failed"]


def _rec_state(rec: dict | None) -> str:
    return str(rec.get("state")) if rec is not None else ""


def hero(m: Migration) -> tuple[tuple[Figure, ...], tuple[tuple[str, str], ...], str]:
    """The hero: its row of numbers and the table under it, (label, text) rows; or, without results, the line
    that says why. ((), (), "") without a feature list."""
    sc = _scored(m)
    if sc is None or sc.score.kind == "no_list":
        return (), (), ""
    s = sc.score
    if s.kind in ("maker_failed", "unfinished"):
        return (), (), tr(NO_SCORE_MAKER_FAILED if s.kind == "maker_failed" else NO_SCORE_UNFINISHED)
    pct, rows = _row(sc) if s.placed.total() > s.placed["nothing to migrate"] else ((), [])
    if s.kind != "new":
        if not pct:
            return (), (), tr(NO_SCORE_NOTHING)
        return pct, (*rows, (tr(ROW_MAIN), tr(OLD_LIST if s.kind == "old" else NO_MAIN))), ""
    n, chips = len(sc.mains), [x.chip for x in sc.mains]
    w = chips.count("works")
    if not pct:
        return (), (), tr(NO_SCORE_NEW_ONE if n == 1 else NO_SCORE_NEW).format(n=n)
    blocked = all(features.group(r) == "unchecked" for x in sc.mains for r in x.rows)
    out = [tr(MAIN_NO_PHONE[n == 1]).format(n=n) if blocked else tr(MAIN_PHONE[n == 1]).format(w=w, n=n)]
    code = [MAIN_CODE_OF.get(x.chip, "") for x in sc.mains]
    if found := [_form(p, code.count(k)) for p, k in zip(CODE_PARTS, ("matches", "differs", "missing")) if k in code]:
        out.append(tr(MAIN_CODE).format(parts=_and(found)))
    return pct, (*rows, (tr(ROW_MAIN), tr(" ").join(out))), ""


def ios(m: Migration) -> bool:
    """The migration was made from an iOS app; a record without the field is an Android one."""
    return source_platform.recorded(m) == "ios"


def iphone(m: Migration) -> bool:
    """The original ran on the customer's own iPhone, not in harmonify's Simulator."""
    return any(r.get("type") == "original-app" and r.get("iphone") is True for r in _read(m))


def _compared(row: dict, answers: dict, on_ios: bool = False, on_iphone: bool = False,
              sampled: frozenset[str] = frozenset()) -> Compared:
    o, g, android = features.original(row), features.checked(row, _code_answer(row, answers)), ""
    if g == "worked":
        if why := features.better(row):
            chip, note, android = "better", ai_text(why), tr(
                IPHONE_FALLS_SHORT if on_iphone else IOS_FALLS_SHORT if on_ios else ANDROID_FALLS_SHORT)
        elif why := features.native(row):
            stock, arrow, own = why.partition("->")
            chip, note, android = "native", tr(ROW_NATIVE).format(why=ai_text(own.strip() if arrow else why)), \
                ai_text(stock.strip()) if arrow else tr(IOS_STOCK if on_ios else ANDROID_STOCK)
        elif why := features.existing(row):
            chip, note = "works", tr(ROW_EXISTING).format(why=ai_text(why))
        else:
            chip, note = "works", tr(ROW_SAME)
        if features.triggered(row):
            note = note.rstrip(".。") + tr(". ") + tr(ROW_TRIGGERED)
        # a sampled row: the phone's verdict stands, the code check's doubt shows. Not a row that was blocked when the
        # check read it and works since: that answer is about older code
        answer = _dict(answers.get(row["id"])) if row["id"] in sampled else {}
        if code := {"differs": ROW_AGAIN_CODE_DIFFERS, "missing": ROW_AGAIN_CODE_MISSING}.get(str(answer.get("result"))):
            note = note.rstrip(".。") + tr(". ") + tr(code).format(how=_how(answer))
    elif g == "failed":
        chip, note = "differs", ai_text(features._failed_reason(row))
        if features.after_differs(row):  # the difference was seen on an older build: the code check read the final code
            note = note.rstrip(".。") + tr(". ") + _again_note(row, answers)
    elif g == "unchecked" and features.limit(row):  # answered by the code check: its answer, then the phone's
        chip, code = _code_note(row, answers)
        note = code + tr(" ") + tr(ROW_LIMIT).format(why=ai_text(features._failed_reason(row)).rstrip(".。"))
    elif g == "unchecked":
        chip, note = _blocked_note(row, answers)
    else:
        chip, note = ("built", tr(ROW_BUILT)) if features.is_built(row) else ("not_tried", tr(ROW_UNTRIED))
    return Compared(row["id"], ai_text(o["name"]), ai_text(str(o["expected"])), android, chip, note)


def _reason(row: dict) -> str:
    """A blocked row's reason, masked whole before its name and why are cut apart: a secret can hold that ": "."""
    return masking.active().text(str(row.get("reason", "")))


def _blocked_words(row: dict) -> str:
    """ROW_BLOCKED_WHY for a blocked row, a NAMED category's or a key's with what the AI says it waits for; an
    account row's by its kind."""
    category = features.account_kind(row) or features._category(row)
    if category == "other" and features.system_only(str(row.get("reason", ""))):
        category = features.SYSTEM_ONLY  # an agc block saved before it was refused: what it needs instead
    # a key's name the mask took whole with the ": " it ends at: hidden, never guessed from the rest
    name = features.blocked_name(_reason(row)) or ("******" if category in ("key", features.SYSTEM_ONLY) else "")
    return tr(ROW_BLOCKED_WHY[category]).format(name=ai_text(name))


def _own_why(row: dict) -> str:
    """A blocked row's own words, without its full stop. None for a kit only Huawei's system apps get: its words
    say to set the kit up in AppGallery Connect, which no customer can."""
    if features.system_only(str(row.get("reason", ""))):
        return ""
    return ai_text(features.blocked_why(_reason(row))).rstrip(".。")


def _blocked_note(row: dict, answers: dict) -> tuple[str, str]:
    """A blocked row's chip from its code answer, and its note: that answer, then why it wasn't run on the phone."""
    why = _own_why(row)
    note = tr(ROW_BLOCKED_REASON if why else ROW_BLOCKED).format(blocked=_blocked_words(row), why=why)
    chip, code = _code_note(row, answers)
    return chip, code + tr(" ") + note if code else note


def _code_note(row: dict, answers: dict) -> tuple[str, str]:
    """A row's chip from its code answer and the sentence saying that answer ("" without one)."""
    answer = _dict(answers.get(row["id"]))
    chip, code = {"matches": ("code_matches", ROW_CODE_MATCHES), "differs": ("code_differs", ROW_CODE_DIFFERS),
                  "missing": ("missing", ROW_CODE_MISSING), "can't tell": ("not_checked", ROW_CODE_CANT),
                  "replaced": ("code_native", ROW_CODE_REPLACED),
                  "nothing to migrate": ("nothing", ROW_CODE_NOTHING)}.get(str(answer.get("result")), ("not_checked", ""))
    return chip, tr(code).format(how=_how(answer)) if code else ""


def _how(answer: dict) -> str:
    """What the code check said of a row, without its full stop: the template or the sentence around it ends it."""
    return (ai_text(str(answer.get("how") or "")) or tr(inspection.NO_ANSWER if answer.get("result") == "can't tell"
                                                         else NO_DETAILS)).rstrip(".。")


def _again_note(row: dict, answers: dict) -> str:
    """A row blocked after a difference: why it wasn't checked on the phone again, then the code check's answer."""
    answer = _dict(answers.get(row["id"]))
    why = _own_why(row)
    note = tr(ROW_AGAIN_REASON if why else ROW_AGAIN).format(blocked=_blocked_words(row), why=why)
    code = {"matches": ROW_AGAIN_CODE_MATCHES, "differs": ROW_AGAIN_CODE_DIFFERS, "missing": ROW_AGAIN_CODE_MISSING,
            "replaced": ROW_AGAIN_CODE_REPLACED, "nothing to migrate": ROW_AGAIN_CODE_NOTHING, "can't tell": ROW_CODE_CANT}.get(str(answer.get("result")), "")
    return note + tr(" ") + tr(code).format(how=_how(answer)) if code else note


def _source(source: str, described: bool) -> str:
    if not described or source.strip().strip('"').lstrip().lower().startswith("the app is useless without it"):
        return tr(SOURCE_USELESS)
    quote = source[source.index('"') + 1:source.rindex('"')] if source.count('"') >= 2 else source
    return tr(SOURCE_QUOTE).format(quote=ai_text(quote))


def features_view(m: Migration) -> FeaturesView | None:
    """The Features section: main features with their rows compared, the other rows in groups, the trust line. None
    without feature rows."""
    sc = _scored(m)
    if sc is None or not sc.data["rows"]:
        return None
    described = sc.data.get("described") is not False
    on_ios = ios(m)
    legend = tr(FEATURES_LEGEND if sc.score.kind == "new" else FEATURES_LEGEND_FLAT).format(
        platform="iOS" if on_ios else "Android")
    if not described:
        legend += tr(" ") + tr(MAIN_INTRO_NO_DESCRIPTION)
    # one main check: the chip and its opened row say it all; several linked rows (older lists) keep their counts
    main = tuple(MainView(ai_text(x.res.name), x.chip, "" if len(x.rows) == 1 else x.count, _source(x.res.source, described),
                          tuple(_compared(r, sc.answers, on_ios, iphone(m), sc.sampled) for r in x.rows)) for x in sc.mains)
    linked = {i for x in sc.mains for i in x.res.rows}
    by: dict[str, list[Compared]] = {k: [] for k, _ in GROUPS}
    for row in sc.data["rows"]:
        if features.group(row) == "dropped":
            continue
        c = _compared(row, sc.answers, on_ios, iphone(m), sc.sampled)
        if row["id"] not in linked or c.chip in ("better", "native", "code_native"):
            by["native" if c.chip == "code_native" else "code" if c.chip.startswith("code_") else c.chip].append(c)
    trust = agreement_text(sc.rec, _failed(sc.data)) if sc.rec is not None else ""
    return FeaturesView(legend, main, tuple((tr(label), tuple(by[k])) for k, label in GROUPS if by[k]), trust,
                        *_places(m, sc.data))


FIX_LISTS = (("closed", "Fixed in the fix run ({n})"), ("open", "Still open after the fix run ({n})"),
             ("skipped", "Left as they were: only you can unblock them, or harmonify can't check them yet ({n})"),
             ("changed", "Worked before the fix run, now changed ({n})"))


def fix_view(m: Migration) -> tuple[tuple[str, tuple[Compared, ...]], ...]:
    """The newest fix run's lists (harmonify.migration.fix.report), only the ones with rows; () without a fix run or
    a list harmonify can read."""
    sc = _scored(m)
    try:
        lists = fix.report(m)
    except (SystemExit, OSError):
        return ()
    if lists is None or sc is None:
        return ()
    on_ios = ios(m)
    on_iphone = iphone(m)
    # the fix run's own verdict: a platform limit it closed isn't shown by the code check's answer
    return tuple((tr(label).format(n=len(lists[k])),
                  tuple(_compared(r, {} if features.limit(r) else sc.answers, on_ios, on_iphone, sc.sampled) for r in lists[k]))
                 for k, label in FIX_LISTS if lists[k])


def _anchored(data: dict) -> bool:
    return isinstance(data["list"].get("anchors"), dict)


def _places(m: Migration, data: dict) -> tuple[str, tuple[tuple[str, tuple[Place, ...]], ...]]:
    """How many of the stored anchors the list checks, with the left-out and uncovered ones; the aborted line whether
    or not the list uses anchors; nothing without anchors or on a list that doesn't use them."""
    stored = inventory.stored_anchors(m)
    if stored is None:
        return "", ()
    if stored.get("aborted") is True:
        return tr(ANCHORS_ABORTED), ()
    units = stored["units"]
    if not units or not _anchored(data):
        return "", ()
    cited, left_out, uncovered = inventory.coverage(data, stored)
    line = tr(ANCHORS_FOUND).format(n=len(units), c=len(cited))
    if stored.get("cut"):
        line = line.replace(tr(". "), tr(ANCHORS_CUT).format(n=len(units)) + tr(". "), 1)
    marks = _dict(data["list"].get("not_user_facing"))

    def places(ids: set[str], code: bool) -> tuple[Place, ...]:
        return tuple(Place(u["name"], u.get("label") or "", f"{u['file']}:{u['line']}",
                           _mark(str(marks.get(u["id"], ""))) if code else "") for u in units if u["id"] in ids)

    lists = ((_form(ANCHORS_LEFT_OUT, len(left_out)), places(left_out, True)),
             (_form(ANCHORS_NOT_COVERED, len(uncovered)), places(uncovered, False)))
    return line, tuple((text, ps) for text, ps in lists if ps)


def _mark(code: str) -> str:
    """A left-out place's code (inventory: debug, dead, other:<the AI's words>) in the page's language."""
    other, colon, own = code.partition(":")
    return tr(other + colon) + ai_text(own) if colon else tr(code)


@dataclass(frozen=True)
class Figure:
    value: str  # "13%"
    label: str
    detail: str
    key: str  # "migrated", "match", "seen" or "missing": which of the row's numbers it is, for the page


def _unchecked_why(rec: dict | None) -> str:
    """Why the code check left a blocked row unanswered: a NOT_CHECKED_WHY key."""
    state = _rec_state(rec)
    if state == "done":
        return "time" if rec.get("ending") == "timeout" else "short"  # type: ignore[union-attr]
    return {"discarded": "discarded", "failed": "ended", "stopped": "ended"}.get(state, "not_run")


def _shares(counts: list[int], n: int) -> list[int]:
    """Whole percents of `n` for groups that add up to it, summing to 100: each but the first as features.percent rounds
    it (0 only for none, 100 only for all), the first what is left; never below 1 while it holds a feature."""
    rest = [features.percent(Fraction(c, n), c < n, c > 0) for c in counts[1:]]
    first = 100 - sum(rest)
    if counts[0] and first < 1:
        big = rest.index(max(rest))
        rest[big] -= 1 - first
        first = 1
    elif not counts[0] and first:
        rest[max(range(len(rest)), key=lambda i: counts[i + 1])] += first
        first = 0
    return [first, *rest]


def _row(sc: _Scored) -> tuple[tuple[Figure, ...], list[tuple[str, str]]]:
    """The hero's row and the table rows under it but the main features'. A code check whose record can't answer
    `missing` (none, or an older one) gives no "not migrated", and the Not checked row says harmonify can't tell for the
    rows it left unchecked."""
    rec, where = sc.rec, sc.score.placed.copy()
    where[_unchecked_why(rec)] += where.pop("unchecked", 0)
    none = where.pop("nothing to migrate", 0)
    n = where.total()
    missing = rec is not None and rec.get("state") == "done" and "missing" in _strs(rec.get("results"))
    w, d, cm, x = where["worked"], where["failed"], where["matches"], where["missing"]
    a = w + d + cm + where["differs"]
    u = n - a - x
    pa, px, pu = _shares([a, x, u], n)
    pm = pa if w + cm == a else min(features.percent(Fraction(w + cm, n), w + cm < n, w + cm > 0), pa)
    pw = pm if not cm else min(features.percent(Fraction(w, n), w < n, w > 0), pm)
    one = n == 1
    figures = [Figure(f"{pa}%", tr(MIGRATED[0]), tr(MIGRATED[1][one]).format(a=a, n=n), "migrated"),
               Figure(f"{pm}%", tr(MATCH[0]), tr(MATCH[2 if cm else 1][one]).format(m=w + cm, n=n, p=w, c=cm),
                      "match"),
               Figure(f"{pw}%", tr(SEEN_WORKING[0]), tr(SEEN_WORKING[1][one]).format(w=w, n=n), "seen")]
    if missing:
        figures.append(Figure(f"{px}%", tr(NOT_MIGRATED[0]), tr(NOT_MIGRATED[2 if x else 1][one]).format(x=x, n=n),
                              "missing"))
    rows = []
    if u:
        why = [(k, where[k]) for k in NOT_CHECKED_WHY if where[k]]
        reason = tr(NOT_CHECKED_WHY[why[0][0]]) if len(why) == 1 else \
            _and([tr(NOT_CHECKED_PART).format(k=c, why=tr(NOT_CHECKED_WHY[k])) for k, c in why])
        text = tr(ROW_NOT_CHECKED[1][u == 1]).format(u=pu, c=u) + tr(" ") + reason[:1].upper() + reason[1:] + tr(".")
        rows.append((tr(ROW_NOT_CHECKED[0]), text + (tr(" ") + tr(NOT_CHECKED_CANT_TELL[u == 1]) if not missing else "")))
    if w + d:
        phone = tr(", ").join(_form(f, c) for f, c in zip(PHONE_PARTS, (w, d)) if c)
        rows.append((tr(ROW_PHONE[0]), tr(ROW_PHONE[1][one]).format(r=w + d, n=n, parts=phone)))
    else:
        rows.append((tr(ROW_PHONE[0]), tr(ROW_PHONE[2][one]).format(n=n)))
    read = (cm, where["differs"], where["missing"])
    if k := sum(read):
        code = tr(", ").join(_form(f, c) for f, c in zip(CODE_PARTS, read) if c)
        rows.append((tr(ROW_CODE[0]), tr(ROW_CODE[1][k == 1]).format(k=k, parts=code)))
    if none:
        rows.append((tr(ROW_NOTHING[0]), tr(ROW_NOTHING[1][none == 1]).format(c=none)))
    if k := sc.score.limits.total():
        parts = tr(", ").join(_form(f, c) for p, f in LIMIT_PARTS.items() if (c := sc.score.limits[p]))
        rows.append((tr(ROW_LIMITS[0]), tr(ROW_LIMITS[1][k == 1]).format(k=k, parts=parts)))
    if k := sum(1 for r in sc.data["rows"] if r.get("agreed") and r["state"] == "platform"):
        rows.append((tr(ROW_YOUR_WAY[0]), tr(ROW_YOUR_WAY[1][k == 1]).format(k=k)))
    return tuple(figures), rows


# the interactive fix mode's features closed as different because the customer asked for it
ROW_YOUR_WAY = ("Done your way", ("{k} features differ from the original because you asked for it in the follow-up. "
                                  "They count as migrated, not as matching the original.",
                                  "1 feature differs from the original because you asked for it in the follow-up. "
                                  "It counts as migrated, not as matching the original."))


def _check_lines(m: Migration, sc: _Scored) -> list[str]:
    """The Features row's code check line and, from a `done` record, what it found for the other blocked rows."""
    rec, state = sc.rec, _rec_state(sc.rec)
    if rec is None:
        if sc.score.kind == "old":
            return []
        recs = _read(m)
        starts = [i for i, r in enumerate(recs) if r.get("type") == "run-start"]
        end = next((r for r in recs[starts[-1] if starts else 0:] if r.get("type") == "run-end"), {})
        if sc.score.kind == "new" and end.get("reason") == "final-build-failed" and not any(
                r.get("type") == "final-build" and r.get("ok") is True for r in recs):
            return [tr(CHECK_NO_FINAL_BUILD)]
        return [] if end.get("reason") in finish.ENDINGS else [tr(CHECK_NOT_YET)]
    if state == "skipped" and rec.get("why") == inspection.NOTHING_BLOCKED:
        return [tr(CHECK_NOTHING_BLOCKED)]
    if state in ("skipped", "failed", "stopped"):
        return [tr(CHECK_NO_RESULT).format(why=own(str(rec.get("why") or "")))]
    if state == "discarded":
        return [tr(CHECK_DISCARDED[str(rec.get("changed"))])] if rec.get("changed") in CHECK_DISCARDED else []
    if (a := agreement(rec)) is None:
        return []
    lines = [tr(CHECK_OUTSIDE) if a.outside else tr(CHECK_AGREEMENT).format(**_agreement_parts(a, _failed(sc.data)))]
    linked = {i for x in sc.mains for i in x.res.rows}
    other = [_code_answer(r, sc.answers) or "none" for r in sc.data["rows"] if r.get("origin") in features.SCORED
             and features.group(r) == "unchecked" and r["id"] not in linked]
    if not (n := len(other)):
        return lines
    unreached = sum(r["id"] not in sc.answers for r in sc.data["rows"] if r.get("origin") in features.SCORED
                    and features.group(r) == "unchecked" and r["id"] not in linked)
    found = [_form(t, c) for t, c in zip(CHECK_DETAILS_PARTS, (other.count("matches"), other.count("differs"),
                                                               other.count("missing"), other.count("replaced"),
                                                               other.count("nothing to migrate"), other.count("can't tell"))) if c]
    if not found:
        lines.append(tr(CHECK_DETAILS_NONE[n == 1]).format(n=n))
    else:
        parts = _and(found) + (tr(CHECK_DETAILS_UNREACHED).format(r=unreached) if unreached else "")
        lines.append(tr(CHECK_DETAILS[n == 1]).format(n=n, parts=parts))
    return lines


def _score_lines(m: Migration) -> list[str]:
    sc = _scored(m)
    if sc is None:
        return []
    kind, lines = sc.score.kind, []
    if kind in ("new", "old", "no_main"):
        lines.append(tr(SCORE_HOW if kind == "new" else SCORE_HOW_FLAT))
        b = sc.score.blocked
        if reasons := tr("; ").join(_form(SCORE_OUT_REASONS[c], b[c]) for c in features.CATEGORIES if b[c]):
            lines.append(tr(NOT_CHECKED).format(reasons=reasons))
        if sc.score.dropped:
            lines.append(_form(SCORE_OUT, sc.score.dropped))
    return lines + _check_lines(m, sc)


def _works_part(rows: list[dict], w: int) -> str:
    """"{w} work", naming the better and native ones."""
    b, h = sum(bool(features.better(r)) for r in rows), sum(bool(features.native(r)) for r in rows)
    text = _form(("{} work", "1 works"), w)
    if b and h:
        return f"{text} ({_form(WORKS_BETTER[0], b)}{tr(', ')}{_form(WORKS_BETTER[1], h)})"
    return f"{text} ({_form(WORKS_BETTER[0], b)})" if b else f"{text} ({_form(WORKS_BETTER[2], h)})" if h else text


@once
def translate_usage(m: Migration) -> ListUsage:
    """The translation's sessions (migration.translation), from sessions/translate-<k>.jsonl and the `translate`
    records."""
    passes = sorted((int(name[1]), p) for p in m.sessions.glob("translate-*.jsonl")
                    if (name := TRANSLATE_STREAM.fullmatch(p.name)) and p.name not in _in_sitting(m))
    return _usage(m, [("translate", k, p) for k, p in passes],
                  [r for r in _records(m) if r.get("type") == "translate" and r.get("stream") not in _in_sitting(m)])


@once
def check_usage(m: Migration) -> ListUsage:
    """The code check's sessions, from sessions/inspect-<k>.jsonl and the `inspect` records (a skipped one ran no
    session)."""
    passes = sorted((int(name[1]), p) for p in m.sessions.glob("inspect-*.jsonl")
                    if (name := INSPECT_STREAM.fullmatch(p.name)) and p.name not in _in_sitting(m))
    return _usage(m, [("inspect", k, p) for k, p in passes],
                  [r for r in _records(m) if r.get("type") == "inspect" and r.get("state") != "skipped"
                   and r.get("stream") not in _in_sitting(m)])


def _final_install(recs: list[dict]) -> dict:
    return next((r for r in reversed(recs) if r.get("type") == "final-install"), {})


def install_row(m: Migration) -> Row | None:
    """"Installed on": harmonify's final install; else "Last install": the AI's last install, with the run's
    HarmonyOS phone (the AI's install records name none); None when nothing was installed."""
    recs = _read(m)
    if (final := _final_install(recs)).get("ok") is True:
        t = _time(final.get("t"))
        return Row(tr("Installed on"), [tr(INSTALLED).format(serial=_serial_clause(final.get("serial")),
                                                             time=f"{tr(', ')}{when(t)}" if t else "")])
    times = [t for r in recs if r.get("type") == "install" and r.get("ok") is True and (t := _time(r.get("t")))]
    if not times:
        return None
    start = next((r for r in reversed(recs) if r.get("type") == "run-start"), {})
    return Row(tr("Last install"), [tr(AI_INSTALLED).format(serial=_serial_clause(start.get("hm_serial")),
                                                            time=when(times[-1]))])


def identity(m: Migration) -> tuple[str, str | None]:
    """(name, version) from the migrated app; while either is the template's or unreadable, the source app's from the
    record, and the migration folder's name and no version for a record that names none."""
    app, record = finish.project_dir(m), _record(m)
    # no migrated app to name yet: the source app as the record names it, else the folder
    known = record.get("app") if isinstance(record.get("app"), str) and record["app"].strip() else None
    fallback = (known or m.name, (record.get("app_version") or None) if known and isinstance(
        record.get("app_version"), str) else None)
    if before_rounds(m) or template_values_left(app):  # before round 1 nothing was migrated, whatever the project
        return fallback  # holds (the customer's own, with --into)
    try:
        strings = json.loads((app / "AppScope/resources/base/element/string.json").read_text(encoding="utf-8"))
        name = next(s["value"] for s in strings["string"] if s.get("name") == "app_name")
        # app.json5 is JSON5 (comments, unquoted keys, trailing commas): not for json
        version = re.search(r"""["']?versionName["']?\s*:\s*["']([^"'\n]+)["']""",
                            (app / "AppScope/app.json5").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, StopIteration):
        return fallback
    if not (isinstance(name, str) and name.strip() and version):
        return fallback
    return name, version[1]


def _serial_end(s: object) -> str:
    return str(s)[-4:]


def _serial_clause(s: object) -> str:
    """", serial ending 0530"; "" when the serial isn't known (never "None" or a placeholder)."""
    return tr(", serial ending {end}").format(end=_serial_end(s)) if isinstance(s, str) and s else ""


def _effort_said(start: dict[str, object]) -> str:
    """A run's effort level; on the customer's own AI service also the level the service reported at setup, when it
    used another or none was asked for."""
    effort = str(start.get("effort") or "")
    if start.get("ai") != "custom":
        return effort
    service = start.get("custom") if isinstance(start.get("custom"), dict) else {}
    said = str(service.get("reported") or "")  # type: ignore[union-attr]
    if not effort:
        return tr("default ({now})").format(now=said) if said else tr("default")
    return tr("{effort} (the service used {used})").format(effort=effort, used=said) if said not in ("", effort) else effort


def run_info(m: Migration) -> RunInfo:
    effort, versions, phones, max_rounds = [], [], [], None
    on_ios, on_iphone = ios(m), iphone(m)
    for r in _read(m):
        if on_ios and r.get("type") == "original-app" and r.get("simulator") is True:  # an iOS run-start has no source
            _add(phones, tr("iOS Simulator, harmonify's own"))
            continue
        if on_ios and r.get("type") == "original-app" and r.get("iphone") is True:  # the customer's own
            _add(phones, tr("Your iPhone, ID ending {end}").format(end=_serial_end(r.get("device"))))
            continue
        if r.get("type") == "run-start":
            _add(effort, _effort_said(r))
            _add(versions, r.get("harmonify"))
        elif not (r.get("type") == "resume" and "hm_serial" in r):  # a resume naming them: a pause switched a device
            continue
        if r.get("hm_serial"):
            _add(phones, tr("HarmonyOS phone, serial ending {end}").format(end=_serial_end(r['hm_serial'])))
        source = r.get("source")
        if on_ios:  # its original-app records name the device; an older record's source is the Simulator
            if source and source != "?" and not on_iphone:
                _add(phones, tr("iOS Simulator, harmonify's own"))
        elif source == "emulator":
            _add(phones, tr(EMULATOR))
            if isinstance(image := r.get("emulator_image"), str):  # the run's ABI: every record before it is x86_64
                abi = r["emulator_abi"] if isinstance(r.get("emulator_abi"), str) else "x86_64"
                _add(phones, tr("Android emulator: Android 16 (API 36), Google APIs, {abi}, image revision {image}")
                     .format(abi=abi, image=image))
        elif source and source != "?":
            _add(phones, tr("Android phone, serial ending {end}").format(end=_serial_end(source)))
        max_rounds = r.get("max_rounds") if isinstance(r.get("max_rounds"), int) else max_rounds
    run = _record(m).get("run")
    tools = []
    if isinstance(run, dict) and isinstance(version := run.get("tools_version"), str):
        api = run.get("tools_api") if isinstance(run.get("tools_api"), int) else None
        version = rules.own_version(run) or version  # the version setup and doctor name (26.0.0.621)
        tools = [f"{version}, SDK API {api}." if api is not None else f"{version}."]
        if warn := huawei.warning(version, api, LANG.get()):
            tools.append(warn)
    return RunInfo(effort, versions, phones, max_rounds, tools)


def _own_project_row(m: Migration) -> Row | None:
    """"Your HarmonyOS project": where the migration started from, how many working features the AI says
    were there already, a bundle name that gave way to the signing profile's, and the files to copy back."""
    record = _record(m)
    own = own_project.into(record)
    if own is None:
        return None
    lines = [tr("This migration started from your own HarmonyOS project at {path}. harmonify worked on a copy: your "
                "project isn't changed, and the code wasn't reformatted.").format(path=own.get("project"))]
    rows = [r for r in _feature_rows(m) if features.group(r) == "worked"]
    if rows:
        n = sum(bool(features.existing(r)) for r in rows)
        lines.append(tr("By the AI's own account, {n} of the {w} features that work were already in your app. It "
                        "added or changed the others.").format(n=n, w=len(rows)))
    skipped = sum(1 for r in _feature_rows(m) if r.get("state") == "blocked"
                  and str(r.get("reason", "")).startswith(features.EXISTING + ":"))
    if skipped:
        lines.append(tr("You chose not to try on the phones what your app already had: harmonify's code check found "
                        "{n} such features. A fault in one of them would not have been found.").format(n=skipped))
    actions = [tr("Compare the migrated project with yours to see what changed.")]
    if skipped:
        actions.append(tr("Try those features yourself, or have the AI check them on the phones: "
                          "`harmonify chat {name}`.").format(name=m.name))
    if (names := own_project.renamed(record)) is not None:
        lines.append(tr("Your signing profile is for {new}, so the migrated project's bundle name is {new} instead "
                        "of {old}, and your project's signing settings were left out.").format(old=names[0], new=names[1]))
    left = [str(f) for f in own.get("withheld") or []] if isinstance(own.get("withheld"), list) else []
    if left:
        lines.append(tr("Kept from the AI, so not in the migrated project: {files}").format(files=", ".join(left)))
        actions.append(tr("Copy those files from your project into the migrated one."))
    if masked := [str(f) for f in own.get("replaced") or []] if isinstance(own.get("replaced"), list) else []:
        lines.append(tr("Secret-looking values were replaced with placeholders in: {files}").format(
            files=", ".join(masked)))
        actions.append(tr("Put your own values back in those files."))
    return Row(tr("Your HarmonyOS project"), lines, "\n".join(actions))


ICONS_LISTED = 60  # SF Symbol names one line of the report names


def _apple_icons_row(m: Migration) -> Row | None:
    """The SF Symbols harmonify drew into the project as pictures, those HarmonyOS has no symbol for: Apple
    allows them on its own systems only, so the customer replaces them before publishing."""
    from harmonify.agent.hmfy import resources as r

    record, project = _record(m), finish.project_dir(m)
    if "resources" not in record:
        return None
    try:
        found = r.apple_icons(project, r.scope(m.work / "source", record), r.closed_lines(features.load(m.data)))
    except (OSError, SystemExit, ValueError):
        return None
    if not found:
        return None

    def listed(items: list[str]) -> str:
        more = len(items) - ICONS_LISTED
        return tr(", ").join(items[:ICONS_LISTED]) + (tr(", and {n} more").format(n=more) if more > 0 else "")

    lines = [tr("HarmonyOS has no symbol of its own for {n} of the icons the original takes from iOS (Apple's SF "
                "Symbols). harmonify drew them into the project as pictures named sf_…, so the app looks like the "
                "original. Apple's licence allows SF Symbols on Apple's systems only.").format(n=len(found)),
             tr("These need an icon of your own: {icons}").format(icons=listed(found))]
    at = project.relative_to(m.folder).as_posix()
    return Row(tr("Apple's icons"), lines,
               tr("Before you publish, replace these pictures in `{at}/entry/src/main/resources/base/media`.").format(at=at))


def setup_rows(m: Migration) -> list[Row]:
    rows, project = [*_waiting_rows(m), *_needs_you_rows(m)], finish.project_dir(m)
    if row := _own_project_row(m):
        rows.append(row)
    if left := template_values_left(project):
        at = project.relative_to(m.folder).as_posix()
        rows.append(Row(tr("App name and version"), [tr("The app's name and version are still the template's: {left}")
                                                     .format(left=", ".join(left))],
                        tr("Set them to the original app's name and version in `{at}/AppScope/app.json5`, "
                           "`{at}/AppScope/resources/base/element/string.json` and "
                           "`{at}/entry/src/main/resources/base/element/string.json`.").format(at=at)))
    if row := _apple_icons_row(m):
        rows.append(row)
    run = _record(m).get("run")
    signed = run.get("signing") if isinstance(run, dict) else None
    if isinstance(signed, dict) and signed.get("auto") is True:  # files DevEco CLI made
        rows.append(Row(tr("Signing"), [tr("Signed with debug signing files harmonify made for you with your Huawei ID, "
                                           "through Huawei's DevEco CLI. They are for testing on your phone only.")],
                        tr("Before you publish, sign it with your own release certificate and profile from "
                           "AppGallery Connect.")))
    else:
        rows.append(Row(tr("Signing"), [tr("Signed with the signing profile you set up in harmonify.")],
                        tr("Before you publish, sign it with your release profile from AppGallery Connect.")))
    if row := _withheld_row(m):
        rows.append(row)
    if row := _account_row(m):
        rows.append(row)
    if (row := _secrets_row(m)) and row.action:  # a clean scan (no action) is in Your data
        rows.append(row)
    return rows


def _secrets_row(m: Migration) -> Row | None:
    """"Secret scan": every finding of the finish's scan (file, line, what; never the value), the build folders
    holding more and what couldn't be read, each with an action; a clean scan without one; no row before the scan."""
    s = finish.scanned(m, LANG.get())
    if s is None:
        return None
    label = tr("Secret scan")
    unread = [tr("harmonify couldn't read 1 file or folder, so it didn't check them for secret values (the first: "
                 "`{first}`)." if s.unread == 1 else "harmonify couldn't read {n} files or folders, so it didn't check "
                 "them for secret values (the first: `{first}`).").format(n=s.unread, first=s.unread_first)] \
        if s.unread else []
    if not (s.found or s.generated):
        if unread:
            return Row(label, unread, tr("Check them yourself before you share or publish the project."))
        if not s.checked:
            return Row(label, [tr("harmonify checked the HarmonyOS project and the AI's notes for secret values, but "
                                  "it knew none for this migration.")])
        knew = tr("the 1 secret value it knows" if s.checked == 1 else "the {n} secret values it knows").format(
            n=s.checked)
        return Row(label, [tr("harmonify checked the HarmonyOS project and the AI's notes for {knew} (passwords and "
                              "keys you gave harmonify or that it found in your project's settings): none found.")
                           .format(knew=knew)])
    in_project = any(not journal for *_, journal in s.found)
    lines = [tr("{file}, line {line}: {what}").format(file=tr(JOURNAL) if journal else f"`{file}`", line=line, what=what)
             for file, line, what, journal in s.found]
    actions = []
    if s.generated:
        folders = tr(", ").join(f"`{f}`" for f in s.build_folders)
        if in_project:
            lines.append(tr("Also in build output in {folders} (rebuilt from the code, so fixing the code fixes "
                            "these).").format(folders=folders))
        else:
            lines.append(tr("In build output left in the project: {folders}.").format(folders=folders))
            actions.append(tr("Delete those build folders before you share or publish the project."))
    if in_project:
        actions.append(tr("Remove the ones in the project before you share or publish it."))
    if any(journal for *_, journal in s.found):
        actions.append(tr("Delete those lines from {journal} before you share harmonify's migration folder.")
                       .format(journal=tr(JOURNAL)))
    if unread:
        lines += unread
        actions.append(tr("Check what couldn't be read yourself before you share or publish the project."))
    return Row(label, lines, "\n".join(actions))


WAITING_COUNT = ("{} features", "1 feature")
WAITING = {  # the blocked features that wait for someone (needs_you.WAITING): the row's label and what to do
    "agc": ("Set up in AppGallery Connect",
            "Do what each one asks in AppGallery Connect, following Huawei's guide where one is linked under it. "
            "Some need an application that Huawei reviews first. Then run `harmonify chat {name}`, have it work on "
            "everything still open, and say yes when it asks whether they are set up."),
    "account": ("A login, key or ID from you", None),
    "backend": ("Needs the original app's developer", "Each one needs a server only they have or can change.")}
GUIDE = "https://developer.huawei.com/consumer/{lang}/doc/harmonyos-guides/{page}"
# Huawei's guide for each kit or capability that a third-party app must turn on or apply for in AppGallery Connect,
# found by its name or its "not enabled" error code (each kit's error-code page). 9568289: an install refused a
# permission its profile lacks (bm-tool). Weather Service Kit is left out: it is open to system apps only. ASCII: a
# reason in Chinese puts no space around a code, and \b counts Chinese characters as word characters.
GUIDES = tuple((re.compile(marker, re.ASCII), guides) for marker, guides in (
    (r"\b1002600004\b|(?i:\bMap Kit\b)", (("Turn on Map Kit", "map-config-agc"),)),
    (r"(?i:\bIAP Kit\b)", (("Turn on IAP Kit", "iap-enable-in-app-purchases"),)),
    (r"(?i:\bembedded checkout\b)", (("Apply for the embedded checkout", "iap-apply-for-open-capabilities"),)),
    (r"\b1000900012\b|(?i:\bPush Kit\b)", (("Turn on Push Kit", "push-config-setting"),)),
    (r"(?i:\bscenario-(?:specific|based) messages?\b|\bin-app call messages?\b)",
     (("Apply for scenario-specific Push Kit messages", "push-apply-right"),)),
    (r"(?i:\bCall Service Kit\b|\bVoIP\b)", (("Set up Call Service Kit", "call-preparations"),)),
    (r"\b1003500005\b|(?i:\bLive View\b)", (("Apply for Live View Kit", "liveview-rights"),)),
    (r"\b(?:1001600003|1008100004|1002500003|1010060003)\b|(?i:\bAccount Kit\b)",
     (("Set up Account Kit", "account-client-id"),)),
    (r"\b(?:1001502014|1008100005)\b|(?i:\bAccount Kit\b)",
     (("Apply for Account Kit scopes", "account-config-permissions"),)),
    (r"\b1002000017\b|(?i:\bGame Service Kit\b)", (("Set up Game Service Kit", "gameservice-gameplayer-huawei"),)),
    (r"(?i:\bHealth Service Kit\b)", (("Apply for Health Service Kit", "health-apply"),)),
    (r"(?i:\bPayment Kit\b)", (("Turn on Payment Kit", "payment-config-agc"),)),
    (r"\b1020100000\b", (("Apply for identity verification", "payment-real-name-preparations"),)),
    (r"\b(?:1010800004|1012500004|1019100001)\b|(?i:\bDevice Security Kit\b|\bDeviceVerify\b|\bSafety ?Detect\b|\bDigital Shield\b)",
     (("Turn on Device Security Kit", "devicesecurity-deviceverify-activateservice"),)),
    (r"(?i:\bApp Linking\b)", (("Turn on App Linking", "applinking-enable-applinking"),)),
    # Cloud Foundation Kit by the service it names: the kit's name alone would link all three
    (r"(?i:\bCloud Functions?\b)", (("Turn on Cloud Functions", "cloudfoundation-enable-function"),)),
    (r"(?i:\bCloud ?DB\b)", (("Turn on Cloud DB", "cloudfoundation-enable-database"),)),
    (r"(?i:\bCloud Storage\b)", (("Turn on Cloud Storage", "cloudfoundation-enable-storage"),)),
    (r"\b1008500004\b|(?i:\bWear Engine\b)", (("Apply for Wear Engine Kit", "wearengine_apply"),)),
    (r"\b1028300004\b|(?i:\bAOD Navigation\b)", (("Apply for AOD Navigation Kit", "aodnavigation-preparations"),)),
    (r"\b1000101101\b|(?i:\bIntents Kit\b)", (("Apply for Intents Kit", "intents-access-flow"),)),
    (r"(?i:\block[- ]screen (?:widget|form|card)s?\b)",
     (("Apply for lock screen widgets", "arkts-ui-lockscreen-form-development"),)),
    (r"(?i:\btransparent (?:widget|form|card)s?\b)",
     (("Apply for transparent widgets", "arkts-ui-transparent-backplate-form-development"),)),
    (r"(?i:\bstandby(?: screen)? (?:widget|form|card)s?\b)",
     (("Apply for standby screen widgets", "arkui-ui-standby-form-development"),)),
    (r"(?i:\bagent-powered reminders?\b|\breminderAgentManager\b)",
     (("Apply for agent-powered reminders", "agent-powered-reminder"),)),
    (r"(?i:\bpriority notifications?\b)",
     (("Apply for priority notifications", "priority-notification-permission-guidelines"),)),
    (r"(?i:\bSmart ?Fill\b)", (("Apply for SmartFill", "scenario-fusion-introduction-to-smart-fill"),)),
    (r"(?i:\bgame launch acceleration\b|\bsecond-level game launch\b)",
     (("Apply for game launch acceleration", "graphics-accelerate-launch-prepare"),)),
    (r"\b1016600001\b|(?i:\basset download\b)", (("Apply for asset download", "graphics-accelerate-assetdownload-release"),)),
    # requested by email, for a released app only
    (r"\b1006800010\b|(?i:\b(?:alternat(?:e|ive)|dynamic)[- ](?:launcher |app )?icons?\b|\bicon[- ]management\b)",
     (("Apply for dynamic app icons", "appgallery-appinfo-manage"),)),
    (r"\b9568289\b|\b(?:READ|WRITE)_[A-Z_]+\b|ohos\.permission\.",
     (("Check which use cases qualify", "restricted-permissions"),
      ("Request the permission", "declare-permissions-in-acl")))))


def _guides(texts: list[str]) -> list[tuple[str, str]]:
    """The guides `texts` ask for, each once, in GUIDES' order: (label, URL), both in the page's language."""
    lang = "cn" if LANG.get() == "zh" else "en"
    return [(tr(label), GUIDE.format(lang=lang, page=page))
            for marker, guides in GUIDES if any(marker.search(text) for text in texts) for label, page in guides]


def _waiting_rows(m: Migration) -> list[Row]:
    """The blocked features that wait for someone (needs_you.waiting), a to-do list per category: what each waits
    for in the AI's words, how many features, and why."""
    rows = []
    for category, parts in needs_you.waiting(m).items():
        label, action = WAITING[category]
        # masked before its case changes: the page's mask matches a secret exactly
        items = [(ai_text(name or why), str(n),
                  (lambda w: w[:1].upper() + w[1:])(masking.active().text(ai_text(why))) if name else "",
                  [(ai_text(feature), ai_text(own) if name and own != why else "") for feature, own in waits],
                  # read before ai_text: a translation can drop the code or the kit's name
                  _guides([name, *(own for _, own in waits)]) if category == "agc" else [])
                 for name, n, why, waits in parts]
        rows.append(Row(tr(label), [], tr(action).format(name=m.name) if action else None, parts=items,
                        count=_form(WAITING_COUNT, sum(n for _, n, *_ in parts))))
    return rows


def _needs_you_rows(m: Migration) -> list[Row]:
    """The AI's `## Needs you` list in JOURNAL.md, and the features behind a login it couldn't check when no test
    account was given (the end screen's block)."""
    rows = []
    items, more = needs_you.from_journal(m.work, width=REPORT_WIDTH)
    project = finish.project_dir(m).name
    if items:
        rows.append(Row(tr("What the AI says you must add"),
                        [*(customer_paths(ai_text(i), project) for i in items),
                         *([tr("and {n} more (see `harmonify-data/work/JOURNAL.md`)").format(n=more)] if more else [])],
                        tr('Search the project for "harmonify: needs you" to find each place in the code.'),
                        ai=len(items), guides=[_guides([i]) for i in items], count=str(len(items) + more)))
    answers = _record(m).get("answers")
    given = isinstance(answers, dict) and answers.get("test_account") == "given"
    if not given and (n := needs_you.login_gated(m)):
        rows.append(Row(tr("Behind a login"), [tr("1 feature behind a login wasn't checked: no test account was given."
                                                  if n == 1 else "{n} features behind a login weren't checked: no test "
                                                  "account was given.").format(n=n)]))
    return rows


def _backend(m: Migration) -> Backend:
    """The migration's AI tool, as its record names it (Claude Code when it names none)."""
    return ai.of(_record(m))


def _run_backend(own: Backend, run: dict | None) -> Backend:
    """The AI a run-start names, as that run used it: Claude when it names none (as ai.of reads a record),, a custom service with its own address and model, the migration's own backend when it is that one or
    when there is no run-start (None)."""
    if run is None:
        return own
    name = run["ai"] if isinstance(run.get("ai"), str) and run.get("ai") else "claude"
    b = ai.of({"run": {"ai": name, "custom": run["custom"], "model": run.get("model") or ""}}) \
        if name == "custom" and isinstance(run.get("custom"), dict) else own if name == own.name else ai.get(name)
    return own if (b.name, b.provider) == (own.name, own.provider) else b


def _stream_runs(m: Migration) -> dict[str, dict]:
    """Each session's run-start, by its stream's file name: the run before the first record naming the stream (its
    session-start, else its end; a round record from before records named streams names its number). A stream no
    record names, or named before any run-start, is not in it."""
    runs: dict[str, dict] = {}
    start = None
    for r in _records(m):
        if r.get("type") == "run-start":
            start = r
            continue
        stream = r["stream"] if isinstance(r.get("stream"), str) else \
            f"{r['n']}.jsonl" if r.get("type") == "round" and isinstance(r.get("n"), int) else None
        if start is not None and stream:
            runs.setdefault(stream, start)
    return runs


def _on_codex(own: Backend, s: _Stream, run: dict | None) -> bool:
    """A session ran on Codex: its stream says so, or names no tool (stopped before its first event) and its run's AI
    is Codex's."""
    return s.codex or (not (s.cwd or s.cc_versions or s.init_models or s.results) and _run_backend(own, run).tool == "Codex")


def _backends(m: Migration) -> list[tuple[Backend, datetime | None]]:
    """Every AI the migration's runs used, in the order they first ran, each with that first run's start: one unless
    --ai switched it. Two custom services are two."""
    own, first = _backend(m), {}
    for r in _read(m):
        if r.get("type") == "run-start":
            b = _run_backend(own, r)
            first.setdefault((b.name, b.provider), (b, _time(r.get("t"))))
    return list(first.values()) or [(own, None)]


def own_service(m: Migration) -> tuple[str, bool] | None:
    """For a migration with rounds on the customer's own AI service: its host, and whether its model read harmonify's
    test picture (False: the customer accepted one that didn't); None when every round ran on Claude or GPT."""
    b = next((b for b, _ in _backends(m) if b.name == "custom"), None)
    return (b.provider, b.service.images) if b is not None else None  # type: ignore[attr-defined]


def resources(m: Migration) -> list[tuple[str, int, int, int, int]] | None:
    """Per kind of the source's own resources: (kind, the original uses, the migrated app uses, closed with a
    reason, open). None for a migration harmonify converted none for, or one it can't read now."""
    from harmonify.agent.hmfy import resources as r

    record = _record(m)
    if "resources" not in record:
        return None
    try:
        which = r.scope(m.work / "source", record)
        left, _, _ = r.lines(m.work / "source", finish.project_dir(m), which, r.closed_lines(features.load(m.data)))
        every = r.read(m.work / "source", which)
    except (OSError, SystemExit, ValueError):
        return None
    rows = []
    for kind in r.KINDS:
        total = sum(1 for k in every.used if k[0] == kind and k in every.all)
        mine = [x for x in left if x.kind == kind]
        shut = sum(bool(x.closed) for x in mine)
        if total:
            rows.append((kind, total, total - len(mine), shut, len(mine) - shut))
    return rows


def _record(m: Migration) -> dict:
    try:
        record = json.loads(m.record_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _withheld_row(m: Migration) -> Row | None:
    """"Files kept out of the AI's copy": each file and replaced name, the service settings answer, what stays open."""
    record = _record(m)
    w = record.get("withheld") if isinstance(record.get("withheld"), dict) else {}
    files = [str(f) for f in w.get("files") or []]
    replaced = [(str(r[0]), [str(n) for n in r[1]]) for r in w.get("replaced") or []
                if isinstance(r, list) and len(r) == 2 and isinstance(r[1], list)]
    if not (files or replaced):
        return None
    lines = files[:]
    if isinstance(w.get("count"), int) and w["count"] > len(files):
        lines.append(tr("and {n} more").format(n=w['count'] - len(files)))
    lines += [tr("{path}: {names} (values replaced)").format(path=path, names=", ".join(names))
              for path, names in replaced]
    answers = record.get("answers") if isinstance(record.get("answers"), dict) else {}
    if "service_configs" in answers:
        lines.append(tr("You let the AI read the service settings files" if answers["service_configs"] == "allowed"
                        else "You didn't let the AI read the service settings files"))
    return Row(tr("Files kept out of the AI's copy"), lines, tr(KEPT_OUT), folded=True)


def _account_row(m: Migration) -> Row | None:
    """"Test account", only when one was given (without one, `_needs_you_rows` counts the features behind a login):
    whether the AI had it typed and where, and what each account given is for and its server."""
    given = secrets.test_accounts(_record(m))
    if not given:
        return None
    typed = sum(1 for r in _read(m) if r.get("type") == "account" and r.get("ok") is True)
    one = len(given) == 1
    if one:
        about = ([tr("What you gave it for: {label}").format(label=given[0]["label"])] if given[0]["label"] else []) \
            + ([tr("The server you gave for it: {server}").format(server=given[0]["server"])] if given[0]["server"]
               else [])
    else:
        about = [f"{n}. " + (a["label"] or tr("no use given"))
                 + (tr(", server {server}").format(server=a["server"]) if a["server"] else "")
                 for n, a in enumerate(given, 1)]
    if not typed:
        return Row(tr("Test account"), [tr("You gave a test account; the AI never had it typed.") if one else
                                        tr("You gave {n} test accounts; the AI never had one typed.")
                                        .format(n=len(given)), *about])
    into = tr(", ").join(tr("{app} on {device}").format(app=app, device=device) if app else device
                         for device, app in secrets.where_typed(m, LANG.get(), deleted=True))
    typed_line = tr("You gave a test account. The AI had harmonify type it {n} times, into: {into}.") if one else \
        tr("You gave {k} test accounts. The AI had harmonify type them {n} times, into: {into}.")
    return Row(tr("Test account"), [typed_line.format(k=len(given), n=typed, into=into), *about],
               tr("Change its password now: the AI may have seen it on the screens or in the phone logs, and the apps "
                  "may still be logged in.") if len(given) == 1 else
               tr("Change their passwords now: the AI may have seen them on the screens or in the phone logs, and the "
                  "apps may still be logged in."))


IMAGES = (".png", ".jpg", ".jpeg", ".webp")


@once
def _du(p: Path, images: bool = False) -> tuple[int, int] | None:
    """(files, bytes) under `p`, sizes from lstat: a link is never followed. None when `p` isn't a real folder.
    `images`: only image files count as files (the agent also keeps text files among its screenshots)."""
    if is_link(p) or not p.is_dir():
        return None
    files = size = 0
    for root, dirs, names in os.walk(p):  # followlinks=False
        dirs[:] = [d for d in dirs if not is_link(os.path.join(root, d))]  # os.walk enters a junction
        for name in names:  # a link to a folder is in dirs and not walked
            try:
                size += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
            files += not images or name.lower().endswith(IMAGES)
    return files, size


def _size(b: int) -> str:
    if b >= 1e9:
        return f"{b / 1e9:.1f}\u00a0GB"
    if b >= 1e6:
        return f"{b / 1e6:.0f}\u00a0MB"
    return "0\u00a0KB" if not b else tr("under 1\u00a0KB") if b < 1000 else f"{round(b / 1e3)}\u00a0KB"


SENT = [
    "Any file in the AI's copy of your project that the AI opened (files that hold keys were kept out of it: see Files "
    "kept out of the AI's copy)",
    "Any keys written directly in your source code weren't removed, so they were sent with the code.",
    "The AI's notes and the migrated code",
    "Phone screenshots and screen text from both phones, logs from the HarmonyOS phone, and the list of apps on the "
    "HarmonyOS phone",
    "Build output",
    "File and folder names the AI listed",
    "The output of the commands the AI ran, including what it read in the HarmonyOS tools harmonify installed. A "
    "command can read any file this computer lets it read.",  # BELOW joins it when outside paths follow
]
SENT_IPHONE_SCREENS = ("Screenshots and screen text from your iPhone and the HarmonyOS phone, logs from the HarmonyOS "
                       "phone, and the list of apps on the HarmonyOS phone")
SENT_IOS_SCREENS = ("Screenshots and screen text from the iOS Simulator and the HarmonyOS phone, logs from the HarmonyOS "
                    "phone, and the list of apps on the HarmonyOS phone")  # for an iOS original
BELOW = "; the lines below name only the files outside the AI's copy that harmonify can tell it read."
KEPT = ("Your project as the migration started, with its key and settings files, {size}: deleted when the migration is "
        "done",
        "The AI's copy of your source code, {size}",
        "{n} and {k} of screen text and phone logs, {size}",
        "A copy of the original app (APK), {size}",
        "The AI's records of each round and of the feature list, {size}",
        "Codex's logs and settings for this migration, {size}",
        "Other harmonify files (the feature list, the AI's notes, logs, settings and build copies), {size}")
KEPT_EARLY = "The AI's records of its sessions, {size}"  # KEPT[4]'s and KEPT[6]'s forms before round 1
KEPT_OTHER_EARLY = "Other harmonify files (logs, settings, build copies and the HarmonyOS project), {size}"
ORIGINAL_TRAFFIC = "The original app talks to its own servers"  # before round 1 no other app ran
KEPT_ACTIONS_EARLY = "Don't share this folder as it is: it holds your source code and files that may hold keys."
KEPT_IOS_APP = "A copy of the original app (app), {size}"  # KEPT[3] for an iOS original: a .app folder, no APK
CODEX_WORKING = "Codex's logs and working state for this migration, {size}"
EMULATOR = "Android emulator, harmonify's own"
CODEX_OWN = ("log", "proxy.env")  # what harmonify keeps in Codex's folders once a session ended
KEPT_ACTIONS = ("Don't share this folder as it is: it holds your source code, files that may hold keys, and what was "
                "on the phones' screens.\n"
                "The HarmonyOS app is `{project}`. Copy it elsewhere before you delete this migration.")


def _with_outside(sent: list[str], outside: list[str]) -> list[str]:
    if not outside:
        return sent
    lines = [*sent[:-1], sent[-1].removesuffix(tr(".")) + tr(BELOW), tr(OUTSIDE), *outside[:OUTSIDE_SHOWN]]
    if len(outside) > OUTSIDE_SHOWN:
        lines.append(tr("and {n} more").format(n=len(outside) - OUTSIDE_SHOWN))
    return lines


def data_rows(m: Migration, uses: ToolUse) -> list[Row]:
    sent = list(SENT)
    on_ios = ios(m)
    on_iphone = iphone(m)
    early = before_rounds(m)  # no round yet, so no notes, no migrated code and nothing from a phone's screen
    if early:
        sent = [s for s in sent if s not in (SENT[2], SENT[3])]
    elif on_ios:  # the original ran in harmonify's own iOS Simulator, not on a second phone; or on the user's iPhone
        sent[sent.index(SENT[3])] = SENT_IPHONE_SCREENS if on_iphone else SENT_IOS_SCREENS
    sent = [tr(s) for s in sent]
    used = _backends(m)
    if early:  # only an AI a session ran on was sent anything: a run may switch AI and stop before its first one
        own = _backend(m)
        ran = {(b.name, b.provider) for b in (_run_backend(own, run) for run in _stream_runs(m).values())}
        used = [u for u in used if (u[0].name, u[0].provider) in ran] or used
    # each AI's row names the files its own rounds read; an AI with no row of its own (no run-start yet) the last
    rows_of = {(b.name, b.provider) for b, _ in used}
    last = (used[-1][0].name, used[-1][0].provider)
    read_by = {k: v for k, v in uses.outside_by.items() if k in rows_of}
    if orphan := {p for k, v in uses.outside_by.items() if k not in rows_of for p in v}:
        read_by[last] = sorted(orphan.union(read_by.get(last, [])))
    rows = []
    for each, start in used:  # one row per AI the runs used: --ai may have switched it
        # the settings folder's record, only when it is the agreement that AI's first run started under
        agreed_line = []
        if (agreed := consent.status(each.consent_id)) and (t := _time(agreed[2])) and start and t <= start:
            agreed_line = [tr("You agreed to what is sent to {provider} on {day}.").format(provider=each.provider,
                                                                                          day=day(t))]
        rows.append(Row(tr("Sent to {provider} ({model})").format(
            provider=each.provider, model={'gpt': 'GPT', 'claude': 'Claude'}.get(each.name) or each.service.model),  # type: ignore[attr-defined]
            _with_outside(sent, read_by.get((each.name, each.provider), [])) + agreed_line))
    if early and (row := _withheld_row(m)):  # the Sent row points at it, and the short report has no setup section
        rows.append(Row(row.label, row.lines))

    searches = []
    # each company whose AI's rounds searched (one total, without rounds to place them, under the last AI's)
    for provider, n in (uses.searches_by or ({used[-1][0].provider: uses.web_searches} if uses.web_searches else {})).items():
        searches.append(tr("Web searches through {provider} and its search partner: {n}").format(provider=provider, n=n))
    if fetched := sum(uses.fetch_hosts.values()):
        hosts = ", ".join(f"{h} {c}" for h, c in uses.fetch_hosts.items())
        searches.append(tr("Web pages fetched: {n} ({hosts})").format(n=fetched, hosts=hosts))
    if uses.hulistmi:
        searches.append(tr("HarmonyOS documentation searches (hulistmi, a third-party service run on Cloudflare): "
                           "{n}; the AI's search words were sent to it").format(n=uses.hulistmi))
    if searches:
        rows.append(Row(tr("Searches and documentation"), searches))

    info = run_info(m)
    phones = info.phones
    if early:  # only the original app can have run, each where its own install went through
        phones = _installed_on(m)
    from harmonify.android.build import ORIGINAL_APK

    # harmonify starts its emulator to install the saved original app, before any install is recorded
    booted = not early or bool(phones) or early == "built" and (m.records / ORIGINAL_APK).is_file()
    devices = [
        *([tr("The Android emulator talks to Google's services")] if tr(EMULATOR) in info.phones and booted else []),
        *([tr(ORIGINAL_TRAFFIC)] if early and phones else []),
        *([] if early else [tr("The apps in the iOS Simulator and on the HarmonyOS phone talk to their own servers"
                               if on_ios and not on_iphone else "The apps on both phones talk to their own servers")])]
    rows.append(Row(tr("Other traffic"), [
        *(tr("{tool}'s own usage data and error reports go to {provider}").format(tool=each.tool, provider=each.provider)
          for each, _ in used), *devices]))

    project = finish.project_dir(m)
    rows.append(Row(tr("Kept on this computer"), [*_kept(m, None if early else project),
                                                  tr("In `{folder}`").format(folder=m.folder)],
                    tr(KEPT_ACTIONS_EARLY) if early else
                    tr(KEPT_ACTIONS).format(project=project.relative_to(m.folder).as_posix())))
    if (row := _secrets_row(m)) and not row.action:  # a clean scan
        rows.append(row)

    if phones:
        rows.append(Row(tr("Phones used"), phones))
    if row := _phone_settings_row(m):
        rows.append(row)
    if row := _replaced_row(m):
        rows.append(row)
    return rows


def _installed_on(m: Migration) -> list[str]:
    """The devices the original app was installed on, each by its own successful `original-app` record."""
    out: list[str] = []
    for r in _read(m):
        if r.get("type") != "original-app" or r.get("installed") is not True:
            continue
        if r.get("simulator") is True:
            _add(out, tr("iOS Simulator, harmonify's own"))
        elif r.get("iphone") is True:
            _add(out, tr("Your iPhone, ID ending {end}").format(end=_serial_end(r.get("device"))))
        elif r.get("device") == "emulator":
            _add(out, tr(EMULATOR))
        elif isinstance(r.get("device"), str) and r["device"]:
            _add(out, tr("Android phone, serial ending {end}").format(end=_serial_end(r["device"])))
    return out


def _kept(m: Migration, project: Path | None) -> list[str]:
    """What harmonify-data/ holds, sizes from lstat: each labelled part whose folder exists inside it (a part reached
    through a link to elsewhere isn't counted), then every other file in one line, the AI tool's temp folder among them.
    The migrated project, before the finish moves it out, is named by the row's action instead; `project` is None
    before round 1, when it is still as harmonify made it and among the other files."""
    data = Path(os.path.realpath(m.data))

    def ours(p: Path) -> bool:
        return Path(os.path.realpath(p)).is_relative_to(data)

    def du(p: Path, images: bool = False) -> tuple[int, int] | None:
        return _du(p, images) if ours(p) else None

    shots, state = m.work / "screenshots", m.work / ".harmonify"
    images, every, more, temp = du(shots, images=True), du(shots), du(state), du(state / "tmp")
    if more and temp:  # only the temp folder left: no line for it
        more = (more[0] - temp[0], more[1] - temp[1]) if more[0] > temp[0] else None
    folders = [d for d in (m.data / "codex", m.data / codex.INVENTORY_STATE) if du(d)]
    apk_path = m.records / agent_loop.ORIGINAL_APK
    try:
        apk = os.lstat(apk_path)
        apk_size = apk.st_size if stat.S_ISREG(apk.st_mode) and ours(apk_path) else None
    except OSError:
        apk_size = None
    from harmonify.android.build import ORIGINAL_APP

    kept_app = KEPT[3]
    if apk_size is not None and (parts := du(m.records / agent_loop.ORIGINAL_PARTS)):  # a split set's
        apk_size += parts[1]
    if apk_size is None and (app := du(m.records / ORIGINAL_APP)):  # an iOS original: a folder
        apk_size, kept_app = app[1], KEPT_IOS_APP
    parts: list[tuple[str, int]] = []
    if d := du(m.original):
        parts.append((KEPT[0], d[1]))
    if d := du(m.work / "source"):
        parts.append((KEPT[1], d[1]))
    if images or more:
        n = images[0] if images else 0
        k = (every[0] - n if every else 0) + (more[0] if more else 0)
    if (images or more) and (project or n or k):  # before round 1 the empty folder has no line
        parts.append((tr(KEPT[2]).replace("{n}", count(n, "phone screenshot")).replace("{k}", count(k, "file")),
                      (every[1] if every else 0) + (more[1] if more else 0)))
    if apk_size is not None:
        parts.append((kept_app, apk_size))
    if d := du(m.sessions):
        parts.append((KEPT[4] if project else KEPT_EARLY, d[1]))
    if folders:  # names only: nothing in Codex's folders is opened
        working = any(name not in CODEX_OWN for d in folders for name in _names(d))
        parts.append((CODEX_WORKING if working else KEPT[5], sum((du(d) or (0, 0))[1] for d in folders)))
    inside = du(project) if project else None
    rest = (_du(m.data) or (0, 0))[1] - sum(size for _, size in parts) - (inside[1] if inside else 0)
    if rest > 0:
        parts.append((KEPT[6] if project else KEPT_OTHER_EARLY, rest))
    return [tr(line).replace("{size}", _size(size)) for line, size in parts]


def _names(folder: Path) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            return [e.name for e in entries]
    except OSError:
        return []


def _replaced_row(m: Migration) -> Row | None:
    """"Replaced on the phones": each app harmonify didn't install that it replaced, as the user allowed or, `auto`,
    without asking on a confirmed migration phone (`replace` records)."""
    lines = []
    for r in _read(m):
        if r.get("type") == "replace" and r.get("kind") in ("harmonyos", "android"):
            kind = "HarmonyOS" if r["kind"] == "harmonyos" else "Android"
            t = _time(r.get("t"))
            lines.append(tr("{app} on the {kind} phone, serial ending {end}").format(
                app=r.get('app'), kind=kind, end=_serial_end(r.get('serial')))
                         + (f"{tr(', ')}{when(t)}" if t else "")
                         + tr(" (a migration phone: replaced without asking)." if r.get("auto") else
                              " (you allowed it)."))
    return Row(tr("Replaced on the phones"), lines) if lines else None


def _phone_settings_row(m: Migration) -> Row | None:
    """"Phone settings harmonify changed": the screens kept on (`phone-setting` records), and when each was set back."""
    on: dict[tuple[str, str], str] = {}
    back: dict[tuple[str, str], datetime | None] = {}
    for r in _read(m):
        if r.get("type") != "phone-setting" or r.get("kind") not in ("harmonyos", "android"):
            continue
        key = (str(r["kind"]), str(r.get("serial")))
        if r.get("change") == "on":
            kind = "HarmonyOS" if key[0] == "harmonyos" else "Android"
            on[key] = tr("the {kind} phone, serial ending {end}").format(kind=kind, end=_serial_end(key[1]))
            back.pop(key, None)  # on again in a later run: set back only if that run did
        elif r.get("change") == "restored" and key in on:
            back[key] = _time(r.get("t"))
    if not on:
        return None
    line = tr("Kept the screen on: {phones}.").format(phones=tr("; ").join(on.values()))
    if times := [t for t in back.values() if t is not None]:
        line += tr(" Set back on {day} at {time}.").format(day=day(max(times)), time=f"{_local(max(times)):%H:%M}")
    if later := [name for key, name in on.items() if key not in back]:
        line += tr(" (Not set back yet: {phones}; harmonify does it at the next start with the phone connected.)") \
            .format(phones=_and(later))
    return Row(tr("Phone settings harmonify changed"), [line])


CAPABILITIES = {"aps-environment": "push notifications", "com.apple.developer.icloud": "iCloud",
                "com.apple.developer.ubiquity": "iCloud", "com.apple.developer.healthkit": "Health",
                "com.apple.developer.homekit": "Home", "com.apple.developer.in-app-payments": "Apple Pay",
                "com.apple.developer.applesignin": "Sign in with Apple",
                "com.apple.developer.associated-domains": "links that open the app",
                "com.apple.developer.siri": "Siri", "com.apple.developer.networking.wifi-info": "Wi-Fi details",
                "keychain-access-groups": "keychain sharing"}


def _capability(key: str) -> str:
    """An entitlement in plain words (the key's longest known start); the key itself when none is known."""
    return tr(next((v for k, v in sorted(CAPABILITIES.items(), key=lambda kv: -len(kv[0])) if key.startswith(k)), key))


def _iphone_limits(started: dict, ended: dict | None, compared: bool = True) -> list[str]:
    """What signing the original with the customer's team left out, and whether its end cleared the iPhone.
    `compared` False, before round 1: the AI compared nothing yet, so only the latter."""
    out = []
    dropped = list(dict.fromkeys(_capability(k) for k in started.get("dropped") or [] if isinstance(k, str))) \
        if compared else []
    if dropped:
        out.append(tr("On your iPhone, harmonify signed the original app without {what}, so the AI couldn't compare "
                      "them.").format(what=_and(dropped)))
    if extensions := [str(x) for x in started.get("extensions") or [] if compared]:
        out.append(tr("The original app's extensions ({names}) were left out on your iPhone, so the AI couldn't compare "
                      "them.").format(names=_and(extensions)))
    if ended is not None and ended.get("wiped") is True and ended.get("removed") is True:
        out.append(tr("What the original app saved on your iPhone was deleted at the end with the app and its keychain "
                      "items. harmonify's own small app stays on the iPhone, so it keeps trusting your developer team."))
    else:
        out.append(tr("What the original app saved on your iPhone isn't deleted yet. harmonify deletes it at the next "
                      "start with the iPhone plugged in."))
    return out


def limits(m: Migration) -> list[str]:
    see = tr(" (see Features above)") if features_row(m) else ""
    out = [tr("The feature counts in this report are the AI's own results; nothing else has confirmed them{see}. The "
              "AI's notes are in harmonify-data/work/JOURNAL.md.").format(see=see),
           tr("The AI's words are shown as plain text, with folder names changed to the ones on your computer and the "
              "secret values harmonify knows masked."),
           tr("Phone screenshots can't be checked for secrets or masked.")]
    early = before_rounds(m)
    if early:  # no feature was counted and no screenshot taken yet
        out = out[1:2]
    try:
        record = json.loads(m.record_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    on_ios = isinstance(record, dict) and record.get("source_platform") == "ios"  # from the one read above
    runs = _read(m)
    starts = [i for i, r in enumerate(runs) if r.get("type") == "run-start"]
    last = next((r for r in reversed(runs[starts[-1]:] if starts else []) if r.get("type") == "original-app"), None)
    if last is not None and last.get("iphone") is True:
        after = runs[len(runs) - 1 - next(i for i, r in enumerate(reversed(runs)) if r is last):]
        out += _iphone_limits(last, next((r for r in after if r.get("type") == "original-removed"), None), not early)
    elif last is not None and last.get("clean") is False and not early:
        out.append(tr("The original app was installed over a copy already on the Android phone, and that copy's data "
                      "was kept, so the AI compared with an app that didn't start as new."))
    if last is not None:  # the last run's last install of the original app
        source_only = last.get("installed") is False
    else:  # none: the record says (null: a phone that may have it, nothing known)
        source_only = isinstance(record, dict) and record.get("source_apk") is False
    built = record.get("android_build") if isinstance(record, dict) else None
    if isinstance(built, dict) and built.get("outcome") == "built":
        out.append(tr("Built by harmonify from your project (debug, {variant})").format(
            variant=built.get('variant') or '?'))
    elif isinstance(built, dict) and built.get("outcome") == "source-only":
        from harmonify import messages
        from harmonify.android.build import why_text

        params = {"host": built.get("host") or "?", "id": built.get("licence") or "?", "text": built.get("text") or "?",
                  "parts": built.get("parts") or (), "apk": built.get("apk"), "tool": built.get("tool") or "?"}
        why = why_text(str(built.get("why")), params, LANG.get(), ios=on_ios) if messages.has(
            f"fallback.why.{built.get('why')}") else str(built.get("why") or "?")
        # before round 1 nothing was compared yet
        out.append(tr("Not built: {why}." if early else
                      "Not built: {why}. The migration was compared with the source code only.").format(why=why))
        if built.get("error"):  # the build's error lines, masked when the build ran
            out.append(tr("{tool}'s error: ").format(tool="Xcode" if on_ios else "Gradle") + str(built["error"])[:2000])
        return out
    if source_only and not early:  # before round 1 the AI compared nothing yet
        from harmonify.ios.build import ios_kind

        out.append(tr("The AI compared the migrated app with the source code only: the original app wasn't installed "
                      "on your iPhone." if on_ios and isinstance(record, dict) and ios_kind(record) == "iphone" else
                      "The AI compared the migrated app with the source code only: the original app wasn't installed "
                      "in the iOS Simulator." if on_ios else "The AI compared the migrated app with the source code "
                      "only: no APK of the original app was installed."))
    return out


def build_fix_changes(m: Migration) -> tuple[list[tuple[str, int, int]], str]:
    """The build-fix agent's changes: (file, lines added, lines removed) from the record, and the masked
    diff of records/build-fix-changes.diff; ([], "") when it changed nothing."""
    try:
        built = json.loads(m.record_file.read_text(encoding="utf-8")).get("android_build")
    except (OSError, ValueError, AttributeError):
        return [], ""
    rows = [(str(c[0]), int(c[1]), int(c[2])) for c in (built.get("changes") or [] if isinstance(built, dict) else [])
            if isinstance(c, list) and len(c) == 3]
    if not rows:
        return [], ""
    try:
        diff = (m.records / "build-fix-changes.diff").read_text(encoding="utf-8", errors="replace")[:1_100_000]
    except OSError:
        diff = ""
    return rows, diff
