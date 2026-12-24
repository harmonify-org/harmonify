"""What the live migration screen shows about a run: "Now" and the list of what was done before it, from the
session's tool uses and harmonify's own steps, never from the agent's words; the feature list's rows and counts; and
the run's `State`, which harmonify migrate and the loop set and the screen only reads."""

from __future__ import annotations

import contextlib
import math
import os
import re
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

from harmonify import config, masking, terminal
from harmonify.android import withhold
from harmonify.android.project import _read  # non-blocking, regular files only: a FIFO can't hang the screen
from harmonify.migration import estimate, features, records, tokens
from harmonify.migration.layout import Migration
from harmonify.migration.stream import Steady, StreamLog
from harmonify.agent.hmfy.settings import DEVICE
from harmonify.system import host
from harmonify.ai import codex
from harmonify.ai.backend import Backend, Ended, Started, ToolResult, ToolUse
from harmonify.ai.claude_code import ClaudeCode
from harmonify.system import power

# hmfy commands -> the now.* key; the phone's screen commands are "comparing" or "checking"
HMFY = {"build": "building", "install": "installing", "fresh": "installing", "launch": "installing", "log": "log",
        "features": "notes", "feature": "notes", "verdict": "notes",
        "cp": "writing", "mv": "writing", "rm": "writing", "files": "reading", "grep": "reading",
        "strings": "reading", "resources": "reading", "resource": "notes"}
# now.* key -> the status line's word for the AI's tool use that runs (screen.ai.*); any other key: "working"
WORDS = {"reading": "exploring", "reading_ios": "exploring", "looking_up": "exploring", "original": "exploring",
         "build_fix_read": "exploring", "writing": "coding", "build_fix_edit": "coding", "building": "building",
         "build_fix_build": "building", "installing": "testing", "comparing": "testing", "checking": "testing",
         "log": "testing", "notes": "planning"}
# every HarmonyOS phone command but those above and the file ones, so a new command can't be missed
SCREEN = {c for c in DEVICE if not c.startswith("src-")} - HMFY.keys() - {"put-file", "get-file", "rm-folder"}
COMPARING = 120  # seconds after a src-* command in which a phone screen command counts as comparing
# shortcut: misses PowerShell's HMFY, hmfy.exe and $x=hmfy ui (2 of 5,592 real commands); widen when one matters
CALL = re.compile(r"(?:^|[\s;&|(`])(?:\S*/)?hmfy\s+([\w-]+)")
STEPS = ("checked", "copied", "original", "migrating", "final", "report")
RECOUNT = 10  # seconds between two readings of the list for the feature counts
BATTERY = 60  # seconds between two readings of the battery
# JOURNAL.md's `## Needs you` section: the AI's list for the user, never feature lines. Linear patterns: an
# AI-written heading followed by a long run of spaces can't make them backtrack
NEEDS_YOU = re.compile(r" {0,3}#{1,6}\s+needs you[\s#:]*$", re.IGNORECASE)
HEADING = re.compile(r" {0,3}#{1,6}(?:\s|$)")
ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")
HISTORY = 200  # the actions kept for the Activity list
GROWN = 720  # token readings kept for the whole run's graph, a minute apart, then thinned
PHONE, ORIGINAL = "@phone", "@original"  # an action's place the screen names itself, from harmonify's own facts
# the tools whose path is a field naming one file (a search's path or pattern is a query: no place)
FILES = ("Edit", "Write", "MultiEdit", "file_change", "Read")
SAMPLES = 150  # token readings kept for the rate (one each RECOUNT seconds: 25 minutes)
PAGES = ("run", "time", "tokens")


@dataclass
class Entry:
    """One line of the Activity list: a now.* key, when it last happened (wall clock), where (a path under source/
    or migrated/; PHONE or ORIGINAL with ":" and the device as it was then; or ""), and how many times in a row."""
    at: float
    key: str
    place: str = ""
    times: int = 1


