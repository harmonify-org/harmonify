"""hmfy's src-* commands for an iOS original: simctl and WebDriverAgent faked, coordinates in screenshot
pixels on the AI's side."""

import contextlib
import json
import http.client
import os
import plistlib
import socket
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from harmonify import config
from harmonify.agent.hmfy import android, harmonyos, ios, verdicts
from harmonify.devices import simulator, wda
from harmonify.toolchain.xcode import Xcode

from test_simulator import DUO_SCREENSHOT

XCODE = Xcode(Path("/Applications/Xcode.app"), "26.3", 26)
UDID = "AAAAAAAA-0000-0000-0000-000000000001"
BUNDLE = "com.example.Weather-Dev"  # a bundle ID may hold "-", an Android package can't


def png(w: int, h: int) -> bytes:
    """A PNG's signature and IHDR: all the size reading needs."""
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr
            + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr)))


class FakeSimctl:
    def __init__(self, screen=(1206, 2622)):
        self.calls: list[tuple[str, ...]] = []
        self.screen = screen
        self.app = Path()  # the installed app's folder (get_app_container)
        self.err = b""  # what simctl writes to stderr alongside
        self.pushed: list[bytes] = []  # each push's payload, as simctl read it

    def __call__(self, x, *args, timeout=60):
        assert x == XCODE
        self.calls.append(args)
        if args[:1] == ("io",) and self.screen:  # as Xcode 26.6's: the picture goes to the file named, even "-"
            Path(args[-1]).write_bytes(png(*self.screen))  # (its help says "-" is stdout); stdout stays empty
        out = b"dark\n" if args[-1:] == ("appearance",) else b""
        if args[:1] == ("push",):
            self.pushed.append(Path(args[-1]).read_bytes())
        if args[:1] == ("get_app_container",):
            out = str(self.app).encode() + b"\n"
        if args[2:] == ("com.apple.DocumentsApp", "groups"):  # Files' group folders: On My iPhone's is LocalStorage's
            out = (f"group.com.apple.DocumentManager\t{self.app.parent / 'dm'}\n"
                   f"group.com.apple.FileProvider.LocalStorage\t{self.app.parent / 'local'}\n").encode()
        if args[-3:] == ("defaults", "read", "-g") or args[-1:] == ("AppleLanguages",):
            out = b'(\n    "en-US"\n)\n'
        return subprocess.CompletedProcess(["xcrun", "simctl", *args], 0, out, self.err)


class FakeWDA:
    def __init__(self, tree=None, window=(402, 874)):
        self.tree, self.window, self.touches, self.did = tree, window, [], []
        self.refuse = ""  # WDA's error opening a link

    def open_url(self, url, bundle):
        if self.refuse:
            raise OSError(self.refuse)
        self.did.append(("url", url, bundle))

    def source(self):
        return self.tree

    def window_size(self):
        return self.window

    def touch(self, points):
        self.touches.append(points)

    def act(self, steps):
        self.did.append(("act", steps))

    def fingers(self, paths):
        self.did.append(("fingers", paths))

    def keys(self, text):
        self.did.append(("keys", text))

    def home(self):
        self.did.append(("home",))


