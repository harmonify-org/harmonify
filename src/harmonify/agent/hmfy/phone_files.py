"""hmfy put-file, get-file, mkdir, rm-file and their src- twins: test files onto a phone's shared storage, and an
app's files back into the work folder. hdc and adb only push and pull harmonify's own temp copy and a fixed staging
file; the phone's shell rebuilds the real path from octal escapes, so no name the AI or an app chose is text in any
command. A put or a folder harmonify makes is recorded before the phone changes, so harmonify removes it later."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import sys
import tempfile
import unicodedata
from collections.abc import Callable
from pathlib import Path

from harmonify.system import files

from .locks import lock
from .settings import DATA, EMULATOR, SRC_SERIAL, WORK, hm_lock, hm_serial, src_lock

MAX_FILE = 10 << 20  # a put or a get, bytes
MAX_PUTS, MAX_PUT_BYTES, MAX_GETS = 100, 100 << 20, 50  # per run (a failed get counts too)
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")  # a put's file name; also every local name a get writes
WINDOWS_NAME = re.compile(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?", re.I)  # Windows opens a device instead
COUNTS, COUNTS_LOCK = "phone-files.json", "phone-files.lock"  # the run's counts, in harmonify-data
MAX_LEVELS = 64  # FOLDER's levels below a phone's storage, at most (rm-folder: 2, those the run-start marker lists)
# a path below a phone's storage, file name included, at most, in UTF-8 bytes: the longest phone line (4 characters a
# byte) stays well under Windows' 32,767-character command line
MAX_PATH = 1024
PUT_USAGE = ("usage: hmfy {cmd} [--replace] <file> [FOLDER]   (FOLDER: up to 64 folder levels below the phone's "
             "storage, as its file picker shows them, e.g. Download/Backups; default Download; with the file's name at "
             "most 1,024 bytes)")
GET_USAGE = ("usage: hmfy {cmd} FOLDER/NAME   (FOLDER: up to 64 folder levels below the phone's storage, e.g. Download;"
             " FOLDER/NAME at most 1,024 bytes)")
MKDIR_USAGE = ("usage: hmfy {cmd} FOLDER   (up to 64 folder levels below the phone's storage, e.g. Download/Backups/x;"
               " at most 1,024 bytes)")
RM_FILE_USAGE = ("usage: hmfy {cmd} FOLDER/NAME   (a test file harmonify put there, e.g. Download/backup.json; at most "
                 "1,024 bytes)")
RM_USAGE = ("usage: hmfy {cmd} FOLDER   (a folder made during this run, one or two levels below the phone's storage, "
            "e.g. Download/Backups)")
# the phone's standard folders, casefolded: never deleted, whatever the marker says
STANDARD = frozenset(n.casefold() for n in ("Alarms", "Audiobooks", "DCIM", "Documents", "Download", "Movies", "Music",
                                            "Notifications", "Pictures", "Podcasts", "Recordings", "Ringtones",
                                            "Desktop"))
# the last line of every check a write or a delete follows: without it the phone's answer (an hdc [Fail], nothing, a
# cut connection) says nothing, and nothing is written
CHECKED = "HMFY_CHECKED"
PLACEHOLDER = "hmfy_mkdir"  # the file in a HarmonyOS mkdir's folder tree: hdc sends files, not empty folders


def _part(p: str, folder: bool) -> bool:
    """One part of a phone path as an app or a picker may name it: no `/`, NUL, control character or line or paragraph
    separator (none can fake a line of phone output), not `.` or `..`, at most 255 bytes; a folder's never starting
    with `.`."""
    try:
        size = len(p.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    return 0 < size <= 255 and p not in (".", "..") and "/" not in p \
        and not any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in p) and not (folder and p.startswith("."))


def _folders(text: str, usage: str, most: int = MAX_LEVELS, name: str = "") -> list[str]:
    """FOLDER's parts: 1 to `most`, the first never Android (apps' private data) in any letter case nor starting with
    `-` (a stray option); with the file `name` in it, at most MAX_PATH bytes."""
    parts = text.strip("/").split("/")
    if not 1 <= len(parts) <= most or not all(_part(p, True) for p in parts) or parts[0].casefold() == "android" \
            or parts[0].startswith("-") or len("/".join(parts + ([name] if name else [])).encode()) > MAX_PATH:
        levels = "one or two levels" if most == 2 else f"1 to {most} levels"
        sys.exit(f"refused: {text!r} isn't a folder {levels} below the phone's storage (not Android, no part starting"
                 f" with ., not starting with -, at most {MAX_PATH:,} bytes with the file's name)\n{usage}")
    return parts


def _file(a: list[str], usage: str) -> list[str]:
    """FOLDER/NAME's parts: FOLDER's (`_folders`), then NAME."""
    parts = a[0].strip("/").split("/") if len(a) == 1 else []
    if len(parts) < 2 or not _part(parts[-1], False):
        sys.exit(usage)
    return [*_folders("/".join(parts[:-1]), usage, name=parts[-1]), parts[-1]]


def _levels(phone: str, folders: list[str]) -> list[str]:
    """The shell text setting `d` to each level of `folders` below the phone's storage in turn, one name at a time
    (put_records.at): a deep folder's line grows with its path, not with its square."""
    from harmonify.devices import put_records as rec

    return [rec.at("d", f"{rec.ROOTS[phone]}/{folders[0]}"), *(rec.at("d", f, "$d/") for f in folders[1:])]


