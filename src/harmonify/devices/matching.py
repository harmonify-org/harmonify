"""Which connected phone a migration uses. harmonify uses a phone only after the user has confirmed it once as a
migration phone (config.json's migration_phones, read by config.phones()): anything on it may reach the AI.
harmonify's own Android emulator needs no confirmation; any other emulator is confirmed like a phone."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import Literal, TypeVar

from harmonify import config, terminal
from harmonify.android import apk
from harmonify.agent.hmfy import settings
from harmonify.devices import choice, emulator, servers
from harmonify.messages import Key, printable, t
from harmonify.migration import log

Kind = Literal["harmonyos", "android"]
READY = {"harmonyos": "connected", "android": "device"}  # hdc's and adb's state words for a usable device
MIN_API = 21
PACKAGE = re.compile(r"[A-Za-z0-9_.]+")  # an Android package name (app ID)
PM_DONE = "harmonify-pm-done"
UDID = re.compile(r"\b[0-9A-Fa-f]{64}\b")  # a device ID as `bm get --udid` prints it and debug profiles list it
TIMEOUT = 10
LOG = log.logger("devices")
_told: set[str] = set()  # phones whose unreadable API level is logged already (one run per process)
_udids: dict[str, str] = {}  # serial -> device ID, read once per phone while it stays listed


@dataclass(frozen=True)
class Device:
    kind: Kind
    serial: str
    state: str  # the tool's own word
    model: str = ""  # an emulator's is its AVD name
    api: int | None = None  # HarmonyOS only; None when unread
    udid: str = ""  # HarmonyOS only: the device ID a debug profile lists; "" when unread

    @property
    def ready(self) -> bool:
        return self.state.lower() == READY[self.kind]

    @property
    def ours(self) -> bool:
        """harmonify's own Android emulator."""
        return self.kind == "android" and self.serial.startswith("emulator-") and self.model == emulator.AVD


def output(argv: list[str], env: dict[str, str] | None = None) -> str:
    """`argv`'s output, through a temp file, not a pipe: should the server die just before and the listing start a new
    one, that server holds a file nobody waits on instead of a pipe the caller reads until it closes."""
    with tempfile.TemporaryFile() as out:
        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL, timeout=TIMEOUT,
                       env=env)
        out.seek(0)
        return out.read().decode(errors="replace")


def parse(kind: Kind, text: str) -> list[Device]:
    """The devices of `hdc list targets -v` or `adb devices [-l]` output, states as the tool words them."""
    if kind == "harmonyos":  # serial, (empty), connection, state, host, tab-separated; "[Empty]" when there is none
        return [Device(kind, f[0], f[3]) for line in text.splitlines() if len(f := line.split("\t")) >= 4]
    found = []
    for line in text.splitlines():  # a header and "* daemon ..." lines, then serial, state and (-l) key:value words
        if line.startswith(("List of devices", "*")):
            continue
        if "\t" in line:  # without -l: serial TAB state, the state whole ("no permissions (… udev rules …)")
            serial, _, state = line.partition("\t")
            found.append(Device(kind, serial.strip(), state.strip()))
        elif len(f := line.split()) >= 2:
            model = next((w.removeprefix("model:") for w in f[2:] if w.startswith("model:")), "")
            found.append(Device(kind, f[0], f[1], model))
    return found


class Listing(list):
    """A listing's devices; `ok` False when the listing itself failed (nothing is known, not "none connected")."""
    ok = True


def _param(serial: str, name: str) -> str:
    return output([*settings.hdc_cmd(), "-t", serial, "shell", "param", "get", name]).strip()


def udid(serial: str) -> str:
    """The HarmonyOS phone's device ID as it prints it (a profile must list it in the same case), read once per phone
    while it stays listed; "" when it can't be read."""
    if serial not in _udids:
        try:
            found = UDID.search(output([*settings.hdc_cmd(), "-t", serial, "shell", "bm", "get", "--udid"]))
        except (OSError, subprocess.TimeoutExpired, config.ConfigError):
            found = None
        if found is None:
            return ""  # read again next time: the phone may not be ready yet
        _udids[serial] = found[0]
    return _udids[serial]


def _harmonyos(d: Device, udids: bool = False) -> Device:
    """`d` with its API level, model and (`udids`) device ID. A phone whose shell doesn't answer gets none of them
    (not matched); the others are read on their own."""
    try:
        api = _param(d.serial, "const.ohos.apiversion")
        model = _param(d.serial, "const.product.model") if api.isdecimal() else ""
    except (OSError, subprocess.TimeoutExpired):
        api, model = "", ""
    if not api.isdecimal() and d.serial not in _told:  # not matched: API 21 or newer can't be shown
        _told.add(d.serial)  # once per phone per run: the poll lists every 10 s
        LOG.warning(f"HarmonyOS phone {d.serial}: API level unreadable ({api[:80]!r}), not used")
    return replace(d, model=model, api=int(api) if api.isdecimal() else None,
                   udid=udid(d.serial) if api.isdecimal() and udids else "")


