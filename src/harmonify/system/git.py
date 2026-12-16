"""Git discovery, Windows' shell, and Git's platform file-stat semantics."""

from __future__ import annotations

import ntpath
import os
import sys
from collections.abc import Iterator
from pathlib import Path

from harmonify.system import host

GIT_DIR = "HARMONIFY_GIT_DIR"  # the Git root harmonify found, named in the round's values (see _roots)
TOOL = False  # set by the agent's tool (hmfy) only: harmonify's own process never takes a customer-set GIT_DIR


def index_stat(st: os.stat_result, mode: int) -> tuple[int, ...]:
    # Git for Windows' compat/mingw.c uses creation time and zero inode/device/owner fields.
    if sys.platform == "win32":
        ctime = st.st_birthtime_ns
        dev = ino = uid = gid = 0
    else:
        ctime = st.st_ctime_ns
        dev, ino, uid, gid = st.st_dev, st.st_ino, st.st_uid, st.st_gid
    return (ctime // 10**9, ctime % 10**9, st.st_mtime_ns // 10**9, st.st_mtime_ns % 10**9,
            dev, ino, mode, uid, gid, st.st_size)


def bash() -> Path | None:
    """Git for Windows' `bin\\bash.exe`, from the first Git found: the round's HARMONIFY_GIT_DIR, the `git_dir`
    setting, harmonify's own Portable Git (`<tools>/git/<version>`, the newest first), `git.exe` on PATH,
    `C:\\Program Files\\Git`, `%LOCALAPPDATA%\\Programs\\Git`, then the installer's registry entry. On Linux the
    system bash. None: no Git."""
    if sys.platform != "win32":
        return host.which("bash")
    return next((b for root in _roots() if (b := root / "bin" / "bash.exe").is_file()), None)


def program() -> Path | None:
    """Git for Windows' own `cmd\\git.exe` of the first Git found that has it beside its Git Bash, None without one."""
    return next((g for root in _roots() if (root / "bin" / "bash.exe").is_file()
                 and (g := root / "cmd" / "git.exe").is_file()), None)


def _roots() -> Iterator[Path]:
    from harmonify import config, toolchain
    from harmonify.ai.backend import numbers

    # first: the round's root, the one harmonify itself found, so the agent's tool uses the same Git without
    # looking again
    if TOOL and (v := os.environ.get(GIT_DIR)):
        yield Path(v)
    try:
        if v := config.value("git_dir"):  # raw: read on any OS, the setting itself exists on Windows only
            yield Path(v)
    except (OSError, config.ConfigError):  # a settings folder that can't be read
        pass
    try:
        own = toolchain.tools_dir() / toolchain.GIT
        yield from sorted((p for p in own.iterdir() if p.is_dir()), key=lambda p: numbers(p.name), reverse=True)
    except (OSError, config.ConfigError):  # no Portable Git yet, or a tool folder setting doctor refuses
        pass
    # <git>\cmd\git.exe, <git>\bin\git.exe or <git>\mingw64\bin\git.exe; never one in the current folder
    if exe := host.which("git.exe"):
        yield from exe.resolve().parents[:3]
    yield Path(os.environ.get("PROGRAMFILES") or r"C:\Program Files") / "Git"
    if local := os.environ.get("LOCALAPPDATA"):
        yield Path(local) / "Programs" / "Git"
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\GitForWindows") as k:
                yield Path(winreg.QueryValueEx(k, "InstallPath")[0])
        except OSError:
            pass


def msys(p: str | Path) -> str:
    """A Windows path as Git Bash names it: C:\\Users\\a -> /c/Users/a (Claude Code's permission rules use this form
    too)."""
    drive, rest = ntpath.splitdrive(ntpath.normpath(p))
    return "/" + drive[:1].lower() + rest.replace("\\", "/") if drive else str(p).replace("\\", "/")
