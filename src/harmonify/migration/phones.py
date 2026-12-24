"""The devices one run uses: its HarmonyOS phone and, when the original app runs on a real Android phone (only with a
saved APK), that phone. One missing or not ready for GONE seconds ends the round as `paused`, and the run waits in a
pause until a matching device is there. A HarmonyOS phone matches only when its device ID is in the chosen signing
profile, and a signing problem waits in its own pause before the next round.

HARMONIFY_SERIAL and HARMONIFY_SOURCE_DEVICE in harmonify's own environment fix a device: never matched or polled."""

from __future__ import annotations

import contextlib
import secrets
import io
import os
import threading
import time
from collections.abc import Callable
from itertools import chain, repeat
from typing import TypeVar

from pathlib import Path

from harmonify import config, masking, messages, signing, terminal, toolchain
from harmonify.agent.hmfy import locks
from harmonify.agent.hmfy.settings import hm_lock, src_lock
from harmonify.ai import backend as ai
from harmonify.android import apk
from harmonify.devices import emulator, matching, phone_state, put_records, servers
from harmonify.devices.matching import Device, Hook, Kind
from harmonify.migration import hap_install, index, installs, layout, log, pause, records
from harmonify.migration.activity import State
from harmonify.migration.layout import Migration
from harmonify.messages import Key, t
from harmonify.system import files
from harmonify.toolchain import android_sdk
from harmonify.terminal import blocks

POLL = 10  # seconds between two listings while a round runs or a pause waits for a device
GONE = 180  # seconds a device may be missing or unauthorised during a round before the round ends
ANSWER = 3600  # seconds between two "still paused" log lines of a pause only an offer ends
LOOK_EVERY = 3  # listings between two looks at the screens while a round runs: every 30 s
TRY_GAPS = (30, 60, 120, 300)  # seconds: a blocked install's or a full phone's tries, then every 5 minutes
FILES_ONLY = frozenset(signing.Problem.__args__) - {  # type: ignore[attr-defined]
    "phone_not_in_profile", "profile_expired", "profile_missing", "other_bundle", "install_refused"}
LOG = log.logger("devices")
T = TypeVar("T")
# the next round's start message (the agent reads it: English) when a phone kept what the last round changed:
# Settings changes there only the AI can set back. {phone}: PHONE's
STILL_OFF = ("On the {phone}, the last round left these permissions of {app} off and harmonify couldn't turn them back "
             "on: {permissions}. Turn them back on in the Settings app first.")
PHONE = {"harmonyos": "HarmonyOS phone", "android": "Android device"}
OFFLINE = ("At the last round's end the HarmonyOS phone couldn't reach the internet: if Wi-Fi or mobile data was "
           "turned off for a check, turn it back on in the Settings app first.")


def android_kind(record: dict[str, object]) -> str:
    """Where this migration's original app runs, kept from its start; an older record without `run.android_device`:
    a serial in source_device is a phone, else the emulator."""
    run = record.get("run")
    kind = run.get("android_device") if isinstance(run, dict) else None
    if kind in config.ANDROID_DEVICES:
        return str(kind)
    saved = record.get("source_device")
    return "phone" if isinstance(saved, str) and saved not in ("", "emulator") else "emulator"


class _Log(io.StringIO):
    """The download's lines while a pause downloads: each goes to the log, and to `show` (the pause screen's one line
    saying what it is doing: downloading, waiting for another harmonify, a part ready)."""

    def __init__(self, show: Callable[[str], None]):
        super().__init__()
        self.show = show

    def write(self, text: str) -> int:
        if line := text.strip("\r\n"):
            LOG.info(line)
            self.show(line)
        return len(text)


