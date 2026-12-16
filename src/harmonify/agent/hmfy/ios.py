"""The original iOS app in the run's iOS Simulator or on the customer's iPhone: hmfy's src-* commands
for an iOS migration, put over the Android ones in `main`. App control and screenshots through `xcrun simctl` (on the
iPhone: devicectl and WebDriverAgent, run outside the sandbox as every device command), the screen tree and touches
through WebDriverAgent. The AI works in screenshot pixels on both phones; WebDriverAgent works in points, so the
tree's bounds are multiplied by the screen's scale and touches divided by it. Settings changed in
the Simulator are never set back: it is deleted at the run's end."""

from __future__ import annotations

import functools
import json
import os
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from xml.parsers.expat import ExpatError

from harmonify import config
from harmonify.devices import simulator, wda
from harmonify.system import files
from harmonify.toolchain import xcode

from . import gestures
from .harmonyos import _ask, _ints, capped, put, remove, tree_lines, type_account
from .locks import lock
from .search import _inside
from .settings import CHECK_SOURCE, DATA, IPHONE, OUT, SIMULATOR_DISPLAY, SOURCE_PACKAGE, SRC_DEVICE, WDA_PORT, WORK
from .verdicts import LOST

BACK = ("refused: iOS has no back key: tap the app's back button, or swipe right from the screen's left edge "
        "(hmfy src-swipe 5 1200 600 1200)")
SETTING = ("refused: on iOS, src-setting changes only night, locale, location and app permissions (hmfy src-setting "
           "night on|off, src-setting locale <tag>, src-setting location <lat>,<lon> | route <lat>,<lon> <lat>,<lon>... "
           "[--speed M] | off, src-setting permission <name> grant|revoke)")
LOCATION = ("usage: hmfy src-setting location <lat>,<lon> | src-setting location route <lat>,<lon> <lat>,<lon>... "
            "[--speed M] (metres a second, default 1.4) | src-setting location off")
WALK = "1.4"  # m/s: a route's default speed, a person walking
POINT = re.compile(r"(-?\d{1,2}(?:\.\d+)?),(-?\d{1,3}(?:\.\d+)?)")
PUSH = 'usage: hmfy src-push <file.json> (in screenshots/: {"aps": {"alert": {"title": "...", "body": "..."}}})'
PUSH_SECONDS = 30  # simctl push waits for the app's notification centre; one that never answers is refused
PUSH_MAX = 1 << 16  # APNs takes 4 KB; more is a wrong file, not a push
REPORTS = Path.home() / "Library/Logs/DiagnosticReports"  # where macOS writes a Simulator app's crash report
CRASHES, FRAMES, REPORT_MAX = 3, 6, 8 << 20  # crash reports shown, own frames each, bytes read of one
START = "refused: iOS apps have no activities or intent actions: open a link with src-start --uri <link>"
LATER = "refused: hmfy {} doesn't work for iOS apps yet"  # a src-* command still to come to iOS
KEYS = {"home": None, "enter": "\n", "tab": "\t", "backspace": "\b"}  # src-key's on iOS: WDA's home, else typed
KEY = "refused: on iOS, src-key takes home, enter, tab and backspace"
BURST_USAGE = ("usage: hmfy src-screenshot --burst <prefix> [launch <bundle ID> | tap X Y | longtap X Y | swipe ... | "
               "drag ...]")
BURST_GAP = 0.15  # s between the starts of a burst's screenshots, as Android's
TIMEOUT_ACT = 120  # s a gesture beside a burst may take
BUNDLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
UDID = re.compile(r"[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{16}|[0-9A-Fa-f]{4}(?:-[0-9A-Fa-f]{4}){2}-[0-9A-Fa-f]{12})")  # an iPhone's: 8-16
LOCALE = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*")
NIGHT = {"on": "dark", "yes": "dark", "off": "light", "no": "light"}  # Android's words too
# simctl privacy's services (camera has none)
SERVICES = ("calendar", "contacts-limited", "contacts", "location", "location-always", "photos-add", "photos",
            "media-library", "microphone", "motion", "reminders", "siri")
# on an iPhone: WDA's resetAppAuth's resource numbers (XCTest's XCUIProtectedResource); the Simulator's names and camera
RESOURCES = {"contacts": 1, "contacts-limited": 1, "calendar": 2, "reminders": 3, "photos": 4, "photos-add": 4,
             "microphone": 5, "camera": 6, "media-library": 7, "location": -0x40000002, "location-always": -0x40000002}
PREFS = "Library/Preferences/{}.plist"  # the app's own preferences on the iPhone: its language goes in
SWIPE_MS, LONG_MS, DRAG_MS = 300, 800, 1500  # Android's src-swipe, src-longtap and src-drag defaults
SETTLE = 1  # s after a touch, as on Android: the screen has moved before the next look
CLICKABLE = {"Button", "Cell", "Link", "Switch", "Toggle", "Tab", "TextField", "SecureTextField", "SearchField",
             "TextView", "MenuItem"}
SCROLLABLE = {"ScrollView", "Table", "CollectionView"}
PNG = b"\x89PNG\r\n\x1a\n"
STORAGE = "File Provider Storage"  # in Files' LocalStorage group: On My iPhone, as the apps' file pickers show it
FILES_APP, LOCAL_STORAGE = "com.apple.DocumentsApp", "group.com.apple.FileProvider.LocalStorage"
STOP = "refused: harmonify stops and deletes the iOS Simulator when the run ends; nothing else stops it"
IPHONE_STOP = "refused: the iPhone is yours: harmonify never stops it"
IPHONE_ONLY_SIMULATOR = "refused: on the iPhone harmonify has no {what}: only the iOS Simulator takes it"
LOCK = "ios-simulator-harmonify.lock"  # one name: a new Simulator each run would leave a lock file each run


@functools.cache  # shortcut: `xcodebuild -version` once per command (~0.3 s); a round value if that shows
def _xcode() -> xcode.Xcode:
    if (x := xcode.installed()) is None:
        sys.exit("Xcode isn't installed or doesn't start")
    return x


def _client() -> wda.Client:
    """The run's WebDriverAgent, on the port the round names (never a guess: the user's own Appium may listen on
    WDA's default); one that is lost is started again by harmonify, once per command (_restart)."""
    if not WDA_PORT.isdigit():
        sys.exit("WebDriverAgent isn't running for this run (the round names no port for it)")
    return wda.Client(int(WDA_PORT), recover=_restart)


def _restart() -> None:
    """WebDriverAgent started again on the round's port by harmonify (the `wda-restart` request): one running
    for hours runs out of file descriptors and resets every connection. OSError with harmonify's answer when it
    couldn't."""
    ok, text = _ask("wda-restart")
    if not ok:
        raise OSError(f"harmonify couldn't start it again: {text}")
    print(f"harmonify: {text}", file=sys.stderr)


def _udid() -> str:
    if not UDID.fullmatch(SRC_DEVICE):
        sys.exit(f"this run has no {'iPhone' if IPHONE else 'iOS Simulator'}: {CHECK_SOURCE}")
    return SRC_DEVICE


def _bundle() -> str:
    """The original app's bundle ID the round names (harmonify installed it this run)."""
    if not BUNDLE_ID.fullmatch(SOURCE_PACKAGE):
        sys.exit("refused: this migration's original app isn't installed in the iOS Simulator this run: "
                 + CHECK_SOURCE)
    return SOURCE_PACKAGE


