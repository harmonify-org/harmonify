"""hmfy: the agent's tools. Build, install and drive the HarmonyOS app; look at the source app.

Every phone command takes that phone's lock for its own duration only (the engine's lock files),
so it never runs beside another phone user. Never uses `monkey`; the only phone settings it changes are the agent's src-setting and rotate ones.

  hmfy build                      build the app (./migrated); prints BUILD OK or the errors
  hmfy build wait                 a build still running (BUILD RUNNING): wait for it and print its result
  hmfy install                    sign the last build and install it on the HarmonyOS phone (refused when ./migrated changed since the last BUILD OK)
  hmfy install --as-update        install it with a lower version first, start that once, then install the
                                build over it (what the app does after an update)
  hmfy fresh                      uninstall this app (its data too), then install it again
  hmfy launch                     cold-start the app (clears the log first)
  hmfy stop-app                   stop this app on the HarmonyOS phone (it isn't started again)
  hmfy start [--ability A [--module M]] [--action ACT] [--uri URI] [--string K V] [--int K N] [--bool K true|false]
                                  start this app on the HarmonyOS phone (EntryAbility unless --ability), or bring it
                                  back without a restart; the options give it what another app or a link would
  hmfy ui [--labels]              the HarmonyOS screen as an indented tree (type, text, id, bounds); --labels adds
                                  the app's screen reader settings (accessibilityText, ...; about 0.8 s more)
  hmfy screenshot <file.png>      HarmonyOS screenshot (open it with Read)
  hmfy screenshot --burst <prefix> [launch | tap X Y | longtap X Y | swipe ... | drag ... | back]
                                  8 screenshots ~0.15 s apart right after a launch (a cold start, like
                                  hmfy launch) or one gesture, or from now (12 starting with a launch, tap
                                  or back; E: when its tool returned):
                                  <prefix>-1.jpeg, -2.jpeg, ..., each with its time after the action
  hmfy gestures [--burst PREFIX] "swipe X1 Y1 X2 Y2 [SPEED]; wait 300ms; tap X Y; burst"
                                  steps in one go (tap, longtap, swipe, drag, back, key, fingers, wait <n>ms,
                                  burst; at most 20): each step's time and each screenshot's in ms after the first step
  hmfy tap X Y | hmfy longtap X Y | hmfy swipe X1 Y1 X2 Y2 [SPEED] | hmfy back
  hmfy key NAME...                press keys on the HarmonyOS phone, in turn (at most 20); hmfy key lists the names;
                                also a hmfy gestures step. Volume isn't set back: press the other volume key to undo
  hmfy fingers X1 Y1 X2 Y2 X1 Y1 X2 Y2 [X1 Y1 X2 Y2] [MS]   HarmonyOS phone: 2 or 3 fingers at once, each from
                                its first point to its second, in MS ms (default 500): pinch, two-finger swipe;
                                also a hmfy gestures step; on harmonify's Android emulator a src-gestures step
  hmfy type X Y TEXT              type TEXT into the field at X Y (added at the cursor; a new line is typed as is)
  hmfy rotate 1|3|0               turn the HarmonyOS screen as if the phone were turned: 1 sideways (90°), 3 the
                                other way, 0 upright; prints the rotation read back. harmonify sets it upright and
                                turns the rotation lock on when the run ends (the original: hmfy src-setting system
                                accelerometer_rotation 0, then hmfy src-setting system user_rotation 1|3|0)
  hmfy type X Y --file F          the text of file F (write it first): for text with a double quote
  hmfy drag X1 Y1 X2 Y2 [SPEED]   press, hold, move, release (reorder); SPEED px/s, default 600
                                (swipe SPEED: lower is slower, e.g. 300; default 600)
  hmfy draghold X1 Y1 X2 Y2 [HOLD_MS]   long-press the item at X1 Y1, then move it to X2 Y2 slowly over HOLD_MS
                                (default 3000, at most 5000): a list scrolls while the item is near its edge;
                                also a hmfy gestures step
  hmfy log                        the app's warnings/errors/crash lines since launch, a crashed process's too;
                                after a crash or freeze, its fault log: the reason and the top of the stack
  hmfy trigger-work [NAME]        start the app's scheduled work NAME (a workScheduler extension) now, whatever
                                its interval and conditions, once the app has scheduled it; prints its process's
                                warnings and errors (hmfy log doesn't show them). No NAME: the app's scheduled work
  hmfy type-account user X Y [N]  harmonify types the test account's user name into the field at X Y
  hmfy type-account password X Y [N]  ... its password (HarmonyOS phone); N: which test account (from 1, default 1)
  hmfy list-apps [TEXT]           installed HarmonyOS apps (bundle names), only those containing TEXT if given
  hmfy open-app <bundle>          start an installed HarmonyOS app (e.g. Files, Gallery, Settings) to check something
  hmfy open-uri URI               open a link the way the system does: the HarmonyOS phone picks the app that
                                handles it, as when a user taps it (no file:, content: or datashare: links)
  hmfy src-launch <package>       start the source app on the Android phone
  hmfy src-stop-app               stop the original app on the Android device
  hmfy src-trigger-work [JOB_ID]  run the original's scheduled job now (WorkManager, JobScheduler; on an iPhone a
                                BGTaskScheduler task); no JOB_ID: its jobs
  hmfy src-start [--activity A] [--action ACT] [--uri URI] [--string K V] [--int K N] [--bool K true|false]
                                  the same for the original app on the Android device
  hmfy src-open-uri URI           hmfy open-uri on the Android device (prints the activity that opened it)
  hmfy src-key NAME...            the same as hmfy key on the Android device
  hmfy src-ui | hmfy src-screenshot <file.png> | hmfy src-tap X Y | hmfy src-swipe X1 Y1 X2 Y2 [MS]
  hmfy src-screenshot --burst <prefix> [launch <package> | <one gesture>]   the same screenshots (.png)
  hmfy src-gestures [--burst PREFIX] "<steps>"   hmfy gestures on the Android device (swipe/drag N: MS)
  hmfy src-longtap X Y | hmfy src-drag X1 Y1 X2 Y2 [MS]   (MS: gesture duration)
  hmfy src-draghold X1 Y1 X2 Y2 [HOLD_MS]   on the Android device: long-press the item at X1 Y1, drag it to X2 Y2
                                (e.g. just past a list's edge) and hold it there HOLD_MS (default 3000, at most 5000)
                                before releasing; also a hmfy src-gestures step
  hmfy src-type TEXT (or --file F) | hmfy src-back | hmfy src-install <apk> | hmfy src-device | hmfy src-boot | hmfy src-stop
                                the original app runs on this tool's Android emulator, or on the
                                Android phone harmonify was given for this migration
  hmfy src-fresh                  clear the original app's data and start it (where harmonify can prove the
                                copy is its own; else it says why)
  hmfy src-type-account user [N]  the same on the Android device, into the focused field (tap it first)
  hmfy src-type-account password [N]
  hmfy src-setting system|secure|global KEY VALUE   change an Android setting (VALUE null deletes it)
  hmfy src-setting night yes|no|auto | hmfy src-setting density N|reset   dark mode, display size (dpi)
  hmfy src-setting wifi on|off | hmfy src-setting data on|off   Wi-Fi, mobile data
                                prints the value read back; harmonify sets every change back when the run ends
  hmfy src-settings [system|secure|global] [TEXT]   list the Android settings, only those containing TEXT if given
  hmfy src-log                    iOS: the original's crash in the run's Simulator, its reason and its own code's place
  hmfy src-push <file.json>       iOS: send the original a push notification (APNs JSON written under screenshots/)
  hmfy src-setting location <lat>,<lon> | route <lat>,<lon> <lat>,<lon>... [--speed M] | off
                                iOS: the Simulator's place, or a route it moves along (M m/s, default 1.4)
  hmfy put-file [--replace] <file> [FOLDER]   put a test file you made on the HarmonyOS phone's storage, in
                                Download or FOLDER (up to 64 folder levels below it, as its file picker shows them,
                                e.g. Download/Backups; on HarmonyOS an existing folder, its names without spaces);
                                never over a file there, but with --replace over a file you put or an app's file in
                                a folder made during this run (by hmfy, or in the app's picker one or two levels
                                below the storage); harmonify removes it when the run ends
  hmfy mkdir FOLDER               make FOLDER (as for put-file) on the HarmonyOS phone; harmonify removes each folder
                                it made when the run ends, while it is empty
  hmfy rm-file FOLDER/NAME        delete a test file you put there (refused once an app changed it)
  hmfy get-file FOLDER/NAME       fetch a file an app wrote there (e.g. Download/backup.json) into
                                phone-files/harmonyos/ (prints the local path)
  hmfy src-put-file [--replace] <file> [FOLDER] | hmfy src-mkdir FOLDER | hmfy src-rm-file FOLDER/NAME |
  hmfy src-get-file FOLDER/NAME   the same on the Android device (phone-files/android/)
  hmfy rm-folder FOLDER           delete a folder made during this run (FOLDER one or two levels below the storage,
                                e.g. Download/Backups): for a check of what the app does when its folder is gone.
                                Refused if anything in it is older than the run
  hmfy src-rm-folder FOLDER       the same on the Android device
  hmfy features [open|closed|all] [TEXT]   the feature list: counts, then the rows (about 28,000 bytes at most)
  hmfy feature add "<name>" | hmfy feature rename <id> "<name>"   add a feature, or fix a name
  hmfy feature built <id>[,<id>...]        mark rows built, not checked yet (they stay open)
  hmfy verdict <id>[,<id>...] works | works: better: <why> | "works: native: <Android part> -> <HarmonyOS part>" | differs: <how> | differs: platform: <why> | blocked: <category>: <why> | dropped: <why>
                                close or reopen features (--file F for a text with $ or double quotes)
  hmfy files [DIR] [GLOB]       list files (default: ./source), e.g. hmfy files source '*.kt'
  hmfy grep [-i] REGEX [DIR...] search file contents (default: ./source ./migrated); also the SDK dirs
  hmfy grep --file F [DIR...]   the same with the pattern in file F: for a pattern with a double quote
  hmfy strings [LANGUAGE]       the source's texts in every language vs ./migrated's resources: missing languages,
                                missing texts, placeholder and plural differences, Android syntax or markup left
                                in a text (LANGUAGE, e.g. pt-BR: all of one)
  hmfy resources [KIND]         the colours, images, sizes, fonts and icons the source uses that ./migrated doesn't
                                use yet (KIND: colour, image, size, font or icon)
  hmfy resource map <kind>/<name> <sys.symbol.NAME | app.media.NAME | ...> ["<why>"]   one ./migrated uses under
                                another name (an icon no HarmonyOS symbol shows: your own picture, or the reason)
  hmfy resource close <kind>/<name>[,<kind>/<name>...] "<why>"   close ones the HarmonyOS app can't keep
  hmfy cp SRC DST | hmfy mv A B | hmfy rm PATH   files: copy from ./source or ./migrated into ./migrated; move and
                                           delete inside ./migrated only (folders too)
"""