def listed(kind: Kind, details: bool = True, udids: bool = False) -> Listing:
    """The connected devices of `kind` in every state; with `details`, model and API are read for the ready ones
    (the poll only needs states), and with `udids` the device IDs too (only while a signing profile is checked: `bm`
    can be slow). A listing that fails (the tools or the Android SDK not found included) lists none, with `ok` False:
    the caller asks or polls again."""
    try:
        if kind == "harmonyos":
            found = parse(kind, output([*settings.hdc_cmd(), "list", "targets", "-v"]))
            for serial in _udids.keys() - {d.serial for d in found}:  # unplugged: read again when it's back
                del _udids[serial]
            return Listing(_harmonyos(d, udids) if d.ready and details else d for d in found)
        found = parse(kind, output([str(adb := settings.adb_path()), "devices", "-l"],
                                   os.environ | servers.adb_env(adb)))
        return Listing(replace(d, model=emulator._avd_name(d.serial))
                       if details and d.ready and d.serial.startswith("emulator-") else d for d in found)
    except (OSError, subprocess.TimeoutExpired, config.ConfigError):  # no tools or SDK: nothing listed
        failed = Listing()
        failed.ok = False
        return failed


def has_app(serial: str, app_id: str) -> bool | None:
    """Whether the Android device `serial` has `app_id` installed (pm path names its APK); None when it can't say (no
    answer from the device, no tools). adb runs the words after `shell` as one command line on the device: an ID that
    isn't a plain package name never reaches it."""
    if not PACKAGE.fullmatch(app_id):
        return None
    try:  # the marker tells "pm ran and named nothing" from "the device never ran it" (adb's errors go to stderr)
        out = output([str(adb := settings.adb_path()), "-s", serial, "shell", f"pm path {app_id}; echo {PM_DONE}"],
                     os.environ | servers.adb_env(adb))
    except (OSError, subprocess.TimeoutExpired, config.ConfigError):  # no tools or SDK
        return None
    lines = [line.strip() for line in out.splitlines()]
    return any(line.startswith("package:") for line in lines) if PM_DONE in lines else None


def has_trace(serial: str, app_id: str) -> bool | None:
    """Whether the Android device's package manager knows `app_id` at all: installed, or uninstalled with its data
    kept (`pm list packages -u`: "keep app data", `adb uninstall -k`), whose data an install of the same signature
    brings back. None when it can't say. Like has_app, a plain package name only."""
    if not PACKAGE.fullmatch(app_id):
        return None
    try:
        out = output([str(adb := settings.adb_path()), "-s", serial, "shell",
                      f"pm list packages -u {app_id}; echo {PM_DONE}"], os.environ | servers.adb_env(adb))
    except (OSError, subprocess.TimeoutExpired, config.ConfigError):  # no tools or SDK
        return None
    lines = [line.strip() for line in out.splitlines()]
    return f"package:{app_id}" in lines if PM_DONE in lines else None


FACTS_DONE = "harmonify-facts-done"


@dataclass(frozen=True)
class Facts:
    """What an Android device offers an app (gaps checks an app's apk.Needs against it)."""
    api: int | None  # ro.build.version.sdk; None unread
    abis: tuple[str, ...]  # ro.product.cpu.abilist, the preferred first
    features: frozenset[str]  # pm list features
    play_store: bool  # the Play Store (com.android.vending) is installed


def facts(serial: str) -> Facts | None:
    """The Android device's Facts, read in one shell command (each part read-only); None when it doesn't answer."""
    try:
        out = output([str(adb := settings.adb_path()), "-s", serial, "shell",
                      "getprop ro.build.version.sdk; getprop ro.product.cpu.abilist; pm list features; "
                      f"pm path com.android.vending; echo {FACTS_DONE}"], os.environ | servers.adb_env(adb))
    except (OSError, subprocess.TimeoutExpired, config.ConfigError):
        return None
    lines = [line.strip() for line in out.splitlines()]
    if FACTS_DONE not in lines or len(lines) < 3:
        return None
    return Facts(int(lines[0]) if lines[0].isdecimal() else None, tuple(a for a in lines[1].split(",") if a),
                 frozenset(x[len("feature:"):].split("=")[0] for x in lines if x.startswith("feature:")),
                 any(x.startswith("package:") for x in lines))