def _locked(label: str):
    return lock(config.lock_file(LOCK), label)


def _run(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[bytes]:
    """`xcrun simctl ARGS`; one that hangs or won't start exits with one line (main logs it), never a traceback."""
    return _answered(args[0], timeout, lambda: simulator.simctl(_xcode(), *args, timeout=timeout))


def _answered(name: str, timeout: float, call: Callable[[], subprocess.CompletedProcess[bytes]]
              ) -> subprocess.CompletedProcess[bytes]:
    try:
        return call()
    except subprocess.TimeoutExpired:
        sys.exit(f"xcrun simctl {name} didn't answer within {timeout:g} s: the iOS Simulator may be stuck; "
                 "try again")
    except OSError as e:
        sys.exit(f"xcrun simctl {name} didn't start: {e}")


def _simctl(*args: str, timeout: float = 60, ok: tuple[int, ...] = (0,)) -> str:
    """simctl's stdout (its stderr may hold warnings, never a value); exits with its error (an exit code not in `ok`)."""
    r = _run(*args, timeout=timeout)
    if r.returncode not in ok:
        why = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
        sys.exit(why[-500:] or f"xcrun simctl {args[0]} failed")
    return r.stdout.decode("utf-8", "replace").strip()


def _shot(udid: str, timeout: float = 60) -> tuple[bytes, str]:
    """One screenshot's PNG bytes and "", or b"" and the reason; on the iPhone WebDriverAgent's (simctl doesn't know
    it). In the Simulator: one simctl screenshot. Saved to a file and read back, never
    asked for on stdout: Xcode 26.6's simctl saves a picture asked for as "-" (stdout, its help says) in a file
    named "-". Of the main screen, with the round's display argument (asked once per run), else as the device takes
    it (simulator.shoot, outside a round)."""
    if IPHONE:
        try:
            return _client().screenshot(), ""
        except (OSError, ValueError) as e:
            if isinstance(e, OSError) and (wda.lost(e) or isinstance(e, TimeoutError)):
                LOST.append("WebDriverAgent")  # as _wda_failed: a row it blocks waits
            return b"", f"WebDriverAgent on the iPhone gave no picture: {e}"
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "screenshot.png"
        if SIMULATOR_DISPLAY is not None:
            r = _run("io", udid, "screenshot", *SIMULATOR_DISPLAY.split(), str(file), timeout=timeout)
        else:
            r = _answered("io", timeout, lambda: simulator.shoot(_xcode(), udid, file, timeout))
        if r.returncode == 0 and file.is_file():
            return file.read_bytes(), ""
        return b"", simulator.why(r) if r.returncode != 0 else "the iOS Simulator saved no picture"


def _launch(bundle: str, terminate: bool = False) -> str:
    """`bundle` started (`terminate`: a running one stopped first); what the device said."""
    if not IPHONE:
        return _simctl("launch", *(["--terminate-running-process"] if terminate else []), _udid(), bundle)
    from harmonify.devices import iphone

    code, out = iphone.devicectl(_udid(), "process", "launch", *(["--terminate-existing"] if terminate else []), bundle)
    if code != 0:
        sys.exit(out.strip()[-500:] or f"the iPhone didn't start {bundle}")
    return out.strip()


def _terminate(bundle: str) -> None:
    """`bundle` stopped; one not running is stopped all the same, as Android's force-stop."""
    if not IPHONE:
        _simctl("terminate", _udid(), bundle, ok=(0, 3))  # 3: it wasn't running (ESRCH)
        return
    try:
        _client().terminate(bundle)
    except OSError as e:
        raise _wda_failed(e) from None


def _png() -> bytes:
    png, why = _shot(_udid())
    if not png.startswith(PNG) or len(png) < 24:  # 24: through IHDR's size
        sys.exit(f"screenshot of the original app failed: {why or 'the iOS Simulator returned no picture'}")
    return png


def _scale(c: wda.Client) -> tuple[float, tuple[float, float]]:
    """Screenshot pixels per WebDriverAgent point, and the window's size in those pixels. A screenshot and a window
    turned differently (the app turning between the two reads) give no scale.
    shortcut: one screenshot per command for it; keep it per Simulator if that shows."""
    w, h = struct.unpack(">II", _png()[16:24])
    ww, wh = c.window_size()
    if (w > h) != (ww > wh):
        sys.exit(f"the screenshot and the screen tree disagree on rotation (screenshot {w}x{h}, window "
                 f"{ww:g}x{wh:g} points): the screen may be turning; try again")
    return w / ww, (w, w / ww * wh)


def _wda_failed(e: OSError) -> SystemExit:
    # no answer (lost, or none in time) goes in the command's log line: a row it blocks waits. WDA's own error
    # answer doesn't: the command can't do it, and the row closes at once
    if wda.lost(e) or isinstance(e, TimeoutError):
        LOST.append("WebDriverAgent")
    return SystemExit(f"WebDriverAgent {'on the iPhone' if IPHONE else 'in the iOS Simulator'} didn't answer: {e}")


def src_ui() -> None:
    c = _client()
    try:
        with _locked("src-ui"):
            (scale, (sw, sh)), tree = _scale(c), c.source()
    except OSError as e:
        raise _wda_failed(e) from None

    def parts(n: dict) -> tuple[list[str], str, list[dict]]:
        kind = str(n.get("type", "")).removeprefix("XCUIElementType")
        bits = [kind]
        for shown, key in (("text", "value"), ("resource-id", "rawIdentifier"), ("content-desc", "label")):
            if n.get(key) not in (None, ""):
                bits.append(f'{shown}="{str(n[key])[:80]}"')
        # WDA's JSON has no isSelected: "Selected" is one of its traits ("Button, Selected")
        flags = {"clickable": kind in CLICKABLE, "checked": kind in ("Switch", "Toggle") and n.get("value") in ("1", 1),
                 "selected": "Selected" in str(n.get("traits") or "").split(", "), "scrollable": kind in SCROLLABLE}
        bits += [f for f, on in flags.items() if on]
        x1, y1, x2, y2 = box(n)
        return bits, f"[{x1},{y1}][{x2},{y2}]", on_screen(list(n.get("children") or []))

    def box(n: dict) -> tuple[int, ...]:
        r = n.get("rect") or {}
        x, y, w, h = (float(r.get(k) or 0) * scale for k in ("x", "y", "width", "height"))
        # clipped to the screen, as uiautomator's: a row half under the top starts at 0, its centre still on it
        x1, x2 = (round(min(max(v, 0), sw)) for v in (x, x + w))
        y1, y2 = (round(min(max(v, 0), sh)) for v in (y, y + h))
        return x1, y1, x2, y2

    def on_screen(kids: list[dict]) -> list[dict]:
        """Those on the screen, as uiautomator skips a child not visible to the user (WDA lists a whole SwiftUI stack);
        one with no area left after the clip, or that WDA calls hidden (isVisible "0"), gives way to its own children,
        which may be on it (WDA's isVisible is a guess, and a hidden container can hold shown controls)."""
        out: list[dict] = []
        for k in kids:
            x1, y1, x2, y2 = box(k)
            shown = x2 > x1 and y2 > y1 and str(k.get("isVisible", "1")) not in ("0", "False", "false")
            out += [k] if shown else on_screen(list(k.get("children") or []))
        return out

    print(capped(tree_lines(tree, parts)))


def _touch(label: str, points: list[tuple[int, int, int]]) -> None:
    """A touch at the AI's pixel points (x, y, ms to reach it), divided by the scale for WebDriverAgent."""
    c = _client()
    try:
        with _locked(label):
            s, _ = _scale(c)
            c.touch([(x / s, y / s, ms) for x, y, ms in points])
            time.sleep(SETTLE)
    except OSError as e:
        raise _wda_failed(e) from None


def _numbers(a: list[str], usage: str, *counts: int) -> list[int]:
    if len(a) not in counts:
        sys.exit(usage)
    return [int(v) for v in _ints(a)]


def _tap(a: list[str], label: str, hold: int = 0) -> None:
    """A tap, or with `hold` ms a long press."""
    x, y = _numbers(a, f"usage: hmfy {label} X Y", 2)
    _touch(label, [(x, y, 0), (x, y, hold)] if hold else [(x, y, 0)])


def _swipe(a: list[str]) -> None:
    x1, y1, x2, y2, *ms = _numbers(a, "usage: hmfy src-swipe X1 Y1 X2 Y2 [MS]", 4, 5)
    _touch("src-swipe", [(x1, y1, 0), (x2, y2, ms[0] if ms else SWIPE_MS)])


def _drag(a: list[str]) -> None:
    """Pressed, held until the item lifts (iOS reorders on a long press), then moved."""
    x1, y1, x2, y2, *ms = _numbers(a, "usage: hmfy src-drag X1 Y1 X2 Y2 [MS]", 4, 5)
    _touch("src-drag", [(x1, y1, 0), (x1, y1, LONG_MS), (x2, y2, ms[0] if ms else DRAG_MS)])


def _key(c: wda.Client, name: str) -> None:
    if name not in KEYS:
        sys.exit(KEY)
    c.home() if (typed := KEYS[name]) is None else c.keys(typed)


def src_key(a: list[str]) -> None:
    if not a:
        print("\n".join(KEYS))
        return
    if bad := [k for k in a if k not in KEYS]:
        sys.exit(f"{KEY} (not {bad[0]})")
    c = _client()
    try:
        with _locked("src-key"):
            for name in a:
                _key(c, name)
            time.sleep(SETTLE)
    except OSError as e:
        raise _wda_failed(e) from None


def src_type(text: str) -> None:
    """Typed into the focused field, as on Android."""
    if not text:
        sys.exit("usage: hmfy src-type TEXT (or --file F)")
    c = _client()
    try:
        with _locked("src-type"):
            c.keys(text)
            time.sleep(SETTLE)
    except OSError as e:
        raise _wda_failed(e) from None
    print(f"typed {len(text)} characters")


def _pointer(verb: str, n: tuple[int, ...], s: float) -> list[dict[str, object]]:
    """One gestures step as one finger's W3C actions, the AI's pixels in points (`s`: pixels per point)."""
    def at(x: int, y: int, ms: int = 0) -> dict[str, object]:
        return {"type": "pointerMove", "duration": ms, "x": x / s, "y": y / s}

    def pause(ms: int) -> dict[str, object]:
        return {"type": "pause", "duration": ms}

    down, up = {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}
    if verb == "wait":
        return [pause(n[0])]
    if verb in ("tap", "longtap"):
        return [at(*n), down, *([pause(LONG_MS)] if verb == "longtap" else []), up]
    (x1, y1, x2, y2), rest = n[:4], n[4:]
    if verb == "swipe":
        return [at(x1, y1), down, at(x2, y2, rest[0] if rest else SWIPE_MS), up]
    if verb == "drag":
        return [at(x1, y1), down, pause(LONG_MS), at(x2, y2, rest[0] if rest else DRAG_MS), up]
    return [at(x1, y1), down, pause(LONG_MS), at(x2, y2, DRAG_MS), pause(rest[0]), up]  # draghold


def _gestures(steps: list[gestures.Step], label: str, prefix: str | None = None) -> None:
    """The steps in order: touches and waits run together as one sequence (a double tap stays one), a key or a
    several-finger step between; a last burst step takes the Simulator's screenshots (`prefix`). Refused whole,
    before anything runs, for a step iOS hasn't."""
    for i, (verb, _) in enumerate(steps):
        if verb == "back":
            sys.exit(BACK)
        if verb == "burst" and i != len(steps) - 1:
            sys.exit("refused: on iOS a burst is the last step (its screenshots come after the steps)")
        if verb == "launch" and (i != 0 or len(steps) != 2):  # a burst's single action only
            sys.exit("launch is only a burst's single action: hmfy src-screenshot --burst <prefix> launch <bundle ID>")
        if verb == "key" and gestures.KEYS[_[0]][0] not in KEYS:
            sys.exit(KEY)
    if steps[-1][0] == "burst":
        _burst(prefix or "burst", steps, label)
        return
    c = _client()
    try:
        with _locked(label):
            _steps(c, steps)
            time.sleep(SETTLE)
    except OSError as e:
        raise _wda_failed(e) from None


def _steps(c: wda.Client, steps: list[gestures.Step], scale: float | None = None) -> None:
    """The steps through WDA (a launch through simctl: the original stopped, then started), the caller's lock held.
    `scale`: _scale's, when the caller has it already."""
    if steps[:1] and steps[0][0] == "launch":
        bundle = _bundle()
        if IPHONE:
            _launch(bundle, terminate=True)
            return
        _run("terminate", _udid(), bundle)  # not running is fine
        _simctl("launch", _udid(), bundle)
        return
    s = _scale(c)[0] if scale is None else scale
    pending: list[dict[str, object]] = []
    for verb, n in steps:
        if verb in ("key", "fingers"):  # each on its own, between the one-finger touches
            if pending:
                c.act(pending)
            pending = []
            if verb == "key":
                _key(c, gestures.KEYS[n[0]][0])
            else:  # 2 or 3 fingers, each from X1 Y1 to X2 Y2 over the same MS, together
                c.fingers([_pointer("swipe", (*n[i:i + 4], n[-1]), s) for i in range(0, len(n) - 1, 4)])
        else:
            pending += _pointer(verb, n, s)
    if pending:
        c.act(pending)


def _burst(prefix: str, steps: list[gestures.Step], label: str) -> None:
    """The steps, then gestures.frame_count's Simulator screenshots started BURST_GAP apart (each takes ~0.27 s, so
    they overlap, as Android's); the taps or launch right before the burst run beside them (a double tap stays one
    chain), every step before them first, so the frames follow what the tap did. Saved as `<prefix>-<i>.png`, each
    printed with its start after the first step's; a missing frame leaves no older picture under its name."""
    for i in range(1, gestures.MAX_FRAMES + 1):
        _inside(f"{prefix}-{i}.png", OUT)
    acts, n = steps[:-1], gestures.frame_count(steps)
    udid, c = _udid(), _client() if acts and acts[0][0] != "launch" else None
    shots: dict[int, tuple[int, bytes]] = {}
    done: list[int] = []
    failed: list[str] = []
    missed: list[str] = []  # simctl's reasons for missing frames
    t0 = time.monotonic()

    def ms() -> int:
        return int((time.monotonic() - t0) * 1000)

    def shoot(i: int) -> None:
        start = ms()
        try:
            png, why = _shot(udid, timeout=30)
        except SystemExit as e:  # a hung capture: that frame is missing
            png, why = b"", str(e.code)
        shots[i] = (start, png)
        if why:
            missed.append(why)

    def act() -> None:
        try:
            _steps(c, rest, scale)  # type: ignore[arg-type]
        except SystemExit as e:  # beside the burst, in its own thread: said with the frames
            failed.append(str(e.code))
        except OSError as e:  # WebDriverAgent's
            failed.append(str(_wda_failed(e).code))
        finally:
            done.append(ms())

    try:
        with _locked(label):
            cut = len(acts)
            while cut and acts[cut - 1][0] in gestures.BESIDE:
                cut -= 1
            head, rest = acts[:cut], acts[cut:]
            pause = 0
            while head and head[-1][0] == "wait":  # slept here: a chain of pauses alone may not wait in WDA
                pause += head.pop()[1][0]
            scale = _scale(c)[0] if c is not None and (head or rest) else None
            if head:  # before the frames: a failure ends the command, never frames as if it ran
                _steps(c, head, scale)  # type: ignore[arg-type]
            time.sleep(pause / 1000)
            if rest:
                worker = threading.Thread(target=act, daemon=True)
                worker.start()
            base, frames = time.monotonic(), []
            for i in range(1, n + 1):
                time.sleep(max(0.0, base + (i - 1) * BURST_GAP - time.monotonic()))
                frames.append(threading.Thread(target=shoot, args=(i,), daemon=True))
                frames[-1].start()
            for f in frames:
                f.join(35)
            if rest:
                worker.join(TIMEOUT_ACT)
    except OSError as e:
        raise _wda_failed(e) from None
    kept = {}
    for i in range(1, gestures.MAX_FRAMES + 1):
        start, data = shots.get(i, (0, b""))
        if data.startswith(PNG):
            kept[i] = (put(f"{prefix}-{i}.png", data), start)
        else:
            remove(f"{prefix}-{i}.png")
    if acts:
        verb, args = acts[0]
        print(f"S1 +0 ms  {verb} {' '.join(map(str, args))}".rstrip() + (f" (and {len(acts) - 1} more)" if acts[1:] else ""))
    if rest and done:
        print(f"E{len(acts)} +{done[0]} ms  {acts[-1][0]} {'failed: ' + failed[0] if failed else 'returned'}")
    for path, start in kept.values():
        print(f"{path}  +{start} ms")
    if not kept:
        sys.exit("; ".join([*failed, "no screenshots taken", *missed[:1]]))


def src_gestures(a: list[str]) -> None:
    prefix, steps = gestures.command(a)
    _gestures(steps, "src-gestures", prefix)
    if steps[-1][0] != "burst":
        print("done")


def src_draghold(a: list[str]) -> None:
    steps = gestures.parse("draghold " + " ".join(a))
    if len(steps) != 1:
        sys.exit("usage: hmfy src-draghold X1 Y1 X2 Y2 [HOLD_MS]   (HOLD_MS up to 5000, default 3000)")
    _gestures(steps, "src-draghold")
    _, (_, _, x2, y2, hold) = steps[0]
    print(f"held {hold} ms at {x2} {y2}, then released. Compare a screenshot or hmfy src-ui from before and after: "
          "rows from beyond the edge in view mean the list scrolled.")


def src_fresh() -> None:
    """The original without its data: removed with it, installed again from the run's build, started. The
    Simulator is harmonify's own, made this run, so the copy and its data are always harmonify's. On the iPhone
    harmonify does it (the relay's src-fresh: the copy is signed, and its keychain items cleared first)."""
    from harmonify.android.build import ORIGINAL_APP

    if IPHONE:
        with _locked("src-fresh"):
            ok, text = _ask("src-fresh")
        if not ok:
            sys.exit(text)
        print(text)
        return

    bundle, udid, app = _bundle(), _udid(), DATA / "records" / ORIGINAL_APP
    if app.is_symlink() or not app.is_dir():
        sys.exit("the original app's build isn't in this migration's records: run hmfy src-start instead")
    with _locked("src-fresh"):
        _simctl("uninstall", udid, bundle)
        _simctl("install", udid, str(app), timeout=300)
        started = _simctl("launch", udid, bundle)
    print(f"harmonify installed the original app again without its data and started it (a first start): {started}")


def src_screenshot(a: list[str]) -> None:
    if a[:1] == ["--burst"]:
        if len(a) < 2:
            sys.exit(BURST_USAGE)
        if a[2:3] == ["launch"]:  # only the migration's original app
            if len(a) != 4 or a[3] != SOURCE_PACKAGE:
                sys.exit(f"refused: a burst's launch starts the migration's original app only: launch "
                         f"{SOURCE_PACKAGE or '<its bundle ID>'}\n{BURST_USAGE}")
            steps: list[gestures.Step] = [("launch", ()), ("burst", ())]
        else:
            steps = gestures.one_gesture(a[2:], BURST_USAGE)
        _gestures(steps, "src-screenshot", a[1])
        return
    if len(a) != 1:
        sys.exit("usage: hmfy src-screenshot <file.png>")
    _inside(a[0], OUT)
    try:
        with _locked("src-screenshot"):
            data = _png()
    except SystemExit:
        remove(a[0])  # as on the other phones: no earlier picture left under this name
        raise
    print(put(a[0], data))


def src_launch(a: list[str]) -> None:
    if len(a) != 1 or not BUNDLE_ID.fullmatch(a[0]):
        sys.exit("usage: hmfy src-launch <bundle ID>")
    if IPHONE and a[0] != SOURCE_PACKAGE:  # Settings and the customer's apps hold their data, and their screens would reach the AI
        sys.exit(f"refused: the iPhone is the customer's own: only the original app ({SOURCE_PACKAGE or 'none this run'}) "
                 "starts there")
    with _locked("src-launch"):
        print(_launch(a[0], terminate=True))


def src_stop_app() -> None:
    bundle = _bundle()
    with _locked("src-stop-app"):
        _terminate(bundle)
    print(f"stopped {bundle}")


def _schemes(bundle: str) -> list[str]:
    """The URL schemes the installed original declares (its Info.plist's CFBundleURLTypes), lowercase."""
    from harmonify.android.build import ORIGINAL_APP

    # the iPhone's copy is the run's build signed: its URL types unchanged
    folder = DATA / "records" / ORIGINAL_APP if IPHONE else \
        Path(_simctl("get_app_container", _udid(), bundle).splitlines()[-1].strip())
    try:
        with open(folder / "Info.plist", "rb") as f:
            types = plistlib.load(f).get("CFBundleURLTypes") or []
    except (OSError, ValueError, AttributeError, plistlib.InvalidFileException, ExpatError):
        types = []
    return [str(s).lower() for t in types if isinstance(t, dict) for s in t.get("CFBundleURLSchemes") or []]


TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")  # it goes into the debugger's expression
NO_BACKGROUND = ("refused: the iOS Simulator doesn't run background tasks (BGTaskScheduler): read what the original's "
                 "task does in its source code (the handler it registers for it) and compare with the HarmonyOS app")
TRIGGER_USAGE = "usage: hmfy src-trigger-work [TASK_ID]"
TRIGGER_WAIT = 90  # s from the app's start for it to ask for the task and iOS to run it (some 20 s measured)


def _tasks() -> list[str]:
    """The background tasks the original may ask for (its Info.plist's BGTaskSchedulerPermittedIdentifiers)."""
    from harmonify.android.build import ORIGINAL_APP

    try:
        with open(DATA / "records" / ORIGINAL_APP / "Info.plist", "rb") as f:
            found = plistlib.load(f).get("BGTaskSchedulerPermittedIdentifiers") or []
    except (OSError, ValueError, AttributeError, plistlib.InvalidFileException, ExpatError):
        found = []
    return [t for t in found if isinstance(t, str) and TASK_ID.fullmatch(t)]


def _bgtask(udid: str, developer: str, pid: str, task: str) -> tuple[list[str], OSError | None]:
    """ios_bgtask.py run in Xcode's lldb on the paused app `pid`: the words it said, and WebDriverAgent's failure to
    send the app to the background. A debugger that hangs is killed after its own worst case."""
    words: list[str] = []
    env = os.environ | {"DEVELOPER_DIR": developer, "HMFY_UDID": udid, "HMFY_PID": pid, "HMFY_TASK": task,
                        "HMFY_WAIT": str(TRIGGER_WAIT)}
    script = Path(__file__).with_name("ios_bgtask.py")
    try:
        lldb = subprocess.Popen(["/usr/bin/xcrun", "lldb", "-b", "-o", f"command script import {script}", "-o", "quit"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", env=env)
    except OSError:
        return words, None
    timer = threading.Timer(60 + TRIGGER_WAIT + 30 + 30, lldb.kill)  # its attach, the wait, the expression, a margin
    timer.start()
    try:
        for line in lldb.stdout or []:
            if line.startswith("HMFY "):
                words.append(word := line.split()[1])
                if word == "READY":
                    time.sleep(5)  # its first screen up, so going to the background is what an app sees
                    try:
                        _client().home()
                    except OSError as e:
                        lldb.kill()
                        return words, e
    finally:
        lldb.wait()
        timer.cancel()
    return words, None


def src_trigger_work(a: list[str]) -> None:
    """The original's background task started now on the iPhone, with the debugger call Apple gives for this:
    harmonify starts the app under Xcode's lldb (ios_bgtask.py), sends it to the background, and when it asks iOS
    for its tasks, has iOS run the one asked for."""
    if not IPHONE:
        sys.exit(NO_BACKGROUND)
    tasks, bundle = _tasks(), _bundle()
    if not a:
        print("\n".join(tasks) + "\nstart one now: hmfy src-trigger-work TASK_ID" if tasks else
              "no background tasks: the original's Info.plist names none (BGTaskSchedulerPermittedIdentifiers)")
        return
    if len(a) != 1 or a[0] not in tasks:
        sys.exit(f"{TRIGGER_USAGE}\n" + (f"its tasks: {', '.join(tasks)}" if tasks else "the original has no background tasks"))
    from harmonify.devices import iphone

    words: list[str] = []
    udid, developer = _udid(), _xcode().developer  # before the launch: a failure here leaves no paused app
    with _locked("src-trigger-work"), tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "launch.json"
        code, said = iphone.devicectl(udid, "process", "launch", "--terminate-existing", "--start-stopped", bundle,
                                      "--json-output", str(out), "-q")
        try:
            pid = str(json.loads(out.read_text(encoding="utf-8"))["result"]["process"]["processIdentifier"])
        except (OSError, ValueError, KeyError, TypeError):
            sys.exit(f"the iPhone didn't start {bundle}: {said.strip()[-300:] or code}")
        try:
            words, failed = _bgtask(udid, developer, pid, a[0])
        finally:
            if words[-1:] != ["END"] or "READY" not in words:  # the app is paused, or the debugger left it stopped
                iphone.devicectl(udid, "process", "signal", "--signal", "SIGKILL", "--pid", pid)
                print("harmonify ended the original: Xcode's debugger had left it paused")
    if failed:
        raise _wda_failed(failed)
    if "RAN" in words:
        print(f"started {a[0]}: harmonify started the original again for it, and it is in the background now. "
              "Check what the task did when you open it (its data, a notification)")
    elif "SUBMITTED" in words:
        sys.exit(f"didn't start: the original asked iOS for its tasks, but iOS didn't run {a[0]} within "
                 f"{TRIGGER_WAIT} s; try again, else compare with the source code")
    elif "READY" in words:
        sys.exit(f"didn't start: the original didn't ask iOS for {a[0]} within {TRIGGER_WAIT} s of going to the "
                 "background: use the app until it schedules the task (its source says when), then run this again")
    else:
        sys.exit("didn't start: Xcode's debugger couldn't attach to the original on the iPhone")


def src_start(a: list[str]) -> None:
    """The original brought back, or one of its own links opened: a scheme it declares. An http(s) link would open
    Safari: harmonify doesn't rely on universal links in the Simulator. The link is opened in the original itself:
    simctl openurl leaves the app to iOS, which asks which app to open it in ("Open in ...?") and may give it to
    another app declaring the scheme. What the original does with it then (hands it to another app, asks for a
    permission) is its own doing, for the AI to look at."""
    if a and (len(a) != 2 or a[0] != "--uri"):
        sys.exit(START)
    bundle = _bundle()
    with _locked("src-start"):
        if not a:
            print(_launch(bundle))
            return
        schemes = _schemes(bundle)
        own = (", ".join(f"{s}://..." for s in schemes) if schemes else
               "it declares no URL scheme (Info.plist CFBundleURLTypes): check the link in the source code")
        try:
            scheme = urllib.parse.urlsplit(a[1]).scheme.lower()
        except ValueError as e:  # e.g. "weather://[": an unclosed IPv6 host
            sys.exit(f"refused: {a[1][:40]}: not a link ({e}): use the app's own links: {own}")
        if scheme in ("http", "https"):
            sys.exit(f"refused: on the iOS Simulator an http(s) link opens Safari, not the app (harmonify doesn't "
                     f"rely on universal links there): use the app's own links: {own}")
        if scheme not in schemes:
            sys.exit(f"refused: {scheme or a[1][:40]}: not a link scheme of the original app, so the link would open "
                     f"another app or none: use the app's own links: {own}")
        try:
            _client().open_url(a[1], bundle)
        except OSError as e:  # as every iOS command says it (WDA down, a slow first start); never left to iOS to aim
            raise _wda_failed(e) from None
        print(f"opened {a[1][:80]} in {bundle}")


def _prefs(bundle: str, folder: Path) -> dict:
    """The app's preference file on the iPhone; {} when it has none yet. Exits when it can't be read: written over,
    the app's own preferences would be lost."""
    from harmonify.devices import iphone

    local = folder / "prefs.plist"
    code, out = iphone.copy(_udid(), "from", bundle, PREFS.format(bundle), str(local))
    if code != 0:
        if iphone.MISSING in out:
            return {}
        sys.exit(f"the iPhone didn't give the app's preferences: {out.strip()[-300:]}")
    try:
        prefs = plistlib.loads(local.read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError) as e:
        sys.exit(f"the app's preferences on the iPhone can't be read: {e}")
    return prefs if isinstance(prefs, dict) else {}


def _iphone_setting(a: list[str]) -> None:
    """src-setting on the customer's iPhone: its appearance (set back at the run's end), the app's own language
    (the phone's stays), and an app permission asked again (no grant or revoke from outside on a real iPhone)."""
    from harmonify.devices import afc, iphone

    if a[:1] == ["night"] and len(a) == 2 and a[1] in NIGHT:
        with _locked("src-setting"):
            code, out = iphone.set_appearance(_udid(), NIGHT[a[1]])
            if code != 0:
                sys.exit(f"the iPhone didn't change its appearance: {out.strip()[-300:]}")
            print(f"appearance {iphone.appearance(_udid()) or '?'}")
    elif a[:1] == ["permission"] and len(a) == 3 and a[1] in RESOURCES and a[2] in ("grant", "revoke"):
        bundle = _bundle()
        with _locked("src-setting"):
            _launch(bundle, terminate=True)  # WDA resets the app in front
            try:
                _client().reset_auth(RESOURCES[a[1]])
            except OSError as e:
                raise _wda_failed(e) from None
        answer = "Allow" if a[2] == "grant" else "Don't Allow"
        print(f"{a[1]}: reset. On an iPhone, harmonify can't {a[2]} it from outside: iOS ended {bundle}, and asks again "
              f"the next time the app needs it. Answer \"{answer}\" then (hmfy src-ui shows iOS's question).")
    elif a[:1] == ["locale"] and len(a) == 2 and LOCALE.fullmatch(a[1]):
        bundle = _bundle()
        with _locked("src-setting"), tempfile.TemporaryDirectory() as folder:
            _terminate(bundle)  # a running app writes its own copy over the file
            prefs = _prefs(bundle, Path(folder)) | {"AppleLanguages": [a[1]], "AppleLocale": a[1].replace("-", "_")}
            try:
                with afc.container(_udid(), bundle) as files:
                    _write(files, bundle, PREFS.format(bundle), plistlib.dumps(prefs, fmt=plistlib.FMT_BINARY))
            except OSError as e:
                sys.exit(f"the iPhone's files can't be reached: {e}")
            _launch(bundle)
        print(f"locale {a[1]} for {bundle} (the iPhone's own language stays); {bundle} started again")
    elif a[:1] in (["night"], ["permission"], ["locale"]):
        sys.exit(f"usage: hmfy src-setting night on|off | src-setting locale <tag> | src-setting permission "
                 f"<{'|'.join(RESOURCES)}> grant|revoke")
    elif a[:1] == ["location"]:
        sys.exit(IPHONE_ONLY_SIMULATOR.format(what="place to put it at"))
    else:
        sys.exit(SETTING)


def src_setting(a: list[str]) -> None:
    if IPHONE:
        _iphone_setting(a)
        return
    if a[:1] == ["night"] and len(a) == 2 and a[1] in NIGHT:
        with _locked("src-setting"):
            _simctl("ui", _udid(), "appearance", NIGHT[a[1]])
            print("appearance " + _simctl("ui", _udid(), "appearance"))
    elif a[:1] == ["permission"] and len(a) == 3 and a[1] in SERVICES and a[2] in ("grant", "revoke"):
        with _locked("src-setting"):
            _simctl("privacy", _udid(), a[2], a[1], _bundle())
        print(f"{a[1]}: {'granted' if a[2] == 'grant' else 'revoked'}")
    elif a[:1] == ["locale"] and len(a) == 2 and LOCALE.fullmatch(a[1]):
        bundle = _bundle()
        with _locked("src-setting"):  # read at the app's start: started again
            _simctl("spawn", _udid(), "defaults", "write", "-g", "AppleLanguages", "-array", a[1])
            _simctl("spawn", _udid(), "defaults", "write", "-g", "AppleLocale", "-string", a[1].replace("-", "_"))
            _simctl("launch", "--terminate-running-process", _udid(), bundle)
        print(f"locale {a[1]}; {bundle} started again")
    elif a[:1] == ["location"]:
        _location(a[1:])
    elif a[:1] in (["night"], ["permission"], ["locale"]):
        sys.exit(f"usage: hmfy src-setting night on|off | src-setting locale <tag> | src-setting permission "
                 f"<{'|'.join(SERVICES)}> grant|revoke")
    else:
        sys.exit(SETTING)


def _point(text: str) -> str:
    if not (m := POINT.fullmatch(text)) or abs(float(m[1])) > 90 or abs(float(m[2])) > 180:
        sys.exit(f"refused: {text[:40]}: not a place: <latitude>,<longitude>, e.g. 41.0082,28.9784\n{LOCATION}")
    return text


def _location(a: list[str]) -> None:
    """The Simulator's place, or a route it moves along, for the original's location features; simctl's own."""
    if a == ["off"]:
        args = ["clear"]
    elif len(a) == 1:
        args = ["set", _point(a[0])]
    elif a[:1] == ["route"]:
        points, speed = a[1:], WALK
        if points[-2:-1] == ["--speed"]:
            points, speed = points[:-2], points[-1]
            if not re.fullmatch(r"\d{1,4}(?:\.\d+)?", speed) or float(speed) <= 0:
                sys.exit(f"refused: --speed {speed[:20]}: metres a second, above 0\n{LOCATION}")
        if len(points) < 2:
            sys.exit(f"refused: a route needs two places at least\n{LOCATION}")
        args = ["start", f"--speed={speed}", *map(_point, points)]
    else:
        sys.exit(LOCATION)
    with _locked("src-setting"):
        _simctl("location", _udid(), *args)
    print("location " + ("cleared" if a == ["off"] else " -> ".join(args[2 if args[0] == "start" else 1:])))


def src_push(a: list[str]) -> None:
    """A push notification for the original, as APNs would bring it (simctl push): its JSON from a file the AI
    wrote under screenshots/. iOS refuses it until the app's notifications are allowed."""
    if len(a) != 1:
        sys.exit(PUSH)
    p = Path(os.path.abspath(a[0]))
    if WORK not in p.parents or p.relative_to(WORK).parts[0] != OUT.name:
        sys.exit(f"refused: {a[0]} is not under {OUT.name}/ in the work folder\n{PUSH}")
    # read once, with no link on the way (it runs outside the sandbox), and simctl gets harmonify's own copy
    data = files.read_beneath(WORK, p.relative_to(WORK), PUSH_MAX, single=True)
    if data is None or len(data) > PUSH_MAX:
        sys.exit(f"refused: {a[0]} is not a regular file of at most {PUSH_MAX >> 10} KB with one name (no link)")
    try:
        payload = json.loads(data)
    except ValueError as e:
        sys.exit(f"refused: {a[0]}: not a JSON file ({e})\n{PUSH}")
    if not (isinstance(payload, dict) and isinstance(payload.get("aps"), dict)):
        sys.exit(f"refused: {a[0]}: a push needs an \"aps\" object\n{PUSH}")
    bundle = _bundle()
    # the account temp folder is writable from both AIs' sandboxes: the copy goes where no round can write
    private = config.private_dir(config.config_dir() / "tmp", own=True)
    with _locked("src-push"), tempfile.TemporaryDirectory(prefix="hmfy-push-", dir=private) as d:
        copy = Path(d) / "push.json"
        copy.write_bytes(data)
        r = _run("push", _udid(), bundle, str(copy), timeout=PUSH_SECONDS)
    if r.returncode:
        why = (r.stdout + r.stderr).decode("utf-8", "replace").strip()[-300:]
        sys.exit(f"the iOS Simulator didn't take the push: {why or 'no reason given'} (allow the app's notifications "
                 "first, as a user does)")
    print(f"pushed {p.name} to {bundle}")


def _crash(path: Path, bundle: str, udid: str) -> dict | None:
    """One crash report of `bundle` in the Simulator `udid`: macOS's .ips, a JSON line naming the app, then the
    report. None for another app's, another Simulator's (another run's) or one it can't read."""
    try:
        with open(path, "rb") as f:
            head, _, body = f.read(REPORT_MAX).partition(b"\n")
        if json.loads(head).get("bundleID") != bundle:
            return None
        d = json.loads(body)
    except (OSError, ValueError, AttributeError):  # AttributeError: a first line that isn't an object
        return None
    return d if isinstance(d, dict) and f"/Devices/{udid}/" in str(d.get("procPath", "")) else None


def _own_frames(d: dict) -> list[str]:
    """The crashed thread's frames in the app's own code (its own image), with their file and line where the
    report has them; an Objective-C exception's own backtrace first, where the throw is."""
    images = d.get("usedImages") if isinstance(d.get("usedImages"), list) else []
    # the app's folder: its executable, Xcode's Debug "<App>.debug.dylib" and its embedded frameworks
    app = str(d.get("procPath", "")).rpartition(".app/")[0]
    own = {i for i, im in enumerate(images)
           if app and isinstance(im, dict) and str(im.get("path", "")).startswith(app + ".app/")}
    threads = d.get("threads") if isinstance(d.get("threads"), list) else []
    crashed = next((t for t in threads if isinstance(t, dict) and t.get("triggered")), {})
    out = []
    for f in [*(d.get("lastExceptionBacktrace") or []), *(crashed.get("frames") or [])]:
        if not isinstance(f, dict) or f.get("imageIndex") not in own or not f.get("symbol"):
            continue
        place = Path(str(f.get("sourceFile") or "")).name
        line = f"{f['symbol']}" + (f" ({place}:{f['sourceLine']})" if place and f.get("sourceLine") else "")
        if line not in out:
            out.append(line[:200])
    return out[:FRAMES]


def src_log() -> None:
    """Why the original left: its newest crash reports in this run's Simulator, the reason and its own code's
    frames. macOS writes a report up to about 20 s after the crash (14 s measured on Xcode 27.2), so none yet is no
    proof."""
    bundle, udid = _bundle(), _udid()
    try:
        names = sorted(REPORTS.glob("*.ips"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        names = []
    shown = 0
    for p in names:
        if shown == CRASHES or (d := _crash(p, bundle, udid)) is None:
            continue
        shown += 1
        e = d.get("exception") if isinstance(d.get("exception"), dict) else {}
        end = d.get("termination") if isinstance(d.get("termination"), dict) else {}
        print(f"crash of {bundle} at {str(d.get('captureTime', '?'))[:19]} ({p.name}): "
              f"{e.get('type', '?')} ({e.get('signal', '?')})" + (f", {end['indicator']}" if end.get("indicator") else ""))
        for said in (d.get("asi") or {}).values() if isinstance(d.get("asi"), dict) else []:
            for line in said if isinstance(said, list) else []:
                print(f"  {str(line)[:300]}")
        for line in _own_frames(d) or ["(no frame of the app's own code found)"]:
            print(f"  at {line}")
    if not shown:
        print(f"no crash of {bundle} in this iOS Simulator: iOS writes one up to 20 s after a crash (14 s "
              "measured), so run hmfy src-log again then; an app that closed without one exited on its own")


def src_settings(a: list[str]) -> None:
    """What src-setting changes on iOS, as the Simulator has it now: its appearance and the locale's languages."""
    if a:
        sys.exit("usage: hmfy src-settings   (on iOS: the appearance and the languages src-setting changes)")
    if IPHONE:  # the app's own language (src-setting's), else the phone's
        from harmonify.devices import iphone

        with _locked("src-settings"), tempfile.TemporaryDirectory() as folder:
            look, langs = iphone.appearance(_udid()), _prefs(_bundle(), Path(folder)).get("AppleLanguages")
        own = "the iPhone's own"
        print(f"appearance {look or '?'}\nlocale {' '.join(map(str, langs)) if isinstance(langs, list) and langs else own}")
        return
    with _locked("src-settings"):
        look = _simctl("ui", _udid(), "appearance")
        langs = re.findall(r'"([^"]+)"', _simctl("spawn", _udid(), "defaults", "read", "-g", "AppleLanguages"))
    print(f"appearance {look}\nlocale {' '.join(langs) or '?'}")


def _app_name() -> str:
    """The original's name as Files shows its folder (On My iPhone > name)."""
    from harmonify.android.build import ORIGINAL_APP

    try:
        info = plistlib.loads((DATA / "records" / ORIGINAL_APP / "Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):
        info = {}
    return str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or _bundle())


def _write(afc, bundle: str, path: str, data: bytes, replace: bool = True,  # type: ignore[no-untyped-def]
           shown: str = "") -> None:
    """`data` into the iPhone app's own folder at `path`: a file there deleted first (devicectl skips a copy over a
    file of the same size and time), unless not `replace`; exits when something else is there."""
    from harmonify.devices import iphone

    if (kind := afc.kind(path)) and (not replace or kind != "file"):
        shown = shown or path
        sys.exit(f"refused: {shown} is already on the iPhone: put it under another name (--replace puts over it)"
                 if kind == "file" else f"refused: {shown} on the iPhone can't be replaced: it isn't a regular file")
    if kind:
        afc.remove(path)
    with tempfile.TemporaryDirectory() as folder:
        (local := Path(folder) / "file").write_bytes(data)
        code, out = iphone.copy(_udid(), "to", bundle, str(local), path)
    if code != 0:
        sys.exit(f"the iPhone didn't take {path}: {out.strip()[-300:]}")


def _iphone_files(verb: str, rel: str, data: bytes = b"", replace: bool = False) -> bytes:
    """src-put-file, src-get-file and src-rm-folder on the iPhone: in the app's own Documents folder, which
    Files and the app's picker show as On My iPhone > the app (harmonify signs it so). A get's bytes."""
    from harmonify.devices import afc, iphone

    bundle, path, shown = _bundle(), f"Documents/{rel}", f"On My iPhone/{_app_name()}/{rel}"
    try:
        with afc.container(_udid(), bundle) as a:
            if verb == "put":
                _write(a, bundle, path, data, replace, shown)
                return b""
            if verb == "rm":
                if a.kind(path) != "folder":
                    sys.exit(f"refused: {shown} isn't a folder on the iPhone")
                a.remove_all(path)
                if a.kind(path):
                    sys.exit(f"{shown} couldn't be deleted fully")
                return b""
            if a.kind(path) != "file":
                sys.exit(f"refused: {shown} isn't a file on the iPhone (or it is a link)")
            with tempfile.TemporaryDirectory() as folder:
                code, out = iphone.copy(_udid(), "from", bundle, path, str(local := Path(folder) / "file"))
                if code != 0:
                    sys.exit(f"the iPhone didn't give {shown}: {out.strip()[-300:]}")
                return local.read_bytes()
    except OSError as e:
        sys.exit(f"the iPhone's files can't be reached: {e}")


def _storage() -> Path:
    """The Simulator's On My iPhone: Files' LocalStorage group folder's File Provider Storage, on this Mac."""
    for line in _simctl("get_app_container", _udid(), FILES_APP, "groups").splitlines():
        group, _, path = line.partition("\t")
        if group.strip() == LOCAL_STORAGE and path.strip():
            root = Path(path.strip()) / STORAGE
            if root.is_dir() and not os.path.islink(root):
                return root
    sys.exit("the iOS Simulator's On My iPhone folder isn't there: try again once the Simulator has started")


def src_put_file(a: list[str]) -> None:
    """A test file the AI made into On My iPhone (Download or FOLDER, up to pf.MAX_LEVELS levels, made if missing),
    where the app's file picker and the Files app see it; over a file there only after `--replace` (a regular one:
    the Simulator is the run's own, so the file is harmonify's or the app's). It is deleted at the run's end, so no
    put is recorded for a clean-up."""
    from . import phone_files as pf

    usage = pf.PUT_USAGE.format(cmd="src-put-file").replace("phone's storage", "iOS Simulator's On My iPhone")
    replace = a[:1] == ["--replace"]
    a = a[1:] if replace else a
    if not 1 <= len(a) <= 2 or any(x.startswith("--") for x in a):  # --replace comes first, never as FOLDER
        sys.exit(usage)
    p = Path(os.path.abspath(a[0]))
    if pf.WORK not in p.parents:
        sys.exit(f"refused: {a[0]} is not inside the work folder {pf.WORK}")
    if not pf._part(p.name, False):
        sys.exit(f"refused: {p.name!r} can't be a file name in the iOS Simulator: rename the file first")
    data = pf.files.read_beneath(pf.WORK, p.relative_to(pf.WORK), pf.MAX_FILE, single=True)
    if data is None or len(data) > pf.MAX_FILE:
        sys.exit(f"refused: {a[0]} is not a regular file of at most {pf.MAX_FILE >> 20} MB with one name (no link)")
    folders = pf._folders(a[1] if len(a) > 1 else "Download", usage, name=p.name)  # as src-get-file reads it
    rel = "/".join([*folders, p.name])
    if IPHONE:
        with _locked("src-put-file"):
            pf._count("put", len(data))
            _iphone_files("put", rel, data, replace)
        print(f"On My iPhone/{_app_name()}/{rel}")
        return
    with _locked("src-put-file"):
        root = _storage()
        pf._count("put", len(data))
        try:
            pf.files.make_beneath(root, "/".join(folders))
            fd = pf.files.open_own(root, rel, mode=0o644) if replace else \
                pf.files.open_beneath(root, rel, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            sys.exit(f"refused: On My iPhone/{rel} is already in the iOS Simulator: put it under another name "
                     f"(--replace puts over it)")
        except OSError as e:
            if replace and os.path.lexists(root / rel):  # what is there isn't a file to put over
                sys.exit(f"refused: On My iPhone/{rel} can't be replaced ({e.strerror}): it isn't a regular file")
            sys.exit(f"refused: On My iPhone/{'/'.join(folders)} can't be written ({e.strerror}: a link, or not a "
                     f"folder)")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    print(f"On My iPhone/{rel}")


def src_get_file(a: list[str]) -> None:
    """A file the app wrote in On My iPhone (FOLDER/NAME) into phone-files/ios/ in the work folder."""
    from . import phone_files as pf

    usage = pf.GET_USAGE.format(cmd="src-get-file").replace("phone's storage", "iOS Simulator's On My iPhone")
    parts = pf._file(a, usage)  # FOLDER as deep as src-put-file's
    with _locked("src-get-file"):
        pf._count("get")
        if IPHONE:
            data: bytes | None = _iphone_files("get", "/".join(parts))
        else:
            data = pf.files.read_beneath(_storage(), "/".join(parts), pf.MAX_FILE + 1, single=True)
    if data is None:
        sys.exit(f"refused: On My iPhone/{'/'.join(parts)} isn't a file in the iOS Simulator (or it is a link)")
    if len(data) > pf.MAX_FILE:
        sys.exit(f"refused: On My iPhone/{'/'.join(parts)} is over {pf.MAX_FILE >> 20} MB")
    print(pf.save("ios", pf.local_name(parts[-1]), data))


def src_rm_folder(a: list[str]) -> None:
    """Deletes a folder in On My iPhone (up to pf.MAX_LEVELS levels): the run's Simulator is new, so each was made
    during this run. For a check of what the app does when its folder is gone."""
    from . import phone_files as pf

    usage = pf.RM_USAGE.format(cmd="src-rm-folder").replace("phone's storage", "iOS Simulator's On My iPhone").replace(
        "one or two levels", f"up to {pf.MAX_LEVELS} levels")  # Android's 2 are its run-start marker's
    if len(a) != 1:
        sys.exit(usage)
    rel = "/".join(pf._folders(a[0], usage))
    if IPHONE:  # the app's own Documents: installed this run, so each folder in it is this run's
        with _locked("src-rm-folder"):
            _iphone_files("rm", rel)
        print(f"deleted: On My iPhone/{_app_name()}/{rel}")
        return
    with _locked("src-rm-folder"):
        root = _storage()
        target = root / rel
        if os.path.islink(target) or not target.is_dir():
            sys.exit(f"refused: On My iPhone/{rel} isn't a folder in the iOS Simulator")
        pf.files.remove_tree(root, rel)
        if target.exists():
            sys.exit(f"On My iPhone/{rel} couldn't be deleted fully")
    print(f"deleted: On My iPhone/{rel}")


def commands(a: list[str], text: Callable[[list[str]], str] = " ".join) -> dict[str, Callable[[], None]]:
    """The src-* commands that work, or are refused, on iOS; `main` refuses the rest with LATER. `text`: src-type's
    text from its arguments (main's: `--file F` too)."""
    phone = {"src-device": lambda: print(f"iPhone {_udid()}"), "src-stop": lambda: sys.exit(IPHONE_STOP),
             "src-push": lambda: sys.exit(IPHONE_ONLY_SIMULATOR.format(what="push notification to send")),
             "src-log": lambda: sys.exit(IPHONE_ONLY_SIMULATOR.format(what="crash report to read")),
             "src-boot": lambda: print(f"the iPhone {_udid()} is plugged in: harmonify started the original on it")}
    return {
        "src-type": lambda: src_type(text(a) if a else ""),
        "src-key": lambda: src_key(a),
        "src-gestures": lambda: src_gestures(a),
        "src-draghold": lambda: src_draghold(a),
        "src-fresh": lambda: src_fresh() if not a else sys.exit("usage: hmfy src-fresh"),
        "src-device": lambda: print(f"iOS Simulator {_udid()}"),
        "src-type-account": lambda: type_account("android", a),
        "src-ui": lambda: src_ui() if not a else sys.exit("usage: hmfy src-ui"),
        "src-screenshot": lambda: src_screenshot(a),
        "src-tap": lambda: _tap(a, "src-tap"),
        "src-longtap": lambda: _tap(a, "src-longtap", LONG_MS),
        "src-swipe": lambda: _swipe(a),
        "src-drag": lambda: _drag(a),
        "src-back": lambda: sys.exit(BACK),
        "src-launch": lambda: src_launch(a),
        "src-stop-app": lambda: src_stop_app() if not a else sys.exit("usage: hmfy src-stop-app"),
        "src-start": lambda: src_start(a),
        "src-setting": lambda: src_setting(a),
        "src-settings": lambda: src_settings(a),
        "src-push": lambda: src_push(a),
        "src-log": lambda: src_log() if not a else sys.exit("usage: hmfy src-log"),
        "src-put-file": lambda: src_put_file(a),
        "src-get-file": lambda: src_get_file(a),
        "src-rm-folder": lambda: src_rm_folder(a),
        "src-boot": lambda: print(f"the iOS Simulator {_udid()} runs: harmonify started it for this run"),
        "src-stop": lambda: sys.exit(STOP),
        "src-install": lambda: sys.exit("src-install is for setup (scaffold) only"),
        "src-trigger-work": lambda: src_trigger_work(a),
    } | (phone if IPHONE else {})
