import functools
import json
import os
import subprocess
import sys
from pathlib import Path

from harmonify import config
from harmonify.devices import phone_state
from harmonify.devices.matching import Device

FIX = Path(__file__).parent / "fixtures/phone_state"
HM, AN = Device("harmonyos", "ABC123", "Connected"), Device("android", "XYZ1", "device")
# written from Android's own refusal text: no phone with a maker switch was at hand
BLOCKED = ("java.lang.SecurityException: Injecting to another application requires INJECT_EVENTS permission\n"
           "\tat android.os.Parcel.createException(Parcel.java:2071)\n")


def fixture(name):
    return (FIX / f"{name}.txt").read_text(encoding="utf-8")


class Phone:
    """A phone's shell: each look gives the next screen of `screens` (the last repeats); other commands are recorded
    and answered from `answers` (a command's start -> text)."""

    def __init__(self, screens, **answers):
        self.screens, self.answers, self.calls = list(screens), answers, []

    def __call__(self, device, command):
        self.calls.append(command)
        if command in (phone_state.HM_LOOK, phone_state.AN_LOOK):
            return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return next((v for k, v in self.answers.items() if command.startswith(k)), "")


def cut_pin(dump):
    """A dump that doesn't say whether a PIN is set (a version without the line)."""
    return "\n".join(line for line in dump.splitlines() if "deviceLocked" not in line and "secure=" not in line)


def test_parsers_and_what_check_does(tmp_path, monkeypatch):
    """A wrong answer either taps a lock screen for hours or pauses a working run."""
    S = phone_state.State
    assert phone_state.parse_harmonyos(fixture("harmonyos-unlocked")) == S(True, False, False)
    assert phone_state.parse_harmonyos(fixture("harmonyos-off")) == S(False, True, False)
    assert phone_state.parse_harmonyos(fixture("harmonyos-woken-locked")) == S(True, True, False)
    # dumped before harmonify read dumpsys trust: they don't say whether a PIN is needed
    assert phone_state.parse_android(fixture("android-unlocked")) == S(True, False, None)
    assert phone_state.parse_android(fixture("android-off")) == S(False, True, None)
    assert phone_state.parse_android(fixture("android-woken-locked")) == S(True, True, None)
    # a PIN set (real dumps, PIN 123456 on a BRA-AL00 and on an android-36 emulator)
    assert phone_state.parse_harmonyos(fixture("harmonyos-pin-woken-locked")) == S(True, True, True)
    assert phone_state.parse_android(fixture("android-pin-woken-locked")) == S(True, True, True)
    # android-36 just after boot, no PIN: the keyguard says secure=true, dumpsys trust rightly says no PIN is needed
    assert "secure=true" in fixture("android-boot-woken-locked")
    assert phone_state.parse_android(fixture("android-boot-woken-locked")) == S(True, True, False)
    for garbled in ("", "[Fail]Device not founded or connected", "error: device 'XYZ1' not found"):
        assert phone_state.parse_harmonyos(garbled) is None and phone_state.parse_android(garbled) is None
    # a version without the lock line this harmonify knows: the phone answered, its lock is unknown (never "unlocked")
    power_only = fixture("harmonyos-unlocked").split("ScreenlockService")[0]
    assert phone_state.parse_harmonyos(power_only) == S(True, None)
    assert phone_state.parse_android("  mWakefulness=Awake\n") == S(True, None)

    monkeypatch.setattr(phone_state, "SETTLE", 0)
    lock = tmp_path / "phone.lock"
    # dark and locked, no PIN: woken, swiped open, fine for the next command
    phone = Phone([fixture("harmonyos-off"), fixture("harmonyos-woken-locked"), fixture("harmonyos-unlocked")],
                  **{"hidumper -s DisplayManagerService": "Width:      1216\nHeight:     2688\n"})
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(HM, lock=lock) == "woke"
    assert "uitest uiInput swipe 608 2419 608 896 3000" in phone.calls
    # a lock screen that opens only seconds after the swipe (harmonify's emulator just after boot) isn't a PIN
    slow = [fixture("android-off"), *[fixture("android-woken-locked")] * 4, fixture("android-unlocked")]
    phone = Phone(slow)
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(AN, lock=lock) == "woke"
    assert sum("swipe" in c for c in phone.calls) == 1
    # a phone that says a PIN is set: one swipe and its looks, then a PIN (not swiped again)
    for name, device in (("harmonyos-pin-woken-locked", HM), ("android-pin-woken-locked", AN)):
        phone = Phone([fixture(name)])
        monkeypatch.setattr(phone_state, "_shell", phone)
        assert phone_state.check(device, lock=lock) == "pin" and sum("swipe" in c for c in phone.calls) == 1
    # just after boot the lock screen opened only on the 3rd to 6th look after a swipe (measured): a 2nd swipe, then open
    phone = Phone([*[fixture("android-boot-woken-locked")] * 6, fixture("android-unlocked")])
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(AN, lock=lock) == "woke" and sum("swipe" in c for c in phone.calls) == 2
    # still locked after every swipe and look (the dump doesn't say whether a PIN is set): a PIN
    phone = Phone([fixture("harmonyos-off"), cut_pin(fixture("harmonyos-woken-locked"))])
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(HM, lock=lock) == "pin"
    assert sum("swipe" in c for c in phone.calls) == phone_state.SWIPES
    # the swipe brought up a PIN pad the first look didn't tell: a PIN, not swiped again
    phone = Phone([fixture("android-off"), cut_pin(fixture("android-woken-locked")), fixture("android-pin-woken-locked")])
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(AN, lock=lock) == "pin" and sum("swipe" in c for c in phone.calls) == 1
    # a phone gone during the looks after a swipe is missing, not a PIN
    phone = Phone([fixture("android-off"), fixture("android-woken-locked"), None])
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(AN, lock=lock) == "missing"
    # a phone that doesn't answer is never "unlocked"
    monkeypatch.setattr(phone_state, "_shell", lambda d, c: None)
    assert phone_state.check(HM, lock=lock) == "missing"
    # Android: dismiss-keyguard opens it; the key-0 probe tells blocked taps
    phone = Phone([fixture("android-off"), fixture("android-unlocked")], **{"input keyevent 0": BLOCKED})
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(AN, lock=lock) == "taps_blocked"
    assert phone.calls[1:3] == ["input keyevent 224", "wm dismiss-keyguard"]
    monkeypatch.setattr(phone_state, "_shell", Phone([fixture("android-unlocked")]))
    assert phone_state.check(AN, lock=lock) == "fine"
    # a lock that can't be read (a version not measured; here the PIN phone's dumps cut before the lock line) is never
    # called unlocked and never swiped: a swipe opens a PIN pad, and the agent's taps would land on it
    def cut(name):
        return fixture(name).split("ScreenlockService")[0]

    phone = Phone([cut("harmonyos-off"), cut("harmonyos-woken-locked")])
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(HM, lock=lock) == "locked"
    assert "power-shell wakeup" in phone.calls and not any("swipe" in c for c in phone.calls)
    # harmonify's own wake left that lock screen lit: it stays "locked", lit or dark again, and is never touched
    for screen in ("harmonyos-woken-locked", "harmonyos-off"):
        phone = Phone([cut(screen)])
        monkeypatch.setattr(phone_state, "_shell", phone)
        assert phone_state.check(HM, lock=lock) == "locked" and phone.calls == [phone_state.HM_LOOK]
    phone_state.unlocked(HM)  # the user's "It's unlocked: go on"; a lit unknown lock is then left alone, not "missing"
    phone = Phone([cut("harmonyos-woken-locked")])
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(HM, lock=lock) == "fine" and phone.calls == [phone_state.HM_LOOK]
    dark = "  mWakefulness=Asleep\n"  # Android with no keyguard marker: woken and dismissed, never swiped
    phone = Phone([dark, "  mWakefulness=Awake\n"])
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(AN, lock=lock) == "locked"
    assert phone.calls[1:3] == ["input keyevent 224", "wm dismiss-keyguard"] and not any("swipe" in c for c in phone.calls)
    phone = Phone([fixture("android-unlocked")])  # a look that reads the lock open lets it go
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.check(AN, lock=lock) == "fine"
    monkeypatch.setattr(phone_state, "_shell", Phone(["  mWakefulness=Awake\n"]))
    assert phone_state.check(AN, lock=lock) == "fine"
    # and such a phone still counts as answered: its screen is kept on and recorded
    phone = Phone([power_only], **{"power-shell timeout -o": f"Override screen off time to {phone_state.STAY_MS}"})
    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.stay_awake(HM) and [e["serial"] for e in phone_state.entries()] == [HM.serial]


