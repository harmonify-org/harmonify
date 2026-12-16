"""The HarmonyOS phone: install, launch, screen, input and log."""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from harmonify.agent import capped
from harmonify.masking import ESCAPES
from harmonify.system import files, watch

from . import build, crashes, gestures, shell_text, starts
from .locks import lock
from .search import _inside
from .settings import APP, BUNDLE, MAILBOX, OUT, RELAY, WORK, hdc_cmd, hm_lock, hm_serial, sh


# the phones this command's own output showed a problem on ("harmonyos", "android"): reported to harmonify once the
# command has released its phone lock (harmonify's wake takes the same lock), by report()
symptoms: set[str] = set()
CONNECTION = re.compile(r"\[Fail\].*(?:not found|connect|offline|unauthori)", re.I)  # hdc's connection words


def hdc(*args: str, timeout: float = 60) -> str:
    r = sh([*hdc_cmd(), "-t", hm_serial(), *args], timeout=timeout)
    if CONNECTION.search(out := r.stdout + r.stderr):
        symptoms.add("harmonyos")
    return out


def report() -> str | None:
    """harmonify's answer after a phone problem this command saw (its device-problem request); None without
    one. Called after every phone lock is released."""
    return _ask("check-devices")[1] if symptoms else None


GONE = ("harmonify isn't running for this migration (the run that started this agent ended); "
        "start the migration again")
SLOW = "no answer from harmonify within 25 minutes; the install may still finish: try hmfy launch, or install again"
SLOW_EMULATOR = "no answer from harmonify within 25 minutes; try the command again"


WRITTEN: list[str] = []  # the paths put() wrote, relative to the work folder (the command log's "files")


def put(path: str, data: bytes) -> str:
    """Writes `data` to the agent's `path` (inside screenshots/, under the work folder) one folder at a time from the
    work folder, never through a link; the path written, as given."""
    p, root = Path(os.path.abspath(path)), OUT
    if not (p == root or root in p.parents) or WORK not in p.parents:
        sys.exit(f"refused: {path} is not inside {root}")
    try:
        fd = files.open_beneath(WORK, p.relative_to(WORK), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644, make=True)
    except OSError as e:
        sys.exit(f"refused: {path} can't be written there ({e.strerror}: a link, or not a folder)")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    WRITTEN.append(p.relative_to(WORK).as_posix())
    return str(p)


def remove(path: str) -> None:
    """Deletes the agent's file `path` under the work folder, never through a link on the way."""
    p = Path(os.path.abspath(path))
    if WORK in p.parents:
        files.unlink_beneath(WORK, p.relative_to(WORK))


def mailbox(message: dict[str, object], timeout: float = 1500) -> dict | None:
    """One request through the run's mailbox (a sandboxed AI tool): written whole under a temp name, renamed
    into requests/, then the reply waited for in replies/ (None: no answer within `timeout`, or the run is gone)."""
    folder, _, token = MAILBOX.rpartition(" ")
    if not folder or not token:
        return None
    name = f"{os.getpid()}-{secrets.token_hex(6)}.json"
    requests, reply = Path(folder) / "requests", Path(folder) / "replies" / name
    with watch.Folder(reply.parent) as replies:  # watched before the request goes in: its reply never comes unseen
        fd, tmp = tempfile.mkstemp(dir=requests, prefix=".")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"token": token, **message}, f)
        os.replace(tmp, requests / name)
        end, denied = time.monotonic() + timeout, None
        while time.monotonic() < end:
            try:
                with open(reply, encoding="utf-8") as f:
                    data = json.loads(f.read(4 << 20))
                return data if isinstance(data, dict) else None
            except FileNotFoundError:
                replies.wait(min(0.1, max(end - time.monotonic(), 0)))  # 0.1 s: only when no change comes
            except PermissionError:  # Windows: a reply just renamed into place can't be opened for a moment
                denied = denied or time.monotonic() + files.BUSY_GRACE
                if time.monotonic() >= denied:  # not a moment: refused for good
                    return None
                time.sleep(0.01)
            except (OSError, ValueError):
                return None
    return None


