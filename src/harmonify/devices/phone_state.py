"""A phone's screen as harmonify sees it, and what harmonify does about it: `look` reads whether the screen is on and
locked, `wake_unlock` wakes it and opens a lock without a PIN, `taps_blocked` asks an Android phone whether it lets
harmonify tap, and `check` does the three. A phone still locked after harmonify's unlock try has a PIN, password or
pattern; one woken from dark whose lock can't be read is never taken as unlocked or swiped: the user unlocks it.

Every change harmonify or the agent makes on a phone (`stay_awake`, hmfy src-setting's `change`, `rotate`, the app's
permissions in `keep_grants`) is recorded in phone-settings.json before the phone is changed and forgotten only once
set back, so a crash is set back at the next start that sees the phone. harmonify's emulator is recorded as "emulator":
its serial changes with its port.

HarmonyOS documents the screen state and the screen-off override, not the lock state: the screen lock service's own
dump says it (measured on a BRA-AL00, HarmonyOS 6.1). The lock screen drops any override when it opens, so the override
is applied again after every unlock."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
import time
from collections.abc import Container, Iterable
from pathlib import Path
from typing import Literal, NamedTuple

from harmonify import config
from harmonify.agent.hmfy import locks, settings
from harmonify.devices import servers
from harmonify.devices.matching import Device
from harmonify.migration import log

FILE = "phone-settings.json"
HM_LOOK = 'hidumper -s 3301 -a "-a"; hidumper -s ScreenlockService -a "-all"'  # piped, hidumper prints only its head
AN_LOOK = "dumpsys power; dumpsys window policy; dumpsys trust"
ROTATION = "rotation"
DMS = "hidumper -s DisplayManagerService -a"
STAY_MS = 86_400_000  # HarmonyOS: 24 h screen-off time, applied again before every round (one is at most 4 h)
STAY_ON = "7"  # Android: on while charging from AC, USB or wireless
TIMEOUT = 15
SETTLE = 1.0  # seconds for a wake or a swipe to show in the dumps
# a swipe's looks before it counts as not opening, and the swipes before a PIN is assumed: a lock screen can take
# seconds to open (harmonify's emulator just after boot: up to 7 looks over 2 swipes, measured), and one look at 1 s
# called that a PIN
LOOKS, SWIPES = 4, 3
LOCK_WAIT = 30  # seconds the poll waits for the phone's lock (an agent's command) before trying again next time
Finding = Literal["fine", "woke", "pin", "locked", "taps_blocked", "missing"]
PAUSES = ("pin", "locked", "taps_blocked")  # what only the user can fix: the run pauses for it
# manufacturer and brand words -> the maker text (maker.<key>); every other maker gets maker.other
MAKERS = {"xiaomi": "xiaomi", "redmi": "xiaomi", "poco": "xiaomi", "oppo": "oppo", "realme": "oppo",
          "oneplus": "oppo", "vivo": "vivo", "iqoo": "vivo"}
# adb's words for an install the phone's own switch or question blocked; never on harmonify's emulator
BLOCKED_INSTALL = ("INSTALL_FAILED_USER_RESTRICTED", "INSTALL_FAILED_ABORTED", "INSTALL_CANCELED_BY_USER",
                   "User rejected permissions")
BEFORE = re.compile(r"\d+|null")  # Android's stay_on_while_plugged_in as `settings get` prints it
LOG = log.logger("devices")
MAX_DUMP = 20_000  # characters of a dump `look` couldn't read the lock state from, logged once per kind
_unread: set[str] = set()
# (kind, serial) of the phones `check` found "locked" (woken from dark, lock unreadable): harmonify's own wake left the
# lock screen lit, so a later look can't tell it from an open phone. One set for the process (the loop and the
# relay's check-devices); a phone leaves it only when a look reads its lock open or the user says so (unlocked()).
_held: set[tuple[str, str]] = set()


class State(NamedTuple):
    on: bool
    locked: bool | None  # None: the dump has no lock line this harmonify knows (another version); never "unlocked"
    pin: bool | None = None  # only a PIN, password or pattern opens the lock now; None: the dump doesn't say


def _run(argv: list[str], env: dict[str, str] | None) -> str:
    """`argv`'s output and errors, through a temp file (a server it starts holds no pipe of ours)."""
    with tempfile.TemporaryFile() as out:
        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=TIMEOUT,
                       env=env)
        out.seek(0)
        return out.read().decode(errors="replace")


def _shell(device: Device, command: str) -> str | None:
    """`command` in the phone's shell; None when hdc or adb couldn't run it."""
    try:
        if device.kind == "harmonyos":
            return _run([*settings.hdc_cmd(), "-t", device.serial, "shell", command], None)
        adb = settings.adb_path()
        return _run([str(adb), "-s", device.serial, "shell", command], os.environ | servers.adb_env(adb))
    except (OSError, subprocess.TimeoutExpired, config.ConfigError):
        return None


