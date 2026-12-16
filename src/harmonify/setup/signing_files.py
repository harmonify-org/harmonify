"""Setup step 11: the signing files, through the signing flows only. It asks who makes them: harmonify, through
Huawei's DevEco CLI and the customer's Huawei ID (first), the customer (the how-to behind ?), or later. Their
own files are each given by the path the user drags or types, harmonify never looks in Downloads itself. While it
asks for the profile it shows the HarmonyOS phone's device ID as soon as one is plugged in."""

from __future__ import annotations

from datetime import datetime, timezone

from harmonify import config, doctor, messages, signing, terminal
from harmonify.cli import signing_flow
from harmonify.messages import printable, t
from harmonify.setup import Ctx, Outcome, Step
from harmonify.setup.devices import _harmony_poll, accessory
from harmonify.system import secret_store


def _passwords(kid: str) -> bool:
    """Both of the key's passwords are in the password store; a store that can't answer counts as having them, as
    doctor does (a locked store is its own line, not a reason to ask for the files again)."""
    try:
        return secret_store.has(f"{signing.KEY_PWD}/{kid}") and secret_store.has(f"{signing.KEYSTORE_PWD}/{kid}")
    except secret_store.SecretStoreError:
        return True


def holds() -> bool:
    """The default files pass the signing quick check (no password, no Java) and their passwords are stored; a profile
    for each app: the key's saved copies, an unexpired certificate and the passwords."""
    found = doctor._signing_files()
    if found is None:
        return False
    key, profile = found
    if profile is not None:
        ok = not signing.quick_check(key, profile)
    else:
        copies = (signing.key_dir(key.kid) / "keystore.p12", signing.key_dir(key.kid) / "cert.cer")
        ok = all(p.is_file() for p in copies) and key.cert_not_after > datetime.now(timezone.utc)
    return ok and _passwords(key.kid)


def _answer() -> str:
    found = doctor._signing_files()
    if found is None:
        return ""
    key, profile = found
    return f"{printable(key.keystore_name)} ({signing_flow._plain(key.alias)})" + (f", {printable(profile.name)}" if profile else "")


def _udid() -> str | None:
    d = _harmony_poll()
    return d.udid if d else None


def signing_files(ctx: Ctx) -> Outcome:
    """The key store, its key and certificate, the profile mode and (one profile for all apps) the profile; with no
    phone connected, the phone check is shown once one is plugged in (Esc goes on)."""
    if holds():  # also without a marker: files given through `harmonify config signing_files`, or before a kill
        keep = terminal.confirm(t("setup.keep", value=_answer()), default=True)
        if keep is None:
            return "stop"
        if keep:
            return "done"
    choice: int | None = 0
    while True:
        d = _harmony_poll()
        choice = terminal.menu(
            t("signing.which"), [t("signing.auto.offer"), t("signing.own.offer"), t("setup.later")], default=choice,
            why=[t("setup.sign.why")], about=[t("signing.auto.about"), t("signing.own.about"), ""],
            more="\n".join([t("setup.sign.deveco"), *signing_flow.help_lines(None, d.udid if d else None)]),
            more_item=t("setup.sign.how"), link=signing_flow.SIGNING_HELP_URL[messages.language()])
        if choice != 0:
            break
        if signing_flow.make_signing_files() is not None:
            return "done" if holds() else "stop"
        choice = 1  # refused or stopped (said above the question): their own files are the way on
    if choice != 1:
        return "stop"
    key = signing_flow.give_signing_files(hints=False)  # None only on Esc: the certificate wait is inside the flow
    if key is None:
        return "stop"
    if signing_flow.pick_mode() != "shared":
        terminal.note(t("signing.saved_per_app"))
        return "done" if holds() else "stop"
    d = _harmony_poll()
    profile = signing_flow.give_profile(key, udid=d.udid if d else None, serial=d.serial if d else None, phone=_udid)
    if not isinstance(profile, signing.Profile):
        return "stop"
    if d is None and (d := terminal.wait(t("setup.harmony.waiting"), _harmony_poll, typed=False,
                                         why=[t("setup.harmony.why"), t("setup.phone.step1"), t("setup.phone.step2"),
                                              t("setup.harmony.step3"), *accessory()],
                                         esc=t("setup.esc.go_on"))) is not None:
        signing_flow._show_checks(key, profile, d.udid, d.serial)  # the phone check, now that one is here
    return "done" if holds() else "stop"


def project_signing(ctx: Ctx) -> Outcome:
    """Whether a finished project gets the signing files, asked once: an install that never answered it is asked
    at its next migrate. Yes first, then the saved answer."""
    i = terminal.menu(t("setup.project_signing.ask"), [t("setup.project_signing.yes"), t("setup.project_signing.no")],
                      default=1 if config.value("project_signing") == "off" else 0,
                      why=[t("setup.project_signing.why")], done=t("setup.project_signing.done"),
                      warn=[t("setup.project_signing.passwords"), t("setup.project_signing.sharing")])
    if i is None:
        return "stop"
    config.set_value("project_signing", "off" if i else "on")
    return "done"


STEPS = [Step(11, "setup.step.11", signing_files, check=holds, required=True,
         answer=lambda: (f := doctor._signing_files()) and printable(f[0].keystore_name) or ""),
         Step(17, "setup.step.17", project_signing, check=lambda: config.value("project_signing") in config.ON_OFF,
              required=True,
              answer=lambda: t("setup.project_signing.on") if config.value("project_signing") == "on" else "")]