def _ask(request: str, **args: object) -> tuple[bool, str]:
    """One request to the harmonify run that started this agent (it signs and installs, starts and stops the Android
    emulator and types the test account; the tool holds no keys and never sees the account)."""
    if MAILBOX:
        reply = mailbox({"request": request, **args})
        if reply is None:
            return False, SLOW if request in ("install", "fresh", "as-update") else GONE
        return reply.get("ok") is True, str(reply.get("text", ""))
    port, _, token = RELAY.partition(" ")
    if not port.isdigit() or not token:
        return False, GONE
    try:
        # above a slow normal case (600 s lock wait + signing + install); longer gets its own message
        with socket.create_connection(("127.0.0.1", int(port)), timeout=1500) as s:
            s.sendall((json.dumps({"token": token, "request": request, **args}) + "\n").encode())
            with s.makefile("rb") as f:
                line = f.readline(1 << 20)
    except TimeoutError:
        return False, SLOW if request in ("install", "fresh", "as-update") else SLOW_EMULATOR
    except (OSError, OverflowError):
        return False, GONE
    try:
        reply = json.loads(line)
    except ValueError:  # closed without a reply (b"")
        return False, GONE
    if not isinstance(reply, dict) or not isinstance(reply.get("text"), str):
        return False, GONE
    return reply.get("ok") is True, reply["text"]


def _bundle() -> str:
    if not BUNDLE:
        sys.exit("this hmfy wasn't started by a harmonify run (no bundle name)")
    return BUNDLE


def _install(request: str) -> None:
    """harmonify signs and installs (it takes the phone lock itself); then the app is launched."""
    if not list(APP.glob("entry/build/**/outputs/**/*-unsigned.hap")):
        sys.exit("no unsigned .hap: run hmfy build first")
    built = build.built_hash()  # refused unless the last build passed on this very code; harmonify records it
    ok, text = _ask(request, built=built)
    if not ok:
        print("INSTALL FAILED\n" + text)
        sys.exit(1)
    try:
        started = launch(quiet=True)
    except SystemExit as e:  # the phone lock's BUSY (or no bundle name)
        started = str(e.code)
    if "successfully" not in started:
        print(f"INSTALLED, but the launch failed: {started}")
        sys.exit(1)
    print("INSTALLED and launched" + (f"\n{text}" if text else ""))  # a fresh start that kept the data says so


def install(a: list[str]) -> None:
    """`--as-update`: harmonify installs this build with a lower version first and starts it once, then installs the
    build over it."""
    if a not in ([], ["--as-update"]):
        sys.exit("usage: hmfy install [--as-update]")
    _install("as-update" if a else "install")


def fresh() -> None:
    """harmonify uninstalls (only an app it installed itself), then installs."""
    _bundle()
    _install("fresh")


ACCOUNT_USAGE = "usage: hmfy type-account user|password X Y [N]"


def type_account(phone: str, a: list[str]) -> None:
    """harmonify types a test account (it takes the phone lock itself); `a`: the field, then X Y on HarmonyOS, then
    which account (N, from 1; account 1 without it)."""
    usage = ACCOUNT_USAGE if phone == "harmonyos" else "usage: hmfy src-type-account user|password [N]"
    xy_n = 2 if phone == "harmonyos" else 0
    if not a or a[0] not in ("user", "password") or len(a) not in (1 + xy_n, 2 + xy_n):
        sys.exit(usage)
    nums = list(map(int, _ints(a[1:])))
    xy = dict(zip(("x", "y"), nums[:xy_n]))
    if any(v < 0 for v in xy.values()):
        sys.exit("coordinates must not be negative")
    n = {"n": nums[xy_n]} if len(nums) > xy_n else {}
    if n and n["n"] < 1:
        sys.exit("the account number starts at 1")
    ok, text = _ask("type-account", phone=phone, field=a[0], **xy, **n)
    print(text)
    if not ok:
        sys.exit(1)