def parse_harmonyos(text: str) -> State | None:
    """The power service's state (AWAKE or DIM: on) and the screen lock service's screenLocked and deviceLocked (true
    only while a set PIN is still needed; measured with and without one on a BRA-AL00; undocumented: None without
    them); None without the power line, which also tells that the phone answered."""
    power = re.search(r"^Current State: (\w+)", text, re.M)
    lock = re.search(r"^\s*\*\s*screenLocked\s+(true|false)\b", text, re.M)
    pin = re.search(r"^\s*\*\s*deviceLocked\s+(true|false)\b", text, re.M)
    if power is None:
        return None
    return State(power[1] in ("AWAKE", "DIM"), None if lock is None else lock[1] == "true",
                 None if pin is None else pin[1] == "true")


KEYGUARD = re.compile(r"\b(?:mShowingLockscreen|isKeyguardShowing|mKeyguardShowing|mDreamingLockscreen|showing|"
                      r"mIsShowing)=(true|false)\b")


def parse_android(text: str) -> State | None:
    """dumpsys power's wakefulness (Awake: on), the keyguard markers of the Android versions at hand (any true:
    locked; None without one) and dumpsys trust's deviceLocked for the current user (only a PIN, password or pattern
    opens it now; None without it). Not the keyguard's `secure=`: Android says true there for seconds after boot, with
    no PIN set (measured on android-36). None without the wakefulness, which also tells that the phone answered."""
    wake = re.search(r"\bmWakefulness=(\w+)", text)
    marks = KEYGUARD.findall(text)
    pin = re.search(r"\(current\):.*?\bdeviceLocked=([01])\b", text)
    if wake is None:
        return None
    return State(wake[1] == "Awake", "true" in marks if marks else None, None if pin is None else pin[1] == "1")


def look(device: Device) -> State | None:
    """The screen now; None when the phone didn't answer. Takes no lock. A dump without the lock state (a version
    harmonify wasn't measured on) is logged once, so it shows as a reading problem and not a missing phone."""
    hm = device.kind == "harmonyos"
    out = _shell(device, HM_LOOK if hm else AN_LOOK)
    state = None if out is None else (parse_harmonyos if hm else parse_android)(out)
    if state is not None and state.locked is None and device.kind not in _unread:
        _unread.add(device.kind)
        LOG.warning(f"{device.kind} phone {device.serial}: no lock state in its dump:\n{out[:MAX_DUMP]}")
    return state


def _size(device: Device) -> tuple[int, int]:
    """The screen's width and height in pixels; a common phone's when they can't be read."""
    if device.kind == "harmonyos":
        out = _shell(device, 'hidumper -s DisplayManagerService -a "-a"') or ""
        w, h = re.search(r"^Width:\s+(\d+)", out, re.M), re.search(r"^Height:\s+(\d+)", out, re.M)
        found = (int(w[1]), int(h[1])) if w and h else None
    else:
        found = wm_size(_shell(device, "wm size") or "")
    return found if found and min(found) > 0 else (1080, 2400)


def wm_size(out: str) -> tuple[int, int] | None:
    """Width and height from `wm size`'s output (an override size comes last); None when unread or 0."""
    sizes = re.findall(r"(\d+)x(\d+)", out)
    found = (int(sizes[-1][0]), int(sizes[-1][1])) if sizes else None
    return found if found and min(found) > 0 else None


def wake_unlock(device: Device) -> State | None:
    """Wakes the screen and opens a lock without a PIN (Android: dismiss-keyguard first), then looks again; a lock still
    shut is swiped up SWIPES times, each looked at LOOKS times SETTLE apart, so a slow lock screen isn't taken for a
    PIN. A phone still saying a PIN is needed after a swipe's looks isn't swiped again: only the user opens it. A
    swipe on a PIN or pattern pad counts as no attempt (measured on android-36). A lock it can't read is never
    swiped: it may be a PIN pad, or the app itself once dismiss-keyguard opened it. The caller holds the phone's
    lock."""
    hm = device.kind == "harmonyos"
    _shell(device, "power-shell wakeup" if hm else "input keyevent 224")
    if not hm:
        _shell(device, "wm dismiss-keyguard")
    time.sleep(SETTLE)
    state = look(device)
    if state is None or not state.locked:
        return state
    w, h = _size(device)  # the swipe up from the bottom middle (measured)
    x, y1, y2 = w // 2, h * 9 // 10, h // 3
    for n in range(SWIPES):
        if n and state.pin:
            break
        _shell(device, f"uitest uiInput swipe {x} {y1} {x} {y2} 3000" if hm else f"input swipe {x} {y1} {x} {y2} 300")
        for _ in range(LOOKS):
            time.sleep(SETTLE)
            if (state := look(device)) is None or not state.locked:
                return state
    return state


def unlocked(device: Device) -> None:
    """The user says the phone is unlocked ("It's unlocked: go on"): a lock that can't be read counts as open now."""
    _held.discard((device.kind, device.serial))


def taps_blocked(device: Device) -> bool:
    """An Android phone refuses harmonify's taps (a maker's switch): an unknown key, which changes nothing on the
    screen, is refused naming INJECT_EVENTS. HarmonyOS: never (developer mode allows them)."""
    if device.kind != "android":
        return False
    out = _shell(device, "input keyevent 0")
    return out is not None and "INJECT_EVENTS" in out