def _scan(phone: str, folders: list[str]) -> list[str]:
    """The shell text printing HMFY_NEW<i> for each level of `folders` not on the phone, HMFY_FILE<i> for one that is
    there but isn't a folder (`_new` reads it)."""
    return [f'{d}; [ -d "$d" ] || {{ [ -e "$d" ] && echo HMFY_FILE{i} || echo HMFY_NEW{i}; }}'
            for i, d in enumerate(_levels(phone, folders))]


def _new(out: set[str], dirs: list[str]) -> list[int]:
    """The levels of `dirs` the scan (`_scan`) printed as missing; exits when one is a file."""
    if file := next((d for i, d in enumerate(dirs) if f"HMFY_FILE{i}" in out), None):
        sys.exit(f"refused: {file} is a file on the phone, not a folder")
    return [i for i in range(len(dirs)) if f"HMFY_NEW{i}" in out]


def _phone(phone: str) -> tuple[Callable[[str], str], Callable[[str, str], str], Callable[[str, str], str], Path, str]:
    """The phone's (shell line, push, pull, lock file, serial as recorded)."""
    if phone == "harmonyos":
        from .harmonyos import hdc

        return (lambda line: hdc("shell", line), lambda a, b: hdc("file", "send", a, b),
                lambda a, b: hdc("file", "recv", a, b), hm_lock(), hm_serial())
    from .android import _serial, adb

    _serial()  # the emulator booted first, outside the lock
    return (lambda line: adb("shell", line), lambda a, b: adb("push", a, b, timeout=120),
            lambda a, b: adb("pull", a, b, timeout=120), src_lock(), "emulator" if EMULATOR else SRC_SERIAL)


def _count(what: str, size: int = 0) -> None:
    """Counts a put of `size` bytes or a get against the run's limits (the counts start again with each run-start
    record), under their own lock: the two phones' commands share them. Exits when a limit is reached."""
    from harmonify.migration import layout

    from .verdicts import _lines

    if DATA.name != layout.DATA or not (DATA / "records").is_dir():
        sys.exit("refused: put-file and get-file work only in a harmonify migration")
    run = next((r.get("t") for r in reversed(_lines(DATA / "records" / "run.jsonl")) if r.get("type") == "run-start"),
               "")
    with lock(DATA / COUNTS_LOCK, "phone files", wait=60, make_folder=False):
        try:
            counts = json.loads(files.read_beneath(DATA, COUNTS, 1 << 16) or b"{}")
        except ValueError:
            counts = {}
        if not isinstance(counts, dict) or counts.get("run") != run:
            counts = {"run": run}
        n = {k: v if isinstance(v := counts.get(k), int) else 0 for k in ("puts", "put_bytes", "gets")}
        if what == "put":
            if n["puts"] >= MAX_PUTS or n["put_bytes"] + size > MAX_PUT_BYTES:
                sys.exit(f"refused: this run's limit of {MAX_PUTS} puts and {MAX_PUT_BYTES >> 20} MB is reached")
            counts.update(puts=n["puts"] + 1, put_bytes=n["put_bytes"] + size)
        else:
            if n["gets"] >= MAX_GETS:
                sys.exit(f"refused: this run's limit of {MAX_GETS} gets is reached")
            counts.update(gets=n["gets"] + 1)
        files.replace_beneath(DATA, COUNTS, json.dumps(counts).encode())


