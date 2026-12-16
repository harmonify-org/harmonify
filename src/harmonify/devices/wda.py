"""Appium's WebDriverAgent (WDA) in the run's iOS Simulator: its pinned source fetched into the tool folder,
built once per Xcode build, started for the run's Simulator as the run's unit `wda`, and its HTTP API on this
computer (stdlib http.client only). WDA works in points, not the screenshot's pixels (hmfy/ios.py converts). Light at
import: hmfy's iOS commands use the client."""

from __future__ import annotations

import contextlib
import errno
import http.client
import io
import json
import os
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from harmonify import config

if TYPE_CHECKING:
    from harmonify.toolchain import Tool
    from harmonify.toolchain.xcode import Xcode

# the newest release Xcode 26.3 builds: from 16.12.11 on the runner embeds lib_TestingInterop.dylib,
# which only newer Xcodes have. Its CI builds it with Xcode 16.4 and 27.0 (xcode.MIN_MAJOR: 16)
VERSION = "16.12.10"
URL = f"https://github.com/appium/WebDriverAgent/archive/refs/tags/v{VERSION}.tar.gz"
SIZE, SHA256 = 548031, "e6aa0e838c6a2d21096adadacf7ebcfa1389ef534dad9f3827a9871596dbbb9f"  # GitHub's archive of it
PROJECT = "WebDriverAgent.xcodeproj"
SCHEME = "WebDriverAgentRunner"
RUNNER = "com.facebook.WebDriverAgentRunner.xctrunner"  # its runner app's bundle ID in the Simulator
IPHONE_PRODUCTS = "Build/Products/Debug-iphoneos"
PHONE_PORT = 8100  # WDA's on the iPhone, on the phone's own 127.0.0.1: only this computer reaches it (usbmux)
XCODEBUILD = "/usr/bin/xcodebuild"
BUILT, MARKER = "** TEST BUILD SUCCEEDED **", ".built"
BUILD_SECONDS = 1800
START_SECONDS = 600  # a first start on a new Simulator took 200 s on an M-series Mac
UNIT = "wda"
# the release starts its screen stream (MJPEG, port 9100) on every network interface whatever USE_IP says: the
# Simulator's screen to anyone on the network (seen for real). One line, put in before the build, binds it where the
# HTTP server is; PATCH names the build folder, so a build from before the patch is never used
SERVER = Path("WebDriverAgentLib/Routing/FBWebServer.m")
ANCHOR = "initWithPort:(uint16_t)FBConfiguration.sharedInstance.mjpegServerPort];\n"
LOCAL = "  self.screenshotsBroadcaster.interface = FBConfiguration.sharedInstance.bindingIPAddress;\n"
PATCH = "local"
# xcodebuild's result bundle of the run: WDA names each typed event "Type '<its first characters>'" (the test
# account's password too), so it lives in a private folder beside the run's log (RESULTS), never the build folder
# every run shares, and goes when WDA stops (drop)
RESULTS = "wda-results"
_results: Path | None = None
_forward: Callable[[], None] | None = None  # closes the iPhone's USB forward
TIMEOUT = 60
LOG_BYTES = 50 * 2**20  # wda.log beyond this at a start: kept as wda.log.1 (one), and a new one begun
KEYS_PER_SECOND = 30  # WDA typed 58-59 a second in an iOS 26.3 Simulator: half that, for a slower Mac
SETTLE = 3  # s WDA waits, after a link, for the app it opened it in to stop moving
# a connection reset or refused: WDA ran out of file descriptors (it keeps every connection's until it ends), or
# ended. Never a timeout: a slow screen isn't a dead WDA
LOST = (ConnectionResetError, ConnectionRefusedError, BrokenPipeError, ConnectionAbortedError)


class Lost(OSError):
    """WDA was lost and `recover` didn't get this request done: still lost to the caller (lost)."""


