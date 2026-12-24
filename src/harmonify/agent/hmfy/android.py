"""The source app on this tool's Android emulator or a real Android phone."""

from __future__ import annotations

import itertools
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

from harmonify import config
from harmonify.agent import capped
from harmonify.devices.servers import adb_env

from . import gestures, shell_text, starts
from .gestures import LAUNCH_INTENT
from .harmonyos import _ask, put, remove, save_frames, symptoms, tree_lines
from .locks import lock
from .search import _inside
from .settings import (
    AVD, CHECK_SOURCE, EMULATOR, EMULATOR_DOWN, OUT, SOURCE_PACKAGE, SRC_SERIAL, adb_path, sh, src_lock,
)


SRC_BURST_USAGE = ("usage: hmfy src-screenshot --burst <prefix> [launch <package> | tap X Y | longtap X Y"
                   " | swipe X1 Y1 X2 Y2 [MS] | drag X1 Y1 X2 Y2 [MS] | back]")
_device = ""  # the emulator's serial once this command has it booted (one command never stops it)


def _serial() -> str:
    """The source device's adb serial; the emulator started first when it is the source."""
    global _device
    if not EMULATOR:
        return SRC_SERIAL
    if not _device:
        _device = ensure_emulator()
    return _device


def runner() -> Callable[..., str]:
    """adb on the source device, its serial, program and environment found once (finding the program's server walks
    the computer's connections: longer than a finger's 20 ms move)."""
    device = _serial()
    prog = str(adb_path())
    env = os.environ | adb_env(Path(prog))

    def run(*args: str, timeout: float = 60) -> str:
        r = sh([prog, "-s", device, *args], timeout=timeout, env=env)
        return r.stdout + r.stderr
    return run


def adb(*args: str, timeout: float = 60) -> str:
    return runner()(*args, timeout=timeout)


def ensure_emulator() -> str:
    """The booted emulator's adb serial. harmonify's run says which it is and starts it on request (in its own run,
    so it ends with the run): this command never looks at harmonify's processes itself, which the AI tool's
    environment may not allow (Codex's commands have no session bus for systemd)."""
    ok, text = _ask("source-device")
    if ok:
        return config.check_serial(text)  # never `-s ""` or an option in adb's place
    if text != EMULATOR_DOWN:  # no run to ask, or harmonify's error
        sys.exit(text)
    print("starting the Android emulator (a first start can take a few minutes)…", flush=True)
    ok, text = _ask("emulator")
    if not ok:
        sys.exit(text)
    print(text, flush=True)
    ok, text = _ask("source-device")
    return config.check_serial(text) if ok else sys.exit(text)


def src_device() -> None:
    if not EMULATOR:
        print("phone " + SRC_SERIAL)
        return
    ok, text = _ask("source-device")
    if not ok and text != EMULATOR_DOWN:
        sys.exit(text)
    print(f"emulator ({config.check_serial(text) if ok else 'not running'})")


def src_fresh() -> None:
    """harmonify clears the original app's data and starts it, only where it can prove the copy is its own."""
    ok, text = _ask("src-fresh")
    print(text)
    if not ok:
        sys.exit(1)


def src_stop() -> None:
    if not EMULATOR:
        print("a phone is used, nothing to stop")
        return
    ok, text = _ask("emulator-stop")
    print(text)
    if not ok:
        sys.exit(1)


def _package(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.]+", name):
        sys.exit(f"not a package name: {name}")
    return name


LAUNCHERS = ("shell", "cmd", "package", "query-activities", "--brief", "-a", "android.intent.action.MAIN", "-c",
             "android.intent.category.LAUNCHER")  # + the package: its launcher activities


def launcher_in(out: str, pkg: str) -> str:
    """`pkg`'s launcher activity (`pkg/activity`) in LAUNCHERS' output; "" when there is none."""
    acts = [l.strip() for l in out.splitlines() if l.strip().startswith(pkg + "/")]
    # a debug build can add a second launcher (LeakCanary): take the app's own
    own = [a for a in acts if "leakcanary" not in a.lower()]
    return (own or acts or [""])[0]


