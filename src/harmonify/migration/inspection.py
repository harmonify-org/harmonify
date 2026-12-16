"""The code check: after the final build, a read-only AI session reads the original and migrated code to say whether
the list rows the phone couldn't check match the original. Its answers count in the report's numbers but never in
"seen working on the phone".
`run` guards it: the session works on a copy of the project, and its answers are discarded when it changed the feature
list (put back from memory), read it, or changed the project. features.before.json, kept until the pass's record is
written, lets `recover` put the list back after a kill."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
import shutil
import stat
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from harmonify.ai.backend import ToolUse
from harmonify.migration import endings, features, language, log, records, source_platform
from harmonify.migration.layout import DATA, Migration
from harmonify.system import files, host

if TYPE_CHECKING:
    from harmonify.migration.activity import State
    from harmonify.migration.inventory import Inventory

BATCH = 10
SAMPLE = 10  # sampled rows per phone side
# ends only a session that wrote no batch's answers for this long: every batch it was given gets its chance
STALL_SECONDS = 600
BEFORE = "features.before.json"
COPY = "migrated"  # in m.inventory
PLACES = 3
TEXT = 300
LINES_FROM = 8 << 20  # bytes a file's lines are counted from
NO_ANSWER = "no answer"
BAD_EVIDENCE = "its evidence didn't check out"
FOUND = "the code check found it in the app as given"  # an existing: block's why (skip-existing)
NO_SIDES = "it didn't name both sides of what was replaced"
RESULTS = ("matches", "replaced", "nothing to migrate", "differs", "missing", "can't tell")
SECRET_NAMES = frozenset({"features.json", "features.before.json", "MAKER-ROWS.json", "JOURNAL.md"})
_SPLIT = re.compile(r"[\s'\"`;|&<>()=]+")
_QUOTED = re.compile(r"\"([^\"]+)\"|'([^']+)'")
_SEP = re.compile(r"[\\/]+")
PKG = Path(__file__).resolve().parents[1]  # src/harmonify
GOAL, ROWS = "INSPECT-GOAL.md", "INSPECT-ROWS.json"
LOG = log.logger("inspection")
# the record's why
NOTHING_BLOCKED = "nothing was blocked"
STILL_MAKING = "the feature list was still being made"
STOPPED = "the run stopped during the code check"
STOPPED_BEFORE = "the run stopped before the code check"
CANT_COPY = "harmonify couldn't copy the project: {e}"
ERROR = "it ended with an error: {why}"
CHANGED_LIST = "the code check changed the feature list"
READ_LIST = "the code check read the feature list"
WAITED = "waited"  # a try a usage limit or a busy service ended before any answer: the check goes on after the wait
CHANGED_PROJECT = "the code check changed the project"
START = "start:"  # before a snapshot: the record of the check before the first round (skip_existing)


@dataclass(frozen=True)
class Targets:
    first: list[str]
    rest: list[str]
    worked: list[str]
    failed: list[str]


@dataclass(frozen=True)
class Answer:
    result: Literal["matches", "replaced", "nothing to migrate", "differs", "missing", "can't tell"]
    how: str
    source: tuple[str, ...]
    migrated: tuple[str, ...]


def _draw(ids: list[str], seed: str) -> list[str]:
    return random.Random(seed).sample(sorted(ids), min(SAMPLE, len(ids)))


def _shuffled(ids: set[str], seed: str) -> list[str]:
    out = sorted(ids)
    random.Random(seed).shuffle(out)
    return out


def targets(data: dict, seed: str) -> Targets:
    """The list rows to check in the code: first the platform limits, the blocked rows of main features, the
    rows blocked after a difference and the sample of phone-checked rows; then the other blocked rows. `seed`: the
    final build's snapshot, so the same build always draws the same rows."""
    mains = {m["id"] for m in features._mains(data)}
    rows = [r for r in data["rows"] if r.get("origin") in features.SCORED]
    worked = _draw([r["id"] for r in rows if features.group(r) == "worked"], seed)
    failed = _draw([r["id"] for r in rows if features.group(r) == "failed" and not features.after_differs(r)
                    and features._last_phone(r)["result"] == "differs"], seed)  # a platform verdict may be replaced
    blocked = {r["id"] for r in rows if features.group(r) == "unchecked" or features.after_differs(r)}
    limits = {r["id"] for r in rows if features.limit(r)}  # read first, placed by the answer
    urgent = limits | {r["id"] for r in rows if r["id"] in blocked
                       and (r.get("main") in mains or features._had(r, "differs") or features._had(r, "platform"))}
    return Targets(_shuffled(urgent | set(worked) | set(failed), seed), _shuffled(blocked - urgent, seed + ":rest"),
                   worked, failed)


