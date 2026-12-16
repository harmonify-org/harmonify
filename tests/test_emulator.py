import subprocess
import sys
from types import SimpleNamespace

import pytest

from harmonify.devices import emulator

REAL_CIM = emulator._cim  # conftest stands in for it everywhere else


def test_booted_names_only_our_unit(monkeypatch):
    monkeypatch.setattr(emulator, "_avd_name", lambda device: emulator.AVD if device == "emulator-5578" else "")
    monkeypatch.setattr(emulator, "_boot_completed", lambda device: True)
    monkeypatch.setattr(emulator, "emulator_ports", lambda active=False: [5578])
    assert emulator.booted() == "emulator-5578"
    monkeypatch.setattr(emulator, "emulator_ports", lambda active=False: [])  # no harmonify unit: not ours
    assert emulator.booted() is None
    monkeypatch.setattr(emulator, "emulator_ports", lambda active=False: None)  # systemd didn't answer: not ours either
    assert emulator.serial() is None


@pytest.mark.posix
def test_ports_come_from_the_unit_names(monkeypatch):
    """The console port is the end of the unit's name; a unit named without one still counts as loaded (0)."""
    import subprocess

    from harmonify.system import processes

    monkeypatch.setattr(sys, "platform", "linux")  # systemd's units (macOS: the ports' locks, test_macrun)
    units = "harmonifyab12cd34_0123456789ab_01234567-emulator2-5578.scope loaded active running x\n" \
            "harmonifyab12cd34_0123456789ab_01234567-emulator1.scope loaded inactive dead x\n"
    monkeypatch.setattr(processes, "_call", lambda argv: subprocess.CompletedProcess(argv, 0, units, ""))
    assert processes.emulator_ports() == [5578, 0]


class FakeRun:
    def __init__(self, work, alive=True):
        self.work, self.alive, self.ports = work, alive, []

    def running(self, name):
        return self.alive


def test_ensure_starts_one_when_the_owner_stopped_its_own(tmp_path, monkeypatch):
    ours = iter([True, True, False])  # another run's emulator, booting, then stopped by its run
    run = FakeRun(tmp_path)
    monkeypatch.setattr(emulator, "POLL", 0.01)
    monkeypatch.setattr(emulator, "running_ours", lambda: next(ours))
    monkeypatch.setattr(emulator, "serial", lambda: "emulator-5580")
    monkeypatch.setattr(emulator, "_stop_stray", lambda log, stop: None)
    monkeypatch.setattr(emulator, "_on_port", lambda port: False)
    monkeypatch.setattr(emulator, "_avd_name", lambda device: emulator.AVD)
    monkeypatch.setattr(emulator, "_boot_completed", lambda device: bool(run.ports))
    monkeypatch.setattr(emulator, "_start", lambda run, log, port, gpu: run.ports.append(port))
    emulator.ensure(run, print)
    assert run.ports == [5580]


def test_a_gpu_mode_that_ends_the_boot_falls_back_to_the_next(tmp_path, monkeypatch):
    """The next documented -gpu mode only when the emulator ends while booting with the first."""
    run = FakeRun(tmp_path)
    modes = []
    monkeypatch.setattr(emulator, "POLL", 0.01)
    monkeypatch.setattr(emulator, "running_ours", lambda: False)
    monkeypatch.setattr(emulator, "_stop_stray", lambda log, stop: None)
    monkeypatch.setattr(emulator, "_free_port", lambda: 5580)
    monkeypatch.setattr(emulator, "_avd_name", lambda device: emulator.AVD)
    monkeypatch.setattr(emulator, "_boot_completed", lambda device: modes == ["auto", "software"])
    monkeypatch.setattr(emulator, "_set_back", lambda device: None)
    monkeypatch.setattr(run, "running", lambda name: modes[-1] != "auto")  # auto ends at once
    monkeypatch.setattr(emulator, "_start", lambda run, log, port, gpu: modes.append(gpu))
    logged = []
    assert emulator.ensure(run, logged.append) == "emulator-5580"
    assert modes == ["auto", "software"] and logged[-1] == "the Android emulator booted with -gpu software"


def _listening(monkeypatch, ports):  # another user's listeners on `ports`
    monkeypatch.setattr(emulator, "listening", lambda asked: [(p, None) for p in ports if p in asked])


