import json
import os
from dataclasses import replace
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from harmonify import config, doctor, messages, signing
from harmonify.ai.claude_code import ClaudeCode
from harmonify.devices import matching, servers
from harmonify.doctor import Check, Line
from harmonify.messages import t
from harmonify.system import host, secret_store

from conftest import REAL_NATIVE_CPU, denied
from test_android_build import stand_in
from test_signing_store import defaults, put_key, put_profile

REAL_AVAILABLE = secret_store.available  # conftest fakes it per test


def test_runner_crash_is_fail_and_others_still_report(monkeypatch):
    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(doctor, "CHECKS", [Check("a", "warning", boom), Check("b", "blocking", lambda: [Line("ok", "fine")]),
                                           Check("c", "now", lambda: [Line("warn", "hm", "do this")])])
    results = doctor.run()
    assert [c.name for c, _ in results] == ["a", "b", "c"]
    assert results[0][1] == [Line("fail", t("doctor.crashed", name="a", error="RuntimeError"), t("doctor.crashed.fix"))]
    assert results[1][1] == [Line("ok", "fine")] and results[2][1] == [Line("warn", "hm", "do this")]
    assert doctor.failed(results)  # exit 1
    assert not doctor.failed(doctor.run(("now",)))  # only !: exit 0
    same = [Line("fail", "x is broken", "fix x")]
    monkeypatch.setattr(doctor, "CHECKS", [Check("d", "blocking", lambda: same), Check("e", "warning", lambda: same)])
    assert doctor.failed(doctor.run()) == same  # one broken setting read by two checks: one line, one problem