STAND_IN = r"""
import os, sys
from harmonify.devices import phone_state
from harmonify.devices.matching import Device

def shell(device, command):
    if command.startswith("settings get"):
        return "0\n"
    if command.startswith("settings put"):
        os._exit(137)  # killed between the entry and the change: no cleanup runs
    return ""

phone_state._shell = shell
phone_state.stay_awake(Device("android", "XYZ1", "device"))
"""


def test_restore_after_a_crash(tmp_path, monkeypatch):
    env = os.environ | {"HARMONIFY_CONFIG_DIR": str(config.config_path())}
    r = subprocess.run([sys.executable, "-c", STAND_IN], env=env, capture_output=True, timeout=60)
    assert r.returncode == 137, r.stderr
    assert phone_state.entries() == [{"kind": "android", "serial": "XYZ1", "setting": "stay_on_while_plugged_in",
                                      "before": "0"}]

    value = ["7"]  # the phone's setting now

    def phone(device, command):
        if command.startswith("settings put"):
            value[0] = command.split()[-1]
        return value[0] if command.startswith("settings get") else ""

    monkeypatch.setattr(phone_state, "_shell", phone)
    assert phone_state.restore_all([]) == ([], phone_state.entries())  # not connected: the entry stays
    # the next run keeps the screen on before the phone was ever set back: `before` stays the user's 0, not 7
    assert phone_state.stay_awake(AN) and phone_state.stay_awake(AN)
    assert value == ["7"] and phone_state.entries()[0]["before"] == "0"
    done, left = phone_state.restore_all([AN, Device("android", "XYZ1", "offline")])
    assert value == ["0"] and len(done) == 1 and left == [] and phone_state.entries() == []
    stored = json.loads((config.config_path() / phone_state.FILE).read_text(encoding="utf-8"))
    assert stored == {"phones": []}
    # an entry nobody but harmonify writes, changed to type something else into the phone's shell: never used
    config.update_file(phone_state.FILE, lambda d: d.update(phones=[
        {"kind": "android", "serial": "XYZ1", "setting": "stay_on_while_plugged_in", "before": "0; reboot"}]))
    assert phone_state.entries() == [] and phone_state.restore_all([AN]) == ([], [])


