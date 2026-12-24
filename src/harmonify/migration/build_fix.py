"""The build-fix agent: when harmonify's own build of the original app fails and the fix_original_build setting
allows it, AI sessions change build-copy/ until harmonify's build passes, the agent writes `CANNOT BUILD: <why>`, or
2 normal rounds in a row change nothing. The agent never runs the build itself: `harmonify-build` asks harmonify,
which builds with the user's settings and logins and answers with the output masked. The agent reads and edits
build-copy/ only."""

from __future__ import annotations

import contextlib
import difflib
import functools
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from harmonify import config, masking, messages
from harmonify.ai.backend import KEY_KINDS
from harmonify.android.project import outputs, walk_beneath
from harmonify.migration import endings, log, records, scaffold
from harmonify.migration.layout import Migration
from harmonify.migration.stall import StallCheck
from harmonify.system import env as system_env
from harmonify.system import files, network

LOG = log.logger("build-fix")
GOAL, JOURNAL, PATTERN = "BUILD-GOAL.md", "BUILD-JOURNAL.md", "BUILD-PATTERN.txt"  # PATTERN: build-goal.md's
LAUNCHERS = ("harmonify-build", "harmonify-build.ps1")  # older versions' launchers: removed where found
OUTPUT = ".harmonify/build-output.txt"
WAIT = 540  # seconds one `harmonify-build build` or `wait` call waits for the build
CHANGES = "build-fix-changes.diff"
MAX_DIFF = 1 << 20
MAX_READ = 2 << 20  # a bigger file is named in the changes, never diffed
# harmonify's own files in build-copy/: never a change. local.properties and the daemon's Java file are
# rewritten by harmonify before every build
OWN = frozenset({GOAL, *LAUNCHERS, JOURNAL, PATTERN, ".harmonify", scaffold.BUILD_MARK, "local.properties",
                 "gradle/gradle-daemon-jvm.properties", ".git"})  # .git: the Git history's link
CANNOT = re.compile(r"\s*CANNOT BUILD:\s*(.*)")
# what Xcode writes into the project it builds: never a change of the AI's. shortcut: a resolved package list
# the AI edits on purpose isn't listed or counted either; tell Xcode's write from the AI's if that matters
XCODE_OWN = re.compile(r"(?:^|/)(?:\.swiftpm|xcuserdata)(?:/|$)|(?:^|/)xcshareddata/swiftpm/Package\.resolved$")


class Stop(Exception):
    """The run stops (an account ending, a crash loop, the AI tool failing its checks); a continue resumes the build."""

    def __init__(self, reason: str, text: str = ""):
        super().__init__(reason, text)
        self.reason, self.text = reason, text


@dataclass
class Outcome:
    apk: Path | None = None  # built: the agent's last good APK, harmonify's own copy
    why: str = ""  # the fallback's key: "cannot" or "no_progress"
    text: str = ""  # CANNOT BUILD's reason, masked
    stop: object = None  # what the build met that the build step asks or waits for


@functools.lru_cache(maxsize=4)
def _withheld(original: Path, allow_service: bool) -> tuple[str, ...]:
    from harmonify.android import withhold

    return tuple(f.path for f in withhold.scan(original, allow_service=allow_service).files)


def hidden(m: Migration) -> list[str]:
    """What the build-fix agent never reads, relative to build-copy/: the withheld files (the full scan of original/,
    not the record's capped list) and the build output folders."""
    answers = _answers(m)
    return sorted({*_withheld(m.original, answers.get("service_configs") == "allowed"), *outputs(m.build_copy)})


def _answers(m: Migration) -> dict:
    from harmonify.ai import backend

    answers = backend.record(m).get("answers")
    return answers if isinstance(answers, dict) else {}


def _entries(root: Path, skip: frozenset[str]) -> Iterator[tuple[str, bool, bytes]]:
    """(relative path, is a link, what the snapshot and the diff compare) of every file and link under `root`, a link
    by its own text (never followed), a file by its bytes (one bigger than MAX_READ, or unreadable, by its own size
    and time); harmonify's own files, Xcode's (XCODE_OWN) and `skip` (relative folders or files) left out. Walked
    through project.walk_beneath, the one walker of build-copy/: by descriptor, so a swap the agent races in is never
    followed and nothing outside is listed, stat'd or read."""
    keep = (lambda r: r not in OWN and r not in skip and not XCODE_OWN.search(r))
    for e in walk_beneath(root, keep, lambda r, size: keep(r) and size <= MAX_READ, MAX_READ + 1):
        if e.kind == "dir" or not keep(e.rel):
            continue
        if e.kind == "link":
            yield e.rel, True, b"link " + os.fsencode(e.text)
        elif e.data is not None and len(e.data) <= MAX_READ:
            yield e.rel, False, e.data
        else:
            yield e.rel, False, f"unreadable {e.size} {e.mtime_ns}".encode()