def batches(data: dict, ids: list[str]) -> list[dict]:
    """`ids` in batches of BATCH, numbered from 1, each row with the list-maker's own texts and evidence."""
    rows = {r["id"]: r for r in data["rows"]}
    return [{"batch": k + 1, "rows": [{"id": i} | features.original(rows[i])
                                      | {"evidence": rows[i]["detail"].get("evidence", [])} for i in ids[n:n + BATCH]]}
            for k, n in enumerate(range(0, len(ids), BATCH))]


def _text(v: object) -> str:
    return " ".join(v.split())[:TEXT] if isinstance(v, str) else ""


def _lines(root: Path, rel: str) -> int:
    """The line count of a regular file `rel` under `root` (never through a link), from its first LINES_FROM bytes;
    0 for anything else."""
    try:
        fd = files.open_beneath(root, rel, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return 0
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return 0
            b = f.read(LINES_FROM)
    except OSError:
        return 0
    return b.count(b"\n") + (bool(b) and not b.endswith(b"\n"))


def _place(v: object, root: Path, side: str, seen: dict[str, int]) -> str:
    """`side/<rel>:<line>` for a valid `path:line` under `root`, else ""."""
    if not isinstance(v, str):
        return ""
    path, _, line = v.strip().rpartition(":")
    if not line.isdecimal() or len(line) > 9 or int(line) < 1:  # int() refuses 4300+ digits
        return ""
    for r in {str(root), str(root).replace("\\", "/"), str(root).replace("/", "\\")}:
        if path.startswith(r) and path[len(r):len(r) + 1] in ("/", "\\"):
            path = path[len(r) + 1:]
            break
    parts = [p for p in _SEP.split(path) if p not in ("", ".")]
    if not parts or path.startswith(("/", "\\")) or re.match(r"[A-Za-z]:", path) or ".." in parts \
            or any(p in endings.SKIP for p in parts):  # build output the copy leaves out
        return ""
    # the session's folder holds the copy at ./migrated, so its tools print paths that way
    tries = [parts, parts[1:]] if side == "migrated" and parts[0] == "migrated" and len(parts) > 1 else [parts]
    for rel in ("/".join(t) for t in tries):
        if rel not in seen:
            seen[rel] = _lines(root, rel)
        if int(line) <= seen[rel]:
            return f"{side}/{rel}:{int(line)}"
    return ""


def check_answers(raw: object, ids: list[str], source: Path, migrated: Path) -> dict[str, Answer]:
    """One batch's answer file, for the batch's `ids` only (the AI's paths are untrusted): every answer but `can't tell`
    needs 1 to PLACES places on each side, every one an existing line of a file inside its side; `nothing to migrate`
    needs none on the migrated side, and `replaced` names both sides around "->"."""
    given = {}
    for r in raw.get("rows", []) if isinstance(raw, dict) and isinstance(raw.get("rows"), list) else []:
        if isinstance(r, dict) and r.get("id") in ids and r["id"] not in given and r.get("result") in RESULTS:
            given[r["id"]] = r
    seen: dict[str, dict[str, int]] = {"source": {}, "migrated": {}}
    out = {}
    for i in ids:
        if (r := given.get(i)) is None:
            out[i] = Answer("can't tell", NO_ANSWER, (), ())
            continue
        if r["result"] == "can't tell":
            out[i] = Answer("can't tell", _text(r.get("how")), (), ())
            continue
        sides = []
        for side, root in (("source", source), ("migrated", migrated)):
            v = r.get(side)
            if side == "migrated" and r["result"] == "nothing to migrate" and not v:
                sides.append(())
                continue
            places = [_place(p, root, side, seen[side]) for p in v] if isinstance(v, list) and 1 <= len(v) <= PLACES \
                else [""]
            sides.append(tuple(places) if all(places) else None)
        how = _text(r.get("how"))
        if r["result"] == "replaced" and not all(s.strip() for s in (how.split("->", 1) + [""])[:2]):
            out[i] = Answer("can't tell", NO_SIDES, (), ())
            continue
        out[i] = Answer(r["result"], how, sides[0], sides[1]) if all(s is not None for s in sides) \
            else Answer("can't tell", BAD_EVIDENCE, (), ())
    return out


def _norm(p: str) -> str:
    return host.fold(os.path.normpath(p))


def _inside(p: str, root: str) -> bool:
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)