from __future__ import annotations

import errno
import functools
import os
import sys
from collections.abc import Callable
from pathlib import Path

from harmonify.system import env as _env
from harmonify.system import git as _git

_env.agent_tool()  # first, before anything that starts a program: no API key the AI tool holds reaches one
_git.TOOL = True  # the round's HARMONIFY_GIT_DIR, the Git root harmonify itself found, counts here
# the same bytes on every OS: UTF-8, and \n even where print writes \r\n (Windows)
for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")  # type: ignore[union-attr]

from harmonify.agent import stream  # noqa: E402
from harmonify.system import files as _files  # noqa: E402

from .android import (  # noqa: E402
    SRC_BURST_USAGE, _package, ensure_emulator, src_burst, src_device, src_draghold, src_fresh, src_gestures, src_input,
    src_install, src_launch, src_open_uri, src_screenshot, src_setting, src_settings, src_start, src_stop, src_stop_app,
    src_trigger_work,
    src_type_text, src_ui,
)
from .build import build  # noqa: E402
from .files import files  # noqa: E402
from .harmonyos import (  # noqa: E402
    BURST_USAGE, WRITTEN, _ints, fresh, install, launch, list_apps, log, open_app, open_uri, report, run_gestures,
    rotate, screenshot, screenshot_burst, start, stop_app, trigger_work, type_account, type_text, ui, ui_input,
)
from . import gestures  # noqa: E402
from .phone_files import get_file, mkdir, put_file, rm_file, rm_folder  # noqa: E402
from .verdicts import feature_cmd, features_cmd, log_command, split_ids, verdict_cmd  # noqa: E402
from .search import grep, grep_flags, list_files  # noqa: E402
from .settings import EMULATOR, FORWARDED, IOS, MAILBOX, WORK  # noqa: E402
from .resources import resource_cmd, resources_cmd  # noqa: E402
from .strings import strings_cmd  # noqa: E402