def test_another_emulator_on_the_port_never_blocks_ours(tmp_path, monkeypatch):
    from harmonify import config

    run = FakeRun(tmp_path)
    monkeypatch.setattr(emulator, "POLL", 0.01)
    monkeypatch.setattr(emulator, "running_ours", lambda: False)
    monkeypatch.setattr(emulator, "_stop_stray", lambda log, stop: None)
    monkeypatch.setattr(emulator, "_boot_completed", lambda device: device == f"emulator-{run.ports[-1]}")
    monkeypatch.setattr(emulator, "_avd_name", lambda device: emulator.AVD)
    monkeypatch.setattr(emulator, "_start", lambda run, log, port, gpu: run.ports.append(port))
    _listening(monkeypatch, [5581])  # e.g. the old tool's emulator on 5580
    emulator.ensure(run, print)
    assert run.ports == [5578]
    _listening(monkeypatch, range(5554, 5582))
    with pytest.raises(config.ConfigError, match="no free Android emulator port"):
        emulator.ensure(FakeRun(tmp_path), print)


def test_boot_wait_needs_our_avd_on_the_port(tmp_path, monkeypatch):
    # something that took the port first shares it with ours: its "booted" must never count as ours
    from harmonify import config

    run = FakeRun(tmp_path)
    monkeypatch.setattr(emulator, "POLL", 0.01)
    monkeypatch.setattr(emulator, "BOOT_SECONDS", 0.2)
    monkeypatch.setattr(emulator, "running_ours", lambda: False)
    monkeypatch.setattr(emulator, "_stop_stray", lambda log, stop: None)
    monkeypatch.setattr(emulator, "_boot_completed", lambda device: True)
    monkeypatch.setattr(emulator, "_start", lambda run, log, port, gpu: run.ports.append(port))
    _listening(monkeypatch, [])
    monkeypatch.setattr(emulator, "_avd_name", lambda device: "")  # no console yet: keep waiting
    with pytest.raises(config.ConfigError, match="did not start"):
        emulator.ensure(run, print)
    monkeypatch.setattr(emulator, "_avd_name", lambda device: "Pixel_8")  # another emulator answers: at once
    with pytest.raises(config.ConfigError, match=r"another Android emulator \(Pixel_8\) took port"):
        emulator.ensure(FakeRun(tmp_path), print)


def test_stray_of_our_avd_is_stopped_only_when_systemd_says_no_unit(monkeypatch):
    import subprocess
    import threading

    from harmonify.system import processes

    calls = []
    monkeypatch.setattr(emulator, "_adb", lambda *a: calls.append(a) or (
        "List of devices attached\nemulator-5580\tdevice\nemulator-5554\tdevice\n" if a == ("devices",) else ""))
    monkeypatch.setattr(emulator, "_named_ours", lambda device: device == "emulator-5580")
    monkeypatch.setattr(emulator, "_avd_pids", lambda: [])
    _listening(monkeypatch, [])
    unit = "harmonifyab12cd34_0123456789ab_01234567-emulator1.scope    loaded active running x\n"
    for answer in (None,  # systemctl hung or couldn't start
                   lambda argv: subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus"),
                   lambda argv: subprocess.CompletedProcess(argv, 0, unit, "")):  # a harmonify emulator unit is loaded
        monkeypatch.setattr(processes, "_call", answer or (lambda argv: None))
        calls.clear()
        emulator._stop_stray(print, threading.Event())
        assert not any("kill" in c for c in calls)
    monkeypatch.setattr(processes, "_call", lambda argv: subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(emulator, "_own_listener", lambda port: False)  # another OS user's emulator
    emulator._stop_stray(print, threading.Event())
    assert not any("kill" in c for c in calls)
    monkeypatch.setattr(emulator, "_own_listener", lambda port: True)
    emulator._stop_stray(print, threading.Event())
    assert ("-s", "emulator-5580", "emu", "kill") in calls
    assert ("-s", "emulator-5554", "emu", "kill") not in calls  # another AVD: never


def test_our_avd_is_found_past_a_process_that_cant_be_read(monkeypatch):
    """A process that exits while its arguments are read (psutil 7.2.2 on macOS: SystemError, giampaolo/psutil#3024)
    is skipped; the scan goes on to our AVD's."""
    import os

    import psutil

    def cmdline(self):  # every other process exits while it's read; this one runs our AVD
        if self.pid == os.getpid():
            return ["qemu-system-aarch64", "-avd", emulator.AVD]
        raise SystemError("<built-in function proc_cmdline> returned a result with an exception set")
    monkeypatch.setattr(psutil.Process, "cmdline", cmdline)
    assert emulator._avd_pids() == [os.getpid()]


def test_avd_lives_in_the_tool_folder(tmp_path, monkeypatch):
    """create() writes harmonify's AVD under the tool folder (never ~/.android), its .ini naming it last; an AVD there
    made from another image is refused, never rewritten."""
    from harmonify import config
    from harmonify.toolchain import android_sdk

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    emulator.create()
    avd = android_sdk.android_home() / ".android/avd"
    assert sorted(p.name for p in avd.iterdir()) == ["harmonify-source.avd", "harmonify-source.ini"]
    assert f"path={avd / 'harmonify-source.avd'}\n" in (avd / "harmonify-source.ini").read_text(encoding="utf-8")
    assert f"image.sysdir.1={emulator.IMAGE.as_posix()}/" in (
        avd / "harmonify-source.avd/config.ini").read_text(encoding="utf-8")
    assert not (tmp_path / "home").exists()
    config_ini = avd / "harmonify-source.avd/config.ini"
    made = config_ini.read_text(encoding="utf-8")
    # made on Windows: the same image named with backslashes is ours, kept as it is
    windows = made.replace(f"{emulator.IMAGE.as_posix()}/", "\\".join(emulator.IMAGE.parts) + "\\")
    config_ini.write_text(windows, encoding="utf-8")
    emulator.create()
    assert config_ini.read_text(encoding="utf-8") == windows
    config_ini.write_text(windows.replace("android-36", "android-34"), encoding="utf-8")
    with pytest.raises(config.ConfigError, match="made from another Android image"):
        emulator.create()
    config_ini.write_text(made.replace("android-36", "android-34"), encoding="utf-8")
    with pytest.raises(config.ConfigError, match="made from another Android image"):
        emulator.create()
    assert "android-34" in config_ini.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="harmonify's adb gets its own HOME on Linux only")