def _hits(token: str, m: Migration) -> bool:
    if os.sep == "/":  # a quote escaped inside a quoted command (zsh -c "...(\"../work/source\")") leaves its backslash
        token = token.rstrip("\\")
    # a slashes-only token (`// TODO`) is never the filesystem root: a bare `rg X /` goes uncounted
    if ("/" in token or "\\" in token or token in ("..", "~")) and token.strip("/\\"):
        p = os.path.expanduser(token)
        p = _norm(p if os.path.isabs(p) else os.path.join(m.inventory, p))
        if token[0] in "/\\" and not token.strip("/\\."):  # `\.`, `/..`: the root alone, as Windows reads regex `\.`
            return False
        if any(_inside(p, _norm(str(r))) for r in (m.work / "source", m.inventory, m.data / "inventory-codex")):
            return False
        # a folder holding harmonify-data reads the migration's report and other migrations' lists; harmonify-data
        # itself, or a place in it, is no read by itself: the code check's sandbox hides the answers
        # (box.private_to_harmonify), and a `cd harmonify-data` before short paths into its own folders is no read
        data = _norm(str(m.data))
        if p != data and _inside(data, p):
            return True
    parts = [host.fold(x) for x in _SEP.split(token) if x]
    if not parts:
        return False
    if parts[-1] in {host.fold(n) for n in SECRET_NAMES}:
        return True
    return len(parts) > 1 and parts[-1] in ("records", "screenshots") and parts[-2] in (host.fold(DATA), "work")


def outside_reads(events: list, m: Migration) -> list[str]:
    """The tokens of the session's commands and changed paths that name harmonify's results or the migration's own
    files instead of the code (Codex reads anywhere; this is how a read of the answers is caught)."""
    tokens: list[str] = []
    for e in events:
        if isinstance(e, ToolUse):
            tokens += _SPLIT.split(e.command) + [a or b for a, b in _QUOTED.findall(e.command)] + list(e.paths)
    return list(dict.fromkeys(t for t in tokens if t and _hits(t, m)))


def names_the_list(hits: list[str]) -> bool:
    names = {host.fold(features.FILE), host.fold(BEFORE)}
    return any(host.fold(_SEP.split(h.rstrip("/\\"))[-1]) in names for h in hits)


def _record(m: Migration, snap: str, state: str, why: str = "", *, start: float | None = None, changed: str = "",
            rows: list[str] | None = None, sample: dict | None = None, reached: list[str] | None = None,
            outside: bool = False, answers: dict | None = None, timing: dict | None = None, ending: str = "") -> None:
    records.append(m, "inspect", snapshot=snap, state=state, why=why[:200], changed=changed, start=records.utc(start),
                   end=records.utc(), rows=rows or [], sample=sample or {"worked": [], "failed": []},
                   reached=reached or [], outside=outside, answers=answers or {}, results=list(RESULTS), ending=ending,
                   **(timing or {}))


def _tries(m: Migration, snap: str) -> list[dict]:
    return [r for r in records.read(m) if r.get("type") == "inspect" and r.get("snapshot") == snap]


def record_for(m: Migration, snap: str) -> dict | None:
    """The `inspect` record for the final build `snap`: the last one with answers, else the last; never a try that
    waited, which is no result."""
    recs = [r for r in _tries(m, snap) if r.get("state") != WAITED]
    return next((r for r in reversed(recs) if r.get("answers")), recs[-1] if recs else None)


def checked(m: Migration, snap: str) -> bool:
    """The check of the final build `snap` has a result: a record that isn't a stop. A stopped, killed (no record) or
    waiting check has none, and a continue runs it on the installed build."""
    was = record_for(m, snap)
    return was is not None and was.get("state") != "stopped"