def maker(device: Device) -> str:
    """The maker text's key for an Android phone: xiaomi, oppo, vivo, else other."""
    out = (_shell(device, "getprop ro.product.manufacturer; getprop ro.product.brand") or "").lower()
    return next((key for word, key in MAKERS.items() if re.search(rf"\b{word}\b", out)), "other")


def abis(device: Device) -> list[str]:
    """An Android device's ABIs, the one it prefers first (`ro.product.cpu.abilist`); [] when they can't be read."""
    return [a for a in (_shell(device, "getprop ro.product.cpu.abilist") or "").strip().split(",") if a]


def check(device: Device, *, lock: Path, stop: object = None, wait: float = LOCK_WAIT) -> Finding:
    """Looks, and fixes what harmonify can: a dark or locked screen is woken and unlocked under the phone's lock (never
    between two steps of an agent's gesture). `stop`: an Event that makes a lock wait give up. One function for the
    poll, the round start and the agent's request."""
    state = look(device)
    if state is None:
        return "missing"
    held = (device.kind, device.serial)
    if state.locked is False:
        _held.discard(held)
    elif state.locked is None and held in _held:  # still the lock found before: never woken or dismissed again
        return "locked"
    found: Finding = "fine"
    if not state.on or state.locked:  # a lit screen whose lock can't be read is left alone: a swipe would move the app
        try:
            with locks.lock(lock, "wake and unlock", wait=wait, stop=stop):  # type: ignore[arg-type]
                state = wake_unlock(device)
        except SystemExit:  # BUSY or stopping: looked at again next time
            return "fine"
        if state is None:
            return "missing"
        if state.locked:
            LOG.info(f"{device.kind} phone {device.serial} is still locked after the unlock try: a PIN")
            return "pin"
        if state.locked is None:  # woken from dark, lock unreadable: never called unlocked, the user unlocks it
            LOG.info(f"{device.kind} phone {device.serial}: woke it; its lock can't be read, so the user unlocks it")
            _held.add(held)
            return "locked"
        LOG.info(f"{device.kind} phone {device.serial}: woke and unlocked it")
        reapply(device)  # the lock screen dropped HarmonyOS's override
        found = "woke"
    return "taps_blocked" if taps_blocked(device) else found


def parse_updated(kind: str, text: str) -> str:
    """The phone's own last update time of an app, from `bm dump -n <bundle>` (HarmonyOS: updateTime, ms) or
    `dumpsys package <app>` (Android: the first lastUpdateTime, the installed package's); "" when it isn't there."""
    found = re.search(r'"updateTime":\s*(\d+)', text) if kind == "harmonyos" else \
        re.search(r"^\s*lastUpdateTime=(.+?)\s*$", text, re.M)
    return found[1] if found else ""


def app_updated(device: Device, app: str) -> str:
    """`app`'s update time on the phone; "" when it can't be read (the index then counts the app as harmonify's)."""
    if not re.fullmatch(r"[A-Za-z0-9_.]+", app):  # one shell line on the phone: a plain app ID only
        return ""
    out = _shell(device, f"bm dump -n {app}" if device.kind == "harmonyos" else f"dumpsys package {app}")
    return parse_updated(device.kind, out or "")


SCREEN = {"harmonyos": "screen_off_override", "android": "stay_on_while_plugged_in"}  # each phone's screen entry


def _valid(e: object) -> bool:
    """An entry harmonify wrote: never a value it would type into a phone's shell unchecked, nor a setting the agent
    may not change."""
    if not isinstance(e, dict) or not isinstance(e.get("serial"), str) or not config.SERIAL.fullmatch(e["serial"]):
        return False
    if e.get("kind") == "harmonyos":
        return e.get("setting") in ("screen_off_override", ROTATION)
    if e.get("kind") != "android" or not isinstance(e.get("before"), str) or not isinstance(e.get("setting"), str):
        return False
    if e["setting"] == SCREEN["android"]:
        return bool(BEFORE.fullmatch(e["before"]))
    if LEGACY.fullmatch(e["setting"]):  # an older harmonify let the agent change it: still set back, never changed
        return e["before"] in ("0", "1")
    return refused(e["setting"], e["before"]) is None


def _key(device: Device) -> tuple[str, str]:
    """A device's (kind, serial) in the file; harmonify's emulator is "emulator", whatever port it has."""
    return device.kind, "emulator" if device.ours else device.serial


def entries() -> list[dict]:
    """The changes not set back yet; [] when the file is missing or can't be read."""
    try:
        data = config._load(config.config_path() / FILE)
    except config.ConfigError as e:
        LOG.warning(f"{FILE} can't be read: {e}")
        return []
    raw = data.get("phones")
    return [e for e in raw if _valid(e)] if isinstance(raw, list) else []


def _entry(device: Device, setting: str) -> dict | None:
    return next((e for e in entries() if (e["kind"], e["serial"], e["setting"]) == (*_key(device), setting)), None)