def put_name_refusal(phone: str, name: str, host: str = sys.platform) -> str | None:
    """None when a put may give the phone's file `name`, else the refusal. Every phone: a path part (`_part`), never
    .nomedia. Android: the name reaches it only as octal, but no `#`, `?` or `%` (the media scan's `file://` URI reads
    them as URI syntax, so a picker may never see the file). HarmonyOS: the name is an `hdc file send` argument, so an
    allowlist per host OS; a Linux and a macOS host's are proven (space, leading dot, letters of any language: macOS's
    probe sent "my file.txt", ".hidden.txt", Turkish, Chinese and accented names through hdc 26.0.0.865 intact),
    Windows keeps `NAME` until a probe there."""
    if not _part(name, False):
        return f"refused: {name!r} can't be a file name on the phone: rename the file first"
    if name.casefold() == ".nomedia":
        return "refused: .nomedia would hide the phone's pictures from its gallery: use another name"
    if phone != "harmonyos":
        return None if not any(c in name for c in "#?%") else (
            "refused: on the Android device a file name can't hold #, ? or %: rename the file first")
    if not (host.startswith("linux") or host == "darwin"):
        return None if NAME.fullmatch(name) else (
            f"refused: the name {name!r} takes letters, digits, _ . - only (not starting with . or -), at most 100: "
            f"rename the file first")
    if name[0] in "- " or name[-1] == " " or not all(
            c in "_.- " or (c.isascii() and c.isalnum()) or unicodedata.category(c).startswith("L") for c in name):
        return ("refused: on the HarmonyOS phone a file name takes letters (any language), digits, spaces and _ . - "
                "(not starting with - or a space): rename the file first")
    return None


