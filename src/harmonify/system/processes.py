"""Every process a run starts lives in a systemd user unit inside one slice per start, so ending a session, the run,
or a run killed outright (through a pipe watcher, or the next start's leftover sweep) ends all it started. Windows:
a Job Object per unit instead (harmonify.system.jobs), which Windows ends with harmonify."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import itertools
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil

from harmonify import config

NEEDS = "harmonify needs a systemd user session and Linux 5.14 or newer"
TIMEOUT = 30  # every systemd call: a hung manager must never hang a stop
# A process psutil can't read: gone, another user's, or (psutil 7.2.2 on macOS) RuntimeError when the kernel refuses
# without saying why (Xcode's DTServiceHub's sockets), SystemError when it exits while its arguments or environment are
# read (giampaolo/psutil#3024)
UNREADABLE = (psutil.Error, RuntimeError, SystemError)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def top() -> str:
    """This settings folder's unit namespace: a test's or a second install's folder never sees another's units."""
    return "harmonify" + _hash(str(config.config_dir().resolve()))[:8]


def mig_id(work: Path) -> str:
    return _hash(str(work.resolve()))[:12]


def run_slices(t: str) -> list[tuple[str, str]]:
    """(migration, slice) of every run slice loaded in namespace `t`. Run slices are `<top>_<mig>_<nonce>.slice`:
    underscores don't nest, so no parent slice is ever made (one would stay listed, empty, after the run)."""
    names = _systemctl("list-units", "--all", "--plain", "--no-legend", f"{t}_*.slice").split()
    return [(m[1], n) for n in names if (m := re.fullmatch(rf"{t}_([0-9a-f]{{12}})_[0-9a-f]{{8}}\.slice", n))]


def sweep_namespace() -> None:
    """Ends every run slice of this settings folder's namespace, without taking any lock. The caller holds the shared
    lock (harmonify.migration.index.shared): no run of this settings folder is alive then, so each one is left by a
    killed run. Another settings folder's units are in another namespace and never touched. Windows: nothing to end
    (a killed run's jobs ended with it). macOS: the dead runs' listings (harmonify.system.macrun)."""
    if os.name == "nt":
        return
    if sys.platform == "darwin":
        from harmonify.system import macrun

        return macrun.sweep()
    for _, name in run_slices(top()):
        _kill(name)


def _say(text: str) -> None:
    """On stderr, and in the migration's log when this process writes one (harmonify.migration.log)."""
    with contextlib.suppress(OSError):  # a closed terminal
        print(f"harmonify: {text}", file=sys.stderr)
    logging.getLogger("harmonify.system").warning(text)