def _change(device: Device, setting: str, entry: dict | None, *, first: bool = False) -> None:
    """Writes `entry` for `device`'s `setting` (None: forgets it), locked and atomic. `first`: only when no valid
    entry for it is there, decided under the file's lock (an earlier read that failed quietly never overwrites the
    value recorded first)."""
    def change(data: dict[str, object]) -> None:
        old = data.get("phones") if isinstance(data.get("phones"), list) else []

        def same(e: object) -> bool:
            return isinstance(e, dict) and (e.get("kind"), e.get("serial"), e.get("setting")) == (*_key(device), setting)

        if first and any(same(e) and _valid(e) for e in old):  # type: ignore[union-attr]
            return
        data["phones"] = [e for e in old if not same(e)] + ([entry] if entry else [])  # type: ignore[union-attr]

    config.update_file(FILE, change)


def _apply(device: Device) -> bool:
    if device.kind == "harmonyos":
        out = _shell(device, f"power-shell timeout -o {STAY_MS}")
        return out is not None and f"to {STAY_MS}" in out and "failed" not in out
    return _shell(device, f"settings put global stay_on_while_plugged_in {STAY_ON}") is not None


def stay_awake(device: Device) -> bool:
    """Keeps the screen on; True when it is now. The entry is written first, and an existing one keeps its `before`:
    a second call only applies the change again. A phone that doesn't answer is left alone, with no entry."""
    if not device.ours:
        try:
            if _entry(device, SCREEN[device.kind]) is None:
                if device.kind == "harmonyos":  # an override, not a stored setting: nothing to read first
                    if look(device) is None:
                        return False
                    entry = {"kind": device.kind, "serial": device.serial, "setting": "screen_off_override"}
                else:
                    before = (_shell(device, "settings get global stay_on_while_plugged_in") or "").strip()
                    if not BEFORE.fullmatch(before):
                        return False
                    entry = {"kind": device.kind, "serial": device.serial, "setting": "stay_on_while_plugged_in",
                             "before": before}
                _change(device, SCREEN[device.kind], entry, first=True)
        except (OSError, config.ConfigError, SystemExit) as e:  # a settings folder that can't be written: never on
            LOG.warning(f"keeping the screen of {device.serial} on wasn't recorded: {e}")
            return False
    on = _apply(device)
    LOG.info(f"{device.kind} phone {device.serial}: screen kept on" + ("" if on else " FAILED"))
    return on


def reapply(device: Device) -> None:
    """The change again, for a phone harmonify keeps on (its emulator, or one with an entry)."""
    if device.ours or _entry(device, SCREEN[device.kind]) is not None:
        _apply(device)


def _restore(device: Device, e: dict) -> bool:
    if device.kind == "harmonyos" and e["setting"] == ROTATION:
        out = _shell(device, f"{DMS} '-motion,0'; {DMS} '-rotationlock,1'")
        return out is not None and "[Fail]" not in out
    if device.kind == "harmonyos":
        return "Restore screen off time" in (_shell(device, "power-shell timeout -r") or "")
    setting = "global/" + SCREEN["android"] if e["setting"] == SCREEN["android"] else e["setting"]
    _write(device, setting, e["before"])
    return _read_after(device, setting, e["before"]) == e["before"]


def restore_all(connected: Iterable[Device], settings: Container[str] | None = None) -> tuple[list[dict], list[dict]]:
    """Sets back every recorded change whose phone is in `connected` (ready ones), the last one first (a setting the
    agent changed twice two ways, e.g. night and secure ui_night_mode, ends at its first value), forgetting each entry
    once its restore worked. `settings`: only those (the others aren't looked at). Returns (set back, still
    recorded)."""
    ready = {_key(d): d for d in connected if d.ready}
    done, left = [], []
    for e in reversed(entries()):
        if settings is not None and e["setting"] not in settings:
            continue
        d = ready.get((e["kind"], e["serial"]))
        try:
            if d is not None and _restore(d, e):
                _change(d, e["setting"], None)
                done.append(e)
                LOG.info(f"{e['kind']} phone {e['serial']}: {e['setting']} set back")
                continue
        except (OSError, config.ConfigError, SystemExit) as err:
            LOG.warning(f"setting back {e['setting']} of {e['serial']} wasn't recorded: {err}")
        left.append(e)
    return done, left


