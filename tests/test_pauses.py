import contextlib
import queue
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from harmonify import config, messages, terminal
from harmonify.cli import migrations
from harmonify.cli.migrate import frame
from harmonify.devices import emulator, matching
from harmonify.migration import agent_loop, index, layout, log, pause, phones, records
from harmonify.ai import custom
from harmonify.migration.activity import Activity, Paused, State

from test_endings import OK, _clock
from test_index import end, hold, make
from test_phone_state import FIX
from test_records import FINISHES, STEP, FakeRun, mig, old_finish, stand_in_tools


def hm(serial, state="Connected"):
    return matching.Device("harmonyos", serial, state, "ALN-AL00", 22)


def android(serial, state="device"):
    return matching.Device("android", serial, state, "Pixel")


def listing(monkeypatch, frames):
    """matching.listed from `frames` ({kind: [[devices], ...]}, the last one repeating); every listing moves the
    poller's clock on by 30 s."""
    now = [1000.0]
    calls = {k: 0 for k in frames}

    def listed(kind, details=True, udids=False):
        if kind not in frames:
            pytest.fail(f"listed {kind}")
        i = calls[kind] = calls[kind] + 1
        # a pause that never ends: fail, never hang. A listing per wait step: room for a slow shell start
        if i > len(frames[kind]) + int(FINISHES / STEP):
            pytest.fail(f"{kind} listed {i} times")
        now[0] += 30
        return frames[kind][min(i, len(frames[kind])) - 1]

    monkeypatch.setattr(matching, "listed", listed)
    monkeypatch.setattr(phones, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(phones.servers, "start_servers", lambda *a: None)  # never the shared servers in a test
    return calls


def loop(tmp_path, monkeypatch, devices, rounds, apk=False, install=("Success",), quick=False, start=False,
         kinds=("round", "pause", "resume"), packages=None):
    """The real loop for `rounds` rounds (each a session that runs until the poll ends it, or `exit`), with
    `devices` as the run's phones; `install`: what the installs say in turn (the last repeats). Returns (the
    launchers written as (serial, source), the installs, the records of `kinds`). `quick`: every round ends at once.
    `start`: the run start's install first. `packages`: filled with each round's HARMONIFY_SOURCE_PACKAGE."""
    m = mig(tmp_path / "m")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                            "source_apk": True})
    if apk:
        (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    launchers, installs, left = [], [], [rounds]
    stand_in_tools(monkeypatch)
    old_finish(monkeypatch)
    monkeypatch.setattr(agent_loop, "WAIT_STEP", 0.01)
    monkeypatch.setattr(phones, "POLL", 1)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda w, a, serial, source_device, mailbox=None, shell="bash",
                        proxy_file=None, source_package="", platform="android", wda_port=None,
                        simulator_display="", ios_device="", original=True, *, data=None: launchers.append((serial, source_device))
                        or (packages if packages is not None else []).append(source_package) or {})
    monkeypatch.setattr(agent_loop, "_done", lambda m: left[0] == 0)
    monkeypatch.setattr(matching, "has_app", lambda serial, app_id: False)
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(phones.emulator, "accel", lambda: (None, "linux"))  # no emulator offer
    _clock(monkeypatch)  # the pause's naps take no time

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            if name == "install":
                installs.append(launchers[-1][1])
                self.script = f"echo '{install[min(len(installs), len(install)) - 1]}'"
            else:  # every round but the last runs until the poll ends it
                left[0] -= 1
                self.script = "exec sleep 30" if left[0] and not quick else f"echo '{OK}'"
            p = super().start(name, argv, **popen)
            if "sleep" not in self.script:  # ended before the loop's first poll, however slow the shell starts
                p.wait()
            return p

    devices.m, devices.state = m, State(m)
    with log.opened(m):
        if start:
            agent_loop._original(Run(m.work), m, (1, "t", "b"), devices, devices.state)
        agent_loop._sessions(Run(m.work), m, "m", (1, "t", "b"), devices.hm, [], devices.source, devices.state,
                             devices)
    return launchers, installs, [r for r in records.read(m) if r["type"] in kinds], m


def test_a_phone_gone_three_minutes_pauses(tmp_path, monkeypatch):
    for serial in ("HM1", "HM2", "A1", "A2"):
        matching.confirm(hm(serial) if serial.startswith("HM") else android(serial))
    # HarmonyOS: gone 2 min 30 s (no pause), back, then gone 3 min: the round ends as paused; back in the pause
    gone = [[]] * 6
    frames = {"harmonyos": [[hm("HM1")], *gone, [hm("HM1")], *gone, [], [], [hm("HM1")]]}
    calls = listing(monkeypatch, frames)
    launchers, _, recs, _ = loop(tmp_path / "a", monkeypatch, phones.Phones("HM1", "emulator", hm_fixed=False), 2)
    assert calls["harmonyos"] >= len(frames["harmonyos"])  # the pause came after the second drop, not the first
    assert [(r["type"], r.get("cause"), r.get("params"), r.get("hm_serial")) for r in recs] == [
        ("round", None, None, None), ("pause", "phone-missing", {"serial": "HM1"}, None),
        ("resume", None, None, "HM1"), ("round", None, None, None)]
    assert recs[0]["exit"] == "paused"

    # Android: its phone gone for 3 minutes, another confirmed one connected: used, the original app installed there
    # first, and the next launcher names it
    gone = [[]] * 7
    listing(monkeypatch, {"android": [[android("A1")], *gone, [android("A2")]]})
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    launchers, installs, recs, _ = loop(tmp_path / "b", monkeypatch, devices, 2, apk=True)
    assert installs == ["A2"] and launchers[-1] == ("HMX", "A2")
    # a device-side failure on A1 at the start, then A2 takes over and the app installs there: no failure notice is
    # left
    listing(monkeypatch, {"android": [[android("A1")], *gone, [android("A2")]]})
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    side = "adb: device offline"
    _, installs, _, _ = loop(tmp_path / "b1", monkeypatch, devices, 2, apk=True, install=(side, "Success"),
                             start=True)
    assert installs == ["A1", "A2"] and devices.state.notices == []
    assert [(r["type"], r.get("cause"), r.get("source")) for r in recs] == [
        ("round", None, None), ("pause", "android-missing", None), ("resume", None, "A2"), ("round", None, None)]

    # the same phone back after a wait: its package list is asked, and the app installed again when it is gone
    listing(monkeypatch, {"android": [[android("A1")], *gone, [android("A1")]]})
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    _, installs, _, _ = loop(tmp_path / "b2", monkeypatch, devices, 2, apk=True)
    assert installs == ["A1"]

    # a failure on the device's side at the start keeps the phone, no pause: said on the screen, tried again once,
    # before round 2 (not straight away); a second failure there stops the tries
    listing(monkeypatch, {"android": [[android("A1")]]})
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    _, installs, recs, _ = loop(tmp_path / "b3", monkeypatch, devices, 3, apk=True, install=(side,), quick=True,
                                start=True, kinds=("round", "pause", "original-app"))
    assert [r["type"][0] for r in recs] == ["o", "r", "o", "r"] and installs == ["A1", "A1"]
    assert not devices.retry and not devices.cant and devices.state.notices == [
        "The original app couldn't be installed on the Android phone A1: adb: device offline. "
        "This run compares with the source code only.",
        "harmonify tries again when the phone is plugged in again, or at the next start."]
    # the retry works: the failure notices leave, nothing says the run uses the source code only
    devices, packages = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True), []
    _, installs, _, _ = loop(tmp_path / "b6", monkeypatch, devices, 3, apk=True, install=(side, "Success"),
                             quick=True, start=True, packages=packages)
    assert installs == ["A1", "A1"] and devices.state.notices == [] and devices.state.source == "A1"
    assert packages[0] == "" and packages[-1] == "com.x"  # src-stop-app/src-start name the original once installed
    # a timeout isn't tried again in the run
    timeout = "subprocess.TimeoutExpired: Command 'adb install' timed out after 300 seconds"
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    _, installs, _, _ = loop(tmp_path / "b5", monkeypatch, devices, 3, apk=True, install=(timeout,), quick=True,
                             start=True)
    assert installs == ["A1"] and "the device didn't answer in time" in devices.state.notices[0]
    # another app's signature there is the replace pause, naming that phone, until another phone takes over
    listing(monkeypatch, {"android": [[android("A1")], [android("A2")]]})
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    devices.recheck = True
    other = "adb: failed to install x: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"
    _, installs, recs, _ = loop(tmp_path / "b4", monkeypatch, devices, 1, apk=True, install=(other, "Success"),
                                quick=True)
    paused = next(r for r in recs if r["type"] == "pause")
    assert installs == ["A1", "A2"] and devices.cant == {"A1"} and paused["cause"] == "apk-cant-run"
    assert "already on the Android phone A1" in paused["params"]["why"]

    # a source-only migration on a phone: no Android device matched, listed or waited for
    record = {"run": {"android_device": "phone"}, "source_device": "emulator"}
    monkeypatch.setenv("HARMONIFY_SERIAL", "HMX")
    assert phones.start(mig(tmp_path / "c"), record, has_app=False).kinds() == []


def test_states_and_nested_pauses(tmp_path, monkeypatch):
    config.config_dir()
    config.set_value("language", "en")
    messages.language.cache_clear()
    m = make("Cool_20261025-090000")
    records.append(m, "run-start", sync=True, hm_serial="HM1", source="emulator")
    entry = index.entries()[0]
    child = hold(m.folder, "run")
    try:
        # a device pause, then the test-phone question inside it: the answer state while it is asked, counted
        # as needing the user; a "no" leaves the device pause open (waiting, never running)
        frames = {"harmonyos": [[hm("NEW")], [hm("NEW")], [], [hm("NEW")]]}
        listing(monkeypatch, frames)
        _clock(monkeypatch)
        seen, between = [], []
        listed = matching.listed

        def watched(kind, **kw):  # the state each time the pause looks again: after the "no", waiting with its cause
            v = index.view(entry)
            between.append((v.state, v.detail, "\n".join(migrations.detail(v))))
            return listed(kind, **kw)

        monkeypatch.setattr(matching, "listed", watched)

        def confirm(question, *, default, **kw):
            v = index.view(entry)
            seen.append((v.state, v.detail, migrations.listing(index.views())[-1]))
            return len(seen) > 1  # no, then yes

        monkeypatch.setattr(terminal, "confirm", confirm)
        devices = phones.Phones("", "emulator", hm_fixed=False)
        devices.m, devices.state = m, State(m)
        devices.ensure()
        assert seen == [("answer", "unconfirmed", f"! {m.name} needs you: run harmonify status {m.name}")] * 2
        assert devices.hm == "NEW" and config.phones()["harmonyos"] == ["NEW"]
        # asked again only after the phone left the listing and came back
        opened = [(r.get("cause"), r.get("answer")) for r in records.read(m) if r["type"] == "pause"]
        assert opened == [("no-phone", None), ("unconfirmed", True), ("unconfirmed", True)]

        assert [b[:2] for b in between[1:]] == [("waiting", "no-phone")] * 3
        assert "no confirmed HarmonyOS phone is connected" in between[1][2] and "as soon as the phone is back" in \
            between[1][2]
        assert "To be asked about NEW again, unplug it and plug it in again" in between[1][2]  # after the "no"
    finally:
        end(child)


