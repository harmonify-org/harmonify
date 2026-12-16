"""Setup steps 9 (the Android device) and 10 (the HarmonyOS phone), and `harmonify config ios_device`'s flow.
Neither step needs a phone connected to finish: a phone seen meanwhile is confirmed as a migration phone; one that
appears later is confirmed when it first does. The iPhone must be there: harmonify installs its own small app on it."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Literal

from harmonify import config, terminal, toolchain
from harmonify.devices import matching
from harmonify.messages import t
from harmonify.setup import Ctx, Outcome, Step, position
from harmonify.system import admin, host, usb

KINDS = ("phone", "emulator")  # android_device, in the menu's order
MAKERS = {"xiaomi": "xiaomi", "redmi": "xiaomi", "poco": "xiaomi", "oppo": "oppo", "realme": "oppo",
          "oneplus": "oppo", "vivo": "vivo", "iqoo": "vivo"}  # ro.product.manufacturer -> its setup.maker.* line
WHPX = "Enable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform -All -NoRestart"
WHPX_UNDO = "Disable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform"
PNP_EVERY = 5  # polls (10 s) between Windows' device-problem queries (each starts a PowerShell)


def _provider() -> str:
    from harmonify.ai import backend

    return backend.get(config.get("ai")[0]).provider


def _confirm(d: matching.Device) -> None:
    """Asks once whether `d` is a migration phone (no default); yes stores it. One confirmed under an older wording
    of the question is asked again, once (config.ask_again)."""
    again = config.ask_again(d.kind, d.serial)
    if d.serial in config.phones()[d.kind] and not again:
        return
    question = t("device.confirm", kind=t(f"device.kind.{d.kind}"), serial=d.serial, model=d.model or "?")
    provider = _provider()
    yes = terminal.confirm(question, default=None, why=[t("setup.phone.why", provider=provider)],
                           details=matching.confirm_why(d.kind, provider))
    if again:
        matching.answered_again(d, yes)
    elif yes:
        matching.confirm(d)


def _rule(n: int) -> bool:
    """The udev rule installed (Linux; elsewhere nothing to do), through one admin prompt when it isn't. Recorded
    before the prompt (a kill while it waits still leaves the record for uninstall); dropped only when no file is
    there afterwards (an older or edited rule left in place stays listed)."""
    if sys.platform != "linux" or usb.rule_installed():
        return True
    print(t("setup.usb.ask"), flush=True)  # before the OS's own password prompt
    config.record_change("udev_rule", usb.UNDO, path=str(usb.RULE_PATH))
    r = admin.run_admin(usb.rule_argv(), t("setup.usb.ask"))
    if usb.rule_installed():
        return True
    if not usb.RULE_PATH.exists():
        config.remove_change("udev_rule")
    terminal.note(t("admin.refused", command=r.command, n=position(n)), err=True)
    return False


def _kvm_now() -> bool:
    """/dev/kvm usable, given udev a moment to apply a rule just installed."""
    end = time.monotonic() + 3
    while not host.kvm_usable():
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)
    return True


def _accel() -> Outcome | None:
    """None when the emulator can be accelerated here (or Windows can only tell after the download); else what the
    step does: "stop" (the user acts outside harmonify first) or "skipped" (back to the device menu)."""
    from harmonify.devices import emulator

    if sys.platform == "linux":
        if host.kvm_usable():
            return None
        if not os.path.exists("/dev/kvm"):  # no KVM at all: the CPU's virtualisation is off
            terminal.note(t("setup.virt.off", n=position(9)))
            return "stop"
        if not _rule(9):
            return "stop"
        if _kvm_now():
            return None
        terminal.note(t("setup.relogin", n=position(9)))  # a session without a seat gets uaccess at the next login
        return "stop"
    how, why = emulator.accel()
    if how is not None or why == "unknown":
        return None
    if why == "firmware":
        terminal.note(t("setup.virt.off", n=position(9)))
        return "stop"
    if why == "feature":
        return _whpx()
    if why == "macos":  # no Hypervisor.framework (a Mac in a virtual machine): back to the device menu
        terminal.note(t("virt.fail.macos"))
        return "skipped"
    terminal.note(t("virt.fail.emulator"))  # the emulator's own no: no Windows step would change it
    return "skipped"


def _whpx() -> Outcome:
    yes = terminal.confirm(t("setup.whpx.ask"), default=True)
    if yes is None:
        return "stop"
    if not yes:  # back to the device menu: say why, and the ways on from it
        terminal.note(t("setup.whpx.no"))
        return "skipped"
    powershell = host.powershell()
    config.record_change("hypervisor_platform", subprocess.list2cmdline([powershell, "-NoProfile", "-Command",
                                                                        WHPX_UNDO]))
    r = admin.run_admin([powershell, "-NoProfile", "-Command", WHPX], t("setup.whpx.ask"))
    if r.state in ("refused", "failed"):
        config.remove_change("hypervisor_platform")
        terminal.note(t("admin.refused", command=r.command, n=position(9)), err=True)
        return "stop"
    terminal.note(t("setup.restart", n=position(9)))
    return "stop"


def _parts(kind: str) -> Outcome | None:
    """Google's licence for harmonify's own Android parts of `kind` (adb when the computer has none; the emulator and
    its image), then the download, under the shared lock. None when they are there."""
    from harmonify.cli.migrate import _licence_question
    from harmonify.migration import index
    from harmonify.toolchain import android_sdk

    def ask(question: str) -> bool:
        return bool(terminal.confirm(question, default=True, esc_cancels=False))

    try:
        if not android_sdk.device_parts(kind):
            return None
        with index.shared("setup"):
            android_sdk.prepare(kind, ask=ask, ask_licence=lambda lic: _licence_question(lic, short=True))
    except toolchain.Declined:
        return "skipped"
    except config.ConfigError as e:
        if e.key == "android.licence_declined":
            terminal.note(t("setup.licence.declined" if kind == "emulator" else "android.licence_declined"))
            return "skipped"
        terminal.note(terminal.error_text(e), err=True)
        return "stop"
    except OSError as e:  # a full disk, a rename an antivirus holds
        terminal.note(str(e), err=True)
        return "stop"
    return None


def _maker(d: matching.Device) -> str | None:
    """The setup.maker.* line for the Android phone `d`, from the maker it names."""
    from harmonify.agent.hmfy import settings
    from harmonify.devices import servers

    try:
        adb = settings.adb_path()
        name = matching.output([str(adb), "-s", d.serial, "shell", "getprop", "ro.product.manufacturer"],
                               os.environ | servers.adb_env(adb)).strip().lower()
    except (OSError, subprocess.TimeoutExpired, config.ConfigError):
        return None
    return MAKERS.get(name)


def _android_phones() -> list[matching.Device]:
    return [d for d in matching.listed("android") if matching._usable(d, "phone")]


def accessory() -> list[str]:
    """macOS: a Mac laptop asks before a phone plugged in for the first time may connect."""
    return ["", t("setup.accessory.macos")] if sys.platform == "darwin" else []  # apart from the numbered steps


def _phone() -> Outcome:
    """The USB rule, then the phone: one there now, or the wait for one (Esc goes on without it); each confirmed, its
    maker's extra settings noted."""
    if not _rule(9):  # first: without it adb sees a phone only as "no permissions" on Linux
        return "stop"
    if not (found := _android_phones()):
        w = PhoneWait("android")
        d = terminal.wait(t("setup.android.waiting"), w.poll, typed=False,
                          why=[t("setup.phone.step1"), t("setup.phone.step2"), t("setup.android.step3"), *accessory()],
                          more="\n".join(t(f"setup.maker.{m}") for m in sorted(set(MAKERS.values()))),
                          esc=t("setup.esc.go_on"), hints=w.hints)
        if not isinstance(d, matching.Device):
            terminal.note(t("setup.phone.later"))
            return "done"
        found = [d]
    for m in sorted({m for d in found if (m := _maker(d))}):
        terminal.note(t(f"setup.maker.{m}"))
    for d in found:
        _confirm(d)
    return "done"