@pytest.fixture
def sim(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # a picture simctl saves under a relative name lands here, not in the repository
    fake = FakeSimctl()
    monkeypatch.setattr(simulator, "simctl", fake)
    monkeypatch.setattr(ios, "_xcode", lambda: XCODE)
    monkeypatch.setattr(ios, "SRC_DEVICE", UDID)
    monkeypatch.setattr(ios, "SOURCE_PACKAGE", BUNDLE)
    monkeypatch.setattr(ios, "SETTLE", 0)
    monkeypatch.setattr(ios, "OUT", tmp_path / "screenshots")
    monkeypatch.setattr(harmonyos, "OUT", tmp_path / "screenshots")
    monkeypatch.setattr(harmonyos, "WORK", tmp_path)
    monkeypatch.setattr(ios, "WORK", tmp_path)
    fake.app = tmp_path / "Weather.app"
    fake.app.mkdir()
    with open(fake.app / "Info.plist", "wb") as f:  # binary, as Xcode writes it into the build
        plistlib.dump({"CFBundleIdentifier": BUNDLE, "CFBundleURLTypes": [{"CFBundleURLSchemes": ["Weather"]}]}, f,
                      fmt=plistlib.FMT_BINARY)
    fake.wda = FakeWDA()
    monkeypatch.setattr(ios, "_client", lambda: fake.wda)
    return fake


# one screen: (type, WDA attributes, rect in points, the Android flags it should print, children). WDA 16.12.10's real
# keys: selection is only in `traits` ("Selected, Button"), never an isSelected key; its booleans are "1"/"0"
SCREEN = ("Application", {"label": "Weather"}, (0, 0, 402, 874), "", [
    ("Window", {}, (0, 0, 402, 874), "", [
        ("Other", {}, (0, 0, 402, 874), "", [
            ("XCUIElementTypeButton", {"label": "Add", "rawIdentifier": "add", "traits": "Button",
                                       "isEnabled": "1"}, (10, 20, 100, 44), "clickable", []),
            ("TextField", {"value": "Paris", "label": "City"}, (10, 80, 382, 40), "clickable", []),
            ("Switch", {"value": "1", "label": "Units"}, (300, 140, 51, 31), "clickable checked", []),
            ("Table", {}, (0, 200, 402, 600), "scrollable", [
                ("Cell", {"label": "Row"}, (0, 200, 402, 44), "clickable", [
                    ("StaticText", {"label": "Row", "traits": "StaticText, Selected"}, (16, 210, 100, 24), "selected", [])])]),
        ])])])


def wda_json(node):
    kind, attrs, (x, y, w, h), _, kids = node
    return {"type": kind, **attrs, "rect": {"x": x, "y": y, "width": w, "height": h},
            "children": [wda_json(k) for k in kids]}


def uiautomator_xml(node, scale):
    kind, attrs, (x, y, w, h), flags, kids = node
    a = {"class": "android.widget." + kind.removeprefix("XCUIElementType"),
         "text": attrs.get("value", ""), "resource-id": attrs.get("rawIdentifier", ""),
         "content-desc": attrs.get("label", ""),
         "bounds": f"[{x * scale},{y * scale}][{(x + w) * scale},{(y + h) * scale}]",
         **{f: "true" for f in flags.split()}}
    attrs_text = " ".join(f'{k}="{v}"' for k, v in a.items())
    return f"<node {attrs_text}>{''.join(uiautomator_xml(k, scale) for k in kids)}</node>"


def test_ios_tree_shape_matches_android(sim, monkeypatch, capsys):
    """The same screen read from WebDriverAgent and from uiautomator prints the same lines: the AI reads one shape."""
    sim.wda.tree = wda_json(SCREEN)
    ios.src_ui()
    got = capsys.readouterr().out
    monkeypatch.setattr(android, "lock", lambda *a: contextlib.nullcontext())
    monkeypatch.setattr(android, "src_lock", lambda: None)
    monkeypatch.setattr(android, "adb", lambda *a, **k: f'<?xml version="1.0"?><hierarchy rotation="0">'
                                                         f'{uiautomator_xml(SCREEN, 3)}</hierarchy>')
    android.src_ui()
    assert got == capsys.readouterr().out
    assert 'Button resource-id="add" content-desc="Add" clickable [30,60][330,192]' == got.splitlines()[2].strip()


@pytest.mark.parametrize("screen, window, bounds", [
    ((1206, 2622), (402, 874), "[31,60][331,192]"),  # @3x: 10.4 points are 31.2 pixels, rounded
    ((750, 1334), (375, 667), "[21,40][221,128]"),  # @2x
    ((2622, 1206), (874, 402), "[31,60][331,192]"),  # both turned sideways
])
def test_ios_tree_bounds_are_screenshot_pixels(sim, capsys, screen, window, bounds):
    sim.screen, sim.wda.window = screen, window
    sim.wda.tree = wda_json(("Button", {"label": "Add"}, (10.4, 20, 100, 44), "", []))
    ios.src_ui()
    assert capsys.readouterr().out.strip() == f'Button content-desc="Add" clickable {bounds}'


def test_ios_tree_bounds_are_clipped_to_the_window(sim, capsys):
    """As uiautomator's: a row scrolled partly under the top starts at 0, so its centre is still on the row."""
    sim.wda.tree = wda_json(("Cell", {"label": "Row"}, (380, -10, 100, 44), "", []))
    ios.src_ui()
    assert capsys.readouterr().out.strip() == 'Cell content-desc="Row" clickable [1140,0][1206,102]'


def test_ios_tree_leaves_out_what_is_off_the_screen(sim, capsys):
    """As uiautomator skips a child not visible to the user: a row below the fold (WDA lists a whole SwiftUI stack)
    isn't printed as a clickable line on the screen's edge; what is on screen inside an empty wrapper still is."""
    sim.wda.tree = wda_json(("ScrollView", {}, (0, 0, 402, 874), "", [
        ("Button", {"label": "On screen"}, (0, 100, 402, 44), "", []),
        ("Button", {"label": "Delete account"}, (0, 1500, 402, 44), "", []),
        ("Other", {}, (0, 0, 0, 0), "", [("Button", {"label": "Inside"}, (0, 200, 402, 44), "", [])])]))
    ios.src_ui()
    assert capsys.readouterr().out.splitlines() == [
        "ScrollView scrollable [0,0][1206,2622]",
        '  Button content-desc="On screen" clickable [0,300][1206,432]',
        '  Button content-desc="Inside" clickable [0,600][1206,732]']



def test_ios_tree_leaves_out_what_wda_calls_hidden(sim, capsys):
    """A hidden control under a shown one (isVisible "0") is no target; a hidden wrapper's shown control still is."""
    sim.wda.tree = wda_json(("ScrollView", {}, (0, 0, 402, 874), "", [
        ("Button", {"label": "Pay", "isVisible": "1"}, (10, 20, 100, 44), "", []),
        ("Button", {"label": "Hidden", "isVisible": "0"}, (10, 20, 100, 44), "", []),
        ("Other", {"isVisible": "0"}, (0, 0, 402, 874), "", [
            ("Button", {"label": "Inside", "isVisible": "1"}, (0, 200, 402, 44), "", [])])]))
    ios.src_ui()
    assert capsys.readouterr().out.splitlines() == [
        "ScrollView scrollable [0,0][1206,2622]",
        '  Button content-desc="Pay" clickable [30,60][330,192]',
        '  Button content-desc="Inside" clickable [0,600][1206,732]']

@pytest.mark.parametrize("command", [["src-ui"], ["src-tap", "300", "600"]])
def test_ios_rotation_disagreement_is_refused(sim, command):
    """A portrait screenshot beside a landscape window (the app turning between the two reads) has no valid scale."""
    sim.wda.window = (874, 402)
    sim.wda.tree = wda_json(("Button", {"label": "Add"}, (10, 20, 100, 44), "", []))
    with pytest.raises(SystemExit, match="the screenshot and the screen tree disagree on rotation"):
        ios.commands(command[1:])[command[0]]()
    assert sim.wda.touches == []


def test_ios_wda_failures_are_clean_refusals(sim):
    """A failed WebDriverAgent call ends the command with one line (logged by main), never a traceback."""
    def broken():
        raise OSError("connection refused")

    sim.wda.window_size = broken
    with pytest.raises(SystemExit, match="WebDriverAgent .*connection refused"):
        ios.src_ui()
    with pytest.raises(SystemExit, match="WebDriverAgent .*connection refused"):
        ios.commands(["1", "2"])["src-tap"]()


def test_ios_needs_the_rounds_wda_port(monkeypatch):
    """The run's own WebDriverAgent only: never a port guessed (the user's Appium may listen on WDA's default)."""
    monkeypatch.setattr(ios, "WDA_PORT", "")
    with pytest.raises(SystemExit, match="WebDriverAgent isn't running"):
        ios._client()
    w = _Wda(dead=0)  # lost from the start: harmonify starts it again
    try:
        monkeypatch.setattr(ios, "WDA_PORT", str(w.port))
        asked = []
        monkeypatch.setattr(ios, "_ask", lambda request: (asked.append(request), w.restart(), (True, "started"))[2])
        assert ios._client()._call("GET", "/status") == {"ready": True} and asked == ["wda-restart"]
    finally:
        w.close()


def test_ios_start_uri_opens_only_the_apps_own_schemes(sim, monkeypatch, capsys):
    """A link opens only the installed original's own schemes, in the original itself, or http(s) in Safari."""
    ios.src_start(["--uri", "weather://city/paris"])
    assert sim.wda.did == [("url", "weather://city/paris", BUNDLE)]
    assert ("get_app_container", UDID, BUNDLE) in sim.calls and not [c for c in sim.calls if c[0] == "openurl"]
    assert not [c for c in sim.calls if c[0] == "launch"]  # whatever is in front then: the original's doing
    assert capsys.readouterr().out == f"opened weather://city/paris in {BUNDLE}\n"
    sim.wda.refuse = "HTTP 500: Cannot open the URL weather://x with the com.example.Weather application"
    with pytest.raises(SystemExit, match="didn't answer: .*Cannot open the URL weather://x"):
        ios.src_start(["--uri", "weather://x"])
    sim.wda.refuse = ""
    del sim.calls[:]
    with pytest.raises(SystemExit, match="refused: .*Safari.*weather://"):
        ios.src_start(["--uri", "https://example.com/city/paris"])
    with pytest.raises(SystemExit, match="refused: maps: .*weather://"):
        ios.src_start(["--uri", "maps://x"])
    with pytest.raises(SystemExit, match="refused: "):  # urlsplit raises on it: a traceback main wouldn't log
        ios.src_start(["--uri", "weather://["])
    assert not [c for c in sim.calls if c[0] == "openurl"]
    with open(sim.app / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": BUNDLE}, f)
    with pytest.raises(SystemExit, match="declares no URL scheme"):
        ios.src_start(["--uri", "weather://x"])
    (sim.app / "Info.plist").write_bytes(b'<?xml version="1.0"?><plist><dict><key>CFBundleURLTypes</key><arr')
    with pytest.raises(SystemExit, match="declares no URL scheme"):  # a torn XML plist: expat's own error
        ios.src_start(["--uri", "weather://x"])
    monkeypatch.setattr(ios, "SOURCE_PACKAGE", "")
    with pytest.raises(SystemExit, match="isn't installed"):
        ios.src_start(["--uri", "weather://x"])


def test_ios_simctl_values_are_its_stdout(sim, capsys):
    """A warning simctl writes to stderr is never read as the app's folder or the appearance."""
    sim.err = b"objc[4242]: Class SimDevice is implemented in both two places\n"
    ios.src_start(["--uri", "weather://city/paris"])
    assert sim.wda.did[-1] == ("url", "weather://city/paris", BUNDLE)
    capsys.readouterr()
    ios.src_setting(["night", "on"])
    assert capsys.readouterr().out == "appearance dark\n"


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired(["xcrun"], 60), OSError("No such file: xcrun")])
def test_ios_simctl_hanging_or_missing_is_a_clean_refusal(sim, monkeypatch, tmp_path, error):
    """simctl not answering in time, or not starting, ends the command with one line (logged by main), and no older
    screenshot stays under the name asked for."""
    def broken(x, *args, timeout=60):
        raise error

    monkeypatch.setattr(simulator, "simctl", broken)
    shot = tmp_path / "screenshots/a.png"
    shot.parent.mkdir()
    shot.write_bytes(png(1, 1))
    with pytest.raises(SystemExit, match="xcrun simctl io "):
        ios.src_screenshot([str(shot)])
    assert not shot.exists()
    with pytest.raises(SystemExit, match="xcrun simctl launch "):
        ios.src_start([])


def test_ios_screenshot_outside_a_round_asks_the_device_and_says_simctls_reason(sim, monkeypatch, tmp_path):
    """Outside a round the device is asked (simulator.shoot: no display named first), and a failed screenshot says
    simctl's own reason, never only "no picture"."""
    ios.commands([str(tmp_path / "screenshots/a.png")])["src-screenshot"]()
    assert sim.calls[-1][:3] == ("io", UDID, "screenshot") and len(sim.calls[-1]) == 4
    simulator._display.clear()

    def refused(x, *args, timeout=60):
        return subprocess.CompletedProcess(args, 22, b"", DUO_SCREENSHOT)

    monkeypatch.setattr(simulator, "simctl", refused)
    for argv in (["src-screenshot", str(tmp_path / "screenshots/b.png")], ["src-ui"]):
        with pytest.raises(SystemExit, match="failed: Cannot choose between 2 displays"):
            ios.commands(argv[1:])[argv[0]]()
    with pytest.raises(SystemExit, match="no screenshots taken; Cannot choose between 2 displays"):
        ios.commands(["--burst", str(ios.OUT / "none"), "launch", BUNDLE])["src-screenshot"]()


def test_ios_screenshot_takes_the_rounds_display_argument(sim, monkeypatch, tmp_path):
    """The round names the Simulator's display argument (asked once per run): the device is never asked again."""
    monkeypatch.setattr(simulator, "shoot", lambda *a: pytest.fail("the device asked in a round"))
    for value, args in (("--display=primary", ("--display=primary",)), ("", ())):
        monkeypatch.setattr(ios, "SIMULATOR_DISPLAY", value)
        ios.commands([str(tmp_path / "screenshots/a.png")])["src-screenshot"]()
        assert sim.calls[-1] == ("io", UDID, "screenshot", *args, sim.calls[-1][-1])


def test_ios_torn_screenshot_is_a_clean_refusal(sim, monkeypatch):
    """A screenshot cut off after the PNG signature has no size to scale by: one line, not struct's traceback."""
    def torn(x, *args, timeout=60):
        Path(args[-1]).write_bytes(png(1, 1)[:18])
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(simulator, "simctl", torn)
    for argv in (["src-ui"], ["src-tap", "300", "600"]):
        with pytest.raises(SystemExit, match="returned no picture"):
            ios.commands(argv[1:])[argv[0]]()
    assert sim.wda.touches == []


