"""Types the test account on a phone without it ever being on a command line of the computer: the value goes into a file
in a private folder, the file is pushed to the phone, and one phone-side shell command types it from there and
deletes it. Only the phone path is on any command line. Callers hold the phone's lock."""

from __future__ import annotations

import contextlib
import os
import re
import secrets
from collections.abc import Callable
from pathlib import Path

from harmonify.signing import private_dir

REMOTE = "/data/local/tmp/harmonify-account-"
SWEEP = f"rm -f {REMOTE}*"  # a file a kill left between the push and the delete
FAILED = re.compile(r"\[fail\]|\berror\b|exception|not found|no such file|usage:", re.I)


def _remote() -> str:
    return REMOTE + secrets.token_hex(8)


def _write(folder: Path, data: bytes) -> Path:
    path = folder / "value"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
                 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path


def _failed(out: str) -> bool:
    return bool(FAILED.search(out.replace("No Error", "")))


def type_harmonyos(hdc: Callable[..., str], send: Callable[[Path, str], str], x: int, y: int,
                   value: str) -> tuple[bool, str]:
    """Types `value` into the field at x y of the HarmonyOS phone (uitest reads it from the pushed file)."""
    hdc("shell", SWEEP)
    remote = _remote()
    with private_dir() as d:
        pushed = send(_write(d, value.encode()), remote)
    if _failed(pushed):
        return False, pushed.strip()
    out = hdc("shell", f'uitest uiInput inputText {x} {y} "$(cat {remote})"; rm -f {remote}')
    return not _failed(out), out.strip()


def type_android(adb: Callable[..., str], push: Callable[[Path, str], str], value: str) -> tuple[bool, str]:
    """Types `value` into the focused field of the Android device. `input text` turns `%s` into a space, but per call:
    the value is cut after every `%`, one piece per line and one call each, so `%s` types as both characters."""
    adb("shell", SWEEP)
    remote = _remote()
    pieces = [p for p in re.split(r"(?<=%)", value) if p]
    with private_dir() as d:
        pushed = push(_write(d, "".join(p + "\n" for p in pieces).encode()), remote)
    if _failed(pushed):
        return False, pushed.strip()
    out = adb("shell", f'while IFS= read -r t; do input text "$t"; done < {remote}; rm -f {remote}')
    return not _failed(out), out.strip()


def front_app_harmonyos(hdc: Callable[..., str]) -> str:
    """The bundle of the mission in the foreground (`aa dump -l`), "" when unknown."""
    try:
        bundle = ""
        for line in hdc("shell", "aa", "dump", "-l").splitlines():
            if m := re.search(r"bundle name \[([\w.]+)\]", line):
                bundle = m[1]
            elif "#FOREGROUND" in line and bundle:
                return bundle
    except Exception:  # a log line only: never a reason not to type
        pass
    return ""


def front_app_android(adb: Callable[..., str]) -> str:
    """The package of the resumed activity (`dumpsys activity activities`), "" when unknown."""
    try:
        m = re.search(r"(?:topResumedActivity|mResumedActivity)[=:]\s*ActivityRecord\{\S+ \S+ ([\w.]+)/",
                      adb("shell", "dumpsys", "activity", "activities"))
        return m[1] if m else ""
    except Exception:
        return ""


def remove_leftovers(hdc: Callable[..., str] | None, adb: Callable[..., str] | None, work: Path) -> None:
    """For the phone cleanup at the finish: a typing file a kill left on either phone, and the tool's screen
    dumps, which can show the typed user name (on both phones and in the work folder). Best effort, never raises."""
    for run, line in ((hdc, f"{SWEEP}; rm -f /data/local/tmp/hm_ui.json"), (adb, f"{SWEEP}; rm -f /sdcard/hm_src_ui.xml")):
        if run is not None:
            with contextlib.suppress(Exception):
                run("shell", line)
    with contextlib.suppress(OSError):
        if not (work / ".harmonify").is_symlink():  # the agent writes there: never through a link
            (work / ".harmonify/hm_ui.json").unlink(missing_ok=True)
