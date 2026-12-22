"""The run on iOS: after step 3 built the original, harmonify makes the run's iOS Simulator, installs the app and
starts WebDriverAgent; the rounds name them. simctl and WebDriverAgent are fakes here."""

import plistlib
import shutil
from pathlib import Path

import pytest

from harmonify import config
from harmonify.android.build import ORIGINAL_APP
from harmonify.devices import simulator, wda
from harmonify.ios import device
from harmonify.messages import t
from harmonify.migration import agent_loop, layout, records, secrets
from harmonify.migration.activity import State
from harmonify.migration.phones import Phones
from harmonify.toolchain import xcode
from harmonify.toolchain.xcode import Runtime

from test_index import make
from test_simulator import USERS, XCODE, FakeSimctl, windows_skip

APP_ID = "com.niazoff.Weather"
NEW = Runtime("com.apple.CoreSimulator.SimRuntime.iOS-26-3", "iOS 26.3", (26, 3), ("iPhone 16e", "iPhone 17"))
OLD = Runtime("com.apple.CoreSimulator.SimRuntime.iOS-16-4", "iOS 16.4", (16, 4), ("iPhone 14",))


@pytest.fixture
def ios(monkeypatch):
    """An iOS migration whose step 3 kept its .app (deployment target iOS 17.0), Xcode 26.3 with two runtimes, a
    leftover harmonify Simulator, and WebDriverAgent's start faked (port 8123, built unless `built` says not)."""
    m = make("Weather_20261104-120000")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_platform": "ios", "app_id": APP_ID})
    app = m.records / ORIGINAL_APP
    app.mkdir()
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": APP_ID, "MinimumOSVersion": "17.0"}))
    fake = FakeSimctl({"BBBBBBBB-0000-0000-0000-000000000009": "harmonify-0123abcd"})  # a killed run's
    monkeypatch.setattr(simulator, "simctl", fake)
    monkeypatch.setattr(simulator, "_made", {})
    monkeypatch.setattr(xcode, "installed", lambda: XCODE)
    monkeypatch.setattr(xcode, "runtimes", lambda x: [NEW, OLD])
    seen = {"started": [], "built": True}

    def start(run, x, udid, log):
        seen["started"].append((udid, seen["built"], state_now(seen)))
        return 8123

    monkeypatch.setattr(wda, "start", start)
    monkeypatch.setattr(wda, "built", lambda x: seen["built"])
    return m, fake, seen


def state_now(seen):
    state = seen.get("state")
    return state.activity.now if state is not None else ""


@windows_skip
def test_the_original_starts_in_a_new_simulator(ios):
    """A new Simulator on the newest fitting runtime's plain iPhone boots, gets the .app and WDA; the leftover goes."""
    m, fake, seen = ios
    state = seen["state"] = State(m, "Weather")
    d = device.start(None, m, state)
    udid = d.udid
    assert (d.port, d.bundle, d.display) == (8123, APP_ID, "") and udid in simulator._made
    assert [c[0] for c in fake.calls] == ["list", "shutdown", "delete", "create", "bootstatus", "io", "install"]
    assert fake.calls[3][2:] == ("iPhone 17", NEW.identifier) and fake.calls[3][1].startswith("harmonify-")
    assert fake.calls[5][:3] == ("io", udid, "screenshot") and len(fake.calls[5]) == 4  # the check after its boot
    assert fake.calls[6] == ("install", udid, str(m.records / ORIGINAL_APP))
    assert list(fake.devices) == [USERS, udid]  # the leftover gone, the user's own untouched
    assert seen["started"] == [(udid, True, "ios_simulator")]
    assert state.simulator == "iPhone 17, iOS 26.3" and state.steps["original"].status == "done"
    last = [r for r in records.read(m) if r["type"] == "original-app"][-1]
    assert (last["installed"], last["device"], last["simulator"]) == (True, udid, True)
    assert agent_loop._source_package(m, udid) == APP_ID
    records.append(m, "run-start", hm_serial="4ZU02259", source="")  # the run's start is written before it runs
    records.append(m, "original-app", **{k: v for k, v in last.items() if k not in ("t", "type")})
    assert records.devices(records.read(m))["source"] == "simulator"  # status names the Simulator