def test_a_refused_or_unsafe_agent_setting_never_reaches_the_phone(monkeypatch):
    calls = []
    monkeypatch.setattr(phone_state, "_shell", lambda d, c: calls.append(c) or "")
    for setting, value in [("global/ADB_Enabled", "0"), ("secure/Enabled_Accessibility_Services", "a.b/.C"),
                           ("secure/lockscreen.disabled", "1"), ("global/Airplane_Mode_On", "1"),
                           ("global/http_proxy", "1.2.3.4:8080"), ("secure/default_input_method", "a/.B"),
                           ("system/font_scale;reboot", "1"), ("system/font_scale", "1 && reboot"),
                           ("system/font_scale", "$(reboot)"), ("system/font_scale", "--user"),
                           ("night", "yes;reboot"), ("density", "480 reset"), ("other/font_scale", "1"),
                           ("global/private_dns_mode", "off"), ("global/wifi_on", "0"), ("wifi", "of"),
                           ("density", "60"), ("density", "1000"), ("system/font_scale", "4"),
                           ("system/font_scale", "0.2"), ("system/font_scale", "nan")]:
        ok, why = phone_state.change(AN, setting, value)
        assert not ok and why.startswith("refused: "), (setting, value)
    assert calls == [] and phone_state.entries() == []


def test_animation_scales_take_a_number_from_0_to_10():
    key = "global/Animator_Duration_Scale"
    assert phone_state.refused(key, "5") is None
    assert phone_state.out_of_range(key, "11") and phone_state.out_of_range(key, "x")
    assert phone_state.out_of_range(key, "5") is None and phone_state.out_of_range(key, "0") is None


def test_only_the_truly_risky_keys_are_refused():
    """Every refused group still refuses a real key of its kind, and useful keys that only look alike pass."""
    risky = ["global/adb_enabled", "global/usb_mass_storage_enabled", "global/development_settings_enabled",
             "global/airplane_mode_on", "global/wifi_on", "global/mobile_data2", "secure/lock_screen_owner_info",
             "system/screen_off_timeout", "secure/lockscreen.disabled", "secure/enabled_accessibility_services",
             "secure/touch_exploration_enabled", "secure/default_input_method", "secure/autofill_service",
             "secure/install_non_market_apps", "global/package_verifier_enable", "global/http_proxy",
             "global/private_dns_mode", "global/default_dns_server", "secure/always_on_vpn_app",
             "global/device_provisioned", "secure/user_setup_complete", "secure/enabled_notification_listeners",
             "secure/nfc_payment_default_component", "global/stay_on_while_plugged_in", "secure/trust_agents_initialized",
             "global/data_roaming", "secure/assistant", "secure/voice_interaction_service",
             "global/captive_portal_mode"]
    reasons = {phone_state.refused(s, "1") for s in risky}
    assert None not in reasons and {r.split(": ", 1)[1] for r in reasons} == set(phone_state.REFUSED)  # type: ignore[union-attr]
    for useful in ("global/wifi_sleep_policy", "global/wifi_scan_always_enabled",
                   "global/ntp_server", "global/auto_time", "secure/spell_checker_enabled",
                   "global/debug_app", "global/tether_dun_required", "system/clockwork", "secure/show_ime_with_hard_keyboard"):
        assert phone_state.refused(useful, "1") is None, useful