def test_full_run_never_reads_a_secret(monkeypatch):
    """Security invariant for every check, later ones too: doctor checks presence only."""
    def no_reading(name):
        raise AssertionError(f"doctor read the secret {name}")

    put_key("0" * 16)  # a complete setup without its passwords: the signing check reaches the password lookup
    put_profile("1" * 16, "com.x")
    defaults("0" * 16, "1" * 16)
    for name in (signing.KEY_PWD, signing.KEYSTORE_PWD):
        secret_store.delete(f"{name}/{'0' * 16}")
    crashed = []
    monkeypatch.setattr(secret_store, "get", no_reading)
    monkeypatch.setattr(doctor, "_crashed", lambda check, error: crashed.append((check.name, error)) or [])
    # nothing reaches the phones or the network
    monkeypatch.setattr(servers, "start_servers", lambda log, *names: None)
    monkeypatch.setattr(servers, "server_program", lambda port, name: servers.Unknown("test"))
    monkeypatch.setattr(doctor.network, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    monkeypatch.setattr(doctor.network, "reachable", lambda url: False)
    monkeypatch.setattr(doctor.network, "probe", lambda *a, **k: "unreachable")
    monkeypatch.setattr(ClaudeCode, "program", lambda self: None)  # never the real claude
    results = doctor.run()
    assert len(results) == len(doctor.CHECKS) and not crashed
    assert {c.name: lines for c, lines in results}["signing"] == [
        Line("fail", t("signing.no_passwords"), t("signing.fix", command=signing.command()))]


@pytest.mark.linux  # Linux's rules (its kernel release file, glibc); Windows': test_windows_rows
def test_platform_refusal(tmp_path, monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(doctor.platform, "system", lambda: "Linux")
    osrelease = tmp_path / "osrelease"
    osrelease.write_text("6.8.0-45-generic\n")
    monkeypatch.setattr(host, "OSRELEASE", osrelease)
    monkeypatch.setattr(host, "cpu", lambda: "x86_64")
    assert doctor._os()[0].mark == "ok"
    monkeypatch.setattr(host, "cpu", lambda: "aarch64")
    assert doctor._os() == [Line("fail", t("os.cpu", cpu="aarch64"), t("os.cpu.fix"))]
    monkeypatch.setattr(host, "cpu", lambda: "x86_64")
    osrelease.write_text("5.15.153.1-microsoft-standard-WSL2\n")
    assert doctor._os() == [Line("fail", t("os.wsl"), t("os.wsl.fix"))]


def test_macos_rows(monkeypatch):
    """macOS: Apple silicon, read so a Python under Rosetta isn't taken for an Intel Mac, and macOS 14 or newer."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "native_cpu", REAL_NATIVE_CPU)  # the reading itself, even where conftest fakes x64
    monkeypatch.setattr(host, "_run", lambda *a: "1\n" if a[-1] == "hw.optional.arm64" else "")
    monkeypatch.setattr(host, "cpu", lambda: "x86_64")  # Rosetta
    monkeypatch.setattr(doctor.platform, "mac_ver", lambda: ("15.7.7", ("", "", ""), "arm64"))
    assert doctor._os() == [Line("ok", t("os.ok.macos", version="15.7.7"))]
    monkeypatch.setattr(doctor.platform, "mac_ver", lambda: ("13.6", ("", "", ""), "arm64"))
    assert doctor._os() == [Line("fail", t("os.old", what="macOS", version="13.6", need="macOS 14"),
                                 t("os.old_macos.fix"))]
    monkeypatch.setattr(host, "_run", lambda *a: "")  # an Intel Mac has no hw.optional.arm64
    host.native_cpu.cache_clear()
    assert doctor._os() == [Line("fail", t("os.macos_intel"), t("os.macos_intel.fix"))]
    monkeypatch.setattr(doctor, "_keeps_modes_and_links", lambda p: True)
    for fs, mark in (("apfs", "ok"), ("hfs", "ok"), ("exfat", "fail"), ("smbfs", "fail"), ("webdav", "fail")):
        monkeypatch.setattr(host, "filesystem", lambda p, fs=fs: fs)
        assert {(line.mark, line.fix) for line in doctor._disk()} == {(mark, "" if mark == "ok" else t("disk.fix.macos"))}
    assert doctor._store() == "secrets.store.macos"


def test_windows_rows(monkeypatch):
    """Windows: the installer's processor and build rules, a disk judged by its file system's name, Smart App Control
    a warning only."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(host, "native_cpu", lambda: "arm64")
    monkeypatch.setattr(host, "windows_build", lambda: 26100)
    assert doctor._os() == [Line("fail", t("os.cpu", cpu="arm64"), t("os.cpu.fix"))]
    monkeypatch.setattr(host, "native_cpu", lambda: "amd64")
    assert doctor._os() == [Line("ok", t("os.ok.windows", version=11, build=26100))]
    monkeypatch.setattr(host, "windows_build", lambda: doctor.MIN_WINDOWS_BUILD - 1)
    assert doctor._os()[0].mark == "fail" and doctor._os()[0].fix == t("os.old_windows.fix")

    monkeypatch.setattr(doctor, "_keeps_modes_and_links", lambda p: False)
    monkeypatch.setattr(host, "filesystem", lambda p: "NTFS")
    assert {line.mark for line in doctor._disk()} == {"ok"}
    for fs in ("exFAT", "remote", ""):  # fails closed: an unknown or unread name too
        monkeypatch.setattr(host, "filesystem", lambda p: fs)
        assert {(line.mark, line.fix) for line in doctor._disk()} == {("fail", t("disk.fix.windows"))}, fs

    # the long-path setting row reads Windows' setting
    for on, mark in ((True, "ok"), (False, "warn")):
        monkeypatch.setattr(host, "long_paths", lambda on=on: on)
        assert [line.mark for line in doctor._long_paths()] == [mark]

    monkeypatch.setattr(host, "sac_state", lambda: "on")
    assert doctor._smart_app_control() == [Line("warn", t("sac.warn"), t("sac.fix"))]
    assert next(c.kind for c in doctor.CHECKS if c.run is doctor._smart_app_control) == "warning"  # never a start's
    monkeypatch.setattr(host, "sac_state", lambda: "evaluation")
    assert doctor._smart_app_control() == [Line("ok", t("sac.evaluation"))]


@pytest.mark.windows
def test_windows_os_and_process_control_pass_here():
    """On a real Windows the build and processor pass, and a job takes and ends a suspended child."""
    assert doctor._os()[0].mark == "ok"
    assert doctor._jobs() == [Line("ok", t("proc.ok.windows"))]


# `hdc list targets -v`: the first line is real output (2026-10-24, hdc of HarmonyOS tools 6.1.1); the other state
# words are hdc's own (Unauthorized is in its binary)
HDC = ("HMTEST0000000001\t\tUSB\tConnected\tlocalhost\n"
       "AAA0000000000001\t\tUSB\tUnauthorized\tlocalhost\n"
       "BBB0000000000002\t\tUSB\tOffline\tlocalhost\n")
ADB = "List of devices attached\nANDTEST00000001\tdevice\nCCC1\tunauthorized\nDDD2\toffline\n\n"


def test_phone_states(monkeypatch):
    started = []
    monkeypatch.setattr(servers, "start_servers", lambda log, *names: started.extend(names))
    monkeypatch.setattr(servers, "server_program", lambda port, name: servers.Ours(Path(f"/x/{name}")))
    monkeypatch.setattr(doctor, "_listing", lambda argv, env=None: HDC if argv[0] == str(Path("/x/hdc")) else ADB)
    for check, ok, ready, unauth, offline in ((doctor._harmonyos_phone, "phone.ok", "HMTEST0000000001",
                                              "AAA0000000000001", "BBB0000000000002"),
                                             (doctor._android_phone, "android.ok", "ANDTEST00000001", "CCC1", "DDD2")):
        assert check() == [
            Line("ok", t(ok, serials=ready)),
            Line("warn", t("device.unauthorized", serial=unauth), t("device.unauthorized.fix")),
            Line("warn", t("device.offline", serial=offline), t("device.offline.fix")),
        ]
    assert started == ["hdc", "adb"]

    # an earlier phone is the confirmed one and isn't plugged in: the one that is gets its own line
    for kind, check, ready in (("harmonyos", doctor._harmonyos_phone, "HMTEST0000000001"),
                               ("android", doctor._android_phone, "ANDTEST00000001")):
        matching.confirm(matching.Device(kind, "EARLIER", ""))
        assert [x for x in check() if ready in x.text] == [
            Line("warn", t("device.unconfirmed", serial=ready), t("device.unconfirmed.fix"))]
    # the line promises a question, so it shows only when one would come: not while Android runs on the emulator,
    # nor beside a confirmed phone that is ready
    config.set_value("android_device", "emulator")
    assert not [x for x in doctor._android_phone() if "ANDTEST00000001" in x.text]
    config.set_value("android_device", "phone")
    monkeypatch.setattr(doctor, "_listing", lambda argv, env=None: (
        HDC + "OTHER\t\tUSB\tConnected\tlocalhost\n" if argv[0] == str(Path("/x/hdc")) else ADB + "OTHER\tdevice\n"))
    for kind, check, ready in (("harmonyos", doctor._harmonyos_phone, "HMTEST0000000001"),
                               ("android", doctor._android_phone, "ANDTEST00000001")):
        assert [x for x in check() if "OTHER" in x.text]
        matching.confirm(matching.Device(kind, ready, ""))
        assert not [x for x in check() if "OTHER" in x.text]

    # no server after the start: nothing is listed (a listing command would start a server holding our pipes)
    monkeypatch.setattr(servers, "start_servers", lambda log, *names: log("hdc not found"))
    monkeypatch.setattr(servers, "server_program", lambda port, name: servers.Free())
    monkeypatch.setattr(doctor, "_listing", lambda argv, env=None: pytest.fail(f"listed with no server: {argv}"))
    assert doctor._harmonyos_phone() == [Line("warn", t("servers.not_started", name="hdc", detail="hdc not found"),
                                              t("servers.not_started.fix"))]
    assert doctor._android_phone()[0].mark == "warn"


@pytest.mark.posix  # Windows keeps os.name 'nt' under a faked darwin, so the pause names its USB driver instead
def test_macos_no_phone_names_the_allow_accessory_question(monkeypatch):
    """macOS: a Mac asks before a newly plugged-in phone may connect, so doctor's no-phone lines and the run's pause
    for a phone that isn't listed name the answer; elsewhere they don't."""
    from harmonify.migration import pause

    monkeypatch.setattr(servers, "start_servers", lambda log, *names: None)
    monkeypatch.setattr(servers, "server_program", lambda port, name: servers.Ours(Path(f"/x/{name}")))
    monkeypatch.setattr(doctor, "_listing", lambda argv, env=None: "")
    accessory = t("setup.accessory.macos")
    monkeypatch.setattr(sys, "platform", "linux")  # elsewhere, even when the tests run on a Mac
    assert accessory not in doctor._harmonyos_phone()[0].fix + " ".join(pause.then_lines("phone-missing", {}))
    monkeypatch.setattr(sys, "platform", "darwin")
    assert doctor._harmonyos_phone()[0].fix == f"{t('phone.none.fix')} {accessory}"
    assert doctor._android_phone()[0].fix == accessory
    assert accessory in pause.then_lines("phone-missing", {})


def test_listing_not_held_by_a_started_server():
    """A listing that starts a server (one died just before) must return at once: the server inherits the output, and
    a pipe would hold doctor until the 10 s timeout and then fail the check."""
    t0 = time.monotonic()
    server = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], " \
             "stdout=sys.stdout); sys.stdout.buffer.write(b'S1\\tdevice\\n')"  # the sleep stands in for the server
    out = doctor._listing([sys.executable, "-c", server])
    assert out == "S1\tdevice\n" and time.monotonic() - t0 < 5