def launch(quiet: bool = False) -> str:
    bundle = _bundle()
    with lock(hm_lock(), "launch"):
        hdc("shell", "aa", "force-stop", bundle)
        hdc("shell", "hilog", "-r")
        started = hdc("shell", "aa", "start", "-a", "EntryAbility", "-b", bundle).strip()
        if not quiet:
            print(started)
        time.sleep(2)
    return started


def stop_app() -> None:
    bundle = _bundle()
    with lock(hm_lock(), "stop-app"):
        print(out := hdc("shell", "aa", "force-stop", bundle).strip())
    if "successfully" not in out:
        sys.exit(1)


def start(a: list[str]) -> None:
    """This app started with the options (EntryAbility unless --ability), or brought back without a restart."""
    line = starts.harmonyos_line(starts.parse(a, "harmonyos"), _bundle())
    with lock(hm_lock(), "start"):
        print(out := hdc("shell", line).strip())
        time.sleep(2)
    if "successfully" not in out:
        sys.exit(1)


NO_APP = "Error Code:10103101"  # aa start: no app matches an implicit start


def front_bundle() -> str:
    """The bundle of the mission in the foreground (`aa dump -l`), "" when unknown. As devices.account's
    front_app_harmonyos, which hmfy doesn't import: it would load the secret store into the AI's tool."""
    bundle = ""
    for line in hdc("shell", "aa dump -l").splitlines():
        if m := re.search(r"bundle name \[([\w.]+)\]", line):
            bundle = m[1]
        elif "#FOREGROUND" in line and bundle:
            return bundle
    return ""


def open_uri(a: list[str]) -> None:
    """A link opened the way the system does: the phone picks the app that handles it (or asks which). aa's own
    result line decides (hdc exits 0 either way); then it says when another app than this run's is in front."""
    line = starts.open_uri_line(starts.parse_uri(a, "harmonyos"), "harmonyos")
    with lock(hm_lock(), "open-uri"):
        print(out := hdc("shell", line).strip())
        time.sleep(2)
        ok = "start ability successfully." in (l.strip() for l in out.splitlines())
        front = front_bundle() if ok and BUNDLE else ""
    if ok:
        if front and front != BUNDLE:
            print(f"{front} is in front, not this app ({BUNDLE}); it may be a dialog or a choose-an-app list: look at "
                  "the screen")
        return
    if NO_APP in out:  # the system then shows "No app available to open" over the screen
        print("no app on the phone opens this link; close the phone's \"no app available\" dialog with hmfy back")
    sys.exit(1)


def installed_bundles(dump: str, text: str) -> list[str]:
    """Bundle names from `bm dump -a` (an `ID: 100:` line, then one tab-indented name each), those containing `text`."""
    return sorted(n for n in (l.strip() for l in dump.splitlines()[1:]) if n and text.lower() in n.lower())


def main_ability(dump: str) -> tuple[str, str] | None:
    """(module, ability) to start from `bm dump -n` output: the entry module's main ability, by its real name
    (some apps list it short, `MainAbility`, while the ability is `com.huawei.hmos.photos.MainAbility`)."""
    try:
        info, _ = json.JSONDecoder().raw_decode(dump, dump.index("{"))
        mods = [m for m in info.get("hapModuleInfos", []) if m.get("moduleName") == info.get("mainEntry")]
        for m in mods or info.get("hapModuleInfos", []):
            main = m.get("mainElementName") or ""
            for a in m.get("abilityInfos", []):
                name = str(a.get("name", ""))
                if main and a.get("visible") and (name == main or name.endswith("." + main)):
                    return m.get("moduleName", ""), name
    except (ValueError, AttributeError, TypeError):
        pass
    return None


def list_apps(text: str = "") -> None:
    with lock(hm_lock(), "list-apps"):
        out = hdc("shell", "bm", "dump", "-a")
    names = installed_bundles(out, text) if out.startswith("ID: ") else []
    print("\n".join(names) or ("no installed app matches " + repr(text) if out.startswith("ID: ") else out.strip()))


