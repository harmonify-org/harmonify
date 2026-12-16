"""Box denial records: the classes every toolchain is refused by design counted, the rest kept in full, from the
build's own output and, for a macOS administrator, the system log."""

import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from harmonify.system import box
from harmonify.system.box import denials, macos

from test_box import POPEN, _need_box


@pytest.fixture
def records(monkeypatch):
    got: list[dict] = []
    monkeypatch.setattr(denials, "_boxes", {})
    monkeypatch.setattr(denials, "_names", {})
    monkeypatch.setattr(denials, "_log", None)
    monkeypatch.setattr(denials, "_sink", got.append)
    return got


def _event(tag: str, message: str) -> bytes:
    return json.dumps({"eventMessage": f"{message}\n{tag}", "timestamp": "2026-11-09 23:00:00.1+0300"}).encode()


def test_the_classes_a_toolchain_is_refused_by_design():
    assert macos.expected("user-preference-read", "com.apple.dt.xcode", False) == "settings"
    assert macos.expected("file-read-data", "/Users/u/.CFUserTextEncoding", False) == "settings"
    assert macos.expected("mach-lookup", "com.apple.SecurityServer", False) == "keychain"
    assert macos.expected("mach-lookup", "com.apple.bsd.dirhelper", False) == "account folders"
    assert macos.expected("mach-lookup", "com.apple.mobileassetd.v2", False) == "network"
    assert macos.expected("mach-lookup", "com.apple.dnssd.service", True) == "dns"  # DNS: a fetch box's only
    assert macos.expected("network-outbound", "/private/var/run/mDNSResponder", True) == "dns"
    assert macos.expected("network-outbound", "/private/var/run/mDNSResponder", False) == ""
    assert macos.expected("mach-lookup", "com.apple.dnssd.service", False) == ""
    assert macos.expected("file-read-data", "/private/tmp", False) == "shared temp listing"
    # an XPC service's look-up carries " (xpc)" in the log
    assert macos.expected("mach-lookup", "com.apple.CoreSimulator.CoreSimulatorService (xpc)", False) == "devices"
    assert macos.expected("mach-lookup", "com.apple.CoreDevice.CoreDeviceService (xpc)", False) == "devices"
    assert macos.expected("mach-lookup", "com.apple.CoreSimulator.simdiskimaged", False) == "devices"
    assert macos.expected("mach-lookup", "com.apple.FSEvents", False) == "user data"
    assert macos.expected("mach-lookup", "com.apple.distributed_notifications@Uv3", False) == "outside"
    assert macos.expected("mach-lookup", "com.apple.authd (xpc)", False) == "keychain"
    assert macos.expected("mach-lookup", "com.example.Helper (xpc)", False) == "xpc services"
    assert macos.expected("ipc-posix-shm-write-create", "ibDN6SAAAAAACllQEA9QEAAPUBAAA", False) == "shared memory"
    for op, target in (("file-write-create", "/private/etc/x"), ("file-read-data", "/Users/u/.ssh/id_ed25519"),
                       ("file-read-data", "/private/tmp/other.sock"), ("network-outbound", "1.1.1.1:443"),
                       ("process-exec*", "/Users/u/bin/x"), ("mach-lookup", "com.example.helper"),
                       ("ipc-posix-shm-read-data", "apple.shm.notification_center")):
        assert macos.expected(op, target, True) == "", (op, target)