def _read(root: Path, rel: str) -> bytes | None:
    return files.read_beneath(root, rel, MAX_READ)


def snapshot(root: Path, skip: frozenset[str]) -> str:
    """A hash of build-copy/'s project files (links by name and target), without harmonify's files and `skip`."""
    h = hashlib.sha256()
    for rel, _, what in _entries(root, skip):
        h.update(rel.encode(errors="surrogateescape") + b"\0" + hashlib.sha256(what).digest())
    return h.hexdigest()


def write_changes(m: Migration) -> list[list]:
    """records/build-fix-changes.diff: a unified diff of original/ against build-copy/ over the project files (binary
    files named only, links as "link -> target"), masked, at most 1 MB, by temp file and rename. Returns
    [file, lines added, lines removed] per changed file. Both folders walked once each through _entries; only the
    changed files' bytes are kept (original/'s read again by name, harmonify's own folder)."""
    skip = frozenset(hidden(m))
    old = {rel: (link, what if link else hashlib.sha256(what).digest()) for rel, link, what in _entries(m.original, skip)}
    changed: dict[str, tuple[bool, bytes | None, bool, bytes | None]] = {}
    for rel, link, what in _entries(m.build_copy, skip):
        was = old.pop(rel, None)
        if was is not None and was[0] == link and was[1] == (what if link else hashlib.sha256(what).digest()):
            continue
        changed[rel] = (was is not None and was[0], _old(m, rel, was), link, what)
    for rel, was in old.items():  # gone from build-copy/
        changed[rel] = (was[0], _old(m, rel, was), False, None)
    parts: list[str] = []
    summary: list[list] = []
    for rel in sorted(changed):
        old_link, a, new_link, b = changed[rel]
        if old_link or new_link:  # never read
            shown = [f"{sign}{rel}: " + (x.decode(errors="replace").replace("link ", "link -> ", 1)
                                          if x.startswith(b"link ") else "a file") + "\n"
                     for sign, x in (("-", a), ("+", b)) if x is not None]
            parts.append(f"--- a/{rel}\n+++ b/{rel}\n" + "".join(shown))
            summary.append([rel, int(b is not None), int(a is not None)])
            continue
        if b"\0" in (a or b"")[:8192] or b"\0" in (b or b"")[:8192]:
            parts.append(f"Binary file {rel} differs\n")
            summary.append([rel, 0, 0])
            continue
        lines_a = (a or b"").decode("utf-8", "replace").splitlines(keepends=True)
        lines_b = (b or b"").decode("utf-8", "replace").splitlines(keepends=True)
        diff = list(difflib.unified_diff(lines_a, lines_b, f"a/{rel}" if a is not None else "/dev/null",
                                         f"b/{rel}" if b is not None else "/dev/null"))
        added = sum(1 for x in diff if x.startswith("+") and not x.startswith("+++"))
        removed = sum(1 for x in diff if x.startswith("-") and not x.startswith("---"))
        parts.append("".join(x if x.endswith("\n") else x + "\n" for x in diff))
        summary.append([rel, added, removed])
    text = masking.active().text("".join(parts))  # masked before the cut: no half secret survives it
    if len(text.encode()) > MAX_DIFF:
        text = text.encode()[:MAX_DIFF].decode("utf-8", "ignore") + "\n... cut at 1 MB\n"
    files.atomic_write(m.records / CHANGES, text.encode(), mode=0o600, prefix=".build-fix-changes-")
    return summary


def _old(m: Migration, rel: str, was: tuple[bool, bytes] | None) -> bytes | None:
    """original/'s side of a changed entry: a link's text as walked; a file's bytes read again by name, through
    files.read_beneath (original/ is harmonify's own, read-only to the agent); "unreadable" when that fails."""
    if was is None:
        return None
    if was[0]:
        return was[1]
    data = _read(m.original, rel)
    return data if data is not None else b"unreadable"