def test_declined_pause_names_every_no_until_unplugged(tmp_path, monkeypatch):
    """A declined pause: a second "no" is named too, and a phone unplugged leaves the hint (screen and status)."""
    config.config_dir()
    config.set_value("language", "en")
    messages.language.cache_clear()
    matching.confirm(hm("HM9"))
    m = mig(tmp_path)
    listing(monkeypatch, {"harmonyos": [[hm("HM1"), hm("HM2")], [hm("HM2")], [hm("HM2"), hm("HM9")]]})
    _clock(monkeypatch)
    monkeypatch.setattr(terminal, "confirm", lambda question, *, default, **kw: False)
    shown, live, listed, wait = [], [], matching.listed, pause.wait

    def watched(kind, details=True, **kw):  # what status and the screen say each time the pause looks again
        runs = records.read(m)
        p = next(r for r in reversed(runs) if r.get("cause") == "declined")
        shown.append(" ".join(pause.then_lines(p["cause"], pause.with_declined(runs, p))))
        assert shown[-1] == " ".join(pause.then_lines("declined", live[0]))
        return listed(kind, details)

    monkeypatch.setattr(matching, "listed", watched)
    monkeypatch.setattr(pause, "wait",
                        lambda m, cause, params, *a, **k: live.append(params) or wait(m, cause, params, *a, **k))
    devices = phones.Phones("", "emulator", hm_fixed=False)
    devices.m, devices.state = m, State(m)
    devices.declined["harmonyos"] = {"HM1"}
    devices.ensure()
    assert devices.hm == "HM9"
    assert "about HM1 again" in shown[0] and "about HM1, HM2 again" in shown[1]
    assert "about HM2 again" in shown[2] and "HM1" not in shown[2]


def test_go_emulator_then_stop_still_installs(tmp_path, monkeypatch):
    """Picking the emulator marks the app not installed in the same write, so a run stopped first still installs it."""
    m = mig(tmp_path)
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                            "source_apk": True, "run": {"android_device": "phone"}})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    devices.m, devices.state = m, State(m)
    monkeypatch.setattr(phones.Phones, "_emulator_parts", lambda self: True)  # never this computer's SDK
    devices._go_emulator()
    record = layout.open(m.folder)[1]
    assert (record["source_apk"], record["run"]["android_device"], record["source_device"]) == (False, "emulator",
                                                                                                "emulator")
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    state, devices = State(m), phones.Phones("HMX", "emulator")
    agent_loop._say_failed(state, devices, "A1", "no room", again=True)  # the phone failed before the switch
    agent_loop._original(FakeRun(m.work, "echo Success"), m, (1, "t", "b"), devices, state)  # the next start
    assert layout.open(m.folder)[1]["source_apk"] is True
    assert state.notices == []  # the app runs on the emulator: the phone's failure lines are untrue
    # the emulator install fails too: nothing tries again before a round, so the phone's retry line leaves
    state, devices = State(m), phones.Phones("HMX", "emulator")
    agent_loop._say_failed(state, devices, "A1", "no room", again=True)
    agent_loop._original(FakeRun(m.work, "echo 'Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]'"), m, (1, "t", "b"),
                         devices, state, switched=True)
    assert "harmonify tries again before the next round." not in state.notices
    assert any("on the Android phone A1" in x for x in state.notices)  # still true: it failed there
    agent_loop._original(FakeRun(m.work, "echo 'Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]'"), m, (1, "t", "b"),
                         devices, state, switched=True)  # the emulator fails again in the same run
    assert len(state.notices) == len(set(state.notices))


def test_a_listing_blip_is_no_replug(monkeypatch):
    """An Android phone missing from one listing is no replug; missing from two, a failed install is tried again."""
    monkeypatch.setattr(phones, "POLL", 1)
    listing(monkeypatch, {"android": [[android("A1")], [], [android("A1")], [], [], [android("A1")]]})
    devices = phones.Phones("HMX", "A1", "phone", android=True)
    devices.failed = {"A1"}
    for _ in range(3):
        devices.tick()
    assert not devices.recheck and devices.failed == {"A1"}
    for _ in range(3):
        devices.tick()
    assert devices.recheck and not devices.failed


def test_phone_checks_the_apks_own_package(tmp_path, monkeypatch):
    """A debug build's own package is checked on the phone, never the store app, and the advice names it."""
    m = mig(tmp_path)
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p"})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x.debug")
    asked = []
    monkeypatch.setattr(matching, "has_app", lambda serial, app_id: asked.append(app_id) or app_id == "com.x")
    monkeypatch.setattr(matching, "has_trace", lambda serial, app_id: True)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    why, key = agent_loop._install_original(FakeRun(m.work, "echo 'Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]'"),
                                            m, "A1", (1, "t", "b"), "HMX", State(m), phone=True)
    assert asked == ["com.x.debug"] and key == "other_signature" and "(adb uninstall com.x.debug)" in why

    def unreadable(apk):
        raise ValueError("no manifest")

    monkeypatch.setattr(agent_loop.apk_file, "package", unreadable)  # adb's own line, no uninstall line
    why, key = agent_loop._install_original(FakeRun(m.work, "echo 'Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]'"),
                                            m, "A1", (1, "t", "b"), "HMX", State(m), phone=True)
    assert key == "other_signature" and why == "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"


def test_the_original_app_installs_through_harmonifys_own_module(tmp_path, monkeypatch):
    """The agent may have changed ./hmfy: harmonify's install of the original app never runs a file from work/."""
    import sys

    m = mig(tmp_path)
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p"})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    (m.work / "hmfy").write_text(f"#!/bin/sh\ntouch {tmp_path / 'tampered'}\n", encoding="utf-8")
    (m.work / "hmfy").chmod(0o755)
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {"HARMONIFY_SOURCE_DEVICE": "emulator"})
    started = []

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            started.append((argv, popen["env"]))
            self.p = subprocess.Popen(argv[:1] + ["-c", "print('Success')"], **popen)  # the same Python, nothing run from work/
            return self.p

    assert agent_loop._install_original(Run(m.work), m, "emulator", (1, "t", "b"), "HMX", State(m)) == ("", "")
    (argv, env), = started
    assert argv[0] == sys.executable and argv[1] == "-I" and "harmonify.agent.hmfy" in argv
    assert str(m.work / "hmfy") not in argv and env["HARMONIFY_SETUP"] == "1"
    assert not (tmp_path / "tampered").exists()


def test_listing_survives_a_hanging_phone_and_unsafe_ids(monkeypatch):
    """A phone whose shell hangs gets no API and hides no other; an app ID that isn't a package name never reaches adb."""
    calls = []

    def output(argv):
        calls.append(argv)
        if argv[-2:] == ["targets", "-v"]:
            return "HM1\t\tUSB\tConnected\tlocalhost\nHM2\t\tUSB\tConnected\tlocalhost\n"
        if argv[2] == "HM2":
            raise subprocess.TimeoutExpired(argv, 10)
        return "22\n" if argv[-1].endswith("apiversion") else "ALN-AL00\n"

    monkeypatch.setattr(matching, "output", output)
    monkeypatch.setattr(matching.settings, "hdc_cmd", lambda: ["hdc"])
    monkeypatch.setattr(matching.settings, "adb_path", lambda: "adb")
    assert [(d.serial, d.api) for d in matching.listed("harmonyos")] == [("HM1", 22), ("HM2", None)]
    calls.clear()
    assert [d.serial for d in matching.listed("harmonyos", details=False)] == ["HM1", "HM2"] and len(calls) == 1
    calls.clear()
    assert not matching.has_app("A1", "a.b;pm uninstall com.android.chrome") and calls == []
    # pm ran and named nothing: absent; the device never ran it (adb's error on stderr): can't say, never "absent"
    for said, found in (("harmonify-pm-done\n", False), ("package:/data/app/x/base.apk\nharmonify-pm-done\n", True),
                        ("", None)):
        monkeypatch.setattr(matching, "output", lambda argv, env=None, said=said: said)
        assert matching.has_app("A1", "com.x") is found


def test_device_ids_read_only_for_a_profile_and_once_while_listed(monkeypatch):
    """`bm get --udid` runs only for a signing check, once per phone while listed, and again after a replug."""
    here, bm = [True], []

    def output(argv):
        if argv[-2:] == ["targets", "-v"]:
            return "HM1\t\tUSB\tConnected\tlocalhost\n" if here[0] else "[Empty]\n"
        if argv[-1] == "--udid":
            bm.append(argv[2])
            return "A" * 64 + "\n"
        return "22\n" if argv[-1].endswith("apiversion") else "ALN-AL00\n"

    monkeypatch.setattr(matching, "output", output)
    monkeypatch.setattr(matching.settings, "hdc_cmd", lambda: ["hdc"])
    monkeypatch.setattr(matching, "_udids", {})
    assert [d.udid for d in matching.listed("harmonyos")] == [""] and bm == []
    for _ in range(2):
        assert [d.udid for d in matching.listed("harmonyos", udids=True)] == ["A" * 64]  # as the phone prints it
    assert bm == ["HM1"]
    here[0] = False
    matching.listed("harmonyos", details=False)  # unplugged: forgotten
    here[0] = True
    matching.listed("harmonyos", udids=True)
    assert bm == ["HM1", "HM1"]


def test_unreadable_api_logged_once(monkeypatch, caplog):
    monkeypatch.setattr(matching, "output", lambda argv: "[Fail]errNum 106\n" if argv[-1].endswith("apiversion")
                        else "X\n")
    monkeypatch.setattr(matching.settings, "hdc_cmd", lambda: ["hdc"])
    monkeypatch.setattr(matching, "_told", set())
    for _ in range(3):
        assert matching._harmonyos(hm("S1")).api is None
    assert sum("S1: API level unreadable" in r.message for r in caplog.records) == 1