def test_the_emulator_hands_the_guest_the_serving_adbs_key(tmp_path, monkeypatch):
    """The emulator's home (the adb key it gives the guest, the console token) and `adb emu`'s HOME follow the adb that
    serves: harmonify's own adb has its HOME in android-home, so both go there; the user's adb keeps the user's HOME,
    so both stay with it (never android-home: the guest would trust a key the server doesn't use)."""
    from harmonify.toolchain import android_sdk

    from harmonify import config

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANDROID_EMULATOR_HOME", raising=False)
    monkeypatch.setattr(config, "java_home", lambda: tmp_path / "jdk")  # the emulator gets JAVA_HOME
    calls = []
    monkeypatch.setattr(emulator, "sh", lambda argv, **kw: calls.append(kw["env"]) or SimpleNamespace(stdout=""))
    own, users = android_sdk.own_sdk() / "platform-tools/adb", tmp_path / "Sdk/platform-tools/adb"
    for adb, home in ((own, str(android_sdk.android_home())), (users, str(tmp_path / "home"))):
        monkeypatch.setattr(emulator, "adb_path", lambda adb=adb: adb)
        env = emulator._start_env(tmp_path / "sdk")
        assert env["HOME"] == home  # the user's: ANDROID_EMULATOR_HOME unset, so the emulator uses ~/.android as adb
        assert env.get("ANDROID_EMULATOR_HOME") == (home + "/.android" if adb == own else None)
        emulator._adb("-s", "emulator-5580", "emu", "kill")
        assert calls.pop()["HOME"] == home