def put_file(phone: str, a: list[str]) -> None:
    """The work folder's file `a[0]` onto the phone, in Download or `a[1]`. Over a file there only after `--replace`,
    and only over harmonify's own put while it still holds what was put, or over an app's file in a folder made during
    this run (`made_line`): never over a file the user may have had. The app's file is recorded too ("app"), so a
    replace that never lands isn't reported as a changed test file; it is never deleted. HarmonyOS: hdc sends it
    straight to its path, over the file there too (the shell user can't create files or folders in shared storage, hdc
    can), so its folders' names are in put's pattern, the file's name in put_name_refusal's, and the folder must exist
    (hmfy mkdir). Android: the shell copies it from staging, over the file in place (the same inode)."""
    from harmonify.devices import put_records as rec

    from .verdicts import _lines

    cmd = "put-file" if phone == "harmonyos" else "src-put-file"
    usage = PUT_USAGE.format(cmd=cmd)
    replace = a[:1] == ["--replace"]
    a = a[1:] if replace else a
    if not 1 <= len(a) <= 2 or any(x.startswith("--") for x in a):  # --replace comes first, never as FOLDER
        sys.exit(usage)
    p = Path(os.path.abspath(a[0]))
    if WORK not in p.parents:
        sys.exit(f"refused: {a[0]} is not inside the work folder {WORK}")
    if refusal := put_name_refusal(phone, p.name):
        sys.exit(refusal)
    data = files.read_beneath(WORK, p.relative_to(WORK), MAX_FILE, single=True)
    if data is None or len(data) > MAX_FILE:
        sys.exit(f"refused: {a[0]} is not a regular file of at most {MAX_FILE >> 20} MB with one name (no link)")
    folders = _folders(a[1] if len(a) > 1 else "Download", usage, name=p.name)
    hm = phone == "harmonyos"
    if hm and not all(NAME.fullmatch(f) for f in folders):
        sys.exit("refused: on the HarmonyOS phone a folder name takes letters, digits, _ . - only (no spaces): choose "
                 "or make such a folder in the app's own picker")
    dirs = [rec.ROOTS[phone] + "/" + "/".join(folders[:i + 1]) for i in range(len(folders))]
    target, staged, digest = f"{dirs[-1]}/{p.name}", f"{rec.STAGING}/put", hashlib.sha256(data).hexdigest()
    tag = rec.run_tag(_lines(DATA / "records" / "run.jsonl")) if replace else ""
    shell, push, _, lock_file, serial = _phone(phone)
    with tempfile.TemporaryDirectory(prefix="hmfy-put-") as tmp:  # private: hdc and adb never get the agent's path
        copy = os.path.join(tmp, "put")
        with os.fdopen(os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600),
                       "wb") as f:
            f.write(data)
        with lock(lock_file, cmd):
            _count("put", len(data))
            puts = rec.entries()
            # the folders harmonify made: the deepest of them is checked like a first or second level
            made = [d for d in dirs if {"kind": phone, "serial": serial, "path": d, "dir": True} in puts]
            out = _checked(shell("; ".join([
                # the scan leaves `d` at the file's folder: the line holds the folder's path once less
                f"mkdir -p {rec.STAGING}", f"rm -f {staged}", *_scan(phone, folders),
                rec.at("p", p.name, "$d/"), '[ -e "$p" ] && echo HMFY_EXISTS',
                *([made_line(target, list(dict.fromkeys([*dirs[:2], *made[-1:]])), rec.marker(tag))] if tag else []),
                f"echo {CHECKED}"])), "put")
            new = [dirs[i] for i in _new(out, dirs)]
            over = "HMFY_EXISTS" in out
            if over and not replace:
                sys.exit(f"refused: {target} is already on the phone: put it under another name (--replace puts over "
                         f"a file you put), or (an app wrote it) delete it in the phone's Files app first")
            puts = rec.puts_of(puts, phone, serial, target)
            if over and (now := rec.file_sum(shell, target)) in (None, (0, "")):
                sys.exit("refused: the phone's answer to the check wasn't clear, so nothing was put; try again")
            if over and "HMFY_MADE" not in out and now not in rec.sums(puts):
                sys.exit(f"refused: {target} may be a file the user had: --replace puts only over a file harmonify put "
                         f"(unchanged since), or over an app's file in a folder made during this run by hmfy, or in "
                         f"the app's picker one or two levels below the storage")
            if hm and new:
                sys.exit(f"refused: {new[0]} isn't on the HarmonyOS phone: make it first (hmfy mkdir)")
            rec.add([{"kind": phone, "serial": serial, "path": d, "dir": True} for d in new]
                    + ([{"kind": phone, "serial": serial, "path": target, "size": now[0], "sha256": now[1],
                         "app": True}] if over and now not in rec.sums(puts) else [])
                    + [{"kind": phone, "serial": serial, "path": target, "size": len(data), "sha256": digest}])
            if hm:
                push(copy, target)
                done = shell(f'{rec.at("p", target)}; stat -c %s -- "$p"; sha256sum < "$p"')
            else:
                push(copy, staged)
                done = shell("; ".join([
                    *([f'{d}; mkdir -- "$d"' if dirs[i] in new else d
                       for i, d in enumerate(_levels(phone, folders))] if new else []),
                    rec.at("p", target),
                    # chmod: the pickers must read the copy whatever mode the staging file had. A replace copies over
                    # the file in place, never into a folder
                    f'if [ {"-d" if over else "-e"} "$p" ]; then echo HMFY_EXISTS; else cp -- {staged} "$p" && '
                    f'echo HMFY_COPIED && chmod 664 "$p"; fi',
                    f"rm -f {staged}", 'stat -c %s -- "$p"',
                    # so the pickers list it: the media scan of that one file
                    'am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d "file://$p" > /dev/null']))
    # HarmonyOS: the hash too, since a replace of the same size that never landed has the right size
    if not {str(len(data)), *(() if hm else ("HMFY_COPIED",))} <= rec.said(done) or hm and digest not in (done or ""):
        sys.exit(f"the file couldn't be put on the phone:\n{(done or '').strip()[-300:]}")
    print(target)


def _checked(out: str | None, what: str) -> set[str]:
    """The lines a check printed (put_records.said); exits when its last line, CHECKED, is missing."""
    from harmonify.devices import put_records as rec

    if CHECKED not in (lines := rec.said(out)):
        sys.exit(f"refused: the phone's answer to the check wasn't clear, so nothing was {what}; try again:\n"
                 f"{(out or '').strip()[-300:]}")
    return lines


