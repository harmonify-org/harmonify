"""The independent feature list: the list-maker, then the pass that finds what it misses, each a
read-only session of the customer's AI tool beside the migration's rounds, one at a time. The loop ticks it at every
round boundary and every wait step; each pass's answer is validated and merged into features.json once, and a pass
that fails is tried once more at the next round boundary. A pass never touches work/, never waits in a pause and
never puts anything on the live screen (only `wait` says the run waits for it)."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from harmonify import config, masking, system
from harmonify.ai import backend as ai
from harmonify.android import project
from harmonify.migration import anchors, endings, features, language, layout, log, pause, records, source_platform, stall
from harmonify.migration.activity import State
from harmonify.migration.layout import Migration
from harmonify.migration.stall import StallCheck
from harmonify.migration.stream import StreamLog
from harmonify.system import files, network

PKG = Path(__file__).resolve().parents[1]  # src/harmonify
MAX_ROWS = features.MAX_ROWS
MAX_MAIN = 100
STOP = MAX_ROWS * 9 // 10  # a big app's maker stops near the limit: the missing pass covers the rest
LEAVE = ("If covering every anchor would take more rows than that, stop adding rows for anchors once the list has about "
         "{stop:,} rows, with room left in those for the rows anchors don't name (looks, languages, the fixed "
         "checklist): cover each screen's anchors before shared ones, and leave the rest uncovered; the next pass gets "
         "every anchor no row covers, with {max_rows:,} rows of its own.\n\n")
OVER = "Your last try wrote {over:,} rows, more than the {max_rows:,} a pass keeps, so it was refused whole: {fix}.\n\n"
COARSER = "this time a row may carry more anchors, as above; follow each screen's row count"
SAME = {"maker": "this time stop at about {stop:,} rows and leave the rest to the next pass, as above",
        "missing": "this time write fewer rows: follow each screen's row count, as above"}
DESCRIPTION_MAX = 8192  # bytes of each description file
_MAIN_ID = re.compile(r"M[1-9]\d{0,2}")
# where an app keeps its store text, the first existing folder of these (then */src/main/play/listings/en-US)
STORE_FOLDERS = ("fastlane/metadata/android/en-US", "metadata/en-US", "src/main/play/listings/en-US")
STORE_FILES = (("Title", "title.txt"), ("Short description", "short_description.txt"),
               ("Full description", "full_description.txt"))
# an iOS app's App Store text, fastlane deliver's; its files under the same labels, so `quoted` strips them too
APP_STORE_FOLDER = "fastlane/metadata/en-US"
APP_STORE_FILES = (("Title", "name.txt"), ("Short description", "subtitle.txt"),
                   ("Full description", "description.txt"))
QUOTE_MIN = 12
# the label lines `description` puts before each file's text, and the app name's whole line (iOS: no launcher)
_LABEL = re.compile(r"^(?:(?:%s|README) \([^\n]*\):$|App name(?: \(launcher label\))?: [^\n]*\Z)"
                    % "|".join(what for what, _ in STORE_FILES), re.M)  # the app name: only the text's last line
NO_DESCRIPTION = ("None: the app has no store text or README. Choose the main features from the {screen} and "
                  'the app\'s main actions, with "the app is useless without it" as their source.')
SETTLED = ("done", "failed")
# what a pass ends on that a round would wait out: waited out before its retry, with no try used
WAITED = ("network", "ai-busy", "usage-limit")
LOG = log.logger("inventory")


def _text(v: object, limit: int) -> str:
    """A text collapsed and cut; a list of texts (steps written one per item) joined; anything else empty."""
    if isinstance(v, list):
        v = "; ".join(x for x in v if isinstance(x, str))
    return " ".join(v.split())[:limit] if isinstance(v, str) else ""


def _checkable(e: dict) -> dict:
    """A row's or main feature's expected result, evidence and needs, collapsed and cut; empty when missing or bad."""
    evidence = ev if isinstance(ev := e.get("evidence"), list) else []
    return {"expected": _text(e.get("expected"), 500), "evidence": [x for x in (_text(v, 200) for v in evidence[:10])
                                                                    if x], "needs": _text(e.get("needs"), 500)}


# ASCII: an id right after Chinese text (见L004) still starts a word
_COVERED_ELSEWHERE = re.compile(r"\bA\d{3,}\b|\b[LNM]\d+\b|\bdup|\bsame\b|\bcovered\b|\bchecked by\b|\balready\b"
                                r"|覆盖|重复|相同|已由|已在", re.I | re.ASCII)


def _why(v: object) -> str:
    """A not-user-facing mark's code: debug, dead or other:<1 to 60 characters>, an other: that says the place is
    checked elsewhere (an anchor or row id, dup, same, covered, ...) refused: a row a place's behaviour is checked by
    cites it; else ""."""
    code, _, rest = _text(v, 200).partition(":")
    code, rest = code.strip().lower(), rest.strip()
    if code in ("debug", "dead"):
        return code
    return f"other:{rest}" if code == "other" and 0 < len(rest) <= 60 and not _COVERED_ELSEWHERE.search(rest) else ""


def validate(answer: object, anchors: dict | None = None, given: set[str] | None = None,
             per_row: int = features.ANCHORS_PER_ROW
             ) -> tuple[list[dict], str, dict]:
    """A pass's answer as rows ready to merge, ([], why, ...) when it can't be used (an answer with only `attach` or
    `not_user_facing` has no rows). Every text collapsed and cut; every row is a detail (harmonify builds the main
    checks itself, whatever link a row claims) citing its anchors (features.cite; none without stored `anchors`).
    The third value: `not_user_facing` ({id: code}, a known id's first valid mark), `attach` ([{row, anchors}], only
    with `given`, the uncovered ids the missing pass may attach, ids limited to them), `dropped_ids` (ids left
    out of rows and attach); over MAX_ROWS rows, `over` (how many: the answer is refused whole)."""
    extra: dict = {"not_user_facing": {}, "attach": [], "dropped_ids": 0}
    raw = answer.get("rows") if isinstance(answer, dict) else None
    if raw is None and isinstance(answer, dict) and ("attach" in answer or "not_user_facing" in answer):
        raw = []
    if not (isinstance(answer, dict) and isinstance(raw, list)):
        return [], "the answer wasn't a list", extra
    if len(raw) > MAX_ROWS:
        extra["over"] = len(raw)
        return [], "more than 1,000 rows", extra
    screen_of = features.screens(anchors) if anchors else {}
    rows = []
    for r in raw:
        if not isinstance(r, dict) or not (name := _text(r.get("name"), 200)):
            continue
        cited, dropped = features.cite(r.get("anchors"), screen_of, per_row)
        extra["dropped_ids"] += dropped if screen_of else 0
        rows.append({"name": name, "steps": _text(r.get("steps"), 500), **_checkable(r), "main": "detail",
                     "anchors": cited})
    marks = answer.get("not_user_facing")
    for e in marks if isinstance(marks, list) and screen_of else []:
        if (isinstance(e, dict) and isinstance(a := e.get("id"), str) and a in screen_of
                and a not in extra["not_user_facing"] and (why := _why(e.get("why")))):
            extra["not_user_facing"][a] = why
    entries = answer.get("attach")
    uncovered = given or set()
    for e in entries if isinstance(entries, list) and uncovered else []:
        if not (isinstance(e, dict) and isinstance(row := e.get("row"), str) and isinstance(ids := e.get("anchors"), list)):
            continue
        keep = [a for a in dict.fromkeys(x for x in ids if isinstance(x, str)) if a in uncovered]
        extra["dropped_ids"] += len(ids) - len(keep)
        if keep:
            extra["attach"].append({"row": row.strip().upper(), "anchors": keep})
    return (rows, "", extra) if rows else ([], "no rows", extra)


def validate_main(answer: object, anchors: dict | None = None, per_row: int = features.ANCHORS_PER_ROW) -> list[dict]:
    """A pass's main features: the entries with a fresh id M1..M999 and a name, texts collapsed and cut (expected,
    evidence and needs as a row's, empty when missing or bad), anchors as a row's; anything else skipped, never a
    refusal."""
    screen_of = features.screens(anchors) if anchors else {}
    entries = answer.get("main") if isinstance(answer, dict) else None
    out: list[dict] = []
    for e in entries if isinstance(entries, list) else []:
        if len(out) == MAX_MAIN:
            break
        if not isinstance(e, dict) or not (name := _text(e.get("name"), 200)):
            continue
        if not _MAIN_ID.fullmatch(i := _text(e.get("id"), 10)) or any(x["id"] == i for x in out):
            continue
        out.append({"id": i, "name": name, "source": _text(e.get("source"), 500), "path": _text(e.get("path"), 500),
                    **_checkable(e), "anchors": features.cite(e.get("anchors"), screen_of, per_row)[0]})
    return out


def quoted(source: str, text: str) -> bool:
    """Whether the quote in `source` (between its first and last `"`, else all of it), QUOTE_MIN characters or more,
    is in the description files' own text in `text` (never harmonify's label lines), whitespace collapsed."""
    a, b = source.find('"'), source.rfind('"')
    quote = " ".join((source[a + 1:b] if b > a else source).split())
    return len(quote) >= QUOTE_MIN and quote in " ".join(_LABEL.sub(" ", text).split())


def keep_missing(main: list[dict], rows: list[dict], have: dict[str, str], text: str) -> tuple[list[dict], list[dict]]:
    """The missing pass's main features it may add: a new id with a quote from the description `text`. One the list
    already has (`have`: id -> name; same name, case and spaces aside) is a copy and its rows keep the link; an id
    reused for another name, or a new one without a quote, is rejected and its rows become detail."""
    def same(a: str, b: str) -> bool:
        return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()

    kept, rejected = [], set()
    for e in main:
        if e["id"] in have:
            if not same(e["name"], have[e["id"]]):
                rejected.add(e["id"])
        elif quoted(e["source"], text):
            kept.append(e)
        else:
            rejected.add(e["id"])
    return kept, [r | {"main": "detail"} if r.get("main") in rejected else r for r in rows]


@dataclass(frozen=True)
class Description:
    text: str
    described: bool  # a store text or README was found; the launcher label alone doesn't count


def _read(source: Path, rel: str) -> str:
    """The first DESCRIPTION_MAX bytes of a regular file under `source`, never through a link; "" for anything else."""
    try:
        fd = files.open_beneath(source, rel, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return ""
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return ""
            return f.read(DESCRIPTION_MAX).decode("utf-8", "replace").strip()
    except OSError:
        return ""


def description(source: Path, ios_label: str | None = None) -> Description:
    """The app's own description, the same for every AI: its store text, README and launcher label, each labelled
    with where it came from. Read as untrusted data: never through a link, each file cut to DESCRIPTION_MAX.
    `ios_label`: an iOS app's name, Xcode's; given, the store text is fastlane deliver's and the Android project
    is never read."""
    try:
        more = sorted(p.relative_to(source).as_posix() for p in source.glob("*/src/main/play/listings/en-US"))
        readmes = sorted(n for n in os.listdir(source) if n.startswith("README"))
    except OSError:
        more, readmes = [], []
    folders, files = ((APP_STORE_FOLDER,), APP_STORE_FILES) if ios_label is not None else ((*STORE_FOLDERS, *more),
                                                                                          STORE_FILES)
    parts = []
    if folder := next((f for f in folders if (source / f).is_dir()), None):
        parts = [f"{what} ({folder}/{name}):\n{text}" for what, name in files
                 if (text := _read(source, f"{folder}/{name}"))]
    parts += next(([f"README ({n}):\n{text}"] for n in readmes if (text := _read(source, n))), [])
    if ios_label is not None:
        named = f"App name: {' '.join(ios_label.split())}" if ios_label.strip() else ""
    else:
        try:
            label = " ".join((project.read(source).label or "").split())
        except (Exception, SystemExit):  # an app harmonify can't read has no label here
            label = ""
        named = f"App name (launcher label): {label}" if label else ""
    return Description("\n\n".join(parts + ([named] if named else [])), bool(parts))


def fence(desc: Description, ios: bool = False) -> str:
    """The description as one fenced block its text can't close (every run of 3+ backticks becomes '''), or the
    no-description text with the app's name (`ios`: an iOS app, which has no launcher)."""
    none = NO_DESCRIPTION.format(screen="app's first screen" if ios else "launcher screen")
    body = desc.text if desc.described else "\n".join(filter(None, (none, desc.text)))
    return "```\n" + re.sub(r"`{3,}", "'''", body) + "\n```"