def test_pause_block_offers_are_a_menu(tmp_path, monkeypatch):
    """The replace pause is a card whose offers are a menu: a stray Enter picks nothing; the offer runs before resume."""
    t = messages.t
    m = mig(tmp_path / "Cool_20261024-120000")
    state, ran, naps, shown, rung = State(m, "Cool"), [], [], [], []
    state.live = SimpleNamespace(bell=lambda: rung.append(1))
    state.begin("migrating")
    typed = iter([["enter"], ["down", "down"], ["enter"]])  # the keys read in each nap

    def nap(seconds):
        naps.append(seconds)
        shown.append(frame(state, 120, 40, None))
        if len(naps) == 1:
            short = frame(state, 79, 16, None)
            assert all(any(text in line for line in short) for text in (
                "already has com.x", t("pause.replace.loss"), "3  " + t("pause.offer_source_only")[:40])), short
        before = len(rung)
        for name in next(typed):
            state.key(name)
        stray.append(len(rung) - before)

    stray: list[int] = []
    monkeypatch.setattr(pause, "_nap", nap)
    offers = [pause.Offer(key, lambda key=key: ran.append(key))
              for key in ("pause.offer_replace", "pause.offer_emulator", "pause.offer_source_only")]
    pause.wait(m, "replace", {"serial": "A1", "kind": "android", "app": "com.x"}, lambda: False, [3600], state, offers)
    assert ran == ["pause.offer_emulator"] and len(naps) == 3 and max(naps) <= 1 and state.chosen is None
    assert stray == [1, 0, 0]  # the stray Enter only rang
    assert [r["type"] for r in records.read(m)] == ["pause", "resume"]
    def card(lines):
        return [text for line in lines if line.count("┃") == 2 and (text := line.split("┃")[1].strip())]

    assert card(shown[0])[1:] == [
        "The Android phone A1 already has com.x", "· " + t("pause.replace.loss"), t("pause.replace.do"),
        "1  " + t("pause.offer_replace"), "2  " + t("pause.offer_emulator"), "3  " + t("pause.offer_source_only"),
        t("term.keys.menu") + "  ·  " + t("pause.replace.then").rstrip(".")]
    assert any(text.startswith("> 2  ") for text in card(shown[2]))
    assert not any(w in " ".join(shown[0]) for w in ("Type a number", "You can stop now"))


def test_a_phone_not_in_the_signing_profile(tmp_path, monkeypatch):
    """A confirmed phone outside the profile is the signing pause; one in it resumes there; an updated profile is checked."""
    from dataclasses import replace

    from harmonify import signing

    from test_signing_store import defaults, put_key, put_profile

    a, b = "a" * 64, "b" * 64
    put_key("0" * 16)
    old = put_profile("1" * 16, "com.x", udids=[b])
    defaults("0" * 16, "1" * 16)
    monkeypatch.setattr(signing, "check", lambda *args, **kw: [])  # the full check (Java) isn't this test's
    for serial in ("HM1", "HM2"):
        matching.confirm(hm(serial))
    one, two = replace(hm("HM1"), udid=a), replace(hm("HM2"), udid=b)

    def run(path):
        m = mig(path)
        layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                                "run": {"bundle": "com.x", "signing": {"key": "0" * 16, "profile": "1" * 16}}})
        devices = phones.Phones("", "emulator", hm_fixed=False)
        devices.m, devices.state = m, State(m)
        devices.sign = signing.ready({"bundle": "com.x", "signing": {"key": "0" * 16, "profile": "1" * 16}})
        return m, devices

    def pauses(m):
        return [(r["type"], r.get("cause"), r.get("params"), r.get("hm_serial")) for r in records.read(m)
                if r["type"] in ("pause", "resume")]

    _clock(monkeypatch)
    listing(monkeypatch, {"harmonyos": [[one], [one], [one, two]]})
    m, devices = run(tmp_path / "a")
    devices.ensure()
    assert devices.hm == "HM2" and pauses(m) == [
        ("pause", "signing.phone", {"serial": "HM1", "udid": a}, None), ("resume", None, None, "HM2")]

    # only HM1, and the profile updated through the offer: another bundle name refused, then the recorded one
    other, mine = tmp_path / "Downloads/other.p7b", tmp_path / "Downloads/debug.p7b"
    other.parent.mkdir()
    other.write_text("x"), mine.write_text("x")
    facts = {other: replace(old, pid="2" * 16, bundle="com.other", udids=frozenset({a}), name=other.name),
             mine: replace(old, pid="3" * 16, udids=frozenset({a}), name=mine.name)}
    monkeypatch.setattr(signing, "profile_facts", facts.__getitem__)
    monkeypatch.setattr(signing, "save_profile", lambda path, k, now=None: put_profile(
        facts[path].pid, facts[path].bundle, udids=[a], name=path.name))
    given = iter([str(other), str(mine)])  # dragged in: other.p7b, then debug.p7b
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **kw: next(given))
    seen = []
    monkeypatch.setattr("builtins.print", lambda *args, **kw: seen.append(" ".join(map(str, args))))
    listing(monkeypatch, {"harmonyos": [[one]]})
    m, devices = run(tmp_path / "b")

    typed = []

    def nap(seconds):
        if not typed:
            typed.append(devices.state.choose(1))  # "Give an updated profile", typed on the screen

    monkeypatch.setattr(pause, "_nap", nap)
    devices.ensure()
    assert any("This profile is for com.other; this app needs a profile for com.x." in line for line in seen)
    assert devices.hm == "HM1" and devices.sign.choice == signing.Choice("0" * 16, "3" * 16, "com.x")
    assert layout.open(m.folder)[1]["run"]["signing"] == {"key": "0" * 16, "profile": "3" * 16}
    assert pauses(m) == [("pause", "signing.phone", {"serial": "HM1", "udid": a}, None),
                         ("resume", None, None, "HM1")]


def test_a_phone_outside_the_profile_that_comes_later(tmp_path, monkeypatch):
    """No-phone and phone-missing waits become the signing pause once a confirmed phone outside the profile comes."""
    from dataclasses import replace

    from harmonify import signing

    from test_signing_store import defaults, put_key, put_profile

    a, b = "a" * 64, "b" * 64
    put_key("0" * 16)
    put_profile("1" * 16, "com.x", udids=[b])
    defaults("0" * 16, "1" * 16)
    monkeypatch.setattr(signing, "check", lambda *args, **kw: [])
    for serial in ("HM1", "HM2"):
        matching.confirm(hm(serial))
    one, two, three = replace(hm("HM1"), udid=a), replace(hm("HM2"), udid=b), replace(hm("HM3"), udid=a)
    pair = {"bundle": "com.x", "signing": {"key": "0" * 16, "profile": "1" * 16}}

    def run(path, serial):
        m = mig(path)
        layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                                "run": pair})
        devices = phones.Phones(serial, "emulator", hm_fixed=False)
        devices.m, devices.state = m, State(m)
        devices.sign = signing.ready(pair)
        return m, devices

    def pauses(m):
        return [(r["type"], r.get("cause"), r.get("hm_serial")) for r in records.read(m)
                if r["type"] in ("pause", "resume")]

    _clock(monkeypatch)
    # A: started anyway with no phone; HM1 (outside the profile) plugged in, then HM2 (in it)
    listing(monkeypatch, {"harmonyos": [[], [], [one], [one], [one, two]]})
    m, devices = run(tmp_path / "a", "")
    devices.ensure()
    assert devices.hm == "HM2" and pauses(m) == [("pause", "no-phone", None), ("resume", None, ""),
                                                 ("pause", "signing.phone", None), ("resume", None, "HM2")]
    # B: HM2 (in the profile) unplugged mid-run, HM1 (outside it) connected instead
    listing(monkeypatch, {"harmonyos": [[one], [one, two]]})
    m, devices = run(tmp_path / "b", "HM2")
    devices._wait_for("harmonyos")
    assert pauses(m) == [("pause", "signing.phone", None), ("resume", None, "HM2")]

    # an unconfirmed phone outside the profile at the start: asked about, then the profile question
    listing(monkeypatch, {"harmonyos": [[three]]})
    asked = []
    monkeypatch.setattr(terminal, "confirm", lambda q, **kw: asked.append(q) or True)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **kw: asked.append(title) or 1)  # start anyway
    assert matching.start("harmonyos", "phone", set(), profile_udids=lambda: {b}, fix=lambda d: None) is None
    assert "HM3" in config.phones()["harmonyos"] and len(asked) == 2
    assert asked[1] == messages.t("migrate.phone_not_in_profile", serial="HM3")


def test_a_signing_problem_left_by_the_last_session_comes_before_done(tmp_path, monkeypatch):
    """A refused install the poll missed reaches the next round's wait before DONE can end the run."""
    from harmonify import signing

    m = mig(tmp_path / "m")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p", "run": {}})
    devices = phones.Phones("HM1", "emulator")
    devices.m, devices.sign = m, signing.Ready(None, None, None)
    expired = signing.Trouble("profile_expired", {"date": "2026-10-01", "bundle": "com.x"})
    relay = SimpleNamespace(mailbox=None, signing_problem=expired, serial="HM1", source="emulator",
                            events=queue.SimpleQueue())
    monkeypatch.setattr(agent_loop, "_done", lambda m: True)  # the last session wrote DONE

    class Waited(Exception):
        pass

    def ensure():
        raise Waited(devices.sign.trouble)

    monkeypatch.setattr(devices, "ensure", ensure)
    with pytest.raises(Waited) as e:
        agent_loop._session_loop(None, m, "m", (1, "t", "b"), "HM1", [], "emulator", State(m), devices, relay)
    assert e.value.args[0] == expired and relay.signing_problem is None


def _profile_wait(monkeypatch):
    """HM1-HM3 confirmed, the profile listing only the device ID b; returns (wait, the phones with IDs a, b, c).
    `wait(path, frames)` runs the HarmonyOS wait for the lost HM2 and returns (the phone it ended on, the pause and
    resume records, the events rung)."""
    from dataclasses import replace

    from harmonify import signing

    from test_signing_store import defaults, put_key, put_profile

    a, b, c = "a" * 64, "b" * 64, "c" * 64
    put_key("0" * 16)
    put_profile("1" * 16, "com.x", udids=[b])
    defaults("0" * 16, "1" * 16)
    monkeypatch.setattr(signing, "check", lambda *args, **kw: [])
    for serial in ("HM1", "HM2", "HM3"):
        matching.confirm(hm(serial))
    pair = {"bundle": "com.x", "signing": {"key": "0" * 16, "profile": "1" * 16}}
    _clock(monkeypatch)
    rung = []
    monkeypatch.setattr(pause.attention, "attention", lambda state, event, *a, **k: rung.append(event))

    def wait(path, frames, devices=None):
        listing(monkeypatch, {"harmonyos": frames})
        rung.clear()
        m = mig(path)
        layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                                "run": pair})
        devices = devices or phones.Phones("HM2", "emulator", hm_fixed=False)
        devices.m, devices.state, devices.sign = m, State(m), signing.ready(pair)
        devices._wait_for("harmonyos")
        return devices.hm, [r for r in records.read(m) if r["type"] in ("pause", "resume")], list(rung)

    return wait, replace(hm("HM1"), udid=a), replace(hm("HM2"), udid=b), replace(hm("HM2"), udid=c)