def _call(argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    """Runs a systemd command within TIMEOUT; None (and a line on stderr) when it can't run or hangs."""
    try:
        return subprocess.run(argv, capture_output=True, encoding="utf-8", timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        _say(f"{' '.join(argv[:3])}: {type(e).__name__}")
        return None


def _systemctl(*args: str) -> str:
    r = _call(["systemctl", "--user", *args])
    return r.stdout if r else ""


def _own_cgroup() -> str | None:
    """This process's cgroup2 path (the `0::` line of /proc/self/cgroup)."""
    lines = Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines()
    return next((line[3:] for line in lines if line.startswith("0::")), None)


def _cgroup_root() -> Path | None:
    """The cgroup2 mount holding this process's own cgroup, or None."""
    if _own_cgroup() is None:
        return None
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        fields, _, fs = line.partition(" - ")
        if fs.split()[0] == "cgroup2":
            return Path(fields.split()[4])  # shortcut: the first cgroup2 mount; a container with two needs matching
    return None


def _kill(unit: str) -> None:
    """Ends everything in `unit`'s cgroup, non-unit sub-cgroups included, waits until it is empty (at most 10 s), then
    stops the unit (an emptied slice stays active otherwise) and waits until it is inactive (at most 10 s more): a
    stop still queued on a migration's slice would refuse or stop the new run's units started under it."""
    cg = _systemctl("show", "-p", "ControlGroup", "--value", unit).strip()
    if not cg:
        return  # gone, or systemd didn't answer
    if not cg.endswith("/" + unit):
        return _say(f"{unit}'s cgroup is {cg}, not its own; left alone")
    root = _cgroup_root()
    path = root / cg.lstrip("/") if root else None
    try:
        if path:
            (path / "cgroup.kill").write_text("1", encoding="utf-8")
    except OSError:
        path = None
    if path is None:  # e.g. a private cgroup namespace sees other paths
        _say(f"can't write {unit}'s cgroup.kill; asking systemd to kill it")
        _systemctl("kill", "--signal=SIGKILL", unit)
    else:
        end = time.monotonic() + 10
        while time.monotonic() < end:
            try:
                if "populated 0" in (path / "cgroup.events").read_text(encoding="utf-8"):
                    break
            except FileNotFoundError:
                break
            time.sleep(0.05)
        else:
            _say(f"{unit} still has processes 10 s after it was killed")
    _systemctl("stop", "--no-block", unit)  # our own bounded wait, never systemd's stop timers
    end = time.monotonic() + 10
    while _systemctl("show", "-p", "ActiveState", "--value", unit).strip() not in ("inactive", "failed", ""):
        if time.monotonic() >= end:
            return _say(f"{unit} is still stopping 10 s after it was stopped")
        time.sleep(0.05)


EMULATOR_PORTS = range(5554, 5586, 2)  # the console ports adb finds emulators on


def emulator_ports(active: bool = False) -> list[int] | None:
    """Console ports of harmonify's emulators in any settings folder's namespace (only running ones when `active`,
    else every loaded unit; one whose name ends in no port counts as 0); None when systemd didn't answer. Windows: the
    ports whose mutex a harmonify process holds (harmonify.system.jobs); macOS: whose lock one holds (macrun)."""
    if sys.platform == "darwin":
        from harmonify.system import macrun

        return macrun.emulator_ports()
    if os.name == "nt":
        from harmonify.system import jobs, win32

        return [p for p in EMULATOR_PORTS if win32.mutex_exists(jobs.EMULATOR_MUTEX.format(p))]
    r = _call(["systemctl", "--user", "list-units", "--state=active" if active else "--all", "--plain", "--no-legend",
               "harmonify*-emulator*.scope"])
    if not r or r.returncode:
        return None
    units = [line.split()[0] for line in r.stdout.splitlines() if line.strip()]
    return [int(m[1]) if (m := re.search(r"-emulator\d+-(\d+)\.scope$", u)) else 0 for u in units]


def mine(p: psutil.Process) -> bool:
    """`p` runs as this OS user. psutil.Error when it can't be looked at (another user's; on Windows an elevated
    one)."""
    if os.name == "nt":
        return p.username() == psutil.Process().username()
    return p.uids().real == os.getuid()


def listening(ports: set[int]) -> list[tuple[int, int | None]]:
    """The TCP listeners on `ports` (IPv4 or IPv6) as (port, pid); pid None when it isn't visible (another user's).
    macOS shows other users' sockets only to root: there this user's processes are asked one by one, and a port
    that takes a loopback connection with no listener of ours is someone else's."""
    def listens(c: Any) -> bool:
        return c.status == psutil.CONN_LISTEN and bool(c.laddr) and c.laddr.port in ports
    if sys.platform != "darwin":
        return [(c.laddr.port, c.pid) for c in psutil.net_connections("tcp") if listens(c)]
    def scan() -> list[tuple[int, int | None]]:
        found: list[tuple[int, int | None]] = []
        for p in psutil.process_iter():
            with contextlib.suppress(*UNREADABLE):
                if mine(p):
                    found += [(c.laddr.port, p.pid) for c in p.net_connections("tcp") if listens(c)]
        return found
    found = scan()
    answered = {port for port in ports - {port for port, _ in found} if _answers(port)}
    if answered:  # one of ours may have started listening after the scan: scanned again before it reads as another's
        found = scan()
    ours = {port for port, _ in found}
    return found + [(port, None) for port in sorted(answered - ours)]


def _answers(port: int) -> bool:
    """Something listens on the loopback `port` (IPv4, then IPv6): a connection is taken. Never a bind test: a socket
    bound without listening (or one closing) would read as a listener."""
    import socket

    for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        with contextlib.suppress(OSError), socket.socket(family, socket.SOCK_STREAM) as s:  # no IPv6: OSError
            s.settimeout(1)
            if s.connect_ex((address, port)) == 0:
                return True
    return False


def check_supervision(timeout: float = TIMEOUT) -> str | None:
    """None when a systemd user unit can be started and this process's cgroup can be killed as a whole (cgroup.kill:
    Linux 5.14); else what failed, '' when nothing says more (NEEDS is the requirement). macOS: a unit's processes
    can be followed (macrun.check)."""
    if sys.platform == "darwin":
        from harmonify.system import macrun

        return macrun.check()
    try:
        r = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", "true"],
                           capture_output=True, encoding="utf-8", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"systemd-run: {type(e).__name__}"
    if r.returncode:
        return (r.stderr.strip().splitlines() or [""])[0]
    own, root = _own_cgroup(), _cgroup_root()
    if not (own and root and (root / own.lstrip("/") / "cgroup.kill").exists()):
        return ""
    return None


class Run:
    """One start of a migration: `open()`, `start()`/`stop()` sessions and the emulator, `close()`."""

    def __init__(self, work: Path):
        self.work = work
        self.mig = mig_id(work)
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._units: dict[str, str] = {}
        self._emulators = 0
        self._installs = 0
        self._forwards = itertools.count(1)  # the mailbox's threads start them at once
        self._watcher: subprocess.Popen[bytes] | None = None
        self._pipe = -1
        self._expand: list[str] = []
        self._base = ""

    def open(self) -> None:
        """Checks the requirements, ends leftovers (sweep_namespace), starts the watcher. The caller holds the shared
        lock (harmonify.migration.index.shared): the loop and scaffold.install do."""
        if not sys.platform.startswith("linux"):
            raise config.ConfigError(f"harmonify runs migrations on Linux only for now ({sys.platform}: step 7)")
        if (why := check_supervision()) is not None:
            raise config.ConfigError(NEEDS + (f" ({why})" if why else ""))
        version = re.match(r"systemd (\d+)", _systemctl("--version"))
        self._expand = ["--expand-environment=no"] if version and int(version[1]) >= 254 else []
        sweep_namespace()
        self._base = f"{top()}_{self.mig}_{secrets.token_hex(4)}"
        r, self._pipe = os.pipe()
        self._watcher = subprocess.Popen(
            [sys.executable, "-I", "-m", "harmonify.system.processes", "--watch", f"{self._base}.slice"],
            stdin=r, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        os.close(r)

    def _systemd_run(self, *argv: str, slice_: str = "", unit: str = "") -> list[str]:
        named = [f"--slice={slice_}", f"--unit={unit}"] if unit else []
        return ["systemd-run", "--user", "--scope", "--quiet", "--collect", *self._expand, *named, "--", *argv]

    def start(self, name: str, argv: list[str], *, tag: str = "", **popen: Any) -> subprocess.Popen[bytes]:
        """Starts `argv` in its own unit: `session<N>` (and the build-fix agent's `buildfix<N>`, the feature list's
        `inventory<N>`) in its own slice, `emulator` in the run slice (its console port as `tag`, at the end of the
        unit's name, where the tool reads it), `install`, `final-build` (harmonify's own final build), `build` (the
        Android build), `wda` (WebDriverAgent) and `forward` (a device command run for a sandboxed AI
        tool, relay.forwarder) in the run slice."""
        if name == "emulator":
            self._emulators += 1  # a restart never reuses a name still unloading
            slice_ = f"{self._base}.slice"
            unit = self._units[name] = f"{self._base}-emulator{self._emulators}{'-' + tag if tag else ''}.scope"
        # the original app's install (agent_loop._install_original), harmonify's own final build, the Android build,
        # WebDriverAgent's build or its run
        elif name in ("install", "final-build", "build", "wda"):
            self._installs += 1
            slice_ = f"{self._base}.slice"
            unit = self._units[name] = f"{self._base}-{name}{self._installs}.scope"
        elif name == "forward":  # never stopped by name: the run slice ends it
            slice_ = f"{self._base}.slice"
            unit = f"{self._base}-forward{next(self._forwards)}.scope"
        elif m := re.fullmatch(r"(session|buildfix|inventory)(\d+)", name):  # a round of an agent, a list pass
            kind = m[1][0]  # s, b, i
            slice_ = self._units[name] = f"{self._base}-{kind}{m[2]}.slice"
            unit = f"{self._base}-{kind}{m[2]}.scope"
        else:
            raise ValueError(f"not a unit name: {name!r}")
        # systemd-run starts without the program and only exits 1: raised here, as the other systems' starts do
        # (a relative path is the child's, from its own folder)
        program = os.path.join(popen.get("cwd") or ".", argv[0]) if os.path.dirname(argv[0]) else argv[0]
        if shutil.which(program, path=(popen.get("env") or os.environ).get("PATH")) is None:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), argv[0])
        p = self._procs[name] = subprocess.Popen(self._systemd_run(*argv, slice_=slice_, unit=unit),
                                                 start_new_session=True, **popen)
        return p

    def stop(self, name: str, grace: float) -> None:
        """SIGTERM first (a session ends its own commands), then ends whatever is left of its unit."""
        p = self._procs.get(name)
        if p is None:
            return
        p.send_signal(signal.SIGTERM)  # polls first: a reaped PID is never hit
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(grace)
        _kill(self._units[name])
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.wait(1)

    def running(self, name: str) -> bool:
        p = self._procs.get(name)
        return p is not None and p.poll() is None

    def close(self) -> None:
        """Ends the run slice, then lets the watcher go (its kill then finds nothing)."""
        if self._watcher is None:
            return
        _kill(f"{self._base}.slice")
        for p in self._procs.values():
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(1)
        os.close(self._pipe)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._watcher.wait(5)
        self._watcher = None


def _watch(slice_: str) -> None:
    """Kills `slice_` when stdin (a pipe only the run holds open) ends: the run ended or was killed outright."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    while os.read(0, 4096):
        pass
    _kill(slice_)


if os.name == "nt":
    from harmonify.system.jobs import Run  # noqa: F401, F811  (the Windows Run, imported from here)
elif sys.platform == "darwin":
    from harmonify.system.macrun import Run  # noqa: F401, F811  (the macOS Run, imported from here)


if __name__ == "__main__" and sys.argv[1:2] == ["--watch"]:
    _watch(sys.argv[2])