@windows_skip
def test_a_deployment_target_no_runtime_meets_is_said(ios, monkeypatch):
    m, fake, seen = ios
    monkeypatch.setattr(xcode, "runtimes", lambda x: [OLD])
    with pytest.raises(config.ConfigError) as e:
        device.start(None, m, State(m, "Weather"))
    assert e.value.key == "ios_run.no_runtime" and "iOS 17.0" in str(e.value)
    assert not [c for c in fake.calls if c[0] == "create"]
    monkeypatch.setattr(xcode, "runtimes", lambda x: None)  # simctl didn't answer: never "add one"
    with pytest.raises(config.ConfigError) as e:
        device.start(None, m, State(m, "Weather"))
    assert e.value.key == "simulator.unknown" and "Xcode 26.3" in str(e.value)


@windows_skip
def test_a_simulator_failing_its_check_gives_way_to_the_next(ios, monkeypatch):
    """A Simulator that fails its boot or screenshot is deleted and the next tried; none left names each one's reason."""
    m, fake, seen = ios
    duo = Runtime("com.apple.CoreSimulator.SimRuntime.iOS-27-2-iPhone19-4", "iOS 27.2", (27, 2), ("iPhone Duo",))
    monkeypatch.setattr(xcode, "runtimes", lambda x: [duo, NEW])
    fake.no_boot.add("iPhone 17")
    state = seen["state"] = State(m, "Weather")
    d = device.start(None, m, state)
    made = [c for c in fake.calls if c[0] == "create"]
    assert [c[2] for c in made] == ["iPhone 17", "iPhone 16e"] and state.simulator == "iPhone 16e, iOS 26.3"
    assert list(simulator._made) == [d.udid] and d.udid in fake.devices  # the failed one deleted, this one kept
    simulator._made.clear()
    fake.no_boot.add("iPhone 16e")
    fake.two_screens.add("iPhone Duo")
    d = device.start(None, m, State(m, "Weather"))
    assert d.display == "--display=primary"  # what its check took, the round's for hmfy's screenshots
    simulator._made.clear()
    fake.no_primary.add("iPhone Duo")  # it takes no screenshot either way
    simulator._display.clear()
    with pytest.raises(config.ConfigError) as e:
        device.start(None, m, State(m, "Weather"))
    assert e.value.key == "device.none_started" and str(e.value) == (
        "no device that fits the app started (iPhone 17, iOS 26.3: xcrun simctl bootstatus failed: Unable to boot "
        "device; iPhone 16e, iOS 26.3: xcrun simctl bootstatus failed: Unable to boot device; iPhone Duo, iOS 27.2: "
        "it started but took no screenshot: Cannot choose between 2 displays. Specify one with --display:)")
    assert simulator._made == {}  # each deleted


def test_a_start_that_times_out_tries_no_other():
    """A stuck tool (a boot waits up to 10 minutes) isn't asked again for each fitting device."""
    import subprocess
    from harmonify.devices import choice

    tried = []

    def start(c):
        tried.append(c)
        raise subprocess.TimeoutExpired(["xcrun"], 600)

    with pytest.raises(config.ConfigError, match=r"\(a: no answer within 600 s\)"):
        choice.first_started(["a", "b", "c"], start, str)
    assert tried == ["a"]


@windows_skip
def test_an_ipad_only_app_is_said_before_any_simulator(ios):
    """harmonify migrates phone apps: UIDeviceFamily [2] (iPad only) gets no Simulator; [1, 2] or none an iPhone."""
    m, fake, seen = ios
    plist = m.records / ORIGINAL_APP / "Info.plist"
    info = plistlib.loads(plist.read_bytes())
    plist.write_bytes(plistlib.dumps(info | {"UIDeviceFamily": [2]}))
    with pytest.raises(config.ConfigError) as e:
        device.start(None, m, State(m, "Weather"))
    assert e.value.key == "ios_run.not_iphone" and fake.calls == []
    plist.write_bytes(plistlib.dumps(info | {"UIDeviceFamily": [1, 2]}))
    device.start(None, m, State(m, "Weather"))
    assert [c[2] for c in fake.calls if c[0] == "create"] == ["iPhone 17"]


@windows_skip
def test_the_first_run_on_an_xcode_build_says_it_builds_the_test_driver(ios):
    m, fake, seen = ios
    seen["built"] = False
    state = seen["state"] = State(m, "Weather")
    device.start(None, m, state)
    assert seen["started"][0][2] == "ios_wda"