def open_app(bundle: str) -> None:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]*", bundle):
        sys.exit(f"not a bundle name: {bundle!r} (see hmfy list-apps)")
    with lock(hm_lock(), "open-app"):
        found = main_ability(hdc("shell", "bm", "dump", "-n", bundle))
        if not found:
            sys.exit(f"{bundle}: not installed, or it has no app screen to open (see hmfy list-apps)")
        module, ability = found
        started = hdc("shell", "aa", "start", "-b", bundle, "-a", ability, "-m", module).strip()
        print(started)
        time.sleep(2)
    if "successfully" not in started:
        sys.exit(1)


def _node_bits(a: dict) -> list[str]:
    """A node's line without its indent and bounds: its type, then what it shows."""
    bits = [a.get("type", "")]
    for k in ("text", "id", "key", "description", "accessibilityText", "hint"):
        v = a.get(k)
        if v:
            bits.append(f'{k}="{v[:80]}"')
    if a.get("originalText") and a["originalText"] != a.get("text"):  # shown, but not the text a screen reader gets
        bits.append(f'originalText="{a["originalText"][:80]}"')
    if a.get("accessibilityLevel"):
        bits.append(f"accessibilityLevel={a['accessibilityLevel']}")
    # not `focused`: every ancestor of the focused node reports it, and Android's src-ui never prints it
    for k in ("clickable", "checked", "selected", "scrollable", "accessibilityGroup"):
        if a.get(k) == "true":
            bits.append(k)
    return bits


def tree_lines[T](root: T, parts: Callable[[T], tuple[list[str], str, list[T]]]) -> list[str]:
    """A layout as indented lines, for `hmfy ui` and `hmfy src-ui` alike. `parts` gives a node's type and what it
    shows, its bounds and its children. A lone child's parent folds away when its line shows nothing but its type,
    so both trees fold the same wrappers. Every node stays on one line (ESCAPES)."""
    lines: list[str] = []

    def walk(n: T, depth: int) -> None:
        bits, bounds, kids = parts(n)
        if len(kids) != 1 or bits[1:]:
            lines.append("  " * depth + " ".join([*bits, bounds]).translate(ESCAPES))
            depth += 1
        for c in kids:
            walk(c, depth)

    walk(root, 0)
    return lines


# a line of ArkUI's `-accessibility` window dump; each node's `ID:` (its accessibilityId in uitest's dump) comes first
A11Y = re.compile(r"^[\s|]*(ID|accessibilityText|accessibilityLevel|accessibilityGroup): ?(.*?)[ \t\r]*$", re.M)


def a11y_settings(dump: str) -> dict[str, dict[str, str]]:
    """Per accessibilityId, the screen reader settings uitest's dump leaves out, those not at their default. uitest's
    `text` stays the shown text where accessibilityText replaces it for the screen reader."""
    found: dict[str, dict[str, str]] = {}
    node: dict[str, str] = {}
    for k, v in A11Y.findall(dump):
        if k == "ID":
            node = found.setdefault(v, {})
        elif k == "accessibilityGroup":
            if v == "1":
                node[k] = "true"
        elif v and v != "auto":
            node[k] = v
    return found


def app_windows(tree: dict) -> list[str]:
    """The window ids whose root node names this run's app."""
    out, todo = set(), [tree]
    while todo:
        n = todo.pop()
        a = n.get("attributes") or {}
        if BUNDLE and a.get("bundleName") == BUNDLE and str(a.get("hostWindowId", "")).isdigit():
            out.add(a["hostWindowId"])
        todo += n.get("children", [])
    return sorted(out)


def _labels(window: str) -> dict[str, dict[str, str]]:
    """The screen reader settings of one app window, from ArkUI's dump (uitest has no accessibilityText); none when
    hidumper doesn't answer in time."""
    try:
        return a11y_settings(hdc("shell", f"hidumper -s WindowManagerService -a '-w {window} -accessibility'"))
    except subprocess.TimeoutExpired:
        return {}


