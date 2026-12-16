"""harmonify's Android emulator for the source app: started in the run's own unit on a free console port (the end of
the unit's name, or on Windows of the run's mutex) and stopped by that run. It counts as ours only while a harmonify
emulator unit is active and its console names our AVD. It runs from the computer's own Android SDK when that has the
emulator and the fixed image, else harmonify's own; its AVD lives in the tool folder, never in the user's ~/.android."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

import psutil

from harmonify import config, masking, system
from harmonify.agent.hmfy.locks import lock
from harmonify.agent.hmfy.settings import AVD, adb_path, boot_lock, sh, src_lock
from harmonify.devices import choice, servers
from harmonify.system import env as system_env
from harmonify.system import files, host, network
from harmonify.toolchain import android_sdk, paths
from harmonify.toolchain.android_sdk import android_home, made_home
from harmonify.system.processes import UNREADABLE, Run, emulator_ports, listening, mine

# adb finds emulators on even console ports 5554-5584; 5582/5584 are left to the engine's capture emulator
PORTS = range(5580, 5552, -2)
IMAGE = Path("system-images/android-36/google_apis", android_sdk.ABI)  # android_sdk.IMAGE's folder
BOOT_SECONDS = 600
# -gpu, in the order tried (the next only when the emulator ends while booting), the same on every system: `auto`, the
# mode Google recommends, then `software`, the one it names for when auto fails; swiftshader_indirect is deprecated
# since emulator 36.4.9 (developer.android.com/studio/run/emulator-acceleration#accel-graphics)
GPU = ("auto", "software")
POLL = 5
# the allowed list (it holds PATH, XDG_RUNTIME_DIR and adb's server port: the emulator runs adb itself)
def _env() -> dict[str, str]:
    return system_env.allowed()


def _adb(*args: str) -> str:
    try:
        # allowed-list environment: if no adb server runs, this call starts the shared one, which outlives the run
        # adb_env: harmonify's own adb's HOME, which is also where its emulator put the console token (_start_env)
        env = _env() | servers.adb_env(prog := adb_path())
        return sh([str(prog), *args], timeout=20, env=env).stdout
    except subprocess.TimeoutExpired:
        return ""


def serial() -> str | None:
    """`emulator-<port>` of the active harmonify emulator (processes.emulator_ports); None if there is none, systemd
    didn't answer, or they disagree."""
    ports = {p for p in emulator_ports(True) or [] if p}
    return f"emulator-{ports.pop()}" if len(ports) == 1 else None


def _avd_name(device: str) -> str:
    """The AVD the console on that serial's port names ("" when none answers)."""
    return (_adb("-s", device, "emu", "avd", "name").splitlines() or [""])[0].strip()


def _named_ours(device: str) -> bool:
    return _avd_name(device) == AVD


def _boot_completed(device: str) -> bool:
    return _adb("-s", device, "shell", "getprop", "sys.boot_completed").strip() == "1"


SHOT_DONE, INPUT_DONE = "harmonify-shot-done", "harmonify-input-done"


def check(device: str) -> str:
    """"" when the booted emulator takes a screenshot (a PNG) and one input (an unknown key, which changes nothing);
    else what failed, in the device's own words."""
    shot = "/data/local/tmp/harmonify-check.png"
    out = _adb("-s", device, "shell", f'screencap -p {shot} 2>&1 && [ "$(head -c 4 {shot} | tail -c 3)" = PNG ] && '
               f"echo {SHOT_DONE}; rm -f {shot}; input keyevent 0 2>&1 && echo {INPUT_DONE}")
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    said = [line for line in lines if line not in (SHOT_DONE, INPUT_DONE)]
    if SHOT_DONE not in lines:
        return f"it took no screenshot ({(said or ['no answer'])[0][:200]})"
    if INPUT_DONE not in lines:
        return f"it took no input ({(said or ['no answer'])[-1][:200]})"
    return ""


# Android's waits before an "isn't responding" window (input 5 s, broadcasts 10 s, services 20 s) are multiplied by
# ro.hw_timeout_multiplier, AOSP's setting for slow devices; on a busy computer the emulator is one. -prop sets
# only qemu.* properties and a setprop after boot comes too late, so it goes in /data/local.prop, which a debuggable
# image (google_apis) reads at boot. Written as root, then the emulator starts again: never handed on with adb as root.
WAITS = "5"
LOCAL_PROP, WROTE, HAD, SHELL_UID = "/data/local.prop", "harmonify-wrote", "harmonify-had", "2000"