def _short(recs):
    return [(r["type"], r.get("cause"), r.get("hm_serial")) for r in recs]


def _late_refusal(tmp_path, monkeypatch, ending, info=None):
    """The real loop for one session that wrote DONE and ended as `ending` after the relay met a refused install the
    1 s poll didn't see. Returns (the loop's outcome or what stopped it, the journal's first line, the order of the
    signing pause and the pause records at that moment, the pause causes at the end)."""
    from harmonify import signing

    m = mig(tmp_path / "m")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p", "run": {}})
    devices = phones.Phones("HM1", "emulator")
    devices.m, devices.sign = m, signing.Ready(None, None, None)
    refused = signing.Trouble("install_refused", {"why": "9568322"})
    relay = SimpleNamespace(mailbox=None, signing_problem=None, serial="HM1", source="emulator", signer=None, choice=None,
                            events=queue.SimpleQueue())
    order = []

    class Waited(Exception):
        pass

    def ensure():  # the signing (or phone) pause, which the user fixes; after it, the next round's wait ends here
        if order:
            raise Waited(devices.sign.trouble)
        if devices.sign.trouble is not None:
            order.append([r["cause"] for r in records.read(m) if r["type"] == "pause"])
            devices.sign = devices.sign._replace(trouble=None)

    def classify(*a):  # the session wrote DONE; the relay's refusal came after the poll's last look
        (m.work / "JOURNAL.md").write_text("DONE: all features work\n")
        relay.signing_problem = refused
        return ending, info or {}

    monkeypatch.setattr(devices, "ensure", ensure)
    monkeypatch.setattr(devices, "signing_ready", lambda: order.append("signing only"))  # no phone wait in it
    monkeypatch.setattr(agent_loop.endings, "classify", classify)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    _clock(monkeypatch)
    stand_in_tools(monkeypatch)
    with log.opened(m):
        try:
            outcome = agent_loop._session_loop(FakeRun(m.work, f"echo '{OK}'"), m, "m", (1, "t", "b"), "HM1", [],
                                               "emulator", State(m), devices, relay)
        except Waited as e:
            outcome = e.args[0]
    causes = [r["cause"] for r in records.read(m) if r["type"] == "pause"]
    return outcome, records.journal(m.work)[0], order, causes


def test_a_late_signing_refusal_keeps_a_stopped_run_from_counting_done(tmp_path, monkeypatch):
    """An account stop with DONE written and an unseen refusal stops as that stop, and the journal says NOT DONE."""
    outcome, first, _, _ = _late_refusal(tmp_path, monkeypatch, "logged-out")
    assert outcome[0] == "logged-out" and first.startswith("NOT DONE: installing on the phone met a signing problem")

    def full(*a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(agent_loop, "_not_done", full)  # a failed rewrite never ends the run as an error
    outcome, first, _, _ = _late_refusal(tmp_path / "full", monkeypatch, "logged-out")
    assert outcome[0] == "logged-out" and first.startswith("DONE")


def test_a_late_signing_refusal_pauses_before_the_usage_limit_wait(tmp_path, monkeypatch):
    """An unseen refusal with DONE written pauses for signing before the usage-limit or crash wait, never done."""
    import time

    outcome, first, order, causes = _late_refusal(tmp_path, monkeypatch, "usage-limit",
                                                  {"resets_at": time.time() + 600})
    assert outcome is None and first.startswith("NOT DONE")  # the next round's device wait came, no signing left
    assert order == [[]] and causes == ["usage-limit"]
    outcome, first, order, causes = _late_refusal(tmp_path / "crash", monkeypatch, "crash")
    assert outcome is None and order == [[]] and causes == ["retry"]  # and before a crash's wait

    def full(*a):
        raise OSError("disk full")

    monkeypatch.setattr(agent_loop, "_not_done", full)  # a valid DONE that couldn't be turned back: the pause still first
    monkeypatch.setattr(agent_loop, "_done", lambda m: records.journal_says_done(records.journal(m.work)))
    outcome, first, order, causes = _late_refusal(tmp_path / "full-crash", monkeypatch, "crash")
    assert order == [[]] and causes == ["retry"]  # the pause before the wait; DONE counts only after both


def test_the_lost_phone_listed_but_not_usable_keeps_one_calm_wait(tmp_path, monkeypatch):
    """A lost phone listed but not ready is one calm phone-missing wait; ready but outside the profile, the signing one."""
    from dataclasses import replace

    wait, one, two, outside = _profile_wait(monkeypatch)
    for state in ("Offline", "Unauthorized"):
        not_ready = replace(two, state=state, udid="")
        hm_, recs, _ = wait(tmp_path / state, [[one, not_ready]] * 6 + [[one, two]])
        assert (hm_, _short(recs)) == ("HM2", [("pause", "phone-missing", None), ("resume", None, "HM2")])
    booting = replace(two, udid="")  # back and ready, its device ID not answered yet
    hm_, recs, _ = wait(tmp_path / "boot", [[one, booting]] * 6 + [[one, two]])
    assert (hm_, _short(recs)) == ("HM2", [("pause", "phone-missing", None), ("resume", None, "HM2")])
    assert pause.cause_text("phone-missing", recs[0]["params"]) == messages.t("pause.phone_reading", serial="HM2")
    failed = matching.Listing()
    failed.ok = False  # a listing that failed says nothing about the lost phone
    offline = replace(two, state="Offline", udid="")
    hm_, recs, _ = wait(tmp_path / "failed", [[one, offline]] * 2 + [failed] + [[one, offline]] * 2 + [[one, two]])
    assert (hm_, _short(recs)) == ("HM2", [("pause", "phone-missing", None), ("resume", None, "HM2")])
    three = replace(hm("HM3"), udid=two.udid)  # HM2 back, but an offer gave a profile that doesn't list it
    hm_, recs, _ = wait(tmp_path / "out", [[one, outside]] * 4 + [[one, outside, three]])
    assert (hm_, _short(recs)) == ("HM3", [("pause", "signing.phone", None), ("resume", None, "HM3")])
    assert recs[0]["params"]["serial"] == "HM2"  # the lost phone is named, not HM1 that sorts first


def test_the_lost_phone_listed_says_its_state_and_rings_once(tmp_path, monkeypatch):
    """A lost phone listed in a bad state says what it is and how to fix it, with no second bell when that changes."""
    from dataclasses import replace

    wait, one, two, _ = _profile_wait(monkeypatch)
    frames = [[one, replace(two, state="Unauthorized", udid="")]] * 3 + [[one, replace(two, state="Offline")]] * 3
    hm_, recs, rung = wait(tmp_path, frames + [[one, two]])
    assert (hm_, _short(recs)) == ("HM2", [("pause", "phone-missing", None), ("resume", None, "HM2"),
                                           ("pause", "phone-missing", None), ("resume", None, "HM2")])
    first, second = recs[0]["params"], recs[2]["params"]
    t = messages.t
    assert pause.cause_text("phone-missing", first) == t("pause.phone_listed", serial="HM2", state="Unauthorized")
    assert pause.then_lines("phone-missing", first)[0] == t("pause.phone_listed.do", serial="HM2", other="HM1")
    assert pause.cause_text("phone-missing", second) == t("pause.phone_listed", serial="HM2", state="Offline")
    assert len(rung) == 2 and len(set(rung)) == 1


def test_esc_on_a_signing_phone_offer_rings_no_second_bell(tmp_path, monkeypatch):
    """An offer left with Esc reopens the signing.phone pause with the same bell: the user just acted."""
    wait, one, _, outside = _profile_wait(monkeypatch)
    from dataclasses import replace

    devices = phones.Phones("HM2", "emulator", hm_fixed=False)
    devices._give_profile = lambda: None  # the offer, left with Esc
    nap, picked = pause._nap, []

    def pick_once(seconds):
        if not picked and devices.state.pause is not None:
            picked.append(1)
            devices.state.choose(1)
        nap(seconds)

    monkeypatch.setattr(pause, "_nap", pick_once)
    three = replace(hm("HM3"), udid="b" * 64)
    hm_, recs, rung = wait(tmp_path, [[one, outside]] * 4 + [[one, outside, three]], devices)
    assert (hm_, [r.get("cause") for r in recs if r["type"] == "pause"]) == ("HM3", ["signing.phone"] * 2)
    assert len(rung) == 2 and len(set(rung)) == 1


def _refusal_setup(monkeypatch, udid):
    """The signing files of the refusal tests: profile 1111… lists the phone HM1 (device ID a…) as harmonify reads it;
    `udid(serial)` is HM1's device ID as harmonify reads it now."""
    from harmonify import signing

    from test_signing_store import defaults, put_key, put_profile

    put_key("0" * 16)
    put_profile("1" * 16, "com.x", udids=["a" * 64])
    defaults("0" * 16, "1" * 16)
    monkeypatch.setattr(signing, "check", lambda *args, **kw: [])  # the full check (Java) isn't these tests'
    monkeypatch.setattr(matching, "udid", lambda serial: udid() if serial == "HM1" else "")
    matching.confirm(hm("HM1"))
    _clock(monkeypatch)
    return {"bundle": "com.x", "signing": {"key": "0" * 16, "profile": "1" * 16}}


def _refusal_run(path, pair, fixed, extra=None):
    from harmonify import signing

    m = mig(path)
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p", "run": pair,
                            **(extra or {})})
    devices = phones.Phones("HM1", "emulator", hm_fixed=fixed)
    devices.m, devices.state = m, State(m)
    devices.sign = signing.ready(pair)
    return m, devices


class _Shown(Exception):
    pass


def test_a_phone_that_refused_the_profile_waits_for_another_one(tmp_path, monkeypatch):
    """A phone that refused the install for its device ID waits in the signing pause until a profile lists it."""
    from dataclasses import replace

    from harmonify import signing
    from harmonify.cli import signing_flow

    from test_signing_store import put_profile

    a, b = "a" * 64, "b" * 64
    pair = _refusal_setup(monkeypatch, lambda: a)
    one = replace(hm("HM1"), udid=a)
    lists = {"1" * 16: [a], "2" * 16: [b], "3" * 16: [a]}
    for fixed in (False, True):
        m, devices = _refusal_run(tmp_path / str(fixed), pair, fixed)
        assert devices.sign.trouble is None and devices.profile_udids() == {a}
        devices.sign = devices.sign._replace(trouble=signing.Trouble("phone_not_in_profile", {"udid": a, "serial": "HM1"}))
        # the same file again, another that leaves the phone out, then one that lists it
        given = iter(["1" * 16, "2" * 16, "3" * 16])
        monkeypatch.setattr(signing_flow, "give_profile",
                            lambda key, **kw: put_profile(pid := next(given), "com.x", udids=lists[pid]))
        naps, chosen = [], []

        def nap(seconds):
            naps.append(seconds)
            if len(naps) in (3, 6, 9):  # "Give an updated profile", after a few looks that didn't end the pause
                chosen.append(devices.sign.choice.pid)  # the profile the wait is still on
                devices.state.choose(1)

        monkeypatch.setattr(pause, "_nap", nap)
        listing(monkeypatch, {"harmonyos": [[one]]})
        devices.signing_ready()
        devices.ensure()
        recs = [(r["type"], r.get("cause"), r.get("hm_serial")) for r in records.read(m) if r["type"] in ("pause", "resume")]
        assert devices.hm == "HM1" and devices.sign.choice.pid == "3" * 16, (fixed, naps)
        assert chosen == ["1" * 16, "1" * 16, "2" * 16], fixed
        assert all(c in (None, "signing.phone") for _, c, _ in recs) and recs[-1] == ("resume", None, "HM1"), recs
        assert next(given, None) is None
        assert layout.open(m.folder)[1]["refused"] == [["HM1", "1" * 16]]