def test_ios_tap_divides_by_scale(sim):
    """The AI's pixels (read on src-screenshot) become WebDriverAgent's points."""
    for argv in (["src-tap", "300", "600"], ["src-swipe", "30", "60", "330", "660", "400"], ["src-swipe", "3", "6", "9", "12"],
                 ["src-longtap", "300", "600"], ["src-drag", "30", "60", "330", "660"]):
        ios.commands(argv[1:])[argv[0]]()
    assert sim.wda.touches == [
        [(100, 200, 0)],
        [(10, 20, 0), (110, 220, 400)],
        [(1, 2, 0), (3, 4, ios.SWIPE_MS)],
        [(100, 200, 0), (100, 200, ios.LONG_MS)],
        [(10, 20, 0), (10, 20, ios.LONG_MS), (110, 220, ios.DRAG_MS)],
    ]
    with pytest.raises(SystemExit, match="whole numbers"):
        ios.commands(["3", "x"])["src-tap"]()


def test_ios_typing_and_keys(sim, capsys):
    """src-type into the focused field and src-key's keys through WebDriverAgent; home is WDA's home screen."""
    run = lambda *argv: ios.commands(list(argv[1:]))[argv[0]]()  # noqa: E731
    run("src-type", "Paris", "Île")
    run("src-key", "home", "enter", "backspace")
    assert sim.wda.did == [("keys", "Paris Île"), ("home",), ("keys", "\n"), ("keys", "\b")]
    assert capsys.readouterr().out == "typed 9 characters\n"
    run("src-key")
    assert capsys.readouterr().out.split() == ["home", "enter", "tab", "backspace"]
    with pytest.raises(SystemExit, match="refused: on iOS, src-key takes home, enter, tab and backspace"):
        run("src-key", "volume-up")
    with pytest.raises(SystemExit, match="usage"):
        run("src-type")


def test_ios_gestures_are_one_w3c_sequence(sim):
    """src-gestures' touches and waits go as one finger's W3C actions (a double tap stays one), in points; a key
    step goes between; back, fingers and bursts are refused before anything runs."""
    run = lambda *argv: ios.commands(list(argv[1:]))[argv[0]]()  # noqa: E731
    run("src-gestures", "tap 300 600; wait 120ms; tap 300 600; key home; swipe 30 60 330 660 400")
    down, up = {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}
    at = lambda x, y, ms=0: {"type": "pointerMove", "duration": ms, "x": x, "y": y}  # noqa: E731
    assert sim.wda.did == [
        ("act", [at(100, 200), down, up, {"type": "pause", "duration": 120}, at(100, 200), down, up]),
        ("home",),
        ("act", [at(10, 20), down, at(110, 220, 400), up])]
    del sim.wda.did[:]
    run("src-draghold", "30", "60", "330", "660", "2000")
    hold = {"type": "pause", "duration": ios.LONG_MS}
    assert sim.wda.did == [("act", [at(10, 20), down, hold, at(110, 220, ios.DRAG_MS),
                                    {"type": "pause", "duration": 2000}, up])]
    del sim.wda.did[:]
    run("src-gestures", "fingers 600 1260 600 600 600 1380 600 2040 800; tap 30 60")
    assert sim.wda.did == [  # a pinch: each finger its own pointer, together; the tap after it on its own
        ("fingers", [[at(200, 420), down, at(200, 200, 800), up], [at(200, 460), down, at(200, 680, 800), up]]),
        ("act", [at(10, 20), down, up])]
    del sim.wda.did[:]
    for argv, said in ((["tap 1 2; back"], "iOS has no back key"), (["--burst", "b", "burst; tap 1 2"], "the last step"),
                       (["tap 1 2; burst"], "needs --burst PREFIX")):
        with pytest.raises(SystemExit, match=said):
            run("src-gestures", *argv)
    assert sim.wda.did == []


def test_ios_fresh_installs_the_original_again(sim, tmp_path, monkeypatch, capsys):
    """The run's own Simulator: its copy of the original is always harmonify's, so src-fresh removes it with
    its data, installs the built .app again and starts it."""
    data = tmp_path / "harmonify-data"
    (data / "records/original-app.app").mkdir(parents=True)
    monkeypatch.setattr(ios, "DATA", data)
    ios.commands([])["src-fresh"]()
    assert sim.calls == [("uninstall", UDID, BUNDLE), ("install", UDID, str(data / "records/original-app.app")),
                         ("launch", UDID, BUNDLE)]
    assert "a first start" in capsys.readouterr().out
    ios.commands([])["src-device"]()
    assert capsys.readouterr().out == f"iOS Simulator {UDID}\n"


def test_ios_simctl_commands(sim, tmp_path, monkeypatch, capsys):
    run = lambda *argv: ios.commands(list(argv[1:]))[argv[0]]()  # noqa: E731
    run("src-screenshot", str(tmp_path / "screenshots/a.png"))
    assert (tmp_path / "screenshots/a.png").read_bytes() == png(1206, 2622)
    run("src-launch", BUNDLE)
    run("src-stop-app")
    run("src-start")
    run("src-setting", "night", "on")
    capsys.readouterr()
    run("src-setting", "permission", "photos", "grant")
    run("src-setting", "permission", "photos", "revoke")
    assert capsys.readouterr().out == "photos: granted\nphotos: revoked\n"
    run("src-setting", "locale", "pt-BR")
    assert sim.calls[0][:3] == ("io", UDID, "screenshot")
    assert sim.calls[1:] == [
        ("launch", "--terminate-running-process", UDID, BUNDLE),
        ("terminate", UDID, BUNDLE),
        ("launch", UDID, BUNDLE),
        ("ui", UDID, "appearance", "dark"), ("ui", UDID, "appearance"),
        ("privacy", UDID, "grant", "photos", BUNDLE),
        ("privacy", UDID, "revoke", "photos", BUNDLE),
        ("spawn", UDID, "defaults", "write", "-g", "AppleLanguages", "-array", "pt-BR"),
        ("spawn", UDID, "defaults", "write", "-g", "AppleLocale", "-string", "pt_BR"),
        ("launch", "--terminate-running-process", UDID, BUNDLE),
    ]
    for bad in (["src-launch", "com.x;rm"], ["src-setting", "permission", "camera", "grant"],
                ["src-setting", "locale", "--x"], ["src-setting", "night", "maybe"]):
        with pytest.raises(SystemExit):
            run(*bad)


def test_ios_stop_app_not_running_is_stopped(sim, monkeypatch, capsys):
    """simctl terminate exits 3 when the app isn't running: stopped all the same, as Android's force-stop."""
    def not_running(x, *args, timeout=60):
        return subprocess.CompletedProcess(args, 3, b"", b"An error was encountered processing the command "
                                           b"(domain=NSPOSIXErrorDomain, code=3):\nfound nothing to terminate\n")

    monkeypatch.setattr(simulator, "simctl", not_running)
    ios.src_stop_app()
    assert capsys.readouterr().out == f"stopped {BUNDLE}\n"


REFUSED = {  # word for word
    ("src-back",): "refused: iOS has no back key: tap the app's back button, or swipe right from the screen's left edge"
                   " (hmfy src-swipe 5 1200 600 1200)",
    ("src-setting", "density", "400"): "refused: on iOS, src-setting changes only night, locale, location and app"
                                       " permissions (hmfy src-setting night on|off, src-setting locale <tag>,"
                                       " src-setting location <lat>,<lon> | route <lat>,<lon> <lat>,<lon>... [--speed"
                                       " M] | off, src-setting permission <name> grant|revoke)",  # location
    ("src-start", "--activity", ".Main"): "refused: iOS apps have no activities or intent actions: open a link with"
                                          " src-start --uri <link>",
    ("src-start", "--action", "android.intent.action.VIEW"): "refused: iOS apps have no activities or intent actions:"
                                                             " open a link with src-start --uri <link>",
    ("src-stop",): "refused: harmonify stops and deletes the iOS Simulator when the run ends; nothing else stops it",
    ("src-install", "Weather.app"): "src-install is for setup (scaffold) only",  # harmonify's simctl install itself
}


def _hmfy(data, commands, **env):
    """(what each of `commands` said, the log lines so far) through hmfy's own main in a child process (its import
    narrows the environment), for an iOS run whose harmonify-data folder is `data`."""
    (data / "records").mkdir(parents=True, exist_ok=True)
    (data / "records" / "run.jsonl").write_text(json.dumps({"t": "2026-11-04T10:00:00Z", "type": "run-start"}) + "\n",
                                                encoding="utf-8")
    code = """if True:
        import json, sys
        import harmonify.agent.hmfy.__main__ as m
        from harmonify.agent.hmfy import android
        android.adb = lambda *a, **k: sys.exit("adb reached")
        got = []
        for argv in json.loads(sys.argv[1]):
            try:
                m.main(argv)
                got.append("ran")
            except SystemExit as e:
                got.append(str(e.code))
        print(json.dumps(got))
    """
    r = subprocess.run([sys.executable, "-I", "-c", code, json.dumps(commands)], capture_output=True, text=True,
                       timeout=60, env=os.environ | {"HARMONIFY_APP": str(data / "work" / "migrated"),
                                                     "HARMONIFY_SOURCE_PLATFORM": "ios"} | env)
    assert r.stdout, r.stderr
    log = [json.loads(x) for x in (data / "records" / verdicts.LOG).read_text(encoding="utf-8").splitlines()]
    return json.loads(r.stdout.splitlines()[-1]), log