def made_line(path: str, levels: list[str], marker: str) -> str:
    """The shell line printing HMFY_MADE when the phone's file `path` may be replaced as an app's: a regular file one of
    whose folder's `levels` (its first and second, and the deepest one harmonify made) was made during this run, as
    rm-folder checks a folder (`_listed`, `_older`, with this run's marker there)."""
    from harmonify.devices import put_records as rec

    return "; ".join([rec.at("p", path), rec.at("m", marker), *(
        f'{rec.at("f", f)}; [ -f "$m" ] && [ -f "$p" ] && {{ {_listed("f")}[ -z "$e" ] && [ -z {_older("f")} ] '
        f'&& echo HMFY_MADE; }}' for f in levels)])


def _listed(var: str) -> str:
    """Shell text setting `e` when the folder `$var` is on the marker `$m`'s list of folders from before the run,
    checked twice: by name (any ASCII case; a folder deleted and made again during the run has a new inode) and by
    the folder itself (`-ef`, so another letter case or Unicode form of the name, which the phones' shared storage takes
    for the same folder, is still found)."""
    return (f'e=; grep -Fixq -- "${var}/" "$m" && e=1; '
            f'while IFS= read -r d || [ -n "$d" ]; do [ "$d" -ef "${var}" ] && e=1; done < "$m"; ')


def _older(var: str) -> str:
    """Shell text: the first file in the folder `$var` (itself too) not newer than the marker `$m`, or `find`'s error,
    so it is empty only when everything there came after the run's start."""
    return f'"$(find "${var}" ! -newer "$m" 2>&1 | head -n 1)"'


def rm_folder_line(path: str, marker: str) -> str:
    """The one shell line deleting the phone folder `path`: only with this run's marker there, the folder not
    on the marker's list of folders from before the run (`_listed`), and nothing in it older than the marker (`_older`;
    a `find` error counts as an older file: it refuses)."""
    from harmonify.devices import put_records as rec

    return "; ".join([rec.at("p", path), rec.at("m", marker),
                      '[ -f "$m" ] || { echo HMFY_NOMARK; exit; }; [ -d "$p" ] || { echo HMFY_NODIR; exit; }; '
                      + _listed("p") + 'if [ -n "$e" ]; then echo HMFY_EXISTED; '
                      f'elif [ -n {_older("p")} ]; then echo HMFY_OLD; '
                      'else rm -r -- "$p"; fi; '
                      '[ -e "$p" ] || echo HMFY_GONE'])


def rm_folder(phone: str, a: list[str]) -> None:
    """Deletes the phone's folder `a[0]` (one or two levels below its storage) when it was made during this run: for a
    check of what an app does when its folder is gone. Every refusal the PC can make comes before any phone command."""
    from harmonify.devices import put_records as rec

    from .verdicts import _lines

    cmd = "rm-folder" if phone == "harmonyos" else "src-rm-folder"
    usage = RM_USAGE.format(cmd=cmd)
    if len(a) != 1:
        sys.exit(usage)
    parts = _folders(a[0], usage, 2)
    if len(parts) == 1 and parts[0].casefold() in STANDARD:
        sys.exit(f"refused: {parts[0]} is one of the phone's standard folders: harmonify deletes only a folder made "
                 f"during the run")
    no_mark = "refused: harmonify has no run-start mark on this phone (start the migration again)"
    if not (tag := rec.run_tag(_lines(DATA / "records" / "run.jsonl"))):
        sys.exit(no_mark)
    p = rec.ROOTS[phone] + "/" + "/".join(parts)  # as put and get build theirs, so it matches the marker's lines
    shell, _, _, lock_file, _ = _phone(phone)
    with lock(lock_file, cmd):
        out = shell(rm_folder_line(p, rec.marker(tag)))
    got = rec.said(out)
    for word, text in (("HMFY_NOMARK", no_mark), ("HMFY_NODIR", f"refused: {p} isn't a folder on the phone"),
                       ("HMFY_EXISTED", "refused: this folder existed before the run started; make a new folder in "
                                        "the app's picker"),
                       ("HMFY_OLD", f"refused: {p} holds files from before this run: harmonify deletes only a folder "
                                    f"made during the run. Make a new folder in the app's own picker, let the app use "
                                    f"it, then delete that one.")):
        if word in got:
            sys.exit(text)
    if rec.GONE not in got:
        sys.exit(f"the folder couldn't be deleted fully:\n{(out or '').strip()[-300:]}")
    print(f"deleted: {p}")