@pytest.mark.linux  # the Secret Service over D-Bus
def test_hung_password_store_is_a_fail_line(monkeypatch):
    """A session bus that authenticates, then never answers, gives the password store's ✗ once the D-Bus timeout
    passes, instead of a silent wait for the whole run."""
    srv = socket.socket(socket.AF_UNIX)
    name = f"harmonify-test-bus-{os.getpid()}"  # abstract: no path-length limit, nothing left on disk
    srv.bind("\0" + name)
    srv.listen()
    conns = []

    def serve():
        conn, _ = srv.accept()
        conns.append(conn)
        while data := conn.recv(1024):
            if b"AUTH" in data:  # after the leading NUL byte
                conn.sendall(b"OK 0123456789abcdef0123456789abcdef\r\n")  # then Hello goes unanswered

    before = threading.active_count()
    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:abstract={name}")
    monkeypatch.setattr(secret_store, "available", REAL_AVAILABLE)
    monkeypatch.setattr(secret_store, "DBUS_TIMEOUT", 2)
    t0 = time.monotonic()
    try:
        assert doctor._secrets() == [Line("fail", t("secrets.fail", store=doctor._store()), t("secrets.fix"))]
        assert 1.5 < time.monotonic() - t0 < 6  # past the 1 s auth step: it was the unanswered call that timed out
    finally:  # end the call left waiting, so no thread outlives the test (later tests fork)
        for conn in conns:
            conn.shutdown(socket.SHUT_RDWR)
            conn.close()
        srv.close()
        end = time.monotonic() + 5
        while threading.active_count() > before and time.monotonic() < end:
            time.sleep(0.05)


def test_a_folder_windows_refuses_writes_to_gets_the_windows_line(monkeypatch):
    """Windows' os.access says yes for every folder: the check writes there for real, and the fix names the
    folder's security settings, not chmod."""
    d = config.config_path()
    d.mkdir(parents=True, exist_ok=True)

    def refused(*a, **k):
        raise PermissionError(13, "Access is denied")

    messages.language()  # cached before: reading the language setting checks the folder by os.name
    monkeypatch.setattr(doctor.config, "config_path", lambda: d)  # its rules read os.name too
    monkeypatch.setattr(doctor.tempfile, "TemporaryFile", refused)
    monkeypatch.setattr(doctor.os, "name", "nt")
    got = doctor._folders()
    monkeypatch.undo()
    assert got == [Line("fail", t("folders.unwritable", path=d), t("folders.fix.unwritable_windows", path=d))]