def test_ios_refusals_are_logged(tmp_path):
    """Each refusal comes from inside hmfy's command table, so the log has it and `blocked: tool: <cmd>` passes;
    none needs the Simulator or reaches adb. Through hmfy's own main in a child process (its import narrows the
    environment)."""
    data = tmp_path / "harmonify-data"
    said, log = _hmfy(data, [list(k) for k in REFUSED])
    assert said == list(REFUSED.values())
    assert [(e["cmd"], e["ok"]) for e in log] == [(k[0], False) for k in REFUSED]
    runs = [json.loads((data / "records" / "run.jsonl").read_text(encoding="utf-8"))]
    assert all(verdicts.tried(k[0], log, runs) for k in REFUSED)


def test_wda_touch_is_one_finger_of_w3c_actions(monkeypatch):
    calls = []

    def call(self, method, path, body=None, timeout=wda.TIMEOUT):
        calls.append((method, path, body))
        return {"sessionId": "S1"} if path == "/session" else None

    monkeypatch.setattr(wda.Client, "_call", call)
    c = wda.Client(8100)
    c.touch([(10, 20, 0), (10, 20, 800), (110.5, 220, 1500)])
    c.touch([(1, 2, 0)])
    assert [p for _, p, _ in calls] == ["/session", "/session/S1/actions", "/session/S1/actions"]
    finger = calls[1][2]["actions"][0]
    assert finger["parameters"] == {"pointerType": "touch"} and finger["actions"] == [
        {"type": "pointerMove", "duration": 0, "x": 10, "y": 20}, {"type": "pointerDown", "button": 0},
        {"type": "pause", "duration": 800}, {"type": "pointerMove", "duration": 1500, "x": 110.5, "y": 220},
        {"type": "pointerUp", "button": 0}]
    assert [a["type"] for a in calls[2][2]["actions"][0]["actions"]] == ["pointerMove", "pointerDown", "pointerUp"]


def test_wda_failures_are_oserrors(monkeypatch):
    """WDA's own error (its value.message), a torn reply and an empty window all come out as OSError."""
    body = json.dumps({"value": {"error": "invalid session id", "message": "Session does not exist"}}).encode()
    c = wda.Client(8100)
    monkeypatch.setattr(wda.Client, "_send", lambda self, *a: (404, "Not Found", body))
    with pytest.raises(OSError, match="Session does not exist"):
        c.source()

    def torn(self, *a):
        raise http.client.IncompleteRead(b"{")
    monkeypatch.setattr(wda.Client, "_send", torn)
    with pytest.raises(OSError):
        c.source()
    monkeypatch.setattr(wda.Client, "_call", lambda self, *a: {"sessionId": "S1", "width": 0, "height": 0})
    with pytest.raises(OSError, match="window size"):
        c.window_size()


def test_wda_typing_home_and_the_app_in_front(monkeypatch):
    """A link opened in the app named: WDA waits for that app to settle, so the call waits as long too."""
    calls = []

    def call(self, method, path, body=None, timeout=wda.TIMEOUT):
        calls.append((method, path, body) + ((timeout,) if timeout != wda.TIMEOUT else ()))
        return {"sessionId": "S1"} if path == "/session" else {"bundleId": BUNDLE} if "activeAppInfo" in path else None

    monkeypatch.setattr(wda.Client, "_call", call)
    c = wda.Client(8100)
    c.keys("pässword")
    c.home()
    assert c.active_bundle() == BUNDLE
    c.open_url("weather://city/paris", BUNDLE)
    assert calls[1:] == [("POST", "/session/S1/wda/keys", {"value": ["pässword"]}, wda.TIMEOUT + 8 / wda.KEYS_PER_SECOND),
                         ("POST", "/wda/homescreen", None),
                         ("GET", "/wda/activeAppInfo", None),
                         ("POST", "/session/S1/url", {"url": "weather://city/paris", "bundleId": BUNDLE,
                                                      "idleTimeoutMs": wda.SETTLE * 1000}, wda.TIMEOUT + wda.SETTLE)]


def test_wda_typing_waits_as_long_as_the_text(monkeypatch):
    """/wda/keys answers once all is typed, so its wait grows with the text.

    A real iOS 26.3 Simulator typed 58-59 keys a second: 6,000 keys take about 103 s."""
    calls = []
    monkeypatch.setattr(wda.Client, "_call", lambda self, method, path, body=None, timeout=wda.TIMEOUT:
                        calls.append((path, timeout)) or {"sessionId": "S1"})
    wda.Client(8100).keys("x" * 6000)
    assert calls[-1][0] == "/session/S1/wda/keys" and calls[-1][1] > 6000 / 58


def test_wda_actions_wait_as_long_as_the_gesture(monkeypatch):
    """A gesture's /actions answers only once it has run: its timeout is its moves and pauses plus the usual one,
    never a flat one a long draghold or a row of waits outlasts."""
    calls = []
    monkeypatch.setattr(wda.Client, "_call", lambda self, method, path, body=None, timeout=wda.TIMEOUT:
                        calls.append((path, timeout)) or {"sessionId": "S1"})
    wda.Client(8100).act([{"type": "pointerMove", "duration": 1500, "x": 1, "y": 2}, {"type": "pause", "duration": 90000},
                          {"type": "pointerDown", "button": 0}])
    assert calls[-1] == ("/session/S1/actions", wda.TIMEOUT + 91.5)



def test_wda_fingers_are_one_touch_pointer_each(monkeypatch):
    """A two- or three-finger gesture is one /actions call with a touch pointer per finger, run together; its
    timeout is the longest finger's time plus the usual one. Checked on an iOS 26.3 Simulator: a pinch zooms Maps."""
    calls = []
    monkeypatch.setattr(wda.Client, "_call", lambda self, method, path, body=None, timeout=wda.TIMEOUT:
                        calls.append((path, body, timeout)) or {"sessionId": "S1"})
    one = [{"type": "pointerMove", "duration": 0, "x": 1, "y": 2}, {"type": "pointerMove", "duration": 800, "x": 1,
                                                                    "y": 9}]
    wda.Client(8100).fingers([one, one[:1]])
    path, body, timeout = calls[-1]
    assert path == "/session/S1/actions" and timeout == wda.TIMEOUT + 0.8
    assert [(p["id"], p["parameters"]["pointerType"], p["actions"]) for p in body["actions"]] == [
        ("finger1", "touch", one), ("finger2", "touch", one[:1])]


@pytest.fixture
def files_sim(sim, monkeypatch, tmp_path):
    """sim, with a migration's work folder and counts, and the Simulator's On My iPhone storage (Files' own)."""
    from harmonify.agent.hmfy import phone_files

    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    (data / "records/run.jsonl").write_text(json.dumps({"t": "1", "type": "run-start"}) + "\n")
    work = data / "work"
    (work / "screenshots").mkdir(parents=True)
    monkeypatch.setattr(phone_files, "WORK", work)
    monkeypatch.setattr(phone_files, "DATA", data)
    monkeypatch.setattr(harmonyos, "WORK", work)
    storage = tmp_path / "local" / ios.STORAGE
    storage.mkdir(parents=True)
    sim.work, sim.storage = work, storage
    return sim


def test_ios_put_file_goes_to_on_my_iphone(files_sim, capsys):
    """src-put-file puts a test file where an iOS app's file picker and the Files app see it (On My iPhone, the
    LocalStorage group's File Provider Storage), in Download or FOLDER, made if missing; never over a file there."""
    (files_sim.work / "screenshots/backup.json").write_text("{}")
    ios.commands([str(files_sim.work / "screenshots/backup.json")])["src-put-file"]()
    assert (files_sim.storage / "Download/backup.json").read_text() == "{}"
    assert capsys.readouterr().out.strip() == "On My iPhone/Download/backup.json"
    ios.commands([str(files_sim.work / "screenshots/backup.json"), "Backups/Old"])["src-put-file"]()
    assert (files_sim.storage / "Backups/Old/backup.json").is_file()
    with pytest.raises(SystemExit, match="already in the iOS Simulator"):
        ios.commands([str(files_sim.work / "screenshots/backup.json")])["src-put-file"]()
    (files_sim.work / "screenshots/backup.json").write_text('{"v": 2}')  # --replace, as the usage says
    ios.commands(["--replace", str(files_sim.work / "screenshots/backup.json")])["src-put-file"]()
    assert (files_sim.storage / "Download/backup.json").read_text() == '{"v": 2}'
    with pytest.raises(SystemExit, match=r"usage: hmfy src-put-file \[--replace\]"):
        ios.commands([str(files_sim.work / "screenshots/backup.json"), "--replace"])["src-put-file"]()
    (files_sim.storage / "Download/dir.json").mkdir()
    (files_sim.work / "screenshots/dir.json").write_text("{}")
    with pytest.raises(SystemExit, match=r"On My iPhone/Download/dir.json can't be replaced"):
        ios.commands(["--replace", str(files_sim.work / "screenshots/dir.json")])["src-put-file"]()
    with pytest.raises(SystemExit, match="not inside the work folder"):
        ios.commands(["/etc/hosts"])["src-put-file"]()
    long = "n" * 205 + ".json"  # FOLDER alone 823 bytes, with the file's name 1,034: over the 1,024 a path may be
    (files_sim.work / "screenshots" / long).write_text("{}")
    with pytest.raises(SystemExit, match="at most 1,024 bytes with the file's name"):
        ios.commands([str(files_sim.work / "screenshots" / long), "/".join(["f" * 205] * 4)])["src-put-file"]()
    assert not list(files_sim.storage.glob("f*"))


