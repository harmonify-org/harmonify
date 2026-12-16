"""The run's iOS Simulator, made and deleted with `xcrun simctl`, faked here: no real simctl runs."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harmonify import config
from harmonify.devices import simulator
from harmonify.migration import agent_loop
from harmonify.toolchain.xcode import Runtime, Xcode

from test_index import make
from test_records import FakeRun

XCODE = Xcode(Path("/Applications/Xcode.app"), "26.3", 26)
RUNTIME = Runtime("com.apple.CoreSimulator.SimRuntime.iOS-26-3", "iOS 26.3", (26, 3), ("iPhone 17",))
# a Simulator's lock is fcntl's, which Windows lacks (harmonify runs iOS originals on macOS only)
windows_skip = pytest.mark.skipif(os.name == "nt", reason="the Simulator's lock: macOS only")
USERS = "11111111-2222-3333-4444-555555555555"  # a Simulator the user made: never touched
# Xcode 27.2's simctl: a screenshot of the two-screen iPhone Duo without --display fails
DUO_SCREENSHOT = b"""Detected file type from extension: PNG
An error was encountered processing the command (domain=NSPOSIXErrorDomain, code=22):
Cannot choose between 2 displays. Specify one with --display:
    --display=3  LCD-1 (primary-1) 2007x2853
    --display=1  LCD (primary) 1398x2034
Invalid argument
"""
# Xcode 27.2's simctl with an iOS 26.5 device: its main screen isn't named "primary"
NO_PRIMARY = b"""Detected file type from extension: PNG
Error: Device does not have a 'primary' display port

An error was encountered processing the command (domain=NSPOSIXErrorDomain, code=22):
Device does not have a 'primary' display port
Invalid argument
"""


class FakeSimctl:
    def __init__(self, devices=()):
        self.calls: list[tuple[str, ...]] = []
        self.devices = {USERS: "iPhone 17", **dict(devices)}
        self.types: dict[str, str] = {}  # UDID: its device type
        self.stuck: set[str] = set()  # UDIDs whose delete fails
        self.two_screens: set[str] = set()  # device types whose screenshot needs --display: Xcode 27.2's iPhone Duo
        self.no_primary: set[str] = set()  # device types with no screen named "primary": an iOS 26.5 device's
        self.no_boot: set[str] = set()  # device types that don't boot

    def __call__(self, x, *args, timeout=60):
        assert x == XCODE
        self.calls.append(args)
        out = b""
        if args[:3] == (args[0], args[1], "screenshot") and args[0] == "io":
            if self.types.get(args[1]) in self.two_screens and "--display=primary" not in args:
                return subprocess.CompletedProcess(["xcrun", "simctl", *args], 22, b"", DUO_SCREENSHOT)
            if self.types.get(args[1]) in self.no_primary and "--display=primary" in args:
                return subprocess.CompletedProcess(["xcrun", "simctl", *args], 22, b"", NO_PRIMARY)
            Path(args[-1]).write_bytes(simulator.PNG + b"rest")
        if args[0] == "bootstatus" and self.types.get(args[1]) in self.no_boot:
            return subprocess.CompletedProcess(["xcrun", "simctl", *args], 149, b"",
                                               b"An error was encountered processing the command (domain=com.apple."
                                               b"CoreSimulator.SimError, code=405):\nUnable to boot device\n")
        if args[0] == "create":
            udid = f"AAAAAAAA-0000-0000-0000-{len(self.devices):012d}"
            self.devices[udid] = args[1]
            self.types[udid] = args[2]
            out = udid.encode() + b"\n"
        elif args[:3] == ("list", "devices", "-j"):
            out = json.dumps({"devices": {RUNTIME.identifier: [{"udid": u, "name": n} for u, n in
                                                                self.devices.items()]}}).encode()
        elif args[0] == "delete":
            if args[1] in self.stuck:
                return subprocess.CompletedProcess(["xcrun", "simctl", *args], 1, b"", b"Unable to delete\n")
            self.devices.pop(args[1])
        return subprocess.CompletedProcess(["xcrun", "simctl", *args], 0, out, b"")


@pytest.fixture
def simctl(monkeypatch):
    fake = FakeSimctl()
    monkeypatch.setattr(simulator, "simctl", fake)
    monkeypatch.setattr(simulator, "_made", {})
    return fake


@windows_skip
def test_simulator_lifecycle_runs_simctl_with_developer_dir(monkeypatch):
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw["env"]["DEVELOPER_DIR"]))
        return subprocess.CompletedProcess(argv, 0, b"UDID-1\n", b"")

    monkeypatch.setattr(simulator.subprocess, "run", run)
    monkeypatch.setattr(simulator, "_made", {})
    udid = simulator.create(XCODE, RUNTIME, "iPhone 17")
    simulator.boot(XCODE, udid)
    argv, developer = seen[0]
    assert udid == "UDID-1" and developer == XCODE.developer
    assert argv[:3] == ["/usr/bin/xcrun", "simctl", "create"] and argv[3].startswith(simulator.PREFIX)
    assert argv[4:] == ["iPhone 17", RUNTIME.identifier]
    assert seen[1][0] == ["/usr/bin/xcrun", "simctl", "bootstatus", "UDID-1", "-b"]
    monkeypatch.setattr(simulator.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, b"", b"x\nInvalid device type\n"))
    with pytest.raises(config.ConfigError, match="Invalid device type"):
        simulator.create(XCODE, RUNTIME, "iPhone 99")


@windows_skip
def test_a_screenshot_names_the_main_screen_only_for_a_device_that_refuses_without(simctl, tmp_path):
    """A screenshot names a display only for a device that refuses without one; each device's answer is kept."""
    older = simulator.create(XCODE, RUNTIME, "iPhone 16")
    simctl.no_primary.add("iPhone 16")
    assert simulator.screenshot(XCODE, older, tmp_path / "a.png") == "" and simulator.display(older) == ()
    assert simctl.calls[-1] == ("io", older, "screenshot", str(tmp_path / "a.png"))
    duo = simulator.create(XCODE, RUNTIME, "iPhone Duo")
    simctl.two_screens.add("iPhone Duo")
    first = len(simctl.calls)
    assert simulator.screenshot(XCODE, duo, tmp_path / "b.png") == ""
    assert simctl.calls[first:] == [("io", duo, "screenshot", str(tmp_path / "b.png")),
                                    ("io", duo, "screenshot", "--display=primary", str(tmp_path / "b.png"))]
    second = len(simctl.calls)
    assert simulator.screenshot(XCODE, duo, tmp_path / "c.png") == ""
    assert simctl.calls[second:] == [("io", duo, "screenshot", "--display=primary", str(tmp_path / "c.png"))]
    assert simulator.display(duo) == ("--display=primary",) and simulator.display(older) == ()  # each its own
    simulator._display.clear()
    simctl.no_primary.add("iPhone Duo")
    assert simulator.screenshot(XCODE, duo, tmp_path / "d.png") == (
        "Cannot choose between 2 displays. Specify one with --display:")  # never its last line, "Invalid argument"
    assert simulator.display(duo) == ()