def test_unwritable_config_folder_is_a_fail(monkeypatch):
    d = config.config_path()
    d.mkdir(mode=0o700)
    with denied(d, 0o500, "W"):
        assert doctor._folders() == [Line("fail", t("folders.unwritable", path=d), doctor._write_fix(d))]
    locked = d.parent / "locked"  # a config folder under a folder that can't be entered: one line, no crashed checks
    locked.mkdir(mode=0o700)
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(locked / "cfg"))
    with denied(locked, 0o000, "RD,WD,AD"):
        failed = doctor.failed(doctor.run(("blocking",)))
    line = Line("fail", t("folders.unwritable", path=locked), doctor._write_fix(locked))
    if os.name == "nt":  # every folder can be entered there (traverse checking is bypassed): the others read cfg as empty
        assert line in failed and not [x for x in failed if "(Perm" in x.text]
    else:
        assert [x for x in failed if "locked" in x.text or "(Perm" in x.text] == [line]


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_codex_minimum_is_0167_only_on_windows(tmp_path, monkeypatch, lang):
    """The measured HiSuite-drive fix is required on Windows, in doctor and migrate's start checks; POSIX keeps
    accepting 0.164. Both languages keep the existing refusal and Codex's update command."""
    from harmonify.ai import backend, codex

    monkeypatch.setattr(messages, "language", lambda: lang)
    monkeypatch.setattr(host, "intel_only", lambda p: False)
    monkeypatch.setattr(codex.Codex, "program", lambda self: tmp_path / "codex")
    monkeypatch.setattr(codex.Codex, "live", lambda self, fresh=False: backend.Login(True, "subscription"))
    monkeypatch.setattr(doctor, "_codex", lambda b, v: [])
    monkeypatch.setattr(doctor, "CHECKS", [c for c in doctor.CHECKS if c.name == "AI tool"])
    monkeypatch.setattr(doctor, "_sandbox_route", lambda ai: [])
    for version in ("0.164.0", "0.165.0", "0.166.0", "0.167.0"):
        monkeypatch.setattr(codex.Codex, "version", lambda self, v=version: v)
        if sys.platform == "win32" and version != "0.167.0":
            refused = [Line("fail", t("ai.old", tool="Codex", version=version, oldest="0.167.0"),
                            t("ai.old.fix", command="codex update"))]
            assert doctor._ai("gpt") == refused
            assert doctor.start_checks("gpt") == refused
        else:
            lines = doctor._ai("gpt")
            assert lines[0].mark == "ok" and not any(line.mark == "fail" for line in lines)
            assert any(line.mark == "warn" for line in lines) == (sys.platform != "win32" and version != "0.164.0")
            assert doctor.start_checks("gpt") == []


def test_ai_tool_version_and_login(tmp_path, monkeypatch):
    """Doctor must judge the AI tool as the runs will meet it: an old version, a logged-out login and the login the
    round's own environment gives (never the user's overrides)."""
    import sys

    bin_dir, seen = tmp_path / "bin", tmp_path / "seen.json"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("LANG", "C.UTF-8")  # no locale coercion in the stand-in: the env it records is the one it got
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-users-own-variable")  # left out: still the subscription

    def standin(version, logged_in, method="claude.ai"):
        stand_in(bin_dir / "claude", f"#!{sys.executable}\nimport json, os, sys\n"
                 f"if sys.argv[1:] == ['--version']: print('{version} (Claude Code)')\n"
                 f"else:\n    json.dump(dict(os.environ), open({str(seen)!r}, 'w'))\n"
                 f"    print(json.dumps({{'loggedIn': {logged_in}, 'authMethod': '{method}', 'apiProvider': 'firstParty', "
                 f"'subscriptionType': 'max', 'email': 'never@shown.example'}}))\n")
        return doctor._ai()

    old = standin("2.1.200", True)
    assert old == [Line("fail", t("ai.old", tool="Claude Code", version="2.1.200", oldest="2.1.319"),
                        t("ai.old.fix", command="claude update"))]
    newer = standin("2.1.400", True)
    assert [line.mark for line in newer] == ["ok", "ok", "warn"] and "your Max subscription" in newer[0].text
    assert "use the subscription" in newer[1].text and "harmonify config claude_login api_key" in newer[1].text
    assert "never@shown" not in " ".join(line.text for line in newer)
    got = json.loads(seen.read_text())
    if os.name == "nt":
        got.pop("PROMPT")  # cmd.exe's own, running the stand-in's .bat
    got.pop("__CF_USER_TEXT_ENCODING", None)  # macOS adds it to every process
    assert got == ClaudeCode().env(None)  # exactly a round's environment, without the key
    monkeypatch.delenv("ANTHROPIC_API_KEY")  # with it, signed out is the environment key's login
    out = standin("2.1.319", False)
    assert out == [Line("fail", t("ai.logged_out", tool="Claude Code"),
                        t("ai.logged_out.fix", command="claude auth login"))]  # the tool's own command
    # a login harmonify can't place (a new method, a cloud provider) is never read as a subscription: it may bill
    # per use with no billing line, so migrate's start refuses it too
    unknown = Line("fail", t("ai.login_unrecognized", tool="Claude Code", what="firstParty/console",
                             command="claude auth login"), "")
    assert standin("2.1.319", True, "console") == [unknown]
    monkeypatch.setattr(doctor, "CHECKS", [c for c in doctor.CHECKS if c.name == "AI tool"])
    assert doctor.start_checks("claude") == [unknown]