def ui(labels: bool = False) -> None:
    with tempfile.TemporaryDirectory(prefix="hmfy-ui-") as d:  # private: hdc never writes into the work folder
        host = Path(d) / "hm_ui.json"
        with lock(hm_lock(), "ui"):
            hdc("shell", "rm -f /data/local/tmp/hm_ui.json; uitest dumpLayout -p /data/local/tmp/hm_ui.json")
            hdc("file", "recv", "/data/local/tmp/hm_ui.json", str(host))
            tree = json.loads(host.read_text(encoding="utf-8", errors="replace")) if host.exists() else None
            # on request only: one more call per app window, about 0.8 s each
            settings = {w: _labels(w) for w in app_windows(tree or {})} if labels else None
        if tree is None:
            symptoms.add("harmonyos")
            sys.exit("layout dump failed")
    print(layout_text(tree, settings))


def layout_text(tree: dict, settings: dict[str, dict[str, dict[str, str]]] | None) -> str:
    """The layout as an indented tree; with `settings` (hmfy ui --labels), each node of an app window with its screen
    reader settings and its shown text where the screen reader gets another."""
    def parts(n: dict) -> tuple[list[str], str, list[dict]]:
        a = n.get("attributes", {})
        if settings is None:  # the plain tree shows no originalText
            a = {k: v for k, v in a.items() if k != "originalText"}
        else:
            a = a | settings.get(a.get("hostWindowId", ""), {}).get(a.get("accessibilityId", ""), {})
        return _node_bits(a), a.get("bounds", ""), n.get("children", [])

    # uitest lists the app's window before the status bar's: the app's goes last, so a cut keeps its last rows (its
    # tab bar, a floating button) and the other windows stay whole
    app = set(app_windows(tree))
    kids = sorted(tree.get("children", []), key=lambda c: c.get("attributes", {}).get("hostWindowId") in app)
    text = capped(tree_lines(tree | {"children": kids}, parts))
    if settings and any(not s for s in settings.values()):  # never a silent "no labels set"
        text += ("\n(the app's screen reader settings couldn't be read: accessibilityText, accessibilityLevel and "
                 "accessibilityGroup are missing above)")
    return text


def _is_jpeg(p: Path) -> bool:
    """A real picture, whatever the tool printed: the file exists and starts with the JPEG marker FF D8."""
    try:
        with open(p, "rb") as f:
            return f.read(2) == b"\xff\xd8"
    except OSError:
        return False


def screenshot(path: str) -> None:
    _inside(path, OUT)
    shot = "/data/local/tmp/hm_shot.jpeg"
    with tempfile.TemporaryDirectory(prefix="hmfy-shot-") as d:  # private: hdc never writes into the work folder
        got = Path(d) / "shot.jpeg"
        with lock(hm_lock(), "screenshot"):
            # one call (each costs a phone round trip): a failed snapshot must not leave the previous picture behind
            hdc("shell", f"rm -f {shot}; snapshot_display -f {shot}")
            hdc("file", "recv", shot, str(got))
        if not _is_jpeg(got):
            remove(path)  # no earlier picture stays under this name
            symptoms.add("harmonyos")
            sys.exit("screenshot failed: the phone returned no picture (is the screen on?)")
        print(put(path, got.read_bytes()))


BURST_USAGE = ("usage: hmfy screenshot --burst <prefix> [launch | tap X Y | longtap X Y | swipe X1 Y1 X2 Y2 [SPEED]"
               " | drag X1 Y1 X2 Y2 [SPEED] | back]")


def save_frames(pulled: str, prefix: str, ext: str, valid: Callable[[Path], bool]) -> dict[int, str]:
    """The burst's frames from the folder they were fetched into, written as `<prefix>-<i>.<ext>`; a missing or
    invalid frame removes that path (no earlier picture stays under its name)."""
    got = Path(pulled) / "hmfy_burst" if (Path(pulled) / "hmfy_burst").is_dir() else Path(pulled)  # tool versions
    frames: dict[int, str] = {}
    for i in range(1, gestures.MAX_FRAMES + 1):
        if valid(f := got / f"{i}.{ext}"):
            frames[i] = put(f"{prefix}-{i}.{ext}", f.read_bytes())
        else:
            remove(f"{prefix}-{i}.{ext}")
    return frames


