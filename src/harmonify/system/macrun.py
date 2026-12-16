"""macOS: a run's processes without cgroups or jobs. Each unit starts in its own session and process group, with
HARMONIFY_RUN=<run id>:<unit> in its environment (marker). A watcher thread remembers every descendant as (pid, create
time), also those re-parented to launchd, in <settings>/runs/<run id>.json; the run holds <run id>.lock (flock) while it
lives (a lock of its own: the listing is replaced as it grows, and a lock on a replaced file would be on nothing).
A run killed outright: its watcher process ends what the file lists when its pipe closes; both killed: the next
start's sweep does, also ending this user's processes whose environment names that run (or a plain <run id>, an older
harmonify's marker). A process is only ended when its create time matches, so a reused PID is never hit.

shortcut: a process that double-forks and leaves its session between two polls escapes until the next sweep if its
environment can't be read: it was cleared, or the program is one of macOS's own (/bin/sh, /bin/sleep), whose
environment macOS hides; node, Java, Gradle and the AI tools show theirs. adb and hdc servers start outside units on
purpose (servers.start_servers), without the marker."""

from __future__ import annotations

import contextlib
import fcntl
import functools
import itertools
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import psutil

MARKER = "HARMONIFY_RUN"
POLL = 1.0  # seconds between two looks at the units' process trees
MARKED_EVERY = 5  # polls between two looks at this user's processes' environments (re-parented ones)
EMULATOR_LOCK = "harmonify-emulator-{}.lock"  # held while this harmonify runs the emulator on that console port
_current = ""  # this process's open run: Codex's commands get it in their environment table (codex.Limits)


def current() -> str:
    return _current


def marker(run: str, unit: str) -> str:
    """The marker of `run`'s unit `unit`: its processes inherit it, so one that left the unit is still found as its."""
    return f"{run}:{unit}"


def _unit(value: str | None, run: str) -> str | None:
    """The unit a marker names when it is `run`'s ("" for a plain run id, an older harmonify's), else None."""
    if value == run:
        return ""
    head, sep, unit = (value or "").partition(":")
    return unit if sep and head == run else None


def runs_dir() -> Path:
    from harmonify import config

    return config.private_dir(config.config_dir() / "runs", own=True)


@functools.cache
def ports_dir() -> Path:
    """One place per user, whatever the environment says (env -i or an IDE can change TMPDIR): two settings folders
    never take one console port, as the Windows mutex works per session."""
    if not (out := os.confstr(65537)):  # _CS_DARWIN_USER_TEMP_DIR (getconf DARWIN_USER_TEMP_DIR)
        raise OSError("macOS names no temporary folder for this user (_CS_DARWIN_USER_TEMP_DIR)")
    return Path(out)


def _same(pid: int, created: float) -> psutil.Process | None:
    """The process `pid` when it is still the one created at `created`; None once it ended or the PID was reused."""
    try:
        p = psutil.Process(pid)
        return p if abs(p.create_time() - created) < 0.01 else None
    except psutil.Error:
        return None


def _kill(p: psutil.Process) -> None:
    with contextlib.suppress(psutil.Error):
        p.kill()


def _marked(run: str) -> list[tuple[psutil.Process, str]]:
    """This user's processes whose environment names `run`, each with its unit (_unit; psutil reads one's own
    processes' environments)."""
    from harmonify.system.processes import UNREADABLE, mine

    out = []
    for p in psutil.process_iter():
        with contextlib.suppress(*UNREADABLE):
            if mine(p) and (unit := _unit(p.environ().get(MARKER), run)) is not None:
                out.append((p, unit))
    return out