NAMESPACES = ("system", "secure", "global")  # `settings put`'s; a setting is "<namespace>/<key>", or one of FORMS
FORMS = ("night", "density", "wifi", "data")  # cmd uimode night, wm density, svc wifi, svc data
RADIOS = ("wifi", "data")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
VALUE = re.compile(r"(?!--)[A-Za-z0-9._:/,+@-]{1,200}")  # typed into the phone's shell: refused unless plain
NIGHT = re.compile(r"[a-z_]{1,24}")  # cmd uimode night's words (yes, no, auto; custom ones on newer Android)
DENSITY = re.compile(r"reset|[1-9]\d{1,3}")
# an adb serial of a device reached over the network (adb connect's host:port, wireless debugging's mDNS name):
# Wi-Fi or mobile data off could cut harmonify's connection to it
NETWORK_SERIAL = re.compile(r".*:\d+|.*\._adb-tls-connect\._tcp\.?")
LEGACY = re.compile(r"global/mobile_data\d*", re.I)  # refused, but an older harmonify's entries may remain
RADIO_WAIT = 5  # seconds a Wi-Fi or data change may take to show in the phone's own state
# the agent's own values: a change never set back (a phone gone for good) leaves the screen readable
DPI, FONT_SCALE = (120, 800), (0.5, 3.0)
# refused keys (the whole key, any case), by why (goal.md's "never" list): only what can cut the computer's
# connection, weaken the phone's security, change how input reaches it, or what harmonify manages itself; every other
# setting stays open to the agent (and is set back when the run ends)
REFUSED = {k: re.compile(v, re.I) for k, v in {
    "it can cut the computer's USB connection or debugging": r"adb_.*|usb_.*|development_settings_enabled",
    "it turns airplane mode on or off": r"airplane_mode.*",
    "it can make the phone drop its Wi-Fi network (captive portal checks)": r"captive_portal.*",
    "it changes only a stored value, not the radio: use hmfy src-setting wifi on|off or hmfy src-setting data on|off":
        r"wifi_on|mobile_data\d*",
    "it changes the lock screen, a password, PIN or fingerprint, or trust agents":
        r".*(?<![cb])lock.*|.*keyguard.*|.*password.*|.*passcode.*|(.*[_.])?pin([_.].*)?|.*trust.*|.*biometric.*|"
        r".*fingerprint.*|.*face_unlock.*",
    "it turns on accessibility services, touch exploration or an assistant, which change how taps and swipes work "
    "or read what is on the screen":
        r"accessibility_enabled|enabled_accessibility_services|touch_exploration.*|"
        r"accessibility_(shortcut|button|display_magnification).*|voice_interaction_service|assistant|"
        r"voice_recognition_service",
    "it changes the input method or autofill service, which change how typing reaches the phone":
        r".*input_method.*|autofill_service|credential_service.*",
    "it allows apps from unknown sources or turns off package verification":
        r"install_non_market_apps|.*unknown_source.*|.*verif.*",
    "it changes the proxy, the DNS server or a VPN for the whole phone":
        r".*proxy.*|private_dns.*|default_dns_server|.*vpn.*",
    "it marks the phone as not set up": r"device_provisioned|.*user_setup_complete",
    "it gives an app notification listener or policy access": r"enabled_notification_.*",
    "it changes the default payment app": r"nfc_payment.*",
    "it can cost money abroad (data roaming)": r".*roaming.*",
    "harmonify manages it": r"stay_on_while_plugged_in|screen_off_timeout",
}.items()}


def refused(setting: str, value: str) -> str | None:
    """Why `value` for `setting` is refused (a one-line reason for the agent), or None when it may be typed into the
    phone's shell."""
    if setting == "night":
        return None if NIGHT.fullmatch(value) else f"night takes yes, no or auto, not {value[:40]!r}"
    if setting == "density":
        return None if DENSITY.fullmatch(value) else f"density takes a number (dpi) or reset, not {value[:40]!r}"
    if setting in RADIOS:
        return None if value in ("on", "off") else f"{setting} takes on or off, not {value[:40]!r}"
    namespace, _, key = setting.partition("/")
    if namespace not in NAMESPACES:
        return f"the namespace is system, secure or global, not {namespace[:40]!r}"
    if not KEY.fullmatch(key):
        return f"{key[:60]!r} isn't a setting name (letters, digits, _ . - only)"
    if why := next((why for why, found in REFUSED.items() if found.fullmatch(key)), None):
        return f"{key} can't be changed: {why}"
    if not VALUE.fullmatch(value):
        return f"{value[:60]!r} can't be typed safely (letters, digits and . _ : / , + @ - only)"
    return None


def parse_wifi(text: str) -> str | None:
    """Wi-Fi's own state from `dumpsys wifi`'s "Wi-Fi is enabled" line: on, off, a passing state (enabling,
    disabling, unknown), or None without the line."""
    found = re.search(r"^Wi-Fi is (\w+)", text, re.I | re.M)
    return None if found is None else {"enabled": "on", "disabled": "off"}.get(found[1].lower(), found[1].lower())


def parse_data(text: str) -> str | None:
    """Mobile data's switch from `settings list global`, as telephony itself keeps it after `svc data`: the default
    data SIM's mobile_data<subId> (multi_sim_data_call), else mobile_data; on, off, or None without it."""
    values = dict(line.partition("=")[::2] for line in text.splitlines() if "=" in line)
    sub = values.get("multi_sim_data_call", "").strip()
    raw = values.get(f"mobile_data{sub}") if sub.isdigit() else None
    raw = (raw if raw is not None else values.get("mobile_data", "")).strip()
    return {"1": "on", "0": "off"}.get(raw)