def _run(m, monkeypatch, start, state=None):
    """agent_loop.run on the iOS record, its step 3 done, the rounds faked: what they got, and the outcome."""
    from harmonify.cli import start as start_questions  # noqa: F401  (the stand-ins' module imports it)
    from harmonify.android import build
    from test_finish import StandInRelay, StandInRun
    from test_records import NoList

    class Relay(StandInRelay):
        stopping = None

        def __init__(self, *a, **k):
            made.append(k)

    made = []
    for attr, value in (("Run", StandInRun), ("Relay", Relay), ("Inventory", NoList)):
        monkeypatch.setattr(agent_loop, attr, value)
    monkeypatch.setattr(agent_loop, "_write_report", lambda m, state=None: None)
    monkeypatch.setattr(build, "pending", lambda m, record: False)
    monkeypatch.setattr(device, "start", start)
    monkeypatch.setattr(agent_loop, "_original", lambda *a, **k: pytest.fail("the Android install"))
    rounds = []
    monkeypatch.setattr(agent_loop, "_until_finished", lambda run, m, model, agent, serial, current, state, phones,
                        *a: rounds.append(phones) or ("done", ""))
    monkeypatch.setenv("HARMONIFY_SERIAL", "hm1")  # never this computer's hdc
    phones = Phones("", "")
    out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=phones, state=state)
    assert made and made[0]["ios"]() is phones.ios, out  # the relay types the test account through the run's WebDriverAgent
    return phones, rounds, out


@windows_skip  # the run start sweeps leftovers through the Simulator lock (fcntl)
def test_the_rounds_run_on_the_simulator(ios, monkeypatch):
    """The rounds' source device is the Simulator's UDID, fixed: never polled, marked or woken through adb."""
    m, fake, seen = ios
    started = device.Device("CCCCCCCC-0000-0000-0000-000000000001", 8123, APP_ID)
    phones, rounds, out = _run(m, monkeypatch, lambda run, m, state: started)
    assert out == ("done", "") and rounds == [phones]
    assert (phones.source, phones.source_fixed, phones.ios) == (started.udid, True, started)
    assert phones.android_device() is None and phones.used() == []
    assert phones.devices()["source"] == "simulator"  # a pause's resume says so, never the UDID as a phone


def test_status_names_the_simulator_as_the_source():
    from harmonify.cli import migrations

    assert migrations._phones({"hm_serial": "4ZU02259", "source": "simulator"}) == t(
        "status.phones", serial="4ZU02259", source=t("status.source.simulator"))


@windows_skip  # the run start sweeps leftovers through the Simulator lock (fcntl)
def test_a_simulator_that_cant_start_ends_the_run_resumably(ios, monkeypatch):
    """No traceback: the run ends on an error naming what failed, and the next continue tries again."""
    m, fake, seen = ios

    def fails(run, m, state):
        state.begin("original")  # as device.start does before it boots
        raise config.ConfigError("xcrun simctl bootstatus failed: Unable to boot device")

    state = State(m, "Weather")
    state.source = "simulator"  # as harmonify migrate's screen starts an iOS run
    phones, rounds, out = _run(m, monkeypatch, fails, state)
    assert rounds == [] and out == ("error", t("migrate.ios_simulator_failed",
                                               why="xcrun simctl bootstatus failed: Unable to boot device"))
    last = [r for r in records.read(m) if r["type"] == "original-app"][-1]
    assert last["installed"] is False
    # the run stopped: its screen never says it went on comparing with the source code only
    assert state.source == "simulator" and state.steps["original"].status != "done"


def test_a_source_only_migration_runs_its_rounds_without_a_simulator(monkeypatch):
    """A source-only iOS migration runs its rounds with no Simulator or WebDriverAgent."""
    m = make("Weather_20261104-120000")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_platform": "ios", "app_id": APP_ID,
                                                       "android_build": {"outcome": "source-only", "why": "pods"}})
    phones, rounds, out = _run(m, monkeypatch, lambda *a: pytest.fail("the Simulator"))
    assert out == ("done", "") and rounds == [phones] and (phones.source, phones.ios) == ("", None)
    assert not [r for r in records.read(m) if r["type"] == "original-app"]


def test_an_ios_round_starts_no_adb_server(monkeypatch):
    started = []
    monkeypatch.setattr(agent_loop, "start_servers", lambda log, *names: started.append(names))
    agent_loop._before_session(None, "CCCCCCCC-0000-0000-0000-000000000001", None, android=False)
    assert started == [("hdc",)]


