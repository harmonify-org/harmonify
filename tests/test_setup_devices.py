import sys

import pytest

from harmonify import setup, terminal
from harmonify.messages import t
from test_terminal import fake_keys


@pytest.mark.parametrize("kind", ["harmonyos", "android"])
def test_driver_hint_only_on_a_real_sign(monkeypatch, kind):
    """Driver hints show only once Windows reports a driver problem of that kind; before that, the neutral checklist."""
    from harmonify.setup import devices
    from harmonify.system import usb

    page = "https://developer.samsung.com/android-usb-driver"
    sign = [None]
    asked = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(devices, "_harmony_poll", lambda: None)
    monkeypatch.setattr(devices, "_android_phones", lambda: [])
    monkeypatch.setattr(usb, "harmony_driver_problem", lambda: asked.append(1) or bool(sign[0]))
    monkeypatch.setattr(usb, "android_driver_problem", lambda: asked.append(1) or sign[0])
    monkeypatch.setattr(terminal, "open_link", lambda target: pytest.fail("opened without O"))
    w = devices.PhoneWait(kind)
    for _ in range(devices.PNP_EVERY * 3):
        w.poll()
    assert len(asked) == 3  # Windows was really asked, every PNP_EVERY polls
    assert w.hints(10) == ([], "")
    lines, link = w.hints(31)
    assert lines == [t("setup.phone.checklist")] and link == "" and "driver" not in " ".join(lines).lower()
    sign[0] = page
    for _ in range(devices.PNP_EVERY):
        w.poll()
    lines, link = w.hints(5)
    if kind == "harmonyos":
        assert t("setup.harmony.winusb") in lines and link.endswith("devmgmt.msc")
    else:  # the page is the link, not repeated in the sentence
        assert link == page and page not in " ".join(lines) and "driver" in " ".join(lines).lower()


@pytest.mark.parametrize("kind", ["harmonyos", "android"])
def test_phone_wait_esc_goes_on_and_says_when_it_is_checked(monkeypatch, capsys, kind):
    from harmonify.setup import devices

    waits = []
    monkeypatch.setattr(devices.usb, "rule_installed", lambda: True)
    monkeypatch.setattr(devices, "_parts", lambda kind: None)
    monkeypatch.setattr(devices, "_android_phones", lambda: [])
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: 0)  # step 9: the real phone
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: waits.append(k))  # None: Esc
    step = devices.harmony if kind == "harmonyos" else devices.android
    assert step(setup.Ctx(again=False, from_command=None)) == "done"
    assert waits[0]["esc"] == t("setup.esc.go_on") and t("setup.phone.later") in capsys.readouterr().out


def test_admin_command_to_run_by_hand_survives_the_screen(monkeypatch):
    """The framed question clears the screen: the command must be drawn on it, not printed before it."""
    from harmonify.system import admin

    frames = fake_keys(monkeypatch, ["enter"])
    with terminal.framed("H", "Esc: stop setup (continue later)"):
        admin._manual("sudo cp rule /etc/udev/rules.d/", "harmonify needs a USB rule")
    shown = "\n".join(frames[0])
    assert "sudo cp rule /etc/udev/rules.d/" in shown and "harmonify needs a USB rule" in shown


def test_admin_command_is_drawn_unbroken_so_it_copies_as_one_command(monkeypatch):
    """The udev command is drawn one row per line at 80 columns, never broken at a space, so it pastes as one command."""
    from harmonify.system import admin, usb

    command = admin.shown(usb.rule_argv())
    frames = fake_keys(monkeypatch, ["enter"], width=80)
    with terminal.framed("H", "Esc: stop setup (continue later)"):
        admin._manual(command, t("setup.usb.ask"))
    rows = frames[0]
    for line in ("  " + command).split("\n"):
        assert line in rows


def test_short_licence_shows_the_same_licence_behind_question_mark(monkeypatch):
    from harmonify.cli import migrate as migrate_cli
    from harmonify.toolchain import android_sdk

    seen = {}
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: seen.update(k) or 0)
    assert migrate_cli._licence_question(android_sdk.Licence("android-sdk-license", "TERMS LINE"), short=True)
    assert seen["default"] is None and "TERMS LINE" in seen["more"] and seen["why"] == [t("android.licence.short")]


TEAM, UDID = "TEAM000001", "00000000-0000000000000001"  # made up


