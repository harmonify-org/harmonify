"""What `hmfy log` reads after the HarmonyOS app died: the app's processes in the hilog buffer, and the
system's fault logs (cppcrash, jscrash, appfreeze) for them.

A release phone refuses `ls` on /data/log/faultlog/faultlogger/, but `hdc file recv` copies the folder. A native
crash leaves no stack in hilog (only DfxSignalHandler lines at level I): its fault log is the only place it is.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

FAULT_DIR = "/data/log/faultlog/faultlogger"
KINDS = ("cppcrash", "jscrash", "appfreeze")
LINE = re.compile(r"^(\d\d-\d\d \d\d:\d\d:\d\d)\.\d+\s+(\d+)\s+(\d+) ([DIWEF]) (\S+)")  # time, pid, tid, level, tag
FRAMES = 8  # stack lines shown per fault log, then up to APP_FRAMES of the app's own (.ets) further down
APP_FRAMES = 3
WIDTH = 200  # a shown line's characters, at most
STILL_WRITING = 60  # s: a fault log with no Pid younger than this is being written
FREEZE_LOG = 90  # s: the appfreeze fault log comes this long after the freeze at most (20-30 s measured)
HASH = re.compile(r"\([0-9a-f]{32}\)$")  # a library's build id at the end of a frame: no help to the agent


def app_pids(lines: list[str], bundle: str) -> list[str]:
    """The PIDs of the app's processes in the buffer, oldest first: a process's own lines carry the bundle in
    their tag (`C01317/<bundle>/AppKit:`), its main thread's among them (tid = pid). The crash handler's dump child
    logs with the bundle's tag too, but only on the crashed thread's tid: it is not one of the app's processes."""
    pids: list[str] = []
    for line in lines:
        if (m := LINE.match(line)) and m[2] == m[3] and f"/{bundle}/" in m[5] and m[2] not in pids:
            pids.append(m[2])
    return pids


def start(lines: list[str], bundle: str) -> int:
    """The index of the app's first main-thread line (0 without one). `hilog -x` begins with the boot's init buffer,
    which `hilog -r` keeps: a boot process there may have had a PID the app has now."""
    return next((i for i, line in enumerate(lines)
                 if (m := LINE.match(line)) and m[2] == m[3] and f"/{bundle}/" in m[5]), 0)


def froze(lines: list[str], bundle: str) -> str:
    """`MM-DD HH:MM:SS` when the system first saw the app freeze; "" when it didn't. hilog has it at once, the appfreeze
    fault log only some 20-30 s later (measured), and the app may survive the freeze (no process of it died)."""
    sign = re.compile(rf"faultType: APP_FREEZE\b.*bundleName: {re.escape(bundle)}(?![\w.])")
    return next((m[1] for l in lines if sign.search(l) and (m := LINE.match(l))), "")


def first_time(lines: list[str], pids: list[str]) -> str:
    """The time of the first line from these processes, `MM-DD HH:MM:SS`; "" without one."""
    return next((m[1] for line in lines if (m := LINE.match(line)) and m[2] in pids), "")


def last_time(lines: list[str], pid: str) -> str:
    """The time of the last line from this process, `HH:MM:SS`; "" without one."""
    return next((m[1][6:] for line in reversed(lines) if (m := LINE.match(line)) and m[2] == pid), "")


def stamp(name: str, bundle: str) -> tuple[str, str] | None:
    """(kind, `YYYYMMDDHHMMSSmmm`) of a fault log file name for this bundle (`jscrash-<bundle>-<uid>-<time>.log`);
    None for another app's file or another kind."""
    m = re.fullmatch(rf"({'|'.join(KINDS)})-{re.escape(bundle)}-\d+-(\d{{17}})\.log", name)
    return (m[1], m[2]) if m else None


def now(phone: str) -> str:
    """The phone's time `YYYYMMDDHHMMSS` (its `date +%Y%m%d%H%M%S`), the host's when that gave nothing usable."""
    return phone if re.fullmatch(r"\d{14}", phone) else time.strftime("%Y%m%d%H%M%S")


