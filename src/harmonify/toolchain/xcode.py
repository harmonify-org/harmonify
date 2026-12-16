"""Xcode and its iOS Simulator runtimes on a Mac. The customer installs Xcode (it needs their Apple Account);
harmonify finds it, checks its version, and lists, picks and downloads iOS Simulator runtimes with Xcode's own tools.
Every tool runs with DEVELOPER_DIR set to the Xcode found, so xcode-select left at the Command Line Tools is no
problem."""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, TypeVar

T = TypeVar("T")

MIN_MAJOR = 16  # older Xcodes have no reliable -downloadPlatform, and one pinned WebDriverAgent must build on each
# the first whose asset and Interface Builder compilers need no Simulator, which no build box reaches: an older
# one can't build the copy the AI fixed. fallback.why.xcode_old says so, and that Xcode 27.0 needs macOS 26.6
BOX_MAJOR = 27
APP_STORE = "https://apps.apple.com/app/xcode/id497799835"
APPLICATIONS = Path("/Applications")
RUNTIME_GB = 8  # an iOS Simulator runtime's download, roughly
RUNTIMES_DIR = Path("/Library/Developer/CoreSimulator")  # where Xcode puts it: the volume whose space it needs
DEVELOPER = "Contents/Developer"
# toolchains Xcode installs as downloadable components, by xcodebuild -showComponent's name: its Metal compiler
# since Xcode 26, a sealed read-only volume the system mounts (downloaded_toolchains)
COMPONENT_TOOLCHAINS = ("metalToolchain",)
# seconds installed() and runtimes() keep their answer: one migrate start asks doctor, setup and the build.
# shortcut: kept by time, blind to an Xcode installed or removed meanwhile; a caller waiting for one calls forget()
FRESH = 30
_cache: dict[str, tuple[float, Any]] = {}
_reading: dict[str, threading.Lock] = {}  # per key: doctor's checks ask side by side, and the second waits for the first


@dataclass(frozen=True)
class Xcode:
    app: Path  # /Applications/Xcode.app
    version: str  # "26.3"
    major: int
    build: str = ""  # "17C529", the "Build version" line: WebDriverAgent is built once per Xcode build (devices.wda)

    @property
    def developer(self) -> str:
        return str(self.app / DEVELOPER)


@dataclass(frozen=True)
class Runtime:
    identifier: str  # com.apple.CoreSimulator.SimRuntime.iOS-26-3
    name: str  # "iOS 26.3.1"
    version: tuple[int, ...]
    iphones: tuple[str, ...]  # the iPhone device types it runs, Xcode's order

    @property
    def general(self) -> bool:
        """A runtime for every device: a device-only one names its device after the version (Xcode 27.2's
        iOS-27-2-iPhone19-4 runs only "iPhone Duo", which has two screens)."""
        return re.fullmatch(r".*\.SimRuntime\.iOS(-\d+)+", self.identifier) is not None


def _run(*argv: str, developer: str = "", timeout: float = 10, cwd: str | None = None) -> str:
    """A tool's output, "" when it fails or can't start (xcodebuild refuses everything until the licence is
    accepted)."""
    env = os.environ | ({"DEVELOPER_DIR": developer} if developer else {})
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env, cwd=cwd)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout if p.returncode == 0 else ""


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text))


def _developer_dirs() -> list[str]:
    """xcode-select's Xcode first, then each Xcode in Applications (newest name first)."""
    chosen = _run("/usr/bin/xcode-select", "-p").strip()
    found = [chosen] if chosen.endswith("/" + DEVELOPER) else []
    try:
        apps = sorted((a for a in APPLICATIONS.iterdir() if re.fullmatch(r"Xcode.*\.app", a.name)),
                      key=lambda a: a.name, reverse=True)
    except OSError:
        apps = []
    return found + [d for a in apps if (d := str(a / DEVELOPER)) not in found and os.path.isdir(d)]


def _kept(key: str, read: Callable[[], T]) -> T:
    """read()'s answer, kept FRESH seconds under `key`: xcodebuild and simctl take a second or more each."""
    with _reading.setdefault(key, threading.Lock()):
        if (hit := _cache.get(key)) is None or time.monotonic() - hit[0] >= FRESH:
            _cache[key] = hit = (time.monotonic(), read())
        return hit[1]


def forget() -> None:
    """The next installed(), runtimes() and downloaded_toolchains() ask the tools again: for a caller waiting for
    Xcode, a runtime or a toolchain to appear."""
    _cache.clear()


def downloaded_toolchains(developer: str) -> tuple[tuple[str, str], ...]:
    """(identifier, the folder holding it) of each toolchain the Xcode at `developer` installed as a downloadable
    component (COMPONENT_TOOLCHAINS), as `xcodebuild -showComponent <type> -json` names it, asked here, outside any
    box: in one, Xcode would ask Apple's asset service (mobileassetd), which downloads, mounts and holds keys for
    its callers, and so stays closed. Kept per Xcode while each folder still holds its toolchain (after a
    restart the system mounts it elsewhere): the ask takes about 1.5 s.
    shortcut: an answer of none is kept until forget(), so a toolchain installed during a run is seen by the next."""
    key = "toolchains " + developer
    with _reading.setdefault(key, threading.Lock()):
        hit = _cache.get(key)
        if hit is None or not all(_holds(folder, ident) for ident, folder in hit[1]):
            _cache[key] = hit = (time.monotonic(),
                                 tuple(t for kind in COMPONENT_TOOLCHAINS if (t := _component(developer, kind))))
        return hit[1]


