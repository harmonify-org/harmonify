"""What harmonify's boxes were refused, one record per box: refusals expected by design are only counted, the rest
kept in full, and a failed build names them. Sources: the build's own errors and the proxy's refused hosts; on macOS
also Seatbelt's reports in the system log, which only an administrator may read and which arrive after the box ends
(a box's record waits GRACE for them)."""

from __future__ import annotations

import collections
import contextlib
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from harmonify.system.box import Policy

TAG = "harmonify-box"  # in every Seatbelt denial's report
CAP = 50  # refusals kept in full per box; the rest are counted (`more`)
GRACE = 3.0  # seconds within which the system log hands its reader a box's last denials
NAMED = "harmonify's sandbox refused this build: "
# Seatbelt's report of one denial as the system log has it (its tag on the next line)
LINE = re.compile(r"(?:(\d+) duplicate reports? for )?Sandbox: (.+?)\((\d+)\) deny\(\d+\) (\S+)(?: (.*))?")
# an error of the build's naming a refused path: EPERM (Seatbelt), EACCES, EROFS (Linux's read-only binds), Java's,
# Windows' access denied
SAID = re.compile(r"Operation not permitted|Permission denied|Read-only file system|Access is denied|EACCES|EPERM|EROFS"
                  r"|AccessDeniedException", re.I)
PATH = re.compile(r"(?<![\w/.:~-])(/(?!/)[^\s'\"`:,;()]+|[A-Za-z]:\\[^\s'\"`:,;()]+)")
# what a box refuses, as the agent's line and the records name them (messages: box.blocked_<class>)
CLASSES = ("private", "write", "network", "service", "process")
READ_ONLY = re.compile(r"Read-only file system|EROFS", re.I)

_sink: Callable[[dict[str, Any]], None] | None = None
_lock = threading.Lock()
_boxes: dict[str, dict[str, Any]] = {}  # tag -> its name, network, and what it was refused so far
_names: dict[str, tuple[str, bool]] = {}  # tag -> (name, fetch) of a box that ended: a helper it left may say more
_raw: collections.deque[bytes] = collections.deque()  # the log's lines, read during a build, parsed after it (_drain)
_count = itertools.count(1)
_log: subprocess.Popen[bytes] | None = None


def tag() -> str:
    """A new box's tag (macOS: in every denial its profile reports)."""
    return f"{TAG}-{os.getpid()}-{next(_count)}"


def to(sink: Callable[[dict[str, Any]], None] | None, log: bool = True) -> None:
    """The run's records from now (`sink`: one record's fields; `log`: macOS's system log read too), or no more
    (None: every box's record is written first, the reader ended)."""
    global _sink, _log
    if sink is not None:
        _sink = sink
        if log and sys.platform == "darwin" and _log is None:
            _log = _reader()
        return
    _drain()
    for t in list(_boxes):
        _flush(t)
    if _log is not None:
        _log.stdin.close()  # type: ignore[union-attr]  # its shell ends the reader (as when this process dies)
        try:
            _log.wait(5)
        except subprocess.TimeoutExpired:
            _log.kill()
        _log = None
    _sink = None