def test_expired_signing_files_pause_and_a_foreign_profile_blocks(monkeypatch):
    """An expired profile is ✗ but lets a migration start (it pauses there); a profile made for another certificate
    blocks the start (hap-sign-tool would sign with it, and the phone would refuse the app)."""
    monkeypatch.setattr(doctor, "CHECKS", [c for c in doctor.CHECKS if c.name.startswith("signing")])
    put_key("0" * 16)
    expired = put_profile("1" * 16, "com.x", days=-1)
    defaults("0" * 16, "1" * 16)
    line = Line("fail", t("signing.profile_expired", date=signing.day(expired.not_after)),
                t("signing.renew_profile.fix", command=signing.command()))  # the profile alone: no new certificate
    assert line in doctor.failed(doctor.run()) and line not in doctor.start_checks()
    put_profile("2" * 16, "com.x", leaf="2" * 64)
    defaults("0" * 16, "2" * 16)
    line = Line("fail", t("signing.profile_not_cert", profile="debug.p7b"), t("signing.fix", command=signing.command()))
    assert line in doctor.failed(doctor.run()) and line in doctor.start_checks()
    config.update(lambda data: data.update(profile_mode="per_app"))  # no default profile is used: no line about it
    assert not doctor.failed(doctor.run())
    fine = lambda: [x.note for _, lines in doctor.run() for x in lines if x.text == t("signing.ok")]  # noqa: E731
    assert fine() == [""]
    monkeypatch.setitem(config.SETTINGS, "project_signing", config.PROJECT_SIGNING_SETTING)
    config.set_value("project_signing", "on")  # the row says where the files also go
    assert fine() == [t("doctor.note.project_signing")]


def test_an_emulator_migration_without_acceleration_is_refused_before_any_download(monkeypatch):
    """The virtualisation check judges the migration's own Android device, not the setting: an emulator migration on
    a computer without acceleration is refused by the early checks (before step 6b's 2 GB download), a phone
    migration only warned, whatever android_device says."""
    from harmonify.devices import emulator

    monkeypatch.setattr(emulator, "accel", lambda: (None, "linux"))
    monkeypatch.setattr(doctor, "CHECKS", [c for c in doctor.CHECKS if c.name == "virtualisation"])
    config.update(lambda data: data.update(android_device="phone"))
    assert [line.text for line in doctor.early_failures("emulator")] == [t("virt.fail.linux")]
    assert doctor.early_failures("phone") == [] and doctor.early_failures() == []
    config.update(lambda data: data.update(android_device="emulator"))
    assert doctor.start_checks(kind="phone") == []
    assert [line.mark for line in doctor._virtualisation()] == ["fail"]


def test_install_needs_only_the_setup_steps_it_uses(monkeypatch):
    """`harmonify install` starts no AI and no emulator: a removed AI tool (step 4), consent text that changed
    (step 5) or a lost emulator acceleration (step 9) never refuses it."""
    import dataclasses

    from harmonify import setup
    from harmonify.setup import ai, basics, devices, network, signing_files, tools

    every = [*basics.STEPS, *tools.STEPS, *network.STEPS, *ai.STEPS, *devices.STEPS, *signing_files.STEPS]
    monkeypatch.setattr(setup, "STEPS", [dataclasses.replace(s, check=lambda bad=s.n in (4, 5, 9): not bad)
                                         for s in every])  # conftest leaves out the required steps
    for s in setup.steps():
        setup.mark(s.n)
    setup_fail = t("doctor.setup.fail", steps=", ".join(str(setup.position(n)) for n in (4, 5, 9)))
    assert setup_fail in [line.text for _, lines in doctor.run(("blocking",), names=("setup",)) for line in lines]
    prefix = t("doctor.setup.fail", steps="")
    assert not [line.text for line in doctor.install_failures() if line.text.startswith(prefix)]
    # `harmonify format` (signing=False) only builds: no signing files (step 11), password store or phones' servers
    monkeypatch.setattr(setup, "STEPS", [dataclasses.replace(s, check=lambda bad=s.n == 11: not bad) for s in every])
    monkeypatch.setattr(secret_store, "available", lambda: "no password store")
    monkeypatch.setattr(servers, "server_program", lambda port, name: servers.Unknown("someone else's"))
    signing_only = {t("doctor.setup.fail", steps=str(setup.position(11))),
                    *(line.text for check in (doctor._signing, doctor._secrets, doctor._servers) for line in check())}
    assert signing_only <= {line.text for line in doctor.install_failures()}
    assert not signing_only & {line.text for line in doctor.install_failures(signing=False)}