def _component(developer: str, kind: str) -> tuple[str, str] | None:
    try:
        said = json.loads(_run("/usr/bin/xcodebuild", "-showComponent", kind, "-json", developer=developer,
                               timeout=60))
        found = (str(said["toolchainIdentifier"]), str(said["toolchainSearchPath"]))
    except (ValueError, KeyError, TypeError):
        return None  # none installed, or an Xcode without downloadable toolchains
    if Path.home().resolve().is_relative_to(Path(found[1]).resolve()):
        return None  # a box reads the folder: never one holding the home
    return found if said.get("status") == "installed" and _holds(found[1], found[0]) else None


def _holds(folder: str, ident: str) -> bool:
    """Whether `folder` holds a toolchain (*.xctoolchain) whose ToolchainInfo.plist names `ident`."""
    for info in Path(folder).glob("*.xctoolchain/ToolchainInfo.plist"):
        try:
            if plistlib.loads(info.read_bytes()).get("Identifier") == ident:
                return True
        except (OSError, ValueError, AttributeError):  # unreadable, not a plist, or not a dictionary
            continue
    return False


def installed() -> Xcode | None:
    return _kept("installed", _installed)


def _installed() -> Xcode | None:
    """The Xcode harmonify uses: of those that answer `xcodebuild -version` (one never opened, or whose licence isn't
    accepted, doesn't), the first supported in _developer_dirs' order, else the first. None when none answers."""
    found = []
    for developer in _developer_dirs():
        said = _run("/usr/bin/xcodebuild", "-version", developer=developer)
        if m := re.match(r"Xcode (\d+(?:\.\d+)*)", said):
            build = re.search(r"^Build version (\w+)$", said, re.M)
            found.append(Xcode(Path(developer).parents[1], m[1], int(m[1].split(".")[0]), build[1] if build else ""))
    return next((x for x in found if supported(x)), found[0] if found else None)


def found() -> bool:
    """Whether an Xcode is on this Mac, answering or not: installed() None with this true is one never opened."""
    return any(os.path.isdir(d) for d in _developer_dirs())


def supported(x: Xcode) -> bool:
    return x.major >= MIN_MAJOR


def runtimes(x: Xcode) -> list[Runtime] | None:
    """_runtimes', kept FRESH seconds: None when simctl couldn't be asked."""
    found = _kept("runtimes " + x.developer, lambda: _runtimes(x))
    return None if found is None else list(found)  # a copy: the kept list never changes


def _runtimes(x: Xcode) -> list[Runtime] | None:
    """The iOS Simulator runtimes this Xcode can run, newest first (simctl marks the others unavailable); None when
    simctl failed, timed out or said nothing readable (Xcode not set up yet), never "no runtimes"."""
    try:
        raw = json.loads(_run("/usr/bin/xcrun", "simctl", "list", "runtimes", "-j", developer=x.developer,
                              timeout=60))["runtimes"]
    except (ValueError, KeyError, TypeError):
        return None
    out = [Runtime(r["identifier"], r.get("name", ""), _version(r["version"]),
                   tuple(d["name"] for d in r.get("supportedDeviceTypes", []) if d.get("productFamily") == "iPhone"))
           for r in raw if r.get("isAvailable") and ".SimRuntime.iOS-" in r.get("identifier", "")]
    return sorted(out, key=lambda r: r.version, reverse=True)


def choices(found: list[Runtime] | None, at_least: tuple[int, ...] = ()) -> list[tuple[Runtime, str]]:
    """Every (runtime, iPhone) at or above `at_least` (the app's deployment target), the best first (devices.choice
    starts them in this order): a runtime for every device before a device-only one, then the newest runtime, the
    mainstream model (the highest plain "iPhone 17", then a variant such as "iPhone 17 Pro", then the rest), Xcode's
    own order, and the identifier. Empty when none fits, or simctl couldn't be asked."""
    fits = [(r, model, i) for r in found or () if r.version >= at_least for i, model in enumerate(r.iphones)]
    width = max((len(r.version) for r, *_ in fits), default=0)  # 27.2 as 27.2.0: never below 27.2.1
    fits.sort(key=lambda c: (not c[0].general, [-v for v in c[0].version + (0,) * (width - len(c[0].version))],
                             _model_rank(c[1]), c[2], c[0].identifier))
    return [(r, model) for r, model, _ in fits]


def _model_rank(model: str) -> tuple[int, int]:
    """(0, -N) for a plain "iPhone N", (1, -N) for a variant ("iPhone 17 Pro", "iPhone 16e"), else (2, 0)
    ("iPhone Air", "iPhone Duo")."""
    if m := re.fullmatch(r"iPhone (\d+)(.*)", model):
        return (0 if not m[2] else 1), -int(m[1])
    return 2, 0


def download(x: Xcode, err: IO[bytes]) -> subprocess.Popen[bytes]:
    """Starts Xcode's own download of the iOS Simulator runtime that matches it (several GB); the caller waits. Its
    errors go to `err` (a file, never a pipe: unread, one would fill and stop the download), for a failure's why."""
    return subprocess.Popen(["/usr/bin/xcodebuild", "-downloadPlatform", "iOS"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=err,  # its progress lines: unread
                            env=os.environ | {"DEVELOPER_DIR": x.developer})