def test_the_live_screen_names_the_simulator(ios):
    """The live screen names the step while the Simulator starts, the test driver builds, and the app runs."""
    from harmonify.cli.migrate import frame

    m, fake, seen = ios
    state = State(m, "Weather")
    state.source = "simulator"
    state.begin("original")
    state.simulator = "iPhone 17, iOS 26.3"
    state.activity.set("ios_simulator")
    text = " ".join(line.strip() for line in frame(state, 120, 40, None))
    assert "Starting the iOS Simulator" in text and "iPhone 17, iOS 26.3 (the newest installed)" in text
    state.xcode = "26.3"
    state.activity.set("ios_wda")
    text = " ".join(line.strip() for line in frame(state, 120, 40, None))
    assert "Getting the iOS Simulator ready" in text and "building the test driver for Xcode 26.3" in text
    state.end("original")
    text = " ".join(line.strip() for line in frame(state, 120, 40, None))
    assert "✓ Original app" in text and "Android" not in text


def test_the_original_is_named_by_its_built_app_without_a_recorded_id(ios):
    """A record without app_id (step 3 took the scheme's only .app): the built app's own bundle ID names it."""
    m, fake, seen = ios
    layout.write_record(m, {k: v for k, v in layout.open(m.folder)[1].items() if k != "app_id"})
    assert agent_loop._package(m) == APP_ID


def test_a_source_only_round_starts_no_adb_server(tmp_path, monkeypatch):
    """No Simulator (source code only): still an iOS migration, so a round starts hdc's server only."""
    from harmonify.migration import log
    from test_records import FakeRun, mig
    from test_wiring import tools_config

    tools_config(tmp_path)  # the rules name the HarmonyOS tools
    m = mig(tmp_path / "Weather_1")
    (m.work / "migrated").mkdir()
    layout.write_record(m, {"format": 1, "id": "x", "app": "Weather", "source_platform": "ios"})
    seen = []
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: seen.append(a[4]))
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    monkeypatch.setattr(agent_loop, "prepare_round", lambda *a: None)  # never this computer's hmfy
    auth = ('{"type":"assistant","error":"authentication_failed","message":{"content":[{"type":"text",'
            '"text":"Not logged in · Please run /login"}]}}')

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            self.script = f"echo '{auth}'; exit 1"  # one round, then the account ends the run
            return super().start(name, argv, **popen)

    with log.opened(m):
        out = agent_loop._sessions(Run(m.work), m, "m", (1, "t", "b"), "s", [], "", State(m))
    assert seen == [False], out


def test_the_original_is_named_by_its_saved_apps_id_first(ios):
    """The saved app's own ID wins over the record's app_id (a given app may be Release's); the record's without one."""
    m, fake, seen = ios
    layout.write_record(m, layout.open(m.folder)[1] | {"app_id": "com.example.Recorded"})
    assert agent_loop._package(m) == APP_ID
    shutil.rmtree(m.records / ORIGINAL_APP)
    assert agent_loop._package(m) == "com.example.Recorded"


def test_wda_that_cant_start_again_ends_the_run_resumably(monkeypatch):
    """WebDriverAgent that can't start again before a round ends the run resumably, never a round on a dead port."""
    from test_finish import Loop

    lp = Loop(monkeypatch)
    lp.phones.ios = device.Device("CCCCCCCC-0000-0000-0000-000000000001", 8100, APP_ID)

    def again(run, m, d):
        raise config.ConfigError("WebDriverAgent didn't start in the iOS Simulator (it ended): Testing failed")

    monkeypatch.setattr(device, "again", again)
    before = records.last_round(lp.m)
    out = lp.run(["exit 0"])
    assert out == ("error", t("migrate.ios_simulator_failed",
                              why="WebDriverAgent didn't start in the iOS Simulator (it ended): Testing failed"))
    assert records.last_round(lp.m) == before  # no round ran
    # the rounds before ran in the Simulator: no record says the original wasn't installed (the report would say they
    # compared with the source code only)
    assert lp.recs("original-app") == []