def _reader() -> subprocess.Popen[bytes] | None:
    """`log stream` of this process's boxes' denials, ended when this process's end closes stdin. A standard account
    isn't allowed to read it: the stream ends and the records rely on the other sources."""
    # settings reads left out: 93% of a build's denials (18,000 for an Xcode build), so not counted
    predicate = f'eventMessage CONTAINS "{TAG}-{os.getpid()}-" AND NOT eventMessage CONTAINS "deny(1) user-preference-"'
    try:
        # stdin as 3: a job in the background reads /dev/null
        p = subprocess.Popen(["/bin/sh", "-c", 'exec 3<&0; /usr/bin/log stream --style ndjson --predicate "$1" & '
                              'l=$!; { read _ <&3; kill $l; } & wait $l', "sh", predicate], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    threading.Thread(target=_raw.extend, args=(p.stdout,), daemon=True, name="box-denials").start()  # only queued
    return p


def _drain() -> None:
    """Parses the log's lines after a build, not during it: parsing them as they came made a small build 0.5 s
    slower (measured on macOS 26)."""
    while True:
        try:
            raw = _raw.popleft()
        except IndexError:
            return
        try:
            event = json.loads(raw)
        except ValueError:  # its first line, or a standard account's refusal
            continue
        first, _, rest = str(event.get("eventMessage", "")).partition("\n")
        if m := LINE.search(first):
            seen = _box(rest.strip())["seen"]
            with _lock:
                got = seen.setdefault((m[4], m[5] or "", m[2]), [0, str(event.get("timestamp", ""))])
                got[0] += int(m[1] or 1)


def _box(t: str) -> dict[str, Any]:
    name, fetch = _names.get(t, (t.removeprefix(f"{TAG}-{os.getpid()}-"), False))
    with _lock:
        return _boxes.setdefault(t, {"name": name, "fetch": fetch, "seen": {}, "said": {}, "kinds": {}, "later": []})


def ended(p: Any, policy: Policy, name: str, said: Iterable[str] = (), failed: bool = False) -> list[str]:
    """Records box `p`'s refusals now, or GRACE later when the system log is read; `said`: its output's lines SAID
    matched. When `failed`, returns its refusals in full as lines for the build's message."""
    t = getattr(p, "box_tag", "") or tag()
    b = _box(t)
    if (before := getattr(p, "box_listeners", None)) is not None:  # macOS, a loopback box: what it could reach
        from harmonify.system.box import macos

        with contextlib.suppress(OSError, subprocess.SubprocessError):
            b["later"] = macos.later_listeners(before)
    mine = [Path(x) for x in policy.rw]
    kept = [Path(x) for x in (*policy.ro_inside_rw, *policy.hidden)]
    private = [Path(os.path.expanduser("~")), *map(Path, policy.hidden)]
    with contextlib.suppress(OSError):
        from harmonify.system.box import private_paths

        private += map(Path, private_paths(policy))
    with _lock:
        b["name"], b["fetch"] = _names[t] = name, policy.net == "fetch"
        for line in said:
            if (paths := PATH.findall(line)) and (not any(Path(paths[-1]).is_relative_to(r) for r in mine)
                                                  or any(Path(paths[-1]).is_relative_to(r) for r in kept)):
                b["said"].setdefault(paths[-1], line.strip()[-300:])
                # what the box keeps out was read; anywhere else, written (reads elsewhere are allowed)
                b["kinds"].setdefault(paths[-1], "private" if not READ_ONLY.search(line) and any(
                    Path(paths[-1]).is_relative_to(r) for r in private) else "write")
        for line in getattr(getattr(p, "box_proxy", None), "lines", ()):
            if line.startswith("DENY"):
                b["seen"].setdefault(("proxy-refused", line.split()[-1], ""), [1, ""])
    logged = _log is not None and _log.poll() is None and getattr(p, "box_tag", "")
    if logged and failed:
        time.sleep(1)
    found = [f"{r['op']} {r['target']}" + (f" ({r['process']})" if r.get("process") else "")
             for r in _summary(b)[1]] if failed else []
    if found:  # the agent's line first: what class of thing the box refused
        found.insert(0, blocked(b.get("classes", {})))
    if logged:
        threading.Timer(GRACE, _flush, (t,)).start()
    else:
        _flush(t)
    return found


def kind(op: str, line: str = "") -> str:
    """The class (CLASSES) of one refusal, by its operation (Seatbelt's, "proxy-refused", or "said": the tool's own
    error `line`)."""
    if op == "said":
        return "write" if READ_ONLY.search(line) else "private"
    if op == "proxy-refused" or op.startswith("network"):
        return "network"
    if op.startswith(("file-write", "file-link", "ipc-posix-shm-write")):
        return "write"
    if op.startswith(("file-read", "user-preference")):
        return "private"
    return "process" if op.startswith(("process-info", "signal")) else "service"


def blocked(classes: Iterable[str]) -> str:
    """The agent's one line for what a box refused it, in English as every text the agent reads; "" for none."""
    from harmonify.messages import english

    found = [c for c in CLASSES if c in set(classes)]
    return english("box.blocked", what="; ".join(english("box.blocked_" + c) for c in found)) if found else ""


def _summary(b: dict[str, Any]) -> tuple[dict[str, int], list[dict[str, Any]], int]:
    """(the expected classes' counts, the rest in full up to CAP, how many more); every refusal counted by its
    class (CLASSES) too, in b["classes"]."""
    from harmonify.system.box import macos

    _drain()
    expected: collections.Counter[str] = collections.Counter()
    classes: collections.Counter[str] = collections.Counter()
    full: list[dict[str, Any]] = []
    more = 0
    with _lock:
        seen, said = list(b["seen"].items()), list(b["said"].items())
    for path, line in said:
        classes[b.get("kinds", {}).get(path) or kind("said", line)] += 1
    for (op, target, process), (n, when) in seen:
        classes[kind(op)] += n
        if kind_ := macos.expected(op, target, b["fetch"]):
            expected[kind_] += n
        elif len(full) < CAP:
            full.append({"op": op, "target": target, "process": process, "n": n, **({"t": when} if when else {})})
        else:
            more += n
    for path, line in said:
        if len(full) < CAP:
            full.append({"op": "said", "target": path, "line": line})
        else:
            more += 1
    b["classes"] = dict(classes)
    return dict(expected), full, more


def _flush(t: str) -> None:
    _drain()
    with _lock:
        b = _boxes.pop(t, None)
    if b is None or _sink is None:
        return
    expected, full, more = _summary(b)
    if expected or full or b["later"]:
        _sink({"box": b["name"], **({"classes": b["classes"]} if b.get("classes") else {}), "expected": expected,
               "refused": full,
               **({"more": more} if more else {}),
               **({"listeners_opened_after_start": b["later"]} if b["later"] else {})})


def record(fields: dict[str, Any]) -> None:
    """A record another harmonify process made (the final build's), into this run's."""
    if _sink is not None:
        _sink(fields)