def run_gestures(prefix: str | None, steps: list[gestures.Step], label: str = "gestures") -> None:
    """The steps in one phone shell line under the phone lock, then the burst's frames fetched in one call (each
    hdc call costs ~1.3 s); prints each step's and frame's time after the first step."""
    for i in range(1, gestures.MAX_FRAMES + 1) if prefix else ():
        _inside(f"{prefix}-{i}.jpeg", OUT)
    line = gestures.harmonyos_line(steps, _bundle() if steps[0][0] == "launch" else "")
    with tempfile.TemporaryDirectory(prefix="hmfy-burst-") as pulled:  # private: hdc never writes into work/
        with lock(hm_lock(), label):
            out = hdc("shell", line, timeout=120 + 16 * len(steps))  # a wait is up to 10 s, a swipe 15 s
            if prefix:
                hdc("file", "recv", gestures.BURST_DIR, pulled)
        frames = save_frames(pulled, prefix, "jpeg", _is_jpeg) if prefix else {}
    gestures.show(out, steps, frames)
    if prefix and not frames:
        symptoms.add("harmonyos")
        sys.exit("no screenshots taken")


def screenshot_burst(prefix: str, action: list[str]) -> None:
    """Quick screenshots right after a launch or one gesture (a single command is too slow to catch a splash screen
    or an animation)."""
    run_gestures(prefix, gestures.one_gesture(action, BURST_USAGE), "screenshot")


def _ints(args: list[str] | tuple[str, ...]) -> list[str]:
    try:
        return [str(int(a)) for a in args]
    except ValueError:
        sys.exit("coordinates, speeds and durations must be whole numbers")


def ui_input(*args: str) -> None:
    with lock(hm_lock(), "input"):
        print(hdc("shell", "uitest", "uiInput", *args).strip())
        time.sleep(1)


def type_lines(x: str, y: str, text: str) -> list[str]:
    """One phone line per chunk: the first types into the field at X Y (at its cursor), the rest into the focused
    field. The text is only octal escapes on the line."""
    return [f"{shell_text.text_var('t', piece)}; uitest uiInput "
            + (f'inputText {x} {y} "$t"' if i == 0 else 'text "$t"')
            for i, piece in enumerate(shell_text.chunks(text))]


def type_text(x: str, y: str, text: str) -> None:
    lines = type_lines(x, y, text)
    with lock(hm_lock(), "input"):
        for line in lines:
            print(hdc("shell", line).strip())
        time.sleep(1)


