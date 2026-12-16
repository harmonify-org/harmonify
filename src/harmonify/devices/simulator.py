"""The iOS Simulator the original iOS app runs in: one made for the run, deleted at its end, with Xcode's
`xcrun simctl`. A booted Simulator belongs to launchd (CoreSimulatorService), not to the run's processes, so ending
those never ends it: `end()` deletes what this process made, `sweep()` what a killed run left. This user's
Simulators are one set for every settings folder (each has its own shared lock), so the process that makes one holds
its lock (LOCK, in this user's temp folder) until it is deleted: the sweep takes only those whose lock is free."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
from pathlib import Path

from harmonify import config
from harmonify.toolchain.xcode import Runtime, Xcode

PREFIX = "harmonify-"  # + 8 hex: every Simulator harmonify makes is named so
OURS = re.compile(re.escape(PREFIX) + "[0-9a-f]{8}")  # sweep() deletes only these, never a user's "harmonify-demo"
BOOT_SECONDS = 600
PNG = b"\x89PNG\r\n\x1a\n"
LOCK = "harmonify-simulator-{}.lock"  # + its name: held by the harmonify process that made it, while it lives
_display: dict[str, tuple[str, ...]] = {}  # a Simulator's UDID: the display argument its screenshots took (shoot)
_made: dict[str, tuple[Xcode, Path, int]] = {}  # this process's Simulators (UDID: its Xcode, its held lock), end()'s


def _locks() -> Path:
    """This user's temp folder, whatever the environment says (the emulator's console port locks' too)."""
    from harmonify.system import macrun

    return macrun.ports_dir()


def _lock(name: str, wait: bool) -> tuple[Path, int] | None:
    """The lock of Simulator `name`, taken (made when missing: a killed run's Simulator may have none); None when a
    live harmonify holds it and `wait` is off."""
    import fcntl  # macOS only: every run imports this module, and Windows has no fcntl

    path = _locks() / LOCK.format(name)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(fd)
        return None
    return path, fd


def _release(path: Path, fd: int) -> None:
    with contextlib.suppress(OSError):
        path.unlink()  # before the close: no one takes a lock on a file that is gone
    os.close(fd)


def simctl(x: Xcode, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[bytes]:
    """`xcrun simctl ARGS` of Xcode `x` (DEVELOPER_DIR: xcode-select may point at the Command Line Tools)."""
    return subprocess.run(["/usr/bin/xcrun", "simctl", *args], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=timeout, env=os.environ | {"DEVELOPER_DIR": x.developer})


def why(r: subprocess.CompletedProcess[bytes]) -> str:
    """A failed simctl's reason, in its own words: the line after "An error was encountered processing the command"
    (its last says only "Invalid argument"), else its last line."""
    lines = [s for s in (r.stderr or r.stdout).decode("utf-8", "replace").splitlines() if s.strip()]
    after = [b for a, b in zip(lines, lines[1:]) if a.startswith("An error was encountered")]
    return (after or lines or [f"exit code {r.returncode}"])[-1].strip()


def _ok(x: Xcode, *args: str, timeout: float = 60) -> str:
    """simctl's output; a failure raises with its reason (why)."""
    r = simctl(x, *args, timeout=timeout)
    if r.returncode != 0:
        raise config.ConfigError(f"xcrun simctl {args[0]} failed: {why(r)}")
    return r.stdout.decode("utf-8", "replace")


def shoot(x: Xcode, udid: str, file: Path, timeout: float) -> subprocess.CompletedProcess[bytes]:
    """simctl's screenshot of Simulator `udid` at `file`, of its main screen. A device's first one names no display:
    only Xcode 27.2's two-screen iPhone Duo refuses that, and its iOS 26.5 devices have no screen named "primary" and
    refuse one naming it. A refused first one is tried again as `--display=primary`. What the device took is
    kept; one that took neither (not booted, say) gives the first's reason and is asked again."""
    kept = _display.get(udid)
    r = simctl(x, "io", udid, "screenshot", *(kept or ()), str(file), timeout=timeout)
    if kept is not None:
        return r
    if r.returncode != 0:
        named = simctl(x, "io", udid, "screenshot", "--display=primary", str(file), timeout=timeout)
        if named.returncode != 0:
            return r
        r, kept = named, ("--display=primary",)
    _display[udid] = kept or ()
    return r


def display(udid: str) -> tuple[str, ...]:
    """The display argument Simulator `udid`'s screenshots took (`shoot`), none before one worked: the run's hmfy
    commands get it in the round's values (ios.device.Device.display), so they never ask the device again."""
    return _display.get(udid, ())


def screenshot(x: Xcode, udid: str, file: Path, timeout: float = 60) -> str:
    """One screenshot of Simulator `udid` saved at `file`: "" when it was, else simctl's reason."""
    r = shoot(x, udid, file, timeout)
    if r.returncode == 0 and file.is_file() and file.read_bytes()[:8] == PNG:
        return ""
    return why(r) if r.returncode != 0 else "the iOS Simulator saved no picture"


def create(x: Xcode, runtime: Runtime, model: str) -> str:
    """A new Simulator of `model` (a device type name, xcode.choices) on `runtime`; its UDID."""
    name = PREFIX + secrets.token_hex(4)
    held = _lock(name, wait=True)  # a new name: never waits. Taken first: a sweep never sees it unlocked
    assert held is not None
    try:
        udid = _ok(x, "create", name, model, runtime.identifier).strip()
    except BaseException:
        _release(*held)
        raise
    _made[udid] = (x, *held)
    return udid


def boot(x: Xcode, udid: str) -> None:
    """Booted, and back only once it has finished booting."""
    _ok(x, "bootstatus", udid, "-b", timeout=BOOT_SECONDS)


def install(x: Xcode, udid: str, app: Path, timeout: float = 300) -> None:
    _ok(x, "install", udid, str(app), timeout=timeout)


def shutdown(x: Xcode, udid: str) -> None:
    simctl(x, "shutdown", udid)  # one already shut down says so: nothing to do


def delete(x: Xcode, udid: str) -> None:
    shutdown(x, udid)
    _ok(x, "delete", udid)
    if (made := _made.pop(udid, None)) is not None:
        _release(*made[1:])


def sweep(x: Xcode) -> list[str]:
    """Deletes every harmonify Simulator whose run is gone (its lock free: a killed run's); the UDIDs deleted.
    Another migration's live one, and this process's own, stay."""
    try:
        listed = json.loads(_ok(x, "list", "devices", "-j"))["devices"]
    except (ValueError, KeyError, TypeError):
        return []
    gone = []
    for d in (d for ds in listed.values() for d in ds):
        name, udid = str(d.get("name", "")), str(d.get("udid", ""))
        if not OURS.fullmatch(name) or udid in _made or (held := _lock(name, wait=False)) is None:
            continue
        try:
            if _deleted(x, udid) is None:
                gone.append(udid)
        finally:
            _release(*held)
    return gone


def _deleted(x: Xcode, udid: str) -> Exception | None:
    """Deletes one; its failure returned, so the next is still tried."""
    try:
        delete(x, udid)
    except (config.ConfigError, OSError, subprocess.SubprocessError) as e:
        return e
    return None


def end() -> None:
    """The run's end: this process's Simulators shut down and deleted, each tried; the first failure is raised after
    them. None made: no xcrun at all."""
    failed = [e for udid, (x, *_) in list(_made.items()) if (e := _deleted(x, udid)) is not None]
    if failed:
        raise failed[0]