class Phones:
    """The run's devices: `hm` (the HarmonyOS phone's serial) and `source` (where the original app runs: "emulator"
    or an adb serial); "" while none is there yet. `android`: the run matches and polls a real Android phone."""

    def __init__(self, hm: str, source: str, kind: str = "emulator", hm_fixed: bool = True, android: bool = False,
                 source_fixed: bool = True):
        self.hm, self.source, self.kind = hm, source, kind
        # fixed (the environment's, or none matched): never polled, its screen never looked at or changed
        self.hm_fixed, self.android, self.source_fixed = hm_fixed, android, source_fixed
        self.declined: dict[str, set[str]] = {"harmonyos": set(), "android": set()}  # the run's "no"s
        self.cant: set[str] = set()  # Android phones the original app can't run on, this run
        self.source_only = False  # the user chose to go on without the running app
        self.ios: object = None  # an iOS original's Simulator and WebDriverAgent (harmonify.ios.device.Device)
        # the original app is checked again on the Android device before the next round after any Android wait (the
        # same phone back may have lost it); `retry`: before a later round, after an install that failed on the
        # device's side. `failed`: phones that had one since the last Android wait (tried again only once)
        self.recheck = self.retry = False
        self.failed: set[str] = set()
        self.said: dict[str, list[str]] = {}  # phone -> the failure notices on the screen for it
        self.failed_download = ""  # the notice of the emulator's failed download in a pause, while it shows
        self.since: dict[str, float] = {}  # kind -> when its device was first seen missing (monotonic)
        self.missed: dict[str, int] = {}  # kind -> listings in a row that worked and didn't show its device ready
        self.ticks = 0
        self.m: Migration | None = None
        self.state: State | None = None
        # the run's signing files (migrate's steps 0 and 5); None: not checked here (a check's stand-in)
        self.sign: signing.Ready | None = None
        self.record: dict[str, object] = {}  # the record at the start, before the run lock
        self.asked: Device | None = None  # the phone a signing.phone pause is about
        # (phone, profile id) pairs where the phone refused the profile (9568423): out of that profile's device list
        # here, so matching doesn't take the phone again until the profile changes (a new file is a new id). Kept in
        # the record's `refused` too, read once per migration (_refusals), so a continued run remembers them
        self.refused: set[tuple[str, str]] = set()
        self.refused_from: Migration | None = None
        self.refuser = ""  # the phone that just refused: the phone wait's lost phone (said as still being read)
        self.last: list[Device] = []  # the last listing a pause's check made
        # the phones this run keeps awake, and those of them whose `phone-setting on` is recorded
        self.kept: set[tuple[str, str]] = set()
        self.logged: set[tuple[str, str]] = set()
        self.set_back_done = False
        # the end screen's: the stay-awake notice start_screens gave (stale once set back) and set_back's lines
        self.said_awake: list[str] = []
        self.said_back: list[str] = []
        self.answers: dict[str, bool] = {}  # step 0's replace answers, until the run records them
        self.files_left: list[dict] = []  # the AI's test files the start's clean-up left on a phone (said at the end)
        self.locked_at_start: list[dict] = []  # a crashed run's rotation the start set back (said at the end too)
        # the run-start marker's tag: None until this run's start is recorded; "" when it couldn't be (only
        # older runs' markers are removed then)
        self.run_tag: str | None = None
        # the round's apps (round_start: kind -> app ID), and whether each HarmonyOS phone reached the internet before
        # the run's first round (serial ->): one that didn't is never said offline
        self.apps: dict[str, str] = {}
        self.online: dict[str, bool | None] = {}

    def kinds(self) -> list[Kind]:
        return [k for k, on in (("harmonyos", not self.hm_fixed), ("android", self.android)) if on]  # type: ignore[misc]

    def current(self, kind: Kind) -> str:
        return self.hm if kind == "harmonyos" else self.source

    def original(self) -> str:
        """Where the original app runs, for the relay: "" once the user went on without the running app, as in a
        run that started with the source code only."""
        return "" if self.source_only else self.source

    def devices(self) -> dict[str, str]:
        """For `resume`: the devices now used."""
        ios = getattr(self.ios, "kind", "simulator")  # or "iphone"
        return {"hm_serial": self.hm, "source": ios if self.ios is not None else self.source}

    def tick(self) -> bool:
        """Called about once a second while a round runs; every POLL calls it lists the devices. True when the run's
        device of a kind has been missing or not ready for GONE seconds in a row: the round ends as paused. A shorter
        drop changes nothing (the agent's commands fail and retry)."""
        self.ticks += 1
        if self.ticks % POLL:
            return False
        now = time.monotonic()
        for kind in self.kinds():
            serial = self.current(kind)
            listing = matching.listed(kind, details=False)
            if any(d.serial == serial and d.ready for d in listing):
                if self.since.pop(kind, None) is not None:
                    LOG.info(f"{kind} device {serial} is back")
                    # plugged in again (gone for two listings, not a blip): it may have lost the app, or have room now
                    if kind == "android" and self.missed.get(kind, 0) >= 2:
                        self.recheck = True
                        self.failed.clear()
                self.missed.pop(kind, None)
                continue
            if getattr(listing, "ok", True):
                self.missed[kind] = self.missed.get(kind, 0) + 1
            if kind not in self.since:
                self.since[kind] = now
                LOG.info(f"{kind} device {serial} is missing or not ready")
            elif now - self.since[kind] >= GONE:
                return True
        # every third listing, the screens: one harmonify can't fix ends the round, and its pause comes next
        return self.ticks % (POLL * LOOK_EVERY) == 0 and any(
            phone_state.check(d, lock=lock) in phone_state.PAUSES for d, lock in self.used())

    def android_device(self) -> Device | None:
        """The Android device the run uses now: its phone, or harmonify's emulator while it runs; None without one,
        or for a fixed one."""
        if self.source_only or not self.source or self.source_fixed:
            return None
        if self.source == "emulator":
            serial = emulator.serial()
            return Device("android", serial, "device", emulator.AVD) if serial else None
        return Device("android", self.source, "device")

    def used(self) -> list[tuple[Device, Path]]:
        """Each device the run uses now, with its lock file (wake and unlock take it); a fixed one isn't."""
        out = [(Device("harmonyos", self.hm, "Connected"), hm_lock(self.hm))] if self.hm and not self.hm_fixed else []
        if (d := self.android_device()) is not None:
            out.append((d, src_lock("emulator" if d.ours else d.serial)))
        return out

    def mark(self) -> None:
        """Each used phone marked with this run's start (a fixed one never)."""
        for d, lock in self.used():
            mark_device(d, lock, self.run_tag or "")

    def keep_awake(self) -> list[Device]:
        """The screens kept on: at step 0, then before every round (a round is at most 4 h; a switched phone
        too). Returns the devices it is on for. Under the run lock each phone's `phone-setting on` is recorded once
        (never harmonify's emulator, which is never set back)."""
        on = []
        for d, _ in self.used():
            if not phone_state.stay_awake(d):
                continue
            on.append(d)
            if d.ours:
                continue
            self.kept.add(key := (d.kind, d.serial))
            if self.state is not None and self.m is not None and key not in self.logged:
                self.logged.add(key)
                records.append(self.m, "phone-setting", kind=d.kind, serial=d.serial, change="on")
        return on

    def screens(self) -> None:
        """Before a round: each screen woken and unlocked; a PIN, a lock that can't be read or blocked taps wait in a
        pause until fixed."""
        for d, lock in self.used():
            while (found := phone_state.check(d, lock=lock)) in phone_state.PAUSES:
                self._screen_pause(d, found)
                phone_state.reapply(d)  # unlocked by the user: the lock screen dropped HarmonyOS's override

    def _screen_pause(self, d: Device, found: str) -> None:
        """Until the user unlocked the phone (looked at, never swiped: they may be typing the PIN) or turned on its
        switch; a phone gone meanwhile ends it too (the missing-phone poll takes over)."""
        assert self.m is not None
        params: dict[str, object] = {"kind": d.kind, "serial": d.serial}
        # only a lock read as open ends it: one that can't be read ends by the user's offer
        done: Callable[[], bool] = lambda: (s := phone_state.look(d)) is None or s.locked is False
        offers = [pause.Offer("pause.offer_unlocked", lambda: phone_state.unlocked(d))] if found == "locked" else []
        if found == "taps_blocked":
            params["maker"] = phone_state.maker(d)
            done = lambda: not phone_state.taps_blocked(d)
        pause.wait(self.m, found, params, done, repeat(POLL), self.state, offers, resumed=self.devices)

    def install_blocked(self, serial: str, retry: Callable[[], bool]) -> None:
        """harmonify's own install refused by the phone's switch or its question: a pause that tries again by itself
        (`retry`: done) at growing gaps."""
        assert self.m is not None
        params = {"kind": "android", "serial": serial, "maker": phone_state.maker(Device("android", serial, "device"))}
        pause.wait(self.m, "install_blocked", params, retry, chain(TRY_GAPS, repeat(TRY_GAPS[-1])),
                   self.state, resumed=self.devices)

    def storage_pause(self, kind: str, serial: str, size: str, retry: Callable[[], bool]) -> None:
        """A full phone: a pause that tries the install again by itself (`retry`: done) at growing gaps."""
        assert self.m is not None
        params = {"kind": kind, "serial": serial, "size": size}
        pause.wait(self.m, "storage", params, retry, chain(TRY_GAPS, repeat(TRY_GAPS[-1])), self.state,
                   resumed=self.devices)

    def replace_pause(self, kind: str, serial: str, app: str, replace: Callable[[], object] = lambda: None) -> None:
        """`app` on the phone is in the way of harmonify's install and harmonify didn't install it: a pause until it is
        gone (the user uninstalled it), the phone left, or the user picks the replace, which stores the yes for that
        very app and runs `replace` while the screen says so. On Android the user can keep their app instead: the
        emulator, going on without the running app, or another confirmed phone end it. A list that can't be read never
        ends it."""
        assert self.m is not None
        params: dict[str, object] = {"kind": kind, "serial": serial, "app": app}
        device = Device(kind, serial, "device")  # type: ignore[arg-type]

        def gone() -> bool:
            if kind == "android":  # another confirmed phone (this one is left out meanwhile) takes over too
                return matching.has_app(serial, app) is False or self._found("android", params)
            listing = matching.listed("harmonyos", details=False)
            left = getattr(listing, "ok", True) and not any(d.serial == serial and d.ready for d in listing)
            return left or hap_install.on_phone(serial, app) is False

        def act() -> None:
            self.allow(kind, serial, True, phone_state.app_updated(device, app))
            self._say(line := t("replace.replacing", app=app, kind=Key(f"device.kind.{kind}"), serial=serial))
            try:
                replace()
            finally:
                self._unsay(line)

        offers = [pause.Offer("pause.offer_replace", act)]
        if kind == "android":
            offers += [*self._emulator_offer(params), pause.Offer("pause.offer_source_only", self._go_source_only)]
            self.cant.add(serial)
        try:
            pause.wait(self.m, "replace", params, gone, repeat(POLL), self.state, offers, self.devices)
        finally:
            if kind == "android" and self.source == serial:  # still this phone's run: its app can run here
                self.cant.discard(serial)

    def _say(self, line: str) -> None:
        """A notice on the run's screen (none before it opens), through the State: never lost to a change."""
        if self.state is not None:
            self.state.say(line)

    def _unsay(self, line: str) -> None:
        """That notice off the screen, in the list the screen shows now."""
        if self.state is not None and line:
            self.state.change_notices(lambda notices: [x for x in notices if x != line])

    def allow(self, kind: str, serial: str, yes: bool, seen: str = "") -> None:
        """The user's answer to replacing an app harmonify didn't install on that phone, stored in the record's
        `replace` under the run lock; at step 0, before it, kept until the run records it (save_answers). A yes
        carries the app's update time `seen` when it was given: it covers that app only."""
        self.answers[f"{kind}:{serial}"] = {"seen": seen} if yes else False
        if self.state is not None:
            self.save_answers()

    def save_answers(self) -> None:
        if not self.answers or self.m is None:
            return
        rec = layout.open(self.m.folder)[1]
        old = rec.get("replace") if isinstance(rec.get("replace"), dict) else {}
        layout.write_record(self.m, rec | {"replace": old | self.answers})  # type: ignore[operator]
        self.answers = {}

    def ask_replace(self, apps: dict[str, str]) -> list[str]:
        """migrate's step 0: for each phone of the run that already holds the app (`apps`: kind -> app ID, "" for
        none) and harmonify didn't install it, a timed question that keeps it by default. No answer stores nothing, so
        the next continue asks again. harmonify's emulator and a confirmed migration phone (replaced without asking)
        are never asked about. Returns the screen's notices (what was kept)."""
        if not terminal.is_interactive():  # the install's pause asks instead
            return []
        record, notices = self._now(), []
        for d, _ in self.used():
            app = apps.get(d.kind, "")
            if not app or d.ours or installs.allowed(record, d.kind, d.serial) is not None:
                continue
            if hap_install.migration_phone(d.serial, d.kind):
                continue
            present = hap_install.on_phone(d.serial, app) if d.kind == "harmonyos" else \
                matching.has_app(d.serial, app)
            if not present or installs.ours(d.kind, d.serial, app, now := phone_state.app_updated(d, app)):
                continue  # absent, can't say (the install's pause asks), or harmonify's
            yes = terminal.confirm(t("replace.ask", kind=Key(f"device.kind.{d.kind}"), serial=d.serial, app=app),
                                   default=False, timeout=config.question_timeout(), unanswered=None)
            if yes is not None:
                self.allow(d.kind, d.serial, yes, now)
            if yes is not True and (kept := t("replace.kept")) not in notices:
                notices.append(kept)
        return notices

    def start_screens(self) -> list[str]:
        """migrate's step 0, right after the device check, before the live screen: the screens kept on, then a PIN or
        blocked taps asked about (check again, or start anyway: the run pauses until it is fixed). Returns the
        stay-awake line for the screen's notices."""
        on = [d for d in self.keep_awake() if not d.ours]
        for d, lock in self.used():
            while (found := phone_state.check(d, lock=lock)) in phone_state.PAUSES:
                blocks.say(t(f"device.{found}_start", kind=Key(f"device.kind.{d.kind}"), serial=d.serial)
                      if found in ("pin", "locked")
                      else t("device.taps_start", serial=d.serial, how=t(f"maker.{phone_state.maker(d)}")))
                # a lock that can't be read stays "locked" for every look: the user says it is open instead
                first = t("pause.offer_unlocked" if found == "locked" else "device.choice_check")
                if terminal.menu(t("device.fix_ask"), [first, t("device.choice_start")], default=1, esc_cancels=False,
                                 timeout=config.question_timeout()) != 0:
                    break  # started anyway: a "locked" phone stays held, so the first round's check pauses for it
                if found == "locked":
                    phone_state.unlocked(d)
        names = [t("device.name.harmonyos" if d.kind == "harmonyos" else "device.name.android_phone", serial=d.serial)
                 for d in on]
        if not names:
            return []
        self.said_awake = [t("device.stay_awake", phones=t("device.and", a=names[0], b=names[1]) if len(names) > 1
                             else names[0])]
        return self.said_awake

    def set_back(self, record: bool = True) -> list[str]:
        """The screens set back, once: every recorded change whose phone is connected. `record`: under the run
        lock, so each phone this run kept on is recorded `phone-setting restored`. Returns the end screen's lines
        about the phones this run kept on."""
        if self.set_back_done:
            return []
        self.set_back_done = True
        done, left, files_left = restore_connected()
        if record and self.m is not None:
            for e in done:  # the screen entries only: the report reads `restored` as "its screen was set back"
                if (e["kind"], e["serial"]) in self.kept and e["setting"] in phone_state.SCREEN.values():
                    records.append(self.m, "phone-setting", kind=e["kind"], serial=e["serial"], change="restored")
        # one line per phone and kind of change: its screen setting, the agent's settings (hmfy src-setting)
        later = sorted({(e["kind"], e["serial"], e["setting"] in phone_state.SCREEN.values()) for e in left
                        if (e["kind"], e["serial"]) in self.kept})
        locked = list(dict.fromkeys(t("end.rotation_locked", serial=e["serial"]) for e in self.locked_at_start + done
                                    if e["setting"] == "rotation"))  # one line per phone
        self.said_back = ([t("end.screens_later" if screen else "end.settings_later", kind=Key(f"device.kind.{kind}"),
                             serial=serial) for kind, serial, screen in later] or
                          ([t("end.screens_restored")] if self.kept else [])) + locked + \
            left_lines(self.files_left + files_left)
        return self.said_back

    def round_start(self, apps: dict[str, str]) -> str:
        """Right before a round: the permissions of the app under test on each phone the run uses (`apps`: kind -> its
        app ID, "" for none), recorded for round_end (phone_state.keep_grants); a reading a round's end never set back
        (a crash, a kill, a busy lock) is set back first; while it is still there (its phone didn't answer) this app's
        stays the comparison, another app's gives way. Returns the round's start message ("" for nothing): the
        permissions the last `still-off` record names for this phone and app, as long as a reading still finds them off
        (the same access token ID: a reinstall reset them), and an internet the HarmonyOS phone lost, probed again.
        Those permissions count as on at the round's start, so its end tries them again."""
        self.apps, notes = apps, []
        if self.pending():
            self.round_end()
        still = self._still_off()
        for d, _ in self.used():
            if not (app := apps.get(d.kind)):
                continue
            got, last = phone_state.grants(d, app), still.get((d.kind, d.serial, app), {})
            off = [p for p in last.get("permissions", [])
                   if got is None or got.token == last["token"] and got.granted.get(p) is False]
            if off:
                notes.append(STILL_OFF.format(phone=PHONE[d.kind], app=app, permissions=", ".join(off)))
                if got is not None:
                    got = got._replace(granted=got.granted | dict.fromkeys(off, True))
            if d.kind == "harmonyos":
                if last.get("offline") and phone_state.online(d) is not True:
                    notes.append(OFFLINE)
                if d.serial not in self.online:  # the run's first round: offline then is the phone's own state
                    self.online[d.serial] = True if last.get("offline") else phone_state.online(d)
            kept = phone_state.kept_grants(d)
            if got is not None and (kept is None or kept[0] != app):  # this app's leftover stays the comparison
                phone_state.keep_grants(d, app, got)
        if note := " ".join(notes):
            LOG.info(f"the round starts with: {note}")
        return note

    def pending(self) -> bool:
        """Whether a phone the run uses has a permission reading no round's end set back yet."""
        return any(phone_state.kept_grants(d) is not None for d, _ in self.used())

    def installed(self, kind: str = "harmonyos") -> None:
        """The app under test went in anew on `kind`'s device during a round (the relay's thread): a first install or a
        reinstall on the HarmonyOS phone (hmfy install, fresh), the original app's data cleared on the Android device
        (hmfy src-fresh). Its permissions were reset, so the comparison starts again from them as they are now. The same
        access token ID on the HarmonyOS phone is an update: the comparison goes on. Unreadable now: no comparison this
        round."""
        d = next((d for d, _ in self.used() if d.kind == kind), None)
        if d is None or not (app := self.apps.get(kind)):
            return
        kept, now = phone_state.kept_grants(d), phone_state.grants(d, app)
        if kind == "harmonyos" and kept is not None and now is not None and kept[0] == app \
                and kept[1].token == now.token:
            return
        phone_state.keep_grants(d, app, now)
        if now is not None:
            LOG.info(f"{kind} device {d.serial}: {app} was {'installed' if kind == 'harmonyos' else 'cleared'}"
                     f"{' again' if kept is not None else ''}; its permissions are compared from now")
        elif kept is not None:
            LOG.warning(f"{kind} device {d.serial}: {app} went in anew and its permissions can't be read: none is set "
                        "back after this round")

    def round_end(self) -> None:
        """After a round, and a run stopped in one, each phone under its lock; each set-back is logged, a failed one is
        a warning, never the run's error. The Android device's Wi-Fi and mobile data as recorded (its other settings
        wait for the run's end); the permissions round_start (or a reinstall, installed) recorded, the reading
        forgotten once compared again; an app whose access token ID changed unseen gets none back (set_back_grants).
        The permissions a phone doesn't grant again, and an internet the HarmonyOS phone lost during the run, are kept
        in a `still-off` record for the next round's start, a resumed run's too."""
        for d, lock in self.used():
            try:
                with locks.lock(lock, "round-end set-back", wait=phone_state.LOCK_WAIT):
                    self._round_end(d)
            except (OSError, SystemExit) as e:  # the lock's BUSY or "stopping", its file: the next round goes on
                LOG.warning(f"{d.kind} device {d.serial}: nothing set back after the round: {e}")

    def _round_end(self, d: Device) -> None:
        if d.kind == "android":
            for e in phone_state.restore_all([d], phone_state.RADIOS)[1]:
                if e["serial"] == ("emulator" if d.ours else d.serial):  # another phone's entry waits for that phone
                    LOG.warning(f"android device {d.serial}: {e['setting']} wasn't set back after the round (the run's "
                                "end tries again)")
        app, token, left = self.apps.get(d.kind, ""), "", None
        if (kept := phone_state.kept_grants(d)) is not None:
            (app, before), token = kept, kept[1].token
            if (left := phone_state.set_back_grants(d, app, before)) is not None:
                phone_state.keep_grants(d, app, None)
            if left:
                LOG.warning(f"{d.kind} device {d.serial}: {', '.join(left)} of {app} couldn't be turned back on")
        reached = None
        if d.kind == "harmonyos" and self.online.get(d.serial):  # a phone offline before the run's first round: never
            if (reached := phone_state.online(d)) is False:
                LOG.warning(f"harmonyos device {d.serial} can't reach the internet after the round")
            elif reached is None:  # no ping there, or not allowed: never said to the AI
                LOG.info(f"harmonyos device {d.serial}: whether it reaches the internet can't be told")
        if app:
            self._keep_still_off(d, app, token, left, reached)

    def _still_off(self) -> dict[tuple[str, str, str], dict]:
        """The last `still-off` record of each phone and app, (kind, serial, app) -> its access token ID, the
        permissions a round's end couldn't turn back on and whether the HarmonyOS phone was offline."""
        out: dict[tuple[str, str, str], dict] = {}
        for r in records.read(self.m) if self.m else []:
            if r.get("type") == "still-off" and all(isinstance(r.get(k), str) for k in ("kind", "serial", "bundle",
                                                                                          "token")):
                perms = r["permissions"] if isinstance(r.get("permissions"), list) else []
                out[(r["kind"], r["serial"], r["bundle"])] = {
                    "token": r["token"], "offline": r.get("offline") is True,
                    "permissions": [p for p in perms if isinstance(p, str) and phone_state.PLAIN.fullmatch(p)]}
        return out

    def _keep_still_off(self, d: Device, app: str, token: str, left: list[str] | None, reached: bool | None) -> None:
        """A new `still-off` record for this phone and app when what it kept changed. `token` and `left`: as this
        round's end compared them (`left` None: not compared, the last record's stand); `reached`: the probe (None: the
        last record's)."""
        if self.m is None:
            return
        last = self._still_off().get((d.kind, d.serial, app), {})
        now = {"token": token if left is not None else last.get("token", ""),
               "offline": reached is False if reached is not None else last.get("offline", False),
               "permissions": left if left is not None else last.get("permissions", [])}
        if now != last and (now["permissions"] or now["offline"] or last.get("permissions") or last.get("offline")):
            records.append(self.m, "still-off", kind=d.kind, serial=d.serial, bundle=app, **now)

    def ensure(self) -> None:
        """Every device the run needs is there before the next round: one missing since the round before (or never
        found) is waited for in a pause. A signing problem is waited for first."""
        self.signing_ready()
        now = time.monotonic()
        for kind in self.kinds():
            if not self.current(kind) or now - self.since.get(kind, now) >= GONE:
                self._wait_for(kind)
                self.since.pop(kind, None)
                self.missed.pop(kind, None)

    def _wait_for(self, kind: Kind) -> None:
        assert self.m is not None
        lost, self.refuser = self.current(kind) or (self.refuser if kind == "harmonyos" else ""), ""
        found = [False]
        events: dict[str, str] = {}  # one bell per cause in this wait: a pause reopened or decided again rings no more
        while True:
            if kind == "harmonyos":
                declined = sorted(s for s in self.declined[kind])
                cause, params = ("phone-missing", {"serial": lost}) if lost else \
                    ("declined", {"kind": kind, "serial": declined[0], "declined": declined}) if declined else \
                    ("no-phone", {"kind": kind})
                offers: list[pause.Offer] = []
                listing = matching.listed(kind, udids=True) if self.profile_udids() is not None else None
                if listing is not None and (out := self._outside(listing, lost)):
                    self.asked = next((d for d in out if d.serial == lost), out[0])  # the lost phone, when it's one
                    cause, params = "signing.phone", {"serial": self.asked.serial, "udid": self.asked.udid}
                    # after an offer: its signing problem first, then a phone in the new profile (resumed on it)
                    offers = [pause.Offer(o.label_key, lambda o=o: (o.act(), self.signing_ready(), done()))
                              for o in self._signing_offers()]
                elif listing is not None and lost:  # what the pause says about it
                    params |= self._lost_facts(listing, lost)
            else:
                cause, params = ("android-missing", {"serial": lost}) if lost else ("android-none", {})
                offers = self._emulator_offer(params)

            def done(params: dict[str, object] = params, cause: str = cause) -> bool:
                """Found, or (HarmonyOS) the wait became the signing.phone one or what its text says about the
                lost phone changed (a failed listing changes nothing): the cause is decided again, by the same rule,
                so a decision never repeats itself."""
                found[0] = self._found(kind, params, lost)
                return found[0] or (kind == "harmonyos" and cause != "signing.phone"
                                    and (bool(self._outside(self.last, lost))
                                         or ("state" in params and getattr(self.last, "ok", True)
                                             and self._lost_facts(self.last, lost) != {
                                                 k: params.get(k) for k in ("state", "other")})))

            pause.wait(self.m, cause, params, done, chain([0], repeat(POLL)), self.state, offers, self.devices,
                       event=events.setdefault(cause, f"pause:wait-{secrets.token_hex(4)}"))
            self.asked = None
            if kind == "android" or found[0]:
                break
        if kind == "android":
            self.recheck = True
            self.failed.clear()

    def _outside(self, listing: list[Device], lost: str) -> list[Device]:
        """The confirmed phones outside the profile when they are the wait's cause (signing.phone): none is in the
        profile, and the lost phone is unlisted or one of them (ready, its device ID read, not in the profile). A
        lost phone listed but not ready, or with its device ID not read yet, is still the phone-missing wait."""
        out = matching.outside(listing, self.profile_udids())
        if lost and any(d.serial == lost for d in listing) and all(d.serial != lost for d in out):
            return []
        return out

    def _lost_facts(self, listing: list[Device], lost: str) -> dict[str, object]:
        """What the phone-missing pause says about the lost phone: its listed state ("": unplugged), and a confirmed
        phone outside the profile also connected ("": none)."""
        others = matching.outside(listing, self.profile_udids())
        return {"state": _state(listing, lost), "other": others[0].serial if others else ""}

    def cant_run(self, serial: str, why: str) -> None:
        """The original app can't be installed on the Android phone `serial`: a pause until another confirmed
        Android phone is connected, or the user picks the emulator or going on without the running app."""
        assert self.m is not None
        self.cant.add(serial)
        params: dict[str, object] = {"serial": serial, "why": why}
        offers = [*self._emulator_offer(params), pause.Offer("pause.offer_source_only", self._go_source_only)]

        pause.wait(self.m, "apk-cant-run", params, lambda: self._found("android", params), repeat(POLL), self.state,
                   offers, self.devices)

    def _found(self, kind: Kind, params: dict[str, object], keep: str = "") -> bool:
        """A pause's check: a matching device of `kind` (the one it lost first), asked about if needed, is used. A
        "no" given here is recorded and goes into the pause's `params["declined"]` (the dict the screen shows), so the
        screen and status say how to be asked about that phone again; one no longer listed leaves it (recorded too)."""
        assert self.m is not None
        servers.start_servers(LOG.info, "hdc" if kind == "harmonyos" else "adb")  # a server that died: started again
        listing = matching.listed(kind, udids=kind == "harmonyos" and self.profile_udids() is not None)
        found = matching.Listing(d for d in listing if d.serial not in self.cant)
        found.ok = getattr(listing, "ok", True)
        self.last = found
        before = set(self.declined[kind])
        named = list(params.get("declined") or [])  # type: ignore[call-overload]
        if found.ok:  # unplugged: plugged in again, it is asked about again
            for serial in [s for s in named if s not in {d.serial for d in listing}]:
                named.remove(serial)
                records.append(self.m, "declined", kind=kind, serial=serial, gone=True)
        d = matching.pick(kind, self.kind, found, self.declined[kind], self._ask, keep=keep,
                          provider=ai.of(ai.record(self.m)).provider, needs=app_needs(self.m) if kind == "android" else None,
                          profile_udids=self.profile_udids() if kind == "harmonyos" else None)
        for serial in sorted(self.declined[kind] - before):
            records.append(self.m, "declined", kind=kind, serial=serial)
            named.append(serial)
        params |= {"declined": named, "kind": kind} if named or "declined" in params else {}
        if d is not None:
            self._use(kind, d.serial)
        return d is not None

    def _use(self, kind: Kind, serial: str) -> None:
        if serial != self.current(kind):
            LOG.info(f"{kind} device now {serial} (was {self.current(kind) or 'none'})")
        if kind == "harmonyos":
            self.hm = serial
        else:
            self.source = serial
        # a phone matched during the run (a reconnect, a replacement): marked too. Not at phones.start, which runs
        # before this run's start is recorded
        if self.run_tag is not None and serial not in ("", "emulator"):
            if kind == "harmonyos":
                mark_device(Device("harmonyos", serial, "Connected"), hm_lock(serial), self.run_tag)
            else:
                mark_device(Device("android", serial, "device"), src_lock(serial), self.run_tag)

    def _emulator_offer(self, params: dict[str, object]) -> list[pause.Offer]:
        """The emulator offer whenever this computer can run it, its parts downloaded or not; else the reason goes
        into the pause's params."""
        how, why = emulator.accel()  # once: on Windows each call can take the CIM query's time
        if how is None:
            key = {"linux": "virt.fail.linux", "feature": "virt.fix.windows_feature",
                   "firmware": "virt.fix.windows_firmware", "emulator": "virt.fail.emulator",
                   "unknown": "virt.unknown.windows", "macos": "virt.fail.macos"}.get(why)
            params["no_emulator"] = messages.render("en", key) if key else why  # technical English, as recorded
            return []
        return [pause.Offer("pause.offer_emulator", self._go_emulator)]

    def _emulator_parts(self) -> bool:
        """The emulator's missing parts inside the pause: Google's licence (its text in records/licence-<id>.txt,
        the question with no default), the size question, the download. False on a "no" or a failed download: the
        pause goes back to its menu, so a phone can still be plugged in."""
        assert self.m is not None
        m = self.m

        def ask_licence(lic: android_sdk.Licence) -> bool:
            text = m.records / f"licence-{lic.id}.txt"
            files.atomic_write(text, lic.text.encode(), mode=0o600, prefix=".licence-")
            where = t("android.licence.file", id=lic.id, file=terminal.short_path(text))
            return bool(self._ask(lambda hook: terminal.confirm(
                t("android.licence.ask", id=lic.id), default=None, warn=[where], esc_cancels=False, hook=hook),
                timed=False))

        def ask_size(question: str) -> bool:
            return bool(self._ask(lambda hook: terminal.confirm(
                question, default=True, esc_cancels=False, timeout=config.question_timeout(), hook=hook), timed=True))

        self._unsay(self.failed_download)  # an earlier try's: this one says anew
        shown = [""]

        def unshow() -> None:
            self._unsay(shown[0])

        def show(line: str) -> None:  # one line on the pause screen, replaced by the next, gone after
            unshow()
            self._say(line)
            shown[0] = line

        try:  # the questions on the screen; only the download's own lines go to the log and that one line
            android_sdk.prepare("emulator", ask=ask_size, ask_licence=ask_licence, out=_Log(show))
        except (toolchain.Declined, config.ConfigError, OSError) as e:  # OSError: a rename an antivirus holds, ...
            LOG.info(f"the emulator's parts weren't installed: {e or 'declined'}")
            if not isinstance(e, toolchain.Declined) and getattr(e, "key", "") != "android.licence_declined":
                self.failed_download = terminal.error_text(e) if isinstance(e, config.ConfigError) else str(e)
                self._say(self.failed_download)
            return False
        finally:
            unshow()
        return True

    def _go_emulator(self) -> bool:
        """This migration uses harmonify's emulator from now on (recorded), once its parts are there; the loop installs
        the saved APK there."""
        assert self.m is not None
        if not self._emulator_parts():
            return False
        self.kind, self.android, self.source = "emulator", False, "emulator"
        record = layout.open(self.m.folder)[1]
        run = record.get("run") if isinstance(record.get("run"), dict) else {}
        # source_apk False in the same write: the app isn't on the emulator until an install there says so, even
        # when this run stops before it (a continue then installs it)
        layout.write_record(self.m, record | {"run": run | {"android_device": "emulator"},  # type: ignore[operator]
                                              "source_device": "emulator", "source_apk": False})
        LOG.info("the migration uses harmonify's Android emulator from now on")
        return True

    def _go_source_only(self) -> None:
        """This run compares with the source code only (recorded as an original-app record)."""
        assert self.m is not None
        self.android, self.source_only = False, True
        if self.state is not None:
            self.state.source = ""
        records.append(self.m, "original-app", installed=False, device=self.source, why="source-only")

    def _ask(self, question: Callable[[Hook], T], timed: bool) -> T:
        assert self.m is not None
        return ask_under(self.m, self.state, question, timed)

    def profile_udids(self) -> frozenset[str] | None:
        """The chosen signing profile's device list; None: phones aren't checked against one."""
        choice = self.sign.choice if self.sign is not None else None
        profile = signing.saved_profile(choice.pid) if choice is not None else None
        if profile is None:
            return None
        gone = {matching.udid(serial) for serial, pid in self._refusals() if pid == profile.pid}
        return profile.udids - gone if gone else profile.udids

    def signing_ready(self) -> None:
        """Step 5 under the run lock: the choice recorded, and a signing problem waited for in its pause until an
        offer fixes it. A phone not in the profile is device matching's (the signing.phone pause)."""
        if self.sign is None or self.m is None:
            return
        self._record()
        event = f"pause:signing-{secrets.token_hex(4)}"  # one bell for back-to-back signing waits (an offer left)
        while (trouble := self.sign.trouble or self._still_refused()) is not None:
            if trouble is self.sign.trouble and trouble.problem == "phone_not_in_profile":
                self._refused(trouble)
            if trouble.problem == "phone_not_in_profile" and not self.hm_fixed:
                self.refuser = trouble.details.get("serial") or self.hm
                self.sign, self.hm = self.sign._replace(trouble=None), ""  # waited for as a missing phone
                return
            self._signing_pause(trouble, event)
            # no offer checked the files again (Esc): checked here, unless only the phone can say it
            if self.sign.trouble is trouble and trouble.problem != "install_refused":
                self._recheck()

    def _refusals(self) -> set[tuple[str, str]]:
        """`refused`, with the record's pairs from an earlier run of this migration (anything malformed counts as
        none)."""
        if self.m is not None and self.refused_from is not self.m:
            self.refused_from = self.m
            try:
                saved = layout.open(self.m.folder)[1].get("refused")
            except (config.ConfigError, OSError):
                saved = None
            for pair in saved if isinstance(saved, list) else ():
                if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) and x for x in pair):
                    self.refused.add((pair[0], pair[1]))
        return self.refused

    def _still_refused(self) -> signing.Trouble | None:
        """A fixed phone that refused a profile: waited for, whatever an offer's check of the files says, until the
        chosen profile lists its device ID, read (the same file again, or another that leaves it out, keeps it)."""
        if not self.hm_fixed or all(serial != self.hm for serial, _ in self._refusals()):
            return None
        udid, udids = matching.udid(self.hm), self.profile_udids()
        if udids is None or (udid and udid in udids):
            return None
        return signing.Trouble("phone_not_in_profile", {"udid": udid, "serial": self.hm})

    def _refused(self, trouble: signing.Trouble) -> None:
        """Remembers that the phone isn't in the chosen profile, in the record too; logs it when harmonify read the
        profile as listing the phone and the phone refused it anyway (9568423)."""
        choice, serial = self.sign.choice if self.sign is not None else None, trouble.details.get("serial") or self.hm
        if self.m is None or choice is None or not serial or (serial, choice.pid) in self._refusals():
            return
        self.refused.add((serial, choice.pid))
        try:
            rec = layout.open(self.m.folder)[1]
            layout.write_record(self.m, rec | {"refused": sorted([s, p] for s, p in self.refused)})
        except (config.ConfigError, OSError) as e:  # remembered for this run all the same
            LOG.warning(f"the refusal of profile {choice.pid} by {serial} wasn't saved: {e}")
        udid = trouble.details.get("udid") or ""
        if udid and (profile := signing.saved_profile(choice.pid)) is not None and udid in profile.udids:
            LOG.warning(f"the phone {serial} refused profile {choice.pid}, which lists its device ID {udid}: "
                        "harmonify's reading of the profile disagrees with the phone's")

    def _signing_pause(self, trouble: signing.Trouble, event: str = "") -> None:
        assert self.m is not None
        d, problem = trouble.details, trouble.problem
        offers = self._signing_offers()
        done: Callable[[], bool] = lambda: False
        gaps, answer = repeat(ANSWER), True
        if problem == "phone_not_in_profile":  # a fixed phone (HARMONIFY_SERIAL): fixed by a profile listing it
            if udid := d.get("udid") or matching.udid(self.hm):
                cause, params = "signing.phone", {"serial": self.hm, "udid": udid}
                done = lambda: matching.udid(self.hm) in (self.profile_udids() or ())
            else:  # its device ID not read yet (or unplugged): until it is, then signing_ready's next pause says it
                cause, params = "phone-missing", {"serial": self.hm, "state": _state(matching.listed("harmonyos"), self.hm)}
                done = lambda: bool(matching.udid(self.hm))
            gaps, answer = repeat(POLL), False
        elif problem == "profile_expired":
            cause, params = "signing.profile_expired", {"date": d.get("date", ""), "bundle": d.get("bundle", "")}
        elif problem == "profile_missing":
            rec = self._now()
            cause, params = "signing.profile_missing", {"app": str(rec.get("app", "")),
                                                        "bundle": d.get("bundle") or str(rec.get("app_id", ""))}
        else:
            cause, params = "signing.files", {"why": signing.describe(trouble), "files_only": problem in FILES_ONLY}
            offers = offers[1:] if problem in FILES_ONLY else offers
        pause.wait(self.m, cause, params, done, gaps, self.state, offers, self.devices, event=event, answer=answer)

    def _signing_offers(self) -> list[pause.Offer]:
        return [pause.Offer("pause.offer_profile", self._give_profile),
                pause.Offer("pause.offer_files", self._give_files)]

    def _now(self) -> dict[str, object]:
        """The record: read again under the run lock, else the one migrate started with."""
        return layout.open(self.m.folder)[1] if self.m is not None and self.state is not None else self.record

    def _run_settings(self) -> dict:
        run = self._now().get("run")
        return dict(run) if isinstance(run, dict) else {}

    def _phone(self) -> tuple[str | None, str | None]:
        """(serial, device ID) of the phone a profile should list: the one a pause is about, else the run's."""
        if self.asked is not None:
            return self.asked.serial, self.asked.udid or None
        return (self.hm, matching.udid(self.hm) or None) if self.hm else (None, None)

    def _flow(self, flow: Callable[[], T]) -> T:
        """A signing flow, under the live screen once there is one (its questions never time out)."""
        live = self.state.live if self.state is not None else None
        return live.asking(lambda hook: flow()) if live is not None else flow()  # type: ignore[attr-defined]

    def _give_profile(self, key: signing.Key | None = None) -> None:
        """The "Give an updated profile" offer (and step 0's "fix it now"): a profile for the recorded bundle name
        (any, when none is recorded yet) made for the current key."""
        from harmonify.cli import signing_flow  # not at import: the cli layer imports this module

        key = key or signing.key_facts((signing.state() or {}).get("key"))
        if key is None:  # no usable key: the files first, which ask for the profile too
            return self._give_files()
        bundle = self._run_settings().get("bundle")
        serial, udid = self._phone()
        hint = str(self._now().get("app_id") or "") or None
        got = self._flow(lambda: signing_flow.give_pair(key, bundle=bundle if isinstance(bundle, str) else None,
                                                        udid=udid, serial=serial, hint=hint,
                                                        provider=ai.of(ai.record(self.m)).provider))
        if got is not None:
            self._chose(signing.Choice(got[0].kid, got[1].pid, got[1].bundle))

    def _give_files(self) -> None:
        """The "Give new signing files" offer: the files, then a profile for the same bundle name when the default
        one doesn't fit the new certificate."""
        from harmonify.cli import signing_flow

        bundle = self._run_settings().get("bundle")
        serial, udid = self._phone()  # the migration's own: files made for it are checked against this phone
        key = self._flow(lambda: signing_flow.ask_signing_files(
            bundle if isinstance(bundle, str) else None, locked=True, phone=(serial, udid) if serial and udid else None,
            provider=ai.of(ai.record(self.m)).provider))
        if key is None:
            return
        c = signing.choose({"bundle": bundle} if isinstance(bundle, str) else {}, ())
        if isinstance(c, signing.Trouble) or c.kid != key.kid:
            return self._give_profile(key)
        self._chose(c)

    def _chose(self, c: signing.Choice) -> None:
        """A pair the user just gave: recorded under the run lock; before it (step 0), kept until the run records
        it."""
        if self.state is None:
            self.sign = signing.ready(self._run_settings() | c.as_run())
            return
        self._record(c)
        self._recheck()

    def _fix(self, d: Device) -> None:
        """Step 0's "fix it now": the updated-profile flow for the phone `d`."""
        self.asked = d
        try:
            self._give_profile()
        finally:
            self.asked = None

    def _record(self, c: signing.Choice | None = None) -> None:
        """Records the choice in the run settings and the index (the sweep reads the pair there). A migration made
        while no profile was chosen gets the profile's bundle name in its app now."""
        assert self.m is not None and self.sign is not None
        if (c := c or self.sign.choice) is None:
            return
        rec = layout.open(self.m.folder)[1]
        run = rec.get("run") if isinstance(rec.get("run"), dict) else {}
        if (chosen := run | c.as_run()) == run:  # type: ignore[operator]
            return
        if "bundle" not in run:  # type: ignore[operator]
            self._rebundle(c.bundle, "into" in rec)
        layout.write_record(self.m, rec := rec | {"run": chosen})
        index.add(self.m, rec)

    def _rebundle(self, bundle: str, own: bool = False) -> None:
        from harmonify.migration import scaffold  # not at import: scaffold imports the loop, which imports this

        assert self.m is not None
        app = self.m.work / "migrated/AppScope/app.json5"
        with contextlib.suppress(OSError):
            for left in app.parent.glob(".app.json5-*"):  # a killed rewrite's temp file, never through a link
                files.unlink_beneath(self.m.work, left.relative_to(self.m.work))
            if app.is_symlink():  # never written through a link
                return
            text = app.read_text(encoding="utf-8")
            if own:  # the customer's own project: its own name gives way to the profile's
                from harmonify.migration import own_project

                own_project.rebundle(app.parents[1], bundle)
            elif text.count(scaffold.TEMPLATE_BUNDLE) == 1:  # still the template's: no session has changed it
                files.atomic_write(app, scaffold.set_bundle(text, bundle).encode("utf-8"),
                                   mode=app.stat().st_mode & 0o777, prefix=".app.json5-")

    def _recheck(self) -> None:
        """Step 5 again after an offer: choose, the passwords and the check; a new signer's passwords are masked."""
        self.sign = signing.ready(self._run_settings())
        if self.sign.signer is not None:
            add_signer(masking.active(), self.sign.signer)
        if self.sign.trouble is None:
            self._record()