def _main_of(d: dict) -> list[dict]:
    """features.json's main features, a damaged entry left out."""
    entries = d.get("main")
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)
            and isinstance(e.get("name"), str)] if isinstance(entries, list) else []


def _target(m: Migration) -> tuple[str, str] | None:
    """The iOS app's Xcode project and target as the record has them (Xcode's, at creation); None for a record made
    before the field, or one harmonify can't read."""
    try:
        got = layout.open(m.folder)[1].get("target")
    except config.ConfigError:
        return None
    return (got[0], got[1]) if isinstance(got, list) and len(got) == 2 and all(isinstance(x, str) for x in got) \
        else None


def stored_anchors(m: Migration) -> dict | None:
    """records/anchors.json, the anchors stored at the first maker start; None when missing, unreadable or damaged (a
    unit or screen without the fields ANCHORS.txt and the report use)."""
    try:
        got = json.loads((m.records / "anchors.json").read_bytes())
    except (OSError, ValueError):
        return None

    def fields(e: object, keys: tuple[str, ...]) -> bool:
        return isinstance(e, dict) and all(isinstance(e.get(k), str) for k in keys)

    if not (isinstance(got, dict) and isinstance(units := got.get("units"), list)
            and isinstance(screens := got.get("screens"), list)):
        return None
    good = all(fields(u, ("id", "screen", "kind", "file", "name")) and type(u.get("line")) is int
               and isinstance(u.get("label") or "", str) for u in units)
    return got if good and all(fields(s, ("id", "name", "file")) for s in screens) else None


