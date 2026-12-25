"""WebDriverAgent fetched, built and started for the run's iOS Simulator. No real xcodebuild runs: the run's units are
fakes whose processes print xcodebuild's last line, or serve WDA's /status on the port given."""

import hashlib
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from harmonify import config, toolchain
from harmonify.devices import simulator, wda
from harmonify.migration import agent_loop
from harmonify.toolchain.xcode import Xcode

from test_index import make
from test_records import FakeRun

pytestmark = pytest.mark.posix  # iOS apps migrate only on a Mac; Linux runs these too, as the quicker check

XCODE = Xcode(Path("/Applications/Xcode.app"), "26.3", 26, "17C529")
UDID = "AAAAAAAA-0000-0000-0000-000000000001"
# a WDA stand-in: answers /status on the port of argv's USE_PORT=, as the runner does once it listens, with argv's
# UPGRADE_TIMESTAMP= as build.upgradedAt; ends when another program holds the port, as the runner does (abort())
SERVE = """
import http.server, json, sys
arg = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a)
port = int(arg["USE_PORT"])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        build = {"upgradedAt": arg["UPGRADE_TIMESTAMP"]} if arg.get("UPGRADE_TIMESTAMP") else {}
        body = json.dumps({"value": {"ready": True, "build": build}}).encode()
        self.send_response(200 if self.path == "/status" else 404)
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


class Units:
    """A run whose units run `scripts[name]` (python source; argv after it) with the popen arguments given."""

    def __init__(self, script):
        self.script, self.started, self.stopped, self.procs = script, [], [], {}

    def start(self, name, argv, **popen):
        self.started.append((name, argv, popen.get("env", {})))
        self.procs[name] = p = subprocess.Popen([sys.executable, "-c", self.script, *argv], **popen)
        return p

    def stop(self, name, grace):
        self.stopped.append(name)
        if (p := self.procs.pop(name, None)) is not None:
            p.kill()
            p.wait()

    def running(self, name):
        return name in self.procs and self.procs[name].poll() is None


# the lines of the pinned release's FBWebServer.m that start its screen stream (MJPEG), as it has them
BROADCASTER = """- (void)initScreenshotsBroadcaster
{
  [self readMjpegSettingsFromEnv];
  self.mjpegServer = [[FBMjpegServer alloc] init];
  self.screenshotsBroadcaster = [[FBTCPSocket alloc]
                                 initWithPort:(uint16_t)FBConfiguration.sharedInstance.mjpegServerPort];
  self.mjpegServer.socket = self.screenshotsBroadcaster;
"""


def _source(monkeypatch, tmp_path):
    """The pinned source as if fetched: a folder with the project and the web server's source in it."""
    src = tmp_path / "wda-src"
    (src / wda.PROJECT).mkdir(parents=True)
    (src / wda.SERVER).parent.mkdir(parents=True)
    (src / wda.SERVER).write_text(BROADCASTER)
    monkeypatch.setattr(wda, "fetch", lambda: src)
    return src


def test_wda_fetch_checks_sha256(monkeypatch, tmp_path, capsys):
    """The pinned release is fetched from GitHub with its sha256 checked before unpacking, without a word."""
    archive = tmp_path / "wda.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        data = b"// !$*UTF8*$!\n"
        info = tarfile.TarInfo(f"WebDriverAgent-{wda.VERSION}/{wda.PROJECT}/project.pbxproj")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(config.ConfigError) as e:  # not the pinned bytes
        toolchain.install(wda.tool(), ask=lambda q: False, local=archive)
    assert e.value.key == "download.checksum"
    monkeypatch.setattr(wda, "SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    seen = []
    real = toolchain.install
    monkeypatch.setattr(toolchain, "install", lambda tool, **kw: seen.append(kw) or real(tool, **kw | {"local": archive}))
    folder = wda.fetch()
    assert folder == toolchain.tools_dir() / "wda" / wda.VERSION and (folder / wda.PROJECT / "project.pbxproj").is_file()
    assert seen[0]["asked"] is True and seen[0]["ask"]("?") is False and capsys.readouterr().out == ""


def test_wda_built_once_per_xcode_build(monkeypatch, tmp_path):
    """WDA is built once per WDA version and Xcode build into the tool folder; a failed build is never used."""
    src = _source(monkeypatch, tmp_path)
    run = Units("print('** TEST BUILD SUCCEEDED **')")
    log = tmp_path / "wda-build.log"
    dd = wda.build(run, XCODE, log)
    assert dd == toolchain.tools_dir() / "wda" / f"{wda.VERSION}-local-17C529"
    name, argv, env = run.started[0]
    assert name == "wda" and env["DEVELOPER_DIR"] == XCODE.developer
    assert argv == ["/usr/bin/xcodebuild", "build-for-testing", "-project", str(src / wda.PROJECT), "-scheme",
                    "WebDriverAgentRunner", "-destination", "generic/platform=iOS Simulator", "-derivedDataPath",
                    str(dd), "ARCHS=arm64", "CODE_SIGNING_ALLOWED=NO"]
    assert "TEST BUILD SUCCEEDED" in log.read_text() and run.stopped == ["wda"]
    assert wda.build(run, XCODE, log) == dd and len(run.started) == 1  # built: nothing runs
    other = Xcode(XCODE.app, "26.4", 26, "17E100")
    failing = Units("print('error: no such module XCTest\\n** TEST BUILD FAILED **\\nThe following build commands "
                    "failed:\\n(1 failure)'); raise SystemExit(65)")  # its error line, not the summary's
    with pytest.raises(config.ConfigError, match="error: no such module XCTest"):
        wda.build(failing, other, log)
    with pytest.raises(config.ConfigError):  # tried again, never taken as built
        wda.build(Units("print('** BUILD FAILED **')"), other, log)
    assert wda.build(Units("print('** TEST BUILD SUCCEEDED **')"), other, log).name == f"{wda.VERSION}-local-17E100"


def test_wda_build_waiting_too_long_for_another_is_a_config_error(monkeypatch, tmp_path):
    """Waiting too long for another migration's build lock is a ConfigError, never the lock's bare SystemExit."""
    from harmonify.agent.hmfy import locks

    _source(monkeypatch, tmp_path)

    def busy(*a, **k):
        raise SystemExit("BUSY: hvigor-build.lock is held by another harmonify; try later")

    monkeypatch.setattr(locks, "lock", busy)
    with pytest.raises(config.ConfigError, match="BUSY"):
        wda.build(Units("print('** TEST BUILD SUCCEEDED **')"), XCODE, tmp_path / "wda-build.log")


def test_wda_fetch_meeting_a_busy_tool_folder_is_a_config_error(monkeypatch):
    """A busy tool folder during the fetch is a ConfigError, and a keyed one keeps its key."""
    def busy(*a, **k):
        raise SystemExit("BUSY: .install.lock is held by another harmonify; try later")

    monkeypatch.setattr(toolchain, "install", busy)
    with pytest.raises(config.ConfigError, match="BUSY"):
        wda.fetch()

    def keyed(*a, **k):
        raise config.ConfigError.keyed("download.busy")

    monkeypatch.setattr(toolchain, "install", keyed)
    with pytest.raises(config.ConfigError) as e:
        wda.fetch()
    assert e.value.key == "download.busy"


def test_wda_screen_stream_bound_to_this_computer(monkeypatch, tmp_path):
    """WDA's screen stream, which ignores USE_IP, is patched to bind where its HTTP server does; else nothing builds."""
    src = _source(monkeypatch, tmp_path)
    run = Units("print('** TEST BUILD SUCCEEDED **')")
    wda.build(run, XCODE, tmp_path / "wda-build.log")
    patched = (src / wda.SERVER).read_text()
    assert patched == BROADCASTER.replace(wda.ANCHOR, wda.ANCHOR + wda.LOCAL)
    assert "self.screenshotsBroadcaster.interface = FBConfiguration.sharedInstance.bindingIPAddress;" in patched
    wda.build(run, Xcode(XCODE.app, "26.4", 26, "17E100"), tmp_path / "wda-build.log")  # another build: once
    assert (src / wda.SERVER).read_text() == patched and len(run.started) == 2
    (src / wda.SERVER).write_text("// a re-pinned release, rewritten\n")
    with pytest.raises(config.ConfigError, match="screen stream"):
        wda.build(run, Xcode(XCODE.app, "26.5", 26, "17F1"), tmp_path / "wda-build.log")
    assert len(run.started) == 2


def test_wda_start_waits_for_status_on_a_free_port(monkeypatch, tmp_path):
    """WDA starts on a free port bound to this computer and is back once /status answers; a runner that ends fails."""
    src = _source(monkeypatch, tmp_path)
    wda.derived(XCODE).mkdir(parents=True)
    (wda.derived(XCODE) / wda.MARKER).touch()  # built: the start alone runs
    run = Units(SERVE)
    port = wda.start(run, XCODE, UDID, tmp_path / "wda.log")
    try:
        name, argv, env = run.started[0]
        dd = toolchain.tools_dir() / "wda" / f"{wda.VERSION}-local-17C529"
        assert name == "wda" and env["DEVELOPER_DIR"] == XCODE.developer
        stream = argv.pop()  # its screen stream on a free port too: 9100 may be the user's Appium's
        assert argv == ["/usr/bin/xcodebuild", "test-without-building", "-project", str(src / wda.PROJECT), "-scheme",
                        "WebDriverAgentRunner", "-destination", f"id={UDID}", "-derivedDataPath", str(dd),
                        "-resultBundlePath", str(tmp_path / "wda-results" / "run.xcresult"),
                        f"USE_PORT={port}", "USE_IP=127.0.0.1", f"UPGRADE_TIMESTAMP={UDID}"]
        assert stream.startswith("MJPEG_SERVER_PORT=") and int(stream.split("=")[1]) not in (port, 9100)
        assert wda.alive(port, UDID)
    finally:
        wda.stop(run)
    assert run.stopped == ["wda"] and not wda.alive(port, UDID)
    again = Units(SERVE)  # started again within a round: on the port the round's values name
    try:
        assert wda.start(again, XCODE, UDID, tmp_path / "wda.log", port=port) == port
        assert f"USE_PORT={port}" in again.started[0][1] and wda.alive(port, UDID)
    finally:
        wda.stop(again)
    with pytest.raises(config.ConfigError, match="Testing failed: no simulator"):
        wda.start(Units("print('Testing failed: no simulator')"), XCODE, UDID, tmp_path / "wda.log")
    ended = (  # the runner's port held by another program (a real run's lines): its own line, not xcodebuild's banner
        "WebDriverAgentRunner-Runner[99531:24130640] Last attempt to start web server failed with error Error Domain="
        'com.facebook.WebDriverAgent Code=1 "Unable to start web server on port 59158"\n** TEST EXECUTE FAILED **')
    with pytest.raises(config.ConfigError, match="Unable to start web server on port 59158"):
        wda.start(Units(f"print({ended!r})"), XCODE, UDID, tmp_path / "wda.log")
    with pytest.raises(config.ConfigError, match=r"\(it ended\): no output"):  # its own lines only: never an earlier's
        wda.start(Units("pass"), XCODE, UDID, tmp_path / "wda.log")
    log = (tmp_path / "wda.log").read_text()  # WDA starts again each round; an earlier one's lines are kept
    assert "Testing failed: no simulator" in log and "Unable to start web server" in log and log.count(
        "==== WebDriverAgent started again, ") >= 2
    monkeypatch.setattr(wda, "START_SECONDS", 1)
    with pytest.raises(config.ConfigError, match=r"\(no answer within "):  # stopped by harmonify, not ended
        wda.start(Units("import time; time.sleep(30)"), XCODE, UDID, tmp_path / "wda.log")


@pytest.mark.posix  # Windows lets a second HTTPServer (SO_REUSEADDR) bind a port in use: ours never fails to bind
# there, and WDA runs on a Mac only
def test_wda_answering_from_another_simulator_is_never_ours(monkeypatch, tmp_path):
    """Only a /status naming our Simulator is ours; when another WDA took the port, the start fails with its log line."""
    _source(monkeypatch, tmp_path)
    wda.derived(XCODE).mkdir(parents=True)
    (wda.derived(XCODE) / wda.MARKER).touch()
    other, taken = "BBBBBBBB-0000-0000-0000-000000000002", wda.free_port()
    p = subprocess.Popen([sys.executable, "-c", SERVE, f"USE_PORT={taken}", f"UPGRADE_TIMESTAMP={other}"])
    try:
        while not wda.Client(taken).ready(timeout=0.2):
            assert p.poll() is None
        picks, free = iter([taken]), wda.free_port  # ours is given the port the other took meanwhile
        monkeypatch.setattr(wda, "free_port", lambda: next(picks, 0) or free())
        run = Units(SERVE)
        with pytest.raises(config.ConfigError, match=r"\(it ended\): .*Address already in use"):
            wda.start(run, XCODE, UDID, tmp_path / "wda.log")
        assert not run.procs and wda.alive(taken, other) and not wda.alive(taken, UDID)
    finally:
        p.kill()
        p.wait()


def test_wda_result_bundle_kept_private_and_removed(monkeypatch, tmp_path):
    """xcodebuild's result bundle, which holds what WDA typed, stays in a private folder of the run's logs, then goes."""
    _source(monkeypatch, tmp_path)
    dd = wda.derived(XCODE)
    dd.mkdir(parents=True)
    (dd / wda.MARKER).touch()
    old = dd / "Logs/Test/Test-WebDriverAgentRunner-2026.11.05.xcresult/Staging"
    old.mkdir(parents=True)
    (old / "Session.log").write_text("Type 'pässword'")
    results = tmp_path / "wda-results"
    (results / "run.xcresult").mkdir(parents=True)  # a killed run's
    run = Units(SERVE)
    wda.start(run, XCODE, UDID, tmp_path / "wda.log")
    try:
        assert not (dd / "Logs/Test").exists()
        assert results.is_dir() and not any(results.iterdir())
        assert os.name == "nt" or results.stat().st_mode & 0o777 == 0o700  # Windows keeps no mode bits
    finally:
        wda.stop(run)
    assert not results.exists()
    monkeypatch.setattr(wda, "START_SECONDS", 1)
    with pytest.raises(config.ConfigError):  # a start that failed: gone too
        wda.start(Units("import time; time.sleep(30)"), XCODE, UDID, tmp_path / "wda.log")
    assert not results.exists()


def test_wda_stopped_at_run_end(monkeypatch):
    """At the run's end WebDriverAgent stops before its Simulator is deleted, and its result bundle always goes."""
    m = make("Weather_20261104-100000")
    order = []
    monkeypatch.setattr(simulator, "end", lambda: order.append("simulator"))
    monkeypatch.setattr(wda, "stop", lambda run: order.append("wda"))

    class Running(FakeRun):
        def running(self, name):
            return name == "wda"

    agent_loop._end(Running(m.work), None, m, [], ("error", "x"))
    assert order == ["wda", "simulator"]
    del order[:]
    monkeypatch.setattr(wda, "drop", lambda: order.append("results"))
    agent_loop._end(FakeRun(m.work), None, m, [], ("error", "x"))
    assert order == ["results", "simulator"]  # one that ended by itself: its result bundle still removed


@pytest.mark.skipif(sys.platform != "darwin", reason="iOS apps migrate on a Mac only")
def test_wda_unit_name_allowed(tmp_path):
    """`wda` is a unit of the run (macOS's process control; Linux's and Windows' allow the name too)."""
    from harmonify.system import processes  # each platform's Run: macOS's macrun imports fcntl, Windows has none

    run = processes.Run(tmp_path)
    run.open()
    try:
        assert run.start("wda", [sys.executable, "-c", "pass"]).wait() == 0
    finally:
        run.close()


def test_a_stopped_runner_leaves_its_port_before_one_starts_on_it(monkeypatch, tmp_path):
    """A stopped runner is ended in the Simulator and its port waited free; one still held is a ConfigError."""
    import socket

    asked = []
    monkeypatch.setattr(simulator, "simctl", lambda x, *a, **k: asked.append(a))
    free = wda.free_port()
    wda.ended(XCODE, UDID, free)
    assert asked == [("terminate", UDID, wda.RUNNER)]
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        with pytest.raises(config.ConfigError, match="still in use"):
            wda.ended(XCODE, UDID, held.getsockname()[1], seconds=1)


def test_a_long_wda_log_is_kept_once_and_begun_again(monkeypatch, tmp_path):
    """wda.log is appended at each start; beyond LOG_BYTES it is kept as wda.log.1 and a new one begun."""
    _source(monkeypatch, tmp_path)
    wda.derived(XCODE).mkdir(parents=True)
    (wda.derived(XCODE) / wda.MARKER).touch()
    log = tmp_path / "wda.log"
    log.write_text("x" * 100)
    monkeypatch.setattr(wda, "LOG_BYTES", 50)
    run = Units(SERVE)
    try:
        wda.start(run, XCODE, UDID, log)
    finally:
        wda.stop(run)
    assert (tmp_path / "wda.log.1").read_text() == "x" * 100 and "x" * 100 not in log.read_text()


def test_wda_start_iphone_binds_loopback_only(monkeypatch, tmp_path):
    """On an iPhone WDA starts with -project and -scheme (-xctestrun drops USE_IP) and is reached over USB locally."""
    from harmonify.devices import usbmux

    _source(monkeypatch, tmp_path)
    run = Units("print('** TEST BUILD SUCCEEDED **')")
    dd = wda.build(run, XCODE, tmp_path / "wda-build.log", bundle="dev.harmonify.team000001.wda")
    argv = run.started[0][1]
    assert "generic/platform=iOS" in argv and "CODE_SIGNING_ALLOWED=NO" in argv and dd != wda.derived(XCODE)
    assert "PRODUCT_BUNDLE_IDENTIFIER=dev.harmonify.team000001.wda" in argv
    forwarded = []
    monkeypatch.setattr(wda, "PHONE_PORT", wda.free_port())  # the fake runner below listens on it here
    monkeypatch.setattr(usbmux, "forward", lambda udid, phone, local: forwarded.append((udid, phone))
                        or (phone, lambda: forwarded.append("closed")))
    run = Units(SERVE)
    port = wda.start(run, XCODE, "00000000-0000000000000001", tmp_path / "wda.log", bundle="dev.harmonify.team000001.wda")
    try:
        argv = run.started[0][1]
        assert argv[argv.index("-destination") + 1] == "id=00000000-0000000000000001" and "-xctestrun" not in argv
        assert "-project" in argv and "-scheme" in argv and "USE_IP=127.0.0.1" in argv
        assert argv[argv.index("-derivedDataPath") + 1] == str(dd)
        assert forwarded == [("00000000-0000000000000001", wda.PHONE_PORT)]
        assert wda.alive(port, "00000000-0000000000000001")
    finally:
        wda.stop(run)
    assert forwarded[-1] == "closed"  # its local port free for the next start
    # a locked iPhone: xcodebuild's own words (seen on an iPhone 12, iOS 18.7) become a step the customer can take
    locked = ("WebDriverAgentRunner-Runner (2066) encountered an error (The test runner failed to initialize for UI "
              "testing. (Underlying Error: Authentication canceled.))")
    with pytest.raises(config.ConfigError) as e:
        wda.start(Units(f"print({locked!r})"), XCODE, "00000000-0000000000000001", tmp_path / "wda.log",
                  bundle="dev.harmonify.team000001.wda")
    assert e.value.key == "ios_run.iphone_locked"
