"""The one JDK finder: every Java on this computer harmonify knows where to look for, in order, each with its major
version read from its `release` file (no process started). `config.java_home()` and Gradle's JDK both come from it."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from harmonify import config, toolchain
from harmonify.system import host
from harmonify.toolchain import paths

SYSTEM = (Path("/usr/lib/jvm"),)  # one JDK per sub-folder: Linux distributions' packages
STUDIO = ("android-studio/jbr", ".local/share/JetBrains/Toolbox/apps/android-studio/jbr")  # under the home folder
STUDIO_SYSTEM = (Path("/opt/android-studio/jbr"),)
# macOS: the installers' place (one JDK bundle per sub-folder, home in Contents/Home), and Android Studio's own
MAC_SYSTEM = (Path("/Library/Java/JavaVirtualMachines"),)
MAC_STUDIO = (Path("/Applications/Android Studio.app/Contents/jbr"),)


@dataclass(frozen=True)
class Jdk:
    home: Path
    version: str | None  # JAVA_VERSION from its release file; None when unreadable or it has no java program it runs

    @property
    def major(self) -> int:
        return major(self.version) if self.version else 0


def version(home: Path) -> str | None:
    try:
        release = (home / "release").read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^JAVA_VERSION="([^"]+)"', release, re.M)
    except OSError:
        return None
    return m[1] if m else None


def major(v: str) -> int:
    """The major version of a JAVA_VERSION: 1.8.0 is Java 8; 0 when unreadable."""
    return int(m[1]) if (m := re.match(r"(?:1\.)?(\d+)", v)) else 0


def tools_version(tools: Path) -> str | None:
    """The HarmonyOS tools' platform version (6.0.1, ...), None when unreadable."""
    try:
        v = json.loads((tools / "sdk/default/sdk-pkg.json").read_text(encoding="utf-8"))["data"]["platformVersion"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return v if isinstance(v, str) and re.fullmatch(r"\d+(\.\d+)*", v) else None


def need(tools: str | None) -> tuple[int, ...]:
    """The Java majors that fit the HarmonyOS tools `tools`: 17 or 21 for 6.x, 21 for the next (26) and later; any of
    them when the tools are unknown (doctor's tools check says why)."""
    return (21,) if tools is not None and int(tools.split(".")[0]) != 6 else (17, 21)


def _children(*folders: Path) -> list[Path]:
    out = []
    for f in folders:
        try:
            out += sorted((p for p in f.iterdir() if p.is_dir()), reverse=True)  # the newest name first
        except OSError:
            continue
    return out


def _registry() -> list[Path]:
    """Windows: the JDKs Oracle's and Adoptium's installers register."""
    import winreg  # type: ignore[import-not-found]

    found = []
    for key, below, value in ((r"SOFTWARE\JavaSoft\JDK", "", "JavaHome"),
                              (r"SOFTWARE\Eclipse Adoptium\JDK", r"\hotspot\MSI", "Path")):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
                names = sorted((winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])), reverse=True)
                for name in names:
                    try:
                        with winreg.OpenKey(k, name + below) as v:
                            found.append(Path(winreg.QueryValueEx(v, value)[0]))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _windows_system() -> list[Path]:
    """Windows' machine-wide JDKs: the registry, then Program Files (vendors' folders, Android Studio's jbr)."""
    pf = [Path(p) for p in {os.environ.get("ProgramFiles", ""), os.environ.get("ProgramW6432", "")} if p]
    return [*_registry(), *_children(*(p / v for p in pf for v in ("Java", "Eclipse Adoptium", "Microsoft"))),
            *(p / "Android/Android Studio/jbr" for p in pf)]


def _candidates() -> list[Path]:
    """The set java_home (listed even when missing, so doctor can name it), then every other place that exists."""
    home, first, more = Path.home(), [], []
    if v := config.value("java_home"):
        first.append(config._absolute(v, f"java_home in {config.config_file()}"))
    if (v := os.environ.get("JAVA_HOME")) and os.path.isabs(os.path.expanduser(v)):  # a relative one is skipped
        more.append(Path(os.path.normpath(os.path.expanduser(v))))
    if sys.platform == "win32":
        more += _windows_system()
    more += _children(home / ".jdks")
    if sys.platform == "darwin":
        more += _children(*MAC_SYSTEM, home / "Library/Java/JavaVirtualMachines") + list(MAC_STUDIO)
    elif sys.platform != "win32":
        more += _children(*SYSTEM) + [home / s for s in STUDIO] + list(STUDIO_SYSTEM)
    more.append(home / "jdk-21")
    try:
        more += [p for p in _children(toolchain.tools_dir() / toolchain.JAVA) if toolchain.complete(p)]
    except config.ConfigError:  # doctor's folders check says why
        pass
    return first + [p for p in more if p.is_dir()]


def find() -> list[Jdk]:
    """Every Java found, in `_candidates`' order; each folder once, a macOS bundle by its Contents/Home."""
    seen, out = set(), []
    for p in map(paths.jdk_home, _candidates()):
        if (key := os.path.realpath(p)) not in seen:
            seen.add(key)
            java = paths.java(p)  # macOS: one built for Intel Macs only, on a Mac without Rosetta, can't run
            out.append(Jdk(p, version(p) if java.is_file() and not host.intel_only(java) else None))
    return out


def fitting(jdks: list[Jdk], tools: str | None) -> Jdk | None:
    """The first JDK that fits the HarmonyOS tools `tools`; on Windows the first of them a build's box can read
    (box.windows.usable: not an administrator's outside Program Files), when one can."""
    fits = [j for j in jdks if j.major in need(tools)]
    return next((j for j in fits if usable(j)), fits[0] if fits else None)


def usable(jdk: Jdk) -> bool:
    """Whether a build's box can read `jdk` (Windows: box.windows.usable; elsewhere always)."""
    if sys.platform != "win32":
        return True
    from harmonify.system.box import windows

    return windows.usable(jdk.home)


def pick(jdks: list[Jdk], tools: str | None) -> Jdk | None:
    """The first that fits, else the first found (doctor says why it doesn't fit); None when there is none."""
    return fitting(jdks, tools) or (jdks[0] if jdks else None)