def _lengthen_waits(device: str, log: Callable[[str], None]) -> bool:
    """True when the booted emulator must start again: WAITS was written (or was there unread), or adb may still be
    root. False when it has WAITS already, or when it couldn't be written and adb is the shell user (logged: the run
    goes on with Android's usual waits)."""
    if _adb("-s", device, "shell", "getprop", "ro.hw_timeout_multiplier").strip() == WAITS:
        return False
    line = f"ro.hw_timeout_multiplier={WAITS}"
    answered = _adb("-s", device, "root").strip()  # "" (timed out): adbd may still turn root after
    _adb("-s", device, "wait-for-device")
    out = _adb("-s", device, "shell", f"if grep -qx {line} {LOCAL_PROP} 2>/dev/null; then echo {HAD}; else "
                                      f"(echo {line} > {LOCAL_PROP} && chmod 644 {LOCAL_PROP} && sync && echo {WROTE}) 2>&1; fi")
    if WROTE in out:
        log(f"Android's waits before an \"isn't responding\" window set {WAITS} times longer: starting the emulator "
            "again to read them")
        return True
    if HAD in out:  # written by a start whose answer was lost, or this image doesn't read it: one start again per call
        log(f"Android's waits before an \"isn't responding\" window were set {WAITS} times longer but not read: "
            "starting the emulator again")
        return True
    log(f"Android's waits before an \"isn't responding\" window were not lengthened "
        f"({(out.strip().splitlines() or ['no answer'])[0][:200]})")
    return not answered or _adb("-s", device, "shell", "id", "-u").strip() != SHELL_UID


def running_ours() -> bool:
    return bool((device := serial()) and _named_ours(device))


def booted() -> str | None:
    """The serial of ours (a harmonify unit runs it and its console names our AVD) once booted, else None. Asked in
    harmonify's own process only (the relay's `source-device`): the agent's commands can't look at the units."""
    device = serial()
    return device if device and _named_ours(device) and _boot_completed(device) else None


def _on_port(port: int) -> bool:
    """Something (any user's) listens on that console port or its adb port. Not `adb devices`: it still lists an
    emulator for seconds after it exited."""
    return bool(listening({port, port + 1}))


def _own_listener(port: int) -> bool:
    """This OS user's process listens on the console port (another user's emulator with console auth turned off
    would answer our AVD name too; psutil names no PID for another user's socket)."""
    for _, pid in listening({port}):
        if pid:
            try:
                return mine(psutil.Process(pid))
            except psutil.Error:
                return False
    return False


def _free_port() -> int:
    for port in PORTS:
        if not _on_port(port):
            return port
    raise config.ConfigError(f"no free Android emulator port ({PORTS[-1]}-{PORTS[0]}): close an Android emulator")


def _avd_pids() -> list[int]:
    """This user's processes whose arguments run our AVD (the launcher or its qemu child). Only looked at, never
    killed: a command line is no proof of identity."""
    found = []
    for p in psutil.process_iter():
        with contextlib.suppress(*UNREADABLE):
            args = p.cmdline()
            if (f"@{AVD}" in args or any(a == "-avd" and b == AVD for a, b in zip(args, args[1:]))) and mine(p):
                found.append(p.pid)
    return found


def _stop_stray(log: Callable[[str], None], stop: threading.Event) -> None:
    """Stops our AVD's emulator when harmonify isn't running it (started by hand, or by an older build): the AVD
    runs only once. Fails closed: only after emulator_ports said, twice, that no harmonify emulator is loaded (None,
    systemd not answering, counts as one)."""
    if emulator_ports() != []:
        return
    for device in re.findall(r"^(emulator-\d+)\s", _adb("devices"), re.M):
        port = int(device.split("-")[1])
        if not (_named_ours(device) and _own_listener(port)):
            continue
        if emulator_ports() != []:
            return
        _adb("-s", device, "emu", "kill")
        end = time.monotonic() + 30
        while (still := _on_port(port) or bool(_avd_pids())) and time.monotonic() < end:  # gone, AVD lock freed
            if stop.wait(0.5):
                raise SystemExit("stopping")
        log(f"{'could not stop' if still else 'stopped'} harmonify's Android emulator that was running outside "
            f"harmonify ({device})")


def _stray_hint() -> str:
    """Names this user's process running our AVD outside harmonify, if any: adb can't see one on a port outside
    5554-5584. Only when emulator_ports lists no harmonify emulator, else the process may be another run's."""
    pids = _avd_pids() if emulator_ports() == [] else []
    return f"; harmonify's emulator is already running outside harmonify (process {pids[0]}): close it" if pids else ""