def test_a_simctl_failure_says_its_own_reason():
    def failed(err):
        return subprocess.CompletedProcess([], 1, b"", err)

    assert simulator.why(failed(b"x\nInvalid device type\n")) == "Invalid device type"
    assert simulator.why(failed(b"")) == "exit code 1"


@windows_skip
def test_sweep_deletes_only_harmonify_simulators(simctl):
    simctl.devices["BBBBBBBB-0000-0000-0000-000000000001"] = "harmonify-1a2b3c4d"  # a killed run's
    simctl.devices["BBBBBBBB-0000-0000-0000-000000000002"] = "harmonify-0badf00d"  # one that won't go
    simctl.devices["BBBBBBBB-0000-0000-0000-000000000003"] = "harmonify-e5f6a7b8"
    simctl.devices["CCCCCCCC-0000-0000-0000-000000000001"] = "harmonify-demo"  # the user's own name: kept
    simctl.stuck.add("BBBBBBBB-0000-0000-0000-000000000002")
    assert simulator.sweep(XCODE) == ["BBBBBBBB-0000-0000-0000-000000000001", "BBBBBBBB-0000-0000-0000-000000000003"]
    assert set(simctl.devices) == {"BBBBBBBB-0000-0000-0000-000000000002", "CCCCCCCC-0000-0000-0000-000000000001",
                                   USERS}
    assert ("shutdown", "BBBBBBBB-0000-0000-0000-000000000001") in simctl.calls


OTHER_RUN = """
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(60)
"""


@windows_skip
def test_sweep_leaves_a_live_runs_simulator(simctl, tmp_path):
    """A start's sweep deletes only Simulators whose run is gone; a run holds its Simulator's lock from create to delete."""
    live, dead = "BBBBBBBB-0000-0000-0000-00000000000a", "BBBBBBBB-0000-0000-0000-00000000000b"
    simctl.devices[live], simctl.devices[dead] = "harmonify-0000aaaa", "harmonify-0000bbbb"
    other = subprocess.Popen([sys.executable, "-c", OTHER_RUN, str(tmp_path / "user-temp" /
                              simulator.LOCK.format("harmonify-0000aaaa"))], stdout=subprocess.PIPE)
    try:
        assert other.stdout.readline() == b"held\n"
        mine = simulator.create(XCODE, RUNTIME, "iPhone 17")
        assert simulator.sweep(XCODE) == [dead]
        assert live in simctl.devices and mine in simctl.devices and dead not in simctl.devices
    finally:
        other.kill()
        other.wait()
    assert simulator.sweep(XCODE) == [live]  # its run ended: swept now
    simulator.end()
    assert list(simctl.devices) == [USERS] and list((tmp_path / "user-temp").iterdir()) == []


@windows_skip
def test_simulator_deleted_at_run_end(simctl):
    m = make("Weather_20261104-100000")
    agent_loop._end(FakeRun(m.work), None, m, [], ("error", "x"))
    assert simctl.calls == []  # nothing made: no xcrun at all (an Android run, any OS)
    udid = simulator.create(XCODE, RUNTIME, "iPhone 17")
    simulator.boot(XCODE, udid)
    del simctl.calls[:]
    agent_loop._end(FakeRun(m.work), None, m, [], ("error", "x"))
    assert simctl.calls == [("shutdown", udid), ("delete", udid)]
    assert list(simctl.devices) == [USERS]
    agent_loop._end(FakeRun(m.work), None, m, [], ("error", "x"))  # deleted once
    assert len(simctl.calls) == 2


@windows_skip
def test_run_end_deletes_every_simulator_it_can(simctl):
    first, second = simulator.create(XCODE, RUNTIME, "iPhone 17"), simulator.create(XCODE, RUNTIME, "iPhone 17")
    simctl.stuck.add(first)
    with pytest.raises(config.ConfigError, match="Unable to delete"):  # said, after the others went
        simulator.end()
    assert second not in simctl.devices and first in simctl.devices


def test_windows_imports_the_run_without_fcntl():
    """Windows has no fcntl and every run imports this module, so only a Simulator's lock may need it."""
    code = "import sys; sys.modules['fcntl'] = None\nimport harmonify.devices.simulator\n"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