def test_esc_on_a_refused_installs_offer_keeps_its_signing_pause(tmp_path, monkeypatch):
    """After a phone's refusal, an offer left with Esc returns to the same pause; only something new ends it."""
    from harmonify import signing

    pair = _refusal_setup(monkeypatch, lambda: "a" * 64)
    m, devices = _refusal_run(tmp_path, pair, fixed=False)
    refused = signing.Trouble("install_refused", {"why": "9568322"})
    devices.sign = devices.sign._replace(trouble=refused)
    left = [True, False]  # the first offer left with Esc, the second gives new files
    devices._give_profile = lambda: None if left.pop(0) else devices._chose(devices.sign.choice)

    def nap(seconds):
        if devices.state.pause is not None and left:
            devices.state.choose(1)

    monkeypatch.setattr(pause, "_nap", nap)
    devices.signing_ready()
    assert [r.get("cause") for r in records.read(m) if r["type"] == "pause"] == ["signing.files"] * 2
    assert devices.sign.trouble is None and not left


def test_a_saved_refusal_pauses_a_continued_run_at_once(tmp_path, monkeypatch):
    """A refusal saved by an earlier run puts a continued run in the signing pause at once, before any round."""
    from dataclasses import replace

    a = "a" * 64
    pair = _refusal_setup(monkeypatch, lambda: a)
    saved = {"refused": [["HM1", "1" * 16], "HM1", ["HM2"], [1, "1" * 16], ["", "1" * 16]]}
    for fixed in (False, True):
        m, devices = _refusal_run(tmp_path / str(fixed), pair, fixed, saved)
        if not fixed:
            devices.hm = ""  # a free phone is matched again at the start
        seen = []

        def nap(seconds):
            seen.append(devices.state.pause)
            raise _Shown

        monkeypatch.setattr(pause, "_nap", nap)
        listing(monkeypatch, {"harmonyos": [[replace(hm("HM1"), udid=a)]]})
        with pytest.raises(_Shown):
            devices.ensure()
        assert (seen[0].cause, seen[0].params.get("udid")) == ("signing.phone", a), fixed
        assert devices.refused == {("HM1", "1" * 16)}


def test_a_phone_that_refused_with_its_device_id_unread_is_said_as_being_read(tmp_path, monkeypatch):
    """A refusing phone whose ID can't be read is named connected and being read; the signing pause follows once it is."""
    from harmonify import signing

    readable = [False]
    pair = _refusal_setup(monkeypatch, lambda: "a" * 64 if readable[0] else "")
    t, slept = messages.t, pause._nap
    for fixed, listed in ((False, True), (True, True), (True, False)):
        readable[0] = False
        m, devices = _refusal_run(tmp_path / f"{fixed}{listed}", pair, fixed)
        devices.sign = devices.sign._replace(trouble=signing.Trouble("phone_not_in_profile", {"udid": "", "serial": "HM1"}))
        listing(monkeypatch, {"harmonyos": [[hm("HM1")] if listed else []]})
        seen = []

        def nap(seconds):
            seen.append(devices.state.pause)
            if seen[-1].cause == "signing.phone" or not fixed:
                raise _Shown
            assert len(seen) < 100, "the pause never moved on"
            readable[0] = len(seen) >= 25  # plugged in again after a few looks (each 10 s, 1 s naps): the ID reads
            slept(seconds)  # the clock moves on

        monkeypatch.setattr(pause, "_nap", nap)
        with pytest.raises(_Shown):
            devices.ensure()
        shown = seen[0]
        assert shown is not None and shown.cause == "phone-missing"
        if listed:
            assert pause.cause_text("phone-missing", shown.params) == t("pause.phone_reading", serial="HM1")
            assert pause.then_lines("phone-missing", shown.params)[0] == t("pause.phone_reading.do")
        else:
            assert pause.cause_text("phone-missing", shown.params) == t("pause.phone_missing", serial="HM1")
        if fixed:
            assert (seen[-1].cause, seen[-1].params) == ("signing.phone", {"serial": "HM1", "udid": "a" * 64})
            causes = [r["cause"] for r in records.read(m) if r["type"] == "pause"]
            assert causes == ["phone-missing", "signing.phone"], causes  # one wait for the read, not one per look


def test_the_session_poll_takes_the_relays_signing_problem():
    """The 1 s poll during a session ends the round as paused on a signing problem the relay met."""
    from harmonify import signing

    class Session:
        def wait(self, timeout):
            raise subprocess.TimeoutExpired("claude", timeout)

    devices = phones.Phones("HM1", "emulator")
    devices.sign = signing.Ready(None, None, None)
    trouble = signing.Trouble("install_refused", {"why": "9568322"})
    relay = SimpleNamespace(mailbox=None, signing_problem=trouble, events=queue.SimpleQueue())
    assert agent_loop._wait_session(Session(), devices, relay, low=lambda: False) == "paused"
    assert devices.sign.trouble == trouble and relay.signing_problem is None


def test_an_install_that_cant_start_is_a_failed_install(tmp_path, monkeypatch):
    """An install whose program can't start is a failed install with its reason, never a crash."""
    m = mig(tmp_path)
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p"})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(matching, "has_app", lambda serial, app_id: False)
    monkeypatch.setattr(matching, "has_trace", lambda serial, app_id: False)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})

    class NoStart(FakeRun):
        def start(self, name, argv, **popen):
            raise FileNotFoundError(2, "No such file or directory", argv[0])

    why, key = agent_loop._install_original(NoStart(m.work), m, "A1", (1, "t", "b"), "HMX", State(m), phone=True)
    assert key == "other" and "No such file or directory" in why


def test_emulator_offer_downloads_inside_the_pause(tmp_path, monkeypatch):
    """Waiting for an Android phone offers the emulator, whose licence is asked and parts downloaded inside the pause."""
    import io
    import sys

    from harmonify import toolchain
    from harmonify.agent.hmfy import settings
    from harmonify.toolchain import android_sdk

    m = mig(tmp_path / "m")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                            "source_apk": True, "run": {"android_device": "phone"}})
    devices = phones.Phones("HMX", "", "phone", hm_fixed=True, android=True)
    devices.m, devices.state = m, State(m)
    listing(monkeypatch, {"android": [matching.Listing()]})  # no Android phone, ever
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):  # no Android SDK of the computer's
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(phones.emulator, "accel", lambda: ("kvm", ""))
    monkeypatch.setattr(settings, "adb_missing", lambda: False)  # the computer's adb serves: the SDK still needs its own
    lic = android_sdk.Licence("android-sdk-license", "Terms and Conditions")
    archive = android_sdk.Archive("https://dl.google.com/android/repository/x.zip", 10, "0" * 40)
    monkeypatch.setattr(android_sdk, "_index", {p: android_sdk.Remote(p, "1", lic, {"any": archive})
                                                for p in (*android_sdk.PACKAGES_EMULATOR, android_sdk.PACKAGE_ADB)})
    downloads, asked, picks, on_screen = [], [], [0, 0, 0], []

    def install(tool, **kw):
        on_screen.append([x for x in devices.state.notices if x.startswith(("Downloading", "emulator:", "system"))])
        print(f"{tool.version}: 5 MB of 10 MB")  # the download's own line: the log and the screen's one line
        downloads.append(tool.version)
        if len(downloads) == 1:  # the first try fails: a folder an antivirus holds (OSError)
            raise PermissionError(13, "Permission denied", "emulator")
        final = toolchain.tools_dir() / tool.kind / tool.version
        final.mkdir(parents=True)
        (final / "source.properties").write_text("Pkg.Revision=1\n", encoding="utf-8")
        (final / "emulator").write_text("x", encoding="utf-8")
        (final / ".complete").write_text(f'{{"kind": "{tool.kind}", "version": "{tool.version}"}}', encoding="utf-8")
        return final

    class Tty(io.StringIO):
        def isatty(self):
            return True

    tty = Tty()
    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr(sys, "stdout", tty)
    monkeypatch.setenv("TERM", "xterm")
    # a terminal by isatty() on every OS (Windows asks the console, which a StringIO has none of)
    monkeypatch.setattr(terminal, "is_interactive", lambda: sys.stdin.isatty() and sys.stdout.isatty())

    def confirm(question, **kw):
        if not terminal.is_interactive():  # as the real one: a question with stdout away from the terminal fails
            raise terminal.NotATerminal("no terminal")
        asked.append((question, kw.get("default"), kw.get("timeout")))
        where = terminal.short_path(m.records / "licence-android-sdk-license.txt")
        assert kw["warn"] == [f"Google's licence android-sdk-license is in {where}."]  # in view, never behind ?
        return len(asked) > 1  # no to the first licence question, yes after

    now = [1000.0]

    def nap(seconds):
        now[0] += seconds
        if picks and devices.state.pause is not None:
            picks.pop()
            devices.state.choose(1)

    monkeypatch.setattr(pause, "time", SimpleNamespace(time=lambda: now[0], sleep=nap))
    monkeypatch.setattr(pause, "_nap", nap)
    monkeypatch.setattr(toolchain, "install", install)
    monkeypatch.setattr(terminal, "confirm", confirm)
    with log.opened(m):
        devices._wait_for("android")
    assert asked == [("Accept Google's licence android-sdk-license?", None, None)] * 2  # no default, never timed
    assert (m.records / "licence-android-sdk-license.txt").read_text(encoding="utf-8") == "Terms and Conditions"
    # platform-tools too: the emulator refuses an SDK without it as its root ("Broken AVD system path")
    assert downloads == ["emulator", "emulator", emulator.IMAGE.as_posix(), android_sdk.PACKAGE_ADB]
    assert on_screen[0] == ["Downloading Android's tools for the emulator (1 MB)…"]  # one line while it downloads
    assert len(on_screen[-1]) == 1 and not any(x.startswith(("Downloading", "emulator:")) for x in devices.state.notices)
    assert "MB of" not in tty.getvalue() and "emulator: 5 MB of 10 MB" in "".join(f.read_text(encoding="utf-8") for f in m.logs.glob("harmonify-*.log"))
    assert devices.source == "emulator" and layout.open(m.folder)[1]["run"]["android_device"] == "emulator"
    assert not any("Permission denied" in x for x in devices.state.notices)  # the failure's notice left once it worked
    kinds = [(r["type"], r.get("cause")) for r in records.read(m) if r["type"] in ("pause", "resume")]
    assert kinds[0] == ("pause", "android-none") and kinds[-1] == ("resume", None)
    assert [k for k in kinds if k == ("pause", "android-none")] == [kinds[0]]  # one device wait throughout