class Activity:
    """"Now", a now.* key ("" before anything happened). The session's stream copy feeds it a line at a time, read
    through the run's backend (Claude Code's by default); the loop sets harmonify's own steps. The newest matching
    tool use wins; paths are judged relative to the session's folder (`work`)."""

    def __init__(self, work: Path, sdk: Path | None, backend: Backend | None = None):
        self.work, self.sdk = os.path.normpath(work), sdk and os.path.normpath(sdk)
        self.backend = backend or ClaudeCode()
        self.now = ""
        self._source = -math.inf  # when the agent last used a src-* command (monotonic)
        self.fix = False  # the build-fix agent's session: its own three words
        self.history: deque[Entry] = deque(maxlen=HISTORY)
        self._open: dict[str, str] = {}  # the tool uses without a result yet: their now.* keys, the newest last
        self._newest = ""  # the newest action's tool use
        self.withheld: frozenset[str] = frozenset()  # the project's files harmonify kept from the AI, by their paths
        self.all_withheld = True  # False: the record holds only some of them, so no source file's name is shown
        self._own = False  # the newest action is harmonify's own step: in progress until the next one
        # the run's devices as harmonify knows them now: (where the original runs, the HarmonyOS phone's serial)
        self.devices: Callable[[], tuple[str, str]] = lambda: ("", "")

    def _fix_key(self, use: ToolUse) -> str:
        if re.search(r"harmonify-build\s+(?:build|wait)\b", use.command):
            return "build_fix_build"
        return "build_fix_edit" if use.name in ("Edit", "Write", "MultiEdit", "file_change") else "build_fix_read"

    def set(self, key: str) -> None:
        """harmonify's own step: no command of the AI's runs (a session harmonify ended itself said no end)."""
        self.now, self._open, self._own = key, {}, True
        self._note(key, "")

    def over(self) -> None:
        """The session ended, whatever its stream said last: none of its commands runs."""
        self._open = {}

    def idle(self) -> None:
        """harmonify's own step is over and none follows: nothing is in progress (it waits for the customer)."""
        self._own = False

    def busy(self) -> bool:
        """The newest action is still in progress: a command of the AI's without its result yet, or harmonify's own
        step."""
        return self._own or self._newest in self._open

    def word(self) -> str:
        """The status line's word for the newest tool use still running ("working" for none or another)."""
        keys = list(self._open.values())  # a copy: the stream's thread changes it
        return WORDS.get(keys[-1], "working") if keys else "working"

    def feed(self, line: str) -> None:
        for ev in self.backend.events(line):
            if isinstance(ev, ToolUse):
                self.now = self._fix_key(ev) if self.fix else self._key(ev)
                self._note(self.now, "" if self.fix else self._place(ev))
                self._open[ev.id] = self.now
                self._own, self._newest = False, ev.id
            elif isinstance(ev, ToolResult):
                self._open.pop(ev.id, None)
            elif isinstance(ev, Started | Ended):
                self._open = {}

    def _note(self, key: str, place: str) -> None:
        last = self.history[-1] if self.history else None
        if last is not None and (last.key, last.place) == (key, place):
            last.at, last.times = time.time(), last.times + 1  # a loop shows as one growing line
        else:
            self.history.append(Entry(time.time(), key, place))

    def _place(self, use: ToolUse) -> str:
        """Where a tool use happened, as the list may show it: a file under source/ or migrated/ (its top folder and
        its name; the folder only for a name harmonify withholds or one that looks secret), the HarmonyOS phone or
        the original app with the device it is now. Never a command line, an argument or a query: a shell
        command's words are no paths (Codex reads with the shell: those lines have no file name)."""
        if use.command:  # a shell's: Bash, PowerShell (Claude Code on Windows), Codex's command_execution
            calls = CALL.findall(use.command)
            command = calls[-1] if calls else ""
            source, harmony = self.devices()
            if command.startswith("src-") and command != "src-device":
                return f"{ORIGINAL}:{source}"
            if command in SCREEN or command in ("install", "fresh", "launch", "log"):
                return f"{PHONE}:{harmony}"
            return ""
        if use.name not in FILES:
            return ""
        for path in use.paths:
            parts = self._where(path).split("/")
            if parts[0] in ("source", "migrated") and len(parts) > 1:
                rel = "/".join(parts[1:])
                # folded as the paths are compared: on Windows and macOS either case names the same file
                if (parts[0] == "source" and not self.all_withheld
                        or host.fold(rel) in map(host.fold, self.withheld) or withhold.by_name(rel, False)[1]
                        or withhold.secret_name(parts[-1])):
                    return parts[0] + "/…"
                return "/".join(parts) if len(parts) <= 2 else f"{parts[0]}/…/{parts[-1]}"
        return ""

    def _key(self, use: ToolUse) -> str:
        tool = use.name  # Claude Code's tool names, or Codex's item kinds (command_execution, file_change, ...)
        if use.command:
            calls = CALL.findall(use.command)
            command = calls[-1] if calls else ""
            if command.startswith("src-") and command != "src-device":
                self._source = time.monotonic()
                return "original"
            if command in SCREEN:
                return "comparing" if time.monotonic() - self._source <= COMPARING else "checking"
            if not command and tool == "command_execution":  # Codex reads with the shell: the paths it names
                tops = {self._where(p).split("/", 1)[0] for p in use.paths}
                return "looking_up" if "sdk" in tops else "reading" if "source" in tops else "working"
            return HMFY.get(command, "working")
        if tool in ("WebSearch", "WebFetch", "web_search") or tool.startswith(("mcp__hulistmi__", f"mcp:{codex.MCP}/")):
            return "looking_up"
        where = self._where(use.paths[0] if use.paths else "")
        top = where.split("/", 1)[0]
        if tool in ("Edit", "Write", "MultiEdit", "file_change"):
            return "notes" if where == "JOURNAL.md" else "writing" if top == "migrated" else "working"
        if tool in ("Read", "Grep", "Glob"):
            return "reading" if top == "source" else "looking_up" if where == "sdk" else "working"
        return "working"

    def _where(self, path: str) -> str:
        """`path` relative to the session's folder (with /), "sdk" under the HarmonyOS SDK, else ""."""
        if not path:
            return ""
        full = os.path.normpath(os.path.join(self.work, os.path.expanduser(path)))
        same = host.fold  # Windows and macOS: either case names the same folder
        if self.sdk and same(full + os.sep).startswith(same(self.sdk + os.sep)):
            return "sdk"
        try:  # folded: on APFS /Users/u/harmonifyprojects/... is the work folder; the parts keep the AI's case
            rel = os.path.relpath(same(full), same(self.work)).replace(os.sep, "/")
        except ValueError:  # Windows: on another drive
            return ""
        if rel == ".." or rel.startswith("../"):
            return ""
        if rel == ".":
            return rel
        return "/".join(full.replace(os.sep, "/").split("/")[-len(rel.split("/")):])  # folding keeps the parts' count