def coverage(data: dict, stored: dict) -> tuple[set[str], set[str], set[str]]:
    """(cited, left out, uncovered) of the stored anchors: cited by a kept list row (features.citations); left out as
    not user-facing (debug, dead, other:); every other one uncovered (an older list's dup: marks too)."""
    ids = {u["id"] for u in stored["units"] if isinstance(u, dict) and isinstance(u.get("id"), str)}
    cited = set(features.citations(data)) & ids
    marks = nuf if isinstance(nuf := data["list"].get("not_user_facing"), dict) else {}
    left_out = {a for a, why in marks.items() if a in ids and a not in cited and isinstance(why, str)
                and (why in ("debug", "dead") or why.startswith("other:"))}
    return cited, left_out, ids - cited - left_out


AFTER_RUN = ("inspect", "translate", "resort")  # the sessions beside the rounds: each writes its own record type


@dataclass
class _Pass:
    name: str  # maker or missing
    tried: int  # this try's number, 1 or 2
    unit: str
    t0: float
    deadline: float  # monotonic: the hang limit
    p: subprocess.Popen
    stream: Path
    answer: Path
    reader: threading.Thread
    streamlog: StreamLog = field(repr=False)
    stall: StallCheck = field(repr=False)  # the pass's own network stall check, on its own stream


@dataclass
class InspectRun:
    """An ended code check session (harmonify.migration.inspection): each batch's answer file (None: none, or bad),
    its stream (None: it never started), its start, its ending (`timeout`: the cap ended it) and, for an ending that
    is neither normal nor a timeout, the record's why."""
    answers: dict[int, object | None]
    stream: Path | None
    t0: float
    ending: str
    why: str
    timing: dict = field(default_factory=dict)  # the session's stream, span and tool time, for its record


def _timing(cur: _Pass) -> dict:
    """A session's record fields for the report's output/s: its stream's file name, span and tool time."""
    return {"stream": cur.stream.name, **cur.streamlog.session_times()}