def lost(e: BaseException) -> bool:
    """WDA lost (LOST, Lost), or macOS's EINVAL for a send on a connection the peer reset. Never WDA's own answer."""
    return isinstance(e, (*LOST, Lost)) or isinstance(e, OSError) and e.errno == errno.EINVAL


def _harmless(method: str, path: str) -> bool:
    """A request sent twice changes nothing on the screen: a GET, or a new session (POST /session)."""
    return method == "GET" or (method, path) == ("POST", "/session")


def _value(raw: bytes) -> object:
    reply = json.loads(raw)
    return reply.get("value") if isinstance(reply, dict) else None


class Client:
    def __init__(self, port: int, recover: Callable[[], None] | None = None):
        """`port`: the run's WDA (the round's value): never a guessed one, where the user's own Appium may listen.
        `recover`: called once when WDA is lost (LOST) to start it again on the same port (hmfy's wda-restart), then
        the request is sent again in a new session."""
        self.port, self.recover = port, recover
        self._session = ""
        self._conn: http.client.HTTPConnection | None = None

    def _send(self, method: str, path: str, data: bytes | None, timeout: float) -> tuple[int, str, bytes]:
        """(status, reason, body) on this client's one connection, kept for its next requests: WDA keeps every
        connection's file descriptor until it ends, so a command opens one, not one per request. One WDA
        closed since it was last used is opened once more for a request sent twice to no effect (_harmless); never an
        action, which may have been carried out. Never through a proxy: http.client connects itself."""
        reused = self._conn is not None
        if self._conn is None:
            self._conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        conn = self._conn
        conn.timeout = timeout
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
        try:
            conn.request(method, path, data, {"Content-Type": "application/json"})
            r = conn.getresponse()
            return r.status, r.reason, r.read()
        except (http.client.HTTPException, OSError) as e:
            conn.close()
            self._conn = None
            if reused and _harmless(method, path) and lost(e):
                return self._send(method, path, data, timeout)
            raise

    def _call(self, method: str, path: str, body: object = None, timeout: float = TIMEOUT) -> object:
        """The reply's `value`. Every failure raises OSError: the network, a torn reply (http.client's), one that
        isn't JSON, and WDA's own error reply, with its message. WDA lost (LOST) with `recover`: started again, once;
        a harmless request (_harmless) is sent again (in a new session when its path named the old one), an action
        isn't: it may have been carried out (a tap, typed text), so the caller looks at the screen and runs it again
        (OSError saying so)."""
        data = None if body is None else json.dumps(body).encode()
        try:
            status, reason, raw = self._send(method, path, data, timeout)
        except OSError as e:  # http.client's RemoteDisconnected too: a ConnectionResetError
            if self.recover is None or not lost(e):
                raise
            recover, self.recover = self.recover, None  # once: a WDA that is lost again is the caller's error
            old, self._session = self._session, ""
            try:
                recover()
            except OSError as why:  # harmonify's own answer kept: it tried, and couldn't
                raise Lost(f"{e}; {why}") from None
            if not _harmless(method, path):
                raise Lost(f"{e}; harmonify started WebDriverAgent again, but this action may or may not have been "
                           "done: look at the screen, then run the command again") from None
            return self._call(method, path.replace(old, self.session()) if old and old in path else path, body,
                              timeout)
        except http.client.HTTPException as e:
            raise OSError(f"a broken answer ({type(e).__name__})") from None
        if status >= 400:  # WDA answered: {"value": {"error": ..., "message": ...}}
            try:
                said = _value(raw)
            except ValueError:
                said = None
            message = said.get("message") if isinstance(said, dict) else None
            raise OSError(f"HTTP {status}: {message or reason}") from None
        try:
            return _value(raw)
        except ValueError as e:
            raise OSError(f"its answer isn't JSON: {e}") from None

    def session(self) -> str:
        """A session for the screen as it is (no app named), made on first use."""
        if not self._session:
            value = self._call("POST", "/session", {"capabilities": {"alwaysMatch": {}}})
            if not isinstance(value, dict) or not isinstance(value.get("sessionId"), str):
                raise OSError("WebDriverAgent gave no session")
            self._session = value["sessionId"]
        return self._session

    def source(self) -> dict:
        """The screen's element tree: nested dicts with `type` (no XCUIElementType prefix), `label`, `value`,
        `rawIdentifier`, `traits` ("Selected, Button"), `rect` (points) and `children`."""
        tree = self._call("GET", "/source?format=json")
        if not isinstance(tree, dict):
            raise OSError("WebDriverAgent gave no screen tree")
        return tree

    def window_size(self) -> tuple[float, float]:
        size = self._call("GET", f"/session/{self.session()}/window/size")
        try:
            w, h = float(size["width"]), float(size["height"])  # type: ignore[index]
        except (KeyError, TypeError, ValueError):
            w = h = 0
        if not (w > 0 and h > 0):  # the scale divides by it
            raise OSError(f"no window size in its answer ({size!r:.100})")
        return w, h

    def touch(self, points: list[tuple[float, float, int]]) -> None:
        """One finger, in points: down at the first point, each next one reached in its ms (the same point again:
        held there that long), then up."""
        x, y, _ = points[0]
        steps: list[dict[str, object]] = [{"type": "pointerMove", "duration": 0, "x": x, "y": y},
                                          {"type": "pointerDown", "button": 0}]
        for (px, py, _), (x, y, ms) in zip(points, points[1:]):
            steps.append({"type": "pause", "duration": ms} if (x, y) == (px, py) else
                         {"type": "pointerMove", "duration": ms, "x": x, "y": y})
        steps.append({"type": "pointerUp", "button": 0})
        self.act(steps)

    def act(self, steps: list[dict[str, object]]) -> None:
        """One finger's W3C pointer actions (moves in points, pauses in ms). WDA answers once they have run: waited
        for as long as they take, and TIMEOUT more."""
        took = sum(float(s.get("duration") or 0) for s in steps) / 1000  # type: ignore[arg-type]
        self._call("POST", f"/session/{self.session()}/actions", {"actions": [
            {"type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"}, "actions": steps}]},
            timeout=TIMEOUT + took)

    def fingers(self, paths: list[list[dict[str, object]]]) -> None:
        """Several fingers' W3C pointer actions at once (a pinch, a rotation): one touch pointer each."""
        took = max(sum(float(s.get("duration") or 0) for s in p) for p in paths) / 1000  # type: ignore[arg-type]
        self._call("POST", f"/session/{self.session()}/actions", {"actions": [
            {"type": "pointer", "id": f"finger{i + 1}", "parameters": {"pointerType": "touch"}, "actions": p}
            for i, p in enumerate(paths)]}, timeout=TIMEOUT + took)

    def keys(self, text: str) -> None:
        """Typed into the focused field, as the keyboard would. WDA answers once all is typed: waited for that too."""
        self._call("POST", f"/session/{self.session()}/wda/keys", {"value": [text]},
                   timeout=TIMEOUT + len(text) / KEYS_PER_SECOND)

    def home(self) -> None:
        self._call("POST", "/wda/homescreen")

    def open_url(self, url: str, bundle: str) -> None:
        """`url` opened in the app `bundle` itself (XCTest's openURL usingApplication, iOS 16.4 and later), never in
        the one iOS picks for its scheme; answered once that app has settled, or SETTLE s."""
        self._call("POST", f"/session/{self.session()}/url", {"url": url, "bundleId": bundle,
                                                               "idleTimeoutMs": SETTLE * 1000}, timeout=TIMEOUT + SETTLE)

    def screenshot(self) -> bytes:
        """The screen as PNG bytes (an iPhone's too: simctl can't take it)."""
        import base64

        return base64.b64decode(str(self._call("GET", "/screenshot")))

    def reset_auth(self, resource: int) -> None:
        """The app in front asked again for `resource` (XCUIProtectedResource): iOS ends the app."""
        self._call("POST", f"/session/{self.session()}/wda/resetAppAuth", {"resource": resource})

    def terminate(self, bundle: str) -> None:
        self._call("POST", f"/session/{self.session()}/wda/apps/terminate", {"bundleId": bundle})

    def active_bundle(self) -> str:
        """The bundle ID of the app in front; "" when WDA says none."""
        info = self._call("GET", "/wda/activeAppInfo")
        return str(info.get("bundleId") or "") if isinstance(info, dict) else ""


    def ready(self, timeout: float = 3, udid: str = "") -> bool:
        """Whether WDA answers its session-free /status (a short wait: one still starting may hold the line); with
        `udid`, only the one started for that Simulator (`start` gives it its UDID, sent back as build.upgradedAt)."""
        try:
            value = self._call("GET", "/status", timeout=timeout)
        except OSError:
            return False
        build = value.get("build") if isinstance(value, dict) else None
        return isinstance(value, dict) and value.get("ready", True) is not False and (
            not udid or isinstance(build, dict) and build.get("upgradedAt") == udid)