def _read(device: Device, setting: str) -> str | None:
    """`setting` now ("null": unset; density "reset": the phone's own); None when the phone didn't answer."""
    if setting == "night":
        found = re.search(r"Night mode: (\w+)", _shell(device, "cmd uimode night") or "")
        return found[1] if found else None
    if setting == "wifi":
        out = _shell(device, 'dumpsys wifi | grep -i "^Wi-Fi is "')
        return None if out is None else parse_wifi(out)
    if setting == "data":
        out = _shell(device, "settings list global")
        return None if out is None else parse_data(out)
    if setting == "density":
        out = _shell(device, "wm density") or ""
        if not re.search(r"Physical density: \d+", out):
            return None
        return found[1] if (found := re.search(r"Override density: (\d+)", out)) else "reset"
    namespace, _, key = setting.partition("/")
    out = _shell(device, f"settings get {namespace} {shlex.quote(key)}")
    return None if out is None else out.strip()


def _write(device: Device, setting: str, value: str) -> str:
    """Sets `setting` to a checked `value` ("null": deleted); the tool's output."""
    if setting == "night":
        command = f"cmd uimode night {shlex.quote(value)}"
    elif setting == "density":
        command = f"wm density {shlex.quote(value)}"
    elif setting in RADIOS:
        command = f"svc {setting} {'enable' if value == 'on' else 'disable'}"
    else:
        namespace, _, key = setting.partition("/")
        command = f"settings delete {namespace} {shlex.quote(key)}" if value == "null" else \
            f"settings put {namespace} {shlex.quote(key)} {shlex.quote(value)}"
    return _shell(device, command) or ""


def _read_after(device: Device, setting: str, value: str) -> str | None:
    """`setting` read back after it was set to `value`; Wi-Fi and data are read again for up to RADIO_WAIT seconds
    while they still differ (the radio turns on or off after the command returns)."""
    now = _read(device, setting)
    for _ in range(RADIO_WAIT if setting in RADIOS else 0):
        if now == value:
            break
        time.sleep(1)
        now = _read(device, setting)
    return now


def out_of_range(setting: str, value: str) -> str | None:
    """Why the agent's `value` is outside the range that keeps the screen readable, or None (refused() checked it)."""
    if setting == "density" and value != "reset" and not DPI[0] <= int(value) <= DPI[1]:
        return f"density {value} is outside {DPI[0]}-{DPI[1]} (dpi): the screen would be hard to use"
    if setting.lower() == "system/font_scale" and value != "null":
        try:
            scale = float(value)
        except ValueError:
            return f"font_scale takes a number, not {value[:40]!r}"
        if not FONT_SCALE[0] <= scale <= FONT_SCALE[1]:
            return f"font_scale {value} is outside {FONT_SCALE[0]}-{FONT_SCALE[1]}: the text would be hard to read"
    if re.fullmatch(r"global/(animator_duration|transition_animation|window_animation)_scale", setting.lower()):
        try:
            ok = 0 <= float(value) <= 10
        except ValueError:
            return f"{key_name(setting)} takes a number, not {value[:40]!r}"
        if not ok:
            return f"{key_name(setting)} {value} is outside 0-10"
    return None


def key_name(setting: str) -> str:
    return setting.partition("/")[2].lower()


def change(device: Device, setting: str, value: str) -> tuple[bool, str]:
    """The agent's change of `setting` on the Android device (the caller holds its lock): refused, or recorded with
    its value before the run's first change of it, then made. Returns whether it was made, and what to print (the
    value read back after the change)."""
    if why := refused(setting, value) or out_of_range(setting, value):
        return False, f"refused: {why}"
    if setting in RADIOS and NETWORK_SERIAL.fullmatch(device.serial):
        return False, (f"refused: the computer reaches this Android device over the network ({device.serial}), so "
                       f"turning Wi-Fi or mobile data on or off could cut harmonify's connection to it")
    try:
        if _entry(device, setting) is None:
            before = _read(device, setting)
            if before is None:
                return False, "not changed: its current value couldn't be read from the Android device"
            if refused(setting, before) is not None:
                return False, f"not changed: its current value ({before[:80]!r}) couldn't be set back safely"
            _change(device, setting, {"kind": "android", "serial": _key(device)[1], "setting": setting,
                                      "before": before}, first=True)
    except (OSError, config.ConfigError, SystemExit) as e:
        return False, f"not changed: harmonify couldn't record its current value to set it back later ({e})"
    out = _write(device, setting, value).strip()
    now = _read_after(device, setting, value)
    shown = f"{setting.replace('/', ' ')} = {now if now is not None else '(no answer)'}"
    if now is not None and now != value:  # some makers' phones ignore a command (Huawei's dark mode on Android 10)
        shown += "\nthe phone kept its own value: change this one in the Settings app (hmfy src-launch com.android.settings)"
    return True, shown if now == value or not out else f"{shown}\n{out[:500]}"


def parse_rotation(text: str) -> int | None:
    """The first screen's `Rotation: <n>` of the display manager's dump (not ScreenRotation, not key-event lines)."""
    m = re.search(r"^\s*Rotation:\s*(\d+)", text, re.M)
    return int(m[1]) if m else None