def skipped(m: Migration, snap: str | None, why: str) -> None:
    """A `skipped` record for `snap` (None: the last passing final build's; none, nothing), unless it has one."""
    recs = records.read(m)
    if snap is None:
        builds = [r for r in recs if r.get("type") == "final-build" and r.get("ok") is True]
        if not builds:
            return
        snap = str(builds[-1].get("snapshot"))
    if record_for(m, snap) is None:
        _record(m, snap, "skipped", why)


class Guard:
    """The feature list before an after-run session (the code check, the translation: `kind`, its record's type):
    kept in memory and in features.before.json with `snap`, so `recover` puts it back after a kill. An unsandboxed
    session could rewrite the before-file too: `put_back` uses the copy in memory."""

    def __init__(self, m: Migration, snap: str, kind: str = "inspect"):
        self.m = m
        raw = (m.data / features.FILE).read_bytes()
        self.h0, self.before = hashlib.sha256(raw).digest(), json.loads(raw.decode("utf-8"))
        files.replace_beneath(m.data, BEFORE, json.dumps({"snapshot": snap, "kind": kind, "features": self.before},
                                                         ensure_ascii=False).encode("utf-8"), 0o644)

    def put_back(self) -> bool:
        """The list put back when the session changed it (or deleted it); True then."""
        raw = files.read_beneath(self.m.data, features.FILE, features.LIMIT)
        if raw is not None and hashlib.sha256(raw).digest() == self.h0:
            return False
        with features.edit(self.m.data) as d:
            d.clear()
            d.update(self.before)
        return True

    def end(self) -> None:
        """The session's list is final: the before-file goes."""
        files.unlink_beneath(self.m.data, BEFORE)


def recover(m: Migration) -> None:
    """After a killed or stopped pass (the code check's or the translation's): its copy removed, and
    features.before.json, when it is the last final build's, put back if the list differs from it (the pass changed
    it; recorded `discarded` as its own kind). The file is deleted whatever happens. Never raises."""
    try:
        files.remove_tree(m.inventory, COPY)
    except OSError as e:
        LOG.warning(f"the code check's copy couldn't be removed: {e}")
    if not os.path.lexists(m.data / BEFORE):
        return
    try:
        raw = files.read_beneath(m.data, BEFORE, features.LIMIT)
        before = json.loads(raw.decode("utf-8")) if raw is not None else None
        builds = [r for r in records.read(m) if r.get("type") == "final-build"]
        if (isinstance(before, dict) and isinstance(old := before.get("features"), dict) and builds
                and before.get("snapshot") == builds[-1].get("snapshot")):
            with features.edit(m.data) as d:
                if changed := d != old:
                    d.clear()
                    d.update(old)
            if changed and before.get("kind") == "translate":
                from harmonify.migration import translation

                LOG.warning("the translation had changed the feature list: put back")
                translation.record(m, time.time(), "discarded", translation.CHANGED_LIST, 0, 0, {})
            elif changed:
                LOG.warning("the code check had changed the feature list: put back")
                _record(m, str(before["snapshot"]), "discarded", CHANGED_LIST, changed="list")
    except (Exception, SystemExit) as e:  # SystemExit: the list's lock busy
        LOG.warning(f"the feature list couldn't be put back after the code check: {e!r}")
    finally:
        try:
            files.unlink_beneath(m.data, BEFORE)
        except OSError as e:
            LOG.warning(f"{BEFORE} couldn't be deleted: {e}")
        if os.path.lexists(m.data / BEFORE):  # never left to roll back newer verdicts at a later round's start
            left = f"{BEFORE}.left-{time.strftime('%Y%m%d-%H%M%S')}"
            LOG.warning(f"{BEFORE} couldn't be deleted: renamed to {left}")
            try:
                files.rename_beneath(m.data, BEFORE, m.data, left)
            except OSError as e:
                LOG.warning(f"{BEFORE} couldn't be renamed: {e}")


def _left_out(folder: str, names: list[str]) -> set[str]:
    """What the copy leaves out: build output, junctions, and anything but a regular file, a folder or a link."""
    out = set()
    for name in names:
        path = os.path.join(folder, name)
        try:
            mode = os.lstat(path).st_mode
        except OSError:
            out.add(name)
            continue
        if name in endings.SKIP or os.path.isjunction(path) or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)
                                                                     or stat.S_ISLNK(mode)):
            out.add(name)
    return out