def test_wifi_and_data_go_through_svc_and_are_set_back(monkeypatch):
    """`hmfy src-setting wifi|data` changes the radio through svc and is set back; a network device is refused."""
    phone = {"wifi": "enabled", "data": "1"}
    calls = []
    obey = [True]

    def shell(device, command):
        calls.append(command)
        if command.startswith("svc ") and obey[0]:
            _, radio, verb = command.split()
            phone[radio] = {"wifi": {"enable": "enabled", "disable": "disabled"},
                            "data": {"enable": "1", "disable": "0"}}[radio][verb]
        if command.startswith("dumpsys wifi"):
            return f"Wi-Fi is {phone['wifi']}\n"
        if command == "settings list global":  # two SIMs: the default data SIM's own key
            return f"mobile_data=1\nmulti_sim_data_call=2\nmobile_data2={phone['data']}\nwifi_on=1\n"
        if command.startswith("settings put global mobile_data "):
            phone["stored"] = command.split()[-1]
        return phone.get("stored", "0") if command == "settings get global mobile_data" else ""

    monkeypatch.setattr(phone_state, "_shell", shell)
    monkeypatch.setattr(phone_state.time, "sleep", lambda s: None)
    assert phone_state.change(AN, "wifi", "off") == (True, "wifi = off")
    assert phone_state.change(AN, "data", "off") == (True, "data = off")
    assert phone_state.change(AN, "wifi", "on")[0] and phone_state.change(AN, "wifi", "off")[0]
    assert [(e["setting"], e["before"]) for e in phone_state.entries()] == [("wifi", "on"), ("data", "on")]
    assert "svc wifi disable" in calls and "svc data disable" in calls
    done, left = phone_state.restore_all([AN])
    assert len(done) == 2 and left == [] and (phone["wifi"], phone["data"]) == ("enabled", "1")

    obey[0] = False  # a phone that ignores the command: said, never shown as done
    ok, shown = phone_state.change(AN, "wifi", "off")
    assert ok and shown.startswith("wifi = on\nthe phone kept its own value")
    phone_state.restore_all([AN])

    calls.clear()
    for serial in ("192.168.1.20:5555", "adb-R58M12345-AbCdEf._adb-tls-connect._tcp"):
        ok, why = phone_state.change(Device("android", serial, "device"), "data", "off")
        assert not ok and "over the network" in why
    assert calls == []

    # mobile_data through `settings put`, recorded by an earlier version: still set back, never changed now
    config.update_file(phone_state.FILE, lambda d: d.update(phones=[
        {"kind": "android", "serial": "XYZ1", "setting": "global/mobile_data", "before": "1"},
        {"kind": "android", "serial": "XYZ1", "setting": "global/mobile_data2", "before": "1; reboot"}]))
    assert [e["setting"] for e in phone_state.entries()] == ["global/mobile_data"]
    assert not phone_state.change(AN, "global/mobile_data", "0")[0]
    assert len(phone_state.restore_all([AN])[0]) == 1 and "settings put global mobile_data 1" in calls


AGENT_STAND_IN = r"""
import os
from harmonify.devices import phone_state
from harmonify.devices.matching import Device

def shell(device, command):
    if command.startswith("settings put"):
        os._exit(137)  # killed between the entry and the change: no cleanup runs
    return "null\n" if command.startswith("settings get") else ""

phone_state._shell = shell
phone_state.change(Device("android", "XYZ1", "device"), "global/animator_duration_scale", "0")
"""


def test_agent_settings_are_set_back_from_their_first_value(tmp_path, monkeypatch):
    env = os.environ | {"HARMONIFY_CONFIG_DIR": str(config.config_path())}
    r = subprocess.run([sys.executable, "-c", AGENT_STAND_IN], env=env, capture_output=True, timeout=60)
    assert r.returncode == 137, r.stderr
    assert phone_state.entries() == [{"kind": "android", "serial": "XYZ1", "setting": "global/animator_duration_scale",
                                      "before": "null"}]

    phone = {"global animator_duration_scale": "0", "system font_scale": "1.0"}  # the crashed run's change was made
    obey = [False]  # whether the phone carries out a delete

    def shell(device, command):
        verb, namespace, key, *value = command.split()[1:]
        name = f"{namespace} {key}"
        if verb == "put":
            phone[name] = value[0]
        elif verb == "delete" and obey[0]:
            phone.pop(name, None)
        return phone.get(name, "null") + "\n" if verb == "get" else ""

    monkeypatch.setattr(phone_state, "_shell", shell)
    # the next run changes it again, and another setting: the first value stays the one recorded
    assert phone_state.change(AN, "global/animator_duration_scale", "0.5") == (True, "global animator_duration_scale = 0.5")
    assert phone_state.change(AN, "system/font_scale", "1.3")[0]
    assert phone_state.change(AN, "system/font_scale", "1.5")[0]
    assert [e["before"] for e in phone_state.entries()] == ["null", "1.0"]
    # a read of the file that quietly fails (a sharing violation) never replaces the value recorded first
    entries = phone_state.entries
    monkeypatch.setattr(phone_state, "entries", lambda: [])
    assert phone_state.change(AN, "system/font_scale", "1.3")[0]
    monkeypatch.setattr(phone_state, "entries", entries)
    assert [e["before"] for e in phone_state.entries()] == ["null", "1.0"]
    done, left = phone_state.restore_all([AN])  # the delete doesn't take: that entry stays recorded
    assert [e["setting"] for e in done] == ["system/font_scale"] and phone["system font_scale"] == "1.0"
    assert [e["setting"] for e in left] == ["global/animator_duration_scale"] == [e["setting"] for e in phone_state.entries()]
    obey[0] = True
    assert len(phone_state.restore_all([AN])[0]) == 1 and phone_state.entries() == []
    assert "global animator_duration_scale" not in phone

    # harmonify's emulator is recorded by name: set back on its next boot, whatever port it has then
    emu = Device("android", "emulator-5554", "device", "harmonify-source")
    assert phone_state.change(emu, "system/font_scale", "2")[0] and phone_state.entries()[0]["serial"] == "emulator"
    assert phone_state.restore_all([AN])[0] == []
    assert len(phone_state.restore_all([Device("android", "emulator-5556", "device", "harmonify-source")])[0]) == 1
    assert phone["system font_scale"] == "1.0"
    # an entry changed to type a refused setting back: never used
    config.update_file(phone_state.FILE, lambda d: d.update(phones=[
        {"kind": "android", "serial": "XYZ1", "setting": "global/adb_enabled", "before": "0"}]))
    assert phone_state.entries() == [] and phone_state.restore_all([AN]) == ([], [])