def tool() -> Tool:
    from harmonify.toolchain import WDA, Tool

    return Tool(WDA, VERSION, "tool.wda", (("version", VERSION),), URL, SIZE, ("sha256", SHA256), "tar.gz", 4 * SIZE)


def fetch() -> Path:
    """The pinned source, downloaded once into the tool folder with its sha256 checked; its folder. Asked of nobody:
    0.6 MB, part of running an iOS app. Its lines go nowhere: the live screen owns the terminal."""
    from harmonify import toolchain

    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return toolchain.install(tool(), ask=lambda question: False, asked=True)
    except SystemExit as e:  # the tool folder's install lock BUSY: as build's lock, never the run's crash
        if isinstance(e, config.ConfigError):
            raise
        raise config.ConfigError(str(e.code)) from None


def derived(x: Xcode, bundle: str = "") -> Path:
    """The build for `x`: one per WDA version and Xcode build (a new pin or an Xcode update builds again); for an
    iPhone one per harmonify bundle ID (the customer's team) too."""
    from harmonify import toolchain

    return toolchain.tools_dir() / toolchain.WDA / (f"{VERSION}-{PATCH}-{x.build or x.version}" +
                                                    (f"-iphoneos-{bundle}" if bundle else ""))


def built(x: Xcode, bundle: str = "") -> bool:
    return (derived(x, bundle) / MARKER).is_file()