def rotation_matches(asked: int, got: int) -> bool:
    return got in (1, 3) if asked in (1, 3) else got == 0


def rotate(device: Device, n: int) -> tuple[bool, str]:
    """Turns the HarmonyOS screen to `n` (0, 1 or 3; the caller holds the phone's lock): recorded first, so the run's
    end sets it upright and locked. Returns whether the phone answered, and what to print."""
    try:
        _change(device, ROTATION, {"kind": "harmonyos", "serial": _key(device)[1], "setting": ROTATION}, first=True)
    except (OSError, config.ConfigError, SystemExit) as e:
        return False, f"not changed: harmonify couldn't record the change to set it back later ({e})"
    _shell(device, f"{DMS} '-rotationlock,0'; {DMS} '-motion,{n}'")
    got = None
    deadline = time.monotonic() + 3
    while True:
        read = parse_rotation(_shell(device, f"{DMS} '-a'") or "")
        if read is not None:
            got = read
            if rotation_matches(n, got):
                return True, f"screen rotation = {got}"
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if got is None:
        return False, "no answer from the HarmonyOS phone: its screen rotation couldn't be read"
    return True, (f"the screen stayed at rotation {got}: the window on screen doesn't follow the phone's turning (on a "
                  f"real phone it wouldn't rotate either). If the original rotates, that is a difference.")


PLAIN = re.compile(r"[A-Za-z0-9_.]+")  # an app ID or a permission name typed into the phone's shell: plain words only
PROBE = "ping -c 1 -w 5 223.5.5.5"  # AliDNS, a public address that answers ping in China too (not tried from a phone)


class Grants(NamedTuple):
    token: str  # HarmonyOS: the app's access token ID (atm perm takes it, not the bundle name); Android: ""
    granted: dict[str, bool]  # permission -> granted


def _under(lines: list[str], head: str) -> list[str] | None:
    """The lines indented deeper than the first line starting with `head` (after its indent), up to the first one
    that isn't (a blank line ends them too); None without such a line."""
    for i, line in enumerate(lines):
        if line.lstrip().startswith(head):
            depth, out = len(line) - len(line.lstrip()), []
            for after in lines[i + 1:]:
                if not after.strip() or len(after) - len(after.lstrip()) <= depth:
                    break
                out.append(after)
            return out
    return None


def parse_android_grants(text: str, package: str) -> Grants | None:
    """`package`'s runtime permissions for user 0 from `dumpsys package <package>`, each granted or not (install
    permissions are always granted; none requested: {}); None without that package's section and its User 0 line (not
    installed, another format) or with a permission line it can't read. Pinned by a dump captured on a real phone."""
    found = _under(text.splitlines(), f"Package [{package}] (")
    user = _under(found, "User 0:") if found is not None else None
    if user is None:
        return None
    granted = {}
    for line in _under(user, "runtime permissions:") or []:
        if not (m := re.fullmatch(r"\s*([A-Za-z0-9_.]+): granted=(true|false)\b.*", line)):
            return None
        granted[m[1]] = m[2] == "true"
    return Grants("", granted)


def parse_harmonyos_grants(text: str, bundle: str) -> Grants | None:
    """`bundle`'s access token ID and permissions from `atm dump -t -b <bundle>`: each "permissionName" with the first
    "grantStatus" after it, 0 granted, -1 not, read from the block of `bundle`'s token ID only. Written from the atm
    tool's source, so it reads strictly: no block or two for `bundle` (a second user such as Private Space, an app
    clone: which one is tested can't be told), or a status other than 0 and -1, is None."""
    blocks = [b for b in re.split(r'(?="tokenID")', text)[1:]
              if re.search(rf'"bundleName":\s*"{re.escape(bundle)}"', b)]
    if len(blocks) != 1 or not (token := re.match(r'"tokenID":\s*(\d+)', blocks[0])):
        return None
    granted = {}
    for name, rest in re.findall(r'"permissionName":\s*"([^"]*)"(.*?)(?="permissionName"|\Z)', blocks[0], re.S):
        status = re.search(r'"grantStatus":\s*\[?\s*(-?\d+)', rest)
        if not PLAIN.fullmatch(name) or status is None or status[1] not in ("0", "-1"):
            return None
        granted[name] = status[1] == "0"
    return Grants(token[1], granted)


def grants(device: Device, app: str) -> Grants | None:
    """`app`'s permissions on the phone now; None when they can't be read (logged, with the start of what the phone
    said; an app not on the phone yet, e.g. before its first install, only as a note)."""
    return _read_grants(device, app)[1]


def _read_grants(device: Device, app: str) -> tuple[str | None, Grants | None]:
    """What the phone said (None: it didn't answer) and grants'."""
    hm = device.kind == "harmonyos"
    out = _shell(device, f"atm dump -t -b {app}" if hm else f"dumpsys package {app}") if PLAIN.fullmatch(app) else None
    got = None if out is None else (parse_harmonyos_grants if hm else parse_android_grants)(out, app)
    if got is None and out is not None and (f'"{app}"' if hm else f"Package [{app}]") not in out:
        LOG.info(f"{device.kind} phone {device.serial}: {app} isn't on the phone: no permissions to read")
    elif got is None:
        LOG.warning(f"{device.kind} phone {device.serial}: the permissions of {app} can't be read"
                    + (f":\n{out[:500]}" if out else ""))
    return out, got