def _iphone(monkeypatch, tmp_path, launches):
    """A plugged-in iPhone with Developer Mode on, one Apple team in Xcode, the anchor signed; devicectl recorded,
    its launches answered from `launches` in order."""
    from harmonify import config
    from harmonify.devices import iphone
    from harmonify.ios import signing

    from harmonify.system import macrun

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(macrun, "ports_dir", lambda: tmp_path)  # the phone lock per test, not the account's temp
    monkeypatch.setitem(config.SETTINGS, "ios_device", config.IOS_DEVICE_SETTING)  # a Mac's
    monkeypatch.setattr(iphone, "phones", lambda developer="": [iphone.Phone(UDID, "Test iPhone", "18.0", True)])
    monkeypatch.setattr(signing, "teams", lambda: [(TEAM, "Example (Personal Team)", True)])
    monkeypatch.setattr(signing, "anchor", lambda team, udid: tmp_path / "Stub.app")
    calls = []

    def devicectl(udid, *args):
        calls.append(args)
        return launches.pop(0) if args[:2] == ("process", "launch") else (0, "")

    monkeypatch.setattr(iphone, "devicectl", devicectl)
    return calls


@pytest.mark.skipif(sys.platform == "win32", reason="the iPhone's lock is POSIX's: iOS apps run on a Mac")
def test_ios_step_back_to_simulator_removes_anchor(monkeypatch, tmp_path):
    """harmonify's own app stays on the iPhone while iOS apps run there, and goes when the Simulator is picked."""
    from harmonify import config
    from harmonify.ios import signing
    from harmonify.setup import devices

    calls = _iphone(monkeypatch, tmp_path, [(0, "")])
    picks = [1, 0, 0, 1, 1]  # iPhone and on after its limits, back to the Simulator, iPhone but not after its limits
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: picks.pop(0))
    assert devices.ios() == "done" and config.value("ios_device") == "iphone"
    assert devices.ios() == "done" and config.value("ios_device") == "simulator"
    removed = [c for c in calls if c[:2] == ("uninstall", "app")]
    assert removed == [("uninstall", "app", signing.bundle_id(TEAM, "anchor"))]
    installed = len(calls)
    assert devices.ios() == "done" and config.value("ios_device") == "simulator"
    assert len(calls) == installed  # the limits come before anything goes on the phone


@pytest.mark.skipif(sys.platform == "win32", reason="the iPhone's lock is POSIX's: iOS apps run on a Mac")
def test_ios_step_untrusted_waits_for_enter_not_retries(monkeypatch, tmp_path):
    """With a team the iPhone doesn't trust yet, harmonify shows the steps and waits for Enter instead of reopening."""
    from harmonify.setup import devices

    calls = _iphone(monkeypatch, tmp_path, [(1, "The application could not be launched because its developer has "
                                                "not been explicitly trusted by the user."), (0, "")])
    launched_at_question = []

    def menu(title, options, **k):
        if title == t("setup.ios.ask"):
            return 0 if k.get("why") == [t("setup.iphone.limits.macos")] else 1
        launched_at_question.append(sum(c[:2] == ("process", "launch") for c in calls))
        return 0  # Enter

    monkeypatch.setattr(terminal, "menu", menu)
    assert devices.ios() == "done"
    assert launched_at_question == [1]
    assert sum(c[:2] == ("process", "launch") for c in calls) == 2


def test_no_to_windows_hypervisor_platform_says_why_the_menu_is_back(monkeypatch):
    """No to Windows Hypervisor Platform brings the device menu back saying why, and turns on or records nothing."""
    from harmonify import config
    from harmonify.devices import emulator
    from harmonify.setup import devices

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(emulator, "accel", lambda: (None, "feature"))
    monkeypatch.setattr(devices.admin, "run_admin", lambda *a, **k: pytest.fail("asked for admin rights after No"))
    monkeypatch.setattr(config, "record_change", lambda *a, **k: pytest.fail("recorded a change after No"))
    config.set_value("android_device", "phone")
    frames = fake_keys(monkeypatch, ["down", "enter", "down", "enter", "esc"])  # the emulator, No, Esc
    with terminal.framed("harmonify setup", "Esc: stop setup (continue later)"):
        assert devices.android(setup.Ctx(again=False, from_command=None)) == "stop"
    asked = [i for i, f in enumerate(frames) if any(t("setup.whpx.ask") in row for row in f)]
    menus = [i for i, f in enumerate(frames) if any(t("setup.android.ask") in row for row in f)]
    assert asked == list(range(asked[0], asked[-1] + 1))  # asked once (each key draws the question again)
    assert menus[0] < asked[0] and menus[-1] == len(frames) - 1 > asked[-1]  # then the menu again, Esc there
    back = " ".join(" ".join(row.split()) for row in frames[-1])
    assert " ".join(t("setup.whpx.no").split()) in back