def _launcher(pkg: str) -> str:
    """`pkg`'s launcher activity (`pkg/activity`)."""
    if not (act := launcher_in(adb(*LAUNCHERS, pkg), pkg)):
        sys.exit(f"{pkg}: no launcher activity (is it installed? see `pm list packages`)")
    return act


def crash_lines(log: str, pkg: str, most: int = 6) -> list[str]:
    """The last crash of `pkg` in `logcat -b crash` output: a Java crash's FATAL EXCEPTION, exception and Caused by
    lines, or a native crash's (debuggerd's `>>> pkg <<<`) pid, signal and abort lines; each cut to 300 characters,
    `most` lines at most."""
    lines = log.splitlines()
    for i in reversed(range(len(lines))):
        java = re.search(rf"\bProcess: {re.escape(pkg)}(:\S+)?, PID", lines[i])
        if (java or re.search(rf">>> {re.escape(pkg)}(:\S+)? <<<", lines[i])) and len(f := lines[i].split()) > 2:
            msgs = [x.partition(": ")[2].strip() for x in lines[max(i - 1, 0):] if x.split()[2:3] == [f[2]]]
            keep = [x for j, x in enumerate(msgs) if x.startswith(("FATAL EXCEPTION", "Caused by:"))
                    or j and msgs[j - 1].startswith("Process:")] if java else [
                    x for x in msgs if x.startswith(("pid:", "signal ", "Abort message:"))]
            return [x[:300] for x in keep[:most]]
    return []


def closed_after_start(adb: Callable[..., str], pkg: str) -> str:
    """Called right after `pkg` was started, its crash log cleared before (`logcat -b crash -c`): "" when it runs 2 s
    later; else the fact and its last crash's lines. Running: pidof names it (an adb or shell error is no proof it
    closed); else, with no crash of it logged, a process named `pkg` or `pkg:...` (an android:process the app or its
    activity sets; a `pkg:svc` alive beside a crashed main process is no proof). `ps -A -o NAME`, then the old toolbox
    `ps` too: Android 7's takes `-A -o NAME` as a name filter and prints only the header."""
    time.sleep(2)
    if adb("shell", "pidof", pkg).strip():
        return ""
    crash = crash_lines(adb("logcat", "-b", "crash", "-d"), pkg)
    if not crash and any(n == pkg or n.startswith(pkg + ":")
                         for n in adb("shell", "ps -A -o NAME 2>/dev/null; ps").split()):
        return ""
    return "\n".join([f"{pkg} closed right after it started: no process of it 2 s after the start",
                      *(crash or ["no crash of it in the crash log"])])


def opened_by(out: str) -> str:
    """The activity (`pkg/activity`) `am start -W` names in its `Activity:` line; "" without one."""
    return next((l.split(":", 1)[1].strip() for l in out.splitlines() if l.startswith("Activity:")), "")


RESUMED = re.compile(r"ResumedActivity\s*[:=]\s*ActivityRecord\{\S+ u\d+ (\S+/\S+)")  # Android 10's and 12+'s forms


def resumed_activity() -> str:
    """The activity in front (`pkg/activity`), for an am answer without an `Activity:` line (a task brought to the
    front); "" when dumpsys names none."""
    return m[1] if (m := RESUMED.search(adb("shell", "dumpsys activity activities"))) else ""


def is_chooser(activity: str) -> bool:
    """The system's choose-an-app dialog: AOSP's `ResolverActivity` / `ChooserActivity`, or a maker's own
    (`com.huawei.android.internal.app/.HwResolverActivity`)."""
    return activity.endswith(("ResolverActivity", "ChooserActivity"))


NOT_STARTED = "the start failed (am didn't answer Status: ok or timeout)"


