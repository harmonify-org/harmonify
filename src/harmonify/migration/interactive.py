"""The interactive fix mode's run: each step the customer asks for is one AI session that reads ISSUE.md and writes
ISSUE-ANSWER.json; an issue's result comes from the feature list and harmonify's own comparison, never that answer.
The project is copied before every step, so a step can be taken back or undone and never leaves half a fix."""

from __future__ import annotations

import contextlib
import filecmp
import hashlib
import json
import os
import shutil
import stat
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from harmonify import masking
from harmonify.migration import endings, features, issues, language, log, records, talk
from harmonify.migration.issues import Issue, Job
from harmonify.migration.layout import Migration
from harmonify.system import files

ISSUE, ANSWER = "ISSUE.md", "ISSUE-ANSWER.json"
SNAPSHOTS = "snapshots"  # in records/, which no agent reads
KEPT = 10  # finished fixes whose snapshot is kept for an undo
MAX = 256 * 1024  # bytes of the AI's answer read
WAITS = ("usage-limit", "network", "ai-busy", "proxy-login", "paused")  # the step goes on by itself after the wait
PROMPT = ("Read GOAL.md, then ISSUE.md, and do the one step ISSUE.md asks for. Write your answer where it says, then "
          "stop: the customer decides what comes next.")
LANGUAGES = {"en": "English", "zh": "Simplified Chinese"}
LOG = log.logger("issues")
STEP = {
    "do": (
        "do what the customer asks",
        "Do what the customer asks now (the part of that name below; their messages before it are there to "
        "understand it), all of it, and nothing beyond it.\n"
        "- A question: answer it from the code and, where the answer needs them, the phones. Change no file.\n"
        "- A change or a fix they ask for: make it, and keep the change to it. Then `hmfy build`, install, use each "
        "feature your change touches on the HarmonyOS phone and in the original where it is installed, and give each "
        "its honest result with `hmfy verdict`. A feature done differently from the original because the customer "
        'asked for it gets `hmfy verdict <id> "differs: platform: agreed with the customer: <what>"`, and its id '
        "goes in `your_way`. A change must not break what works: use every working feature it touches on the phone "
        "again, fix what broke, and name those features in `checked`. `./migrated` must build when you stop.\n"
        "- A problem that can go several ways the customer should choose between, or a change too big to make "
        "without their yes: change no file, say what you found in `answer` and give up to three `ways`, the one you "
        "recommend first; each is one or two sentences they can say yes to. Else `ways` is `[]`.\n"
        "The customer may write to you while you work: follow it. If the issue is about features the list already "
        "has, name their ids in `rows` (`hmfy features all <TEXT>` finds them).",
        '{"answer": "<what you found or did, and what you saw>", "ways": [], "rows": ["<id>"], "checked": ["<id>"], '
        '"your_way": ["<id>"], "notes": "<for yourself>"}'),
    "plan": (
        "make a plan",
        "Study the issue in `./source`, in `./migrated` and on the phones: use the app as the customer would, and "
        "compare with the original where it is installed. Change no file under `./migrated` in this step: harmonify "
        "takes back any change made in it.\n"
        "Then write what you found and up to three ways to go on, the one you recommend first. Each way is one or "
        "two sentences the customer can say yes to, and says what the customer gets; don't label a way as "
        "recommended, and don't give leaving it as it is as a way (harmonify offers that itself). When the phones "
        "lack what the check needs, say so and offer what is possible: the customer provides it, or a check in the "
        "code only. If you can't find the problem, say what you tried and what you saw, ask for what would "
        "help (the steps, a screenshot) and give no ways.\n"
        "If the issue is about features the list already has, name their ids in `rows` "
        "(`hmfy features all <TEXT>` finds them); an issue about nothing in the list gets `[]`.",
        '{"found": "<what you found>", "ways": ["<way 1>", "<way 2>"], "rows": ["<id>"], "notes": "<for yourself>"}'),
    "fix": (
        "do the fix",
        "Do what was agreed (below), and keep the change to it. Then `hmfy build`, install, use each of the issue's "
        "features on the HarmonyOS phone and in the original, and give each its honest result with `hmfy verdict`. "
        "A feature done differently from the original because the customer asked for it gets "
        '`hmfy verdict <id> "differs: platform: agreed with the customer: <what>"`, and its id goes in `your_way`.\n'
        "A fix must not break what works: before you stop, use every working feature your change touches (the same "
        "files or screens) on the phone again, fix what broke, and name those features in `checked`.\n"
        "One attempt: when a feature still differs after your fix, give it `differs: <how>` with what you saw on "
        "both phones, and stop. `./migrated` must build when you stop.",
        '{"summary": "<what you changed and what you saw>", "checked": ["<id>"], "your_way": ["<id>"], '
        '"notes": "<for yourself>"}'),
    "check": (
        "check it again",
        "The customer changed the code themselves, or gave what was missing. Change no file under `./migrated`: "
        "harmonify takes back any change made in this step. Run `hmfy build`; if it fails, write its first errors in "
        "`summary` and stop. Else install, use each of the issue's features on the HarmonyOS phone and in the "
        "original, and give each its honest result with `hmfy verdict`.",
        '{"summary": "<what you saw>", "notes": "<for yourself>"}'),
    "answer": (
        "answer the customer's question",
        "Answer the customer's last message below. Look in the code and on the phones as far as the answer needs. "
        "Change no file under `./migrated`: harmonify takes back any change made in this step.",
        '{"answer": "<your answer>", "notes": "<for yourself>"}'),
}
BUILD = ("The final build of `./migrated` failed. Make `hmfy build` print `BUILD OK`, changing as little as you "
         "can, and say in `summary` what was wrong.")