def test_consent_row_hidden_while_signed_out(monkeypatch):
    """Signed out, the acknowledgement names no sign-in yet: the AI row says to sign in, the consent row shows
    nothing (never "not given yet" for a consent the customer did give)."""
    from harmonify import consent
    from harmonify.ai import backend as ai_backend

    consent.record("anthropic", "consent")
    consent.record("anthropic", "ack")
    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(False))
    assert doctor._consent() == []


def _apps(monkeypatch, apps):
    """A Mac whose Your apps pick is `apps`."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(config.SETTINGS, "source_apps", config.SOURCE_APPS_SETTING)
    config.set_value("source_apps", apps)


def test_iphone_rows(monkeypatch):
    """With an iPhone picked for iOS originals, doctor says whether one is plugged in and ready to run apps."""
    from harmonify.devices import iphone
    _apps(monkeypatch, "ios")
    monkeypatch.setitem(config.SETTINGS, "ios_device", config.IOS_DEVICE_SETTING)
    found: dict = {"phones": []}
    monkeypatch.setattr(iphone, "phones", lambda *a: found["phones"])
    assert doctor._iphone() == []  # the Simulator, by default: nothing to say
    config.set_value("ios_device", "iphone")
    assert doctor._iphone() == [Line("fail", t("iphone.none"), t("iphone.none.fix"))]
    found["phones"] = None  # devicectl didn't answer: never "none plugged in"
    assert doctor._iphone() == [Line("fail", t("iphone.unknown"), t("iphone.unknown.fix"))]
    found["phones"] = [iphone.Phone("00000000-0000000000000001", "Test iPhone", "18.7.8", developer_mode=False)]
    assert doctor._iphone() == [Line("fail", t("iphone.developer_mode", name="Test iPhone"),
                                     t("iphone.developer_mode.fix"))]
    found["phones"] = [replace(found["phones"][0], developer_mode=True)]
    assert doctor._iphone() == [Line("ok", t("iphone.ok", name="Test iPhone", version="18.7.8"))]
    iphone.save({"udid": "00000000-0000000000000002", "name": "Picked iPhone", "team": "TEAM000001"})
    assert doctor._iphone() == [Line("fail", t("iphone.none"), t("iphone.none.fix"))]  # setup's, not another one
    _apps(monkeypatch, "android")
    assert doctor._iphone() == []


def test_xcode_rows(monkeypatch):
    from harmonify.toolchain import xcode
    _apps(monkeypatch, "ios")
    app = Path("/Applications/Xcode.app")
    found = {"x": xcode.Xcode(app, "26.3", 26), "rts": [xcode.Runtime("a", "iOS 26.3", (26, 3), ()),
                                                         xcode.Runtime("b", "iOS 18.6", (18, 6), ())]}
    monkeypatch.setattr(xcode, "installed", lambda: found["x"])
    monkeypatch.setattr(xcode, "runtimes", lambda x: found["rts"])
    assert doctor._xcode() == [Line("ok", t("xcode.ok", version="26.3", path=str(app)))]
    assert doctor._simulator() == [Line("ok", t("simulator.ok", runtimes="iOS 26.3 (also iOS 18.6)"))]
    found["rts"] = []
    assert doctor._simulator() == [Line("fail", t("simulator.none", version="26.3"), t("simulator.none.fix", gb=8))]
    found["x"] = xcode.Xcode(app, "15.4", 15)
    assert doctor._xcode() == [Line("fail", t("xcode.old", version="15.4", min=16), t("xcode.old.fix"))]
    assert doctor._simulator() == []  # the Xcode line says it
    found["x"] = None
    monkeypatch.setattr(xcode, "found", lambda: False)
    assert doctor._xcode() == [Line("fail", t("xcode.none"), t("xcode.none.fix"))] and doctor._simulator() == []
    monkeypatch.setattr(xcode, "found", lambda: True)  # there, but xcodebuild refuses: never opened
    assert doctor._xcode() == [Line("fail", t("xcode.closed"), t("xcode.closed.fix"))] and doctor._simulator() == []


def test_android_only_has_no_xcode_rows(monkeypatch):
    from harmonify.toolchain import xcode
    _apps(monkeypatch, "android")
    monkeypatch.setattr(xcode, "installed", lambda: pytest.fail("Xcode looked for"))
    assert doctor._xcode() == [] and doctor._simulator() == []
    monkeypatch.setattr(sys, "platform", "linux")
    assert doctor._xcode() == [] and doctor._simulator() == []


def test_ios_only_skips_android_checks(monkeypatch):
    """No Android phone or emulator for iOS apps only; Java stays (the HarmonyOS tools need it)."""
    _apps(monkeypatch, "ios")
    monkeypatch.setattr(doctor.settings, "adb_missing", lambda: pytest.fail("adb looked for"))
    monkeypatch.setattr(doctor.emulator, "accel", lambda: pytest.fail("acceleration checked"))
    assert doctor._android_phone() == [] and doctor._virtualisation() == []
    assert "Java" in [c.name for c in doctor.CHECKS]
    assert {c.name: c.kind for c in doctor.CHECKS}.keys() >= {"Xcode", "iOS Simulator"}
    assert {c.name: c.kind for c in doctor.CHECKS}["Xcode"] == "now"  # never blocks an Android migration's start


# the screen: areas, the summary, the fix prompt


def _area_names():
    return [t(f"doctor.area.{a}") for a in doctor.AREAS]


def test_doctor_lists_every_area_with_its_mark(monkeypatch, capsys):
    """Every area every time, also when all is fine: one row each (mark, name, grey note), no heading, no summary
    line, exit 0."""
    from harmonify.cli import doctor as doctor_cli

    monkeypatch.setattr(doctor, "CHECKS", [
        Check("memory", "warning", lambda: [Line("ok", "16.0 GiB of memory", note="16.0 GiB memory")]),
        Check("free space", "warning", lambda: [Line("ok", "600.0 GB free", note="600.0 GB free")]),
        Check("notifications", "warning", lambda: [Line("ok", "Desktop notifications can be shown")],
              area="notifications")])
    assert doctor_cli.run([]) == 0
    out = capsys.readouterr().out.splitlines()
    assert [row[4:].split("  (")[0] for row in out] == _area_names()  # every area, in order, nothing else
    assert out[0] == f"[✓] {_area_names()[0]}  (16.0 GiB memory, 600.0 GB free)"
    assert all(row.startswith("[✓] ") for row in out)


def test_failing_area_opens_with_its_fix_once(monkeypatch):
    """An area's mark is its worst line's; it opens with its ✗ and ! lines, a fix two of them share said once under
    both, another under its own line, then its fine lines; no note from the fine lines."""
    from harmonify.cli import doctor as doctor_cli

    lines = [Line("ok", "No proxy", note="no proxy", area="network"),
             Line("fail", "a.example isn't reachable", "Check the proxy.", area="network"),
             Line("warn", "c.example's certificate isn't trusted", "Ask IT.", area="network"),
             Line("warn", "b.example isn't reachable", "Check the proxy.", area="network"),
             Line("warn", "Desktop notifications can't be shown", area="notifications")]
    found = {a.name: a for a in doctor.areas(lines)}
    assert found[t("doctor.area.network")].mark == "fail" and found[t("doctor.area.notifications")].mark == "warn"
    rows = doctor_cli.shown_areas(doctor.areas(lines), 80)
    i = rows.index(f"[✗] {t('doctor.area.network')}")
    assert rows[i + 1:i + 8] == ["    ✗ a.example isn't reachable.", "    ! b.example isn't reachable.",
                                 "      Check the proxy.", "    ! c.example's certificate isn't trusted.",
                                 "      Ask IT.", "    • No proxy.", f"[!] {t('doctor.area.notifications')}"]


def test_doctor_doesnt_wait_when_piped(monkeypatch, capsys):
    """Piped or in CI: the list, the count of areas with problems last, no hint line and no key read; exit 1 only
    with a ✗."""
    from harmonify.cli import doctor as doctor_cli
    from harmonify.terminal import keys

    monkeypatch.setattr(keys, "read_key", lambda *a: pytest.fail("waited for a key"))
    monkeypatch.setattr(doctor, "CHECKS", [Check("x", "now", lambda: [Line("warn", "hm", "do this")], area="phones")])
    assert doctor_cli.run([]) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == ["", "! " + t("doctor.problems_one")]
    monkeypatch.setattr(doctor, "CHECKS", [
        Check("x", "now", lambda: [Line("warn", "hm", "do this")], area="phones"),
        Check("y", "blocking", lambda: [Line("fail", "a"), Line("fail", "b")], area="java")])
    assert doctor_cli.run([]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "! " + t("doctor.problems", n=2)  # areas, not lines
    assert t("doctor.hint") not in out and "\x1b" not in out


def test_fix_prompt_lists_problems_and_limits():
    """The prompt for the user's own AI agent: every ✗ and ! line with harmonify's fix (not the ones setup does, which
    the agent leaves to the user), the limits, and nothing from the fine lines (a proxy login, a path)."""
    lines = [Line("ok", "Proxy: http://anna:hunter2@proxy:8080", area="network"),
             Line("fail", "No password store (Secret Service) is available", "Install GNOME Keyring.", area="secrets"),
             Line("fail", "Codex isn't installed", "Run harmonify setup: it installs Codex.", area="ai"),
             Line("fail", "No proxy address", "Set it: harmonify config proxy http://<host>:<port>", area="network"),
             Line("warn", "Desktop notifications can't be shown", area="notifications")]
    prompt = doctor.fix_prompt(doctor.areas(lines), "Linux, CachyOS")
    assert "(Linux, CachyOS)" in prompt and "hunter2" not in prompt and "Proxy:" not in prompt
    assert "- No password store (Secret Service) is available.\n  " + t("doctor.prompt.fix", fix="Install GNOME Keyring.") in prompt
    assert "- Codex isn't installed.\n" in prompt and "it installs Codex" not in prompt
    assert "- No proxy address.\n" in prompt and "harmonify config proxy" not in prompt  # the settings are the user's
    assert t("doctor.prompt.warning", text="Desktop notifications can't be shown") in prompt
    assert "Ask me before you install" in prompt and "`harmonify setup`" in prompt and "`harmonify doctor`" in prompt
    assert "\x1b" not in prompt


def test_copy_falls_back_to_a_file_without_a_clipboard_tool(monkeypatch, capsys):
    """In a terminal: ? shows what the prompt is, C copies it; with no clipboard tool it is saved in the migrations
    folder and its path shown."""
    import contextlib

    from test_terminal import fake_canvas

    from harmonify.cli import doctor as doctor_cli
    from harmonify.system import clipboard
    from harmonify.terminal import keys

    monkeypatch.setattr(doctor, "CHECKS", [Check("x", "blocking", lambda: [Line("fail", "a", "fix a")], area="java")])
    monkeypatch.setattr(doctor_cli.terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(sys, "stdin", open(os.devnull))
    monkeypatch.setattr(keys, "cbreak", lambda fd: contextlib.nullcontext())
    fake_canvas(monkeypatch)
    pressed = iter(["?", "c"])
    monkeypatch.setattr(keys, "read_key", lambda fd, timeout: next(pressed))
    copied = []
    monkeypatch.setattr(clipboard, "copy", lambda text: copied.append(text) or False)
    config.migrations_path().mkdir(mode=0o700, parents=True)
    assert doctor_cli.run([]) == 1
    out = capsys.readouterr().out
    saved = config.migrations_path() / "harmonify-fix-prompt.txt"
    plain = doctor_cli.terminal.SGR.sub("", out)  # the keys' names are bold: the words are the same
    assert t("doctor.hint") in plain and t("doctor.hint_less") in plain  # ? showed what C does
    assert saved.read_text(encoding="utf-8") == copied[0] and "- a.\n" in copied[0]
    assert t("doctor.saved", path=doctor_cli.terminal.short_path(saved)) in out


@pytest.mark.linux
def test_clipboard_takes_the_next_tool_when_one_fails(tmp_path, monkeypatch):
    """Linux: wl-copy (no Wayland here, say) fails, xclip gets the text; with neither, False. Stand-ins only."""
    from harmonify.system import clipboard

    got = tmp_path / "got"
    stand_in(tmp_path / "wl-copy", f"#!{sys.executable}\nimport sys; sys.exit(1)\n")
    stand_in(tmp_path / "xclip", f"#!{sys.executable}\nimport sys\nopen({str(got)!r}, 'wb').write(sys.stdin.buffer.read())\n")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert clipboard.copy("prompt ✓") and got.read_text(encoding="utf-8") == "prompt ✓"
    (tmp_path / "xclip").unlink()
    assert not clipboard.copy("prompt")


def test_a_migrations_own_ai_is_named_and_installed_by_its_installer(monkeypatch):
    """migrate --ai claude with the setting on GPT: the blocked screen's AI area names Claude, and its fix is Claude
    Code's installer (setup would install the setting's AI); the setting's own AI is setup's to install."""
    from harmonify.cli import doctor as doctor_cli

    monkeypatch.setattr(ClaudeCode, "program", lambda self: None)
    config.update(lambda data: data.update(ai="gpt"))
    [line] = doctor._ai("claude")
    assert line.fix == t("ai.missing.install", install=ClaudeCode().installer()[-1])
    rows = doctor_cli.shown_areas([a for a in doctor.areas([replace(line, area="ai")], "claude") if a.lines], 120)
    assert rows[0] == f"[✗] AI  ({t('doctor.note.ai', ai='Claude', tool='Claude Code')})"
    config.update(lambda data: data.update(ai="claude"))
    assert doctor._ai()[0].fix == t("ai.missing.fix", tool="Claude Code")


@pytest.mark.posix  # a faked macOS
def test_macos_an_intel_only_ai_tool_is_refused(tmp_path, monkeypatch):
    """macOS without Rosetta: an AI tool built for Intel Macs only (found or set) fails its check, naming it."""
    from test_host import X86_64, macho

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "rosetta", lambda: False)
    (claude := tmp_path / "claude").write_bytes(macho(X86_64))
    monkeypatch.setattr(ClaudeCode, "program", lambda self: claude)
    config.update(lambda data: data.update(ai="claude"))
    [line] = doctor._ai()
    assert (line.mark, line.text) == ("fail", t("intel_only.macos", tool=claude))


def test_an_unanswered_your_apps_is_android(monkeypatch):
    """A Mac that hasn't answered Your apps yet is set up for Android apps: no Xcode row, no exit 1."""
    from harmonify.toolchain import xcode
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(config.SETTINGS, "source_apps", config.SOURCE_APPS_SETTING)
    monkeypatch.setattr(xcode, "installed", lambda: pytest.fail("Xcode looked for"))
    assert config.get("source_apps") == ("android", "default") and config.source_apps() == "android"
    assert doctor._xcode() == [] and doctor._simulator() == []


def test_a_simctl_that_cant_answer_says_open_xcode(monkeypatch):
    """simctl failing or timing out isn't "no runtimes": doctor says to open Xcode, never the download."""
    from harmonify.toolchain import xcode
    _apps(monkeypatch, "ios")
    monkeypatch.setattr(xcode, "installed", lambda: xcode.Xcode(Path("/Applications/Xcode.app"), "26.3", 26))
    monkeypatch.setattr(xcode, "runtimes", lambda x: None)
    assert doctor._simulator() == [Line("fail", t("simulator.unknown", version="26.3"), t("simulator.unknown.fix"))]