def journal(work: Path) -> list[str]:
    """JOURNAL.md's lines, split at \n only (a lone \r stays inside its line); [] when it can't be read. Regular files
    only, never blocking: a FIFO can't hang the screen."""
    text = _read(work / "JOURNAL.md")
    return text.split("\n") if text else []


def needs_you(lines: list[str]) -> range:
    """The lines of the first `## Needs you` section: after its heading, up to the next heading or the first line that
    is neither blank, a list item nor indented; empty without one."""
    start = next((i + 1 for i, line in enumerate(lines) if NEEDS_YOU.match(line)), len(lines))
    end = start
    while end < len(lines) and not HEADING.match(line := lines[end]) and (
            not line.strip() or ITEM.match(line) or line[:1].isspace()):
        end += 1
    return range(start, end)


def so_far(m: Migration) -> tuple[int, int, int, int, int] | None:
    """The feature list counted by state: (working, platform, in progress, to do, blocked); None without rows. A list
    that can't be read gives None: the screen never stops for it."""
    try:
        return features.counts(features.load(m.data))
    except OSError:
        return None


@dataclass
class Step:
    status: str = "next"  # "done", "now" or "next"
    since: float | None = None  # when this run began it (monotonic)
    took: float | None = None  # seconds, when this run did it
    began: float | None = None  # when this run began it, on the wall clock (time.time(): the records' clock)
    waited: float | None = None  # Migrating: the waiting in `took`, once done