def _generated(folder: str | os.PathLike[str], name: str) -> bool:
    """A folder the copy leaves out and no set-back touches: the fetched packages anywhere, and build output where
    a build writes it, right under the project or a module (a folder holding build-profile.json5 or
    oh-package.json5). A source folder that is only named `build` (ets/build, rawfile/build) is the project's."""
    if name == "oh_modules":
        return True
    return name in ("build", ".hvigor") and any(
        os.path.isfile(os.path.join(folder, marker)) for marker in ("build-profile.json5", "oh-package.json5"))


def _skip(folder: str, names: list[str]) -> list[str]:
    """copytree's ignore: build output, and a junction (Windows), which copytree would otherwise enter and copy what
    is behind it (as agent.hmfy.files._junctions)."""
    return [n for n in names if _generated(folder, n) or os.path.isjunction(os.path.join(folder, n))]


class Steps:
    """The steps of one interactive run, for the round loop: `next` waits for what the customer asks, `begin` and
    `end` go around the AI's session. The screen sets `leaving` (no more steps: the run finishes) and `cut` (the
    step in progress ends now and is taken back)."""

    def __init__(self, m: Migration, builds: Callable[[], bool] | None = None):
        self.m, self.language, self.builds = m, language.report(m), builds
        self.leaving, self.cut = threading.Event(), threading.Event()
        self.current: tuple[Job, int] | None = None  # the step in progress and its round
        # held while a step's start record is written, and by the screen while it writes a record: a step is either
        # cancelled before it starts or started, never both
        self.lock = threading.RLock()
        self.relay: object = None  # the run's relay, once it has one: a test account given on the card goes to it

    def found(self) -> list[Issue]:
        return issues.issues(features.load(self.m.data), issues.read(self.m))

    def recover(self) -> None:
        """A step harmonify was closed during: the project as it was before it, and the step asked for again."""
        for issue in self.found():
            if issue.state == "working":
                start = next(r for r in reversed(issue.thread) if r.get("type") == "step-start")
                LOG.warning(f"{issue.id}: its {start.get('step')} step never ended; starting it again")
                self._restore(_first(issue, start))
                if start.get("step") in issues.CHANGING:
                    self._rows_back(_first(issue, start), _int(start.get("round")))
                issues.append(self.m, "step-end", issue=issue.id, step=start.get("step"), round=start.get("round"),
                              ok=False, why="stopped", again=True, first=_first(issue, start))
                issues.ask(self.m, issue.id, str(start.get("step")), _int(start.get("way")),
                           str(start.get("words") or ""), start.get("all") is True, again=True)

    def next(self, wait: bool = True) -> Job | None:
        """The next step for an AI session; None once the customer leaves (or, without `wait`, when nothing is
        asked). An undo is done here: it is harmonify's own work."""
        while True:
            self.cut.clear()
            self._take_back(waiting=False)
            for job in issues.jobs(self.found()):
                if job.step == "undo":
                    self._undo(job.issue)
                    break
                if self.leaving.is_set():  # leaving: what still waits stays asked for, for the next time
                    return None
                return job
            else:
                if self.leaving.is_set() or not wait:
                    return None
                time.sleep(0.2)  # short: a stop's signal is taken between two (Windows)

    def begin(self, job: Job, n: int) -> bool:
        """Before the session of round `n`: the project's copy, ISSUE.md, and the step's start record. False, with
        nothing started, when the customer cancelled the step or removed its issue while the project was copied."""
        m, found = self.m, self.found()
        issue = next((i for i in found if i.id == job.issue), None)
        if issue is None:  # removed while the phones were got ready
            return False
        project = m.work / "migrated"
        ends = [k for k, r in enumerate(issue.thread) if r.get("type") == "step-end"]
        last = issue.thread[ends[-1]] if ends else {}
        # the try before this one was cut off by a wait, and its half change is still there (not taken back since)
        again = last.get("again") is True and not any(r.get("type") == "taken-back" for r in issue.thread[ends[-1]:])
        first = _int(last.get("first")) or _int(last.get("round")) if again else None
        if first is None or not (m.records / SNAPSHOTS / str(first)).is_dir():
            # a try that goes on after a wait keeps the copy from before its first try, while that copy is there
            first = None
            _copy(project, m.records / SNAPSHOTS / str(n))
        files.unlink_beneath(m.work, ANSWER)
        # through the run's mask: what the customer typed before the run knew every secret is never given raw
        # a step tried again knows what the customer wrote into its earlier tries: what the AI read is in its file,
        # the rest still waits for its session. Any other step gets none of it: written for one since given up
        said = [x for x in talk.messages(m) if x.issue == issue.id]
        retry = (issue.asked or {}).get("again") is True
        for x in said if not retry else ():
            if x.read is None:
                talk.drop(m, x.key)
        steered = _steered(issue, {x.key for x in said if x.read is not None}) if retry else []
        text = masking.active().text(issue_file(issue, job, features.load(m.data), code_answers(m), self.language,
                                                again, steered))
        files.replace_beneath(m.work, ISSUE, text.encode("utf-8"), 0o644)
        ways = (issue.plan or {}).get("ways") or []
        agreed = str(ways[job.way - 1]) if job.way and 0 < job.way <= len(ways) else job.words
        snapshot = endings.project_snapshot(project)  # before the lock: a key never waits for a whole-project hash
        with self.lock:  # the copy can take long on a big project: asked for still, and is the customer still here?
            if self.leaving.is_set() or job not in issues.jobs(self.found()):
                if first is None:  # this try's own copy; a step left behind stays asked for
                    _drop(m, n)
                return False
            issues.append(m, "step-start", issue=issue.id, step=job.step, round=n,
                          **({"way": job.way} if job.way else {}), **({"words": job.words} if job.words else {}),
                          **({"first": first} if first else {}), **({"all": True} if job.all_ else {}),
                          **({"again": True} if retry else {}),  # a new try of a step that was cut off
                          # what the customer said yes to, as it read then: a later plan never rewrites it
                          **({"agreed": agreed} if job.step == "fix" and agreed else {}),
                          # each feature as it is now, and how long its history: what the customer reports from
                          # here on comes after it (their report is written under this lock too)
                          before={r["id"]: [r["state"], r["reason"], len(r["history"])]
                                  for r in features.load(m.data)["rows"]},
                          snapshot=snapshot)
            self.current = (job, n)
        return True

    def end(self, n: int, ending: str, why: str) -> bool:
        """After round `n`'s session, as harmonify judged its `ending`: the step's end record. True when the step
        goes on by itself after a wait (a usage limit, the network)."""
        assert self.current is not None
        job, _ = self.current
        m = self.m
        issue = next(i for i in self.found() if i.id == job.issue)
        # the step's own start: the customer may have typed in the issue since
        start = next(r for r in reversed(issue.thread) if r.get("type") == "step-start")
        first = _first(issue, start)
        project = m.work / "migrated"
        if ending in WAITS and not self.cut.is_set() and not self.leaving.is_set():
            with self.lock:
                asked = next(i for i in self.found() if i.id == job.issue).asked  # by the customer, meanwhile
                issues.append(m, "step-end", issue=issue.id, step=job.step, round=n, ok=False, why=ending,
                              again=True, first=first)
                # else theirs comes next, and this try's half change is taken back first; more of what they asked
                # for (both a message's own step) is one new try of both
                if asked is None or job.step == asked.get("step") == "do":
                    issues.ask(m, issue.id, job.step, job.way, job.words, job.all_, again=True)
                self.current = None
            return True
        answer = _shown(_answer(m)) if ending == "normal" and _answer(m) is not None else None
        changed = _changed(m.records / SNAPSHOTS / str(first), project)
        fields: dict[str, object] = {}
        ok = ending == "normal" and answer is not None
        if job.step == "do" and ok:
            ok = bool(answer.get("answer"))  # type: ignore[union-attr]
        builds = None
        changing = job.step in issues.CHANGING
        if changing and ok and issue.build and (changed or job.step == "fix"):
            builds = self.builds() if self.builds is not None else True
            ok = not self.cut.is_set()  # "Stop it now" while the repair was checked: taken back, as the card says
        # a step that may change no code did; so did one that gives the customer ways to choose from
        if changed and (not changing or job.step == "do" and ok and answer.get("ways")):  # type: ignore[union-attr]
            self._restore(first)
            if changing:  # the results it gave are of code that is gone
                self._rows_back(first, n)
            fields["taken_back"], changed = changed, []
        elif changing and not ok:  # stopped by the customer, or the session ended without its answer
            self._restore(first)
            self._rows_back(first, n)  # the results it gave are of code that is gone
            if changed:
                fields["taken_back"] = changed
        if job.step == "plan" and ok:
            ok = bool(answer.get("found"))  # type: ignore[union-attr]
        # an issue with nothing to change needs no row
        if ok and (job.step == "plan" and answer.get("ways") or job.step == "do" and (answer.get("ways") or changed)):  # type: ignore[union-attr]
            self._attach(issue, answer, first, n)  # type: ignore[arg-type]
            issue = next(i for i in self.found() if i.id == job.issue)  # with its rows
        kept = changing and ok and (changed or job.step == "fix")  # a change to keep: it can be taken back
        if kept:
            fields["changed"] = changed
            fields["after"] = _hash(project)
            self._your_way(issue, answer, n)  # type: ignore[arg-type]
            if builds is not None:
                fields["builds"] = builds
        data = features.load(m.data)
        issues.append(m, "step-end", issue=issue.id, step=job.step, round=n, ok=ok,
                      why="" if ok else "stopped" if self.cut.is_set() else ending if ending != "normal" else "no answer",
                      text="" if ok else why[:300], answer=answer if ok else {},
                      states={i: next((r["state"] for r in data["rows"] if r["id"] == i), "") for i in issue.rows},
                      first=first, **fields)
        with self.lock:  # the screen's second Ctrl+C reads it under the lock; until here the step is in progress
            self.current = None
            # what the customer wrote for this step that its session never gave the AI: the issue's next step
            if late := [x for x in talk.messages(m) if x.issue == issue.id and x.read is None]:
                issues.ask(m, issue.id, "do", words="\n".join(x.text for x in late))  # one step: an issue holds one
                for x in late:
                    talk.drop(m, x.key)
        if not kept:
            _drop(m, first)
        self._prune()
        return False

    def _attach(self, issue: Issue, answer: dict, first: int | None, n: int) -> None:
        """A typed issue's features, from its plan: the rows of the list it names (open again at once when they
        counted as done, unless this very step gave them that result: its rounds `first` to `n`), else one new row
        marked as the customer's. Never a second row for a feature the list has."""
        if not issue.typed or issue.rows or issue.build:
            return
        named = [i for i in answer.get("rows") or [] if isinstance(i, str)]
        at = len(issues.read(self.m))  # before this step's own end record: a change it keeps is one since (issues.close)
        with features.edit(self.m.data) as data:
            rows = [r for r in data["rows"] if r["id"] in named and r["state"] != "dropped"]
            for r in rows:
                if r["state"] in features.CLOSED and not _its(r, first, n):
                    r["history"].append({"t": features._now(), "round": n, "reopened": r["state"], "issue": issue.id,
                                         "at": at})
                    r["state"], r["reason"] = "open", ""
            ids = [r["id"] for r in rows]
            if not ids and issue.install:  # no feature of the app
                return
            if not ids:
                ids = [features.add(data, issue.name, "ai", n)]
                features._row(data, ids[0])["raised"] = "customer"  # type: ignore[index]
        issues.append(self.m, "rows", issue=issue.id, rows=ids)

    def _your_way(self, issue: Issue, answer: dict, n: int) -> None:
        """The issue's features the fix closed as different because the customer asked for it: marked `agreed`, which
        the screen and the report show as done their way."""
        named = {i for i in answer.get("your_way") or [] if isinstance(i, str)}
        with features.edit(self.m.data) as data:
            for r in data["rows"]:
                if r["id"] in named and r["id"] in issue.rows and r["state"] == "platform" and r["verdicts"] \
                        and r["verdicts"][-1].get("round") == n:
                    # an earlier fix's agreement stays: this fix undone leaves it
                    r.setdefault("agreed", {"t": features._now(), "issue": issue.id, "round": n})

    def _rows_back(self, first: int | None, last: int | None) -> None:
        """The features a taken-back try or an undone fix (rounds `first` to `last`) changed, as they were before it.
        A row goes back only while its newest result is from those rounds and still stands (`_its`); one the customer
        reported on meanwhile goes back to open. Its results, and an `agreed` or `built` mark it gave, leave every
        row whatever the row says now (the report reads a row's last phone result)."""
        start = next((r for r in issues.read(self.m) if r.get("type") == "step-start" and r.get("round") == first), {})
        before = start.get("before") if isinstance(start.get("before"), dict) else {}
        with features.edit(self.m.data) as data:
            for r in data["rows"]:
                mine, was = _its(r, first, last), before.get(r["id"])
                if not (isinstance(was, list) and len(was) == 3 and isinstance(was[2], int)):
                    was = None
                # by the customer (`issue`): a result reopening a closed row writes one too
                elif any(isinstance(h, dict) and h.get("reopened") and h.get("issue") for h in r["history"][was[2]:]):
                    was = ["open", ""]
                r["verdicts"] = [x for x in r["verdicts"] if not _in(x, first, last)]
                if mine and was:
                    if [r["state"], r["reason"]] != was:
                        r["history"].append({"t": features._now(), "round": last, "undone": r["state"]})
                    r["state"], r["reason"] = str(was[0]), str(was[1])
                for mark in ("agreed", "built"):
                    if isinstance(r.get(mark), dict) and _in(r[mark], first, last):
                        r.pop(mark)

    def _undo(self, key: str) -> None:
        """The issue's last fix taken back: the project and every feature as before it. Refused (the ask is dropped)
        once anything else changed the project."""
        issue = next((i for i in self.found() if i.id == key), None)
        fix = undoable(self.m, issue) if issue is not None else None
        if fix is None:
            issues.append(self.m, "cancelled", issue=key)
            return issues.append(self.m, "undo-refused", issue=key)  # the screen says so
        first = _int(fix.get("first")) or _int(fix.get("round"))
        self._restore(first)
        self._rows_back(first, _int(fix.get("round")))  # only what is still as the fix left it
        issues.append(self.m, "undone", issue=key, round=fix.get("round"))
        _drop(self.m, first)

    def _restore(self, n: int | None) -> None:
        """The project as its copy `n` has it: only the files that differ are put back and the new ones deleted.
        Build output, the packages a build fetched and every folder the copy leaves out stay as they are (a source
        folder that happens to be named `build` too)."""
        saved, work = self.m.records / SNAPSHOTS / str(n), self.m.work
        if n is None or not saved.is_dir():
            return
        if files.is_link(work / "migrated"):  # the agent put a link in the project's place: the link goes
            files.remove_tree(work, "migrated")
        # in order: a link or junction where the copy has a folder comes before the files under it, so they are put
        # back in a real folder, never through it
        for rel in _changed(saved, work / "migrated"):
            src, dst = saved / rel, f"migrated/{rel}"
            if os.path.lexists(work / dst):  # whatever stands there: a file (read-only too, Windows), a folder, a link
                files.remove_tree(work, dst)
            if os.path.islink(src):
                files.make_beneath(work, Path(dst).parent)
                os.symlink(os.readlink(src), work / dst)
            elif src.is_file():
                files.make_beneath(work, Path(dst).parent)
                files.replace_beneath(work, dst, src.read_bytes(), stat.S_IMODE(src.stat().st_mode))

    def close(self) -> None:
        """The customer left: the project's copies go. A fix can be taken back only while its sitting lasts; after
        it the project is the customer's again, in their own folder."""
        self._take_back(waiting=True)  # OSError: the half change is still there, so nothing may be delivered
        with contextlib.suppress(OSError):  # the copies and the last step's files: the next sitting removes them
            if os.path.lexists(self.m.records / SNAPSHOTS):
                files.remove_tree(self.m.records, SNAPSHOTS)
            for name in (ISSUE, ANSWER):  # nothing of the sitting stays in the agent's folder
                files.unlink_beneath(self.m.work, name)

    def _take_back(self, waiting: bool) -> None:
        """A try that a wait cut off left part of its change in the project, for its next try to go on from. When
        that try won't come (the customer cancelled the step; `waiting`: or they leave while it still waits), the
        project goes back to before the first try: it never holds half a fix when the customer leaves."""
        for issue in self.found():
            ends = [k for k, r in enumerate(issue.thread) if r.get("type") == "step-end"]
            tail = issue.thread[ends[-1]:] if ends else []
            if not tail or tail[0].get("again") is not True or issue.state == "working" \
                    or any(r.get("type") in ("step-start", "taken-back") for r in tail):
                continue
            # still waiting for harmonify's own retry: its next try goes on from the half change (unless they leave).
            # Anything the customer asked for in its place counts as a cancel: the half change goes before any
            # other step runs, so its copy never spans another issue's fix
            if issue.state == "queued" and not waiting and (issue.asked or {}).get("again") is True:
                continue
            end = issue.thread[ends[-1]]
            first = _int(end.get("first")) or _int(end.get("round"))
            self._restore(first)
            if end.get("step") in issues.CHANGING:
                self._rows_back(first, _int(end.get("round")))
            issues.append(self.m, "taken-back", issue=issue.id, round=end.get("round"))
            _drop(self.m, first)

    def _prune(self) -> None:
        folder = self.m.records / SNAPSHOTS
        kept = sorted((int(p.name) for p in folder.iterdir() if p.name.isdigit()), reverse=True) if folder.is_dir() else []
        for n in kept[KEPT:]:
            _drop(self.m, n)