def test_rotation_is_recorded_and_set_back_upright_then_locked(monkeypatch):
    entry = {"kind": "harmonyos", "serial": "HM1", "setting": "rotation"}
    assert phone_state._valid(entry)
    sent = []
    monkeypatch.setattr(phone_state, "_shell", lambda d, c: sent.append(c) or "")
    assert phone_state._restore(Device("harmonyos", "HM1", "Connected"), entry)
    line = " ; ".join(sent)
    assert "-motion,0" in line and "-rotationlock,1" in line
    assert line.index("-motion,0") < line.index("-rotationlock,1")


def test_rotation_is_recorded_before_the_screen_turns(monkeypatch):
    # a run that crashes mid-turn still sets the screen upright and locked at its end
    seen = []
    monkeypatch.setattr(phone_state, "_shell", lambda d, c: seen.append([e["setting"] for e in phone_state.entries()])
                        or "Rotation: 1")
    hm = Device("harmonyos", "HM1", "Connected")
    assert phone_state.rotate(hm, 1) == (True, "screen rotation = 1")
    assert seen[0] == [phone_state.ROTATION]

    def full(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(phone_state, "_change", full)
    seen.clear()
    assert not phone_state.rotate(hm, 1)[0] and seen == []  # not recorded: never turned


def test_the_rotation_read_back_on_real_dumps():
    """The first screen's `Rotation:` is read from real HarmonyOS dumps, never a key event's; either landscape counts."""
    turned = phone_state.parse_rotation(fixture("harmonyos-dms-rotated"))
    upright = phone_state.parse_rotation(fixture("harmonyos-dms-upright"))
    assert (turned, upright) == (3, 0)
    assert phone_state.rotation_matches(1, turned) and phone_state.rotation_matches(3, turned)
    assert not phone_state.rotation_matches(0, turned) and phone_state.rotation_matches(0, upright)
    assert not phone_state.rotation_matches(1, upright)


# `atm dump -t -b com.x` written from the atm tool's source (HapTokenInfoInner::ToString): no HarmonyOS phone's was
# captured yet (the reader is strict for that reason)
ATM = """{{
  "tokenID": {token},
  "tokenAttr": 0,
  "ver": 1,
  "userId": 100,
  "bundleName": "com.x",
  "instIndex": 0,
  "permStateList": [
    {{
      "permissionName": "ohos.permission.CAMERA",
      "grantStatus": {camera},
      "grantFlag": 1
    }},
    {{
      "permissionName": "ohos.permission.MICROPHONE",
      "grantStatus": {microphone},
      "grantFlag": 1
    }}
  ]
}}"""
FINE, COARSE = "android.permission.ACCESS_FINE_LOCATION", "android.permission.ACCESS_COARSE_LOCATION"
CAMERA, MICROPHONE = "ohos.permission.CAMERA", "ohos.permission.MICROPHONE"


APP, APPS = "cz.martykan.forecastie", {"harmonyos": "com.x", "android": "cz.martykan.forecastie"}  # the dump's
ON, OFF = "1 packets transmitted, 1 received, 0% packet loss", "1 packets transmitted, 0 received, 100% packet loss"


class Shells:
    """The phones' shells: per HarmonyOS serial com.x's access token and permissions (0 granted, -1 not), the Android
    app's (the captured dump), the Android Wi-Fi and the ping's answer. `refuse`: what the phones refuse ("atm perm",
    "pm grant"); `sent`: (serial, command) in order."""

    def __init__(self):
        self.hm = {"HM1": {"token": 537602943, CAMERA: 0, MICROPHONE: -1},
                   "HM2": {"token": 1, CAMERA: 0, MICROPHONE: 0}}
        self.an, self.radio, self.refuse, self.ping = {FINE: "true", COARSE: "false"}, ["enabled"], set(), ON
        self.sent = []

    def __call__(self, device, command):
        self.sent.append((device.serial, command))
        words = command.split()
        if "com.silent" in command:  # the phone doesn't answer
            return None
        if command == f"dumpsys package {APP}":
            return functools.reduce(lambda text, p: text.replace(f"{p}: granted=false", f"{p}: granted={self.an[p]}"),
                                    self.an, fixture("android-dumpsys-package"))
        if command == "atm dump -t -b com.x":
            hm = self.hm.get(device.serial)
            return ATM.format(camera=hm[CAMERA], microphone=hm[MICROPHONE], token=hm["token"]) if hm else ""
        if " ".join(words[:2]) in self.refuse:
            return "Failure"
        if words[:2] == ["pm", "grant"]:
            self.an[words[3]] = "true"
        if words[:3] == ["atm", "perm", "-g"]:
            self.hm[device.serial][words[-1]] = 0
        if command.startswith("svc wifi"):
            self.radio[0] = "enabled" if words[-1] == "enable" else "disabled"
        if command.startswith("dumpsys wifi"):
            return f"Wi-Fi is {self.radio[0]}\n"
        return self.ping if command == phone_state.PROBE else ""

    def since(self, n, start):
        """The commands sent after the first `n` that start with `start`."""
        return [c for _, c in self.sent[n:] if c.startswith(start)]


def _phones(m, hm="HM1"):
    from harmonify.migration import phones

    devices = phones.Phones(hm, "A1", "phone", hm_fixed=False, android=True, source_fixed=False)
    devices.m = m
    return devices


def test_a_rounds_end_sets_back_what_the_ai_left_changed(tmp_path, monkeypatch):
    """A round's end sets back the Wi-Fi and permissions the AI turned off; what a phone won't restore is said next round."""
    from harmonify.migration import phones
    from test_records import mig

    dump = fixture("android-dumpsys-package")
    assert phone_state.parse_android_grants(dump, APP) == phone_state.Grants("", {FINE: False, COARSE: False})
    assert phone_state.parse_android_grants(dump, "com.other") is None
    assert phone_state.parse_android_grants(dump.split("    User 0:")[0], APP) is None  # no user section: unknown
    assert phone_state.parse_harmonyos_grants(ATM.format(camera=0, microphone=-1, token=1), "com.other") is None
    assert phone_state.parse_harmonyos_grants(ATM.format(camera=2, microphone=-1, token=1), "com.x") is None
    assert phone_state.parse_harmonyos_grants("[Fail]Device not founded or connected", "com.x") is None
    # two blocks for com.x (a second user such as Private Space, an app clone): which one is tested can't be told;
    # another app's block lends it nothing
    first = ATM.format(camera=0, microphone=-1, token=1)
    assert phone_state.parse_harmonyos_grants(first + ATM.format(camera=-1, microphone=0, token=2), "com.x") is None
    other = ATM.format(camera=-1, microphone=0, token=2).replace("com.x", "com.y")
    assert phone_state.parse_harmonyos_grants(first + other, "com.x") == phone_state.Grants(
        "1", {CAMERA: True, MICROPHONE: False})

    shells = Shells()
    hm1 = shells.hm["HM1"]
    monkeypatch.setattr(phone_state, "_shell", shells)
    monkeypatch.setattr(phone_state.time, "sleep", lambda s: None)
    devices = _phones(mig(tmp_path))
    assert devices.round_start(APPS) == ""
    # the round: Wi-Fi off and an animation scale recorded as hmfy src-setting does; on both phones one permission
    # turned off in Settings, another allowed in the app's dialog
    config.update_file(phone_state.FILE, lambda d: d.update(phones=[
        {"kind": "android", "serial": "A1", "setting": "wifi", "before": "on"},
        {"kind": "android", "serial": "A1", "setting": "global/animator_duration_scale", "before": "1"}]))
    shells.radio[0], shells.an[FINE], shells.an[COARSE] = "disabled", "false", "true"
    hm1[CAMERA], hm1[MICROPHONE] = -1, 0
    shells.refuse, shells.ping = {"atm perm"}, OFF  # this HarmonyOS phone refuses, and its internet is off
    devices.round_end()
    assert shells.radio == ["enabled"] and shells.an == {FINE: "true", COARSE: "true"}
    assert [e["setting"] for e in phone_state.entries()] == ["global/animator_duration_scale"]  # at the run's end
    assert sorted(shells.since(0, ("atm perm", "pm "))) == [f"atm perm -g -i 537602943 -p {CAMERA}",
                                                             f"pm grant {APP} {FINE}"]
    note = devices.round_start(APPS)
    assert CAMERA in note and MICROPHONE not in note and phones.OFFLINE in note
    # a resumed run (a new Phones) is told it too, at each round's start while a reading finds it off; another app
    # isn't
    resumed = _phones(devices.m)
    assert CAMERA in resumed.round_start(APPS)
    resumed.round_end()  # refused again
    assert CAMERA in resumed.round_start(APPS) and CAMERA not in resumed.round_start(APPS | {"harmonyos": "com.y"})

    shells.refuse, shells.ping = set(), ON
    hm1[CAMERA] = 0  # the AI turned it back on: once read granted (and the phone online), nothing is said
    assert devices.round_start(APPS) == ""
    # the camera turned off, then an update install (the same access token): the comparison goes on, so it is set back
    hm1[CAMERA] = -1
    devices.installed()
    devices.round_end()
    assert hm1[CAMERA] == 0 and devices.round_start(APPS) == ""
    # refused, then a reinstall (hmfy fresh: a new token, permissions reset) is the comparison's new start: the camera
    # it left off stays off and is no longer said, the microphone the AI turned off after it is on again
    shells.refuse, hm1[CAMERA] = {"atm perm"}, -1
    devices.round_end()
    assert CAMERA in devices.round_start(APPS)
    hm1.update({"token": 537602944, CAMERA: -1, MICROPHONE: 0})
    devices.installed()
    shells.refuse, hm1[MICROPHONE] = set(), -1
    devices.round_end()
    assert (hm1[CAMERA], hm1[MICROPHONE]) == (-1, 0) and devices.round_start(APPS) == ""
    # installed again unseen (a new token, never told): nothing is granted to the new token
    hm1.update({"token": 537602945, MICROPHONE: -1})
    n = len(shells.sent)
    devices.round_end()
    assert shells.since(n, "atm perm") == [] and hm1[MICROPHONE] == -1


def test_a_round_whose_end_never_ran_is_set_back_at_the_next_start(tmp_path, monkeypatch):
    """A round whose end never ran is set back from its saved reading at the next start or stop."""
    import pytest
    from test_records import mig

    shells = Shells()
    hm1 = shells.hm["HM1"]
    monkeypatch.setattr(phone_state, "_shell", shells)
    m = mig(tmp_path)
    _phones(m).round_start(APPS)
    shells.an[FINE], hm1[CAMERA] = "false", -1  # the round turns them off; harmonify is killed before its end
    later = _phones(m)
    assert later.round_start(APPS) == "" and (shells.an[FINE], hm1[CAMERA]) == ("true", 0)

    shells.an[FINE], hm1[CAMERA] = "false", -1
    real = phone_state.set_back_grants
    monkeypatch.setattr(phone_state, "set_back_grants",  # Ctrl+C once the HarmonyOS phone is done
                        lambda d, app, before: real(d, app, before) if d.kind == "harmonyos" else 1 / 0)
    with pytest.raises(ZeroDivisionError):
        later.round_end()
    assert hm1[CAMERA] == 0 and later.pending()
    monkeypatch.setattr(phone_state, "set_back_grants", real)
    n = len(shells.sent)
    later.round_end()  # the stop's (agent_loop._end)
    assert shells.an[FINE] == "true" and not later.pending() and shells.since(n, "atm") == []


def test_what_a_phone_kept_is_said_for_that_phone_and_app(tmp_path, monkeypatch):
    """A permission a phone won't turn back on is said at that phone's next round start, until cleared data resets it."""
    from harmonify.migration import phones
    from test_records import mig

    shells = Shells()
    shells.refuse = {"atm perm", "pm grant"}
    monkeypatch.setattr(phone_state, "_shell", shells)
    m = mig(tmp_path)
    devices = _phones(m)
    devices.round_start(APPS)
    shells.hm["HM1"][CAMERA], shells.an[FINE] = -1, "false"
    devices.round_end()
    said = [phones.STILL_OFF.format(phone=phones.PHONE["harmonyos"], app="com.x", permissions=CAMERA),
            phones.STILL_OFF.format(phone=phones.PHONE["android"], app=APP, permissions=FINE)]
    assert devices.round_start(APPS) == " ".join(said)
    devices.round_end()
    other = _phones(m, "HM2")  # the run goes on with another HarmonyOS phone, then back on HM1
    other.round_start(APPS)
    other.round_end()
    back = _phones(m)
    assert back.round_start(APPS) == " ".join(said)
    shells.an[FINE] = "false"
    back.installed("android")  # hmfy src-fresh: pm clear reset its permissions
    back.round_end()
    assert back.round_start(APPS) == said[0]


def test_a_leftover_reading_of_an_app_gone_or_another_app_never_blocks_this_ones(tmp_path, monkeypatch):
    """A crashed round's leftover reading is set back once and never blocks another app's; this app's are set back too."""
    from test_records import mig

    shells = Shells()
    monkeypatch.setattr(phone_state, "_shell", shells)
    hm, an = Device("harmonyos", "HM1", "Connected"), Device("android", "A1", "device")
    phone_state.keep_grants(hm, "com.gone", phone_state.Grants("5", {CAMERA: True}))
    phone_state.keep_grants(an, "com.silent", phone_state.Grants("", {FINE: True}))
    devices = _phones(mig(tmp_path))
    devices.round_start(APPS)
    shells.hm["HM1"][CAMERA], shells.an[FINE] = -1, "false"
    n = len(shells.sent)
    devices.round_end()
    assert (shells.hm["HM1"][CAMERA], shells.an[FINE]) == (0, "true")
    assert [c for _, c in shells.sent[n:] if "com.gone" in c or "com.silent" in c] == []  # tried once, never again
    # this app's leftover, its phone silent at the round's end: it stays the start, the changed state never does
    del shells.hm["HM1"]
    phone_state.keep_grants(hm, "com.x", phone_state.Grants("5", {CAMERA: True}))
    devices.round_start(APPS)
    assert phone_state.kept_grants(hm) is None  # com.x isn't on the phone: nothing to set back
    phone_state.keep_grants(an, APP, phone_state.Grants("", {FINE: True, COARSE: False}))
    shells.an[FINE], real, calls = "false", phone_state._read_grants, []

    def once_silent(d, app):  # the leftover's set-back gets no answer; the round's reading right after does
        calls.append(app)
        return (None, None) if len(calls) == 1 else real(d, app)

    with monkeypatch.context() as silent:
        silent.setattr(phone_state, "_read_grants", once_silent)
        devices.round_start(APPS)
    devices.round_end()
    assert calls[0] == APP and shells.an[FINE] == "true"


def test_no_warning_or_note_for_what_the_round_didnt_do(tmp_path, monkeypatch, caplog):
    """No warning for what the round didn't do: a phone offline before round 1, another phone's Wi-Fi, an app not yet in."""
    import logging

    from test_records import mig

    caplog.set_level(logging.INFO, logger="harmonify")
    shells = Shells()
    del shells.hm["HM1"]  # com.x isn't on the phone yet
    shells.ping = OFF
    monkeypatch.setattr(phone_state, "_shell", shells)
    config.update_file(phone_state.FILE, lambda d: d.update(phones=[
        {"kind": "android", "serial": "B2", "setting": "wifi", "before": "on"}]))
    devices = _phones(mig(tmp_path))
    assert devices.round_start(APPS) == ""
    shells.hm["HM1"] = {"token": 7, CAMERA: 0, MICROPHONE: -1}
    devices.installed()  # the round's first install
    shells.hm["HM1"][CAMERA] = -1
    n = len(shells.sent)
    devices.round_end()
    assert shells.hm["HM1"][CAMERA] == 0 and shells.since(n, "ping") == [] and devices.round_start(APPS) == ""
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert "com.x was installed;" in caplog.text


def test_the_loop_opens_the_next_round_with_what_the_last_one_left_off(tmp_path, monkeypatch):
    """In the real loop permissions are read before each round and set back after; refusals open the next prompt."""
    from harmonify.ai import backend as ai
    from harmonify.ai.claude_code import ClaudeCode
    from harmonify.migration import agent_loop, log, phones
    from harmonify.migration.activity import State
    from test_endings import OK
    from test_records import FakeRun, _loop_fakes, mig

    hm, prompts = {CAMERA: 0, MICROPHONE: 0}, []

    def shell(device, command):  # the phone refuses atm perm, and its ping says nothing harmonify can read
        if command == "atm dump -t -b com.x":
            return ATM.format(camera=hm[CAMERA], microphone=hm[MICROPHONE], token=hm.get("token", 537602943))
        return "Failure" if command.startswith("atm perm") else ""

    class Claude(ClaudeCode):  # its real command; its environment (proxy, certificates) isn't what this checks
        def env(self, m, kind="migrate"):
            return {}

        def takes_messages(self, m):  # the prompt in the command, where this reads it (else on its input)
            return False

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            prompts.append(next(a for a in argv if a.startswith(ai.PROMPT)))
            hm[CAMERA] = -1  # the round turns the camera off in Settings
            return super().start(name, argv, **popen)

    _loop_fakes(monkeypatch)
    monkeypatch.setattr(phone_state, "_shell", shell)
    m = mig(tmp_path / "m")
    devices = phones.Phones("HM1", "emulator", hm_fixed=False)
    devices.m, devices.state = m, State(m)
    monkeypatch.setattr(devices, "used", lambda: [(Device("harmonyos", "HM1", "Connected"), tmp_path / "hm.lock")])
    with log.opened(m):
        outcome = agent_loop._session_loop(Run(m.work, f"echo '{OK}'"), m, "m", (1, "t", "com.x"), "HM1", [],
                                           "emulator", devices.state, devices, backend=Claude())
    assert outcome[0] == "no-progress" and len(prompts) == 2
    assert prompts[0] == ai.PROMPT and prompts[1].startswith(ai.PROMPT + " ") and CAMERA in prompts[1]


def test_a_stop_sets_back_after_the_install_in_flight_before_the_emulator_stops(tmp_path, monkeypatch):
    """A stopped run sets back what it left on a phone once the install in flight lets go, while the emulator runs."""
    from types import SimpleNamespace

    from harmonify.migration import agent_loop, phones
    from test_records import FakeRun, mig

    m, order = mig(tmp_path), []
    (m.sessions / "1.jsonl").write_text("")
    relay = SimpleNamespace(refuse=lambda: None, signing_problem=None, mailbox=None, wait=lambda: order.append("wait"))

    class Run(FakeRun):
        def running(self, name):
            return name == "emulator"

    monkeypatch.setattr(agent_loop.emulator, "stop", lambda run: order.append("emulator"))
    devices = phones.Phones("HM1", "emulator", hm_fixed=False)
    devices.m = m
    monkeypatch.setattr(devices, "used", lambda: [])
    monkeypatch.setattr(devices, "round_end", lambda: order.append("round_end"))
    agent_loop._end(Run(m), relay, m, [1, 0.0], ("stopped", ""), phones=devices)  # during the round
    assert order == ["wait", "round_end", "emulator"]
    order.clear()
    agent_loop._end(Run(m), relay, m, [], ("stopped", ""), phones=devices)  # between rounds: nothing to set back
    assert "round_end" not in order
    monkeypatch.setattr(devices, "pending", lambda: True)  # during the round's end: the round is over, a reading isn't
    agent_loop._end(Run(m), relay, m, [], ("stopped", ""), phones=devices)
    assert "round_end" in order