def _emulator() -> Outcome:
    from harmonify.devices import emulator

    if (stop := _accel()) is not None or (stop := _parts("emulator")) is not None:
        return stop
    if sys.platform in ("win32", "darwin") and emulator.accel()[0] is None and (stop := _accel()) is not None:
        return stop  # Windows: checked again with the emulator itself
    terminal.note(t("screen.emulator_note"))
    return "done"


def android(ctx: Ctx) -> Outcome:
    """Real phone or the emulator (android_device), its parts and their licences, and (Linux) the USB rule; a "no"
    to a licence or a download goes back to the menu, so the other device can still be chosen."""
    while True:
        now = config.get("android_device")[0]
        i = terminal.menu(t("setup.android.ask"), [t("setup.android.phone"), t("setup.android.emulator")],
                          default=KINDS.index(now) if now in KINDS else 0, why=[t("setup.android.why")])
        if i is None:
            return "stop"
        config.set_value("android_device", KINDS[i])
        outcome = _emulator() if KINDS[i] == "emulator" else _parts("phone") or _phone()
        if outcome != "skipped":
            return outcome


def android_holds() -> bool:
    """The device kind saved, harmonify's parts for it there; the emulator accelerated, a phone's USB rule
    installed (Linux)."""
    from harmonify.devices import emulator
    from harmonify.toolchain import android_sdk

    kind = config.value("android_device")
    if kind not in KINDS or android_sdk.device_parts(kind):
        return False
    if kind == "emulator":
        return emulator.accel()[0] is not None
    return sys.platform != "linux" or usb.rule_installed()