def age(now: str, then: str) -> float:
    """Seconds from `then` to `now`, both starting `YYYYMMDDHHMMSS`."""
    def t(s: str) -> datetime:
        return datetime.strptime(s[:14], "%Y%m%d%H%M%S")
    return (t(now) - t(then)).total_seconds()


def since(start: str, today: str) -> str:
    """The hilog time `MM-DD HH:MM:SS` as `YYYYMMDDHHMMSS000`. hilog shows no year: it is the phone's (`today`,
    from now()), or the year before when the month is later than the phone's (a December line read in January)."""
    year = int(today[:4]) - (start[:2] > today[4:6])
    return f"{year}{start[:2]}{start[3:5]}{start[6:].replace(':', '')}000"


@dataclass
class Fault:
    kind: str
    time: str  # YYYYMMDDHHMMSSmmm
    pid: str
    reason: str
    detail: list[str]


def _field(text: str, name: str) -> str:
    m = re.search(rf"^{name}:(.*)$", text, re.M)
    return m[1].strip() if m else ""


def _frames(text: str, start: str) -> list[str]:
    """The stack lines (`#NN ...`) right after the first line starting with `start`."""
    lines = text.splitlines()
    i = next((i for i, l in enumerate(lines) if l.startswith(start)), None)
    if i is None:
        return []
    out = []
    for line in lines[i + 1:]:
        if line.startswith("#"):
            out.append(HASH.sub("", line))
        elif out:
            break
    return out


def _top(frames: list[str]) -> list[str]:
    """The top FRAMES frames, then the first APP_FRAMES of the app's own code below them (a deep native stack
    can hide the .ets line that called it)."""
    return frames[:FRAMES] + [f for f in frames[FRAMES:] if ".ets:" in f][:APP_FRAMES]


def parse(kind: str, time: str, text: str) -> Fault:
    """The reason and the top frames of one fault log."""
    pid = _field(text, "Pid")
    if kind == "jscrash":
        reason = f"{_field(text, 'Error name') or _field(text, 'Reason')}: {_field(text, 'Error message')}"
        detail = _top([l.strip() for l in text.split("Stacktrace:", 1)[-1].split("HybridStack:", 1)[0].splitlines()
                       if l.strip()] if "Stacktrace:" in text else [])
    elif kind == "cppcrash":
        reason = _field(text, "Reason")
        fatal = _field(text, "LastFatalMessage")
        detail = ([f"LastFatalMessage: {fatal}"] if fatal else []) + _top(_frames(text, "Fault thread info"))
    else:  # appfreeze: the main thread's stack (its Tid is the Pid)
        reason = _field(text, "Reason")
        wait = re.search(r"^(Wait Event.*|.*exceed \d+ms.*)$", text, re.M)
        detail = ([wait[1].strip()] if wait else []) + (_top(_frames(text, f"Tid:{pid},")) if pid else [])
    return Fault(kind, time, pid, reason[:WIDTH], [l[:WIDTH] for l in detail])


def faults(folder: Path, bundle: str, pids: list[str], start: str, now: str) -> list[Fault]:
    """This bundle's fault logs in the fetched folder from these processes, written at or after `start`
    (`YYYYMMDDHHMMSS000`), oldest first. One with no Pid written in the last minute is still being written: kept,
    with pid ""; an older one never got its Pid, and can't be told apart from another process's."""
    found = []
    for f in folder.rglob("*.log"):
        if (s := stamp(f.name, bundle)) and s[1] >= start:
            fault = parse(*s, f.read_text(encoding="utf-8", errors="replace"))
            if fault.pid in pids or not fault.pid and age(now, fault.time) < STILL_WRITING:
                found.append(fault)
    return sorted(found, key=lambda x: x.time)


def show(f: Fault) -> list[str]:
    """`app crashed at HH:MM:SS (pid N): <reason>`, then the fault log's top lines, indented."""
    what = "app froze" if f.kind == "appfreeze" else "app crashed"
    at = f"{f.time[8:10]}:{f.time[10:12]}:{f.time[12:14]}"
    if not f.pid:
        return [f"{what} at {at}: its {f.kind} fault log is still being written; run hmfy log again"]
    return [f"{what} at {at} (pid {f.pid}): {f.kind} {f.reason}", *(f"  {l}" for l in f.detail)]