def test_acceleration_without_the_emulator_on_windows(monkeypatch):
    """Windows with no emulator yet reads CIM: the feature off says which step is missing; Hyper-V already running
    hides the firmware flag but counts as on; a failed query is "unknown", never a ✗ that sends the customer through
    restarts that fix nothing."""
    import subprocess
    import sys

    from harmonify import doctor

    answer = []

    def run(argv, **kw):
        # by its System32 path: a bare name would run a powershell.exe from the current folder
        assert argv[:3] == [emulator.host.powershell(), "-NoProfile", "-NonInteractive"] and kw["timeout"] == 15
        if answer[0] is None:
            raise subprocess.TimeoutExpired(argv, 15)
        return subprocess.CompletedProcess(argv, 0, answer[0], "")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(emulator, "_cim", REAL_CIM)
    monkeypatch.setattr(emulator, "emulator_sdk", lambda: __import__("pathlib").Path("/nowhere"))
    monkeypatch.setattr(emulator.subprocess, "run", run)
    for out, want in (("2 True False\r\n", (None, "feature")), ("1 False True\r\n", ("whpx", "")),
                      ("1 False False\r\n", (None, "firmware")), ("", (None, "unknown")), (None, (None, "unknown")),
                      # a standard user over ssh: CIM Access denied (all of it, or the feature query alone)
                      (" True False\r\n", (None, "unknown"))):
        answer[:] = [out]
        assert emulator.accel() == want, out
    monkeypatch.setattr(doctor.config, "get", lambda key: ("emulator", "set"))
    answer[:] = ["2 True False"]
    [line] = doctor._virtualisation()
    assert line.mark == "fail" and "Windows Hypervisor Platform" in line.fix and line.fix.endswith(
        "harmonify config android_device phone")
    answer[:] = [""]
    assert [x.mark for x in doctor._virtualisation()] == ["warn"]


def test_the_installed_emulators_no_wins_over_cim_on_windows(tmp_path, monkeypatch):
    """On Windows the installed emulator's -accel-check no wins over CIM's yes (a VM guest without nested
    virtualisation); CIM only names the missing step, or decides when -accel-check can't run."""
    import subprocess

    program = tmp_path / "sdk/emulator/emulator.exe"
    program.parent.mkdir(parents=True)
    program.write_text("x", encoding="utf-8")
    answers = {}

    def run(argv, **kw):
        out = answers["powershell" if argv[0] == emulator.host.powershell() else "check"]
        if isinstance(out, BaseException):
            raise out
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(emulator, "_cim", REAL_CIM)
    monkeypatch.setattr(emulator, "emulator_sdk", lambda: tmp_path / "sdk")
    monkeypatch.setattr(emulator.paths, "emulator", lambda sdk: program)
    monkeypatch.setattr(emulator.subprocess, "run", run)
    no = "WHPX(10.0.22631) is installed but not usable: ...\n"
    for check, cim, want in ((no, "1 False True", (None, "emulator")), (no, "", (None, "emulator")),
                             (no, "2 True False", (None, "feature")),
                             # a VM guest's real answer (exit 6), CIM denied to a standard user
                             ("accel:\n6\nAndroid Emulator hypervisor driver is not installed on this machine\naccel\n",
                              "", (None, "emulator")),
                             ("WHPX(10.0.22631) is installed and usable.\n", "2 True False", ("whpx", "")),
                             (OSError("blocked"), "1 False True", ("whpx", "")),
                             (subprocess.TimeoutExpired("x", 10), "1 False False", (None, "firmware"))):
        answers.update(check=check, powershell=cim)
        assert emulator.accel() == want, (check, cim)
    # a VM guest (feature on, a hypervisor present, the emulator's no): an emulator migration can't start
    from harmonify import doctor
    from harmonify.messages import t

    answers.update(check=no, powershell="1 False True")
    [line] = doctor._virtualisation("emulator")
    assert (line.mark, line.text, line.fix) == ("fail", t("virt.fail.emulator"), t("virt.fix.emulator"))
    assert [x.mark for x in doctor._virtualisation("phone")] == ["warn"]
    monkeypatch.setattr(doctor, "CHECKS", [c for c in doctor.CHECKS if c.name == "virtualisation"])
    assert doctor.start_checks(kind="emulator") == [line]  # migrate's start refuses it


def test_stop_sets_the_ai_settings_back_under_the_device_lock(tmp_path, monkeypatch):
    """A parallel hmfy src-setting holds the emulator's lock while it reads and records: the set-back waits for it."""
    from harmonify.agent.hmfy import locks, settings

    seen = []
    monkeypatch.setattr(emulator, "serial", lambda: "emulator-5554")
    monkeypatch.setattr(emulator, "_set_back", lambda device: seen.append(locks.held(settings.src_lock("emulator"))))
    run = FakeRun(tmp_path)
    run.stop = lambda name, grace: None
    assert emulator.stop(run) and seen and seen[0] is not None