def am_start(line: str, pkg: str, *, only_pkg: bool = True) -> tuple[str, str]:
    """Runs the `am start -W ...` shell line with the crash log cleared first and prints am's answer (the caller holds
    the lock). Returns (the activity in front, the problem, "" when none). Only am's own result decides: an "Error" in
    a link or an activity's name is no failure, a dropped connection is no success, and `Status: timeout` (am stopped
    waiting for a slow first frame) goes on to the crash check. `only_pkg`: the start names `pkg`, so `pkg` must run 2 s
    later whatever am names in front (a dialog of `pkg`, or the launcher after a crash). Else the system picks the app:
    `pkg` must run only if it is in front, and any crash of it is a problem."""
    adb("logcat", "-b", "crash", "-c")
    print(out := adb("shell", line).strip())
    # am's own lines follow the intent it echoes, whose link Android prints decoded (a %0A in it is a line break)
    tail = out.rpartition("}")[2]
    result = {l.strip() for l in tail.splitlines()}
    if not {"Status: ok", "Status: timeout"} & result:
        return "", NOT_STARTED
    # after a timeout am may name an app that isn't in front
    opener = (opened_by(tail) if "Status: ok" in result else "") or resumed_activity()
    if only_pkg or opener.split("/")[0] == pkg:
        return opener, closed_after_start(adb, pkg)
    time.sleep(2)
    crash = crash_lines(adb("logcat", "-b", "crash", "-d"), pkg)
    return opener, "\n".join([f"{pkg} crashed after the start", *crash]) if crash else ""


def _start_failed(cmd: str, pkg: str, problem: str) -> None:
    """Exits with am's own answer already printed, or, when `pkg` started and then closed, with why."""
    print(problem)
    sys.exit(1 if problem == NOT_STARTED else f"{cmd} failed: {pkg} isn't running, so the screen doesn't show it")


def src_launch(pkg: str) -> None:
    act = _launcher(pkg)
    with lock(src_lock(), "src-launch"):
        adb("shell", "am", "force-stop", pkg)
        _, problem = am_start(f"am start -W {' '.join(LAUNCH_INTENT)} -n {shlex.quote(act)}", pkg)
    if problem:
        _start_failed("src-launch", pkg, problem)


def source_package() -> str:
    """The original app's package harmonify installed on this source device this run."""
    if not re.fullmatch(r"[A-Za-z0-9_.]+", SOURCE_PACKAGE):
        sys.exit("refused: this migration's original app isn't installed on the Android device this run: "
                 + CHECK_SOURCE)
    return SOURCE_PACKAGE


def src_stop_app() -> None:
    pkg = source_package()
    with lock(src_lock(), "src-stop-app"):
        print(adb("shell", "am", "force-stop", pkg).strip() or f"stopped {pkg}")


_AGO = re.compile(r"-(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+)s)?(?:(\d+)ms)?$")


def jobs(dump: str, pkg: str) -> list[tuple[str, str]]:
    """(id, service) of each of `pkg`'s scheduled jobs in `dumpsys jobscheduler`: WorkManager's work, and the app's own.
    A job in a namespace (WorkManager 2.10+ on Android 14+: androidx.work.systemjobscheduler) has the id NAMESPACE:N."""
    return [(f"{ns}:{n}" if ns else n, service) for ns, n, service in re.findall(
        rf"^  JOB (?:#|([\w.]+):)u\d+a\d+/(-?\d+): \S+ (?:@[^@\s]+@)?{re.escape(pkg)}/(\S+)$", dump, re.M)]


def job_started(dump: str, pkg: str, job: str, within: float) -> bool:
    """Whether the job history shows `pkg`'s job `job` (jobs' id) starting in the last `within` seconds."""
    for ago, n, ns in re.findall(rf"^\s+(-\S+) +START(?:-P)?: #u\d+a\d+/(-?\d+) (?:@([^@\s]+)@)?{re.escape(pkg)}/",
                                 dump, re.M):
        if (f"{ns}:{n}" if ns else n) == job and (m := _AGO.match(ago)):
            d, h, mi, s, ms = (int(x or 0) for x in m.groups())
            if ((d * 24 + h) * 60 + mi) * 60 + s + ms / 1000 <= within:
                return True
    return False