def test_ios_get_file_fetches_what_the_app_wrote(files_sim, capsys):
    """src-get-file FOLDER/NAME brings a file the app wrote to On My iPhone into phone-files/ios/; a missing
    file, or a link there, is refused."""
    (files_sim.storage / "Download").mkdir()
    (files_sim.storage / "Download/export.csv").write_text("a,b\n")
    ios.commands(["Download/export.csv"])["src-get-file"]()
    assert capsys.readouterr().out.strip() == str(files_sim.work / "phone-files/ios/export.csv")
    assert (files_sim.work / "phone-files/ios/export.csv").read_text() == "a,b\n"
    with pytest.raises(SystemExit, match="isn't a file in the iOS Simulator"):
        ios.commands(["Download/missing.csv"])["src-get-file"]()
    os.symlink("/etc/hosts", files_sim.storage / "Download/hosts")
    with pytest.raises(SystemExit, match="isn't a file in the iOS Simulator"):
        ios.commands(["Download/hosts"])["src-get-file"]()


def test_ios_rm_folder_usage_says_the_ios_limit(files_sim):
    """iOS deletes folders up to MAX_LEVELS deep (its Simulator is the run's own); Android's "one or two levels"
    is its run-start marker's, so the iOS usage never says it."""
    with pytest.raises(SystemExit, match="up to 64 levels below the iOS Simulator's On My iPhone"):
        ios.commands([])["src-rm-folder"]()


def test_ios_rm_folder_deletes_a_folder_of_this_run(files_sim, capsys):
    """The run's Simulator is new, so every folder in its On My iPhone was made during this run: src-rm-folder
    deletes it; a folder that isn't there is refused."""
    (files_sim.storage / "Download/Backups").mkdir(parents=True)
    (files_sim.storage / "Download/Backups/a.json").write_text("{}")
    ios.commands(["Download/Backups"])["src-rm-folder"]()
    assert not (files_sim.storage / "Download/Backups").exists() and (files_sim.storage / "Download").is_dir()
    assert "deleted: On My iPhone/Download/Backups" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="isn't a folder in the iOS Simulator"):
        ios.commands(["Download/Backups"])["src-rm-folder"]()


def test_ios_settings_and_boot_answer(sim, capsys):
    """src-settings lists what src-setting changes on iOS; src-boot says the Simulator runs."""
    ios.commands([])["src-settings"]()
    out = capsys.readouterr().out
    assert "appearance dark" in out and "locale en-US" in out
    ios.commands([])["src-boot"]()
    assert "iOS Simulator" in capsys.readouterr().out


def test_ios_burst_after_a_gesture(sim, capsys, monkeypatch):
    """src-gestures --burst (or a last burst step) takes 8 Simulator screenshots after the gestures, each
    started BURST_GAP apart and timed from the first step; a tap right before the burst runs beside it: 12."""
    monkeypatch.setattr(ios, "BURST_GAP", 0)
    ios.OUT.mkdir(exist_ok=True)
    run = lambda *argv: ios.commands(list(argv[1:]))[argv[0]]()  # noqa: E731
    run("src-gestures", "--burst", str(ios.OUT / "b"), "swipe 30 60 330 660 400")
    out = capsys.readouterr().out
    assert [c[0] for c in sim.calls].count("io") == 8 + 1 and sim.wda.did[0][0] == "act"  # + the scale's look
    assert all((ios.OUT / f"b-{i}.png").read_bytes().startswith(ios.PNG) for i in range(1, 9))
    assert not (ios.OUT / "b-9.png").exists() and "S1 +0 ms  swipe 30 60 330 660 400" in out
    assert len([line for line in out.splitlines() if line.startswith(str(ios.OUT / "b-")) and " ms" in line]) == 8
    del sim.calls[:]
    run("src-gestures", "--burst", str(ios.OUT / "t"), "tap 30 60; burst")
    assert [c[0] for c in sim.calls].count("io") == 12 + 1 and (ios.OUT / "t-12.png").is_file()
    assert "E1 +" in capsys.readouterr().out  # the tap ran beside the frames: when it returned


def test_ios_burst_frames_follow_a_wait_before_the_tap(sim, capsys, monkeypatch):
    """In "wait 300ms; tap 30 60" only the tap runs beside the frames: the wait is over before the first frame
    (slept here, never a pause-only chain WDA may skip), so the frames show what the tap did; so is a drag before the
    tap (Android's order). The trailing taps stay one chain: a double tap is never two single ones."""
    monkeypatch.setattr(ios, "BURST_GAP", 0)
    ios.OUT.mkdir(exist_ok=True)
    sim.wda.act = lambda steps: sim.calls.append(("act", *[a["type"] for a in steps]))
    ios.commands(["--burst", str(ios.OUT / "w"), "wait 300ms; tap 30 60"])["src-gestures"]()
    out = capsys.readouterr().out
    starts = [int(line.split("+")[1].split()[0]) for line in out.splitlines() if line.startswith(str(ios.OUT / "w-"))]
    assert len(starts) == 12 and min(starts) >= 300 and "E2 +" in out  # the tap, the second step, beside them
    acts = [c for c in sim.calls if c[0] == "act"]
    assert acts == [("act", "pointerMove", "pointerDown", "pointerUp")]  # no pause sent
    assert [c[0] for c in sim.calls].count("io") == 12 + 1  # + the scale's one look
    del sim.calls[:]
    ios.commands(["--burst", str(ios.OUT / "d"), "tap 30 60; tap 30 60"])["src-gestures"]()
    assert [c for c in sim.calls if c[0] == "act"] == [("act", *["pointerMove", "pointerDown", "pointerUp"] * 2)]
    del sim.calls[:]
    ios.commands(["--burst", str(ios.OUT / "g"), "drag 30 60 30 660; tap 30 60"])["src-gestures"]()
    kinds = [c[0] for c in sim.calls]
    acts = [c for c in sim.calls if c[0] == "act"]
    assert len(acts) == 2 and acts[1] == ("act", "pointerMove", "pointerDown", "pointerUp")  # the drag, then the tap
    assert kinds.index("act") < kinds.index("io", kinds.index("io") + 1)  # the drag before the frames (after the scale)
    assert "E2 +" in capsys.readouterr().out  # the tap beside them


def test_ios_burst_after_a_cold_start(sim, capsys, monkeypatch):
    """src-screenshot --burst <prefix> launch <bundle> stops the original and starts it while 12 screenshots
    are taken; only the migration's original app; a burst whose frames all fail says so."""
    monkeypatch.setattr(ios, "BURST_GAP", 0)
    ios.OUT.mkdir(exist_ok=True)
    ios.commands(["--burst", str(ios.OUT / "start"), "launch", BUNDLE])["src-screenshot"]()
    calls = [c[:2] for c in sim.calls]
    assert ("terminate", UDID) in calls and ("launch", UDID) in calls and [c[0] for c in sim.calls].count("io") == 12
    assert (ios.OUT / "start-12.png").is_file()
    with pytest.raises(SystemExit, match="original app"):
        ios.commands(["--burst", str(ios.OUT / "start"), "launch", "com.apple.Maps"])["src-screenshot"]()
    sim.screen = None  # simctl gives no picture
    with pytest.raises(SystemExit, match="no screenshots taken"):
        ios.commands(["--burst", str(ios.OUT / "none"), "launch", BUNDLE])["src-screenshot"]()
    with pytest.raises(SystemExit, match="saved no picture"):  # a tap's scale needs one: said before the frames
        ios.commands(["--burst", str(ios.OUT / "none"), "tap", "30", "60"])["src-screenshot"]()
    assert not (ios.OUT / "none-1.png").exists()