def runner_app(x: Xcode, bundle: str) -> Path:
    """The iPhone build's runner app, signed outside the box before each start (its bundle ID: bundle + .xctrunner)."""
    return derived(x, bundle) / IPHONE_PRODUCTS / "WebDriverAgentRunner-Runner.app"


def _last(log: Path, start: int = 0) -> str:
    """The log's last error line from byte `start` on (xcodebuild's `error: ...`, else a failed test run's: the
    runner's own before xcodebuild's `** ... FAILED **` banner), else its last line."""
    try:
        with open(log, "rb") as f:
            f.seek(start)
            text = f.read().decode("utf-8", errors="replace")
        lines = [x.strip() for x in text.splitlines() if x.strip()]
    except OSError:
        lines = []
    failed = [x for x in lines if "failed" in x.lower()]
    errors = [x for x in lines if "error:" in x] or [x for x in failed if not x.startswith("** ")] or failed
    return ((errors or lines or ["no output"])[-1])[:300]


def _env(x: Xcode) -> dict[str, str]:
    from harmonify.system import env as system_env

    return system_env.allowed() | {"DEVELOPER_DIR": x.developer}


def _patch(src: Path) -> None:
    """The screen stream bound to USE_IP (SERVER above), once; ConfigError for a source without the line to patch."""
    from harmonify.system import files

    try:
        text = (src / SERVER).read_text(encoding="utf-8")
    except (OSError, ValueError):
        text = ""
    if LOCAL in text:
        return
    if text.count(ANCHOR) != 1:
        raise config.ConfigError("WebDriverAgent's source isn't the one harmonify knows: its screen stream can't be "
                                 "kept to this computer, so it isn't built")
    files.atomic_write(src / SERVER, text.replace(ANCHOR, ANCHOR + LOCAL).encode(), mode=0o644, prefix=".patch-")