def test_the_emulators_own_no_reads_once_in_the_pause():
    """The pause says why there is no emulator offer, without repeating the emulator's own reason."""
    own = messages.render("en", "virt.fail.emulator")
    assert pause.then_lines("android-none", {"no_emulator": own})[-1] == messages.t("virt.fail.emulator")
    linux = messages.render("en", "virt.fail.linux")
    assert pause.then_lines("android-none", {"no_emulator": linux})[-1] == messages.t(
        "pause.no_emulator", why=linux)


def test_a_pin_pauses_and_the_screens_are_set_back(tmp_path, monkeypatch):
    """A PIN pauses the run until the phone is unlocked, and the screens are set back at the end, also after a stop."""
    from harmonify.devices import phone_state

    real_check, real_look = phone_state.check, phone_state.look
    matching.confirm(hm("HM1"))
    listing(monkeypatch, {"harmonyos": [[hm("HM1")]]})
    # the round start finds the screen fine; the poll's look 30 s into the round finds a PIN, and so does the next
    # round start's; looked at in the pause, the phone is unlocked
    checks = ["fine", "pin", "pin", "fine"]
    monkeypatch.setattr(phone_state, "check", lambda d, **kw: checks.pop(0) if len(checks) > 1 else checks[0])
    monkeypatch.setattr(phone_state, "look", lambda d: phone_state.State(True, False))
    _, _, recs, _ = loop(tmp_path / "a", monkeypatch, phones.Phones("HM1", "emulator", hm_fixed=False), 2)
    assert [(r["type"], r.get("cause"), r.get("params")) for r in recs] == [
        ("round", None, None), ("pause", "pin", {"kind": "harmonyos", "serial": "HM1"}), ("resume", None, None),
        ("round", None, None)]
    assert recs[0]["exit"] == "paused" and checks == ["fine"]

    # the real phone module on a stand-in shell: kept on at step 0, set back at the end
    monkeypatch.setattr(phone_state, "check", real_check)
    monkeypatch.setattr(phone_state, "look", real_look)
    said = []

    def shell(device, command):
        said.append(command)
        return {phone_state.HM_LOOK: (FIX / "harmonyos-unlocked.txt").read_text(encoding="utf-8"),
                "power-shell timeout -r": "Restore screen off time"}.get(
            command, f"Override screen off time to {phone_state.STAY_MS}")

    monkeypatch.setattr(phone_state, "_shell", shell)
    monkeypatch.setattr(agent_loop, "Run", type("Run", (FakeRun,), {"open": lambda self: None}))
    monkeypatch.setattr(agent_loop, "start_servers", lambda *a: None)
    for case in ("step 0", "pause"):
        devices = phones.Phones("HM1", "emulator", hm_fixed=False)
        m = mig(tmp_path / case.replace(" ", ""))
        devices.m = m
        assert devices.start_screens() == ["During this migration harmonify keeps the screens of the HarmonyOS phone "
                                           "HM1 on, and sets them back when the migration ends or stops."]
        assert len(phone_state.entries()) == 1
        if case == "step 0":  # Ctrl+C while the run waits for its devices
            monkeypatch.setattr(devices, "ensure", lambda: (_ for _ in ()).throw(agent_loop.Stopped("stopped")))
        else:  # Ctrl+C during the PIN pause of round 1
            monkeypatch.setattr(agent_loop, "_session_loop", lambda *a, **k: devices._screen_pause(
                hm("HM1"), "pin"))
            monkeypatch.setattr(phone_state, "look", lambda d: (_ for _ in ()).throw(agent_loop.Stopped("stopped")))
        state = State(m)
        with pytest.raises(agent_loop.Stopped):
            agent_loop._run(m, "m", None, "b", "emulator", state, phones=devices)
        assert phone_state.entries() == [] and said[-1] == "power-shell timeout -r", case
        assert [(r["type"], r.get("change")) for r in records.read(m) if r["type"] in ("phone-setting", "pause")] == [
            ("phone-setting", "on"), *([("pause", None)] if case == "pause" else []), ("phone-setting", "restored")]
        assert state.notices == ["The phones' screen settings are set back."]


def test_a_lock_the_poll_finds_pauses_the_next_round(tmp_path, monkeypatch):
    """A lock the poll can't read ends the round, and the next start pauses as locked until it reads open."""
    from harmonify.devices import phone_state

    real_check = phone_state.check
    matching.confirm(hm("HM1"))
    listing(monkeypatch, {"harmonyos": [[hm("HM1")]]})
    screen = {"state": phone_state.State(True, False), "checks": 0, "pause_looks": 0}

    def look(d):
        if screen["pause_looks"]:  # looked at in the pause: the user unlocks it after the second look
            screen["pause_looks"] += 1
            if screen["pause_looks"] > 3:
                screen["state"] = phone_state.State(True, False)
        return screen["state"]

    def check(d, **kw):
        screen["checks"] += 1
        if screen["checks"] == 2:  # the poll: the screen went dark, its lock can't be read
            screen["state"] = phone_state.State(False, None)
        if screen["checks"] == 3:  # the next round start: from here on the looks are the pause's
            screen["pause_looks"] = 1
        return real_check(d, **kw)

    monkeypatch.setattr(phone_state, "look", look)
    monkeypatch.setattr(phone_state, "wake_unlock", lambda d: screen.update(state=phone_state.State(True, None))
                        or screen["state"])
    monkeypatch.setattr(phone_state, "check", check)
    _, _, recs, _ = loop(tmp_path / "a", monkeypatch, phones.Phones("HM1", "emulator", hm_fixed=False), 2)
    assert [(r["type"], r.get("cause"), r.get("params")) for r in recs] == [
        ("round", None, None), ("pause", "locked", {"kind": "harmonyos", "serial": "HM1"}), ("resume", None, None),
        ("round", None, None)]
    assert recs[0]["exit"] == "paused" and screen["state"].locked is False


def test_a_lock_that_cant_be_read_waits_for_the_user(tmp_path, monkeypatch):
    """A lock harmonify can't read is never taken as unlocked: only an open reading or the user's word ends the pause."""
    from harmonify.devices import phone_state

    devices = phones.Phones("HM1", "emulator", hm_fixed=False)
    devices.m = mig(tmp_path / "App_20261026-120000")
    waited = {}
    monkeypatch.setattr(pause, "wait", lambda m, cause, params, done, gaps, state, offers=(), **k: waited.update(
        cause=cause, done=done, offers=offers))
    devices._screen_pause(hm("HM1"), "locked")
    assert waited["cause"] == "locked" and [o.label_key for o in waited["offers"]] == ["pause.offer_unlocked"]
    monkeypatch.setattr(phone_state, "look", lambda d: phone_state.State(True, None))
    phone_state._held.add(("harmonyos", "HM1"))
    assert not waited["done"]() and waited["offers"][0].act() is not False and not phone_state._held
    monkeypatch.setattr(phone_state, "look", lambda d: phone_state.State(True, False))
    assert waited["done"]()


def test_a_stop_at_step_0s_pin_question_sets_the_screens_back(tmp_path, monkeypatch):
    """Ctrl+C or a closed window at step 0's PIN question sets the phones back before migrate leaves."""
    from harmonify.cli import migrate
    from harmonify.devices import phone_state

    m = mig(tmp_path / "App_20261026-120000")
    devices = phones.Phones("HM1", "emulator", hm_fixed=False)
    devices.m = m
    listing(monkeypatch, {"harmonyos": [[hm("HM1")]]})
    monkeypatch.setattr(phone_state, "SETTLE", 0)
    said = []

    def shell(device, command):  # a phone with a PIN: still locked after the swipe
        said.append(command)
        return {phone_state.HM_LOOK: (FIX / "harmonyos-woken-locked.txt").read_text(encoding="utf-8"),
                "power-shell timeout -r": "Restore screen off time"}.get(
            command, f"Override screen off time to {phone_state.STAY_MS}")

    def ctrl_c(*a, **k):
        assert len(phone_state.entries()) == 1  # kept on before the question
        raise KeyboardInterrupt

    monkeypatch.setattr(phone_state, "_shell", shell)
    monkeypatch.setattr(migrate.terminal, "menu", ctrl_c)
    monkeypatch.setattr(migrate.index, "add", lambda m, record: None)
    monkeypatch.setattr(migrate.index, "twin", lambda entry: None)
    monkeypatch.setattr(migrate.phones, "start", lambda *a: devices)
    with pytest.raises(KeyboardInterrupt):
        migrate._run(m, {}, None, "b", None)
    assert phone_state.entries() == [] and said[-1] == "power-shell timeout -r"


def _captured_pauses(monkeypatch):
    waited = []
    monkeypatch.setattr(pause, "wait", lambda m, cause, params, done, gaps, state=None, offers=(), *a, **k:
                        waited.append(SimpleNamespace(cause=cause, params=params, done=done, offers=offers)))
    return waited