NEWS = "{n} new rows from the feature list; see hmfy features open"


def _grep(a: list[str]) -> None:
    ignore_case, a = grep_flags(a, "hmfy")
    grep([_text(a[:2]), *a[2:]] if a[:1] == ["--file"] else a, ignore_case)


def _text(a: list[str]) -> str:
    """Free text as given, or with `--file F` the text of F, which the agent writes with its edit tool: Windows
    PowerShell 5.1 drops "" and the double quotes inside an argument when it starts a program (about_Parsing). F is
    read as put-file reads, through read_beneath: no link anywhere on the way, so a folder swapped for one after the
    name was checked reads nothing outside (a forwarded command runs outside the sandbox)."""
    if a[:1] != ["--file"]:
        return " ".join(a).replace("\r\n", "\n")
    if len(a) != 2:
        sys.exit("usage: --file FILE (a file in this folder holding the text)")
    p = Path(os.path.abspath(a[1]))
    if WORK not in p.parents or stream(a[1]):
        sys.exit(f"refused: {a[1]} is not inside the work folder {WORK}")
    if (data := _files.read_beneath(WORK, p.relative_to(WORK), 1 << 16, single=True)) is None or b"\0" in data[:8192]:
        sys.exit(f"--file {a[1]}: not a readable text file")
    return data.decode("utf-8-sig", "replace").replace("\r\n", "\n").removesuffix("\n").removesuffix("\r")