def test_a_burst_whose_gesture_fails_says_so(sim, capsys, monkeypatch):
    """WebDriverAgent's OSError on a tap beside the burst is said with the frames ("failed", never
    "returned"); a gesture before the frames that fails ends the command, never frames as if it ran."""
    monkeypatch.setattr(ios, "BURST_GAP", 0)
    ios.OUT.mkdir(exist_ok=True)

    def refused(steps):
        raise ConnectionRefusedError(61, "Connection refused")

    sim.wda.act = refused
    ios.commands(["--burst", str(ios.OUT / "t"), "tap", "30", "60"])["src-screenshot"]()
    out = capsys.readouterr().out
    assert "tap failed: WebDriverAgent in the iOS Simulator didn't answer" in out and "returned" not in out
    sim.wda.window = (874, 402)  # the screen tree turned: the swipe's scale refuses
    with pytest.raises(SystemExit, match="disagree on rotation"):
        ios.commands(["--burst", str(ios.OUT / "s"), "swipe 30 60 330 660 400"])["src-gestures"]()
    assert "s-1.png" not in capsys.readouterr().out


def test_ios_get_file_takes_back_what_put_file_put(files_sim, capsys):
    """src-get-file reads as deep as src-put-file writes (their FOLDER limit is the same), so a file put
    three folders down, or one the app wrote deeper, comes back."""
    (files_sim.work / "screenshots/x.json").write_text("{}")
    ios.commands([str(files_sim.work / "screenshots/x.json"), "Download/Backups/Today"])["src-put-file"]()
    capsys.readouterr()
    ios.commands(["Download/Backups/Today/x.json"])["src-get-file"]()
    assert capsys.readouterr().out.strip() == str(files_sim.work / "phone-files/ios/x.json")


class _Wda:
    """A stand-in WebDriverAgent on this computer: HTTP/1.1 keep-alive, counting the connections it accepts. After
    `dead` requests it resets every new connection (out of file descriptors) until `restart()`."""

    def __init__(self, dead=None):
        import http.server
        import socketserver
        import threading

        owner, self.connections, self.requests, self.dead, self.sessions = self, 0, [], dead, 0
        self.closing = False  # the next answer's connection is closed after it
        self.error = ""  # WDA's own error answer (HTTP 500 with this message) to every request but a new session

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                owner.connections += 1
                if owner.dead is not None and len(owner.requests) >= owner.dead:
                    self.request.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    self.request.close()  # a reset, as WDA's when it is out of file descriptors
                    raise ConnectionResetError
                super().setup()

            def handle_one(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                owner.requests.append((method, self.path))
                if self.path == "/session":
                    owner.sessions += 1
                    value = {"sessionId": f"S{owner.sessions}"}
                elif owner.error or (self.path.startswith("/session/S")
                                     and not self.path.startswith(f"/session/S{owner.sessions}/")):
                    body = json.dumps({"value": {"error": "x", "message": owner.error or "no such session"}})
                    self.send_response(500 if owner.error else 404)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body.encode())
                    return
                else:
                    value = {"ready": True}
                body = json.dumps({"value": value}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                if owner.closing:  # closed after the answer without saying so, as an idle connection WDA ends
                    owner.closing = False
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

            def log_message(self, *a):
                pass

            def handle_error(self, *a):
                pass

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

            def handle_error(self, *a):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def restart(self):
        self.dead, self.sessions = None, self.sessions + 10  # a new WDA: the old session is gone

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def test_a_wda_client_sends_its_requests_on_one_connection():
    """WDA keeps every connection's file descriptor until it ends, so a command's requests share one
    connection, never one each."""
    w = _Wda()
    try:
        c = wda.Client(w.port)
        assert c.ready() and c.session() == "S1"
        c._call("POST", "/session/S1/actions", {"actions": []})
        assert len(w.requests) == 3 and w.connections == 1
        w.closing = True  # WDA closes it after this answer: the next request opens one, with no recover
        c.ready()
        assert c.ready() and w.connections == 2
        w.closing = True  # a POST on a connection WDA closed is never sent again on its own: it may have been done
        c.ready()
        with pytest.raises(OSError):
            c._call("POST", "/wda/homescreen")
        assert ("POST", "/wda/homescreen") not in w.requests
    finally:
        w.close()


def test_a_lost_wda_is_started_again_once_and_the_request_sent_again_in_a_new_session():
    """A WDA that resets every connection (out of file descriptors) is started again through `recover`, once,
    and the request goes again in a new session; one lost again, or with no recover, is the caller's OSError."""
    w = _Wda()
    try:
        restarts = []
        c = wda.Client(w.port, recover=lambda: (restarts.append(1), w.restart()))
        assert c.session() == "S1"
        w.dead = len(w.requests)
        c._conn.close()  # the next request needs a new connection, which WDA resets
        c._conn = None
        c._call("GET", "/session/S1/window/size")  # a GET: sent again, in the new WDA's session
        assert restarts == [1] and w.requests[-2:] == [("POST", "/session"), ("GET", "/session/S12/window/size")]
        w.dead = len(w.requests)
        c._conn.close()
        c._conn = None
        with pytest.raises(OSError):  # lost again: recover is used once per client (once per command)
            c._call("GET", "/status")
        assert restarts == [1]
        w.restart()
        tap = wda.Client(w.port, recover=lambda: (restarts.append(2), w.restart()))
        tap.ready()
        w.dead = len(w.requests)
        tap._conn.close()
        tap._conn = None
        with pytest.raises(OSError, match="may or may not have been done: look at the screen") as undone:
            tap._call("POST", "/wda/homescreen")  # a POST: never twice
        assert restarts == [1, 2] and ("POST", "/wda/homescreen") not in w.requests
        assert wda.lost(undone.value)  # the command failed on a lost WDA, though one is running again
        with pytest.raises(OSError, match="HTTP 404") as answered:
            tap._call("GET", "/session/S0/window/size")
        assert not wda.lost(answered.value)  # WDA's own error answer: it is there
        w.dead = len(w.requests)  # lost while making its session (src-ui's first request): made in the new WDA
        fresh = wda.Client(w.port, recover=w.restart)
        assert fresh.session().startswith("S") and w.requests[-1] == ("POST", "/session")
        sessions = len([r for r in w.requests if r[1] == "/session"])
        w.dead = len(w.requests)
        free = wda.Client(w.port, recover=w.restart)
        free._session = "S99"  # a session made before: a path without it needs no new one
        free._call("GET", "/status")
        assert len([r for r in w.requests if r[1] == "/session"]) == sessions
        w.dead = len(w.requests)
        with pytest.raises(OSError):
            wda.Client(w.port)._call("GET", "/status")  # no recover: the reset itself

        def broken():
            raise OSError("harmonify couldn't start it again: no Simulator")
        w.dead = len(w.requests)
        with pytest.raises(OSError) as lost:  # recover failing: the loss and harmonify's reason, both
            wda.Client(w.port, recover=broken)._call("GET", "/status")
        loss, sep, _ = str(lost.value).partition("; harmonify couldn't start it again")
        assert loss and sep  # the loss first (the system's own words), then harmonify's reason
        assert wda.lost(lost.value)
    finally:
        w.close()


def test_only_a_lost_wda_is_said_in_the_commands_log_line(tmp_path):
    """A command that failed because WebDriverAgent was lost (it resets every connection, and no harmonify run
    is there to start it again) says `lost` in its log line, so a row it blocks waits for a later round. WebDriverAgent's
    own error answer is no lost tool: the command can't do it, and a row it blocks closes at once."""
    data, w = tmp_path / "harmonify-data", _Wda(dead=0)
    try:
        reset, _ = _hmfy(data, [["src-key", "home"]], HARMONIFY_WDA_PORT=str(w.port))
        w.dead, w.error = None, "no keyboard is shown"
        answered, log = _hmfy(data, [["src-key", "home"]], HARMONIFY_WDA_PORT=str(w.port))
    finally:
        w.close()
    assert "couldn't start it again" in reset[0] and "no keyboard is shown" in answered[0]
    assert [(e["cmd"], e["ok"], e.get("lost")) for e in log] == [("src-key", False, "WebDriverAgent"),
                                                                  ("src-key", False, None)]


def test_a_wda_with_no_answer_in_time_is_a_lost_tool_too(sim, monkeypatch, tmp_path):
    """No answer in time is no answer either (harmonify starts WebDriverAgent again before the next round): the
    command's log line says `lost`. The client's wait is 60 s, so the timeout is the stand-in's."""
    def late():
        raise TimeoutError("timed out")

    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    monkeypatch.setattr(verdicts, "DATA", data)
    lost: list[str] = []  # this test's own: hmfy is one process per command, and an earlier test's mark stays
    monkeypatch.setattr(ios, "LOST", lost)
    monkeypatch.setattr(verdicts, "LOST", lost)
    sim.wda.home = late
    with pytest.raises(SystemExit, match="timed out"):
        ios.src_key(["home"])
    verdicts.log_command("src-key", ["home"], [], False)  # as hmfy's main does for a failed command
    assert json.loads((data / "records" / verdicts.LOG).read_text(encoding="utf-8"))["lost"] == "WebDriverAgent"


def test_hmfy_asks_harmonify_to_start_wda_again(monkeypatch, capsys):
    """hmfy's recover asks harmonify (the wda-restart request) and says what harmonify did; a refusal is an
    OSError with harmonify's words."""
    asked = []
    monkeypatch.setattr(ios, "_ask", lambda request: (asked.append(request), (True, "started it again"))[1])
    ios._restart()
    assert asked == ["wda-restart"] and "started it again" in capsys.readouterr().err
    monkeypatch.setattr(ios, "_ask", lambda request: (False, "this run has no WebDriverAgent to start again"))
    with pytest.raises(OSError, match="no WebDriverAgent"):
        ios._restart()


def test_einval_on_a_send_is_wda_lost(monkeypatch):
    """macOS says EINVAL for a send on a connection WDA reset (seen with the stand-in): recovered like a reset;
    a timeout or another error is not WDA lost."""
    import errno

    sent, restarts = [], []

    def send(method, path, data, timeout):
        sent.append(path)
        if len(sent) == 1:
            raise OSError(errno.EINVAL, "Invalid argument")
        return 200, "OK", b'{"value": {"ready": true}}'
    c = wda.Client(1, recover=lambda: restarts.append(1))
    monkeypatch.setattr(c, "_send", send)
    assert c._call("GET", "/status") == {"ready": True} and restarts == [1]
    for e in (TimeoutError("timed out"), OSError(errno.ENOENT, "No such file")):
        def fails(method, path, data, timeout, e=e):
            raise e
        c = wda.Client(1, recover=lambda: restarts.append(2))
        monkeypatch.setattr(c, "_send", fails)
        with pytest.raises(OSError):
            c._call("GET", "/status")
    assert restarts == [1]


PHONE = "00000000-0000000000000001"  # an iPhone's UDID: 8 and 16 hex digits, not a Simulator's


@pytest.fixture
def iphone(sim, monkeypatch, tmp_path):
    """The original on the customer's iPhone: apps through devicectl, the screen through WebDriverAgent; simctl
    must never be asked (it doesn't know the phone)."""
    from harmonify.android.build import ORIGINAL_APP
    from harmonify.devices import iphone as phone

    calls = []
    phone_state = {"appearance": "light", "files": {}}  # the app's own folder on the phone: path -> bytes

    def devicectl(udid, *args, timeout=120):
        assert udid == PHONE
        calls.append(args)
        if args[:2] == ("info", "appearance"):
            Path(args[args.index("-j") + 1]).write_text(json.dumps({"result": {
                "userInterfaceStyle": phone_state["appearance"]}}))
        if args[:2] == ("settings", "appearance"):
            phone_state["appearance"] = args[args.index("--mode") + 1]
        if args[:2] == ("copy", "from"):
            if (data := phone_state["files"].get(args[args.index("--source") + 1])) is None:
                return 1, ("ERROR: Failed to retrieve the file node for Library/Preferences/x.plist "
                           "(com.apple.dt.CoreDeviceError error 7000 (0x1B58))")  # devicectl's, iOS 18.7
            Path(args[args.index("--destination") + 1]).write_bytes(data)
        if args[:2] == ("copy", "to"):
            target = args[args.index("--destination") + 1]
            if target not in phone_state["files"]:  # devicectl skips a copy over a file of the same size and time
                phone_state["files"][target] = Path(args[args.index("--source") + 1]).read_bytes()
        return 0, ""

    class FakeAfc:
        def kind(self, path):
            files = phone_state["files"]
            return "file" if path in files else "folder" if any(f.startswith(path + "/") for f in files) else ""

        def remove(self, path):
            calls.append(("afc remove", path))
            del phone_state["files"][path]

        def remove_all(self, path):
            calls.append(("afc remove_all", path))
            for f in [f for f in phone_state["files"] if f.startswith(path + "/")]:
                del phone_state["files"][f]

    from harmonify.devices import afc

    monkeypatch.setattr(afc, "container", lambda udid, bundle: contextlib.nullcontext(FakeAfc()))

    monkeypatch.setattr(ios, "IPHONE", True)
    monkeypatch.setattr(ios, "SRC_DEVICE", PHONE)
    monkeypatch.setattr(ios, "DATA", tmp_path / "data")
    monkeypatch.setattr(phone, "devicectl", devicectl)
    app = tmp_path / "data" / "records" / ORIGINAL_APP  # the run's build, its URL schemes as the phone's copy's
    app.mkdir(parents=True)
    with open(app / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": "com.example.Weather", "CFBundleName": "Weather", "CFBundleURLTypes": [
            {"CFBundleURLSchemes": ["Weather"]}]}, f, fmt=plistlib.FMT_BINARY)
    sim.wda.picture = png(1170, 2532)
    sim.wda.screenshot = lambda: sim.wda.picture
    sim.wda.terminate = lambda bundle: sim.wda.did.append(("terminate", bundle))
    sim.wda.reset_auth = lambda resource: sim.wda.did.append(("reset", resource))
    sim.devicectl, sim.phone = calls, phone_state
    phone.save({"udid": PHONE, "name": "iPhone", "team": "TEAM000001", "free": True})
    return sim