def mark_device(device: Device, lock: Path, tag: str, *, wait: float = phone_state.LOCK_WAIT,
                stop: threading.Event | None = None) -> None:
    """put_records.mark under the phone's lock; a busy lock, a stop, an error or a failed mark is logged, never
    raised (rm-folder then refuses on that phone)."""
    try:
        with locks.lock(lock, "run-start mark", wait=wait, stop=stop):
            if put_records.mark(device, tag) or not tag:
                return
        LOG.warning(f"{device.kind} device {device.serial}: the run-start mark wasn't written")
    except (SystemExit, OSError) as e:
        LOG.warning(f"{device.kind} device {device.serial}: no run-start mark: {e}")


def add_signer(mask: masking.Mask, signer: signing.Signer) -> masking.Mask:
    mask.add("secret.what.signing_key", signer.key_pwd, "signing")
    mask.add("secret.what.signing_keystore", signer.keystore_pwd, "signing")
    return mask


def ask_under(m: Migration, state: State | None, question: Callable[[Hook], T], timed: bool) -> T:
    """One question under the live screen, drawn in the pause block's place; one that can't answer itself (no
    timeout, or the timeout setting off) is a pause waiting for the user's answer while it is asked."""
    live = state.live if state is not None else None
    ask: Callable[[], T] = (lambda: live.asking(question, block=True)) if live is not None else (  # type: ignore[attr-defined]
        lambda: question(None))
    if timed and config.question_timeout() is not None:
        return ask()
    with pause.answering(m, "pick" if timed else "unconfirmed", {}):
        return ask()