def _harmony_poll() -> matching.Device | None:
    return next((d for d in matching.listed("harmonyos", udids=True) if d.ready and d.udid), None)


class PhoneWait:
    """The phone wait's poll and hints (steps 9, 10). Driver words show only on a real sign: on Windows every
    PNP_EVERY polls without the phone Windows is asked for a device of that kind with a driver problem, and a sign
    once given is kept. Without one, after 30 s a neutral checklist (a cable that only charges is far likelier than a
    driver). Neither method opens anything: the link opens on O."""

    def __init__(self, kind: Literal["android", "harmonyos"]):
        self.kind = kind
        self.polls = 0
        self.sign: str | None = None  # Android: the driver page ("" for a maker without one); HarmonyOS: ""

    def poll(self) -> matching.Device | None:
        d = _harmony_poll() if self.kind == "harmonyos" else next(iter(_android_phones()), None)
        if d is not None or sys.platform != "win32" or self.sign is not None:
            return d
        self.polls += 1
        if not self.polls % PNP_EVERY:
            if self.kind == "android":
                self.sign = usb.android_driver_problem()
            elif usb.harmony_driver_problem():
                self.sign = ""
        return None

    def hints(self, waited: float) -> tuple[list[str], str]:
        if self.sign is not None:
            if self.kind == "harmonyos":
                return [t("setup.harmony.winusb")], host.system32("devmgmt.msc")
            page = t("setup.android.driver_link") if self.sign else t("setup.android.driver_other")
            return [t("setup.android.driver", page=page)], self.sign  # a page known: it is the link above
        if waited >= 30:
            return [t("setup.phone.checklist")], ""
        return [], ""


def harmony(ctx: Ctx) -> Outcome:
    """(Linux) the USB rule, then a wait for the phone (Esc goes on without it): its device ID noted for the signing
    files, the phone confirmed."""
    if not _rule(10):
        return "stop"
    w = PhoneWait("harmonyos")
    d = terminal.wait(t("setup.harmony.waiting"), w.poll, typed=False,
                      why=[t("setup.harmony.why"), t("setup.phone.step1"), t("setup.phone.step2"),
                           t("setup.harmony.step3"), *accessory()],
                      esc=t("setup.esc.go_on"), hints=w.hints)
    if not isinstance(d, matching.Device):
        terminal.note(t("setup.phone.later"))
        return "done"
    terminal.note(t("setup.harmony.udid", udid=d.udid))
    terminal.note(t("setup.harmony.udid_for", n=position(11)))
    _confirm(d)
    return "done"


def _developer() -> str:
    from harmonify.toolchain import xcode

    x = xcode.installed()
    return x.developer if x else ""


def _plugged():
    """The first iPhone plugged in with Developer Mode on, waited for (it restarts when Developer Mode is turned on)."""
    from harmonify.devices import iphone

    def first(ready: bool = False) -> iphone.Phone | None:
        return next((p for p in iphone.phones(_developer()) or [] if p.developer_mode or not ready), None)

    w = first() or terminal.wait(t("setup.iphone.waiting"), first, typed=False,
                                 why=[t("setup.iphone.step1"), t("setup.iphone.step2"), *accessory()])
    if isinstance(w, iphone.Phone) and not w.developer_mode:
        w = terminal.wait(t("setup.iphone.developer_mode", name=w.name), lambda: first(ready=True), typed=False,
                          why=[t("iphone.developer_mode.fix")])
    return w if isinstance(w, iphone.Phone) else None