def _int(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _in(verdict: dict, first: int | None, last: int | None) -> bool:
    """A result given in one of the rounds `first` to `last` (a try's, or a fix's with the tries before it)."""
    n = _int(verdict.get("round"))
    return n is not None and first is not None and first <= n <= (last or first)


def _its(row: dict, first: int | None, last: int | None) -> bool:
    """The row is as those rounds left it: its newest result is one of theirs, and its state and reason are that
    result's. A customer's report on it, or a later step's result, makes it theirs."""
    v = row["verdicts"][-1] if row["verdicts"] else {}
    return _in(v, first, last) and [row["state"], row["reason"]] == [v.get("result"), v.get("reason")]


def _first(issue: Issue, start: dict) -> int | None:
    """The round whose copy of the project a step's try belongs to: its first try's."""
    return _int(start.get("first")) or _int(start.get("round"))


def _regular(src: str, dst: str) -> None:
    """A regular file copied; anything else the agent made there (a FIFO, a device) is left out, never opened."""
    if stat.S_ISREG(os.lstat(src).st_mode):
        shutil.copy2(src, dst, follow_symlinks=False)


def _copy(src: Path, dst: Path) -> None:
    """The project without its build output; links copied as links, never followed."""
    if os.path.lexists(dst):
        files.remove_tree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir() and not files.is_link(src):
        shutil.copytree(src, dst, symlinks=True, ignore=_skip, copy_function=_regular)
        # the junctions that were there (Windows): left out of the copy, and no step's change. Never entered:
        # os.walk goes into a junction by itself, and what is behind one is not the project
        there = []
        for folder, dirs, _ in os.walk(src):
            found = [d for d in dirs if os.path.isjunction(os.path.join(folder, d))]
            there += [os.path.relpath(os.path.join(folder, d), src).replace(os.sep, "/") for d in found]
            dirs[:] = [d for d in dirs if d not in found and not _generated(folder, d)]
        _junctions(dst).write_text(json.dumps(there), encoding="utf-8")


def _junctions(copy: Path) -> Path:
    return copy.with_name(copy.name + ".junctions")


def _drop(m: Migration, n: int | None) -> None:
    if n is not None and os.path.lexists(m.records / SNAPSHOTS / str(n)):
        files.remove_tree(m.records, f"{SNAPSHOTS}/{n}")
        files.unlink_beneath(m.records, f"{SNAPSHOTS}/{n}.junctions")


def _walk(top: Path) -> set[str]:
    """Every file of the project at `top` a set-back deals with, by its path in it: build output left out
    (`_generated`); a link or a junction to a folder is an entry of its own, never entered (a junction a step made
    is a change and is taken back; the copy names the ones that were there before it)."""
    out = set()
    for folder, dirs, names in os.walk(top):
        links = [d for d in dirs if files.is_link(os.path.join(folder, d)) and not _generated(folder, d)]
        dirs[:] = [d for d in dirs if not _generated(folder, d) and not files.is_link(Path(folder) / d)]
        out |= {os.path.relpath(os.path.join(folder, n), top).replace(os.sep, "/") for n in [*names, *links]}
    return out


def _hash(project: Path) -> str:
    """A hash of exactly what a set-back would put back (`_walk`): what an undo compares, so a change anywhere it
    would overwrite refuses it. Never through a link, never anything but a regular file."""
    h = hashlib.sha256()
    for rel in sorted(_walk(project)):
        p = project / rel
        h.update(rel.encode(errors="surrogateescape") + b"\0")
        try:
            if files.is_link(p):
                h.update(b"link " + os.fsencode(os.readlink(p)))
            elif stat.S_ISREG(os.lstat(p).st_mode):
                endings._hash_file(h, str(p))  # in blocks: an asset of any size
        except OSError as e:
            h.update(f"unreadable {e.errno}".encode())
        h.update(b"\0")
    return h.hexdigest()


def _changed(before: Path, now: Path) -> list[str]:
    """The files that differ between the project's copy and the project, build output left out: harmonify's own
    list of what a step changed."""
    if not before.is_dir():
        return []
    walk = _walk

    def same(f: str) -> bool:
        x, y = before / f, now / f
        if files.is_link(x) or files.is_link(y):  # never read through a link
            return files.is_link(x) and files.is_link(y) and os.readlink(x) == os.readlink(y)
        return all(stat.S_ISREG(os.lstat(p).st_mode) for p in (x, y)) and filecmp.cmp(x, y, shallow=False)

    if files.is_link(now):  # a link in the project's place: nothing of the copy is there
        return sorted(walk(before))
    try:
        there = set(json.loads(_junctions(before).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        there = set()
    a, b = walk(before), walk(now)
    # a junction that was there before the step is as it was while it is still a junction
    return sorted((a | b) - {f for f in a & b if same(f)} - {f for f in b & there if os.path.isjunction(now / f)})


def _answer(m: Migration) -> dict | None:
    data = files.read_beneath(m.work, ANSWER, MAX)
    try:
        got = json.loads(data.decode("utf-8-sig")) if data is not None else None
    except (ValueError, RecursionError):
        return None
    return got if isinstance(got, dict) else None


def _shown(answer: dict | None) -> dict:
    """The answer's parts the records keep, each a text or a list of texts of a sane size."""
    out: dict[str, object] = {}
    for key in ("found", "summary", "answer", "notes"):
        if isinstance(v := (answer or {}).get(key), str) and v.strip():
            out[key] = v.strip()[:4000]
    for key in ("ways", "rows", "checked", "your_way"):
        if isinstance(v := (answer or {}).get(key), list):
            out[key] = [str(x).strip()[:600] for x in v if isinstance(x, str) and x.strip()][:20 if key != "ways" else 3]
    return out


def last_fix(issue: Issue | None) -> dict | None:
    """The issue's newest fix that finished and wasn't undone: the one its records say could be taken back. From
    the records alone (the screen asks on every frame)."""
    thread = issue.thread if issue else []
    undone = {r.get("round") for r in thread if r.get("type") == "undone"}
    fixes = [r for r in thread if r.get("type") == "step-end" and r.get("after") and r.get("ok") is True
             and r.get("round") not in undone]  # the one before an undone one can be taken back next
    return fixes[-1] if fixes else None


def undoable(m: Migration, issue: Issue | None) -> dict | None:
    """The issue's last fix when it can be taken back: it finished, wasn't undone, its copy of the project is kept,
    and the project is still as that fix left it (no later fix, no edit by hand)."""
    if (fix := last_fix(issue)) is None:
        return None
    first = _int(fix.get("first")) or _int(fix.get("round"))
    project = m.work / "migrated"
    if not (m.records / SNAPSHOTS / str(first)).is_dir() or not project.is_dir():
        return None
    return fix if fix.get("after") == _hash(project) else None


def code_answers(m: Migration) -> dict[str, tuple[str, str]]:
    """What the migration's code check said for each feature (its newest `inspect` record), free to show: its
    result (matches, replaced, differs, missing, nothing to migrate) and how, in the check's own words."""
    for r in reversed(records.read(m)):
        if r.get("type") == "inspect" and isinstance(r.get("answers"), dict):
            return {str(k): (str(v.get("result") or ""), str(v.get("how") or "")) if isinstance(v, dict) else (str(v), "")
                    for k, v in r["answers"].items()}
    return {}


def _steered(issue: Issue, read: set[str]) -> list[str]:
    """What the customer wrote into the earlier tries of the step tried again and the AI read: a new session knows
    none of it. Back to that step's first try, never into a step before it."""
    out: list[str] = []
    for r in reversed(issue.thread):
        kind = r.get("type")
        if kind == "message" and r.get("said") in read:
            out.append(str(r.get("text") or ""))
        if kind == "step-start" and r.get("again") is not True:
            break
    return out[::-1]


def issue_file(issue: Issue, job: Job, data: dict, code: dict[str, tuple[str, str]], language: str,
               again: bool = False, steered: Sequence[str] = ()) -> str:
    """ISSUE.md for one step: what to do, the issue, the customer's words, what was agreed and the AI's own notes."""
    title, how, shape = STEP[job.step]
    by_id = {r["id"]: r for r in data["rows"]}
    out = [f"# The step: {title}", "", BUILD if issue.build and job.step == "fix" else how, ""]
    if again:
        out += ["An earlier try at this step was cut off (a usage limit, the network or a phone). `./migrated` may "
                "hold part of its change: look at what is there first.", ""]
    if steered:
        out += ["While an earlier try at this step worked the customer also wrote this, which belongs to this step "
                "(where two disagree, the later one counts):", "", *(f"- {x}" for x in steered), ""]
    out += ["## The issue", ""]
    if issue.typed:
        out += [f"harmonify's final install of the app failed: {issue.install}" if issue.install else
                f"The customer's own problem: {issue.name}", ""]
    for i in issue.rows:
        r = by_id[i]
        result = r["state"] + (f": {r['reason']}" if r["reason"] else "")
        checked = ": ".join(x for x in code.get(i, ()) if x)
        out.append(f"- {i} {r['name']}: {result}" + (f" (the code check said: {checked})" if checked else ""))
    said = [r for r in issue.thread if r.get("type") == "message"]
    if said:
        out += ["", "## The customer's messages, oldest first", ""]
        for r in said:
            attached = "".join(f"\n  File: {f}" for f in r.get("files") or [])
            out.append(f"- {r.get('text')}{attached}")
    if issue.plan is not None and job.step != "plan":
        out += ["", "## The plan", "", f"What you found: {issue.plan.get('found', '')}", ""]
        out += [f"{k}. {way}" for k, way in enumerate(issue.plan.get("ways") or [], 1)]
    if job.step == "fix" and not issue.build:
        ways = (issue.plan or {}).get("ways") or []
        agreed = f"way {job.way}: {ways[job.way - 1]}" if job.way and 0 < job.way <= len(ways) else job.words
        out += ["", "## What was agreed", "", f"The customer said yes to {agreed}" if job.way else
                f"The customer wants it this way: {agreed}"]
    elif job.words and job.step == "plan":
        out += ["", "## How the customer wants it", "", job.words]
    elif job.step == "do" and (asks := job.words or str(said[-1].get("text") or "") if said else job.words):
        out += ["", "## What the customer asks now", "", asks]
    notes = [str(r["answer"]["notes"]) for r in issue.thread
             if r.get("type") == "step-end" and isinstance(r.get("answer"), dict) and r["answer"].get("notes")]
    if notes:
        out += ["", "## Your notes from the steps before", "", *notes[-3:]]
    out += ["", "## Your answer", "",
            f"Before you stop, write `{ANSWER}` in this folder, as UTF-8 JSON: `{shape}`. The customer reads `found`, "
            f"`ways`, `summary` and `answer`: write them in {LANGUAGES.get(language, 'English')}, short and in plain "
            "words, with no file paths or code unless they asked for them. `notes` are for your next step on this "
            "issue: where things are, what you ruled out.", ""]
    return "\n".join(out)
