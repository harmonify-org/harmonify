"""Timed gesture sequences and screenshot bursts, one phone shell line per call; a `fingers` step on harmonify's
Android emulator adds one line that reads the screen, then goes through the emulator's console. The AI's text never
reaches a shell: every step is matched whole by a fixed pattern of whole numbers (or a key name from a fixed table),
and only those numbers or the table's codes are written into the line."""

from __future__ import annotations

import math
import re
import shlex
import sys
from collections.abc import Callable

Step = tuple[str, tuple[int, ...]]

BURST = 8  # 8 frames ~0.15 s apart (captures started every 0.12 s, overlapping): ~1.3 s after the action
# an instant action right before the burst runs beside it: 4 more frames for the tool's start (uitest ~480 ms)
BESIDE, LATE = ("tap", "back", "launch"), 4
MAX_FRAMES = BURST + LATE
BURST_DIR = "/data/local/tmp/hmfy_burst"  # cleared by the next burst
MAX_STEPS = 20
USAGE = ('usage: hmfy gestures [--burst PREFIX] "STEP; STEP; ..."   (hmfy src-gestures: the same on the original)\n'
         "  steps: tap X Y | longtap X Y | swipe X1 Y1 X2 Y2 [N] | drag X1 Y1 X2 Y2 [N] | back | wait <n>ms (up to "
         "10000)\n         | key NAME (hmfy key lists them) | draghold X1 Y1 X2 Y2 [HOLD_MS]\n"
         "         | fingers X1 Y1 X2 Y2 X1 Y1 X2 Y2 [X1 Y1 X2 Y2] [MS] (HarmonyOS and harmonify's Android emulator: 2 or 3 fingers, MS 1-15000, "
         "default 500)\n         | burst (8 screenshots, the last step only; with --burst and no burst step, after the last step;\n"
         "           12 after a tap, back or launch, which then runs beside them: E marks when its tool returned)\n"
         f"  N: speed in px/s on HarmonyOS, duration in ms on Android; at most {MAX_STEPS} steps")
_N = r"([0-9]{1,6})"
GRAMMAR = {
    "tap": rf"tap {_N} {_N}",
    "longtap": rf"longtap {_N} {_N}",
    "swipe": rf"swipe {_N} {_N} {_N} {_N}(?: {_N})?",
    "drag": rf"drag {_N} {_N} {_N} {_N}(?: {_N})?",
    "draghold": rf"draghold {_N} {_N} {_N} {_N}(?: {_N})?",
    "back": r"back",
    "wait": rf"wait {_N}ms",
    "burst": r"burst",
    "launch": r"launch",
    "key": r"key ([a-z-]{1,20})",
    "fingers": r"fingers((?: [0-9]{1,6}){8,13})",
}
# (name, HarmonyOS `uitest uiInput keyEvent` word or None, Android `input keyevent` code); no Power, no combos
KEYS: tuple[tuple[str, str | None, int], ...] = (
    ("up", "2012", 19), ("down", "2013", 20), ("left", "2014", 21), ("right", "2015", 22), ("center", "2016", 23),
    ("enter", "2054", 66), ("tab", "2049", 61), ("escape", "2070", 111), ("backspace", "2055", 67),
    ("delete", "2071", 112), ("home", "Home", 3), ("recents", None, 187),  # HarmonyOS: 2210 does nothing
    ("volume-up", "16", 24), ("volume-down", "17", 25),
)
FINGERS_ANDROID = ("hmfy can't make a two-finger gesture on an Android device other than harmonify's emulator: judge "
                   "the original's side from its source code; the row is not blocked for that")
FINGER_MOVE_MS = 20  # one `adb emu` call each: a call takes about 13 ms
SYN_REPORT = "EV_SYN:0:0"  # the emulator console has no name for it
SCREEN_LINE = "wm size; dumpsys display | grep -m1 mCurrentOrientation; getevent -lp"  # read once per gesture
Screen = tuple[int, int, int, int, int]  # upright width and height, touch range's x and y maximum, rotation 0-3
# Android: a start with the launcher's intent, so a later start with it resumes the task (state kept)
LAUNCH_INTENT = ("-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER")
SPEED = 600  # px/s: hmfy swipe's and drag's default on HarmonyOS (uitest's)