def test_a_killed_runs_wda_results_go_at_every_continue(monkeypatch):
    """Every run's start removes a killed run's WDA result bundle, which holds typed text."""
    m = make("Weather_20261104-120000")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_platform": "ios", "app_id": APP_ID,
                                                       "android_build": {"outcome": "source-only", "why": "pods"}})
    left = m.logs / wda.RESULTS / "run.xcresult"
    left.mkdir(parents=True)
    (left / "Info.plist").write_text("Type 'throwaway-pw'", encoding="utf-8")
    _run(m, monkeypatch, lambda *a: pytest.fail("the Simulator"))
    assert not (m.logs / wda.RESULTS).exists()


@windows_skip
def test_every_ios_run_start_sweeps_a_killed_runs_simulator(ios, monkeypatch):
    """Every iOS run start deletes a killed run's Simulator, even a continue that starts none; a live run's stays."""
    m, fake, seen = ios
    (m.records / ORIGINAL_APP).rename(m.records / "kept.app")
    layout.write_record(m, layout.open(m.folder)[1] | {"android_build": {"outcome": "source-only", "why": "pods"}})
    _run(m, monkeypatch, lambda *a: pytest.fail("the Simulator"))
    assert "BBBBBBBB-0000-0000-0000-000000000009" not in fake.devices and USERS in fake.devices


def test_webdriveragent_starts_again_before_every_round_but_the_first_and_on_its_port_within_one(ios, monkeypatch):
    """WebDriverAgent restarts before every round but the first, since it keeps every connection's descriptor."""
    m, _, _ = ios
    alive, stops, starts, ended = [True], [], [], []
    monkeypatch.setattr(wda, "alive", lambda port, udid: alive[0])
    monkeypatch.setattr(wda, "stop", lambda run: stops.append(run))
    monkeypatch.setattr(wda, "start", lambda run, x, udid, log, port=0: starts.append(port) or port or 9000 + len(starts))
    monkeypatch.setattr(wda, "ended", lambda x, udid, port: ended.append(port))
    d = device.Device("UDID", 8123, APP_ID)
    device.again("run", m, d)  # the first round: start()'s, answering
    assert (stops, starts, d.port) == ([], [], 8123)
    device.again("run", m, d)  # every later one: started again though it answers, once the old one left its port
    assert (stops, starts, ended, d.port) == (["run"], [0], [8123], 9001)
    assert device.restart("run", m, d) is False and len(starts) == 1  # answering: left alone
    alive[0] = False
    fresh = device.Device("UDID", 8123, APP_ID)
    device.again("run", m, fresh)  # the first round's, ended before it: started again
    assert starts == [0, 0] and fresh.port == 9002 and not fresh.fresh
    assert device.restart("run", m, d) is True  # within a round: the round's port, once the old runner left it
    assert starts[-1] == 9001 and d.port == 9001 and len(stops) == 3 and ended[-1] == 9001
    tries = []

    def flaky(run, x, udid, log, port=0):
        tries.append(1)
        if len(tries) == 1:
            raise config.ConfigError("WebDriverAgent didn't start in the iOS Simulator (it ended): no output")
        return 9100
    monkeypatch.setattr(wda, "start", flaky)
    device.again("run", m, d)  # a forced start that fails once: tried again, never the run's end
    assert d.port == 9100 and len(tries) == 2

    def held(x, udid, port):
        raise config.ConfigError(f"WebDriverAgent's port {port} is still in use after it stopped")
    monkeypatch.setattr(wda, "ended", held)
    monkeypatch.setattr(wda, "start", lambda run, x, udid, log, port=0: 9200)
    device.again("run", m, d)  # its old port held for good (another program has it): started on a new one anyway
    assert d.port == 9200

    def dead(run, x, udid, log, port=0):
        raise config.ConfigError("WebDriverAgent didn't start in the iOS Simulator (it ended): no output")
    monkeypatch.setattr(wda, "start", dead)
    with pytest.raises(config.ConfigError):  # it fails twice: the run's end, never a round on a dead port
        device.again("run", m, d)