def _type(a: list[str]) -> None:
    if len(a) < 3:
        sys.exit("usage: hmfy type X Y TEXT (or --file F)")
    x, y = _ints(a[:2])
    type_text(x, y, _text(a[2:]))


def _one_kind(verb: str, a: list[str], fn: Callable[..., None], label: str) -> None:
    """`hmfy key` / `src-key` (each name a step), `hmfy fingers` and `hmfy draghold` / `src-draghold` (one step) as
    gestures steps, nothing else."""
    steps = gestures.parse("; ".join(f"{verb} {x}" for x in a))
    if any(v != verb for v, _ in steps):
        sys.exit(f"usage: hmfy {label} ...: {verb} steps only (see hmfy)")
    if verb in ("fingers", "draghold") and len(steps) != 1:
        cap = " (HOLD_MS up to 5000, default 3000)" if verb == "draghold" else ""
        sys.exit(f"usage: hmfy {label} ...: one {verb} step only{cap} (see hmfy)")
    fn(None, steps, label=label)


def _keys(a: list[str], fn: Callable[..., None], label: str) -> None:
    """The names with none given, else each key in turn."""
    print(gestures.key_names()) if not a else _one_kind("key", a, fn, label)


def _verdict(a: list[str]) -> None:
    ids, rest = split_ids(a)
    verdict_cmd([*ids, _text(rest)])


def _feature(a: list[str]) -> None:
    n = 2 if a[:1] == ["rename"] else 1
    feature_cmd([*a[:n], _text(a[n:])])


def _screenshot(a: list[str]) -> None:
    if a[:1] == ["--burst"]:
        screenshot_burst(a[1], a[2:]) if len(a) > 1 else sys.exit(BURST_USAGE)
    elif len(a) == 1:
        screenshot(a[0])
    else:
        sys.exit("usage: hmfy screenshot <file.png>\n       " + BURST_USAGE.removeprefix("usage: "))


