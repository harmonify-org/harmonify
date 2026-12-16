"""hmfy features, feature and verdict: read and change the feature list (harmonify-data/features.json)."""

from __future__ import annotations

import itertools
import json
import math
import os
import sys
import time
from pathlib import PurePosixPath

from harmonify.migration import features, layout
from harmonify.migration.features import split_ids
from harmonify.system import files

from . import starts
from .settings import CHECK_SOURCE, DATA

# `hmfy features` prints rows up to this many bytes of UTF-8: past about 30,000 bytes Claude Code shows a
# 2,000-character preview, so the `... more` line is lost, and Codex drops the middle rows
BYTES = 28_000
LOG = "hmfy.jsonl"
LOST: list[str] = []  # the tool this command lost (ios.py's WebDriverAgent): its log line's "lost"
BOX_LOG = ".harmonify/hmfy.jsonl"  # the work folder's: the commands run inside the sandbox (records/ is harmonify's)
LOOKS = {"harmonyos": {"screenshot", "ui", "gestures"}, "android": {"src-screenshot", "src-ui", "src-gestures"}}
NATIVE_SHOTS = "screenshots/native"  # an accepted `works: native:`'s screenshots, named by its first row
MAX_SHOT = 64 << 20  # bytes: an Android `screencap -p` is an uncompressed PNG, past phone_files.MAX_FILE on a busy screen
SAVED = {"harmonyos": {"screenshot", "gestures"}, "android": {"src-screenshot", "src-gestures"}}  # looks kept in a file
INSTALLS = {"install", "fresh"}
NOT_IN_ORIGINAL = "other: not in the original app"  # goal.md's block for a row with nothing to build
MAX_COMMANDS = 40  # a verdict's evidence names the newest this many phone commands, and each phone's newest saved look