def blockers(needs: apk.Needs, f: Facts) -> list[str]:
    """What stops the app from installing or starting on the device, each in a few words; [] when it can. An unread
    fact is no blocker: the install says."""
    out = []
    if f.api is not None and f.api < needs.min_sdk:
        out.append(f"Android API {needs.min_sdk} or newer (it has API {f.api})")
    if needs.abis and f.abis and not needs.abis & set(f.abis):
        out.append(f"a processor for its native code ({', '.join(sorted(needs.abis))}; it runs {', '.join(f.abis)})")
    return out


def gaps(needs: apk.Needs, f: Facts) -> list[str]:
    """blockers() first, then what the app may use that the device lacks (a required feature, the Play Store): those
    only rank and mark the device, the app installs and its other features run. An unread fact is no gap."""
    out = blockers(needs, f)
    if f.features:
        out += [name for name in needs.features if name not in f.features]
    if needs.play_store and not f.play_store:
        out.append("the Play Store")
    return out


def _usable(d: Device, android_device: str, profile: Collection[str] | None = None) -> bool:
    """Ready, and the kind of device the migration uses: a phone on API 21 or newer (in the signing profile's device
    list `profile`, when given), a real Android phone or another emulator for a `phone` migration, harmonify's
    emulator for an `emulator` one. Confirmation aside."""
    if not d.ready:
        return False
    if d.kind == "harmonyos":
        return (d.api or 0) >= MIN_API and (profile is None or d.udid in profile)
    return d.ours == (android_device == "emulator")


def matching(kind: Kind, android_device: str = "phone", found: list[Device] | None = None,
             profile_udids: Collection[str] | None = None) -> list[Device]:
    """The devices a migration may use now, sorted by serial: usable and confirmed (harmonify's emulator needs no
    confirmation); a HarmonyOS phone also listed in the chosen signing profile (`profile_udids`; None: not checked).
    `found`: a listing already made."""
    ok = config.phones()[kind]
    return sorted((d for d in (listed(kind, udids=profile_udids is not None) if found is None else found)
                   if _usable(d, android_device, profile_udids) and (d.ours or d.serial in ok)), key=lambda d: d.serial)


def outside(found: list[Device], profile_udids: Collection[str] | None) -> list[Device]:
    """The confirmed HarmonyOS phones in `found` that would match but aren't in the signing profile, when none is
    in it: the run's phone-not-in-profile case, not "no phone". A phone whose device ID isn't read yet (still
    booting) isn't judged."""
    if profile_udids is None or matching("harmonyos", found=found, profile_udids=profile_udids):
        return []
    return [d for d in matching("harmonyos", found=found) if d.udid]


def confirm(device: Device) -> None:
    """Stores `device` as a confirmed migration phone, under the confirm question's current wording. Written by the
    running migrate through config's locked writer, never refused for the shared lock: that is this process's own."""
    def change(data: dict[str, object]) -> None:
        phones = config.wordings_in(data)
        phones[device.kind][device.serial] = config.PHONE_WORDING
        data["migration_phones"] = config.phones_out(phones)

    config.update(change)


def answered_again(device: Device, yes: bool | None) -> None:
    """The answer to the confirm question asked again (config.ask_again): yes stores `device` under today's wording, a
    no is kept so it isn't asked again under it; no answer changes nothing. Either way it stays confirmed."""
    if yes:
        confirm(device)
    elif yes is False:
        config.decline_again(device.kind, device.serial)


def confirm_why(kind: str, provider: str) -> str:
    """The text under the migration phone question; a HarmonyOS phone's also says that an app with the signing
    profile's bundle name there is replaced without asking."""
    return t("device.confirm_why_harmonyos" if kind == "harmonyos" else "device.confirm_why", provider=provider)


def confirm_warnings(kind: str, provider: str) -> list[str]:
    """The migration phone question's lines shown with it, never behind `?`: what reaches the AI, what gets deleted."""
    return [t("device.confirm_warn", provider=provider), t(f"device.confirm_warn.{kind}")]


def _kind(kind: Kind) -> Key:
    return Key(f"device.kind.{kind}")


Hook = Callable[[str], object] | None
T = TypeVar("T")
# runs one question: `question(hook)` calls a terminal widget; `timed` says whether it can answer itself
Ask = Callable[[Callable[[Hook], T], bool], T]


def _plain(question: Callable[[Hook], T], timed: bool) -> T:
    return question(None)