SRC_TRIGGER_USAGE = "usage: hmfy src-trigger-work [JOB_ID]"
WORK_MANAGER = "androidx.work.impl.background.systemjob.SystemJobService"


def src_trigger_work(a: list[str]) -> None:
    """The original's scheduled job (WorkManager's or its own JobScheduler job) run now, whatever its constraints."""
    pkg = source_package()
    with lock(src_lock(), "src-trigger-work"):
        found = dict(jobs(adb("shell", "dumpsys", "jobscheduler", pkg), pkg))
        if not a:
            print("\n".join(f"job {j}: {service}" for j, service in found.items())
                  + "\nstart one now: hmfy src-trigger-work JOB_ID" if found else
                  f"no scheduled jobs for {pkg}: use the app until it schedules one"
                  " (hmfy src-stop-app and a fresh install remove them)")
            return
        if len(a) != 1 or a[0] not in found:
            sys.exit(SRC_TRIGGER_USAGE + "\n" + (f"its jobs: {', '.join(found)}" if found else
                                                 f"no scheduled jobs for {pkg}"))
        ns, _, n = a[0].rpartition(":")
        t0 = time.monotonic()
        said = adb("shell", "cmd", "jobscheduler", "run", "-f", *(("-n", ns) if ns else ()), pkg, n).strip()
        while time.monotonic() - t0 < 10:
            time.sleep(1)
            if job_started(adb("shell", "dumpsys", "jobscheduler", pkg), pkg, a[0], time.monotonic() - t0 + 1):
                print(f"started job {a[0]} of {pkg}; check what it did in the original (its data, its notifications)"
                      + ("\nWorkManager runs a periodic work at most once per interval: a start before it is due ends"
                         " at once without running it. If nothing changed, compare against the code"
                         if found[a[0]].endswith(WORK_MANAGER) else ""))
                return
    sys.exit(f"didn't start job {a[0]} within 10 s ({said})")


def src_start(a: list[str]) -> None:
    """The original started with the options, or brought back with the launcher's intent (no options but extras)."""
    pkg = source_package()
    s = starts.parse(a, "android")
    launcher = "" if s.component or s.action or s.uri is not None else _launcher(pkg)
    line = starts.android_line(s, pkg, launcher)
    with lock(src_lock(), "src-start"):
        _, problem = am_start(line, pkg)
    if problem:
        _start_failed("src-start", pkg, problem)


def src_open_uri(a: list[str]) -> None:
    """A link opened the way the system does on the Android device: it picks the app, or asks which; am names the
    activity that opened it. Only while the original is installed: else the link reaches some other app."""
    pkg = source_package()
    line = starts.open_uri_line(starts.parse_uri(a, "android"), "android")
    with lock(src_lock(), "src-open-uri"):
        opener, problem = am_start(line, pkg, only_pkg=False)
    if problem:
        print(problem)
        sys.exit(f"src-open-uri failed: the link didn't open, or {pkg} isn't running after it")
    in_front = opener.split("/")[0]
    if not opener or in_front == pkg:
        return
    if is_chooser(opener):
        print("a choose-an-app dialog is open: pick the original app with Just once (never Always)")
    else:
        print(f"{in_front} is in front, not the original app ({pkg}); it may be a dialog of the original (a permission "
              "question): look at the screen")