def cannot(copy: Path) -> str | None:
    """BUILD-JOURNAL.md's `CANNOT BUILD: <why>` first line: the reason, or None."""
    data = _read(copy, JOURNAL)
    first = (data or b"").decode("utf-8", "replace").splitlines()[:1]
    found = CANNOT.match(first[0]) if first else None
    return found[1].strip() if found else None


class BuildService:
    """The build-fix agent's builds: one at a time, started by `android-build` (or joined) and run by harmonify in a
    thread, its Gradle in the run's `build` unit, so a killed harmonify-build never stops one. Its result is kept until
    the next build starts. `stop`: what the build met that harmonify must ask or wait for; `stopped` tells the round to
    end now."""

    def __init__(self, build: Callable[[], tuple[bool, str]], wait: float = WAIT, tool: str = "harmonify-build"):
        self._build, self.wait_seconds, self.tool = build, wait, tool  # `tool`: the agent's command, for the texts
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._done.set()
        self._started = 0.0
        self.result: tuple[bool, str] | None = None
        self.stop: object = None
        self.stopped = threading.Event()

    def start_or_join(self) -> None:
        with self._lock:
            if self._done.is_set():
                self._done.clear()
                self.result, self._started = None, time.monotonic()
                threading.Thread(target=self._run, daemon=True, name="build-fix-build").start()

    def _run(self) -> None:
        try:
            self.result = self._build()
        except BaseException as e:  # a reply always
            self.result = (False, f"BUILD FAILED: harmonify error: {type(e).__name__}: {e}")
            LOG.error(f"the build-fix agent's build failed in harmonify: {e!r}", exc_info=True)
        finally:
            self._done.set()

    def halt(self, stop: object, text: str) -> tuple[bool, str]:
        """The build met `stop`: the round ends within a second and the build step asks or waits."""
        self.stop = stop
        self.stopped.set()
        return False, text

    def wait(self, seconds: float) -> tuple[str, str]:
        """(state, text): "ok", "failed", "running" after `seconds`, or "none" before any build."""
        if not self._done.wait(seconds):
            minutes = int((time.monotonic() - self._started) // 60)
            # the wait, never the build again: a build that ends before the next command isn't started twice
            again = "harmonify-build wait" if self.tool == "harmonify-build" else f"{self.tool} build wait"
            return "running", f"BUILD RUNNING: still building ({minutes} min). Run {again}."
        if self.result is None:
            return "none", f"No build has run yet. Run {self.tool} build."
        return ("ok" if self.result[0] else "failed"), self.result[1]

    def request(self, name: str) -> tuple[bool, str]:
        """The relay's `android-build` / `harmonyos-build` (start or join, then wait) and their `-wait`."""
        if not name.endswith("-wait"):
            self.start_or_join()
        state, text = self.wait(self.wait_seconds)
        return state == "ok", text

    def join(self) -> None:
        """Waits for a build still running (the round ended while it ran), so harmonify's next build never meets it.
        In 1 s slices: an untimed lock wait doesn't take Ctrl+C on Windows."""
        while not self._done.wait(1):
            pass


class Fixer:
    """The build-fix agent of one build step: `round(...)` judges the last round, then runs the next; `close()` when
    it ends (any outcome) revokes the token and deletes its values file and the mailbox. `goal`: its BUILD-GOAL.md
    in the package (an iOS app's: agent/build-goal-ios.md), `note` a part put after it (an iPhone build's); `word`: the
    live screen's word between rounds."""

    def __init__(self, m: Migration, run: object, state: object, backend: object, relay: object,
                 build: Callable[[BuildService], tuple[bool, str]], goal: str = "agent/build-goal.md",
                 word: str = "android_build", note: str = ""):
        from harmonify.migration import agent_loop

        self.m, self.run, self.state, self.backend, self.relay = m, run, state, backend, relay
        self.goal, self.word, self.note = goal, word, note
        self.model, self.effort = agent_loop.run_settings(m)
        self.service = BuildService(lambda: build(self.service))
        self.progress = endings.Progress()
        self.last: tuple[str, dict, bool, int] | None = None
        self.last_error = ""
        self.token = ""
        self.mailbox: object = None
        self.skip: frozenset[str] = frozenset()

    def open(self) -> None:
        from harmonify.migration.relay import Mailbox

        self.token = self.relay.open_build(self.service.request)  # type: ignore[attr-defined]
        if getattr(self.backend, "sandboxed", False):
            self.mailbox = Mailbox(self.relay, self.m.data / "relay-build")  # type: ignore[arg-type]
            self.mailbox.start()  # type: ignore[attr-defined]

    def close(self) -> None:
        for step in (lambda: self.token and self.relay.revoke(self.token),  # type: ignore[attr-defined]
                     lambda: self.mailbox and self.mailbox.stop(),  # type: ignore[attr-defined]
                     *(functools.partial(files.unlink_beneath, self.m.build_copy, name) for name in LAUNCHERS),
                     lambda: files.unlink_beneath(self.m.data, system_env.agent_file(  # the values: the token
                         self.m.data, "build-fix").relative_to(self.m.data)),
                     lambda: files.unlink_beneath(self.m.build_copy, GOAL),
                     lambda: files.remove_tree(self.m.data, "relay-build")):  # a build still running ends with the run
            try:
                step()
            except Exception as e:  # each on its own: one failing never skips the next
                LOG.warning(f"build-fix cleanup: {e!r}")

    def round(self) -> Outcome:
        if self.last is not None and (out := self._judge()) is not None:
            return out
        return self._session()

    def _url(self) -> str:
        b = self.backend
        return b.api_url(b.login_kind(self.m))  # type: ignore[attr-defined]

    def _judge(self) -> Outcome | None:
        """The last round, after harmonify's build of it failed: CANNOT BUILD, the two counts, the account's stops,
        then the waits."""
        from harmonify.migration import agent_loop

        assert self.last is not None
        ending, info, changed, n = self.last
        self.last = None
        if (why := cannot(self.m.build_copy)) is not None:
            return Outcome(why="cannot", text=messages.shortened(masking.active().text(why), 300))
        self.last_error = "" if changed else str(info.get("text") or self.last_error)
        if (reason := self.progress.after(ending, changed)) is not None:  # type: ignore[arg-type]
            if reason == "no-progress":
                return Outcome(why="no_progress")
            raise Stop(reason, (self.last_error if reason == "crash-loop" else str(info.get("text") or ""))
                       .replace("\n", " "))
        agent_loop._wait_after(self.m, ending, info, self.state, f"build-wait:{n}", self._url(),  # type: ignore[arg-type]
                               "", "", self.progress.crash_wait(ending))  # type: ignore[arg-type]
        return None

    def _files(self) -> None:
        """BUILD-GOAL.md and the round's values for `harmonify-build`, written again before every round (the agent
        can't keep a changed one)."""
        from harmonify.migration import agent_loop

        copy = self.m.build_copy
        if self.mailbox is not None:
            channel = {"HARMONIFY_MAILBOX": f"{self.mailbox.folder} {self.token}"}  # type: ignore[attr-defined]
        else:
            channel = {"HARMONIFY_RELAY": f"{self.relay.port()} {self.token}"}  # type: ignore[attr-defined]
        values = channel | {"HARMONIFY_BUILD_COPY": str(copy), "HARMONIFY_SKIP": json.dumps(sorted(self.skip))}
        # through the pinned root (files.replace_beneath): never into a folder put in build-copy/'s place
        goal = b"".join((agent_loop.PKG / part).read_bytes() for part in (self.goal, self.note) if part)
        files.replace_beneath(copy, GOAL, goal, 0o644)
        agent_loop.write_values(self.m.data, "build-fix", values)
        for old in LAUNCHERS:  # a link there included
            files.unlink_beneath(copy, old)

    def _session(self) -> Outcome:
        from harmonify.android.build import DiskFull
        from harmonify.migration import agent_loop
        from harmonify.migration.activity import Activity
        from harmonify.migration.stream import StreamLog

        m, copy, backend, state = self.m, self.m.build_copy, self.backend, self.state
        if state is not None and agent_loop._disk_low(m, state):  # type: ignore[arg-type]
            raise DiskFull(Path(str(state.disk["path"])), int(state.disk["free"]))  # type: ignore[attr-defined]
        files.make_beneath(m.data, m.sessions.relative_to(m.data))
        # a stream name never reused (a lost record or a leftover file never makes two rounds share one): the next
        # number after the highest there, opened O_EXCL, before anything else sees n
        n = max((k for k, _ in records.build_streams(m.sessions)), default=0) + 1
        while True:
            stream = m.sessions / f"build-{n}.jsonl"
            try:
                out = os.fdopen(files.open_in(m.sessions, stream.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb")
                break
            except FileExistsError:
                n += 1
        unit = f"buildfix{n}"

        def drop() -> None:  # a round that never started leaves no stream behind for the report to show as not counted
            with contextlib.suppress(OSError):  # never instead of the error that ended the round
                out.close()
                files.unlink_beneath(m.sessions, stream.name)

        try:
            # what the AI tool's round needs, worked out now; a check that refuses ends the run, as a main round's
            try:
                agent_loop.prepare_round(m, backend, state, self._url(), f"build-wait:{n}", "build-fix")  # type: ignore[arg-type]
            except config.ConfigError as e:
                raise Stop("codex-check", agent_loop.check_text(e)) from None
            from harmonify.android import build

            build._record(m, agent_wrote=True)  # from now on harmonify's builds of build-copy/ are agent-written
            self.skip = frozenset(hidden(m))
            self._files()
            files.remove_tree(copy, ".harmonify/tmp")  # never through a link the agent planted at .harmonify
            files.make_beneath(copy, ".harmonify/tmp")
            before = snapshot(copy, self.skip)
            self.service.stop = None
            self.service.stopped.clear()
            network.forget()
            env = backend.env(m, "build-fix") | backend.effort_env(self.effort)  # type: ignore[attr-defined]
            try:  # the AI's commands in its sandbox: a dead route ends the run, as a main round's
                backend.check_commands(m, "build-fix", env)  # type: ignore[attr-defined]
            except config.ConfigError as e:
                raise Stop("codex-check", agent_loop.check_text(e)) from None
            cmd = backend.command(m, self.model, self.effort, "build-fix", unit=unit)  # type: ignore[attr-defined]
            saved = state.activity if state is not None else None  # type: ignore[attr-defined]
            activity = Activity(copy, None, backend)  # type: ignore[arg-type]
            activity.fix = True
            activity.set("round")
            if state is not None:
                state.activity, state.fixing = activity, n  # type: ignore[attr-defined]
            t0 = time.time()
        except BaseException:
            drop()
            raise
        LOG.info(f"build-fix round {n} start")
        code: int | str = "stopped"
        notice = ""
        replaced: files.Replaced | None = None  # build-copy/ swapped during the round: raised once the round is shut
        try:
            try:
                p = self.run.start(unit, cmd, cwd=copy, env=env, stdout=subprocess.PIPE,  # type: ignore[attr-defined]
                                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            except BaseException:
                drop()
                raise
            agent_loop.session_started(m, backend, "build-fix-round", stream, n=n)  # type: ignore[arg-type]
            streamlog = StreamLog(backend)  # type: ignore[arg-type]
            streamlog.began = time.monotonic()
            reader = threading.Thread(target=agent_loop._copy_stream, args=(p.stdout, out, streamlog.feed, activity),
                                      kwargs={"keep": backend.saved}, daemon=True, name=f"{unit}-stream")
            reader.start()
            if state is not None:
                state.attach(streamlog)  # type: ignore[attr-defined]
            try:
                url = self._url()
                code = self._wait(p, StallCheck(streamlog, lambda: network.reachable(url)))
                notice = streamlog.notice  # the tool's own words when the stall was seen
            finally:
                self.run.stop(unit, grace=10)  # type: ignore[attr-defined]
                reader.join(10)
                records.append(m, "build-fix-round", n=n, start=records.utc(t0), end=records.utc(),
                               exit=code, stream=stream.name, **streamlog.session_times())
                try:
                    files.remove_tree(copy, ".harmonify/tmp")  # the pinned root: never one put in its place
                except OSError:
                    pass
                except files.Replaced as e:
                    replaced = e
                with contextlib.suppress(Exception):
                    backend.after_round(m, streamlog.started, stream, "build-fix", code)  # type: ignore[attr-defined]
        finally:
            if state is not None:
                state.activity, state.fixing = saved, 0  # type: ignore[attr-defined]
                state.detach()  # type: ignore[attr-defined]
                state.activity.set(self.word)  # type: ignore[attr-defined]
        self.service.join()
        if replaced is not None:  # the build step falls back with its reason
            raise replaced
        if code == "refused":  # a requirement made the AI tool fall back from what harmonify asked
            raise Stop("codex-check", backend.round_refusal())  # type: ignore[attr-defined]
        if self.service.stop is not None:
            if isinstance(self.service.stop, (DiskFull, files.Replaced)):
                raise self.service.stop
            return Outcome(stop=self.service.stop)
        if code == "disk":
            raise DiskFull(Path(str(state.disk.get("path") or m.folder)), int(state.disk.get("free") or 0))  # type: ignore[union-attr]
        seen: list[str] = []

        def reach() -> bool:
            seen.append(network.state(self._url()))
            return seen[-1] in network.REACHABLE

        end = endings.ended(stream, backend)  # type: ignore[arg-type]
        ending, info = endings.classify(stream, code, end, reach, backend)  # type: ignore[arg-type]
        if code in ("network", "retrying"):
            info = {"text": notice, "fix": ""}
        if code == "retrying":  # the host reached: a proxy that starts asking for a login waits for it, as below
            reach()
        if ending == "crash" and backend.driver == "codex" and \
                (field := agent_loop._refused_setting(stream, backend)):  # type: ignore[arg-type]
            raise Stop("codex-config", field)
        if ending in ("normal", "crash") and (failure := backend.round_failure()):  # type: ignore[attr-defined]
            raise Stop("codex-check", failure)
        if ending == "crash" and seen[-1:] in (["login_refused"], ["login_needed"]):
            ending = "proxy-login"
        if backend.login_kind(m) in KEY_KINDS:  # type: ignore[attr-defined]
            ending = {"logged-out": "key-refused", "plan-limit": "credit"}.get(ending, ending)  # type: ignore[assignment]
        elif backend.name == "gpt" and ending == "credit":  # a ChatGPT plan's credits: its limit, as a main round's
            ending = "plan-limit"
        after = snapshot(copy, self.skip)
        LOG.info(f"build-fix round {n} ended: {ending}, {'changed' if after != before else 'no change'}"
                 + (f": {info['text']}" if info.get("text") else ""), extra={"cut": 400})
        if (apk := good_apk(m, after)) is not None:  # the agent's last build is this very project: no build again
            return Outcome(apk=apk)
        self.last = (ending, info, after != before, n)
        return Outcome()

    def _wait(self, p: subprocess.Popen, stalled: Callable[[], str] = lambda: "") -> int | str:
        """The round's exit code in 1 s steps: "stopped" when its build stopped it, "refused" when the AI tool's
        stream says it can't go on as harmonify asked, the word `stalled()` gives on a network stall, "disk"
        for a low disk (every 60 s), "timeout" at the 4 h hang guard."""
        from harmonify.migration import agent_loop

        end, steps = time.monotonic() + agent_loop.SESSION_SECONDS, 0
        while True:
            try:
                return p.wait(agent_loop.WAIT_STEP)
            except subprocess.TimeoutExpired:
                steps += 1
                if self.service.stopped.is_set():
                    return "stopped"
                if self.backend.round_refusal():  # type: ignore[attr-defined]
                    return "refused"
                if word := stalled():
                    return word
                if steps % agent_loop.DISK_EVERY == 0 and self.state is not None and \
                        agent_loop._disk_low(self.m, self.state):  # type: ignore[arg-type]
                    return "disk"
                if time.monotonic() >= end:
                    return "timeout"


def good_apk(m: Migration, snap: str) -> Path | None:
    """harmonify-data/android-build/ok.apk (an iOS app's: the ok.app folder) when its snapshot is `snap`."""
    folder = m.data / "android-build"
    try:
        same = (folder / "ok.snapshot").read_text(encoding="utf-8").strip() == snap
    except OSError:
        return None
    if same and (folder / "ok.apk").is_file():
        return folder / "ok.apk"
    return folder / "ok.app" if same and (folder / "ok.app").is_dir() else None


def keep_apk(m: Migration, apk: Path, snap: str) -> None:
    """The agent's successful build kept as harmonify-data/android-build/ok.apk with the snapshot taken when that build
    started: read through files.open_beneath from build-copy/, temp file then rename; the old snapshot goes
    first, so a kill never pairs a snapshot with another APK."""
    from harmonify.migration.hap_install import MAX_APK, copy_regular

    folder = config.private_dir(m.data / "android-build", own=True)
    files.unlink_beneath(m.data, "android-build/ok.snapshot")  # through the pinned harmonify-data/
    tmp = f"android-build/.ok-{os.getpid()}.apk"
    try:
        copy_regular(apk, m.data / tmp, m.build_copy, MAX_APK)
        files.rename_beneath(m.data, tmp, m.data, "android-build/ok.apk")
    finally:
        files.unlink_beneath(m.data, tmp)
    files.atomic_write(folder / "ok.snapshot", snap.encode(), mode=0o600, prefix=".ok-snapshot-")