def build(run, x: Xcode, log: Path, bundle: str = "") -> Path:  # type: ignore[no-untyped-def]
    """WDA built for any iOS Simulator (generic: every run's new Simulator uses one build), unsigned, Apple silicon
    only, as the run's unit (a killed run ends it), under the build lock (one heavy build at a time on this computer;
    another migration building the same one is waited for). Marked built only on xcodebuild's own word. Its output in
    `log`. ConfigError when it fails. With `bundle`: for any iPhone under that bundle ID, signed later."""
    from harmonify.agent.hmfy import locks
    from harmonify.system import files
    from harmonify.toolchain import hvigor

    dd = derived(x, bundle)
    if built(x, bundle):
        return dd
    src = fetch()
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(locks.lock(hvigor.build_lock(), "building WebDriverAgent", wait=BUILD_SECONDS))
        except SystemExit as e:  # BUSY: another migration's build held it all that time; the run's end says why
            raise config.ConfigError(str(e.code)) from None
        if built(x, bundle):
            return dd
        _patch(src)
        dd.mkdir(parents=True, exist_ok=True)
        argv = [XCODEBUILD, "build-for-testing", "-project", str(src / PROJECT), "-scheme", SCHEME, "-destination",
                "generic/platform=iOS" if bundle else "generic/platform=iOS Simulator", "-derivedDataPath", str(dd),
                "ARCHS=arm64", "CODE_SIGNING_ALLOWED=NO", *([f"PRODUCT_BUNDLE_IDENTIFIER={bundle}"] if bundle else [])]
        code = _run(run, argv, x, log, BUILD_SECONDS)
        if code != 0 or BUILT not in log.read_text(encoding="utf-8", errors="replace"):
            raise config.ConfigError(f"WebDriverAgent's build failed: {_last(log)}")
        files.atomic_write(dd / MARKER, b"", mode=0o600, prefix=".built-")
    return dd


def _run(run, argv: list[str], x: Xcode, log: Path, timeout: float) -> int | None:  # type: ignore[no-untyped-def]
    from harmonify import system

    with open(log, "wb") as out:
        p = run.start(UNIT, argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=_env(x))
        try:
            return system.wait(p, timeout)
        except subprocess.TimeoutExpired:
            raise config.ConfigError(f"WebDriverAgent's build gave no result within {timeout // 60:.0f} min") from None
        finally:
            run.stop(UNIT, grace=10)