def start(m: Migration, record: dict[str, object], has_app: bool, sign: signing.Ready | None = None) -> Phones:
    """migrate's start, before the live screen: the run's devices, matched (questions inline). `has_app`: the
    migration has an original app that can run. `sign`: step 5's signing files; a confirmed HarmonyOS phone not in
    their profile asks "fix it now or start anyway"."""
    kind = android_kind(record)
    env_hm, env_source = os.environ.get("HARMONIFY_SERIAL", ""), os.environ.get("HARMONIFY_SOURCE_DEVICE", "")
    ios = record.get("source_platform") == "ios"  # no Android phone or emulator for an iOS app
    android = not ios and not env_source and kind == "phone" and has_app
    saved = record.get("source_device")
    saved = saved if isinstance(saved, str) and saved not in ("", "emulator") else ""  # a phone's serial
    # not matched: the environment's, else the emulator (a source-only phone migration names its old phone, if any)
    source = "" if ios else env_source or ("" if android else saved if kind == "phone" and saved else "emulator")
    phones = Phones(env_hm, source, kind, hm_fixed=bool(env_hm), android=android, source_fixed=bool(env_source))
    phones.m, phones.record, phones.sign = m, record, sign
    done, _, phones.files_left = restore_connected()  # a crashed run's screens and test files, before matching
    phones.locked_at_start = [e for e in done if e["setting"] == "rotation"]
    if needed := phones.kinds():  # from harmonify's own environment: a listing never starts a server itself
        servers.start_servers(lambda line: None, *("hdc" if k == "harmonyos" else "adb" for k in needed))
    for k in needed:
        hm = k == "harmonyos" and sign is not None
        d = matching.start(k, kind, phones.declined[k], keep=saved if k == "android" else "",
                           provider=ai.of(record).provider,  # the migration's AI provider sees the phone
                           profile_udids=phones.profile_udids if hm else lambda: None,
                           fix=phones._fix if hm else None, needs=app_needs(m) if k == "android" else None)
        phones._use(k, d.serial if d else "")
    return phones