@dataclass
class Paused:
    """A wait in progress (harmonify.migration.pause): its cause and params, when it began and when it checks next
    (wall clock, time.time()); the offers' text keys, picked by number."""
    cause: str
    params: dict
    since: float
    next: float
    offers: tuple[str, ...] = ()


class State:
    """One run as the live screen shows it: the steps, "Now", the feature counts and the notices. harmonify migrate
    makes it (doctor and the copy ran before the screen opened); the loop sets the rest."""

    def __init__(self, m: Migration, app: str = "", checked: float | None = None, copied: float | None = None):
        self.m, self.app = m, app or m.name
        self.opened, self.opened_wall = time.monotonic(), time.time()
        self.round = 0  # the newest round with a session, read with the counts
        self.steps = {k: Step() for k in STEPS}
        self.steps["checked"] = Step("done", took=checked)
        self.steps["copied"] = Step("done", took=copied)
        self.steps["original"] = Step("done")
        # where the original app runs: "emulator", an adb serial, "simulator" (iOS) or "" (the source code only)
        self.source = ""
        # earlier rounds' time, for Migrating's (one harmonify was closed during: up to its last activity seen)
        self.before = records.round_seconds(records.with_unended(m, records.read(m)))
        self.activity = Activity(m.work, _sdk())
        self.ai: StreamLog | None = None  # the AI session that runs now, its stream: what the status line says
        self.shown = Steady()  # what the status line shows of it
        self.detail = False  # `?`: the line under it says the newest error the AI's tool retried
        self.notices: list[str] = []  # said before or during the run (the live screen's `!` lines)
        self.sent_back: list[str] = []  # those of them finish.notice put there: its next call takes them away
        self._notices_lock = threading.Lock()  # say() from another thread vs change_notices()
        self.live: object = None  # the live screen showing this state (a terminal.screen.Live): its key hook
        self.pause: Paused | None = None  # the pause block while a wait runs
        self.stopped_in: Paused | None = None  # the wait a stop cut short: the end screen names it
        self.chosen: int | None = None  # the offer the user picked (0-based), until the wait takes it
        self.selected: int | None = None  # the offer on the filled bar (0-based); none until an arrow is pressed
        self.awake = False  # harmonify keeps the computer awake (the footer says so)
        self.attended: set[str] = set()  # the events the user was already rung for (harmonify.migration.attention)
        self.disk: dict[str, object] = {}  # the almost full disk that stopped the run: its path and free bytes
        self._battery, self._battery_read = False, -math.inf
        self._counts: tuple[int, int, int, int, int] | None = None
        self._counted = -math.inf
        self.left: estimate.Left | None = None  # the time left, read with the counts; None: still estimating
        self.estimated = True  # False: no time left is shown (the interactive fix mode: the customer sets the pace)
        self.box = ""  # what the customer is typing to the AI
        self.talks = False  # the round in progress takes a message while it works
        self.typing = True  # False: the screen over this state has its own box (the interactive fix mode's)
        self.box_shown = False  # the line or its key is on the screen as last drawn: keys act only where they show
        self.telling = False  # the line is open (S): a customer steers a migration rarely, so it is no part of the page
        self.offers_shown: tuple[str, float] | None = None  # the wait whose choices are on the screen as last drawn
        self.hears = threading.Lock()  # a message is taken or the rounds end, never both at once
        self.heard = False  # the run's rounds are over (`heard_all`): no line to type to the AI on
        self.waited: set[str] = set()  # the messages this screen has shown waiting
        self.billing = self.tool = ""  # API-key mode: the provider who bills, the AI tool estimating the cost
        self.cost: float | None = None  # its estimate over the migration's rounds, once one is known
        self.priced = True  # False: the AI tool's estimate doesn't hold for this service (the customer's own)
        self.built = ""  # the variant the Android build made (its step's done label names it)
        from harmonify.migration import source_platform

        self.platform = source_platform.recorded(m) or "android"  # the original's: the build step's label
        self.fixing = 0  # the build-fix agent's round while one runs
        self.simulator = self.xcode = ""  # iOS: "iPhone 17, iOS 26.3" and the Xcode version
        self._recs: tuple[tuple[int, int], list[dict]] = ((0, -1), [])  # run.jsonl's (mtime, size) and records
        # the feature list's rows (dropped ones left out), each with `at`, when it got its newest result; read with
        # the counts
        self.rows: list[dict] = []
        self.usage: list[tokens.Session] = []  # each session's token counts, read with the counts
        # the rounds that were steps of the interactive fix mode, each with its number among them
        self.follow: dict[int, int] = {}
        self.samples: deque[tuple[float, int]] = deque(maxlen=SAMPLES)  # (wall clock, all tokens) at each reading
        self.grown: list[tuple[float, int]] = []  # the same over the whole run: a minute apart, thinned when long
        # what the user looks at: the page, the feature under the cursor (None: none chosen), a page's first line
        self.page, self.cursor, self.scroll = "run", None, 0

    def say(self, line: str) -> None:
        """Adds a notice, from any thread (the relay's, a failing log's): a change_notices() meanwhile never loses
        it."""
        with self._notices_lock:
            self.notices.append(line)

    def change_notices(self, change: Callable[[list[str]], list[str]]) -> None:
        """The notices become `change(notices)` (some left out, some added or moved), with no say() lost meanwhile."""
        with self._notices_lock:
            self.notices = change(self.notices)

    def add_build(self) -> None:
        """The Android build's step, after the copy: shown only for a run that builds the original app."""
        if "android_build" in self.steps:
            return
        steps = list(self.steps.items())
        at = next(i for i, (k, _) in enumerate(steps) if k == "copied") + 1
        self.steps = dict([*steps[:at], ("android_build", Step()), *steps[at:]])

    def drop_build(self) -> None:
        """A build that fell back: the step leaves the screen (the notice says why)."""
        self.steps.pop("android_build", None)

    def choose(self, number: int) -> None:
        """A digit typed on the live screen: picks that offer of the wait in progress, if it has one."""
        if (p := self.pause) is not None and 1 <= number <= len(p.offers):
            self.chosen = number - 1

    def key(self, name: str) -> None:
        """A key typed on the live screen (terminal.screen.Live's `pick`): the arrows move the bar over the wait's
        offers (the first arrow selects the first, or the last), Enter picks the one on it, a digit picks that one.
        Nothing is selected when a wait starts: an Enter typed before the user saw it (one offer loses data) only
        rings."""
        if (p := self.pause) is None or not p.offers:
            return self._look(name) if not self._type(name) else None
        n, sel = len(p.offers), self.selected
        if name in ("up", "down"):
            step = 1 if name == "down" else -1
            self.selected = (0 if step > 0 else n - 1) if sel is None else (sel + step) % n
        elif name == "enter" and sel is None:
            if self.live is not None:
                self.live.bell()  # type: ignore[attr-defined]
        elif name == "enter":
            self.choose(min(sel, n - 1) + 1)
        # a digit typed as part of a message, or before this wait's choices were drawn: the arrows and Enter still pick
        elif name.isdigit() and (self.box or self.offers_shown != (p.cause, p.since)):
            if self.live is not None:
                self.live.bell()  # type: ignore[attr-defined]
        elif name.isdigit():
            self.choose(int(name))

    def _type(self, name: str) -> bool:
        """The keys of the line the customer types to the AI on, on the run's page: S opens it, Enter says it
        now, Tab for when the round ends, and saying it closes the line; Esc empties the line, then closes it.
        False: not a key of it."""
        from harmonify.migration import talk

        if not self.box_shown or self.page != "run" or self.heard:
            return False
        alone = self.live is None or self.live.alone()  # type: ignore[attr-defined]
        if not self.telling:
            self.telling = name in ("s", "S") and alone  # a paste holding the letter opens nothing
            return self.telling
        if name in ("enter", "tab") and not alone:
            name = " "  # a pasted line break says nothing: only Enter typed does
        if name in ("enter", "tab") and self.box.strip():
            said = False
            with self.hears, contextlib.suppress(OSError):  # not kept, so not said
                # a secret harmonify knows is never stored or sent, as in an issue: the line stays, to take it out
                if not self.heard and masking.active().text(self.box) == self.box:
                    talk.say(self.m, self.box.strip(), later=name == "tab")
                    said = True
            if said:
                self.box, self.telling = "", False
            elif self.live is not None:
                self.live.bell()  # type: ignore[attr-defined]
        elif name == "backspace" and self.box:
            self.box = self.box[:-1]
        elif name == "esc":
            self.box, self.telling = "", bool(self.box)
        elif len(name) == 1 and (name.isprintable() or unicodedata.category(name) == "Zs"):
            self.box = (self.box + name)[:talk.MAX] if self.box or name.strip() else ""
        else:
            return False
        return True

    def _look(self, name: str) -> None:
        """The keys that only change what is looked at: ←→ the page, ↑↓ the feature list's cursor (the other pages:
        their lines), Esc back, `?` the error the AI's tool last retried."""
        at = PAGES.index(self.page)
        if name in terminal.MORE:
            self.detail = not self.detail
        elif name in ("left", "right"):
            self.page, self.scroll = PAGES[max(0, min(len(PAGES) - 1, at + (1 if name == "right" else -1)))], 0
        elif name == "esc":
            self.page, self.scroll, self.cursor = "run", 0, None if self.page == "run" else self.cursor
        elif name in ("up", "down"):
            step = 1 if name == "down" else -1
            if self.page != "run":
                self.scroll = max(0, self.scroll + step)  # the screen keeps it within the page
            elif self.rows:
                # the first arrow chooses the row the list stands at
                self.cursor = self.newest() if self.cursor is None else max(0, min(len(self.rows) - 1, self.cursor + step))

    def newest(self) -> int:
        """The row whose result is the newest (the list stands there while no feature is chosen); the first row
        without one."""
        times = [r.get("at") or 0.0 for r in self.rows]
        return max(range(len(times)), key=lambda i: (times[i], i)) if any(times) else 0

    def attach(self, log: StreamLog) -> None:
        """A session of the AI's runs: the status line says what it does."""
        self.ai = log
        self.shown.clear()

    def detach(self) -> None:
        """The session ended: the status line goes."""
        self.ai = None
        self.shown.clear()

    def begin(self, step: str) -> None:
        self.steps[step] = Step("now", time.monotonic(), began=time.time())

    def heard_all(self, tried: Collection[str] = (), stopping: bool = False) -> bool:
        """The run's rounds are over, and with them the line the customer writes to the AI on, unless something
        they wrote still waits for a round (then False): a run never finishes past a message it took. `tried`: the
        messages a round was already added for. `stopping`: the run ends short of its finish, and what waits is
        given when it continues."""
        from harmonify.migration import talk

        with self.hears:
            if not stopping and any(x.key not in tried for x in talk.waiting(self.m)):
                return False
            self.heard = True
            self.end("migrating")
            return True

    def end(self, step: str) -> None:
        """A step this run began is done; one it never began stays as it is."""
        s = self.steps[step]
        if s.status == "now" and s.since is not None:
            if step == "migrating":
                self.steps[step] = Step("done", s.since, self.migrating(), s.began, self.waiting())
            else:
                self.steps[step] = Step("done", s.since, time.monotonic() - s.since)

    def migrating(self) -> float:
        """All rounds' time so far: the earlier runs' rounds' and this run's since its first round began, its waits
        included (`waiting`). Wall clock, as the records and the pauses: a computer that slept counts the time that
        passed."""
        began = self.steps["migrating"].began
        return self.before + (max(time.time() - began, 0) if began is not None else 0)

    def waiting(self) -> float:
        """The waiting in `migrating`: this run's pauses since its first round began (records.waiting_seconds, an open
        one up to now); run.jsonl read again only when it changed (the screen asks twice a second)."""
        s = self.steps["migrating"]
        if s.waited is not None or s.began is None:
            return s.waited or 0.0
        return records.waiting_seconds(self.records(), since=s.began, now=time.time())

    def records(self) -> list[dict]:
        """run.jsonl's records, read again only when the file changed."""
        try:
            st = os.stat(self.m.records / records.RECORDS)
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = (0, -1)
        if key != self._recs[0]:
            self._recs = (key, records.read(self.m))
        return self._recs[1]

    def so_far(self) -> tuple[int, int, int, int, int] | None:
        """The last count, (working, platform, in progress, to do, blocked); read again when RECOUNT seconds old."""
        if time.monotonic() - self._counted >= RECOUNT:
            self.recount()
        return self._counts

    def on_battery(self) -> bool:
        """Whether the computer runs on battery; read again when the last reading is BATTERY seconds old."""
        if time.monotonic() - self._battery_read >= BATTERY:
            self._battery, self._battery_read = power.on_battery() is True, time.monotonic()
        return self._battery

    def recount(self) -> None:
        self.left, self._counted = estimate.of(self.m), time.monotonic()
        try:  # a list that can't be read: the screen never stops for it, and keeps the rows it had
            data = features.load(self.m.data)
            self._counts = features.counts(data)
            self.rows = [r | {"at": features.verdict_time(r)} for r in data["rows"] if r.get("state") != "dropped"]
        except OSError:
            self._counts = None
        if self.cursor is not None:
            self.cursor = min(self.cursor, len(self.rows) - 1) if self.rows else None
        self.round = records.last_round(self.m)
        steps = [r["round"] for r in records.read(self.m, "issues.jsonl")
                 if r.get("type") == "step-start" and isinstance(r.get("round"), int)]
        self.follow = {n: k for k, n in enumerate(dict.fromkeys(steps), 1)}
        self.usage = tokens.sessions(self.m)
        sample = (time.time(), sum(s.total for s in self.usage))
        self.samples.append(sample)
        if not self.grown or sample[0] - self.grown[-1][0] >= 60:
            self.grown.append(sample)
            if len(self.grown) > GROWN:
                del self.grown[1::2]  # every other one: the run's whole length stays in view

    def recost(self) -> None:
        """The AI tool's cost estimate summed over the migration's API-key rounds, feature list passes, build-fix
        rounds, code check and translation sessions (read as the report's cost row); unknown stays None. A reading
        error never stops a run."""
        if not self.priced:
            return
        try:
            from harmonify.report import facts  # not at import: the report reads the migration's records

            costs = [r.cost for r in facts.rounds(self.m) if r.cost is not None]
            costs += [c for c in (facts.list_usage(self.m).cost, facts.build_usage(self.m).cost,
                                  facts.check_usage(self.m).cost, facts.translate_usage(self.m).cost,
                                  facts.resort_usage(self.m).cost) if c is not None]
        except Exception:
            return
        self.cost = sum(costs) if costs else self.cost


def _sdk() -> Path | None:
    try:
        return config.harmonyos_tools_dir() / "sdk"
    except (config.ConfigError, OSError):
        return None