@pytest.mark.parametrize("which", ["again", "restart"])
def test_webdriveragents_restarts_never_run_together(ios, monkeypatch, which):
    """A round's again() and an overlapping wda-restart take one lock, so they never stop or start WDA together."""
    import threading

    m, _, _ = ios
    monkeypatch.setattr(wda, "alive", lambda port, udid: False)
    monkeypatch.setattr(wda, "stop", lambda run: None)
    monkeypatch.setattr(wda, "ended", lambda x, udid, port: None)
    started = []
    monkeypatch.setattr(wda, "start", lambda run, x, udid, log, port=0: started.append(1) or 9000)
    d = device.Device("UDID", 8123, APP_ID, fresh=False)
    with device.RESTART:  # the other one, still running
        t = threading.Thread(target=getattr(device, which), args=("run", m, d))
        t.start()
        t.join(0.5)
        assert t.is_alive() and not started
    t.join(5)
    assert started == [1]


TEAM, PHONE = "TEAM000001", "00000000-0000000000000001"  # made up
ORIGINAL = "dev.harmonify.team000001.b091ba72c6fa"  # dev.harmonify.<team>.<sha256(APP_ID)[:12]>


@pytest.fixture
def iphone_run(monkeypatch, tmp_path):
    """The iOS migration of `ios`, started for an iPhone (its record's run.ios_device), with the phone and team setup
    saved; devicectl recorded, the phone's developer apps from `seen["apps"]`, signing faked (no Apple Account)."""
    from harmonify.devices import iphone
    from harmonify.ios import signing
    from harmonify.system import macrun

    monkeypatch.setattr(macrun, "ports_dir", lambda: tmp_path)  # the phone lock per test, not the account's temp
    m = make("Weather_20261104-120000")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_platform": "ios", "app_id": APP_ID,
                                                         "run": {"ios_device": "iphone"}})
    app = m.records / ORIGINAL_APP
    app.mkdir()
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": APP_ID, "MinimumOSVersion": "17.0"}))
    (m.records / device.ENTITLEMENTS).write_bytes(plistlib.dumps({"keychain-access-groups": ["$(AppIdentifierPrefix)x"]}))
    monkeypatch.setattr(xcode, "installed", lambda: XCODE)
    iphone.save({"udid": PHONE, "name": "Test iPhone", "team": TEAM, "free": True})
    monkeypatch.setattr(iphone, "phones", lambda developer="": [iphone.Phone(PHONE, "Test iPhone", "18.0", True)])
    # the phone as iOS keeps it: deleting an app keeps its keychain items; installing over it keeps both
    seen: dict = {"calls": [], "apps": [], "signed": [], "installed": {}, "keychain": set(), "running": None}
    monkeypatch.setattr(iphone, "apps", lambda udid: list(seen["apps"]))

    def devicectl(udid, *args):
        seen["calls"].append(args)
        if args[0] == "uninstall":
            seen["apps"] = [a for a in seen["apps"] if a[0] != args[2]]
            seen["installed"].pop(args[2], None)
        elif args[:2] == ("install", "app"):
            bundle = plistlib.loads((Path(args[2]) / "Info.plist").read_bytes())["CFBundleIdentifier"]
            seen["apps"] = [a for a in seen["apps"] if a[0] != bundle] + [(bundle, "")]
            seen["installed"][bundle] = args[2]
        elif args[:2] == ("process", "launch"):
            bundle = next(a for a in args[2:] if not a.startswith("-"))
            if "-wipeKeychain" in args:
                seen["keychain"].discard(bundle)
            else:
                seen["running"] = (bundle, seen["installed"].get(bundle))
        return 0, "harmonify-wipe: cleared" if "-wipeKeychain" in args else ""

    monkeypatch.setattr(iphone, "devicectl", devicectl)
    monkeypatch.setattr(signing, "kept", lambda bundle, phone: True)
    monkeypatch.setattr(signing, "profile", lambda team, bundle, ents, phone: tmp_path / f"{bundle}.mobileprovision")
    monkeypatch.setattr(signing, "sign", lambda a, p, bundle, ents: seen["signed"].append((a, bundle, ents))
                        or signing.Signed(["keychain-access-groups"], ["aps-environment"]))
    stub = tmp_path / "Stub.app"
    stub.mkdir()
    (stub / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "dev.harmonify.stub"}))
    monkeypatch.setattr(signing, "stub_app", lambda: stub)
    monkeypatch.setattr(wda, "built", lambda x, bundle="": True)
    monkeypatch.setattr(wda, "build", lambda run, x, log, bundle="": tmp_path)
    monkeypatch.setattr(wda, "runner_app", lambda x, bundle: tmp_path / "WebDriverAgentRunner-Runner.app")
    monkeypatch.setattr(wda, "start", lambda run, x, udid, log, port=0, bundle="": seen.setdefault("wda", []).append(
        (udid, bundle)) or 8124)
    return m, seen