def _src_screenshot(a: list[str]) -> None:
    if a[:1] == ["--burst"]:
        src_burst(a[1], a[2:]) if len(a) > 1 else sys.exit(SRC_BURST_USAGE)
    elif len(a) == 1:
        src_screenshot(a[0])
    else:
        sys.exit("usage: hmfy src-screenshot <file.png>\n       " + SRC_BURST_USAGE.removeprefix("usage: "))


def forward(argv: list[str]) -> None:
    """A device command under a sandboxed AI tool: harmonify runs it outside the sandbox (the mailbox's `run`
    request) and its output and exit code are this command's."""
    from .harmonyos import GONE, mailbox
    from .settings import MAX_ARGS

    if len(argv) > MAX_ARGS + 1 or any("\0" in a for a in argv):
        sys.exit(f"too many arguments (at most {MAX_ARGS})")
    reply = mailbox({"request": "run", "args": argv}, timeout=1800)
    if reply is None or not isinstance(reply.get("code"), int):
        sys.exit(GONE)
    sys.stdout.write(str(reply.get("out", "")))
    sys.exit(reply["code"])


def main(argv: list[str]) -> None:
    import signal

    from .settings import DEVICE, RECORDS

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so a killed command frees its lock
    if not argv:
        sys.exit(__doc__)
    c, a = argv[0], argv[1:]
    if MAILBOX and not FORWARDED and (c in DEVICE or c in RECORDS):
        forward(argv)
    cmds = {
        "build": lambda: build(a == ["wait"]),
        "install": lambda: install(a),
        "launch": lambda: launch(),
        "fresh": lambda: fresh(),
        "stop-app": lambda: stop_app() if not a else sys.exit("usage: hmfy stop-app"),
        "start": lambda: start(a),
        "ui": lambda: ui(a == ["--labels"]) if a in ([], ["--labels"]) else sys.exit("usage: hmfy ui [--labels]"),
        "screenshot": lambda: _screenshot(a),
        "gestures": lambda: run_gestures(*gestures.command(a)),
        "tap": lambda: ui_input("click", *_ints(a)),
        "longtap": lambda: ui_input("longClick", *_ints(a)),
        "swipe": lambda: ui_input("swipe", *_ints(a)),
        "drag": lambda: ui_input("drag", *_ints(a)),
        "draghold": lambda: _one_kind("draghold", [" ".join(a)], run_gestures, "draghold"),
        "type": lambda: _type(a),
        "back": lambda: ui_input("keyEvent", "Back"),
        "key": lambda: _keys(a, run_gestures, "key"),
        "fingers": lambda: _one_kind("fingers", [" ".join(a)], run_gestures, "fingers"),
        "rotate": lambda: rotate(a),
        "log": lambda: log(),
        "trigger-work": lambda: trigger_work(a),
        "type-account": lambda: type_account("harmonyos", a),
        "src-type-account": lambda: type_account("android", a),
        "list-apps": lambda: list_apps(" ".join(a)),
        "open-app": lambda: open_app(a[0] if a else ""),
        "open-uri": lambda: open_uri(a),
        "src-launch": lambda: src_launch(_package(a[0])),
        "src-ui": lambda: src_ui(),
        "src-screenshot": lambda: _src_screenshot(a),
        "src-gestures": lambda: src_gestures(*gestures.command(a)),
        "src-draghold": lambda: _one_kind("draghold", [" ".join(a)], src_draghold, "src-draghold"),
        "src-tap": lambda: src_input("tap", *_ints(a)),
        "src-swipe": lambda: src_input("swipe", *_ints(a)),
        "src-longtap": lambda: src_input("swipe", *_ints([a[0], a[1], a[0], a[1], "800"])),
        "src-drag": lambda: src_input("draganddrop", *_ints([*a[:4], a[4] if len(a) > 4 else "1500"])),
        "src-type": lambda: src_type_text(_text(a)),
        "src-back": lambda: src_input("keyevent", "4"),
        "src-key": lambda: _keys(a, src_gestures, "src-key"),
        "src-setting": lambda: src_setting(a),
        "src-settings": lambda: src_settings(a),
        "src-install": lambda: src_install(*[x for x in a if x != "--fresh" and not x.startswith("--parts=")][:2],
                                           fresh="--fresh" in a,
                                           parts=next((x[8:] for x in a if x.startswith("--parts=")), "")),
        "src-stop": lambda: src_stop(),
        "src-stop-app": lambda: src_stop_app() if not a else sys.exit("usage: hmfy src-stop-app"),
        "src-trigger-work": lambda: src_trigger_work(a),
        "src-start": lambda: src_start(a),
        "src-open-uri": lambda: src_open_uri(a),
        "src-boot": lambda: ensure_emulator() if EMULATOR else print("a phone is used"),
        "src-device": lambda: src_device(),
        "src-fresh": lambda: src_fresh(),
        "put-file": lambda: put_file("harmonyos", a),
        "src-put-file": lambda: put_file("android", a),
        "get-file": lambda: get_file("harmonyos", a),
        "src-get-file": lambda: get_file("android", a),
        "mkdir": lambda: mkdir("harmonyos", a),
        "src-mkdir": lambda: mkdir("android", a),
        "rm-file": lambda: rm_file("harmonyos", a),
        "src-rm-file": lambda: rm_file("android", a),
        "rm-folder": lambda: rm_folder("harmonyos", a),
        "src-rm-folder": lambda: rm_folder("android", a),
        "features": lambda: features_cmd(a),
        "feature": lambda: _feature(a),
        "verdict": lambda: _verdict(a),
        "files": lambda: list_files(a),
        "grep": lambda: _grep(a),
        "strings": lambda: strings_cmd(a),
        "resources": lambda: resources_cmd(a),
        "resource": lambda: resource_cmd(a),
        "rm": lambda: files("rm", a),
        "cp": lambda: files("cp", a),
        "mv": lambda: files("mv", a),
    }
    if IOS:  # an iOS original: every src-* command is ios.py's, refused there or here, so none reaches adb
        from . import ios

        cmds |= {k: functools.partial(sys.exit, ios.LATER.format(k)) for k in cmds if k.startswith("src-")}
        cmds |= ios.commands(a, _text)
    if c not in cmds:
        sys.exit(__doc__)
    try:
        cmds[c]()
    except SystemExit as e:  # harmonify's answer to a phone problem goes under the command's own error
        news = log_command(c, a, WRITTEN, e.code in (0, None), refused=e.code == gestures.FINGERS_ANDROID)
        if (said := report()) is None and not news:
            raise
        if not isinstance(e.code, int | None):
            print(e.code, file=sys.stderr, flush=True)
        for line in (said, NEWS.format(n=news) if news else None):
            if line:
                print(line, file=sys.stderr)
        sys.exit(e.code if isinstance(e.code, int) else 0 if e.code is None else 1)
    if news := log_command(c, a, WRITTEN, True):
        print(NEWS.format(n=news))
    if (said := report()) is not None:
        print(said)