def mkdir(phone: str, a: list[str]) -> None:
    """Makes the phone's folder `a[0]` for test files (up to 64 levels below its storage): each missing level is
    recorded before any is made, so harmonify removes it at the run's end while it is empty (put_records.clean_up).
    Android: the shell makes them. HarmonyOS: its shell user can't make folders in shared storage, hdc can: a local
    folder holding a placeholder file goes to each missing level in turn (hdc gives a missing destination the folder's
    contents; one level at a time keeps the local path short), then the placeholders are removed; so its names are in
    put's pattern and ones every computer can hold (`local_name`). The placeholders are recorded with the levels."""
    from harmonify.devices import put_records as rec

    cmd = "mkdir" if phone == "harmonyos" else "src-mkdir"
    usage = MKDIR_USAGE.format(cmd=cmd)
    if len(a) != 1:
        sys.exit(usage)
    folders = _folders(a[0], usage)
    hm = phone == "harmonyos"
    if hm and not all(local_name(f) == f for f in folders):
        sys.exit("refused: on the HarmonyOS phone a folder harmonify makes takes letters, digits, _ . - only (no "
                 "spaces, not starting with . or -, not ending with ., not a device name such as CON)")
    dirs = [rec.ROOTS[phone] + "/" + "/".join(folders[:i + 1]) for i in range(len(folders))]
    levels = _levels(phone, folders)
    shell, push, _, lock_file, serial = _phone(phone)
    with tempfile.TemporaryDirectory(prefix="hmfy-mkdir-") as tmp:  # private: hdc never gets the agent's path
        with lock(lock_file, cmd):
            if not (new := _new(_checked(shell("; ".join([*_scan(phone, folders), f"echo {CHECKED}"])), "made"), dirs)):
                print(f"already there: {dirs[-1]}")
                return
            first = new[0]  # every level below a missing one is missing too
            _count("put")
            placeholders = []
            if hm:
                placeholders = [{"kind": phone, "serial": serial, "path": f"{d}/{PLACEHOLDER}", "size": 1,
                                 "sha256": hashlib.sha256(b"\n").hexdigest()} for d in dirs[first:]]
                for i in range(first, len(dirs)):
                    try:
                        Path(tmp, str(i), folders[i]).mkdir(parents=True)
                        Path(tmp, str(i), folders[i], PLACEHOLDER).write_bytes(b"\n")
                    except OSError as e:
                        sys.exit(f"refused: this computer can't hold that folder to send ({e.strerror}): use "
                                 f"shorter folder names")
            rec.add([{"kind": phone, "serial": serial, "path": d, "dir": True} for d in dirs[first:]] + placeholders)
            if hm:
                for i in range(first, len(dirs)):
                    push(os.path.join(tmp, str(i), folders[i]), dirs[i])
                # each placeholder where it was sent (a send that nested its folder fails), then removed
                made = shell("; ".join(["k=", *(f'{d}; [ -f "$d/{PLACEHOLDER}" ] || k=1; rm -f -- "$d/{PLACEHOLDER}"; '
                                                f'[ -e "$d/{PLACEHOLDER}" ] && k=1' if i >= first else d
                                                for i, d in enumerate(levels)),
                                        '[ -d "$d" ] && [ -z "$k" ] && echo HMFY_MADE']))
                if "HMFY_MADE" in rec.said(made):
                    rec.forget(placeholders)
            else:
                made = shell("; ".join([*(f'{d}; mkdir -- "$d"' if i >= first else d for i, d in enumerate(levels)),
                                        '[ -d "$d" ] && echo HMFY_MADE']))
    if "HMFY_MADE" not in rec.said(made):
        sys.exit(f"the folder couldn't be made on the phone:\n{(made or '').strip()[-300:]}")
    print(dirs[-1])