def test_iphone_app_control_goes_through_devicectl_and_wda(iphone, capsys, tmp_path, monkeypatch):
    ios.src_launch([BUNDLE])
    with pytest.raises(SystemExit, match="refused: .*customer's own"):
        ios.src_launch(["com.apple.Preferences"])  # the customer's own phone: Settings and their apps stay theirs
    ios.src_start([])
    ios.src_stop_app()
    ios.src_start(["--uri", "weather://city/paris"])
    ios.src_screenshot(["screenshots/shot.png"])
    assert iphone.devicectl == [("process", "launch", "--terminate-existing", BUNDLE),
                                ("process", "launch", BUNDLE)]
    assert iphone.wda.did == [("terminate", BUNDLE), ("url", "weather://city/paris", BUNDLE)]
    assert (tmp_path / "screenshots" / "shot.png").read_bytes() == iphone.wda.picture
    for argv in (["src-setting", "location", "41.0,28.9"], ["src-push", "screenshots/push.json"], ["src-log"]):
        with pytest.raises(SystemExit, match="refused: on the iPhone"):  # the Simulator's only: simctl has no iPhone
            ios.commands(argv[1:])[argv[0]]()
    assert iphone.calls == []  # simctl never asked
    asked = []
    monkeypatch.setattr(ios, "_ask", lambda name: asked.append(name) or (True, "harmonify cleared it and started it"))
    ios.commands([])["src-fresh"]()  # harmonify does it (it signs), never hmfy
    assert asked == ["src-fresh"] and capsys.readouterr().out.endswith("harmonify cleared it and started it\n")


def test_iphone_night_keeps_the_first_appearance_and_the_end_sets_it_back(iphone, capsys):
    """The phone is the customer's: its appearance before harmonify's first change is kept (in the settings folder:
    a killed run's is set back at the next start), never a later one, and set back once."""
    from harmonify.devices import iphone as phone

    ios.src_setting(["night", "on"])
    ios.src_setting(["night", "off"])
    ios.src_setting(["night", "on"])
    assert iphone.phone["appearance"] == "dark" and phone.saved()["appearance"] == "light"
    assert capsys.readouterr().out.splitlines()[-1] == "appearance dark"
    phone.set_back_appearance(PHONE)
    assert iphone.phone["appearance"] == "light" and "appearance" not in phone.saved()
    del iphone.devicectl[:]
    phone.set_back_appearance(PHONE)  # nothing kept: nothing changed
    assert iphone.devicectl == []


def test_iphone_locale_is_written_into_the_apps_own_preferences_while_it_is_stopped(iphone, capsys):
    """The phone's language stays; the app's preference file gets the language, its own keys kept, written only
    while the app is stopped (a running app would write its own copy over it), then the app started."""
    prefs = f"Library/Preferences/{BUNDLE}.plist"
    iphone.phone["files"][prefs] = plistlib.dumps({"lastCity": "Paris"}, fmt=plistlib.FMT_BINARY)
    ios.src_setting(["locale", "de-DE"])
    assert plistlib.loads(iphone.phone["files"][prefs]) == {"lastCity": "Paris", "AppleLanguages": ["de-DE"],
                                                     "AppleLocale": "de_DE"}
    assert iphone.wda.did == [("terminate", BUNDLE)]
    assert iphone.devicectl[-1] == ("process", "launch", BUNDLE)
    ios.src_settings([])
    assert capsys.readouterr().out.splitlines()[-2:] == ["appearance light", "locale de-DE"]
    del iphone.phone["files"][prefs]  # the app never saved a preference: a new file
    ios.src_setting(["locale", "tr"])
    assert plistlib.loads(iphone.phone["files"][prefs]) == {"AppleLanguages": ["tr"], "AppleLocale": "tr"}


def test_iphone_permission_is_reset_and_ios_asks_again(iphone, capsys):
    """An iPhone has no grant or revoke from outside: the app's answer is reset (WDA, XCUIProtectedResource) with the
    app in front, and iOS asks again when the app next needs it; the output says to answer it."""
    ios.src_setting(["permission", "camera", "grant"])
    assert iphone.wda.did == [("reset", 6)]
    assert ("process", "launch", "--terminate-existing", BUNDLE) in iphone.devicectl
    assert "Allow" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="usage"):
        ios.src_setting(["permission", "motion", "grant"])  # nothing to reset it with