def log() -> None:
    """The warning/error/fatal lines of the app's processes since launch (`hmfy launch` clears hilog), a dead one's
    too; after a process died or froze, the fault log of each crash or freeze since then."""
    bundle = _bundle()
    with lock(hm_lock(), "log"):
        live, _, phone = hdc("shell", f"pidof {bundle}; echo @; date +%Y%m%d%H%M%S").partition("@")
        now = crashes.now(phone.strip())
        out = hdc("shell", "hilog", "-x", timeout=60)
        lines = out.splitlines()
        lines = lines[crashes.start(lines, bundle):]
        pids, live = crashes.app_pids(lines, bundle), live.split()
        dead = [p for p in pids if p not in live]
        found: list[crashes.Fault] = []
        fetch = ""  # why the fault logs couldn't be read; "" when they were (or weren't needed)
        froze = crashes.froze(lines, bundle)
        if pids and (dead or froze):  # no app line: no start time to read the fault logs from
            with tempfile.TemporaryDirectory(prefix="hmfy-faultlog-") as pulled:  # private: never into work/
                try:
                    got = hdc("file", "recv", crashes.FAULT_DIR, pulled, timeout=120)
                except subprocess.TimeoutExpired:  # what it copied so far is still read below
                    fetch = "no answer from hdc within 120 s"
                else:  # the folder holds every app's fault logs: none at all means none came over
                    if "[Fail]" in got or not any(Path(pulled).rglob("*.log")):
                        fetch = (got.strip().splitlines() or ["nothing copied"])[-1][:200]
                found = crashes.faults(Path(pulled), bundle, pids, crashes.since(
                    crashes.first_time(lines, pids), now), now)
    mine = set(pids) | set(live)
    keep = [
        l for l in lines
        if (m := crashes.LINE.match(l)) and m[2] in mine and m[4] in "EWF"
        or bundle in l and re.search(r"JSCrash|jscrash|crash|appfreeze|FATAL", l)
    ]
    # the spawn's own noise, and a JS crash's native frames (its fault log has them; its JS frames stay)
    keep = [l for l in keep if not re.search(r"/APPSPAWN:|/CODE_SIGN:|/AppKit: #\d+ pc ", l)]
    if live:
        print(f"app pid: {' '.join(live)}")
    else:
        print("app pid: not running" + (f" (last pid {dead[-1]}, its last line at "
                                        f"{crashes.last_time(lines, dead[-1])})" if dead else ""))
    print("\n".join(keep[-80:]) or "no warnings or errors")
    for fault in found[-3:]:
        print("\n".join(crashes.show(fault)))
    if fetch:
        print(f"the phone's fault logs couldn't be read ({fetch}): a crash's stack may be missing")
    # a fresh phone's empty fault log folder reads as a failed fetch, yet a new freeze's log may still come
    if froze and pids and not any(f.kind == "appfreeze" for f in found):
        if crashes.age(now, crashes.since(froze, now)) < crashes.FREEZE_LOG:
            print(f"app froze at {froze[6:]}: its fault log is written some 30 s later; run hmfy log again for its "
                  "stack")
        elif not fetch:
            print(f"app froze at {froze[6:]}: the system wrote no fault log for it")
    elif dead and not live and not fetch and not any(f.pid in (dead[-1], "") for f in found):
        print(f"no fault log for pid {dead[-1]}: it was stopped, or ended without a crash report")


WORK_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,126}")  # an ability's name: it goes into a phone shell command
WORK_START = 20  # s: the work's process shows up within this (2-5 s measured)
WORK_CALM = 10  # s a live work process was silent before a start in it counts
WORK_QUIET = 6  # s without a new line from it: what it logged so far is printed
WORK_RUN = 60  # s after its start, at most, before that
WORK_USAGE = "usage: hmfy trigger-work [NAME]   (no NAME: the app's scheduled work)"


def scheduled_work(app: Path | None = None) -> list[str]:
    """The app's (APP's, or `app`'s) `workScheduler` extensions, from each module's module.json5 (the agent's files:
    read as data, their names checked before one reaches a shell)."""
    from harmonify.toolchain import json5

    app, names = app or APP, []
    for module in json5.module_folders((files.read_beneath(app, "build-profile.json5", 1 << 20) or b"")
                                       .decode("utf-8", "replace"))[0]:
        data = files.read_beneath(app, f"{module}/src/main/module.json5", 1 << 20)
        for name in json5.extension_names((data or b"").decode("utf-8", "replace"), "workScheduler"):
            if WORK_NAME.fullmatch(name) and name not in names:
                names.append(name)
    return names