def parse(text: str) -> list[Step]:
    """The steps of `text` (split on `;`); anything else exits with the usage."""
    steps: list[Step] = []
    for part in text.split(";"):
        part = " ".join(part.split())
        verb = part.partition(" ")[0]
        m = re.fullmatch(GRAMMAR[verb], part) if verb in GRAMMAR else None
        if not m:
            sys.exit(f"not a step: {part!r}\n{USAGE}")
        if verb == "key":
            names = [k[0] for k in KEYS]
            if m[1] not in names:
                sys.exit(f"refused: not a key: {m[1]} (hmfy key lists them)")
            steps.append((verb, (names.index(m[1]),)))
            continue
        a = tuple(int(g) for g in (m[1].split() if verb == "fingers" else m.groups()) if g is not None)
        steps.append((verb, (*a, 3000) if verb == "draghold" and len(a) == 4
                      else (*a, 500) if verb == "fingers" and len(a) in (8, 12) else a))
    verbs = [v for v, _ in steps]
    # a burst runs to its end before the next step: one after it would see nothing of what follows
    if len(steps) > MAX_STEPS or "burst" in verbs[:-1] or any(
            v == "wait" and not 0 < a[0] <= 10000 or v == "draghold" and a[4] > 5000
            or v == "fingers" and (len(a) not in (9, 13) or not 1 <= a[-1] <= 15000) for v, a in steps):
        sys.exit(USAGE)
    if "launch" in verbs and (verbs[0] != "launch" or set(verbs[1:]) - {"burst"}):
        sys.exit("launch is only a burst's single action: launch; burst\n" + USAGE)
    return steps


def key_names() -> str:
    """The key names, one line (hmfy key with no name)."""
    return " ".join(n + (" (Android only)" if hm is None else "") for n, hm, _ in KEYS)


def with_burst(steps: list[Step], prefix: str | None) -> list[Step]:
    """`steps` with the burst `--burst PREFIX` asks for (after the last step when none is written)."""
    has = any(v == "burst" for v, _ in steps)
    if has and not prefix:
        sys.exit("a burst step needs --burst PREFIX (the screenshots' names)\n" + USAGE)
    steps = steps if has or not prefix else [*steps, ("burst", ())]
    if steps[0][0] == "launch" and len(steps) == 1:
        sys.exit("launch is only a burst's single action: launch; burst\n" + USAGE)
    return steps


def command(a: list[str]) -> tuple[str | None, list[Step]]:
    """`[--burst PREFIX] "<steps>"` (the steps may also come as separate words)."""
    prefix = None
    if a[:1] == ["--burst"]:
        if len(a) < 2:
            sys.exit(USAGE)
        prefix, a = a[1], a[2:]
    if not a:
        sys.exit(USAGE)
    return prefix, with_burst(parse(" ".join(a)), prefix)


def one_gesture(action: list[str], usage: str) -> list[Step]:
    """`screenshot --burst`'s action (none, `launch` or one gesture) as steps ending in the burst."""
    steps = parse(" ".join(action)) if action else []
    if len(steps) > 1 or steps and steps[0][0] in ("wait", "burst"):
        sys.exit(usage)
    return [*steps, ("burst", ())]


def _beside(steps: list[Step]) -> bool:
    """The step before the (last) burst is a tap, back or launch: it runs in the background as the burst starts."""
    return len(steps) > 1 and steps[-1][0] == "burst" and steps[-2][0] in BESIDE


def frame_count(steps: list[Step]) -> int:
    return BURST + LATE if _beside(steps) else BURST


def _line(steps: list[Step], shot: str, act: Callable[..., tuple[str, str]]) -> str:
    """The shell line: `S<k> <ns>` before step k (after a launch's stop: its time is the start's); a burst starts
    each capture `shot` in the background every 0.12 s after a `T<i> <ns>` line, then waits for them all. An
    action run beside the burst prints `E<k> <ns>` when its tool returns; the burst's `wait` waits for it too."""
    frames = " ".join(map(str, range(1, frame_count(steps) + 1)))
    parts = [f"rm -rf {BURST_DIR}", f"mkdir {BURST_DIR}"] if any(v == "burst" for v, _ in steps) else []
    for k, (verb, a) in enumerate(steps, 1):
        pre, cmd = ("", f'for i in {frames}; do echo "T$i $(date +%s%N)"; {shot} & sleep 0.12; done; wait') \
            if verb == "burst" else ("", f"sleep {a[0] / 1000:g}") if verb == "wait" else act(verb, *a)
        if k == len(steps) - 1 and _beside(steps):
            cmd = f'({cmd}; echo "E{k} $(date +%s%N)") &'
        parts += [*([pre] if pre else []), f'echo "S{k} $(date +%s%N)"', cmd]
    return "".join(x + (" " if x.endswith("&") else "; ") for x in parts).removesuffix("; ")  # `x &; y` is no sh