@windows_skip
def test_start_iphone_installs_signed_original_and_records_it(iphone_run):
    """The original is signed for the customer's team, installed on their iPhone, and recorded there, not clean."""
    m, seen = iphone_run
    records.append(m, "run-start", hm_serial="", source="")  # an iOS run-start names no source
    d = device.start(None, m, State(m, "Weather"))
    assert (d.kind, d.udid, d.bundle, d.port) == ("iphone", PHONE, ORIGINAL, 8124)
    assert records.devices(records.read(m))["source"] == "iphone"  # status names the iPhone
    assert seen["wda"] == [(PHONE, "dev.harmonify.team000001.wda")]  # WebDriverAgent on that iPhone, over USB
    signed_app, bundle, ents = seen["signed"][0]
    assert bundle == ORIGINAL
    assert ("install", "app", str(signed_app)) in seen["calls"] and signed_app != m.records / ORIGINAL_APP
    assert plistlib.loads((signed_app / "Info.plist").read_bytes())["CFBundleIdentifier"] == ORIGINAL
    last = [r for r in records.read(m) if r["type"] == "original-app"][-1]
    assert (last["installed"], last["device"], last["iphone"], last["clean"]) == (True, PHONE, True, False)
    assert "simulator" not in last and last["dropped"] == ["aps-environment"]
    assert agent_loop._source_package(m, PHONE) == ORIGINAL  # the agent names the app the iPhone holds
    device.end_iphone(m, d)


@windows_skip
def test_start_iphone_that_fails_after_the_install_leaves_none_of_its_apps(iphone_run, monkeypatch):
    """A start that fails after the install takes the original and WDA off again, leaving only harmonify's own app."""
    from harmonify.ios import signing

    m, seen = iphone_run
    runner = signing.bundle_id(TEAM, "wda") + ".xctrunner"

    def locked(run, x, udid, log, port=0, bundle=""):
        seen["apps"].append((runner, ""))
        raise config.ConfigError.keyed("ios_run.iphone_locked")

    monkeypatch.setattr(wda, "start", locked)
    with pytest.raises(config.ConfigError) as e:
        device.start(None, m, State(m, "Weather"))
    assert e.value.key == "ios_run.iphone_locked"
    assert ("install", "app") in [c[:2] for c in seen["calls"]]  # the original did go on the phone first
    assert [b for b, _ in seen["apps"]] == []


@windows_skip
def test_start_iphone_refuses_when_slots_full(iphone_run):
    """With a free team's 3 app slots full, nothing is deleted and the run names the apps in the way."""
    m, seen = iphone_run
    seen["apps"] = [("com.example.one", "One"), ("com.example.two", "Two"), ("com.example.three", "Three")]
    with pytest.raises(config.ConfigError) as e:
        device.start(None, m, State(m, "Weather"))
    assert e.value.key == "ios_run.no_slot" and "One, Two, Three" in t(e.value.key, **e.value.params)
    assert not [c for c in seen["calls"] if c[0] in ("install", "uninstall")]


@windows_skip
def test_end_iphone_wipes_keychain_uninstalls_and_sets_appearance_back(iphone_run):
    """At the end harmonify's stub clears the original's keychain, then the original and WDA go, the appearance back."""
    from harmonify.devices import iphone
    from harmonify.ios import signing

    m, seen = iphone_run
    records.append(m, "run-start", hm_serial="", source="")
    d = device.start(None, m, State(m, "Weather"))
    seen["apps"].append((signing.bundle_id(TEAM, "wda") + ".xctrunner", "WebDriverAgent"))
    seen["keychain"].add(ORIGINAL)  # the test account's login, saved by the app
    records.append(m, "account", phone="iphone", serial=d.udid, field="password", app=d.bundle, ok=True)
    iphone.save(iphone.saved() | {"appearance": "dark"})  # the phone's own, before src-setting night changed it
    device.end_iphone(m, d)
    assert seen["apps"] == [] and seen["keychain"] == set()
    assert secrets.where_typed(m) == []  # the end screen: logged in nowhere any more
    assert seen["calls"][-1] == ("settings", "appearance", "--mode", "dark") and "appearance" not in iphone.saved()
    assert not (m.records / "iphone").exists()  # the signed copies go with the run
    from harmonify.report import facts  # what the report then says, from these records

    assert "deleted at the end" in " ".join(facts.limits(m))
    assert facts.run_info(m).phones == ["Your iPhone, ID ending 0001"]


