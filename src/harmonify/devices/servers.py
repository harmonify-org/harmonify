"""The program behind a running hdc/adb server, looked up on use. The tool runs that program, never a second one: an
adb of another version kills the server and starts its own, and a server of another user would receive the installs."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psutil

from harmonify.config import ConfigError
from harmonify.system.processes import UNREADABLE, listening, mine

HDC_PORT_ENV = "OHOS_HDC_SERVER_PORT"
ADB_PORT_ENV = "ANDROID_ADB_SERVER_PORT"
PORTS = {HDC_PORT_ENV: 8710, ADB_PORT_ENV: 5037}  # each server's variable and its default port


def _port(env: str, default: int) -> int:
    raw = os.environ.get(env) or str(default)
    if not (raw.isascii() and raw.isdigit() and 0 < int(raw) < 65536):
        raise ConfigError(f"{env} must be a port number (1-65535), not {raw!r}")
    return int(raw)


def hdc_port() -> int:
    return _port(HDC_PORT_ENV, PORTS[HDC_PORT_ENV])


def adb_port() -> int:
    return _port(ADB_PORT_ENV, PORTS[ADB_PORT_ENV])


@dataclass(frozen=True)
class Free:
    pass


@dataclass(frozen=True)
class Ours:
    path: Path


@dataclass(frozen=True)
class Unknown:
    why: str


def stop_own(tools: Path) -> None:
    """Stops harmonify's own hdc and adb servers, the ones whose program lies in the tool folder `tools`, each with
    that program (uninstall, and a move of the tool folder: a running program's file can't be moved or deleted on
    Windows, and a deleted one leaves a server nothing can reach). Others' servers are left alone."""
    root = Path(os.path.realpath(tools))
    for port, name, stop in ((hdc_port(), "hdc", "kill"), (adb_port(), "adb", "kill-server")):
        match server_program(port, name):
            case Ours(path) if root in Path(os.path.realpath(path)).parents:
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run([str(path), stop], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)


def server_program(port: int, name: str) -> Free | Ours | Unknown:
    """What listens on `port` (IPv4 or IPv6): nothing, this user's `name` program (a file that still exists), or
    something we must not touch."""
    try:
        pids = {pid for _, pid in listening({port})}
        if not pids:
            return Free()
        if None in pids:
            return Unknown("run by another user or not visible")
        if len(pids) > 1:
            return Unknown(f"held by several programs (pids {sorted(pids)})")
        pid = pids.pop()
        if not mine(psutil.Process(pid)):  # Windows: an elevated server can't be looked at (the except below)
            return Unknown("run by another user")
        if sys.platform == "linux":  # psutil's exe() strips " (deleted)"
            exe = os.readlink(f"/proc/{pid}/exe")
            if exe.endswith(" (deleted)") or not os.path.isfile(exe):
                return Unknown(f"a removed or replaced program ({exe})")
        else:  # Windows can't delete a running program's file; shortcut: macOS can, and psutil doesn't tell
            exe = psutil.Process(pid).exe()
    except (*UNREADABLE, OSError):
        return Unknown("run by another user or not visible")
    if Path(exe).name not in (name, name + ".exe"):
        return Unknown(f"another program ({exe})")
    return Ours(Path(exe))


def program(name: str, own: Path | None, port: int) -> Path:
    """The running server's program, else (nothing listens) `own` (the user's, or harmonify's own adb once
    installed); stops when the server isn't ours."""
    match server_program(port, name):
        case Ours(path):
            return path
        case Unknown(why):
            raise ConfigError(f"{name} server on port {port} is {why}; stop it, or start it as this user")
    if own is None or not own.is_file():
        raise ConfigError(f"{name} not found{f' at {own}' if own else ''}: set its folder in config.json")
    return own


def adb_env(program: Path) -> dict[str, str]:
    """What every process of `program` (an adb) gets on top of its environment: harmonify's own adb keeps its key in
    the tool folder, so on Linux its HOME is `<tools>/android-home` (adb reads only HOME for it). The user's
    adb, and Windows until its probe decides, get nothing."""
    from harmonify.toolchain import android_sdk  # not at import: hmfy reaches this module

    try:
        # resolved both sides: a tool folder setting through a link, or a relative one, is still harmonify's adb
        own = Path(program).resolve().is_relative_to(android_sdk.own_sdk().resolve())
    except (ConfigError, OSError):  # a tool folder that breaks a rule holds no adb of harmonify's
        own = False
    return {"HOME": str(android_sdk.made_home())} if own and sys.platform != "win32" else {}


def start_servers(log: Callable[[str], None], *names: str) -> None:
    """Starts the adb/hdc servers (`names`) from harmonify's own process, outside every unit: started first by a
    tool command, one would live in that session's unit and die with it, under its other users. They outlive the run
    and are shared, so they get an allowed-list environment. A failure is logged; the tool reports it when used."""
    from harmonify.agent.hmfy.settings import adb_path, hdc_cmd  # settings imports this module
    from harmonify.system import env as system_env
    from harmonify.system import host

    env = system_env.allowed()  # it holds both server ports
    for name in names:
        try:
            if name == "hdc":
                if isinstance(server_program(hdc_port(), "hdc"), Ours):
                    continue
                argv = [*hdc_cmd(), "start"]
                if host.quarantined(Path(argv[0])):  # its first run would wait, up to the 60 s below, on a macOS question
                    log(f"couldn't start the hdc server: macOS marks {argv[0]} as downloaded from the Internet")
                    continue
            else:
                argv = [str(adb := adb_path(start=False)), "start-server"]
            # no pipes: a server holding one open would hold this call until the timeout
            env_ = env | (adb_env(adb) if name == "adb" else {})
            if os.name == "nt":
                _start_windows(argv, env_)
            else:  # its own session: it outlives the run, and a Ctrl+C never reaches it
                subprocess.run(argv, env=env_, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=60, start_new_session=True)
        except (OSError, subprocess.TimeoutExpired, ConfigError) as e:
            log(f"couldn't start the {name} server: {e}")


def _start_windows(argv: list[str], env: dict[str, str]) -> None:
    """Its own hidden console and process group (a Ctrl+C never reaches it), and out of every job that lets it go:
    harmonify itself may run in one that ends with it (`uv run`'s, an ssh session's), and the server must outlive
    the run. A job that lets nothing go keeps it: it then lives as long as that job."""
    from harmonify.system import win32

    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    for extra in (subprocess.CREATE_BREAKAWAY_FROM_JOB, 0):
        try:
            subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=60, creationflags=flags | extra)
            return
        except OSError as e:
            if extra and isinstance(e, PermissionError):
                continue  # breakaway refused by the job harmonify runs in
            if (blocked := win32.sac_error(e, argv[0])) is not None:
                raise blocked from e
            raise