def emulator_sdk() -> Path:
    """The computer's own Android SDK when it has the emulator and exactly the fixed image (used, never changed),
    else harmonify's own."""
    return android_sdk.user_sdk() if android_sdk.user_has_emulator() else android_sdk.own_sdk()  # type: ignore[return-value]


def avd_home() -> Path:
    return android_home() / ".android" / "avd"


def _write(path: Path, text: str) -> None:
    files.atomic_write(path, text.encode(), mode=0o600, prefix=f".{path.name}-")


def create() -> None:
    """harmonify's AVD in the tool folder, written by hand (avdmanager needs a full SDK layout), each file through a
    temp file and a rename, the `.ini` that names it last. One made from another image is refused, never rewritten:
    its data from another Android version may not boot. The image path is written with `/` and compared with either
    separator: an AVD made on Windows (by harmonify or the emulator) may name it with `\\`."""
    rel = IMAGE.as_posix()
    avd_dir = avd_home() / f"{AVD}.avd"
    if (avd_dir / "config.ini").is_file():
        lines = (avd_dir / "config.ini").read_text(encoding="utf-8", errors="replace").splitlines()
        sysdir = next((l.partition("=")[2].strip() for l in lines if l.startswith("image.sysdir.1=")), "")
        if sysdir.replace("\\", "/").rstrip("/") != rel:
            raise config.ConfigError(f"the {AVD} emulator was made from another Android image ({sysdir or 'none'}); "
                                     f"delete {avd_dir} and {avd_dir.parent / f'{AVD}.ini'} so harmonify makes it "
                                     f"again")
    else:
        made_home()  # the tool folder, android-home and its .android: private before anything goes in them
        for folder in (avd_home(), avd_dir):  # harmonify's own (Windows makes one of those private)
            config.private_dir(folder, own=True)
        _write(avd_dir / "config.ini", "\n".join([
        f"AvdId={AVD}", f"avd.ini.displayname={AVD}", f"abi.type={android_sdk.ABI}",
        f"hw.cpu.arch={'arm64' if android_sdk.ABI == 'arm64-v8a' else 'x86_64'}",
        "hw.cpu.ncore=2", "hw.ramSize=2048", "vm.heapSize=256", "disk.dataPartition.size=6G",
        f"image.sysdir.1={rel}/", "tag.id=google_apis", "tag.display=Google APIs",
        "hw.lcd.width=1080", "hw.lcd.height=2400", "hw.lcd.density=420", "hw.keyboard=yes",
        "hw.gpu.enabled=yes", f"hw.gpu.mode={GPU[0]}", "hw.audioInput=no",
        "hw.audioOutput=no", ""]))
    _write(avd_dir.parent / f"{AVD}.ini", f"avd.ini.encoding=UTF-8\npath={avd_dir}\ntarget={IMAGE.parts[1]}\n")


def _log_fd(work: Path) -> int:
    """<work>/.harmonify/emulator.log for appending, through files.open_own (the agent writes in the work folder)."""
    return files.open_own(work, ".harmonify/emulator.log", append=True)


def image_revision() -> str | None:
    """The fixed image's revision in the SDK the emulator runs from; None when neither SDK has the emulator set (its
    platform-tools included: the emulator refuses an SDK root without them)."""
    sdk = emulator_sdk()
    if not all(android_sdk.has(sdk, p) for p in android_sdk.EMULATOR_SDK):
        return None
    return android_sdk.revision(sdk, android_sdk.IMAGE)


def _start_env(sdk: Path) -> dict[str, str]:
    """Every emulator start's environment: the allowed list, the SDK it runs from, the AVD in the tool folder.
    Its home (the adb key it hands the guest, the console token) is the serving adb's: android-home when that is
    harmonify's own adb with its own HOME (Linux), else the user's, so the guest trusts the adb that serves."""
    # the guest's proxy only through the emulator's own http_proxy: with the login, which the emulator answers the
    # proxy with (never on its command line; its log is masked)
    env = {k: v for k, v in _env().items() if k.upper() not in network.PROXY_VARS} | network.emulator_env() | {
        "JAVA_HOME": str(config.java_home()), "ANDROID_SDK_ROOT": str(sdk), "ANDROID_HOME": str(sdk),
        "ANDROID_AVD_HOME": str(avd_home())}
    if home := servers.adb_env(adb_path()).get("HOME"):
        env |= {"HOME": home, "ANDROID_EMULATOR_HOME": str(Path(home) / ".android")}
    return env