def _lines(path) -> list[dict]:
    try:
        return _parsed(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return []


def _box_tried() -> list[dict]:
    """The sandbox's own log (BOX_LOG, which the box writes): what ran inside it, for `tried` only. A device or
    records command counts only from harmonify's records/, written by the forwarded command, out of the box's reach."""
    from .settings import DEVICE, RECORDS, WORK

    data = files.read_beneath(WORK, BOX_LOG, 1 << 24, single=True) or b""
    return [e for e in _parsed(data.decode("utf-8", "replace")) if e.get("cmd") not in DEVICE | RECORDS]


def _parsed(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _logged_args(cmd: str, a: list[str]) -> list[str]:
    """The arguments as logged: free text (it may hold a secret) is "<text>", never verbatim."""
    if cmd == "type":
        return [*a[:2], "<text>"]
    if cmd == "src-type":
        return ["<text>"]
    if cmd == "feature" and a[:1] == ["built"]:
        return ["built", *split_ids(" ".join(a[1:]).split())[0]]
    if cmd == "feature":
        return [*a[:2 if a[:1] == ["rename"] else 1], "<text>"]
    if cmd == "verdict":
        return [*split_ids(a)[0], "<text>"]
    if cmd == "resource":  # close <line> <why> | map <line> <target> [<why>]
        named = 3 if a[:1] == ["map"] else 2
        return [*a[:named], *(["<text>"] if len(a) > named else [])]
    if cmd == "grep":  # the pattern is text; the folders after it are not
        return ["<text>", *a[2 if a[:1] == ["--file"] else 1:]]
    if cmd in ("start", "src-start"):
        return starts.logged_args(a)
    if cmd in ("open-uri", "src-open-uri"):  # a link can carry a token
        return ["<text>" for _ in a]
    return a


def log_command(cmd: str, a: list[str], wrote: list[str], ok: bool, refused: bool = False) -> int:
    """Appends the command to records/hmfy.jsonl and returns the rows announced meanwhile (features.json's
    `announce`, reset under the list's lock). Only in a migration's harmonify-data folder: an hmfy run elsewhere logs
    nothing and makes no file. Never raises: a log can't fail a command. `refused`: a two-finger gesture the Android
    device can't make (features.blocked_reasons counts them)."""
    from .settings import DEVICE, FORWARDED, MAILBOX, WORK

    boxed = MAILBOX and not FORWARDED  # inside the sandbox: its own log; harmonify logs what it forwards in records/
    if DATA.name != layout.DATA or not boxed and not (DATA / "records").is_dir():
        return 0
    phone = "android" if cmd.startswith("src-") else "harmonyos" if cmd in DEVICE else ""
    t = time.time()
    line = json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z",
                       "cmd": cmd, "args": _logged_args(cmd, a), "phone": phone, "files": wrote, "ok": ok}
                      | ({"refused": "fingers"} if refused else {}) | ({"lost": LOST[-1]} if LOST and not ok else {}))
    try:  # one O_APPEND write is atomic on its own (on Windows too): no lock, and never lost to the list's state
        fd = files.open_own(WORK, BOX_LOG, append=True, mode=0o644) if boxed \
            else files.open_in(DATA / "records", LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        with os.fdopen(fd, "ab") as f:
            f.write((line + "\n").encode("utf-8"))
    except OSError:
        pass
    try:
        if not features.load(DATA).get("announce"):  # lock-free: the list is locked only to reset a count
            return 0
        with features.edit(DATA) as d:
            n, d["announce"] = d.get("announce", 0), 0
            return n
    except (OSError, SystemExit):
        return 0


def _looked(e: dict) -> bool:
    """Whether this log line looked at a screen: gestures saw it only with a burst (a burst step needs --burst)."""
    return e.get("cmd") not in ("gestures", "src-gestures") or e.get("args", [])[:1] == ["--burst"]


def _seen(lines: list[dict]) -> set[str]:
    return {e.get("cmd") for e in lines if _looked(e)}


def _window(log: list[dict]) -> int:
    """Where the lines a verdict rests on start: after the last install or verdict that went through. The native
    check and the stored evidence both read from here."""
    return max((i for i, e in enumerate(log) if e.get("ok") and e.get("cmd") in INSTALLS | {"verdict"}), default=-1) + 1


def works_refusal(log: list[dict], original_installed: bool, native: bool = False) -> str | None:
    """Why `works` is refused: no look at the build on the phone (and at the original, when it is installed) since
    the last install; for `works: native:`, no original to compare, or no screenshot of both since the last install or
    verdict, the window the verdict's evidence lists."""
    if native and not original_installed:
        return ("refused: works: native: needs the original app on the Android device, which this run doesn't have: "
                "give works or differs instead")
    done = [e for e in log if e.get("ok")]
    last = max((i for i, e in enumerate(done) if e.get("cmd") in INSTALLS), default=None)
    if last is None:
        return "refused: no install of the app yet: run hmfy install, look at it, then give the verdict"
    since = _seen(done[last + 1:])
    if not since & LOOKS["harmonyos"]:
        return "refused: no look at the HarmonyOS screen since the last install (hmfy screenshot or hmfy ui)"
    if original_installed and not since & LOOKS["android"]:
        return "refused: no look at the original app since the last install (hmfy src-screenshot or hmfy src-ui)"
    if native:
        saved = _seen([e for e in log[_window(log):] if e.get("ok")])
        if not saved & SAVED["harmonyos"]:
            return ("refused: works: native: needs a HarmonyOS screenshot since the last install or verdict "
                    "(hmfy screenshot FILE)")
        if not saved & SAVED["android"]:
            return ("refused: works: native: needs a screenshot of the original since the last install or verdict "
                    "(hmfy src-screenshot FILE)")
    return None


def keep_native_shots(log: list[dict], ids: list[str]) -> list[str]:
    """Copies of every screenshot of each phone in a native verdict's window, oldest first, named by its first row,
    relative to the work folder: the AI may give a later screenshot the same file name, which would replace the
    evidence, and its newest one may show the screen after the stock part closed."""
    from .settings import WORK

    window = [e for e in log[_window(log):] if e.get("ok") and _looked(e) and e.get("files")]
    kept = []
    for phone, saved in SAVED.items():
        for shot in [str(f) for e in window if e.get("cmd") in saved for f in e["files"]]:
            data = files.read_beneath(WORK, shot, MAX_SHOT, single=True)  # verdict runs outside the sandbox: no link
            if data is None:
                sys.exit(f"refused: works: native: {shot} is gone or not a plain file: take that screenshot again, "
                         "then give the verdict")
            for n in itertools.count(1):  # a later verdict on the same row keeps the earlier one's copies
                copy = f"{NATIVE_SHOTS}/{ids[0]}-{phone}-{n}{PurePosixPath(shot).suffix}"
                try:
                    fd = files.open_beneath(WORK, copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                                            0o644, make=True)
                except FileExistsError:
                    continue
                except OSError as e:
                    sys.exit(f"refused: works: native: {NATIVE_SHOTS} can't be written ({e.strerror}: a link, or not a "
                             "folder)")
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                kept.append(copy)
                break
    return kept


def _run_start(runs: list[dict]) -> int:
    """The index of the last run-start record; -1 without one."""
    return max((i for i, r in enumerate(runs) if r.get("type") == "run-start"), default=-1)


def this_run(log: list[dict], runs: list[dict]) -> list[dict]:
    """The log lines no older than the last run-start, compared to the second; all of them without a run-start."""
    from harmonify.migration import records  # only here: hmfy stays light

    start = _run_start(runs)
    since = records.seconds(runs[start].get("t")) if start >= 0 else -math.inf
    return [e for e in log if records.seconds(str(e.get("t", ""))[:19] + "Z") >= since]


def tried(command: str, log: list[dict], runs: list[dict]) -> bool:
    """Whether hmfy `command` was run this run (ok or not; a usage error counts too)."""
    return any(e.get("cmd") == command for e in this_run(log, runs))


def _evidence() -> tuple[dict, list[dict], bool, list[dict]]:
    """(the evidence for a verdict now, the command log, whether the original app is installed, the run records)."""
    runs = _lines(DATA / "records" / "run.jsonl")
    built = [r for r in runs if r.get("type") == "install" and r.get("ok") is True]
    start = _run_start(runs)
    original = [r for r in runs[start + 1:] if r.get("type") == "original-app"]
    log = _lines(DATA / "records" / LOG)
    phone = [e for e in log[_window(log):] if e.get("phone")]
    newest = {max((i for i, e in enumerate(phone) if e.get("ok") and _looked(e) and e.get("cmd") in SAVED[p]),
                  default=-1) for p in SAVED} - {-1}  # the saved looks a native verdict rests on stay named
    kept = sorted(newest | set(range(max(len(phone) - MAX_COMMANDS, 0), len(phone))))
    commands = [f"{phone[i].get('cmd')} {' '.join(map(str, phone[i].get('args', [])))}".strip() for i in kept]
    looks = LOOKS["harmonyos"] | LOOKS["android"]
    ev = {"hap": built[-1].get("hap", "") if built else "", "install_round": built[-1].get("n", 0) if built else 0,
          "commands": commands, "phone_commands": len(phone),
          # the checks that saw a screen: never a tap, a key or a listing
          "phone_looks": sum(bool(e.get("ok")) and e.get("cmd") in looks and _looked(e) for e in phone),
          "snapshot": built[-1].get("snapshot", "") if built else "", "built": built[-1].get("built", "") if built else ""}
    return ev, log, bool(original and original[-1].get("installed") is True), runs


def _refuse(e: ValueError) -> SystemExit:
    return SystemExit(f"refused: {e}")


def features_cmd(a: list[str]) -> None:
    which = a[0] if a[:1] and a[0] in ("open", "closed", "all") else "open"
    text = " ".join(a[1:] if a[:1] and a[0] == which else a).lower()
    d = features.load(DATA)
    rows = d["rows"]
    opened = set(features.open_ids(d))
    n = {s: sum(r["state"] == s and r["id"] not in opened for r in rows)
         for s in ("differs", "works", "platform", "blocked", "dropped")}
    n["differs"] = sum(r["state"] == "differs" for r in rows)
    opens, built = len(opened), sum(map(features.is_built, rows))
    p = d["list"]
    print(f"{len(rows)} rows: {opens} open ({n['differs']} differs, {built} built), {n['works']} works, {n['platform']} platform, "
          f"{n['blocked']} blocked, {n['dropped']} dropped. Feature list: list-maker "
          f"{p['maker']['state']}, missing pass {p['missing']['state']}.")
    shown = [r for r in rows if (which == "all" or (r["id"] not in opened) == (which == "closed"))
             and text in f"{r['id']} {r['name']}".lower()]
    rnd = features.round_now(DATA)
    left, printed = BYTES, 0
    for r in shown:
        why = "built" if features.is_built(r) else f"{r['state']}: {r['reason']}" if r["reason"] else r["state"]
        if w := features.waiting(r):
            why += "; " + _still_open(w, rnd)
        link = f" (main feature {r['main']})" if r.get("main", "detail") != "detail" else ""
        line = f"{r['id']} [{why}]{link} {r['name']}"
        if (left := left - len(line.encode()) - 1) < 0 and printed:
            break
        print(line)
        printed += 1
    if len(shown) > printed:
        print(f"... {len(shown) - printed} more: add TEXT to filter")
    if len(shown) == 1:
        print(json.dumps(shown[0]["detail"], ensure_ascii=False, indent=1))
        for v in shown[0]["verdicts"][-3:]:
            print(f"round {v.get('round', 0)} {v['result']}" + (f": {v['reason']}" if v.get("reason") else ""))


def _built(a: list[str], usage: str) -> None:
    ids, rest = split_ids(" ".join(a).split())
    if not ids or rest:
        sys.exit(usage)
    ids = list(dict.fromkeys(ids))
    if not any(r.get("type") == "install" and r.get("ok") is True for r in _lines(DATA / "records" / "run.jsonl")):
        sys.exit("refused: no install of the app yet: run hmfy install first, then mark what it holds as built")
    rnd = features.round_now(DATA)
    try:
        with features.edit(DATA) as d:
            features.built(d, ids, rnd)
    except ValueError as e:
        raise _refuse(e) from None
    print(f"{len(ids)} built, not checked yet")  # a count: the AI just wrote the ids


def feature_cmd(a: list[str]) -> None:
    usage = ('usage: hmfy feature add "<name>" | hmfy feature rename <id> "<name>" | '
             'hmfy feature built <id>[,<id>...]')
    if a[:1] == ["built"]:
        return _built(a[1:], usage)
    if a[:1] == ["add"] and len(a) > 1:
        what, args = "added", [" ".join(a[1:])]
    elif a[:1] == ["rename"] and len(a) > 2:
        what, args = "renamed", [a[1], " ".join(a[2:])]
    else:
        sys.exit(usage)
    rnd = features.round_now(DATA)
    try:
        with features.edit(DATA) as d:
            if what == "added":
                row_id = features.add(d, args[0], "ai", rnd)
            else:
                row_id = args[0]
                features.rename(d, row_id, args[1], rnd)
            name = features._row(d, row_id)["name"]  # type: ignore[index]
    except ValueError as e:
        raise _refuse(e) from None
    print(f"{row_id} {what}: {name}")


def _still_open(blocked: int, rnd: int) -> str:
    """What a row a lost tool blocked in round `blocked` waits for, said in round `rnd`."""
    return (f"still open: a lost harmonify tool blocked it in round {blocked}: "
            + ("run its command again now, then give its result" if rnd > blocked
               else "harmonify may start the tool again before the next round: check it again then"))


def _round_start(runs: list[dict], n: int) -> float:
    """When round `n` started (its session-start record), in seconds since the epoch; -inf without one."""
    from harmonify.migration import records  # only here: hmfy stays light

    return max((records.seconds(r.get("t")) for r in runs if r.get("type") == "session-start"
                and r.get("kind") == "round" and r.get("n") == n), default=-math.inf)


def _lost_tool(ids: list[str], command: str, log: list[dict], runs: list[dict]) -> bool:
    """Whether `command`'s last run this run lost its tool; refused when a row a lost tool blocked in an
    earlier round is blocked again without `command` run again in this one: the block must rest on a new try."""
    from harmonify.migration import records

    mine = [e for e in this_run(log, runs) if e.get("cmd") == command]
    rnd, d = features.round_now(DATA), features.load(DATA)
    late = [i for i in ids if (row := features._row(d, i)) is not None and 0 < features.waiting(row) < rnd]
    since = _round_start(runs, rnd)
    if late and not any(records.seconds(str(e.get("t", ""))[:19] + "Z") >= since for e in mine):
        sys.exit(f"refused: a lost harmonify tool blocked {', '.join(late)} in an earlier round: run hmfy {command} "
                 "again in this round first, then give the result it shows")
    return bool(mine and mine[-1].get("lost"))


def verdict_cmd(a: list[str]) -> None:
    ids, rest = split_ids(a)
    if not ids or not " ".join(rest).strip():
        sys.exit("usage: hmfy verdict <id>[,<id>...] works | works: better: <why> | \"works: native: <Android part> -> <HarmonyOS part>\" | differs: <how> | differs: platform: <why> | "
                 "blocked: <category>: <why> | dropped: <why>")
    ids = list(dict.fromkeys(ids))  # L001,L001 is one verdict
    try:
        kind, reason = features.parse_result(" ".join(rest))
        evidence, log, original, runs = _evidence()
        if kind == "works" and (why := works_refusal(log, original, reason.startswith("native:"))):
            sys.exit(why)
        if kind == "works" and reason.startswith("native:"):
            evidence["shots"] = keep_native_shots(log, ids)
        if kind == "works" and len(ids) == 1 and any(e.get("cmd") == "trigger-work" and e.get("ok") and e.get("args")
                                                     for e in log[_window(log):]):
            evidence["triggered"] = True  # the report: the system's own timing wasn't checked
        if kind == "blocked":
            category, command = features.blocked_category(reason, new=True)
            if category == features.EXISTING:  # harmonify's own, from its code check before the first round
                sys.exit("refused: blocked: existing is harmonify's own: check the row on the phones and give "
                         "works: existing: <what you checked>, or differs: <how>")
            if category == "tool" and command.startswith("src-") and not original:  # nothing to run it on
                sys.exit(f"refused: this run has no original app, so hmfy {command} is no reason to block a row: "
                         f"{CHECK_SOURCE} and give works or differs: <how>; block it only when it can't be "
                         "checked there either")
            if category == "tool" and command != "none":
                ran = log + _box_tried()
                if not tried(command, ran, runs):
                    sys.exit(f"refused: hmfy {command} wasn't run this run: run it first, or write "
                             "blocked: tool: none: <why> (a failure case you can't cause on both phones: "
                             "blocked: failure: <why>)")
                if _lost_tool(ids, command, ran, runs):
                    evidence["tool_lost"] = True
            if category == "account" and command == "login" and not (  # a key: no test account helps
                    tried("type-account", log, runs) or tried("src-type-account", log, runs)):
                sys.exit("refused: run hmfy type-account (or hmfy src-type-account) first: a test account may have been "
                         "given; if it answers that one was, build the login from the source and try it")
        rnd = features.round_now(DATA)
        with features.edit(DATA) as d:
            if kind == "blocked" and not reason.lower().startswith(NOT_IN_ORIGINAL) and (unbuilt := [
                    i for i in ids if (r := features._row(d, i)) is not None and not isinstance(r.get("built"), dict)]):
                # blocked is built but not checkable here; the mark stays on the row once it has a result
                raise ValueError(f"{', '.join(unbuilt)} isn't built: write it from the source, hmfy install, "
                                 f"hmfy feature built {','.join(unbuilt)}, then block it")
            features.verdict(d, ids, kind, reason, evidence, rnd)
            waits = {i: w for i in ids if (w := features.waiting(features._row(d, i)))}  # type: ignore[arg-type]
    except ValueError as e:
        raise _refuse(e) from None
    for i in ids:
        print(f"{i}: {kind}" + (f": {reason}" if reason else "") + (f"; {_still_open(waits[i], rnd)}" if i in waits
                                                                   else ""))