class Inventory:
    """The list passes of one run. `stopping`: the relay's stop event, which ends a wait for the list's lock."""

    def __init__(self, m: Migration, run: object, backend_name: str, model: str, effort: str,
                 stopping: threading.Event | None = None, state: State | None = None):
        self.m, self.run, self.model, self.effort, self.stopping = m, run, model, effort, stopping
        self.state = state  # the run's screen state: its status line follows the session that runs
        self.backend_name = backend_name
        self.backend = ai.get(backend_name).for_migration(m)  # its own: no round state shared
        self.current: _Pass | None = None
        self._units = itertools.count(1)
        # (reason, text) the loop ends the run with, as on a round's: codex-check when a pass couldn't start (the AI
        # tool's own words when its sandbox couldn't, backend.round_refusal, or a check a round's start stops on too,
        # agent_loop.CODEX_CHECK), or an account stop; its try kept, no pass is judged or started after
        self.run_end: tuple[str, str] | None = None
        self.ended = ""  # the last list pass's ending: one in WAITED waits before its retry
        self.resets_at: object = None  # a usage limit's reset, as the AI tool said it
        self.said = ""  # a usage limit's words, as the AI tool said them
        self.no_pass_yet = True  # no pass started in this run yet: a failed list is an earlier run's (_again)

    def running(self) -> bool:
        return self.current is not None

    def tick(self, boundary: bool) -> None:
        """A running pass that ended is judged (one past the hang limit is ended first, as a hang); with none running,
        the next pass starts: the maker only at a round `boundary`, the missing pass as soon as the maker is done (its
        retry or a killed run's restart at a boundary). A pass whose sandbox couldn't start is ended at once, never
        waited out, and stops the run (`run_end`)."""
        if self.run_end is not None:
            return
        if (cur := self.current) is not None:
            if (code := cur.p.poll()) is None:
                if self.backend.round_refusal():
                    self._judge(cur, "refused")
                elif word := self._stalled(cur):
                    self._judge(cur, word)
                elif time.monotonic() < cur.deadline:
                    return
                else:
                    self._judge(cur, "timeout")
            else:
                self._judge(cur, code)
            if self.run_end is not None:
                return
        if (lst := self._list()) is None:
            return
        maker, missing = lst["maker"]["state"], lst["missing"]["state"]
        if boundary and maker in ("waiting", "running", "retry"):
            name = "maker"
        elif maker == "done" and (missing == "waiting" or boundary and missing in ("running", "retry")):
            name = "missing"
        else:
            name = ""
        if name:
            self._start(name, lst[name].get("tries", 0))
            # a start that failed may have failed the maker for good: the missing pass fails in this same tick
            if self.current is not None or (lst := self._list()) is None:
                return
        maker, missing = lst["maker"]["state"], lst["missing"]["state"]
        if maker == "failed" and missing not in SETTLED:
            self._state("missing", "failed", "the list-maker failed")

    def wait(self, state: State) -> None:
        """Before a round, until the list settles: the maker, then the missing pass, each retry at once, never beside a
        round (on older Windows a pass's hidden labels clash with the round's). In 1 s slices on the loop thread; a
        stop raises Stopped as in a round. Returns at once on a settled list, one that can't be read, one no tick can
        move on, or `run_end`. A pass stalled on the network shows the network pause, never ended by it: the host
        back, `tick` ends it later without using a try. A pass the network, a busy service or a usage limit ended
        waits as a round would before its retry (the limit until its reset), with no try used."""
        from harmonify.migration.agent_loop import NETWORK_GAPS

        event = ""  # one outage's pauses, back to back with the host never back between them: one event, as a round's
        waited, again = "", ""  # the last retry's wait and its event, as the round loop's: back to back, one event
        self._again()
        while self.run_end is None:
            if (cur := self.current) is None:
                if (lst := self._list()) is None or features.settled({"list": lst}):
                    return
                state.activity.set("feature_list")
                if self.ended in WAITED:
                    again = again if self.ended == waited else f"wait:list-{secrets.token_hex(4)}"
                    self.wait_out(self.ended, state, again, self.ended == waited)
                waited, self.ended = self.ended, ""
                self.tick(True)
                if self.current is None and self._list() == lst:  # nothing started or changed: never a busy loop
                    return
                continue
            with contextlib.suppress(subprocess.TimeoutExpired):
                system.wait(cur.p, 1)
            if (p := cur.p).poll() is None and (check := cur.stall)() == "network":
                gaps = NETWORK_GAPS[-1:] if event else NETWORK_GAPS
                event = event or f"wait:list-{secrets.token_hex(4)}"
                pause.wait(self.m, "network", {}, lambda: check.probe() or p.poll() is not None, gaps, state,
                           event=event)
            else:
                event = ""
            self.tick(False)  # the ended pass judged; the missing pass starts once the maker is done

    @staticmethod
    def _stalled(cur: _Pass) -> str:
        """What ends a live pass on the network: "retrying" (notices still coming with the host reachable, a try
        used), or "network" (silent NETWORK_STALL after the host came back from a cut, no try used); else ""."""
        check = cur.stall
        if check() == "retrying":
            return "retrying"
        now, last = check.clock(), cur.streamlog.notice_last
        back = check.down and check.back_since is not None and now - check.back_since >= stall.NETWORK_STALL
        return "network" if back and (last is None or now - last > stall.NOTICE_GAP) else ""

    def wait_out(self, ending: str, state: State, event: str, again: bool = False) -> None:
        """A session the network, a busy service or a usage limit (WAITED) ended, waited out as a round would: the
        limit until its reset, else checks at growing gaps, then every 5 min (`again`: the same wait back to back,
        every 5 min at once)."""
        from harmonify.migration import agent_loop
        from harmonify.migration.agent_loop import NETWORK_GAPS

        if ending == "usage-limit":
            agent_loop._wait_usage_limit(self.m, self.resets_at, state, event, self.said)
        else:
            pause.wait(self.m, ending, {}, self._reachable, NETWORK_GAPS[-1:] if again else NETWORK_GAPS, state,
                       event=event)

    def inspect(self, batches: int, seconds: float) -> InspectRun:
        """The code check's one session (harmonify.migration.inspection): each of the `batches` answer files read."""
        return self.once("inspect", ai.INSPECT_PROMPT, "INSPECT-GOAL.md", "answer-*.json",
                         [f"answer-{k}.json" for k in range(1, batches + 1)], seconds, "the code check")

    def translate(self, batches: int, seconds: float) -> InspectRun:
        """The translation's one session (harmonify.migration.translation): each of the `batches` answer files read."""
        return self.once("translate", ai.TRANSLATE_PROMPT, "TRANSLATE-GOAL.md", "answer-*.json",
                         [f"answer-{k}.json" for k in range(1, batches + 1)], seconds, "the translation")

    def resort(self, seconds: float) -> InspectRun:
        """The re-sort of a fix's start (harmonify.migration.resort): its one answer file read."""
        return self.once("resort", ai.RESORT_PROMPT, "RESORT-GOAL.md", "answer.json", ["answer.json"], seconds,
                         "the re-sort")

    def once(self, name: str, prompt: str, goal: str, answers: str, reads: list[str], seconds: float,
             what: str) -> InspectRun:
        """One session after the run (`name`: its stream's), with the list passes' command, folder and kind: held as
        `current` (so `stop` ends it), waited for in 1 s slices until it ends or `seconds` pass with no new answer file
        of `reads` (a session still answering is never cut); then each answer file read, numbered from 1. Never merged,
        never an `inventory` record."""
        t0 = time.time()
        try:
            cur = self._launch(name, 1, prompt, lambda k: f"{name}-{k}", seconds, goal=goal, answers=answers)
        except (SystemExit, OSError) as e:  # ConfigError is a SystemExit
            if isinstance(e, config.ConfigError) and e.key in ai.PROTECTION_ERRORS:
                raise
            return InspectRun({}, None, t0, "crash", f"harmonify couldn't start it: {e}"[:200])
        self.current = cur
        LOG.info(f"{what} starts")
        answered = 0
        while (code := cur.p.poll()) is None and not self.backend.round_refusal():
            if (n := sum((self.m.inventory / f).exists() for f in reads)) > answered:
                answered, cur.deadline = n, time.monotonic() + seconds
            if time.monotonic() >= cur.deadline:
                break
            with contextlib.suppress(subprocess.TimeoutExpired):
                system.wait(cur.p, 1)
        self._halt(cur)
        timing = _timing(cur)
        if said := self.backend.round_refusal():  # its sandbox couldn't start: ended at once, no answer read
            why = masking.active().text(said)[:200]
            LOG.info(f"{what} ended: codex-check: {why}", extra={"cut": 400})
            self._close(cur, code if code is not None else "refused", "codex-check", "", 0, why)
            return InspectRun({}, cur.stream, t0, "codex-check", why, timing)
        if code is None:
            code, ending, why = "timeout", "timeout", ""
        else:  # never a network probe: any abnormal end is an error here
            ending, info = endings.classify(cur.stream, code, endings.ended(cur.stream, self.backend), lambda: True,
                                            self.backend)
            self.resets_at = info.get("resets_at")  # a usage limit's: wait_out waits until it
            self.said = str(info.get("text") or "")
            why = "" if ending == "normal" else f"it ended with an error: {info.get('text') or ending}"[:200]
        LOG.info(f"{what} ended: {ending}" + (f": {why}" if why else ""), extra={"cut": 400})
        self._close(cur, code, ending, "", 0, why)
        return InspectRun({k: self.backend.inventory_answer(cur.stream, self.m.inventory / f)
                           for k, f in enumerate(reads, 1)}, cur.stream, t0, ending, why, timing)

    def stop(self) -> dict:
        """Ends a running pass and records it (a code check session: no record); its state stays running, so a
        resumed run starts it again. Returns the stopped session's timing ({} with none running), for a code check's
        record."""
        if (cur := self.current) is None:
            return {}
        self._halt(cur)
        self._close(cur, "stopped", "stopped", "stopped", 0, "")
        return _timing(cur)

    def _again(self) -> None:
        """A failed list gets one more run of tries, once, ever: the passes an earlier run failed wait again when this
        run first reaches a round, and `list.again` says they did (absent: not yet). A run that reaches no round (a
        finish-only continue) leaves the list as it was."""
        if not self.no_pass_yet:
            return
        try:
            with self._edit() as d:
                lst = d["list"]
                failed = [p for p in features.PASSES if lst[p].get("state") == "failed"]
                if failed and lst.get("again") is not True:
                    for p in failed:  # a new pass, but for the length that refused it: its first try is told
                        lst[p] = features.empty()["list"][p] | {"over": lst[p].get("over", 0)}
                    lst["again"] = True
        except (SystemExit, OSError) as e:  # not saved: asked again before this run's next round
            LOG.warning(f"the feature list's failed passes couldn't be set waiting again: {e}")
            return
        self.no_pass_yet = False

    def _list(self) -> dict | None:
        """features.json's `list`; None when it can't be read or a pass's entry is damaged (never an exception)."""
        try:
            lst = features.load(self.m.data)["list"]
        except (SystemExit, OSError) as e:
            LOG.warning(f"the feature list couldn't be read: {e}")
            return None
        if not all(isinstance(lst[p].get("state"), str) and isinstance(lst[p].get("tries", 0), int)
                   for p in features.PASSES):
            LOG.warning(f"the feature list's passes are damaged: {lst!r:.300}")
            return None
        return lst

    def _edit(self) -> contextlib.AbstractContextManager[dict]:
        return features.edit(self.m.data, stop=self.stopping)

    def _state(self, name: str, state: str, why: str = "", tries: int | None = None, over: int = 0) -> bool:
        """`over`: the rows a refused try wrote past MAX_ROWS (0: not refused for that), for the next try."""
        try:
            with self._edit() as d:
                d["list"][name].update(state=state, why=why, over=over,
                                       **({"tries": tries} if tries is not None else {}))
        except (SystemExit, OSError) as e:  # the next tick (or a resumed run) finds the pass where it was
            LOG.warning(f"the feature list's {name} pass couldn't be set {state}: {e}")
            return False
        return True

    def _failed_try(self, name: str, tried: int, why: str, over: int = 0) -> str:
        """One failed try: a retry at the next round boundary after the first, failed after the second. Returns the
        outcome."""
        outcome = "failed" if tried >= 2 else "retry"
        LOG.warning(f"the feature list's {name} pass, try {tried}: {why} ({outcome})")
        self._state(name, outcome, why if outcome == "failed" else "", tried, over)
        return outcome

    def _maker_rows(self, d: dict) -> None:
        stored = stored_anchors(self.m)
        screen_of = features.screens(stored) if stored else {}

        def screen(ids: list) -> str:  # the screen attach's rule holds the row to ("" for none yet)
            return next((s for a in ids if isinstance(a, str) and (s := screen_of.get(a, "shared")) != "shared"), "")

        rows = [{"id": r["id"], "name": r["name"], "expected": r.get("detail", {}).get("expected", ""),
                 "main": r.get("main", "detail"), "anchors": (a := r["anchors"] if isinstance(r.get("anchors"), list)
                                                             else []), "screen": screen(a)}
                for r in d["rows"] if r.get("origin") == "list"]
        main = [{"id": e["id"], "name": e["name"], "path": e.get("path", "")} for e in _main_of(d)]
        files.replace_beneath(self.m.inventory, "MAKER-ROWS.json",
                              json.dumps({"main": main, "rows": rows}, ensure_ascii=False, indent=1).encode("utf-8"),
                              0o644)

    def _platform(self) -> tuple[str | None, str | None]:
        """The migration's platform as source_platform.recorded gives it, and an iOS app's name (Xcode's, as the
        record has it; None on Android), from one read: a record replaced between two reads would disagree with
        itself. One harmonify can't read is Android's."""
        try:
            record = layout.open(self.m.folder)[1]
        except config.ConfigError:
            return None, None
        platform = record.get("source_platform") if record.get("source_platform") in ("android", "ios") else None
        return platform, str(record.get("app") or "") if platform == "ios" else None

    def _description(self, ios_label: str | None = None, read: bool = True) -> Description:
        """The app's description as the passes quote it: an iOS app's name is Xcode's, as the migration recorded it
        (`read`: from the record now, else `ios_label`)."""
        if read:
            ios_label = self._platform()[1]
        return description(self.m.work / "source", ios_label)

    def _start(self, name: str, tries: int) -> None:
        m, tried = self.m, tries + 1
        self.no_pass_yet = False
        try:
            files.unlink_beneath(m.data, "inventory/ANCHORS.txt")  # never an earlier pass's; inventory/ may not exist
            if os.path.lexists(m.inventory / "ANCHORS.txt"):
                raise OSError(f"{m.inventory / 'ANCHORS.txt'} couldn't be removed")
            platform, label = self._platform()
            # read (and the anchors extracted) before the lock
            about = fence(self._description(label, read=False), platform == "ios")
            took = ""
            if name == "maker" and not os.path.lexists(m.records / "anchors.json"):  # once per migration
                t0 = time.monotonic()
                found = anchors.extract(m.work / "source", platform=source_platform.recorded(m), target=_target(m))
                files.replace_beneath(m.data, "records/anchors.json", json.dumps(found).encode(), 0o600)
                took = f", anchors extracted in {time.monotonic() - t0:.1f} s"
            stored = stored_anchors(m)
            with self._edit() as d:
                d["list"][name]["state"] = "running"
                files.make_beneath(m.data, "inventory")
                goal = source_platform.fill((PKG / "agent/inventory-goal.md").read_text(encoding="utf-8"), platform)
                goal = goal.replace("{source}", str(m.work / "source"))
                goal = goal.replace("{description}", about)
                if name == "maker" and stored and stored["units"]:  # once per list: every check of it keeps it
                    d["list"].setdefault("per_row", features.grain(stored))
                was = per_row = features.per_row(d["list"])  # an older list: 3
                over = d["list"][name].get("over", 0)
                over = over if type(over) is int and over > MAX_ROWS else 0  # refused for its length
                if over and stored and stored["units"]:
                    per_row = d["list"]["per_row"] = features.grain_after(stored, per_row, over)
                    d["list"][name]["over"] = 0  # once: a restarted try keeps the grain, never coarsens it again
                if per_row > features.ANCHORS_PER_ROW:  # a big app's plan; an app that fits gets the plain goal
                    big = (PKG / "agent/inventory-goal-big.md").read_text(encoding="utf-8")
                    big = big.replace("{max_rows}", f"{MAX_ROWS:,}")
                    if name == "maker":
                        big += LEAVE.format(stop=STOP, max_rows=MAX_ROWS)
                    if over:
                        fix = COARSER if per_row > was else SAME[name].format(stop=STOP)
                        big += OVER.format(over=over, max_rows=MAX_ROWS, fix=fix)
                    goal = goal.replace("\n## Anchors\n", "\n" + big + "## Anchors\n", 1)
                goal = goal.replace("{per_row}", str(per_row))
                goal += language.goal(m, "inventory-goal-language.md")
                files.replace_beneath(m.inventory, "INVENTORY-GOAL.md", goal.encode("utf-8"), 0o644)
                if name == "missing":
                    self._maker_rows(d)
                # the maker gets every anchor; the missing pass the uncovered ones, on a list made with anchors only
                if stored and stored["units"] and (name == "maker" or isinstance(d["list"].get("anchors"), dict)):
                    show = None if name == "maker" else coverage(d, stored)[2]
                    if show is None or show:
                        files.replace_beneath(m.inventory, "ANCHORS.txt",
                                              anchors.text(stored, show, per_row).encode("utf-8", "replace"), 0o644)
            answer = m.inventory / "answer.json"  # never an earlier pass's or try's
            files.unlink_beneath(m.inventory, answer.name)
            if os.path.lexists(answer):  # Windows' unlink_beneath swallows every error: never read it as this pass's
                raise OSError(f"{answer} couldn't be removed")
            from harmonify.migration import agent_loop

            LOG.info(f"the feature list's {name} pass starts (try {tried}){took}")
            self.current = self._launch(name, tried, ai.INVENTORY_PROMPTS[name],
                                        lambda k: f"inventory-{name}-{tried}{f'-{k}' if k > 1 else ''}",
                                        agent_loop.SESSION_SECONDS)
        except config.ConfigError as e:  # any other refused check: a failed try (one that didn't answer: waited out)
            if e.key in ai.PROTECTION_ERRORS:
                raise  # Protection is mandatory even for an optional list pass.
            from harmonify.migration import agent_loop

            if e.key in agent_loop.CODEX_CHECK:  # a round's own start ends the run on it: no AI ran, no try is used
                self.run_end = ("codex-check", agent_loop.check_text(e))
                return self._record(name, tried, time.time(), None, "codex-check", "stopped", 0, self.run_end[1][:300])
            if e.key == "ai.missing":
                raise  # the AI tool isn't installed: a round's own start ends the run on it too, its try kept
            return self._unstarted(name, tried, "ai-busy" if e.key == "ai.check_timeout" else "crash", str(e))
        except (SystemExit, OSError) as e:  # the list's own file, folder or lock: a failed try, never the run's end
            return self._unstarted(name, tried, "crash", f"harmonify couldn't start it: {e}")

    def _launch(self, name: str, tried: int, prompt: str, stream_name: Callable[[int], str], seconds: float,
                goal: str = "INVENTORY-GOAL.md", answers: str = "answer.json") -> _Pass:
        """A read-only session of `kind` inventory in m.inventory, its stream named by `stream_name`, its hang limit
        `seconds` from its start. Raises ConfigError (a check that refused), SystemExit or OSError when it can't
        start."""
        from harmonify.migration import agent_loop

        m = self.m
        self.backend.checking = name == "inspect"  # its sandbox hides the list and the agent's notes too
        # Inventory, inspection and feature lists enter through the same setup as main and build-fix rounds.
        agent_loop.prepare_round(m, self.backend, None, "", name, "inventory")
        try:
            url = self.backend.api_url(self.backend.login_kind(m))
        except (SystemExit, OSError):  # the login can't be told: no probe, never a network stall
            url = ""
        unit = f"inventory{next(self._units)}"
        cmd = self.backend.inventory_command(m, self.model, self.effort, prompt, goal=goal, answers=answers, unit=unit)
        env = self.backend.env(m, "inventory") | self.backend.effort_env(self.effort)
        files.remove_tree(m.inventory, ".harmonify/tmp")
        files.make_beneath(m.inventory, ".harmonify/tmp")
        self.backend.check_commands(m, "inventory", env)
        stream, out = self._stream(stream_name)
        t0 = time.time()
        try:
            p = self.run.start(unit, cmd, cwd=m.inventory, env=env, stdout=subprocess.PIPE,  # type: ignore[attr-defined]
                               stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        except OSError:
            out.close()
            if self.backend.program() is None:  # not the list's own folder or file: the AI tool isn't installed
                raise config.ConfigError.keyed("ai.missing", tool=self.backend.tool) from None
            raise
        # a list pass's end writes an `inventory` record, the code check's an `inspect` one (migration.inspection)
        agent_loop.session_started(m, self.backend, name if name in AFTER_RUN else "inventory", stream,
                                   **({} if name in AFTER_RUN else {"pass": name, "try": tried}))
        streamlog = StreamLog(self.backend)
        streamlog.began = time.monotonic()
        if self.state is not None:
            self.state.attach(streamlog)
        check = StallCheck(streamlog, lambda: not url or network.reachable(url))
        reader = threading.Thread(target=agent_loop._copy_stream, args=(p.stdout, out, streamlog.feed),
                                  kwargs={"keep": self.backend.saved}, daemon=True, name=f"{unit}-stream")
        reader.start()
        return _Pass(name, tried, unit, t0, time.monotonic() + seconds, p, stream, m.inventory / answers, reader,
                     streamlog, check)

    def _stream(self, name: Callable[[int], str]) -> tuple[Path, IO[bytes]]:
        """A new stream file for the session, never an earlier one's (a stopped or killed pass started again keeps its
        tokens counted, and its events never judge the new pass): `name(k)` for k = 1, 2, ... until one is free."""
        k = 1
        while True:
            stream = self.m.sessions / f"{name(k)}.jsonl"
            try:
                return stream, os.fdopen(files.open_in(self.m.sessions, stream.name,
                                                       os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb")
            except FileExistsError:
                k += 1

    def _unstarted(self, name: str, tried: int, ending: str, why: str) -> None:
        why = masking.active().text(why)[:300]
        if ending in WAITED:  # a check that didn't answer: waited out, as the round's own check, with no try used
            self._state(name, "retry", "", tried - 1)
            outcome = "retry"
        else:
            outcome = self._failed_try(name, tried, why)
        self._record(name, tried, time.time(), None, ending, outcome, 0, why)

    def _judge(self, cur: _Pass, code: int | str) -> None:
        """The ended pass's ending; a normal one's answer validated and merged in one locked write."""
        from harmonify.migration import agent_loop

        notice = cur.streamlog.notice  # what the tool last said while it retried, before the stream drains
        self._halt(cur)
        backend = self.backend
        if said := backend.round_refusal():  # its sandbox couldn't start: never judged; its state stays, as a stop's
            self.run_end = ("codex-check", said)
            return self._close(cur, code, "codex-check", "stopped", 0, masking.active().text(said)[:300])

        ending, info = endings.classify(cur.stream, code, endings.ended(cur.stream, backend), self._reachable,
                                        backend)
        if code in ("network", "retrying"):
            info = {"text": notice}
        rows: list[dict] = []
        main: list[dict] = []
        extra: dict = {}
        why = masking.active().text(str(info.get("text") or ending))[:300]
        if ending == "normal":
            answer = backend.inventory_answer(cur.stream, cur.answer)
            stored, given = self._anchors(cur.name)
            per_row = features.per_row(self._list() or {})
            rows, why, extra = validate(answer, stored, given, per_row)
            main = validate_main(answer, stored, per_row)
            extra["anchors"] = stored
        # a missing pass that finds nothing missing has answered honestly: done with 0 rows (the maker's must list)
        if rows or ending == "normal" and cur.name == "missing" and why == "no rows":
            desc = self._description()
            try:
                with self._edit() as d:
                    if cur.name == "missing":
                        have = {e["id"]: e["name"] for e in _main_of(d)}
                        main, rows = keep_missing(main, rows, have, desc.text if desc.described else "")
                    features.merge(d, cur.name, rows, features.round_now(self.m.data), main, extra)
                    if cur.name == "maker":
                        d["described"] = desc.described
                        self._maker_rows(d)
                outcome, why = "done", ""
            except (SystemExit, OSError) as e:
                rows, why = [], f"the rows couldn't be merged: {e}"[:300]
                outcome = self._failed_try(cur.name, cur.tried, why)
        elif ending in WAITED:  # a cut (harmonify ended it, or the tool gave up), a usage limit or a busy service
            outcome = "retry"
            self._state(cur.name, "retry", "", cur.tried - 1)
            self.resets_at, self.said = info.get("resets_at"), str(info.get("text") or "")
        elif ending in (*endings.STOPS, "plan-limit"):  # the account: the run ends on it, as on a round's
            try:
                login = backend.login_kind(self.m)
            except (SystemExit, OSError):
                login = ""
            ending, outcome = agent_loop.account_ending(ending, backend, login), "stopped"
            self._state(cur.name, "retry", "", cur.tried - 1)
            self.run_end = (ending, str(info.get("text") or "").replace("\n", " "))
        else:
            outcome = self._failed_try(cur.name, cur.tried, why, over=extra.get("over", 0))
        self._close(cur, code, ending, outcome, len(rows), why, extra if outcome == "done" else None)

    def _reachable(self) -> bool:
        """The AI tool's host answers (asked for an abnormal end that matched nothing else, and before a retry)."""
        try:
            return network.reachable(self.backend.api_url(self.backend.login_kind(self.m)))
        except (SystemExit, OSError):  # the login can't be told: a crash, never a run error
            return True

    def _anchors(self, name: str) -> tuple[dict | None, set[str] | None]:
        """(the stored anchors a pass's answer is checked against, the uncovered ids the missing pass may attach):
        the maker's whenever the stored set has a unit; the missing pass's only on a list made with anchors, its
        uncovered ids recomputed from features.json (never read from inventory/)."""
        stored = stored_anchors(self.m)
        if not stored or not stored["units"]:
            return None, None
        if name == "maker":
            return stored, None
        try:
            d = features.load(self.m.data)
        except (SystemExit, OSError):
            return None, None
        return (stored, coverage(d, stored)[2]) if isinstance(d["list"].get("anchors"), dict) else (None, None)

    def _halt(self, cur: _Pass) -> None:
        """The pass's unit ended (whatever is left of it) and its stream copy drained."""
        self.current = None
        if self.state is not None:
            self.state.detach()
        self.run.stop(cur.unit, grace=10)  # type: ignore[attr-defined]
        cur.reader.join(10)
        if cur.reader.is_alive():
            LOG.warning(f"the feature list's {cur.name} pass's stream copy still runs 10 s after it ended")

    def _close(self, cur: _Pass, code: int | str, ending: str, outcome: str, rows: int, why: str,
               counts: dict | None = None) -> None:
        """Records the ended pass (never a session after the run: its own module records it) and lets the backend
        clean up after it. `counts`: a merged pass's anchor counts (validate's third value after merge)."""
        if cur.name not in AFTER_RUN:
            self._record(cur.name, cur.tried, cur.t0, code, ending, outcome, rows, why, counts, _timing(cur))
        with contextlib.suppress(OSError):
            files.remove_tree(self.m.inventory, ".harmonify/tmp")
        try:  # the pass has ended; a cleanup error must not stop the run
            self.backend.after_round(self.m, cur.streamlog.started, cur.stream, "inventory", code)
        except Exception as e:
            LOG.warning(f"cleanup after the feature list's {cur.name} pass failed: {e!r}")

    def _record(self, name: str, tried: int, t0: float, code: int | str | None, ending: str, outcome: str, rows: int,
                why: str, counts: dict | None = None, timing: dict | None = None) -> None:
        self.ended = ending
        LOG.info(f"the feature list's {name} pass, try {tried}: {ending}, {outcome}, {rows} rows"
                 + (f": {why}" if why else ""), extra={"cut": 400})
        fields: dict[str, Any] = {"pass": name, "try": tried}  # keywords Python reserves
        c = counts or {}
        records.append(self.m, "inventory", **fields, start=records.utc(t0), end=records.utc(), exit=code,
                       ending=ending, outcome=outcome, rows=rows, why=why,
                       anchor_ids_dropped=c.get("dropped_ids", 0), attached=c.get("attached", 0),
                       new_row_anchors=c.get("new_row_anchors", 0), not_user_facing=c.get("merged", {}),
                       **(timing or {}))