def _read(listing: Path) -> list[tuple[int, float]]:
    try:
        return [(int(pid), float(created)) for pid, created in json.loads(listing.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


def _end(listing: Path) -> None:
    """Ends what `listing` names that is still the same process, and this user's processes marked with its run."""
    for pid, created in _read(listing):
        if p := _same(pid, created):
            _kill(p)
    for p, _ in _marked(listing.stem):
        _kill(p)


def sweep() -> None:
    """Ends what every dead run of this settings folder left: one whose lock is free (a live run holds its own). The
    caller holds the shared lock (harmonify.migration.index.shared)."""
    for lock in runs_dir().glob("*.lock"):
        if not re.fullmatch(r"[0-9a-f]{16}", lock.stem):
            continue
        try:
            fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:  # a live run's
                continue
            _end(listing := lock.with_suffix(".json"))
            for f in (listing, lock):
                with contextlib.suppress(OSError):
                    f.unlink()
        finally:
            os.close(fd)


def check() -> str | None:
    """None when a unit's processes can be followed: a short child started in its own session with a marker shows
    the marker in its environment and leads its own group, as psutil reads them; else what failed. Only that child is
    ended, by its pid."""
    try:
        p = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"], env={MARKER: "check"},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    except OSError as e:
        return f"start: {type(e).__name__}"
    try:
        end = time.monotonic() + 1  # before its exec (just after Popen) the child's environment is still the parent's
        while (found := psutil.Process(p.pid).environ().get(MARKER)) != "check" and time.monotonic() < end:
            time.sleep(0.02)
        group = os.getpgid(p.pid)
    except (psutil.Error, OSError) as e:
        return f"psutil: {type(e).__name__}"
    finally:
        p.kill()
        p.wait()
    return None if found == "check" and group == p.pid else f"marker {found!r}, group {group} of {p.pid}"


def emulator_ports() -> list[int]:
    """The console ports whose lock a harmonify process holds (any settings folder of this user)."""
    from harmonify.system.processes import EMULATOR_PORTS

    held, folder = [], ports_dir()
    for port in EMULATOR_PORTS:
        try:
            fd = os.open(folder / EMULATOR_LOCK.format(port), os.O_RDWR | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held.append(port)
        finally:
            os.close(fd)
    return held


class Run:
    """One start of a migration on macOS: each unit (`session<N>`, `buildfix<N>`, `inventory<N>`, `emulator`,
    `install`, `final-build`, `build`, `forward`) in its own session and process group."""

    def __init__(self, work: Path):
        self.work = work
        self.id = ""
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._seen: dict[str, set[tuple[int, float]]] = {}
        self._ports: dict[str, int] = {}
        self._forwards = itertools.count(1)  # the mailbox's threads start them at once
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None
        self._watcher: subprocess.Popen[bytes] | None = None
        self._pipe = -1
        self._fd = -1
        self._listing: Path | None = None
        self._written: list[tuple[int, float]] = []

    def open(self) -> None:
        """Ends a dead run's leftovers (sweep), takes this run's listing, starts the watcher process and thread. The
        caller holds the shared lock (harmonify.migration.index.shared)."""
        global _current
        sweep()
        self.id = secrets.token_hex(8)
        self._listing = runs_dir() / f"{self.id}.json"
        self._fd = os.open(self._listing.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                           0o600)
        fcntl.flock(self._fd, fcntl.LOCK_EX)
        self._write([])
        r, self._pipe = os.pipe()
        self._watcher = subprocess.Popen([sys.executable, "-I", "-m", "harmonify.system.macrun", "--watch",
                                          str(self._listing)], stdin=r, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, start_new_session=True)
        os.close(r)
        _current = self.id
        self._thread = threading.Thread(target=self._watch, daemon=True, name="macrun")
        self._thread.start()

    def _write(self, entries: list[tuple[int, float]]) -> None:
        assert self._listing is not None
        tmp = self._listing.with_suffix(".tmp")
        tmp.write_text(json.dumps(entries), encoding="utf-8")
        os.replace(tmp, self._listing)  # never half a list for a watcher reading it after a kill -9

    def _look(self, marked: bool) -> None:
        """Remembers every descendant of each running unit (and when `marked`, this user's processes carrying the run's
        marker: ones re-parented to launchd, under the unit their marker names, else "marked"); the listing is rewritten
        when it changed (a restarted unit's new set can be as long as the old one)."""
        with self._lock:
            for name, p in list(self._procs.items()):
                if p.poll() is not None:
                    continue
                with contextlib.suppress(psutil.Error):
                    root = psutil.Process(p.pid)
                    for c in [root, *root.children(recursive=True)]:
                        with contextlib.suppress(psutil.Error):
                            self._seen[name].add((c.pid, c.create_time()))
            if marked:
                for c, unit in _marked(self.id):
                    with contextlib.suppress(psutil.Error):
                        self._seen.setdefault(unit if unit in self._seen else "marked", set()).add(
                            (c.pid, c.create_time()))
            entries = sorted({e for seen in self._seen.values() for e in seen})
            if entries != self._written:
                self._write(entries)
                self._written = entries

    def _watch(self) -> None:
        for n in itertools.count(1):
            if self._done.wait(POLL):
                return
            with contextlib.suppress(OSError):
                self._look(n % MARKED_EVERY == 0)

    def start(self, name: str, argv: list[str], *, tag: str = "", **popen: Any) -> subprocess.Popen[bytes]:
        """Starts `argv` as unit `name` in its own session, the unit's marker in its environment; the emulator's
        console port `tag` is announced through its lock (processes.emulator_ports)."""
        if name == "forward":
            for done in [k for k in list(self._procs) if k.startswith("forward") and not self.running(k)]:
                self.stop(done, 0)  # no pile of finished ones
            name = f"forward{next(self._forwards)}"
        elif name not in ("emulator", "install", "final-build", "build", "wda") and \
                not re.fullmatch(r"(?:session|buildfix|inventory)\d+", name):
            raise ValueError(f"not a unit name: {name!r}")
        self.stop(name, 0)  # a restart never leaves the old one running
        env = dict(os.environ if popen.get("env") is None else popen["env"]) | {MARKER: marker(self.id, name)}
        popen = {k: v for k, v in popen.items() if k != "env"}
        with self._lock:
            p = subprocess.Popen(argv, start_new_session=True, env=env, **popen)
            self._procs[name] = p
            self._seen[name] = set()
            with contextlib.suppress(psutil.Error):
                self._seen[name].add((p.pid, psutil.Process(p.pid).create_time()))
        if name == "emulator" and tag:
            fd = os.open(ports_dir() / EMULATOR_LOCK.format(tag), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            for _ in range(20):  # a port probe (emulator_ports) holds it for an instant
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.05)
            else:
                logging.getLogger("harmonify.system").warning(
                    f"the emulator's console port {tag} couldn't be marked as this run's; another harmonify may take it")
            self._ports[name] = fd
        return p

    def _group(self, name: str, p: subprocess.Popen[bytes]) -> bool:
        """Whether unit `name`'s process group (leader `p`) is still the unit's: its leader not reaped yet (its pid
        can't be reused), or, its pid free, a member of the group with that id the unit had: remembered (same create
        time) or carrying the unit's marker (one no poll saw). A free pid alone isn't enough: another process of the
        user's may have had it since, led a group with it and left a member there, which a signal to the group would
        hit. A pid in use again is another process.
        shortcut: the group can change hands between this look and the signal (its last member's exit and the pid
        taken in between, an instant); a signal per member would close that but miss the ones whose environment
        macOS hides."""
        if p.poll() is None:
            return True
        if psutil.pid_exists(p.pid):
            return False
        from harmonify.system.processes import UNREADABLE

        with self._lock:
            seen = set(self._seen.get(name, ()))
        for pid in psutil.pids():
            with contextlib.suppress(*UNREADABLE, OSError):
                if os.getpgid(pid) == p.pid and (any(_same(*e) for e in seen if e[0] == pid) or psutil.Process(
                        pid).environ().get(MARKER) == marker(self.id, name)):
                    return True
        return False

    def stop(self, name: str, grace: float) -> None:
        """SIGTERM to its group first (a session ends its own commands), `grace` to end, then SIGKILL to the group and
        to every process of it remembered and still the same, also the ones carrying its marker (a daemon it left);
        the group only while it is still the unit's (_group).
        A finished unit is forgotten: its pid is free for any process from then on."""
        p = self._procs.get(name)
        if p is None:
            return
        if p.poll() is None:
            with contextlib.suppress(OSError):
                self._look(False)  # while the tree is whole: a child that left the group since the last poll
            with contextlib.suppress(OSError):
                os.killpg(p.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(grace)
        with contextlib.suppress(OSError):
            self._look(True)  # the last children it made before the end, and what left it with its marker
        if self._group(name, p):  # a group whose leader ended still holds its pgid until its last member
            with contextlib.suppress(OSError):
                os.killpg(p.pid, signal.SIGKILL)
        with self._lock:
            for pid, created in self._seen.get(name, ()):
                if c := _same(pid, created):
                    _kill(c)
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(1)
        if (fd := self._ports.pop(name, None)) is not None:  # after the end: the port is harmonify's until then
            os.close(fd)
        if p.poll() is not None:
            with self._lock:
                if self._procs.get(name) is p:
                    del self._procs[name]
                    self._seen.pop(name, None)

    def running(self, name: str) -> bool:
        p = self._procs.get(name)
        if p is not None and p.poll() is not None and name in self._ports:
            self.stop(name, 0)  # an emulator that ended on its own: its leftovers end, its port is free again
        return p is not None and p.poll() is None

    def close(self) -> None:
        """Ends every unit and whatever carries the run's marker, then lets the watcher go (its end finds nothing)."""
        global _current
        if self._listing is None:
            return
        for name in list(self._procs):
            self.stop(name, 0)
        self._done.set()
        if self._thread is not None:
            self._thread.join(5)
        for c, _ in _marked(self.id):
            _kill(c)
        if self._pipe >= 0:  # an open that failed early made no pipe, or no lock (below)
            os.close(self._pipe)
        if self._watcher is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._watcher.wait(5)
        for f in (self._listing, self._listing.with_suffix(".lock")):
            with contextlib.suppress(OSError):
                f.unlink()
        if self._fd >= 0:
            os.close(self._fd)
        self._listing, _current = None, ""


def _watch(listing: str) -> None:
    """Ends what `listing` names when stdin (a pipe only the run holds open) ends: the run ended or was killed."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    while os.read(0, 4096):
        pass
    _end(Path(listing))
    for f in (Path(listing), Path(listing).with_suffix(".lock")):  # the run's lock went with the run
        with contextlib.suppress(OSError):
            f.unlink()


if __name__ == "__main__" and sys.argv[1:2] == ["--watch"]:
    _watch(sys.argv[2])
