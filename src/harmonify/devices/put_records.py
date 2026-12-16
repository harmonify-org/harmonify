"""The test files and folders the AI put on the phones (hmfy put-file, hmfy mkdir), recorded in phone-files.json
before each push. `clean_up` removes them at the run's end, the next start after a crash and uninstall: a file only
while it still matches its recorded size and hash, a folder only while it is empty. A path reaches a phone's shell only
as octal escapes (`at`), so no name an app or the AI chose is ever text in a phone command."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from harmonify import config
from harmonify.devices import phone_state
from harmonify.devices.matching import Device
from harmonify.migration import log

FILE = "phone-files.json"
# the shared storage root as each phone's system file picker shows it (measured on the phones)
ROOTS = {"harmonyos": "/storage/media/100/local/files/Docs", "android": "/sdcard"}
STAGING = "/data/local/tmp/hmfy_files"  # the only paths hdc and adb push to or pull from: fixed staging files
LOG = log.logger("devices")
GONE, KEPT = "HMFY_GONE", "HMFY_KEPT"
# the run-start marker: this run's start, listing the folders under ROOTS that existed then; hmfy rm-folder
# deletes only a folder made after it. Kept on the phone, like hmfy_burst
MARK = "/data/local/tmp/hmfy_run_start_"
MARKED = "HMFY_MARKED"
# a clean-up phone line takes one more folder while it is shorter than this: a folder's path (at most 1,024 bytes
# below the storage, 4 characters each) still keeps it well under Windows' 32,767-character command line
LINE = 12000


def at(var: str, path: str, under: str = "") -> str:
    """The shell text setting `var` to `path`, rebuilt on the phone from one octal escape per UTF-8 byte (printf's only
    argument): the line holds only this fixed text, digits, `\\` and `'`. `under`: fixed text before it, e.g. `$d/` for
    one folder level below the one in `d`."""
    octal = "".join(f"\\{b:03o}" for b in path.encode("utf-8"))
    return f"{var}=\"{under}$(printf '{octal}')\""


def said(out: str | None) -> set[str]:
    """The lines a phone command printed, stripped."""
    return {line.strip() for line in (out or "").splitlines()}


def run_tag(runs: list[dict]) -> str:
    """The marker's name part: the last run-start record's "t" with only its letters and digits; "" without one."""
    t = next((r.get("t") for r in reversed(runs) if r.get("type") == "run-start"), None)
    return re.sub(r"[^0-9A-Za-z]", "", t) if isinstance(t, str) else ""


def fresh_tag(before: list[dict], after: list[dict]) -> str:
    """This run's tag from the records read before and after its run-start was appended: "" when no new run-start
    was written (a full disk), so an older run's tag is never taken for this run's."""
    return run_tag(after) if _starts(after) > _starts(before) else ""


def _starts(runs: list[dict]) -> int:
    return sum(r.get("type") == "run-start" for r in runs)


def marker(tag: str) -> str:
    return MARK + tag


def mark_line(kind: str, tag: str) -> str:
    """The one shell line writing this run's marker only when it is missing: older runs' markers go first, and a
    failed listing leaves none. Fixed and alphanumeric text only, so no octal is needed."""
    m, r = marker(tag), ROOTS[kind]
    return (f"[ -f {m} ] && echo {MARKED} || {{ rm -f {MARK}*; ls -d {r}/*/ {r}/*/*/ > {m}.tmp 2>/dev/null; "
            f"[ -s {m}.tmp ] && mv {m}.tmp {m}; rm -f {m}.tmp; [ -f {m} ] && echo {MARKED}; }}")


def mark(device: Device, tag: str) -> bool:
    """Marks `device` with this run's start; True when the marker is there. An empty tag (no fresh run-start) only
    removes older runs' markers, so rm-folder refuses there, and is False."""
    if not tag:
        phone_state._shell(device, f"rm -f {MARK}*")
        return False
    return MARKED in said(phone_state._shell(device, mark_line(device.kind, tag)))


def _valid(e: object) -> bool:
    """An entry harmonify wrote: a path below the kind's storage root, a file's size and hash, or a folder."""
    if not isinstance(e, dict) or e.get("kind") not in ROOTS or not isinstance(e.get("serial"), str) \
            or not config.SERIAL.fullmatch(e["serial"]) or not isinstance(path := e.get("path"), str):
        return False
    root = ROOTS[e["kind"]] + "/"
    if not path.startswith(root) or any(p in ("", ".", "..") for p in path[len(root):].split("/")):
        return False
    return e.get("dir") is True or isinstance(e.get("size"), int) and isinstance(e.get("sha256"), str) \
        and bool(re.fullmatch(r"[0-9a-f]{64}", e["sha256"]))


def entries() -> list[dict]:
    """The puts not cleaned up yet, oldest first; [] when the file is missing or can't be read."""
    try:
        raw = config._load(config.config_path() / FILE).get("puts")
    except config.ConfigError as e:
        LOG.warning(f"{FILE} can't be read: {e}")
        return []
    return [e for e in raw if _valid(e)] if isinstance(raw, list) else []


def add(new: list[dict]) -> None:
    """Records `new` (each with kind, serial and path; a file's size and sha256, or dir: true), locked and atomic,
    before the phone is changed."""
    config.update_file(FILE, lambda data: data.update(puts=[*_puts(data), *new]))