def test_iphone_files_go_in_the_apps_documents(iphone, capsys, tmp_path, monkeypatch):
    """On an iPhone the test files go in the app's own Documents folder (On My iPhone > the app, in Files and the
    app's picker: harmonify signs it so), --replace as in the Simulator; a folder goes in one request."""
    from harmonify.agent.hmfy import phone_files

    monkeypatch.setattr(phone_files, "WORK", tmp_path)
    monkeypatch.setattr(phone_files, "_count", lambda *a: None)
    (tmp_path / "backup.json").write_text("{}")
    ios.src_put_file(["backup.json", "Backups/2026"])
    assert iphone.phone["files"] == {"Documents/Backups/2026/backup.json": b"{}"}
    assert capsys.readouterr().out == "On My iPhone/Weather/Backups/2026/backup.json\n"
    with pytest.raises(SystemExit, match="already"):
        ios.src_put_file(["backup.json", "Backups/2026"])
    (tmp_path / "backup.json").write_text("[]")  # the same size: devicectl alone would skip it
    ios.src_put_file(["--replace", "backup.json", "Backups/2026"])
    assert iphone.phone["files"]["Documents/Backups/2026/backup.json"] == b"[]"
    with pytest.raises(SystemExit, match="usage"):
        ios.src_put_file(["backup.json", "../Library"])  # never outside Documents
    ios.src_get_file(["Backups/2026/backup.json"])
    assert Path(capsys.readouterr().out.strip().splitlines()[-1]).read_bytes() == b"[]"
    ios.src_rm_folder(["Backups"])
    assert iphone.phone["files"] == {} and ("afc remove_all", "Documents/Backups") in iphone.devicectl
    with pytest.raises(SystemExit, match="isn't a folder"):
        ios.src_rm_folder(["Backups"])


def test_burst_iphone_takes_wdas_pictures_and_leaves_out_the_missed_ones(iphone, capsys, tmp_path):
    """A burst on the iPhone: the frames are WebDriverAgent's screenshots (simctl doesn't know the phone); a frame it
    didn't give is left out, never an older picture under its name."""
    pictures = iter([iphone.wda.picture, OSError("reset"), *[iphone.wda.picture] * 20])

    def shot():
        if isinstance(p := next(pictures), OSError):
            raise p
        return p

    iphone.wda.screenshot = shot
    (tmp_path / "screenshots").mkdir(exist_ok=True)
    (tmp_path / "screenshots" / "b-2.png").write_bytes(b"old")
    ios.src_screenshot(["--burst", "screenshots/b"])
    out = capsys.readouterr().out
    assert "b-1.png" in out and "b-2.png" not in out and "b-3.png" in out
    assert not (tmp_path / "screenshots" / "b-2.png").exists() and iphone.calls == []


def test_ios_location_and_push_go_to_the_runs_simulator(sim, tmp_path, capsys):
    """A place, a route at walking speed unless told, and a push for the original, so features that need them
    can be compared in the Simulator; what simctl can't take is refused before it runs."""
    run = lambda *argv: ios.commands(list(argv[1:]))[argv[0]]()  # noqa: E731
    run("src-setting", "location", "41.0082,28.9784")
    run("src-setting", "location", "route", "41.0,28.97", "41.01,28.98", "41.02,28.99")
    run("src-setting", "location", "route", "41.0,28.97", "41.01,28.98", "--speed", "8")
    run("src-setting", "location", "off")
    (tmp_path / "screenshots").mkdir()
    push = '{"aps": {"alert": {"title": "Rain", "body": "at 5"}}}'
    (tmp_path / "screenshots/push.json").write_text(push)
    run("src-push", str(tmp_path / "screenshots/push.json"))
    assert sim.pushed == [push.encode()]
    assert sim.calls == [
        ("location", UDID, "set", "41.0082,28.9784"),
        ("location", UDID, "start", "--speed=1.4", "41.0,28.97", "41.01,28.98", "41.02,28.99"),
        ("location", UDID, "start", "--speed=8", "41.0,28.97", "41.01,28.98"),
        ("location", UDID, "clear"),
        sim.calls[-1],
    ]
    assert sim.calls[-1][:3] == ("push", UDID, BUNDLE)
    assert config.config_dir() in Path(sim.calls[-1][3]).parents  # no round can write there (the temp folder: both)
    (tmp_path / "screenshots/bad.json").write_text('{"alert": "no aps"}')
    (tmp_path / "out.json").write_text('{"aps": {}}')
    secret = tmp_path.parent / f"{tmp_path.name}-hidden.json"  # a file the sandbox hides, linked in by the agent
    secret.write_text(push)
    (tmp_path / "screenshots/link.json").symlink_to(secret)
    os.link(secret, tmp_path / "screenshots/hard.json")  # a second name for it, inside screenshots/
    for bad in (["src-setting", "location", "91,0"], ["src-setting", "location", "route", "41.0,28.97"],
                ["src-setting", "location", "route", "41,28", "42,29", "--speed", "0"], ["src-push"],
                ["src-push", str(tmp_path / "screenshots/bad.json")], ["src-push", str(tmp_path / "out.json")],
                ["src-push", str(tmp_path / "screenshots/link.json")], ["src-push", str(tmp_path / "screenshots/hard.json")]):
        with pytest.raises(SystemExit):
            run(*bad)
    assert len(sim.calls) == 5


def _ips(folder, name, bundle, udid, when, frames, exception="EXC_BREAKPOINT", asi=None):
    """A crash report as macOS writes one for a Simulator app (its first line, then the report), cut to what is read."""
    app = f"/Users/USER/Library/Developer/CoreSimulator/Devices/{udid}/data/Containers/Bundle/Application/X/Weather.app"
    body = {"procName": "Weather", "procPath": f"{app}/Weather", "captureTime": when,
            "exception": {"type": exception, "signal": "SIGTRAP"}, "termination": {"indicator": "Trace/BPT trap: 5"},
            "usedImages": [{"name": "Weather", "path": f"{app}/Weather"}, {"name": "SwiftUICore", "path": "/System/"
                           "Library/Frameworks/SwiftUICore.framework/SwiftUICore"},
                           {"name": "Weather.debug.dylib", "path": f"{app}/Weather.debug.dylib"},
                           {"name": "WeatherKit", "path": f"{app}/Frameworks/WeatherKit.framework/WeatherKit"}],
            "threads": [{"frames": [{"imageIndex": 1, "symbol": "idle"}]},
                        {"triggered": True, "frames": [{"imageIndex": i, **f} for i, f in frames]}],
            **({"asi": asi} if asi else {})}
    (folder / name).write_text(json.dumps({"bundleID": bundle, "app_name": "Weather"}) + "\n" + json.dumps(body))


def test_ios_src_log_shows_the_originals_crash_in_this_simulator(sim, tmp_path, monkeypatch, capsys):
    """The reason the original went back to the home screen, with its own code's frames and their file and
    line, from macOS's crash reports: only this run's Simulator and this app, newest first."""
    reports = tmp_path / "DiagnosticReports"
    reports.mkdir()
    monkeypatch.setattr(ios, "REPORTS", reports)
    run = lambda: ios.commands([])["src-log"]()  # noqa: E731
    run()
    assert "no crash of " + BUNDLE in capsys.readouterr().out
    pet = [(0, {"symbol": "PetHealthView.body.getter", "sourceFile": "PetHealthView.swift", "sourceLine": 48}),
           (1, {"symbol": "ViewGraph.update"}), (0, {"symbol": "closure #1", "sourceFile": "/<compiler-generated>"}),
           (2, {"symbol": "SettingsView.savePressed()"}),  # Xcode's Debug build puts the app's code in a .debug.dylib
           (3, {"symbol": "Forecast.decode()"})]  # a framework the app embeds
    _ips(reports, "Weather-2026-11-23-100000.ips", BUNDLE, UDID, "2026-11-23 10:00:00.1 +0300", pet,
         asi={"libswiftCore.dylib": ["Fatal error: Index out of range"]})
    _ips(reports, "Weather-2026-11-23-110000.ips", BUNDLE, "BBBBBBBB-0000-0000-0000-000000000002",
         "2026-11-23 11:00:00.1 +0300", [(0, {"symbol": "OtherRun"})])  # another run's Simulator
    _ips(reports, "Other-2026-11-23-120000.ips", "com.example.other", UDID, "2026-11-23 12:00:00.1 +0300",
         [(0, {"symbol": "OtherApp"})])
    (reports / "Weather-broken.ips").write_text("{not json")
    run()
    out = capsys.readouterr().out
    assert "EXC_BREAKPOINT" in out and "Fatal error: Index out of range" in out
    assert "PetHealthView.body.getter (PetHealthView.swift:48)" in out and "closure #1" in out
    assert "SettingsView.savePressed()" in out and "Forecast.decode()" in out
    assert "ViewGraph" not in out and "compiler-generated" not in out  # iOS's frames and no-place places stay out
    assert "OtherRun" not in out and "OtherApp" not in out