@windows_skip
def test_end_iphone_keeps_an_original_it_could_not_clear(iphone_run, monkeypatch):
    """When the keychain clear fails the original stays for the next start, WDA still goes, and the record says so."""
    from harmonify.ios import signing

    m, seen = iphone_run
    records.append(m, "run-start", hm_serial="", source="")
    d = device.start(None, m, State(m, "Weather"))
    runner = signing.bundle_id(TEAM, "wda") + ".xctrunner"
    seen["apps"].append((runner, "WebDriverAgent"))
    seen["keychain"].add(ORIGINAL)

    def wipe(root, udid, team, bundle, ents):
        raise config.ConfigError("the phone went away")

    monkeypatch.setattr(device, "_wipe", wipe)
    with pytest.raises(config.ConfigError):
        device.end_iphone(m, d)
    assert [b for b, _ in seen["apps"]] == [ORIGINAL] and seen["keychain"] == {ORIGINAL}
    last = records.read(m)[-1]
    assert (last["type"], last["wiped"], last["removed"]) == ("original-removed", False, False)


@windows_skip
def test_sweep_iphone_skips_live_run(iphone_run):
    """A killed run's original is cleared at the next start, never while a live run holds the phone; ours stays."""
    from harmonify.devices import iphone
    from harmonify.ios import signing

    m, seen = iphone_run
    killed = "dev.harmonify.team000001.aaaaaaaaaaaa"
    runner = signing.bundle_id(TEAM, "wda") + ".xctrunner"  # a killed run's WebDriverAgent goes too
    seen["apps"] = [(killed, "Old"), (runner, "WebDriverAgent"), (signing.bundle_id(TEAM, "anchor"), "harmonify")]
    held = iphone.lock(PHONE)
    try:
        with pytest.raises(config.ConfigError) as e:
            device.start(None, m, State(m, "Weather"))
        assert e.value.key == "ios_run.iphone_busy" and seen["calls"] == []
    finally:
        iphone.release(held)
    d = device.start(None, m, State(m, "Weather"))
    removed = [c[2] for c in seen["calls"] if c[0] == "uninstall"]
    assert removed == [killed, runner]
    device.end_iphone(m, d)


@windows_skip
def test_sweep_iphone_keeps_an_original_it_could_not_clear(iphone_run, monkeypatch):
    """An original whose keychain clear failed stays on the phone for the next start to try again."""

    m, seen = iphone_run
    killed = "dev.harmonify.team000001.aaaaaaaaaaaa"
    seen["apps"] = [(killed, "Old")]

    def wipe(m, udid, team, bundle, ents):
        raise config.ConfigError("the phone went away")

    monkeypatch.setattr(device, "_wipe", wipe)
    assert device.sweep_iphone(m) == [] and (killed, "Old") in seen["apps"]



@windows_skip
def test_fresh_iphone_wipes_keychain_before_reinstall(iphone_run):
    """src-fresh on the iPhone clears the keychain first, then reinstalls the run's signed copy and starts it."""
    m, seen = iphone_run
    d = device.start(None, m, State(m, "Weather"))
    seen["keychain"].add(ORIGINAL)
    device.fresh_iphone(m, d)
    assert seen["keychain"] == set()
    assert seen["running"] == (ORIGINAL, str(m.records / "iphone" / "original-app.app"))  # the original, not the stub


@windows_skip
def test_forget_iphone_leaves_nothing_of_harmonify_on_it(iphone_run):
    """Forgetting the iPhone first clears a killed run's original and sets the appearance back."""
    from harmonify.devices import iphone
    from harmonify.ios import signing

    m, seen = iphone_run
    killed = "dev.harmonify.team000001.aaaaaaaaaaaa"
    seen["apps"] = [(killed, "Old"), (signing.bundle_id(TEAM, "anchor"), "harmonify"), ("com.other.app", "Other")]
    iphone.save(iphone.saved() | {"appearance": "light"})
    assert device.forget_iphone() == ""
    assert seen["apps"] == [("com.other.app", "Other")] and ("settings", "appearance", "--mode", "light") in seen["calls"]
    assert iphone.saved() == {}