def forget(old: list[dict]) -> None:
    config.update_file(FILE, lambda data: data.update(puts=[x for x in _puts(data) if x not in old]))


def _puts(data: dict[str, object]) -> list:
    return puts if isinstance(puts := data.get("puts"), list) else []


def puts_of(puts: list[dict], kind: str, serial: str, path: str) -> list[dict]:
    """The recorded puts of the file `path` on that phone: one, or more after put-file --replace."""
    return [e for e in puts if not e.get("dir") and (e["kind"], e["serial"], e["path"]) == (kind, serial, path)]


def sums(puts: list[dict], app: bool = False) -> set[tuple[int, str]]:
    """The (size, sha256) of what each of `puts` put on the phone; `app`: of the app's files a put-file --replace was
    over instead (recorded with "app": true, so a replace that never landed isn't taken for a changed test file; never
    removed)."""
    return {(e["size"], e["sha256"]) for e in puts if e.get("app", False) is app}


def file_sum(shell: Callable[[str], str | None], path: str) -> tuple[int, str] | None:
    """The phone's file `path` as (size, sha256); (0, "") when it isn't there; None when the phone didn't answer
    clearly."""
    out = shell(f'{at("p", path)}; if [ -e "$p" ]; then stat -c %s -- "$p"; sha256sum < "$p"; else echo {GONE}; fi')
    if GONE in said(out):
        return 0, ""
    found = re.match(r"\s*(\d+)\s*\n\s*([0-9a-f]{64})\b", out or "")
    return (int(found[1]), found[2]) if found else None


def remove(shell: Callable[[str], str | None], path: str, puts: list[dict]) -> bool | None:
    """Removes the phone's file `path` while it still holds what one of `puts`, its recorded puts, put there: False
    when it is gone now (removed, or no longer there), True when it is left because it changed, None when the phone
    didn't answer clearly."""
    if (now := file_sum(shell, path)) is None:
        return None
    if now == (0, ""):
        return False
    if now not in sums(puts):
        return True
    return False if GONE in said(shell(f'{at("p", path)}; rm -f -- "$p"; [ -e "$p" ] || echo {GONE}')) else None


def _rmdirs(device: Device, dirs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Removes the folders `dirs` (each after those inside it) from the phone while they are empty, in as few phone
    calls as LINE allows (a folder right after one inside it is that path cut by a level, so a deep mkdir's levels take
    one): (those gone now, those left because something is in them); the others didn't answer clearly."""
    out: set[str] = set()
    batch: list[str] = []
    for i, e in enumerate(dirs):
        if sum(map(len, batch)) > LINE:
            out |= said(phone_state._shell(device, "; ".join(batch)))
            batch = []
        up = batch and dirs[i - 1]["path"].rpartition("/")[0] == e["path"]
        batch.append(('p="${p%/*}"' if up else at("p", e["path"]))
                     + f'; [ -d "$p" ] && rmdir -- "$p" 2>/dev/null; [ -e "$p" ] && echo {KEPT}{i} || echo {GONE}{i}')
    out |= said(phone_state._shell(device, "; ".join(batch)))
    return ([e for i, e in enumerate(dirs) if f"{GONE}{i}" in out],
            [e for i, e in enumerate(dirs) if f"{KEPT}{i}" in out])


def clean_up(connected: Iterable[Device]) -> list[dict]:
    """Cleans up every recorded put whose phone is in `connected` (ready ones): the files, the last one first, a file's
    puts (put-file --replace adds one) together, once; then each phone's folders, each after those inside it. Returns
    the entries forgotten but left on the phone, which the user is told about: a folder only when nothing told is in
    it."""
    ready = {phone_state._key(d): d for d in connected if d.ready}
    told: list[dict] = []
    done: list[dict] = []
    puts = entries()
    for e in reversed(puts):
        if e.get("dir") or (d := ready.get((e["kind"], e["serial"]))) is None or e in done:
            continue
        same = puts_of(puts, e["kind"], e["serial"], e["path"])
        try:
            if (left := remove(lambda line: phone_state._shell(d, line), e["path"], same)) is not None:
                forget(same)
                done += same
                # not when it still holds the app's file a replace never landed over
                if left and file_sum(lambda line: phone_state._shell(d, line), e["path"]) not in sums(same, app=True):
                    told.append(e)
                LOG.info(f"{e['kind']} phone {e['serial']}: put {e['path']} " + ("left" if left else "cleaned up"))
        except (OSError, config.ConfigError, SystemExit) as err:
            LOG.warning(f"cleaning up {e['path']} on {e['serial']} wasn't recorded: {err}")
    for key, d in ready.items():
        # a folder's path sorts before the paths inside it: reversed, they come first
        if not (dirs := sorted((e for e in puts if e.get("dir") and (e["kind"], e["serial"]) == key),
                               key=lambda e: e["path"], reverse=True)):
            continue
        try:
            gone, kept = _rmdirs(d, dirs)
            forget(gone + kept)
        except (OSError, config.ConfigError, SystemExit) as err:
            LOG.warning(f"cleaning up the folders on {d.serial} wasn't recorded: {err}")
            continue
        for e in kept:  # a folder left because of something told already isn't told again
            if not any((t["kind"], t["serial"]) == key and t["path"].startswith(e["path"] + "/") for t in told):
                told.append(e)
        LOG.info(f"{d.kind} phone {d.serial}: {len(gone)} folders cleaned up, {len(kept)} left")
    return told