def harmonyos_line(steps: list[Step], bundle: str) -> str:
    def act(verb: str, *a: int) -> tuple[str, str]:
        xy = " ".join(map(str, a))
        if verb == "launch":
            b = shlex.quote(bundle)
            return f"aa force-stop {b}; hilog -r", f"aa start -a EntryAbility -b {b}"
        if verb == "key":
            if (word := KEYS[a[0]][1]) is None:
                sys.exit("refused: the HarmonyOS phone has no Recents key command: swipe up from the bottom edge as a "
                         "user does")
            return "", f"uitest uiInput keyEvent {word}"
        if verb == "fingers":  # uinput's multi-finger move: 2 or 3 start/end pairs, then the time in ms
            return "", f"uinput -T -m {xy}"
        if verb == "draghold":  # uinput can't keep a dragged item still: each -m starts a new touch, so -d then -m
            # never picks the item up. Instead a 0.8 s long press, then the move stretched over HOLD_MS (-g needs
            # at least 500): a List scrolls while the item crawls near its edge (checked on a phone)
            x1, y1, x2, y2, hold = a
            return "", f"uinput -T -g {x1} {y1} {x2} {y2} 800 {800 + max(hold, 500)}"
        if verb == "swipe":  # uinput's smooth time: ~230 ms tool start against uitest's ~480
            speed = a[4] if len(a) > 4 else SPEED
            ms = round(math.dist(a[:2], a[2:4]) / max(speed, 1) * 1000)
            return "", f"uinput -T -m {' '.join(map(str, a[:4]))} {min(max(ms, 1), 15000)}"
        word = {"tap": "click", "longtap": "longClick", "drag": "drag", "back": "keyEvent Back"}[verb]
        return "", f"uitest uiInput {word} {xy}".rstrip()

    return _line(steps, f"snapshot_display -f {BURST_DIR}/$i.jpeg >/dev/null", act)


def android_line(steps: list[Step], package: str) -> str:
    """`package`: the app's launcher activity (`pkg/activity`) when a step is `launch`."""
    def act(verb: str, *a: int) -> tuple[str, str]:
        if verb == "key":
            return "", f"input keyevent {KEYS[a[0]][2]}"
        if verb == "fingers":  # the shell can't write the touchscreen (sendevent denied)
            sys.exit(FINGERS_ANDROID)
        if verb == "draghold":  # press 0.7 s, move along the line in steps of at most 100 px, hold, release
            x1, y1, x2, y2, hold = a
            n = max(1, min(30, math.ceil(math.dist((x1, y1), (x2, y2)) / 100)))
            moves = [f"input motionevent MOVE {round(x1 + (x2 - x1) * i / n)} {round(y1 + (y2 - y1) * i / n)}"
                     for i in range(1, n + 1)]
            return "", "; ".join([f"input motionevent DOWN {x1} {y1}", "sleep 0.7", *moves, f"sleep {hold / 1000:g}",
                                  f"input motionevent UP {x2} {y2}"])
        # N (ms) capped as uinput's on HarmonyOS: the host's timeout allows 16 s a step
        xy = " ".join(map(str, [*a[:4], *(min(max(n, 1), 15000) for n in a[4:])]))
        if verb == "launch":
            if not re.fullmatch(r"[A-Za-z0-9_.]+/[A-Za-z0-9_.$]+", package):
                sys.exit("launch needs the app's package: hmfy src-screenshot --burst PREFIX launch <package>")
            return f"am force-stop {package.partition('/')[0]}", f"am start {' '.join(LAUNCH_INTENT)} -n {shlex.quote(package)}"
        return "", {"tap": f"input tap {xy}", "longtap": f"input swipe {xy} {xy} 800", "swipe": f"input swipe {xy}",
                    "drag": f"input draganddrop {xy}" + ("" if len(a) > 4 else " 1500"),
                    "back": "input keyevent 4"}[verb]

    return _line(steps, f"screencap -p {BURST_DIR}/$i.png >/dev/null", act)