def test_a_box_record_counts_the_expected_and_keeps_the_rest_in_full(records, tmp_path):
    t = "harmonify-box-1-7"
    denials._raw.extend([b"Filtering the log data", *(_event(t, m) for m in (
        "Sandbox: xcodebuild(9) deny(1) user-preference-read com.apple.dt.xcode",
        "3 duplicate reports for Sandbox: xcodebuild(9) deny(1) user-preference-read com.apple.dt.xcode",
        "1 duplicate report for Sandbox: swift-frontend(8) deny(1) mach-lookup com.apple.bsd.dirhelper",
        "Sandbox: bash(7) deny(1) file-write-create /private/etc/x",
        "Sandbox: xcodebuild(9) deny(1) mach-lookup com.apple.dnssd.service")),
        _event(f"harmonify-box-{os.getpid()}-8", "Sandbox: sh(6) deny(1) file-write-create /private/etc/other-box")])
    rw = tmp_path / "rw"
    policy = box.Policy(rw=(rw,), ro_inside_rw=(rw / "replies",), env={}, cwd=rw)
    proxy = SimpleNamespace(lines=["ALLOW repo.example", "DENY evil.example"])
    named = denials.ended(SimpleNamespace(box_tag=t, box_proxy=proxy), policy, "build", said=[
        "/bin/sh: /etc/x: Operation not permitted",
        f"cp: cannot create '{rw}/out.txt': Permission denied",  # the box's own folder: the build's business
        f"error: EROFS: read-only file system, open '{rw}/replies/r.json'",  # a read-only one inside it
        "Permission denied (publickey)"], failed=True)  # names no path
    when = "2026-11-09 23:00:00.1+0300"
    assert records == [{"box": "build", "classes": {"private": 4, "service": 2, "write": 3, "network": 1},
                        "expected": {"settings": 4, "account folders": 1}, "refused": [
        {"op": "proxy-refused", "target": "evil.example", "process": "", "n": 1},
        {"op": "file-write-create", "target": "/private/etc/x", "process": "bash", "n": 1, "t": when},
        {"op": "mach-lookup", "target": "com.apple.dnssd.service", "process": "xcodebuild", "n": 1, "t": when},
        {"op": "said", "target": "/etc/x", "line": "/bin/sh: /etc/x: Operation not permitted"},
        {"op": "said", "target": f"{rw}/replies/r.json",
         "line": f"error: EROFS: read-only file system, open '{rw}/replies/r.json'"}]}]
    assert named[1:4] == ["proxy-refused evil.example", "file-write-create /private/etc/x (bash)",
                          "mach-lookup com.apple.dnssd.service (xcodebuild)"]
    # the agent's line first, by class
    assert named[0] == denials.blocked(["service", "network", "write", "private"]) == (
        "blocked by harmonify's sandbox: private files (the home folder, other projects, harmonify's own folders, "
        "withheld files); a write outside the folders this step may change; network access beyond what this step is "
        "allowed; a system service that could act outside the sandbox")
    assert denials.blocked([]) == "" and denials.kind("said", "x: Read-only file system") == "write"
    # a helper the build left says more after its record: under the build's name; a box no build named (a round's
    # commands) by its tag; both at the run's end
    denials._raw.extend([_event(t, "Sandbox: helper(5) deny(1) file-read-data /private/etc/late")])
    denials.to(None)
    assert {r["box"]: r["refused"][0]["target"] for r in records[1:]} == {"build": "/private/etc/late",
                                                                         "8": "/private/etc/other-box"}


def test_a_box_with_many_refusals_keeps_the_first_in_full_and_counts_the_rest(records):
    t = "harmonify-box-1-9"
    denials._raw.extend([_event(t, f"Sandbox: sh(6) deny(1) file-read-data /private/etc/f{i}") for i in range(60)])
    denials.ended(SimpleNamespace(box_tag=t), box.Policy(env={}), "build")
    assert len(records[0]["refused"]) == denials.CAP and records[0]["more"] == 60 - denials.CAP


@pytest.fixture
def ro_folder(tmp_path):
    (tmp_path / "rw").mkdir()
    (tmp_path / "ro").mkdir()
    (tmp_path / "ro/a.txt").write_text("original")
    return tmp_path


@pytest.mark.posix
def test_a_failed_build_names_a_refused_write_from_its_own_output(ro_folder, records, monkeypatch):
    """A failed build's own error names the path the box refused; a Mac administrator also gets Seatbelt's report."""
    monkeypatch.setattr(box, "popen", POPEN)
    _need_box()
    t = ro_folder
    policy = box.Policy(ro=(t / "ro",), rw=(t / "rw",), env={"PATH": "/usr/bin:/bin"}, cwd=t / "rw")
    admin = sys.platform == "darwin" and 80 in os.getgroups()
    if admin:
        denials.to(records.append)
        time.sleep(1.5)  # the reader's start
    try:
        p = box.popen(policy, ["/bin/sh", "-c", f"echo x >> {t}/ro/a.txt; exit 3"], stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
        named = denials.ended(p, policy, "build", [x for x in out.splitlines() if denials.SAID.search(x)], failed=True)
    finally:
        denials.to(None)
    assert p.returncode == 3 and f"said {t}/ro/a.txt" in named, (out, named)
    refused = records[0]["refused"]
    assert {"op": "said", "target": f"{t}/ro/a.txt", "line": out.strip()} in refused, records
    if admin:
        assert any(r["op"].startswith("file-write") and r["target"].endswith("/ro/a.txt") for r in refused), records


def test_a_loopback_box_names_the_listeners_this_computer_opened_after_it_started(records, monkeypatch):
    """Seatbelt can't tell whose a port is, so a loopback box's record names listeners opened after it started."""
    monkeypatch.setattr(macos, "later_listeners", lambda before: ["50123 (nc)"] if before == {8080} else [])
    denials.ended(SimpleNamespace(box_tag=denials.tag(), box_listeners={8080}), box.Policy(loopback=True), "build")
    denials.ended(SimpleNamespace(box_tag=denials.tag()), box.Policy(), "quiet")  # no loopback, nothing to say
    assert records == [{"box": "build", "expected": {}, "refused": [], "listeners_opened_after_start": ["50123 (nc)"]}]


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt's loopback")
def test_a_macos_loopback_box_finds_a_listener_opened_after_it_started(tmp_path):
    import socket

    _need_box()
    p = POPEN(box.Policy(rw=(tmp_path,), loopback=True, cwd=tmp_path), ["/bin/sleep", "1"])
    late = socket.socket()
    late.bind(("127.0.0.1", 0))
    late.listen(1)
    try:
        p.wait(30)
        assert f"{late.getsockname()[1]} (" in " ".join(macos.later_listeners(p.box_listeners))
    finally:
        late.close()