def test_macos_acceleration(tmp_path, monkeypatch):
    """macOS: the kernel's kern.hv_support must be 1 (a Mac in a virtual machine lacks it, even when the emulator's
    -accel-check says yes: its boot then fails), then the installed emulator's -accel-check (status 0, then its
    Hypervisor.Framework line) must say hvf."""
    import subprocess

    from harmonify.system import host

    monkeypatch.setattr(sys, "platform", "darwin")
    program = tmp_path / "emulator"
    monkeypatch.setattr(emulator, "emulator_sdk", lambda: tmp_path)
    monkeypatch.setattr(emulator.paths, "emulator", lambda sdk: program)
    monkeypatch.setattr(host, "_run", lambda *a: "1\n")
    assert emulator.accel() == ("hvf", "")  # not downloaded yet: the kernel says
    monkeypatch.setattr(host, "_run", lambda *a: "0\n")
    assert emulator.accel() == (None, "macos")
    program.write_text("")
    answer = {"out": "accel:\n0\nHypervisor.Framework OS X Version 15.7\naccel\n"}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, answer["out"], ""))
    assert emulator.accel() == (None, "macos")  # GitHub's M1 runner: the emulator says yes, the kernel no
    monkeypatch.setattr(host, "_run", lambda *a: "1\n")
    assert emulator.accel() == ("hvf", "")
    answer["out"] = "accel:\n1\nHVF is not supported on this machine\naccel\n"
    assert emulator.accel() == (None, "macos")


REAL_CHECK = emulator.check  # conftest stands in for it everywhere else


@pytest.mark.parametrize("out, why", [
    ("harmonify-shot-done\nharmonify-input-done\n", ""),
    ("Error: failed to take screenshot\nharmonify-input-done\n", "it took no screenshot (Error: failed to take "
                                                                   "screenshot)"),
    ("harmonify-shot-done\nError: Could not access the Input Manager\n", "it took no input (Error: Could not access "
                                                                          "the Input Manager)"),
    ("", "it took no screenshot (no answer)"),
])
def test_the_booted_emulators_check(monkeypatch, out, why):
    seen = []
    monkeypatch.setattr(emulator, "_adb", lambda *a: seen.append(a) or out)
    assert REAL_CHECK("emulator-5580") == why
    assert seen[0][:3] == ("-s", "emulator-5580", "shell") and "screencap -p" in seen[0][3]


def test_a_gpu_mode_whose_emulator_fails_its_check_gives_way_to_the_next(tmp_path, monkeypatch):
    """Booted with -gpu auto but no screenshot: stopped, started with software; failing there too, adb's reason."""
    from harmonify import config

    run = FakeRun(tmp_path)
    modes, stopped = [], []
    monkeypatch.setattr(emulator, "POLL", 0.01)
    monkeypatch.setattr(emulator, "running_ours", lambda: False)
    monkeypatch.setattr(emulator, "_stop_stray", lambda log, stop: None)
    monkeypatch.setattr(emulator, "_free_port", lambda: 5580)
    monkeypatch.setattr(emulator, "_avd_name", lambda device: emulator.AVD)
    monkeypatch.setattr(emulator, "_boot_completed", lambda device: True)
    monkeypatch.setattr(emulator, "_set_back", lambda device: None)
    monkeypatch.setattr(run, "running", lambda name: True)
    run.stop = lambda name, grace: stopped.append(name)  # FakeRun has none
    monkeypatch.setattr(emulator, "_start", lambda run, log, port, gpu: modes.append(gpu))
    monkeypatch.setattr(emulator, "check", lambda device: "" if modes[-1] == "software" else "it took no screenshot (x)")
    logged = []
    assert emulator.ensure(run, logged.append) == "emulator-5580"
    assert modes == ["auto", "software"] and stopped == ["emulator"]
    assert logged[0] == "the Android emulator booted with -gpu auto but it took no screenshot (x)"
    assert logged[-1] == "the Android emulator booted with -gpu software"
    monkeypatch.setattr(emulator, "check", lambda device: "it took no screenshot (x)")
    modes.clear()
    with pytest.raises(config.ConfigError) as e:
        emulator.ensure(run, logged.append)
    assert e.value.key == "device.none_started" and modes == ["auto", "software"]
    assert "the Android emulator with -gpu auto: it started, but it took no screenshot (x)" in str(e.value)
    assert "the Android emulator with -gpu software: it started, but it took no screenshot (x)" in str(e.value)