def emulator_screen(out: str) -> Screen:
    """SCREEN_LINE's output: the screen's upright size, the touch range and the rotation."""
    from harmonify.devices.phone_state import wm_size

    size = wm_size("\n".join(l for l in out.splitlines() if " size: " in l))
    rotation = re.search(r"mCurrentOrientation=([0-3])\b", out)
    touch = re.search(r"ABS_MT_POSITION_X\s*:.*?max (\d+).*?ABS_MT_POSITION_Y\s*:.*?max (\d+)", out, re.S)
    if not size or not rotation or not touch:
        sys.exit("can't read the emulator's screen size, rotation or touch range")
    return (*size, int(touch[1]), int(touch[2]), int(rotation[1]))


def emulator_fingers(a: tuple[int, ...], screen: Screen) -> list[list[str]]:
    """A `fingers` step's `adb emu event send` calls: fingers down, one call per move, fingers up. The points are on
    the screen as it shows (turned or not), as in a screenshot; the touch screen's range is the upright one."""
    width, height, x_max, y_max, rotation = screen

    def at(finger: tuple[int, ...], part: float) -> list[str]:
        x1, y1, x2, y2 = finger
        x, y = x1 + (x2 - x1) * part, y1 + (y2 - y1) * part
        ux, uy = ((x, y), (width - y, x), (width - x, height - y), (y, height - x))[rotation]  # Android's turn undone
        return [f"EV_ABS:ABS_MT_POSITION_X:{min(max(round(ux * (x_max + 1) / width), 0), x_max)}",
                f"EV_ABS:ABS_MT_POSITION_Y:{min(max(round(uy * (y_max + 1) / height), 0), y_max)}"]

    fingers = [(i, a[i * 4:i * 4 + 4]) for i in range(len(a) // 4)]
    moves = max(1, a[-1] // FINGER_MOVE_MS)
    down = [e for i, f in fingers for e in (f"EV_ABS:ABS_MT_SLOT:{i}", f"EV_ABS:ABS_MT_TRACKING_ID:{i + 1}", *at(f, 0),
                                            "EV_ABS:ABS_MT_PRESSURE:512")]
    up = [e for i, _ in fingers for e in (f"EV_ABS:ABS_MT_SLOT:{i}", "EV_ABS:ABS_MT_TRACKING_ID:-1")]
    return [[*down, "EV_KEY:BTN_TOUCH:1", SYN_REPORT],
            *([e for i, f in fingers for e in (f"EV_ABS:ABS_MT_SLOT:{i}", *at(f, k / moves))] + [SYN_REPORT]
              for k in range(1, moves + 1)),
            [*up, "EV_KEY:BTN_TOUCH:0", SYN_REPORT]]


def times(out: str) -> dict[str, int]:
    """{"S1": 0, "S2": 312, "E1": 480, "T1": ...}: ms after the first step started, from a line's output."""
    t = {m[1]: int(m[2]) for m in re.finditer(r"^([STE]\d+) (\d+)$", out, re.M)}
    return {k: (ns - t["S1"]) // 1_000_000 for k, ns in t.items()} if "S1" in t else {}


def show(out: str, steps: list[Step], frames: dict[int, str]) -> None:
    """The tools' own output, each step's start and each frame kept, with its time after the first step."""
    at = times(out)
    print("\n".join(l for l in out.splitlines() if not re.fullmatch(r"[STE]\d+ \d+", l)).strip())
    for k, (verb, a) in enumerate(steps, 1):
        if verb != "burst" and f"S{k}" in at:
            said = KEYS[a[0]][0] if verb == "key" else " ".join(map(str, a))
            print(f"S{k} +{at[f'S{k}']} ms  {verb} {said}".rstrip() + ("ms" if verb == "wait" else ""))
        if f"E{k}" in at:  # the frames after this time come after the tool returned
            print(f"E{k} +{at[f'E{k}']} ms  {verb} returned")
    for i, p in frames.items():
        print(f"{p}  +{at[f'T{i}']} ms" if f"T{i}" in at else p)