def _team() -> tuple[str, str, bool] | None:
    from harmonify.ios import signing

    if not (found := signing.teams()):
        terminal.note(t("ios_sign.no_accounts.macos"))
        return None
    if len(found) == 1:
        return found[0]
    i = terminal.menu(t("setup.iphone.team.macos"), [name for _, name, _ in found], default=0)
    return None if i is None else found[i]


def _trusted(udid: str, name: str, bundle: str) -> bool:
    """Opens harmonify's app once; a team the iPhone doesn't trust yet: the steps, then one more try after Enter (each
    try shows a warning on the phone)."""
    from harmonify.devices import iphone

    code, out = iphone.devicectl(udid, "process", "launch", bundle)
    if code == 0:
        return True
    if iphone.UNTRUSTED not in out:
        terminal.note(t("setup.iphone.failed", name=name, reason=out.strip()[-300:]), err=True)
        return False
    if terminal.menu(t("setup.iphone.trust_back"), [t("setup.iphone.trusted")], default=0,
                     why=[t("setup.iphone.trust"), "", t("setup.iphone.trust_step1.macos"),
                          t("setup.iphone.trust_step2.macos")]) is None:
        return False
    code, out = iphone.devicectl(udid, "process", "launch", bundle)
    if code != 0:
        terminal.note(t("setup.iphone.untrusted"), err=True, keep=("harmonify config ios_device",))
    return code == 0


def _on_iphone() -> Outcome:
    from harmonify.devices import iphone
    from harmonify.ios import signing

    config.refuse_if_running("ios_device")  # before anything goes on the phone
    went = terminal.menu(t("setup.ios.ask"), [t("setup.ios.iphone"), t("setup.ios.simulator")],
                         why=[t("setup.iphone.limits.macos")], warn=[t(f"setup.iphone.limit{i}.macos") for i in range(1, 4)])
    if went is None:
        return "stop"
    if went == 1:
        to_simulator()
        return "done"
    if (phone := _plugged()) is None or (picked := _team()) is None:
        return "stop"
    team, free = picked[0], picked[2]
    try:
        with terminal.working(t("setup.iphone.installing", name=phone.name)):
            app = signing.anchor(team, phone.udid)
            code, out = iphone.devicectl(phone.udid, "install", "app", str(app))
    except config.ConfigError as e:
        terminal.note(terminal.error_text(e), err=True)
        return "stop"
    if code != 0:
        terminal.note(t("setup.iphone.failed", name=phone.name, reason=out.strip()[-300:]), err=True)
        return "stop"
    iphone.save({"udid": phone.udid, "name": phone.name, "team": team, "free": free})  # before the trust: setting back removes it
    if not _trusted(phone.udid, phone.name, signing.bundle_id(team, "anchor")):
        return "stop"
    config.set_value("ios_device", "iphone")
    terminal.note(t("setup.iphone.ready", name=phone.name))
    return "done"


def to_simulator() -> None:
    """Back to the Simulator: the iPhone cleared and harmonify's app off it, or, with the phone away, the user
    told to."""
    from harmonify.ios import device

    config.refuse_if_running("ios_device")  # before the app comes off the phone
    if name := device.forget_iphone():
        terminal.note(t("setup.iphone.anchor_left", name=name))
    config.set_value("ios_device", "simulator")


def ios() -> Outcome:
    """Where the original iOS app runs (ios_device): harmonify's own Simulator, or the customer's iPhone with
    harmonify's small app on it, signed by their Apple team in Xcode."""
    now = config.value("ios_device")
    i = terminal.menu(t("setup.ios.ask"), [t("setup.ios.simulator"), t("setup.ios.iphone")],
                      default=int(now == "iphone"), why=[t("setup.ios.why")])
    if i is None:
        return "stop"
    if i == 0:
        to_simulator()
        return "done"
    return _on_iphone()


STEPS = [
    Step(9, "setup.step.9", android, check=android_holds, required=True,
         answer=lambda: t(f"setup.answer.{config.get('android_device')[0]}")),
    Step(10, "setup.step.10", harmony, check=lambda: sys.platform != "linux" or usb.rule_installed(), required=True),
]