def _reader_gone(e: OSError) -> bool:
    """A write to an output pipe its reader closed (`hmfy src-ui | Select-Object -First 5`, `| head`). Windows says
    EINVAL, as for other mistakes: then only if the pipe refuses even an empty write."""
    if isinstance(e, BrokenPipeError):
        return True
    if e.errno != errno.EINVAL or sys.platform != "win32":
        return False
    from harmonify.system import win32

    return win32.pipe_closed(sys.stdout.fileno())


def _write_nowhere() -> None:
    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # Python's own flush at exit writes nowhere


class _Stdout:
    """stdout whose reader may stop early: the rest goes nowhere and the command ends with its own code."""

    def __init__(self, out):
        self._out = out

    def __getattr__(self, name):
        return getattr(self._out, name)

    def _try(self, do, *a):
        try:
            return do(*a)
        except OSError as e:
            if not _reader_gone(e):
                raise
            _write_nowhere()

    def write(self, text):
        self._try(self._out.write, text)
        return len(text)

    def flush(self):
        self._try(self._out.flush)


def run() -> None:
    """The `hmfy` command (pyproject's [project.scripts]). A reader that stopped reading has what it wanted: the
    command's own exit code, never a traceback or Python's 120."""
    sys.stdout = _Stdout(sys.stdout)
    main(sys.argv[1:])
    sys.stdout.flush()


if __name__ == "__main__":
    run()