def src_ui() -> None:
    with lock(src_lock(), "src-ui"):
        for _ in range(3):  # a just-booted or busy screen can fail a dump; try again
            adb("shell", "rm -f /sdcard/hm_src_ui.xml; uiautomator dump /sdcard/hm_src_ui.xml")
            xml = adb("exec-out", "cat", "/sdcard/hm_src_ui.xml")
            if "<hierarchy" in xml:
                break
            time.sleep(3)
    try:
        root = ET.fromstring(xml[xml.find("<?xml"):] if "<?xml" in xml else xml)
    except ET.ParseError:
        sys.exit("source ui dump failed:\n" + xml[:500])
    # View.setSelected passes `selected` down to every child: only the node it was set on prints it
    passed_down = {c for p in root.iter() if p.get("selected") == "true" for c in p}

    def parts(n: ET.Element) -> tuple[list[str], str, list[ET.Element]]:
        a = n.attrib
        bits = [a.get("class", "").split(".")[-1]]
        for k in ("text", "resource-id", "content-desc"):
            if a.get(k):
                bits.append(f'{k}="{a[k][:80]}"')
        for k in ("clickable", "checked", "selected", "scrollable"):
            if a.get(k) == "true" and not (k == "selected" and n in passed_down):
                bits.append(k)
        return bits, a.get("bounds", ""), list(n)

    print(capped(tree_lines(root, parts)))


def src_screenshot(path: str) -> None:
    _inside(path, OUT)
    device = _serial()
    with lock(src_lock(), "src-screenshot"):
        r = subprocess.run([str(prog := adb_path()), "-s", device, "exec-out", "screencap", "-p"],
                           capture_output=True, timeout=60, env=os.environ | adb_env(prog))
    if r.returncode != 0 or not r.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        remove(path)  # as on the HarmonyOS side: no earlier picture left under this name
        symptoms.add("android")
        sys.exit("screenshot of the original app failed: the device returned no picture (is the screen on?)")
    print(put(path, r.stdout))