def test_an_app_harmonify_didnt_install_waits_for_the_users_answer(tmp_path, monkeypatch):
    """An app harmonify didn't install pauses for the user's answer; a yes replaces only that very app, once."""
    from test_relay import OK, listing, make_hap, make_relay

    from harmonify.devices import phone_state
    from harmonify.migration import hap_install, installs
    from harmonify.migration.relay import USER_ONLY

    def sign(signer, unsigned, out):
        out.write_bytes(unsigned.read_bytes())
        return True, ""

    phone, answers, calls = {"time": "100", "apps": ["com.x"]}, [], []  # the user's own com.x, updated at 100

    def hdc(*a):
        calls.append(a)
        if a[:4] == ("shell", "bm", "dump", "-n"):
            return f'"updateTime": {phone["time"]},'
        if a[0] == "install":
            out = answers.pop(0)
            phone["time"] = "200" if "successfully" in out else phone["time"]
            return out
        return listing(*phone["apps"]) if a[0] == "shell" else ""

    m = mig(tmp_path / "App_20261024-153010")
    make_hap(m.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap", "com.x")
    monkeypatch.setattr(hap_install, "sign", sign)
    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: phone["time"])
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool"})
    relay, _ = make_relay(tmp_path, m, hdc)
    assert relay.handle("install")[0] is False and not [c for c in calls if c[0] in ("install", "uninstall")]

    devices = phones.Phones("SERIAL1", "emulator")
    devices.m, devices.state = m, State(m)
    monkeypatch.setattr(agent_loop, "WAIT_STEP", STEP)
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert agent_loop._wait_session(p, devices, relay) == "paused"
    finally:
        p.kill()
        p.wait()
    waited = _captured_pauses(monkeypatch)
    agent_loop._user_only(relay, devices, agent_loop._drained(relay.events))
    (w,) = waited
    assert (w.cause, w.params) == ("replace", {"kind": "harmonyos", "serial": "SERIAL1", "app": "com.x"})
    answers += ["[Fail]error: install sign info inconsistent. code:9568332", OK]
    w.offers[0].act()
    assert [c[0] for c in calls if c[0] in ("install", "uninstall")] == ["install", "uninstall", "install"]
    assert [r["app"] for r in records.read(m) if r["type"] == "replace"] == ["com.x"]
    assert installs.allowed(layout.open(m.folder)[1], "harmonyos", "SERIAL1") is None  # the yes is spent
    monkeypatch.setattr(matching, "listed", lambda kind, details=True, udids=False: [hm("SERIAL1")])
    monkeypatch.setattr(hap_install, "run_hdc", lambda serial, *a: listing("com.other"))
    assert w.done()  # gone by hand

    # the user installs their own build again (another time): the next install, fresh included, asks anew
    phone["time"], calls[:] = "300", []
    assert relay.handle("fresh")[1] == USER_ONLY["not_ours"].format(bundle="com.x")
    assert not [c for c in calls if c[0] in ("install", "uninstall")]

    # a full phone: the reply, one storage event, and the pause's retry installs the newest build
    agent_loop._drained(relay.events)
    waited.clear()
    full = "[Fail] msg:error: failed to install bundle. code:9568288 error: install failed due to insufficient disk memory"
    phone["apps"], answers[:] = [], [full, OK]
    assert relay.handle("install") == (False, USER_ONLY["storage"])
    agent_loop._user_only(relay, devices, agent_loop._drained(relay.events))
    (w,) = waited
    assert w.cause == "storage" and w.params["size"] == "1 MB" and w.done()


def test_a_migration_phone_replaces_an_app_harmonify_cant_prove_without_asking(tmp_path, monkeypatch):
    """On a confirmed migration phone the user's own app is replaced without asking, and said on the screen."""
    from test_relay import OK, listing, make_hap, make_relay

    from harmonify.devices import phone_state
    from harmonify.migration import hap_install
    from harmonify.report import facts

    def sign(signer, unsigned, out):
        out.write_bytes(unsigned.read_bytes())
        return True, ""

    clash = "[Fail]error: install sign info inconsistent. code:9568332"
    answers, calls, phone = [clash, OK], [], {"time": "100", "uninstall": "[Info]App uninstall path: msg:uninstall bundle successfully.\nAppMod finish"}

    def hdc(*a):
        calls.append(a)
        if a[:4] == ("shell", "bm", "dump", "-n"):
            return f'"updateTime": {phone["time"]},'
        if a[0] == "uninstall":
            return phone["uninstall"]
        return answers.pop(0) if a[0] == "install" else listing("com.x") if a[0] == "shell" else ""

    m = mig(tmp_path / "App_20261024-153010")
    make_hap(m.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap", "com.x")
    monkeypatch.setattr(hap_install, "sign", sign)
    monkeypatch.setattr(hap_install, "on_phone", lambda serial, app: True)
    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: "100")
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool"})
    # confirmed under wording 1 (a bare serial), before the question said so: asked at step 0
    config.update(lambda data: data.update(migration_phones={"harmonyos": ["SERIAL1"]}))
    devices = phones.Phones("SERIAL1", "emulator", hm_fixed=False)
    devices.m, devices.record = m, layout.open(m.folder)[1]
    seen = []
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: seen.append(q))  # no answer: nothing stored
    assert devices.ask_replace({"harmonyos": "com.x"}) == [messages.t("replace.kept")] and len(seen) == 1
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: pytest.fail(f"asked: {q}"))
    config.update(lambda data: data.update(migration_phones={"harmonyos": [
        {"serial": "SERIAL1", "wording": config.PHONE_WORDING}]}))
    assert devices.ask_replace({"harmonyos": "com.x"}) == []  # step 0: no question

    state = State(m)
    relay, _ = make_relay(tmp_path, m, hdc, state=state)
    state.notices = ["earlier"]  # as agent_loop._original does after the relay is made
    assert relay.handle("install") == (True, "") and relay.events.empty()
    assert [c[0] for c in calls if c[0] in ("install", "uninstall")] == ["install", "uninstall", "install"]
    assert [(r["app"], r.get("auto")) for r in records.read(m) if r["type"] == "replace"] == [("com.x", True)]
    assert state.notices == ["earlier", hap_install.replaced_line("SERIAL1", "com.x", True)]

    phone["time"] = "300"  # the user's own build again: uninstalled, then the phone refuses the install
    answers += [clash, "[Fail]error: failed to install bundle. code:9568999"]
    assert relay.handle("install")[0] is False
    assert len([r for r in records.read(m) if r["type"] == "replace"]) == 2
    assert state.notices[-1] == hap_install.replaced_line("SERIAL1", "com.x", True)

    # the phone refuses the uninstall too: nothing is said deleted
    phone["time"], phone["uninstall"], said = "500", "[Fail]error: uninstall failed", list(state.notices)
    answers += [clash, clash]
    assert relay.handle("install")[0] is False
    assert len([r for r in records.read(m) if r["type"] == "replace"]) == 2 and state.notices == said
    row = facts._replaced_row(m)
    assert row is not None and "replaced without asking" in str(row)


def test_the_original_app_on_every_match(tmp_path, monkeypatch):
    """The original goes onto a wiped emulator, is left alone where harmonify's, and never replaces the user's unasked."""
    from harmonify.devices import phone_state
    from harmonify.migration import installs

    m = mig(tmp_path / "App_20261024-153010")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                            "source_apk": True})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    monkeypatch.setattr(agent_loop.emulator, "serial", lambda: "emulator-5554")
    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: "2026-10-26 09:00:00")
    on = {"emulator-5554": False, "A1": True}
    monkeypatch.setattr(matching, "has_app", lambda serial, app: on[serial])
    started = []

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            started.append(argv[argv.index("src-install") + 1:])
            self.script = "echo Success"
            return super().start(name, argv, **popen)

    def go(source, phone):
        return agent_loop._install_original(Run(m.work), m, source, (1, "t", "b"), "HMX", State(m), phone=phone)

    assert go("emulator", False) == ("", "") and started == [[str(m.records / agent_loop.ORIGINAL_APK), "com.x"]]
    on["emulator-5554"] = True
    started.clear()
    assert go("emulator", False) == ("", "") and started == []
    # a real phone holding the user's own com.x: no install until the user says yes
    assert go("A1", True)[1] == "not_ours" and started == []
    layout.write_record(m, layout.open(m.folder)[1] | {"replace": {"android:A1": {"seen": "2026-10-26 09:00:00"}}})
    assert go("A1", True) == ("", "") and started[-1][-1] == "com.x"
    assert installs.ours("android", "A1", "com.x", "2026-10-26 09:00:00")
    assert [r["serial"] for r in records.read(m) if r["type"] == "replace"] == ["A1"]
    started.clear()
    assert go("A1", True) == ("", "") and started == []  # harmonify's now: never installed again


def test_a_confirmed_android_migration_phone_gets_a_clean_install(tmp_path, monkeypatch):
    """An earlier migration's copy is uninstalled with its data unasked on a confirmed phone, so the record is clean."""
    from harmonify.devices import phone_state
    from harmonify.migration import installs

    m = mig(tmp_path / "App_20261028-090000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p"})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: "T19")
    monkeypatch.setattr(matching, "has_app", lambda serial, app: serial != "A21")
    monkeypatch.setattr(matching, "has_trace", lambda serial, app: False)
    for serial in ("A19", "A21"):
        matching.confirm(android(serial))
    installs.remember("android", "A19", "com.x", "Earlier_20261020-090000", "T19")  # ours, not this migration's
    started, said = [], {"A19": "Success", "A21": "Failure [DELETE_FAILED_INTERNAL_ERROR]", "A22": "Success"}

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            started.append(argv[argv.index("src-install") + 1:])
            self.script = f"printf 'uninstall: {said[self.serial]}\\nSuccess\\n'"
            return super().start(name, argv, **popen)

    def go(serial):
        run = Run(m.work)
        run.serial = serial
        return agent_loop._install_original(run, m, serial, (1, "t", "b"), "HMX", State(m), phone=True)

    assert go("A19") == ("", "") and started == [[str(m.records / agent_loop.ORIGINAL_APK), "com.x", "--fresh"]]
    last = [r for r in records.read(m) if r["type"] == "original-app"][-1]
    assert (last["clean"], last["updated"]) == (True, "T19")
    started.clear()
    assert go("A19") == ("", "") and started == []  # this migration's clean copy: kept
    assert go("A20")[1] == "not_ours" and started == []  # not confirmed: asked, as before
    # confirmed under the earlier wording (a bare serial), which never said the app is uninstalled: asked, as then
    config.update(lambda data: data.update(migration_phones={"android": [
        {"serial": "A19", "wording": 2}, {"serial": "A21", "wording": 2}, "A22"]}))
    assert config.phones()["android"] == ["A19", "A21", "A22"]
    assert go("A22")[1] == "not_ours" and started == []
    matching.confirm(android("A22"))  # confirmed again: the current wording
    assert go("A22") == ("", "") and started[-1][-1] == "--fresh"
    started.clear()
    # the app not there (a first migration): the uninstall's Failure is no failure of the install
    assert go("A21") == ("", "") and started == [[str(m.records / agent_loop.ORIGINAL_APK), "com.x", "--fresh"]]
    last = [r for r in records.read(m) if r["type"] == "original-app"][-1]
    assert (last["installed"], last["device"], last["clean"]) == (True, "A21", True)
    assert installs.ours("android", "A21", "com.x", "T19")


def test_the_original_app_is_clean_only_where_the_phone_had_no_trace_of_it(tmp_path, monkeypatch):
    """The original's record is clean only where the package manager knew nothing of the app."""
    from harmonify.devices import phone_state

    m = mig(tmp_path / "App_20261024-153010")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p"})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: "T1")
    monkeypatch.setattr(matching, "has_app", lambda serial, app: False)
    phone = matching.Device("android", "A1", "device")  # a crashed round's reading predates the new copy
    phone_state.keep_grants(phone, "com.x", phone_state.Grants("", {"android.permission.CAMERA": True}))
    for trace, clean in ((True, False), (None, False), (False, True)):
        monkeypatch.setattr(matching, "has_trace", lambda serial, app, trace=trace: trace)
        assert agent_loop._install_original(FakeRun(m.work, "echo Success"), m, "A1", (1, "t", "b"), "HMX",
                                            State(m), phone=True) == ("", "")
        last = [r for r in records.read(m) if r["type"] == "original-app"][-1]
        assert (last["clean"], last["updated"]) == (clean, "T1"), trace
        assert phone_state.kept_grants(phone) is None  # never granted back onto it


