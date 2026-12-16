"""A real iPhone for the original iOS app, through Apple's `xcrun devicectl` (CoreDevice). Never from inside
the AI's sandbox, which denies CoreDevice (system/box/macos.py): only harmonify and the forwarder run it."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from harmonify import config

KEY = "iphone"  # in config.json, not a setting: the phone and Apple team setup picked, written by setup only
MISSING = "Failed to retrieve the file node"  # devicectl copy from a path that isn't there (iOS 18.7, error 7000)
APPEARANCE = "appearance"  # in its record: the phone's own, kept at harmonify's first change until set back
LOCK = "harmonify-iphone-{}.lock"  # + its UDID: held by the harmonify run whose original is on it
UNTRUSTED = "not been explicitly trusted"  # devicectl's launch error while the phone doesn't trust the team yet


@dataclass(frozen=True)
class Phone:
    udid: str
    name: str
    version: str  # iOS's, e.g. "18.7.8"
    developer_mode: bool


def parse(listed: dict) -> list[Phone]:
    """The real iPhones plugged in over USB in `devicectl list devices`' JSON: paired, wired (WebDriverAgent is
    reached over USB only), never a Simulator or a phone paired earlier but not here now."""
    found = []
    for d in listed.get("result", {}).get("devices", []):
        hw, conn, props = d.get("hardwareProperties", {}), d.get("connectionProperties", {}), d.get("deviceProperties", {})
        if (hw.get("reality"), hw.get("platform")) != ("physical", "iOS") or conn.get("transportType") != "wired" \
                or conn.get("pairingState") != "paired":
            continue
        found.append(Phone(hw.get("udid", ""), props.get("name", ""), props.get("osVersionNumber", ""),
                           props.get("developerModeStatus") == "enabled"))
    return found


def phones(developer: str = "") -> list[Phone] | None:
    """The plugged-in iPhones (parse); None when devicectl didn't answer (no Xcode, a hung CoreDevice).
    `developer`: Xcode's Developer folder (xcode-select may point at the Command Line Tools)."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "devices.json"
        try:
            r = subprocess.run(["/usr/bin/xcrun", "devicectl", "list", "devices", "--json-output", str(out), "-q"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                               env=os.environ | ({"DEVELOPER_DIR": developer} if developer else {}))
            return parse(json.loads(out.read_text(encoding="utf-8"))) if r.returncode == 0 else None
        except (OSError, ValueError, subprocess.SubprocessError):
            return None


def devicectl(udid: str, *args: str, timeout: float = 120) -> tuple[int, str]:
    """`devicectl device <args[0]> <args[1]> --device <udid> <rest>` (install app PATH, uninstall app BUNDLE,
    process launch BUNDLE): its exit code and output."""
    from harmonify.toolchain import xcode

    x = xcode.installed()
    try:
        r = subprocess.run(["/usr/bin/xcrun", "devicectl", "device", *args[:2], "--device", udid, *args[2:]],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=os.environ | ({"DEVELOPER_DIR": x.developer} if x else {}))
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, r.stdout + r.stderr


def saved() -> dict[str, object]:
    """The iPhone and Apple team setup picked: udid, name, team (strings) and free (a free team's places); {} before."""
    raw = config._load(config.config_file()).get(KEY)
    return raw if isinstance(raw, dict) else {}


def save(found: dict[str, object] | None) -> None:
    def change(data: dict[str, object]) -> None:
        if found:
            data[KEY] = found
        else:
            data.pop(KEY, None)

    config.update(change)


def appearance(udid: str) -> str:
    """"light" or "dark"; "" when devicectl can't say."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "appearance.json"
        code, _ = devicectl(udid, "info", "appearance", "-j", str(out), "-q")
        try:
            style = json.loads(out.read_text(encoding="utf-8"))["result"]["userInterfaceStyle"] if code == 0 else ""
        except (OSError, ValueError, KeyError, TypeError):
            style = ""
    return style if style in ("light", "dark") else ""


def set_appearance(udid: str, mode: str) -> tuple[int, str]:
    """The phone's appearance `mode`, its own kept first (once: a later change keeps the first), so the run's end or
    the next start sets it back."""
    if APPEARANCE not in saved() and (own := appearance(udid)):
        config.update(lambda data: isinstance(data.get(KEY), dict) and data[KEY].setdefault(APPEARANCE, own))
    return devicectl(udid, "settings", "appearance", "--mode", mode)


def set_back_appearance(udid: str) -> None:
    """The phone's own appearance back, when harmonify changed it; forgotten only once it is back."""
    if (own := saved().get(APPEARANCE)) in ("light", "dark") and devicectl(
            udid, "settings", "appearance", "--mode", str(own))[0] == 0:
        config.update(lambda data: isinstance(data.get(KEY), dict) and data[KEY].pop(APPEARANCE, None))


def copy(udid: str, way: str, bundle: str, source: str, destination: str) -> tuple[int, str]:
    """A file copied `way` ("to" or "from") the phone, its path inside the app `bundle`'s own folder."""
    return devicectl(udid, "copy", way, "--domain-type", "appDataContainer", "--domain-identifier", bundle,
                     "--source", source, "--destination", destination)


def apps(udid: str) -> list[tuple[str, str]]:
    """The developer apps on the phone (signed by any team, a free team's 3 places among them): bundle ID and name.
    OSError when devicectl can't list them."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "apps.json"
        code, text = devicectl(udid, "info", "apps", "--json-output", str(out), "-q")
        try:
            listed = json.loads(out.read_text(encoding="utf-8"))["result"]["apps"] if code == 0 else None
        except (OSError, ValueError, KeyError, TypeError):
            listed = None
    if listed is None:
        raise OSError(text.strip()[-300:] or "devicectl listed no apps")
    return [(str(a.get("bundleIdentifier", "")), str(a.get("name", ""))) for a in listed if a.get("builtByDeveloper")]


def lock(udid: str) -> tuple[Path, int] | None:
    """The phone's run lock, taken; None while another live harmonify run holds it."""
    import fcntl  # macOS only, as this module

    from harmonify.system import macrun

    path = macrun.ports_dir() / LOCK.format(udid)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return path, fd


def release(held: tuple[Path, int]) -> None:
    with contextlib.suppress(OSError):
        held[0].unlink()  # before the close: no one takes a lock on a file that is gone
    os.close(held[1])