def _start(run: Run, log: Callable[[str], None], port: int, gpu: str = GPU[0]) -> None:
    sdk = emulator_sdk()
    if image_revision() is None:  # the migration's start downloads it; a run can't
        raise config.ConfigError(f"the Android emulator or its system image android-36 google_apis {android_sdk.ABI} "
                                 "isn't installed: start the migration again so harmonify downloads it")
    create()
    log(f"Android image android-36 google_apis {android_sdk.ABI} revision {android_sdk.revision(sdk, android_sdk.IMAGE)}, "
        f"emulator {android_sdk.revision(sdk, 'emulator')}, from {sdk}, -gpu {gpu}")
    out = os.fdopen(_log_fd(run.work), "ab")
    try:
        p = run.start("emulator", [str(paths.emulator(sdk)), "-avd", AVD, "-port", str(port),
                                   "-no-window", "-no-audio", "-no-boot-anim", "-gpu", gpu,
                                   "-no-snapshot-save"],
                      tag=str(port), env=_start_env(sdk), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
    except BaseException:
        out.close()
        raise
    assert p.stdout is not None
    threading.Thread(target=_copy_masked, args=(p.stdout, out), daemon=True, name="emulator-log").start()


def _copy_masked(pipe: IO[bytes], out: IO[bytes]) -> None:
    """The emulator's output into its log through the active mask, as every other log (its environment holds the
    proxy login). Ends at EOF (the emulator ended); a write error never stops the draining."""
    with pipe, out:
        for line in pipe:
            try:
                out.write(masking.active().line(line))
                out.flush()
            except (OSError, ValueError):
                pass


CIM = ("$f = (Get-CimInstance Win32_OptionalFeature -Filter \"Name='HypervisorPlatform'\").InstallState; "
       "$p = @(Get-CimInstance Win32_Processor)[0].VirtualizationFirmwareEnabled; "
       "$h = (Get-CimInstance Win32_ComputerSystem).HypervisorPresent; \"$f $p $h\"")


def _accel_check(program: Path) -> str | None:
    """The installed emulator's own answer: "whpx" or "aehd" when usable on Windows, "hvf" on macOS (its status line
    0, then the Hypervisor.Framework line), "" when it says not, None when it couldn't run (or timed out)."""
    try:
        out = subprocess.run([str(program), "-accel-check"], stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    if sys.platform == "darwin":
        lines = [line.strip() for line in out.splitlines()]
        return "hvf" if "0" in lines and any(line.startswith("Hypervisor.Framework") for line in lines) else ""
    if "usable" not in out or "not usable" in out:
        return ""
    return "aehd" if "AEHD" in out else "whpx"


def _cim() -> tuple[str | None, str]:
    """Windows without the emulator: the Windows Hypervisor Platform feature and the firmware's virtualisation, from
    CIM. HypervisorPresent: Hyper-V already runs, which hides the firmware flag."""
    try:
        out = subprocess.run([host.powershell(), "-NoProfile", "-NonInteractive", "-Command", CIM],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=15).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return None, "unknown"
    if len(out) != 3 or out[1] not in ("True", "False") or out[2] not in ("True", "False"):
        return None, "unknown"
    feature, firmware = out[0] == "1", "True" in out[1:]
    if not firmware:
        return None, "firmware"
    return ("whpx", "") if feature else (None, "feature")


def accel() -> tuple[str | None, str]:
    """How the emulator can be accelerated here: ("kvm" | "whpx" | "aehd", "") or (None, why): "linux"
    (/dev/kvm), "feature" or "firmware" (the Windows step that is missing), "emulator" (the installed emulator says no
    and Windows names no missing step), "unknown" (Windows couldn't say; checked again once the emulator is
    downloaded), "macos" (no kern.hv_support, or the installed emulator says no: a Mac in a virtual machine, say)."""
    if sys.platform == "darwin":  # the kernel's kern.hv_support first: in a virtual machine the emulator's check can
        # say yes without it (GitHub's M1 runner) and its boot then fails; then the emulator's own answer once downloaded
        if host._run("/usr/sbin/sysctl", "-n", "kern.hv_support").strip() != "1":
            return None, "macos"
        program = None
        with contextlib.suppress(config.ConfigError):
            program = paths.emulator(emulator_sdk())
        if program is not None and program.is_file() and _accel_check(program) == "":
            return None, "macos"
        return "hvf", ""
    if sys.platform != "win32":
        return ("kvm", "") if host.kvm_usable() else (None, "linux")
    try:
        program = paths.emulator(emulator_sdk())
    except config.ConfigError:  # a tool folder breaking a rule: doctor's folders check says so
        program = None
    how = _accel_check(program) if program is not None and program.is_file() else None
    if how:
        return how, ""
    if how == "":  # the emulator says no: CIM only names the missing step, never overrules it
        why = _cim()[1]
        return None, why if why in ("feature", "firmware") else "emulator"
    return _cim()


def ensure(run: Run, log: Callable[[str], None], stop: threading.Event | None = None) -> str:
    """Our emulator booted: started in `run` if none runs; returns its serial. SystemExit("stopping") when `stop` is
    set meanwhile. Started here, it must take a screenshot and an input (check); each GPU mode is a candidate of
    devices.choice, the next tried when one ends while booting or fails the check (GPU's order)."""
    with lock(boot_lock(), "emulator boot", wait=900, stop=stop):
        where = run.work / ".harmonify/emulator.log"
        waiter = stop or threading.Event()
        end = time.monotonic() + BOOT_SECONDS

        def started(gpu: str) -> str:
            nonlocal end
            port: int | None = None  # the one we started (its unit may not be listed yet)
            lengthened: bool | None = None  # whether this call started it again; once per call, never repeated
            while True:
                if waiter.is_set():
                    raise SystemExit("stopping")
                if port is not None and not run.running("emulator"):  # ended while booting, not stopped on purpose
                    log(f"the Android emulator ended while starting with -gpu {gpu}")
                    raise choice.Unfit(f"it stopped while starting; see {where}" + _stray_hint())
                if port is None and not running_ours():  # none, or another run's that its run stopped meanwhile
                    _stop_stray(log, waiter)
                    port = _free_port()
                    _start(run, log, port, gpu)
                device = f"emulator-{port}" if port is not None else serial()
                # the name too: an emulator that took the port in the instant before ours bound it shares it
                name = _avd_name(device) if device else ""
                if port is not None and re.fullmatch(r"[\w.-]+", name) and name != AVD:  # an AVD name, not "KO: …"
                    raise config.ConfigError(f"another Android emulator ({name}) took port {port} as ours started; "
                                             f"start the migration again")
                # after a start again, the stopped one still listed is never taken for another run's: it was root
                if name == AVD and device and _boot_completed(device) and not (port is None and lengthened):
                    if port is None:  # another run's, booted: that run checked it
                        return device
                    if why := check(device):  # booted, yet it can't show or take input
                        log(f"the Android emulator booted with -gpu {gpu} but {why}")
                        run.stop("emulator", grace=30)
                        raise choice.Unfit(f"it started, but {why}; see {where}")
                    if lengthened is None:
                        lengthened = _lengthen_waits(device, log)
                        if lengthened:  # a fresh start, with its own time to boot
                            run.stop("emulator", grace=30)
                            port, end = None, time.monotonic() + BOOT_SECONDS
                            continue
                    log(f"the Android emulator booted with -gpu {gpu}")
                    _set_back(device)  # started here: what the agent changed on it in a run that crashed is set back
                    return device
                if time.monotonic() >= end:
                    raise config.ConfigError(f"the Android emulator did not start in 10 minutes; see {where}")
                if system.wait(waiter, POLL):
                    raise SystemExit("stopping")

        return choice.first_started(GPU, started, lambda gpu: f"the Android emulator with -gpu {gpu}", tries=len(GPU),
                                    next_on=(choice.Unfit,))


def _set_back(device: str) -> None:
    """The agent's setting changes on the emulator set back (hmfy src-setting) and its test files removed (hmfy
    src-put-file): later runs reuse it."""
    from harmonify.devices import phone_state, put_records  # not at import: phone_state imports this module
    from harmonify.devices.matching import Device

    phone_state.restore_all([Device("android", device, "device", AVD)])
    put_records.clean_up([Device("android", device, "device", AVD)])


def stop(run: Run) -> bool:
    """Stops the emulator `run` started (never another's); whether there was one."""
    with lock(boot_lock(), "emulator stop", wait=30):
        if not run.running("emulator"):
            return False
        if device := serial():
            try:  # under the device's lock: never beside an agent's src-setting reading or recording the same key
                with lock(src_lock("emulator"), "emulator set-back", wait=30):
                    _set_back(device)
            except SystemExit:  # BUSY: set back at its next boot instead
                pass
        run.stop("emulator", grace=30)  # the emulator itself allows 20 s for a clean shutdown (a fresh install is kept)
        return True