def work_lines(lines: list[str], bundle: str, since: str) -> tuple[str, list[str], bool]:
    """From `hilog -x` lines: (the PID of the work process that started the work at `since` or later, its lines from
    then, whether the system said it has no such work scheduled). The process is `<bundle>:workScheduler`, its tag's
    name cut at the front (`A00000/ple.harmonify.p2:workScheduler/App`). The system starts the work in a new process,
    or again in its last one while that lives (some 2 minutes after a work; measured on a Mate 90): that one counts
    only if it was silent for WORK_CALM s before, else its lines may be the earlier start's."""
    from datetime import datetime, timedelta

    # shortcut: hilog's times carry no year (a leap one here, for 02-29); a start over New Year's midnight is misread
    calm = (datetime.strptime(f"2000-{since}", "%Y-%m-%d %H:%M:%S")
            - timedelta(seconds=WORK_CALM)).strftime("%m-%d %H:%M:%S")
    process, busy, pid, mine, unscheduled = f"{bundle}:workScheduler", set(), "", [], False
    for line in lines:
        if not (m := crashes.LINE.match(line)):
            continue
        name = m[5].split("/")[1] if m[5].count("/") >= 2 else ""
        if ":" in name and process.endswith(name):
            if calm <= m[1] < since:
                busy.add(m[2])
            elif m[1] >= since and m[2] not in busy and (not pid or m[2] == pid):
                pid = m[2]
                mine.append(line)
        elif m[1] >= since and "DumpCheckIdeWorkToRun" in line and "ideDebugList is empty" in line:
            unscheduled = True
    return pid, mine, unscheduled


def trigger_work(a: list[str]) -> None:
    """Starts one of the app's scheduled works now, through the WorkScheduler service's own debug trigger (what
    DevEco Studio uses; it takes a debug build's work once the app has scheduled it), and checks that its process
    started. `hmfy log` doesn't show that process, so its warnings and errors are printed here."""
    names = scheduled_work()
    if not a:
        print(f"scheduled work: {', '.join(names)}\nstart one now: hmfy trigger-work NAME" if names
              else "no scheduled work: no module.json5 has a workScheduler extension")
        return
    if len(a) != 1 or a[0] not in names:
        sys.exit(f"{WORK_USAGE}\n" + (f"this app's: {', '.join(names)}" if names
                                      else "no module.json5 has a workScheduler extension"))
    bundle, name = _bundle(), a[0]
    with lock(hm_lock(), "trigger-work"):
        since = hdc("shell", "date '+%m-%d %H:%M:%S'").strip()
        if not re.fullmatch(r"\d\d-\d\d \d\d:\d\d:\d\d", since):
            sys.exit(f"didn't start: the phone didn't answer: {since[-300:]}")
        hdc("shell", f"hidumper -s 1904 -a '-t {bundle} {name}'")
        pid, mine, unscheduled, seen = "", [], False, 0
        end = quiet = time.monotonic() + WORK_START
        while time.monotonic() < min(end, quiet) and not (unscheduled and not pid):
            time.sleep(2)
            was = pid
            pid, mine, unscheduled = work_lines(hdc("shell", "hilog", "-x", timeout=60).splitlines(), bundle, since)
            if pid and not was:
                end = time.monotonic() + WORK_RUN
            if pid and len(mine) != seen:
                seen, quiet = len(mine), time.monotonic() + WORK_QUIET
    if not pid:
        sys.exit(f"didn't start: the system has no scheduled work for {name}. The app must ask for it first "
                 "(workScheduler.startWork): use the app until it does, then run this again" if unscheduled
                 else f"didn't start: no sign of {name} within {WORK_START} s. The system ignores a start for 2 minutes "
                 "after the last one: try again then")
    shown = [l for l in mine if (m := crashes.LINE.match(l)) and m[4] in "EWF"]
    print(f"started {name} (pid {pid}); its warnings and errors"
          + (f", still logging after {WORK_RUN} s" if time.monotonic() >= end else "") + ":")
    print("\n".join(shown[-40:]) or "none")
    print("check what it did in the app (its data, the badge, the widget), then give its row its verdict next, alone")


def rotate(a: list[str]) -> None:
    """The HarmonyOS screen turned like the phone; harmonify sets it upright and locked when the run ends."""
    from harmonify.devices import phone_state
    from harmonify.devices.matching import Device

    if a not in (["1"], ["3"], ["0"]):
        sys.exit("usage: hmfy rotate 1|3|0   (1 sideways, 3 the other way, 0 upright)")
    device = Device("harmonyos", hm_serial(), "Connected")
    with lock(hm_lock(), "rotate"):
        ok, text = phone_state.rotate(device, int(a[0]))
    print(text) if ok else sys.exit(text)
