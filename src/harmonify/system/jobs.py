"""Windows: every process a run starts lives in a Job Object only harmonify holds a handle on (KILL_ON_JOB_CLOSE, no
breakaway), so whatever ends harmonify, Windows ends everything they started. A child is created suspended and placed
in its job before it runs: none of its children can start outside it. Imported only on Windows (processes.Run)."""

from __future__ import annotations

import itertools
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import psutil

from harmonify.system import win32

CREATE_SUSPENDED = 0x4
# its own hidden console: Ctrl+C, Ctrl+Break and the window's events never reach the AI or its builds
FLAGS = CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW
EMULATOR_MUTEX = "Local\\harmonify-emulator-{}"  # held while this harmonify runs the emulator on that console port


def _popen(job: int, argv: list[str], **popen: Any) -> subprocess.Popen:
    """`argv` started suspended, placed in `job`, then resumed. A failed placement ends the suspended child before
    the error is raised; a start Smart App Control blocked names it (win32.sac_error)."""
    if popen.get("env") is not None:  # Windows names are case-insensitive: one key per name, uppercase
        popen["env"] = {k.upper(): v for k, v in popen["env"].items()}
    try:
        p = subprocess.Popen(argv, creationflags=popen.pop("creationflags", 0) | FLAGS, **popen)
    except OSError as e:
        if (blocked := win32.sac_error(e, argv[0])) is None:
            raise
        raise blocked from e
    try:
        win32.assign(job, int(p._handle))  # type: ignore[attr-defined]  # the handle: the PID could be reused
        psutil.Process(p.pid).resume()
    except BaseException:
        p.kill()
        p.wait()
        raise
    return p


def _end(job: int) -> bool:
    """Ends every process in `job` and closes it; whether they were all gone within 10 s. Waited on the processes
    themselves, opened before the end: the job stops counting a process the moment it is told to end. One harmonify
    may not open (another account's, as the sandbox's) is watched by its ID instead; never an error."""
    handles: list[int] = []
    try:
        others = []
        for pid in win32.job_pids(job):
            if h := win32.process_handle(pid):
                handles.append(h)
            else:
                others.append(pid)
        win32.terminate(job)
        deadline = time.monotonic() + 10
        gone = all(win32.wait_handle(h, deadline - time.monotonic()) for h in handles)
        # shortcut: an ID another process reuses within the 10 s is waited out; only for processes we can't open
        while others and time.monotonic() < deadline:
            others = [pid for pid in others if psutil.pid_exists(pid)]
            if others:
                time.sleep(0.05)
        return gone and not others
    finally:
        for h in handles:
            win32.close(h)
        win32.close(job)


def run(argv: list[str], timeout: float, **popen: Any) -> subprocess.CompletedProcess[str]:
    """subprocess.run for one command in its own job, output captured as UTF-8: a timeout, Ctrl+C or the caller's
    own end ends everything it started."""
    job = win32.job()
    try:
        p = _popen(job, argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                   **popen)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            win32.terminate(job)  # the whole tree: a grandchild holding the pipes would hold communicate()
            out, err = p.communicate()
            raise subprocess.TimeoutExpired(argv, timeout, out, err) from None
        return subprocess.CompletedProcess(argv, p.returncode, out, err)
    finally:
        win32.close(job)


class Run:
    """One start of a migration on Windows: each unit (`session<N>`, `buildfix<N>`, `inventory<N>`, `emulator`, `install`,
    `final-build`, `forward`) in its own job.

    shortcut: there is no polite phase (stop() ends the job at once; `grace` is unused). Upgrade path: a
    console-attach helper that sends Ctrl+C, if a torn file ever appears after a stopped round."""

    def __init__(self, work: Path):
        self.work = work
        self._jobs: dict[str, int] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._mutexes: dict[str, int] = {}
        self._forwards = itertools.count(1)  # the mailbox's threads start them at once

    def open(self) -> None:
        """Nothing to check or sweep: a job ends with harmonify, so no run leaves anything behind."""

    def start(self, name: str, argv: list[str], *, tag: str = "", **popen: Any) -> subprocess.Popen:
        """Starts `argv` in a new job named `name`; the emulator's console port `tag` is announced through its
        mutex (processes.emulator_ports). `forward` (a device command run for a sandboxed AI tool, relay.forwarder):
        each in a job of its own, never stopped by name; finished ones are closed here, the rest with the run."""
        if name == "forward":
            for done in [k for k in list(self._jobs) if k.startswith("forward") and not self.running(k)]:
                self.stop(done, 0)
            name = f"forward{next(self._forwards)}"
        elif name not in ("emulator", "install", "final-build", "build", "wda") and \
                not re.fullmatch(r"(?:session|buildfix|inventory)\d+", name):
            raise ValueError(f"not a unit name: {name!r}")
        self.stop(name, 0)  # a restart never leaves the old job open
        job = win32.job()
        try:
            p = _popen(job, argv, **popen)
        except BaseException:
            win32.close(job)
            raise
        self._procs[name] = p  # first: a forward clean-up in another thread never takes a job without its process
        self._jobs[name] = job
        if name == "emulator" and tag:
            self._mutexes[name] = win32.hold_mutex(EMULATOR_MUTEX.format(tag))
        return p

    def stop(self, name: str, grace: float) -> None:
        job, mutex = self._jobs.pop(name, None), self._mutexes.pop(name, None)
        try:
            if job is None:
                return
            if not _end(job):
                from harmonify.system.processes import _say

                _say(f"{name} still has processes 10 s after it was ended")
        finally:  # after the end: the emulator counts as harmonify's (emulator_ports) until its processes are gone
            if mutex is not None:
                win32.close(mutex)
        p = self._procs.pop(name) if name.startswith("forward") else self._procs[name]  # forwards: no pile of handles
        try:
            p.wait(1)
        except subprocess.TimeoutExpired:
            pass

    def running(self, name: str) -> bool:
        p = self._procs.get(name)
        return p is not None and p.poll() is None

    def close(self) -> None:
        for name in list(self._jobs):
            self.stop(name, 0)