def _is_png(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(8) == b"\x89PNG\r\n\x1a\n"
    except OSError:
        return False


def _emulator_fingers(run: Callable[..., str], calls: list[list[str]], ms: int) -> None:
    """A `fingers` step's calls through the emulator's console (the shell can't write the touch screen), on time."""
    start, each = time.monotonic(), ms / 1000 / (len(calls) - 2)
    try:
        for k, call in enumerate(calls[:-1]):
            time.sleep(max(0, start + k * each - time.monotonic()))
            if "OK" not in (out := run("emu", "event", "send", *call)):
                sys.exit(f"the emulator refused the touch: {out.strip()}")
    finally:  # never a finger left down
        run("emu", "event", "send", *calls[-1])


_TIME = re.compile(r"^([STE])(\d+) (\d+)$", re.M)


def src_gestures(prefix: str | None, steps: list[gestures.Step], component: str = "",
                 label: str = "src-gestures") -> None:
    """As run_gestures, on the Android device; `component`: the launcher activity a `launch` step starts. On
    harmonify's emulator a `fingers` step goes through its console between the shell lines of the other steps, all
    under one lock; the steps are numbered and timed across the whole gesture."""
    for i in range(1, gestures.MAX_FRAMES + 1) if prefix else ():
        _inside(f"{prefix}-{i}.png", OUT)
    parts = [(f, list(p)) for f, p in itertools.groupby(steps, lambda s: EMULATOR and s[0] == "fingers")]
    lines = [None if f else gestures.android_line(p, component) for f, p in parts]  # a refusal before the device
    with tempfile.TemporaryDirectory(prefix="hmfy-burst-") as pulled:  # private: adb never writes into work/
        with lock(src_lock(), label):
            run, screen, out, k = runner(), None, [], 0
            for (_, part), line in zip(parts, lines):
                if line is None:
                    screen = screen or gestures.emulator_screen(run("shell", gestures.SCREEN_LINE))
                    for _, a in part:
                        k += 1
                        out.append(f"S{k} {time.time_ns()}")
                        _emulator_fingers(run, gestures.emulator_fingers(a, screen), a[-1])
                    continue
                sent = time.time_ns()
                said = run("shell", line, timeout=120 + sum(30 if v == "draghold" else 16 for v, _ in part))
                # the phone's times moved to the computer's clock, its first step at the call (within adb's start)
                first = int(m[3]) if (m := _TIME.search(said)) and m[1] == "S" else sent
                out.append(_TIME.sub(lambda m: f"{m[1]}{int(m[2]) + (k if m[1] != 'T' else 0)} "
                                               f"{int(m[3]) - first + sent}", said))
                k += len(part)
            if prefix:
                run("pull", gestures.BURST_DIR, pulled)
        frames = save_frames(pulled, prefix, "png", _is_png) if prefix else {}
    out_text = "\n".join(out)
    gestures.show(out_text, steps, frames)
    if "INJECT_EVENTS" in out_text or "SecurityException" in out_text or prefix and not frames:
        symptoms.add("android")
    if prefix and not frames:
        sys.exit("no screenshots taken")


def src_draghold(_: None, steps: list[gestures.Step], label: str) -> None:
    """One draghold step: long-press at X1 Y1, drag to X2 Y2, hold HOLD_MS there, release (a list's edge scroll)."""
    src_gestures(None, steps, label=label)
    _, (_, _, x2, y2, hold) = steps[0]
    # the adb shell can't see what the app did: this text says how to tell, never what happened
    print(f"held {hold} ms at {x2} {y2}, then released. This command can't see whether anything moved: compare a "
          "screenshot or hmfy src-ui from before and after. Rows from beyond the edge in view mean the list "
          "scrolled; the item in a new place means it was dragged. If the captures look the same, whether a drag "
          "started is unknown.")


def src_burst(prefix: str, action: list[str]) -> None:
    """`src-screenshot --burst`: after `launch <package>` (a cold start) or one gesture."""
    if action[:1] == ["launch"]:
        if len(action) != 2:
            sys.exit(SRC_BURST_USAGE)
        src_gestures(prefix, [("launch", ()), ("burst", ())], _launcher(_package(action[1])), "src-screenshot")
    else:
        src_gestures(prefix, gestures.one_gesture(action, SRC_BURST_USAGE), label="src-screenshot")


def src_install(apk: str, replace: str = "", fresh: bool = False, parts: str = "") -> None:
    """harmonify's install of the original app (installed over the one there), with the APKs in a split set's `parts`
    folder as one app.
    `replace`: its app ID, which harmonify may replace (its emulator, or the user said yes): one with another signature
    or a newer version is uninstalled first, its data with it. `fresh` (a confirmed migration phone): `replace` is
    uninstalled first whatever is there, its data with it. Exits 1 unless the install itself printed Success."""
    if os.environ.get("HARMONIFY_SETUP") != "1":  # harmonify's own install of the original app only: never the agent
        sys.exit("src-install is for setup (scaffold) only")
    valid = bool(re.fullmatch(r"[A-Za-z0-9_.]+", replace))
    if fresh and not valid:
        sys.exit("src-install --fresh needs the app ID")
    apk = str(Path(apk).resolve())
    names: list[str] = []
    if parts:  # by name in their own folder: a set's hundreds fit Windows' 32,767-character command line
        os.chdir(parts)
        names = sorted(n for n in os.listdir(".") if n.endswith(".apk"))
    # every part, whatever processor it is for: Android installs the native code of the best one the device runs
    install = ("install-multiple", "-r", apk, *names) if names else ("install", "-r", apk)
    with lock(src_lock(), "src-install"):
        if fresh:  # whatever it says: an app that isn't there is fine
            print("uninstall: " + " / ".join(adb("uninstall", replace, timeout=120).split()[-20:]))
        out = adb(*install, timeout=600)
        if replace and valid and any(
                code in out for code in ("INSTALL_FAILED_UPDATE_INCOMPATIBLE", "INSTALL_FAILED_VERSION_DOWNGRADE")):
            # prefixed: the uninstall's own "Success" never reads as the install's
            print("uninstall: " + " / ".join(adb("uninstall", replace, timeout=120).split()[-20:]))
            out = adb(*install, timeout=600)
        print(out.strip()[-500:])
    if "Success" not in [line.strip() for line in out.splitlines()]:  # the install itself didn't say it worked
        sys.exit(1)


def src_input(*args: str) -> None:
    with lock(src_lock(), "src-input"):
        print(out := adb("shell", "input", *args).strip())
        time.sleep(1)
    if "INJECT_EVENTS" in out or "SecurityException" in out:  # a maker's switch, or a lock screen in front
        symptoms.add("android")


def src_type_lines(text: str) -> list[str]:
    """One phone line per chunk of each line of `text` (`input text` reads `%s` as a space), with an Enter
    (`input keyevent 66`) between lines put before the next chunk; exits `refused: ...` on a text it can't type."""
    if any(not (" " <= ch <= "~" or ch == "\n") for ch in text):
        sys.exit("refused: the Android device's input command types ASCII only: tap the on-screen keyboard's keys "
                 "with hmfy src-tap")
    if "%s" in text:
        sys.exit("refused: a literal %s can't be typed on the Android device (input text reads it as a space)")
    lines: list[str] = []
    enters = ""
    for i, line in enumerate(text.split("\n")):
        if i:
            enters += "input keyevent 66; "
            if len(enters) > 2000:  # a run of empty lines: its Enters on their own line, so no line outgrows the budget
                lines.append(enters.removesuffix("; "))
                enters = ""
        # chunked before spaces become %s, at half the budget: no %s is ever cut in two, and each stays in budget
        for piece in shell_text.chunks(line, shell_text.BUDGET // 2):
            lines.append(f'{enters}{shell_text.text_var("t", piece.replace(" ", "%s"))}; input text "$t"')
            enters = ""
    if enters:
        lines.append(enters.removesuffix("; "))
    return lines


def src_type_text(text: str) -> None:
    lines = src_type_lines(text)
    with lock(src_lock(), "src-input"):
        for line in lines:
            print(out := adb("shell", line).strip())
            if "INJECT_EVENTS" in out or "SecurityException" in out:  # a maker's switch, or a lock screen in front
                symptoms.add("android")
                break
        time.sleep(1)


SETTING_USAGE = ("usage: hmfy src-setting system|secure|global KEY VALUE   (VALUE null deletes the key)\n"
                 "       hmfy src-setting night yes|no|auto\n"
                 "       hmfy src-setting density N|reset\n"
                 "       hmfy src-setting wifi on|off | hmfy src-setting data on|off")


def src_setting(a: list[str]) -> None:
    """A setting changed on the Android device; harmonify sets it back when the run ends (phone_state.change)."""
    from harmonify.devices import phone_state
    from harmonify.devices.matching import Device

    if len(a) == 3 and a[0] in phone_state.NAMESPACES:
        setting, value = f"{a[0]}/{a[1]}", a[2]
    elif len(a) == 2 and a[0] in phone_state.FORMS:
        setting, value = a
    else:
        sys.exit(SETTING_USAGE)
    if why := phone_state.refused(setting, value) or phone_state.out_of_range(setting, value):  # before any device
        sys.exit(f"refused: {why}")
    device = Device("android", _serial(), "device", AVD if EMULATOR else "")
    with lock(src_lock(), "src-setting"):
        ok, text = phone_state.change(device, setting, value)
    print(text) if ok else sys.exit(text)


def src_settings(a: list[str]) -> None:
    """`settings list` of one namespace or all three, only the lines containing FILTER (any case) if given."""
    from harmonify.devices.phone_state import NAMESPACES

    namespaces = [a.pop(0)] if a and a[0] in NAMESPACES else list(NAMESPACES)
    text = " ".join(a).lower()
    lines = []
    with lock(src_lock(), "src-settings"):
        for namespace in namespaces:
            lines += [f"{namespace} {line}" for line in adb("shell", "settings", "list", namespace).splitlines()
                      if line.strip() and text in line.lower()]
    print(capped(lines, "more: add a filter"))