def set_back_grants(device: Device, app: str, before: Grants) -> list[str] | None:
    """`app`'s permissions back as `before` read them: each one turned off since is granted again (Android pm grant,
    HarmonyOS atm perm -g; a phone may refuse either). One allowed since stays allowed, on both phones. Each one set
    back is logged. Returns those still off when read again; [] when there is nothing to set back: the app's access
    token ID isn't `before`'s (installed again since, its permissions reset: a warning), or the phone answered but
    the app's permissions can't be read (it is gone, or another format); None when the phone didn't answer (a later
    try may)."""
    out, now = _read_grants(device, app)
    if now is None:
        return None if out is None else []
    if now.token != before.token:
        LOG.warning(f"{device.kind} phone {device.serial}: {app} was installed again since its permissions were read: "
                    "none is set back")
        return []
    off = [p for p, g in before.granted.items() if g and now.granted.get(p) is False]
    for p in off:
        _shell(device, f"atm perm -g -i {now.token} -p {p}" if device.kind == "harmonyos" else f"pm grant {app} {p}")
    after = grants(device, app) if off else now
    left = sorted(p for p in off if after is None or after.granted.get(p) is not True)
    for p in sorted(set(off) - set(left)):
        LOG.info(f"{device.kind} phone {device.serial}: {p} of {app} granted again")
    return left


def keep_grants(device: Device, app: str, got: Grants | None) -> None:
    """`got`, the round's reading of `app`'s permissions on `device`, recorded in FILE before the round (None:
    forgotten, once round_end set them back), so a round whose end never ran (a crash, a kill, a busy lock) is set back
    from it later. Never raises: a file that can't be written is a warning."""
    key = _key(device)

    def change(data: dict[str, object]) -> None:
        old = data.get("grants") if isinstance(data.get("grants"), list) else []
        others = [e for e in old  # type: ignore[union-attr]
                  if not (isinstance(e, dict) and (e.get("kind"), e.get("serial")) == key)]
        data["grants"] = others + ([{"kind": key[0], "serial": key[1], "app": app, "token": got.token,
                                     "granted": got.granted}] if got else [])

    try:
        config.update_file(FILE, change)
    except (OSError, config.ConfigError, SystemExit) as e:
        LOG.warning(f"the permissions of {app} on {device.serial} weren't recorded: {e}")


def kept_grants(device: Device) -> tuple[str, Grants] | None:
    """The reading keep_grants recorded for `device` and not forgotten yet, as (app, permissions); None without one
    (or with one harmonify wouldn't type into a phone's shell)."""
    try:
        raw = config._load(config.config_path() / FILE).get("grants")
    except config.ConfigError as e:
        LOG.warning(f"{FILE} can't be read: {e}")
        return None
    for e in raw if isinstance(raw, list) else []:
        if isinstance(e, dict) and (e.get("kind"), e.get("serial")) == _key(device) and isinstance(e.get("app"), str) \
                and PLAIN.fullmatch(e["app"]) and isinstance(e.get("token"), str) and re.fullmatch(r"\d*", e["token"]) \
                and isinstance(e.get("granted"), dict) \
                and all(PLAIN.fullmatch(p) and isinstance(g, bool) for p, g in e["granted"].items()):
            return e["app"], Grants(e["token"], e["granted"])
    return None


def parse_ping(text: str) -> bool | None:
    """Whether `ping` reached its host: a reply is True, none ("0 received") or no route False, anything else (no ping
    on the phone, not allowed) None. No HarmonyOS phone's ping was captured yet: written from the summary line toybox
    and busybox print."""
    if found := re.search(r"\b\d+ packets transmitted, (\d+) (?:packets )?received", text):
        return found[1] != "0"
    return False if "Network is unreachable" in text else None


def online(device: Device) -> bool | None:
    """Whether the phone reaches the internet (PROBE); None when it can't tell."""
    out = _shell(device, PROBE)
    return None if out is None else parse_ping(out)


CLEAR = {"harmonyos": ("bm clean -n {app} -d", "clean bundle data files successfully"),  # the bm tool's docs
         "android": ("pm clear {app}", "Success")}  # adb's package manager: deletes all data of the package


def clear(device: Device, app: str) -> tuple[bool, str]:
    """Clears `app`'s data on the phone (the app stays installed): ok, and the tool's last words."""
    if not re.fullmatch(r"[A-Za-z0-9_.]+", app):  # one shell line on the phone: a plain app ID only
        return False, "not an app ID"
    command, ok = CLEAR[device.kind]
    out = _shell(device, command.format(app=app))
    if out is None:
        return False, "the phone didn't answer"
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return any(line.rstrip(".") == ok for line in lines), (lines or [""])[-1][:200]