def free_port() -> int:
    """A port no one listens on now, on this computer (WDA's own default, 8100, may be the user's Appium)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(run, x: Xcode, udid: str, log: Path, port: int = 0, bundle: str = "") -> int:  # type: ignore[no-untyped-def]
    """WDA (built first when it isn't) running in Simulator `udid` as the run's unit `wda`, listening on `port`, else
    a free port, of this computer only (USE_IP: never the network's; its screen stream too, on another free port);
    the port once /status answers naming `udid`: another program (another WDA, an Appium) may take the port before
    ours binds it, and ours then ends. ConfigError when it ends or doesn't answer within START_SECONDS, with its log's
    last line. With `bundle`: on the iPhone `udid`, its runner signed by the caller, listening on the phone's own
    127.0.0.1 and reached through `port` here over USB."""
    from harmonify.system import files

    global _results, _forward
    dd = build(run, x, log.with_name(log.stem + "-build.log"), bundle)
    files.remove_tree(dd / "Logs" / "Test")  # bundles an earlier harmonify left there
    drop()
    _results = log.with_name(RESULTS)
    files.remove_tree(_results)  # a killed run's
    _results.mkdir(mode=0o700)
    port = port or free_port()
    while (stream := free_port()) == port:  # its screen stream's: 9100 may be the user's Appium's
        pass
    if bundle:
        from harmonify.devices import usbmux

        port, _forward = usbmux.forward(udid, PHONE_PORT, port)
        stream = PHONE_PORT + 1  # on the phone: nothing else of the customer's listens there
    # UPGRADE_TIMESTAMP: a value the runner's scheme passes on and /status sends back, so its answer names the
    # Simulator; USE_PORT: that port only (another program holding it: the runner ends, abort() in FBWebServer)
    argv = [XCODEBUILD, "test-without-building", "-project", str(fetch() / PROJECT), "-scheme", SCHEME,
            "-destination", f"id={udid}", "-derivedDataPath", str(dd), "-resultBundlePath",
            str(_results / "run.xcresult"), f"USE_PORT={PHONE_PORT if bundle else port}", "USE_IP=127.0.0.1",
            f"UPGRADE_TIMESTAMP={udid}",
            f"MJPEG_SERVER_PORT={stream}"]
    # appended: WDA starts again each round and when it is lost, and an earlier one's lines say why
    with contextlib.suppress(OSError):
        if log.stat().st_size > LOG_BYTES:
            os.replace(log, log.with_name(log.name + ".1"))
    with open(log, "ab") as out:
        if out.tell():
            out.write(f"\n==== WebDriverAgent started again, {time.strftime('%Y-%m-%d %H:%M:%S %z')} ====\n".encode())
            out.flush()
        begin = out.tell()  # this start's own lines from here (_last)
        p = run.start(UNIT, argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=_env(x))
    client, end = Client(port), time.monotonic() + START_SECONDS
    while not client.ready(udid=udid):
        if p.poll() is not None or time.monotonic() > end:
            why = "it ended" if p.returncode is not None else f"no answer within {START_SECONDS // 60} min"
            stop(run)
            where, said = "on the iPhone" if bundle else "in the iOS Simulator", _last(log, begin)
            if bundle and "Authentication canceled" in said:  # iOS asked for the passcode on a locked iPhone
                raise config.ConfigError.keyed("ios_run.iphone_locked")
            raise config.ConfigError(f"WebDriverAgent didn't start {where} ({why}): {said}")
        time.sleep(1)
    return port


def alive(port: int, udid: str) -> bool:
    """WDA answers on `port` from Simulator `udid`: between rounds another one may have taken the port of ours."""
    return Client(port).ready(udid=udid)


def stop(run) -> None:  # type: ignore[no-untyped-def]
    global _forward
    run.stop(UNIT, grace=10)
    if _forward is not None:  # the iPhone's USB forward: its local port free for the next start
        _forward()
        _forward = None
    drop()


def ended(x: Xcode, udid: str, port: int, seconds: float = 30) -> None:
    """The runner in Simulator `udid` ended and `port` free, after stop(): the runner app outlives xcodebuild a while
    and may hold the port, where one started again would fail to bind, or the old one answer its /status. It
    is ended in the Simulator; ConfigError when the port is still held after `seconds`."""
    from harmonify.devices import simulator

    simulator.simctl(x, "terminate", udid, RUNNER)  # not running: an error simctl says, nothing to do
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.5)
    raise config.ConfigError(f"WebDriverAgent's port {port} is still in use after it stopped")


def drop() -> None:
    """The run's result bundle removed (RESULTS): at WDA's stop, and at the run's end when WDA ended by itself."""
    global _results
    if _results is not None:
        from harmonify.system import files

        files.remove_tree(_results)
        _results = None