def _clean(m: Migration) -> None:
    try:
        files.remove_tree(m.inventory, COPY)
        for name in (GOAL, ROWS, *(p.name for p in m.inventory.glob("answer-*.json"))):
            files.unlink_beneath(m.inventory, name)
    except OSError as e:
        LOG.warning(f"the code check's files couldn't be removed: {e}")


def skip_existing(m: Migration, inventory: Inventory, state: State) -> None:
    """Before the first round of a migration into the customer's own HarmonyOS project started with --skip-existing,
    once: the code check reads every open list row against the project as given, and each row it finds matching the
    original is closed `blocked: existing`, harmonify's own verdict, so no round tries it on the phones. The final
    code check reads those rows again in the finished code. A check that was discarded, failed or reached nothing
    closes nothing: the rounds check every row, as without the option. A stop raises, and the next start runs it
    again."""
    if any(r.get("type") == "skip-existing" for r in records.read(m)):
        return
    data = features.load(m.data)
    ids = [r["id"] for r in data["rows"] if r.get("origin") in features.SCORED and r.get("state") == "open"]
    snap = endings.project_snapshot(m.work / "migrated")
    if ids:
        run(m, inventory, state, snap, ids)
    rec = record_for(m, START + snap) or {}
    # only a session that ended as it should (or at its time limit) closes rows: a crashed one's batches still count
    # in the final report's check, never here, where an answer takes the phone check away
    answers = rec.get("answers") or {} if rec.get("state") == "done" and rec.get("ending") in ("normal", "timeout") else {}
    found = [i for i in ids if isinstance(answers.get(i), dict) and answers[i].get("result") == "matches"]
    if found:
        with features.edit(m.data) as d:
            features.verdict(d, found, "blocked", f"{features.EXISTING}: {FOUND}",
                             {}, 0)
    records.append(m, "skip-existing", sync=True, snapshot=snap, read=len(ids), closed=found)
    LOG.info(f"skipped as already in the app, by the code check: {len(found)} of {len(ids)} rows")