def test_step_0s_replace_question_stores_only_a_given_answer(tmp_path, monkeypatch):
    """Step 0's replace question stores only a given answer; a timeout keeps the app and asks again next time."""
    from harmonify.devices import phone_state
    from harmonify.migration import hap_install

    m = mig(tmp_path / "App_20261024-153010")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool"})
    devices = phones.Phones("HM1", "emulator", hm_fixed=False)
    devices.m = m
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(hap_install, "on_phone", lambda serial, app: True)
    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: "")
    answers = [None, False]
    asked = []
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: asked.append(q) or answers.pop(0))
    for _ in range(3):  # three starts, each with the record as it is then
        devices.record = layout.open(m.folder)[1]
        devices.ask_replace({"harmonyos": "com.x"})
        devices.save_answers()
    assert len(asked) == 2 and "already has the app com.x" in asked[0]
    assert layout.open(m.folder)[1]["replace"] == {"harmonyos:HM1": False}


def test_the_android_replace_pause_lets_the_user_keep_their_app(tmp_path, monkeypatch):
    """The Android replace pause offers going on without the running app, leaving the user's app untouched."""
    from harmonify.devices import phone_state

    m = mig(tmp_path / "App_20261024-153010")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p"})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(matching, "has_app", lambda serial, app: True)
    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: "2026-10-26 09:00:00")
    monkeypatch.setattr(phones.emulator, "accel", lambda: (None, "linux"))  # no emulator offer here
    waited = []

    def wait(m, cause, params, done, gaps, state=None, offers=(), *a, **k):
        waited.append((cause, [o.label_key for o in offers]))
        next(o for o in offers if o.label_key == "pause.offer_source_only").act()

    monkeypatch.setattr(pause, "wait", wait)
    devices = phones.Phones("HMX", "A1", "phone", hm_fixed=True, android=True)
    devices.m, devices.state = m, State(m)
    run = FakeRun(m.work)
    run.start = lambda *a, **k: pytest.fail("installed")
    agent_loop._original(run, m, (1, "t", "b"), devices, devices.state)
    assert waited == [("replace", ["pause.offer_replace", "pause.offer_source_only"])]
    assert devices.source_only and devices.cant == set()
    assert devices.original() == ""  # the relay's: no request reaches the phone the user went on without
    assert pause.then_lines("replace", {"kind": "android"})[:2] == [messages.t("pause.replace.loss"),
                                                                           messages.t("pause.replace.do")]


def test_a_fresh_src_install_uninstalls_first_and_only_in_setup(tmp_path, monkeypatch, capsys):
    from harmonify.agent.hmfy import android

    calls, installs = [], []
    monkeypatch.setattr(android, "adb", lambda *a, **k: calls.append(a[0]) or installs.append(a) or
                        ("Failure [DELETE_FAILED_INTERNAL_ERROR]" if a[0] == "uninstall" else "Success"))
    monkeypatch.setattr(android, "lock", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.delenv("HARMONIFY_SETUP", raising=False)
    with pytest.raises(SystemExit):
        android.src_install(str(tmp_path / "a.apk"), "com.x", fresh=True)
    assert calls == []
    monkeypatch.setenv("HARMONIFY_SETUP", "1")
    android.src_install(str(tmp_path / "a.apk"), "com.x", fresh=True)  # an app that wasn't there: still installed
    assert calls == ["uninstall", "install"] and "uninstall: Failure" in capsys.readouterr().out
    (tmp_path / "parts").mkdir()
    (tmp_path / "parts/0.apk").write_bytes(b"")
    monkeypatch.chdir(tmp_path)  # back after the test: src_install works in the parts' folder
    android.src_install(str(tmp_path / "a.apk"), "com.x", parts=str(tmp_path / "parts"))  # a split set: one app
    assert installs[-1] == ("install-multiple", "-r", str(tmp_path / "a.apk"), "0.apk")


def test_an_uninstall_alone_never_reads_as_the_original_apps_install(tmp_path, monkeypatch, capsys):
    """An uninstall followed by a dropped phone is no install: nothing is recorded or indexed."""
    from harmonify.agent.hmfy import android
    from harmonify.migration import installs

    said = ["Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: Package com.x signatures do not match]", "Success",
            "adb: device 'A1' not found"]
    monkeypatch.setattr(android, "adb", lambda *a, **k: said.pop(0))
    monkeypatch.setattr(android, "lock", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setenv("HARMONIFY_SETUP", "1")
    with pytest.raises(SystemExit) as e:
        android.src_install(str(tmp_path / "a.apk"), "com.x")
    out = capsys.readouterr().out
    assert e.value.code == 1 and "Success" not in [line.strip() for line in out.splitlines()]

    m = mig(tmp_path / "App_20261024-153010")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p",
                            "replace": {"android:A1": {"seen": "1"}}})
    (m.records / agent_loop.ORIGINAL_APK).write_bytes(b"apk")
    monkeypatch.setattr(agent_loop.apk_file, "package", lambda apk: "com.x")
    monkeypatch.setattr(matching, "has_app", lambda serial, app: True)
    from harmonify.devices import phone_state

    monkeypatch.setattr(phone_state, "app_updated", lambda d, app: "1")
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    script = "printf '%s' " + shlex.quote(out) + "; exit 1"
    why, key = agent_loop._install_original(FakeRun(m.work, script), m, "A1", (1, "t", "b"), "HMX", State(m),
                                            phone=True)
    assert key and not installs.entries() and layout.open(m.folder)[1].get("source_apk") is not True
    assert not [r for r in records.read(m) if r["type"] == "replace"]


def test_only_a_screen_set_back_counts_as_restored(tmp_path, monkeypatch):
    """Only a screen set back counts as restored, so the report says the screen isn't set back yet."""
    from harmonify.report import facts

    m = mig(tmp_path / "m")
    devices = phones.Phones("HM1", "A1")
    devices.m, devices.kept = m, {("android", "A1")}
    records.append(m, "phone-setting", kind="android", serial="A1", change="on")
    agent = {"kind": "android", "serial": "A1", "setting": "system/font_scale", "before": "1.0"}
    screen = {"kind": "android", "serial": "A1", "setting": "stay_on_while_plugged_in", "before": "0"}
    monkeypatch.setattr(phones, "restore_connected", lambda: ([agent], [screen], []))
    devices.set_back()
    assert [r.get("change") for r in records.read(m) if r["type"] == "phone-setting"] == ["on"]
    row = facts._phone_settings_row(m)
    assert row is not None and "Not set back yet" in row.lines[0]


def test_a_crashed_runs_rotation_set_back_at_start_is_said_at_the_end(monkeypatch):
    """A crashed run's rotation set back at the start is still said at the end."""
    from harmonify.messages import t

    rotation = {"kind": "harmonyos", "serial": "HM1", "setting": "rotation"}
    monkeypatch.setattr(phones, "restore_connected", lambda: ([rotation], [], []))
    monkeypatch.setattr(phones.matching, "start", lambda *a, **k: None)
    devices = phones.start(None, {}, False)  # type: ignore[arg-type]
    monkeypatch.setattr(phones, "restore_connected", lambda: ([], [], []))
    assert t("end.rotation_locked", serial="HM1") in devices.set_back()


def test_the_ais_pause_cards_say_calm_words(tmp_path, monkeypatch):
    """The AI's waits say what happens in calm words, the AI by its name when the record has it; one that fixes
    itself leads in yellow; a retry after an error says the AI tool's own words, then when harmonify tries again."""
    assert pause.cause_text("usage-limit", {"resets": 1798401600, "ai": "Claude"}).startswith(
        "Claude usage limit reached · Resets ")
    assert pause.cause_text("usage-limit", {"resets": 1798401600}).startswith("Usage limit reached · Resets ")
    waits = []  # a limit by the AI's name only with its reset: without one, it may be a service's own 429
    limited = State(mig(tmp_path / "Own_20261024-120000"), "Own")
    limited.activity = Activity(limited.m.work, None, custom.CustomCodex(custom.Service(
        "https://openrouter.ai/api/v1", "responses", "z-ai/glm-5.4")))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pause, "wait", lambda m_, cause, params, *a, **k: waits.append(pause.cause_text(cause, params)))
        for reset in (time.time() + 3600, None):
            agent_loop._wait_usage_limit(limited.m, reset, limited)
    assert waits[0].startswith("z-ai/glm-5.4 usage limit reached · Resets ")
    assert waits[1].startswith("Usage limit reached · Next try at ")
    assert pause.cause_text("network", {}) == "Reconnecting… waiting for network"
    assert pause.cause_text("ai-busy", {}) == "Server is busy, reconnecting"
    assert pause.cause_text("retry", {"text": "API Error: 500 Internal server error", "attempts": 10}) == \
        "Error: 500 Internal server error · Retry failed after 10 attempts"
    assert pause.cause_text("retry", {"text": ""}) == "the AI tool stopped without an error message"
    assert pause.cause_text("retry", {}) == "the AI tool stopped with an error"  # an older harmonify's pause
    assert "\x1b" not in pause.cause_text("retry", {"text": "x\x1b[2J"})  # the tool's words can't drive the terminal
    for lang in ("en", "zh"):  # a cause goes inside a sentence too (the report's pauses, the fix mode's line)
        for params in ({"resets": 1798401600, "ai": "Claude"}, {"resets": 1798401600}, {"retry": 1798401600}):
            assert not pause.cause_text("usage-limit", params, lang).endswith((".", "。")), (lang, params)
    state = State(mig(tmp_path / "Cool_20261024-120000"), "Cool")
    state.begin("migrating")
    monkeypatch.setattr(terminal, "_coloured", lambda: True)
    for cause, params, lead, then in (
            ("retry", {"text": "API Error: 500 Internal server error"}, "Error: 500 Internal server error",
             "harmonify tries again by itself in 2 min."),
            ("network", {}, "Reconnecting… waiting", "harmonify checks again by itself")):
        state.pause = Paused(cause, params, time.time(), time.time() + 120)
        lines = frame(state, 100, 40, None)
        said = [line for line in lines if lead in terminal.SGR.sub("", line)]
        assert len(said) == 1 and "\x1b[33m" in said[0], lines  # once, yellow
        assert sum(then in terminal.SGR.sub("", line) for line in lines) == 1, lines