class FakeAndroid:
    """Android as measured on the android-36 google_apis image: only root writes /data (not even root when
    `root_writes` is False), and each start of the emulator reads /data/local.prop into its properties (unless `reads`
    is False) with adb as the shell user. The shell commands run in a real sh against `data`."""

    def __init__(self, data, reads=True, root_allowed=True, root_writes=True):
        self.data, self.reads, self.root_allowed, self.root_writes = data, reads, root_allowed, root_writes
        self.root, self.starts, self.props = False, 0, {}
        data.mkdir()

    def start(self):
        self.starts, self.root, self.props = self.starts + 1, False, {}
        if self.reads and (prop := self.data / "local.prop").is_file():
            self.props = dict(line.split("=", 1) for line in prop.read_text().split())

    def adb(self, *args):
        cmd = args[2:]  # after -s <serial>
        if cmd == ("root",):
            self.root = self.root_allowed
            return "restarting adbd as root\n" if self.root else "adbd cannot run as root in production builds\n"
        elif cmd[:2] == ("shell", "getprop"):
            return self.props.get(cmd[2], "") + "\n"
        elif cmd == ("shell", "id", "-u"):
            return ("0" if self.root else "2000") + "\n"
        elif cmd[0] == "shell":
            self.data.chmod(0o755 if self.root and self.root_writes else 0o555)
            return subprocess.run(["sh", "-c", cmd[1]], capture_output=True, text=True).stdout
        return ""


class StoppableRun(FakeRun):
    """Its stopped emulator is still listed (and answers as booted) for one more look."""
    stale = 0

    def stop(self, name, grace):
        StoppableRun.stale = 1

    @staticmethod
    def listed():
        StoppableRun.stale, was = 0, StoppableRun.stale
        return bool(was)


def _boot_twice(tmp_path, monkeypatch, phone):
    """Two runs' boots of the same emulator; what each logged."""
    monkeypatch.setattr(emulator, "_adb", phone.adb)
    monkeypatch.setattr(emulator, "_lengthen_waits", REAL_LENGTHEN)
    monkeypatch.setattr(emulator, "LOCAL_PROP", str(phone.data / "local.prop"))
    monkeypatch.setattr(emulator, "POLL", 0.01)
    monkeypatch.setattr(emulator, "running_ours", StoppableRun.listed)
    monkeypatch.setattr(emulator, "serial", lambda: "emulator-5580")
    monkeypatch.setattr(emulator, "_stop_stray", lambda log, stop: None)
    monkeypatch.setattr(emulator, "_free_port", lambda: 5580)
    monkeypatch.setattr(emulator, "_avd_name", lambda device: emulator.AVD)
    monkeypatch.setattr(emulator, "_boot_completed", lambda device: True)
    monkeypatch.setattr(emulator, "_set_back", lambda device: None)
    monkeypatch.setattr(emulator, "_start", lambda run, log, port, gpu: phone.start())
    logs = []
    for _ in range(2):
        logs.append([])
        assert emulator.ensure(StoppableRun(tmp_path), logs[-1].append) == "emulator-5580"
        assert not phone.root  # never handed on as root
    return logs


REAL_LENGTHEN = emulator._lengthen_waits  # conftest stands in for it everywhere else


@pytest.mark.posix
def test_the_emulator_gets_longer_not_responding_waits_with_one_start_again(tmp_path, monkeypatch):
    """On a busy computer Android puts up "System UI isn't responding" on harmonify's emulator. Its waits are
    lengthened once for good: one start again, then every start has them."""
    phone = FakeAndroid(tmp_path / "data")
    first, second = _boot_twice(tmp_path, monkeypatch, phone)
    assert phone.props["ro.hw_timeout_multiplier"] == "5" and phone.starts == 3
    assert first[-1] == second[-1] == "the Android emulator booted with -gpu auto" and len(second) == 1


@pytest.mark.posix
@pytest.mark.parametrize("reads, root_allowed, root_writes, starts, why", [
    (False, True, True, 4, "but not read"),  # each run tries once, never twice
    (True, False, True, 2, "Permission denied"),  # adb never became root: nothing to start again
    (True, True, False, 4, "Permission denied"),  # adb became root for nothing: each run starts again to drop it
])
def test_waits_that_cant_be_lengthened_never_stop_the_boot(tmp_path, monkeypatch, reads, root_allowed, root_writes,
                                                           starts, why):
    phone = FakeAndroid(tmp_path / "data", reads=reads, root_allowed=root_allowed, root_writes=root_writes)
    _, second = _boot_twice(tmp_path, monkeypatch, phone)
    assert phone.starts == starts and why in second[0] and second[-1] == "the Android emulator booted with -gpu auto"