def pick(kind: Kind, android_device: str, found: list[Device], declined: set[str], ask: Ask = _plain,
         keep: str = "", provider: str = "Anthropic", profile_udids: Collection[str] | None = None,
         ask_again: bool = False, needs: apk.Needs | None = None, pick_title: str = "") -> Device | None:
    """The device to use from `found`: `keep` (the run's own phone, or the record's) when it matches; the one match;
    the timed pick among several, those that can run the app (`needs`) first; else a connected unconfirmed one the user
    confirms (no timeout; a "no" goes into `declined`). With `ask_again` (the run's start, never a pause: an unattended
    run would wait on it), a phone confirmed under an older wording is asked again. Profile misses are the caller's."""
    if getattr(found, "ok", True):  # a failed listing knows nothing about what was unplugged
        declined.intersection_update(d.serial for d in found)

    def asked(d: Device) -> bool | None:
        question = t("device.confirm", kind=_kind(kind), serial=d.serial, model=d.model or "?")
        why, warn = confirm_why(kind, provider), confirm_warnings(kind, provider)
        return ask(lambda hook: terminal.confirm(
            question, default=None, details=why, esc_cancels=False, hook=hook, warn=warn, yes=t("device.confirm_yes"),
            hint=t("device.confirm_hint"), done=t(_kind(kind)), answers=(printable(f"{d.serial} ({d.model or '?'})"), t("term.no"))),
            False)

    if ask_again and terminal.is_interactive():  # confirmed under an older wording: asked again, once; usable anyway
        for d in found:
            if _usable(d, android_device) and not d.ours and config.ask_again(kind, d.serial):
                answered_again(d, asked(d))
    ok = matching(kind, android_device, found, profile_udids)
    if kept := next((d for d in ok if d.serial == keep), None):
        return kept
    if len(ok) == 1:
        return ok[0]
    if ok:
        read = {d.serial: facts(d.serial) for d in ok} if needs is not None else {}

        def lacks(d: Device, check: Callable[[apk.Needs, Facts], list[str]] = gaps) -> list[str]:
            return check(needs, f) if needs is not None and (f := read.get(d.serial)) is not None else []

        # one that can't run the app after one that only lacks a feature or the store; by serial among equals
        ranked = choice.fitting_first(sorted(ok, key=lambda d: bool(lacks(d, blockers))), lacks)
        ok = [d for d, _ in ranked]
        options = [printable(f"{d.serial} ({d.model or '?'})") + (t("device.lacks", what=gone[0]) if gone else "")
                   for d, gone in ranked]
        return ok[ask(lambda hook: terminal.menu(pick_title or t("device.pick", kind=_kind(kind)), options, esc_cancels=False,
                                                 timeout=config.question_timeout(), hook=hook) or 0, True)]
    confirmed = config.phones()[kind]
    for d in found:
        if _usable(d, android_device) and not d.ours and d.serial not in confirmed and d.serial not in declined:
            if asked(d):
                confirm(d)
                if _usable(d, android_device, profile_udids):
                    return d
                continue
            declined.add(d.serial)
    return None


def start(kind: Kind, android_device: str, declined: set[str], keep: str = "", provider: str = "Anthropic",
          profile_udids: Callable[[], Collection[str] | None] = lambda: None,
          fix: Callable[[Device], object] | None = None, needs: apk.Needs | None = None) -> Device | None:
    """At migrate's start, before the live screen, while the user is there: `pick`, else the timed "check again or
    start anyway" question. None: start anyway, the run waits for a device. Not for an `emulator` migration's Android
    device: harmonify starts that one. `profile_udids`: the signing profile's device list now; confirmed phones
    connected but none in it ask "fix it now (`fix`, the updated-profile flow) or start anyway"."""
    while True:
        found = listed(kind, udids=profile_udids() is not None)
        if (d := pick(kind, android_device, found, declined, keep=keep, provider=provider,
                      profile_udids=profile_udids(), ask_again=True, needs=needs)) is not None:
            return d
        if fix is not None and (out := outside(found, profile_udids())):
            now, anyway = t("migrate.fix_or_start").split(" / ")
            if terminal.menu(t("migrate.phone_not_in_profile", serial=out[0].serial), [now, anyway], default=1,
                             esc_cancels=False, timeout=config.question_timeout(),
                             warn=[t("migrate.phone_not_in_profile.warn")], done=t(_kind(kind))) != 0:
                return None
            fix(out[0])
            continue
        for d in found:
            if d.ready and d.api is not None and d.api < MIN_API:
                print(t("device.old_api", serial=d.serial, api=d.api))
        if terminal.menu(t("device.none_ask", kind=_kind(kind)), [t("device.choice_check"), t("device.choice_start")],
                         default=1, esc_cancels=False, timeout=config.question_timeout(),
                         warn=[t("device.none_start")], done=t(_kind(kind))) == 1:
            return None