def rm_file(phone: str, a: list[str]) -> None:
    """Deletes the phone's file `a[0]` (FOLDER/NAME below its storage) when harmonify put it there and it still holds
    what was put, then forgets its records: for a check of what an app does when its file is gone. Never a file the
    user or an app wrote."""
    from harmonify.devices import put_records as rec

    cmd = "rm-file" if phone == "harmonyos" else "src-rm-file"
    path = rec.ROOTS[phone] + "/" + "/".join(_file(a, RM_FILE_USAGE.format(cmd=cmd)))
    shell, _, _, lock_file, serial = _phone(phone)
    with lock(lock_file, cmd):
        if not (puts := rec.puts_of(rec.entries(), phone, serial, path)):
            sys.exit(f"refused: harmonify didn't put {path} there: it deletes only a test file it put (hmfy put-file)")
        left = rec.remove(shell, path, puts)
        if left:
            sys.exit(f"refused: {path} changed since harmonify put it (an app wrote it): harmonify deletes only "
                     f"what it put")
        if left is None:
            sys.exit("the file couldn't be deleted: the phone didn't answer clearly")
        rec.forget(puts)
    print(f"deleted: {path}")


def local_name(name: str) -> str:
    """The local name of an app's file `name`: put's pattern (every other character `_`), never a Windows device name,
    no dot at its end."""
    clean = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    if not re.match(r"[A-Za-z0-9_]", clean) or WINDOWS_NAME.fullmatch(clean.rstrip(".")):
        clean = "_" + clean
    return clean[:100].rstrip(".")


def save(phone: str, name: str, data: bytes) -> str:
    """`data` as phone-files/<phone>/`name` in the work folder (`name`.<n> when that is taken), never through a link
    and never over a file there; the path written."""
    from .harmonyos import WRITTEN

    for n in itertools.count():
        rel = f"phone-files/{phone}/{name}" + (f".{n}" if n else "")
        try:
            fd = files.open_beneath(WORK, rel, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                                    0o644, make=True)
        except FileExistsError:
            continue
        except OSError as e:
            sys.exit(f"refused: phone-files/{phone} can't be written ({e.strerror}: a link, or not a folder)")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        WRITTEN.append(rel)
        return str(WORK / rel)
    raise AssertionError  # unreachable: count() never ends


def _regular(out: str) -> int | None:
    """The size in `stat -c '%F %s'` output of a regular file; None for anything else."""
    found = re.search(r"^regular (?:empty )?file (\d+)\r?$", out, re.M)
    return int(found[1]) if found else None


def get_file(phone: str, a: list[str]) -> None:
    """The phone's file `a[0]` (FOLDER/NAME below its storage) into the work folder."""
    from harmonify.devices import put_records as rec

    cmd = "get-file" if phone == "harmonyos" else "src-get-file"
    parts = _file(a, GET_USAGE.format(cmd=cmd))
    source, staged = rec.ROOTS[phone] + "/" + "/".join(parts), f"{rec.STAGING}/get"
    shell, _, pull, lock_file, _ = _phone(phone)
    with tempfile.TemporaryDirectory(prefix="hmfy-get-") as tmp:  # private: hdc and adb never write into work/
        got = Path(tmp) / "get"
        with lock(lock_file, cmd):
            _count("get")
            out = shell("; ".join([f"mkdir -p {rec.STAGING}", f"rm -f {staged}", rec.at("p", source),
                                   "stat -c '%F %s' -- \"$p\""]))
            if (size := _regular(out)) is None:
                sys.exit(f"refused: {source} is not a file on the phone\n{out.strip()[-300:]}")
            if size > MAX_FILE:
                sys.exit(f"refused: {source} is over {MAX_FILE >> 20} MB")
            # the staging copy measured again (no app writes there): the limit is exact before anything is pulled
            size = _regular(shell(f'{rec.at("p", source)}; cp -- "$p" {staged}; stat -c \'%F %s\' {staged}'))
            if size is None or size > MAX_FILE:
                shell(f"rm -f {staged}")
                sys.exit(f"the file couldn't be copied on the phone, or it grew over {MAX_FILE >> 20} MB")
            pull(staged, str(got))
            shell(f"rm -f {staged}")
        try:
            data = got.read_bytes() if got.is_file() and got.stat().st_size <= MAX_FILE else None
        except OSError:
            data = None
        if data is None or len(data) > MAX_FILE:
            sys.exit(f"the file couldn't be fetched from the phone (or it grew over {MAX_FILE >> 20} MB)")
    print(save(phone, local_name(parts[-1]), data))