def app_needs(m: Migration) -> apk.Needs | None:
    """What the saved APK, with a split set's parts, needs of an Android device (the timed pick's order); None without
    a readable one (a first run's, before its build)."""
    from harmonify.migration.agent_loop import ORIGINAL_APK, original_parts  # agent_loop imports this module

    try:
        return apk.needs(m.records / ORIGINAL_APK, original_parts(m))
    except ValueError:
        return None


def restore_connected() -> tuple[list[dict], list[dict], list[dict]]:
    """phone_state.restore_all and put_records.clean_up for the phones connected now (only listed when a change or a
    put is recorded): (set back, still recorded, test files and folders left on a phone)."""
    kinds = sorted({e["kind"] for e in phone_state.entries()} | {e["kind"] for e in put_records.entries()})
    if kinds:
        servers.start_servers(lambda line: None, *("hdc" if k == "harmonyos" else "adb" for k in kinds))
    listed = [d for k in kinds for d in matching.listed(k, details=False)]  # type: ignore[arg-type]
    return *phone_state.restore_all(listed), put_records.clean_up(listed)


def left_lines(left: list[dict], uninstall: bool = False) -> list[str]:
    """The end screen's (or uninstall's) lines about the AI's test files and folders clean-up left on a phone, then
    one per phone whose puts are still recorded (not connected, or no clear answer); never harmonify's emulator,
    which goes with the tool folder."""
    lines = [t("end.put_folder_left" if e.get("dir") else "end.put_file_left", kind=Key(f"device.kind.{e['kind']}"),
               serial=e["serial"], path=e["path"]) for e in left if e["serial"] != "emulator"]
    for kind, serial in sorted({(e["kind"], e["serial"]) for e in put_records.entries() if e["serial"] != "emulator"}):
        lines.append(t("uninstall.left.files", phone=t(
            "device.name.harmonyos" if kind == "harmonyos" else "device.name.android_phone", serial=serial))
            if uninstall else t("end.files_later", kind=Key(f"device.kind.{kind}"), serial=serial))
    return lines


def _state(listing: list[Device], serial: str) -> str:
    """`serial`'s state in `listing`, as the tool words it; "" when it isn't listed."""
    return next((d.state for d in listing if d.serial == serial), "")