def run(m: Migration, inventory: Inventory, state: State, snap: str, ids: list[str] | None = None) -> None:
    """The code check of the final build `snap`, once (`ids`: of exactly these rows in the project as it is, before
    the first round: skip_existing): one read-only session on a copy of work/migrated (again after
    a usage limit or a busy service that ended it before any answer, waited out as a round would), its answers
    checked and recorded, or discarded by the guards. Each try that waited has its own record. A stop or an error
    ends the session, is recorded and raised; features.before.json stays then, for `recover`. A stop during the wait
    records nothing more. A stopped check runs again on the continue (`checked`); one with a result never does."""
    from harmonify.migration.agent_loop import Stopped
    from harmonify.migration.inventory import WAITED as inventory_waited

    key = snap if ids is None else START + snap  # the start's check keeps records of its own: never the final build's
    if (was := record_for(m, key)) is not None and was.get("state") != "stopped":  # a stopped check runs again
        return
    data = features.load(m.data)
    if ids is None and not any(r.get("origin") in features.SCORED and (r.get("state") == "blocked" or features.limit(r))
                               for r in data["rows"]):
        return skipped(m, key, NOTHING_BLOCKED)
    t = targets(data, snap) if ids is None else Targets(ids, [], [], [])
    t0 = time.time()
    recorded = waits = False
    guard: Guard | None = None
    timing: dict = {}  # the session's stream, span and tool time, once it ran

    def record(st: str, why: str = "", **fields: object) -> None:
        nonlocal recorded
        _record(m, key, st, why, start=t0, rows=t.first + t.rest, sample={"worked": t.worked, "failed": t.failed},
                timing=timing, **fields)  # type: ignore[arg-type]
        recorded = True

    def put_back() -> bool:
        return guard is not None and guard.put_back()

    if inventory.running():
        return record("failed", STILL_MAKING)
    state.activity.set("code_check")
    copy = m.inventory / COPY
    try:
        guard = Guard(m, snap)
        try:
            files.make_beneath(m.data, "inventory")
            files.remove_tree(m.inventory, COPY)
            shutil.copytree(m.work / "migrated", copy, symlinks=True, ignore=_left_out)
            copy_snap = endings.project_snapshot(copy)
        except OSError as e:  # the session never ran: nothing to put back
            record("failed", CANT_COPY.format(e=e))
            guard.end()
            return
        for name in ("INVENTORY-GOAL.md", "MAKER-ROWS.json", "ANCHORS.txt", "answer.json",
                     *(p.name for p in m.inventory.glob("answer-*.json"))):
            files.unlink_beneath(m.inventory, name)
        goal = source_platform.fill((PKG / "agent/inspect-goal.md").read_text(encoding="utf-8"),
                                    source_platform.recorded(m))
        goal = goal.replace("{source}", str(m.work / "source")).replace("{migrated}", str(copy))
        goal += language.goal(m, "inspect-goal-language.md")
        files.replace_beneath(m.inventory, GOAL, goal.encode("utf-8"), 0o644)
        rows = batches(data, t.first + t.rest)
        files.replace_beneath(m.inventory, ROWS, json.dumps({"batches": rows}, ensure_ascii=False, indent=1)
                              .encode("utf-8"), 0o644)
        outside: list[str] = []
        waited = event = ""
        while True:
            t0 = time.time()  # each try's record is timed to its own session, never the wait before it
            out = inventory.inspect(len(rows), STALL_SECONDS)
            timing.clear()
            timing.update(out.timing)
            # the guards, before the copy goes and before any wait: both AIs' commands read outside their folders,
            # in every try
            if out.stream is not None:
                outside += outside_reads(endings.events(out.stream, inventory.backend), m)
            list_changed = put_back()
            project_changed = endings.project_snapshot(m.work / "migrated") != snap \
                or endings.project_snapshot(copy) != copy_snap
            # a usage limit or a busy service before any answer, with nothing to discard: waited out as the feature
            # list's passes are
            if out.ending not in inventory_waited or list_changed or names_the_list(outside) or project_changed \
                    or any(m.inventory.glob("answer-*.json")):
                break
            _record(m, key, WAITED, out.why, start=t0, rows=t.first + t.rest,
                    sample={"worked": t.worked, "failed": t.failed}, outside=bool(outside), timing=timing,
                    ending=out.ending)
            event = event if out.ending == waited else f"wait:check-{secrets.token_hex(4)}"
            waits = True
            inventory.wait_out(out.ending, state, event, out.ending == waited)
            waits = False
            waited = out.ending
        answers: dict[str, Answer] = {}
        reached: list[str] = []
        for b in rows:
            if (given := out.answers.get(b["batch"])) is not None:
                ids = [r["id"] for r in b["rows"]]
                answers |= check_answers(given, ids, m.work / "source", copy)
                reached += ids
        if list_changed:
            record("discarded", CHANGED_LIST, changed="list", outside=bool(outside))
        elif names_the_list(outside):
            record("discarded", READ_LIST, changed="read", outside=True)
        elif project_changed:
            record("discarded", CHANGED_PROJECT, changed="project", outside=bool(outside))
        elif out.ending not in ("normal", "timeout") and not reached:
            record("failed", out.why, outside=bool(outside))
        else:  # a timeout is a normal partial end
            record("done", reached=reached, outside=bool(outside), answers={i: asdict(a) for i, a in answers.items()},
                   ending=out.ending)
        guard.end()
    except (Stopped, KeyboardInterrupt):
        if waits:  # no session ran, the list and project as the guards found them: the check stays to do
            guard.end()  # type: ignore[union-attr]
            raise
        timing.update(inventory.stop())
        try:
            restored = put_back()  # the stopped run's report never uses a list the session changed
        except (Exception, SystemExit) as e:  # SystemExit: the list's lock busy; recover tries again
            LOG.warning(f"the feature list couldn't be put back after the code check: {e!r}")
            restored = False
        if not recorded:
            record("stopped", STOPPED, changed="list" if restored else "")
        raise
    except BaseException as e:
        timing.update(inventory.stop())
        if not recorded:
            record("failed", ERROR.format(why=f"{type(e).__name__}: {e}"))
        raise
    finally:
        _clean(m)
