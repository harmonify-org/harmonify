"""Giving harmonify the signing files: setup step 11, `harmonify config signing_files` and a signing pause's offers
all run these flows. Each returns None on Esc or when the user stops, and never times out: only an answer fixes it.
Passwords are typed hidden and go only to the password store. The customer's own files (give_signing_files,
give_profile), or files Huawei's DevEco CLI makes for them (make_signing_files)."""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from harmonify import config, doctor, messages, signing, signing_deveco, terminal, toolchain
from harmonify.cli.doctor import shown_lines
from harmonify.doctor import Line
from harmonify.messages import t
from harmonify.signing import Given, Key, Made, Profile, Trouble
from harmonify.devices import matching, servers
from harmonify.system import files, secret_store

# AppGallery Connect's "Requesting a Debug Profile": the step after the certificate
SIGNING_HELP_URL = {
    lang: f"https://developer.huawei.com/consumer/{part}/doc/app/agc-help-debug-profile-0000002248181278"
    for lang, part in (("en", "en"), ("zh", "cn"))
}
# AppGallery Connect's "Requesting a Debug Certificate": where the certificate request harmonify wrote goes
CERT_HELP_URL = {
    lang: f"https://developer.huawei.com/consumer/{part}/doc/app/agc-help-debug-cert-0000002283256797"
    for lang, part in (("en", "en"), ("zh", "cn"))
}
TRIES = 3
LOG = logging.getLogger("harmonify.system")  # migration.log's "system" part, when a pause runs a flow


def help_lines(bundle_hint: str | None, udid: str | None) -> list[str]:
    """What to do without signing files: Huawei's page, what to make, the phone's device ID and the bundle name to
    use (the app's ID in "a profile for each app" mode, else a name of the user's own)."""
    return [t("signing.help.page", url=SIGNING_HELP_URL[messages.language()]), t("signing.help.what"),
            t("signing.help.udid", udid=udid) if udid else t("signing.help.no_phone"),
            t("signing.help.bundle_app", bundle=bundle_hint) if bundle_hint else t("signing.help.bundle_own"),
            t("signing.help.later", command=signing.command())]


def _refused(e: config.ConfigError) -> None:
    """A dragged file macOS's privacy setting keeps harmonify out of: said, then asked again."""
    terminal.note(t(e.key, **e.params), err=True)


def _path(kind: str) -> Path | None:
    """A file path typed by the user; None for an empty answer."""
    while True:
        raw = terminal.text(t("signing.path", kind=kind))
        if not raw or not raw.strip():
            return None
        if e := config.unreadable(p := Path(terminal.answer_path(raw))):
            _refused(e)
        elif p.is_file():
            return p
        else:
            terminal.note(t("signing.not_file", path=p))


def _pick(title: str, kind: str, own: Sequence[tuple[str, object]]) -> Path | object | None:
    """One of `own` (label, object: the saved keys) or a file by its typed path, asked at once when nothing is saved;
    None on Esc or an empty path."""
    if not own:
        return _path(kind)
    i = terminal.menu(title, [label for label, _ in own] + [t("signing.other_file")], default=0)
    if i is None:
        return None
    return own[i][1] if i < len(own) else _path(kind)


def _plain(text: str) -> str:
    """`text` without control characters: names from the user's files never steer the terminal."""
    return "".join(c for c in text if c.isprintable())


def _password(prompt: str, check: Callable[[str], object], wrong: str, tries: str | None = None,
              ) -> tuple[str, object] | None:
    """Up to three tries of a hidden password that `check` accepts (anything but a Trouble). A Trouble other than a
    wrong password (the file isn't a key store) ends it at once. `tries`: the line after the third wrong one."""
    for _ in range(TRIES):
        pwd = terminal.secret(prompt) or ""
        if signing.refusal(pwd) is not None:
            terminal.note(t("signing.non_ascii"))
            continue
        if not isinstance(result := check(pwd), Trouble):
            return pwd, result
        if result.problem not in ("keystore_password", "key_password"):
            terminal.note(signing.describe(result), err=True)
            return None
        terminal.note(wrong)
    terminal.note(tries or t("signing.tries"))
    return None


def give_signing_files(hints: bool = True) -> Key | None:
    """The key store, its key, both passwords and the certificate; saved, and the key made the default. `hints=False`:
    the caller's screen already says how to make the files."""
    if hints:
        print(t("signing.make_yourself", url=CERT_HELP_URL[messages.language()]))
    keystore = _pick(t("signing.pick_keystore"), ".p12", _own_keys())
    if isinstance(keystore, Key):
        return _saved(keystore)
    if isinstance(keystore, tuple):
        return _waiting(*keystore)
    if not isinstance(keystore, Path):
        return None
    if (got := _ask_passwords(keystore)) is None:
        return None
    alias, key_pwd, store_pwd, public = got
    return _certificate_tail(keystore, alias, key_pwd, store_pwd, public, None, None)


def _ask_passwords(keystore: Path, alias: str | None = None) -> tuple[str, str, str, bytes] | None:
    """The customer's own key store: its password, the key (`alias`, else asked when there are several) and the key's
    password, each checked; with the key's public key."""
    got = _password(t("signing.keystore_pwd"), lambda pwd: signing.aliases(keystore, pwd),
                    t("signing.keystore_pwd_wrong"))
    if got is None:
        return None
    store_pwd, names = got
    assert isinstance(names, list)
    if alias is not None:
        if not signing.named(names, alias):  # the saved copy no longer holds it
            terminal.note(signing.describe(Trouble("alias_missing")), err=True)
            return None
        key_alias = alias
    elif not names:
        terminal.note(t("signing.no_alias"))
        return None
    elif len(names) == 1:
        key_alias = names[0]
        terminal.note(t("signing.one_alias", alias=_plain(key_alias)))
    elif (i := terminal.menu(t("signing.pick_alias"), [_plain(n) for n in names])) is None:
        return None
    else:
        key_alias = names[i]
    got = _password(t("signing.key_pwd"),
                    lambda pwd: signing.key_public(keystore, key_alias, pwd or store_pwd, store_pwd),
                    t("signing.key_pwd_wrong", alias=_plain(key_alias)))
    if got is None:
        return None
    key_pwd, public = got
    assert isinstance(public, bytes)
    return key_alias, key_pwd or store_pwd, store_pwd, public  # Enter: the key store's password, as DevEco makes them


def _remove(path: Path) -> None:
    try:
        files.remove_tree(path)
    except OSError as e:
        LOG.info(f"couldn't delete {path.name}: {type(e).__name__}")


Verdict = Literal["yes", "old", "other", "not_yet"]


def _counts(cert: Path, public: bytes, old: Key | None, now: datetime) -> tuple[Verdict, datetime | None]:
    """Whether `cert` is the certificate to save for this key, with its end: "not_yet" while it is empty or can't be
    read (still downloading), "other" for another key's, "old" when it is expired or, renewing the saved key `old`,
    no newer than the certificate saved (that one, or an earlier one still valid). The file is read once."""
    try:
        data = signing._capped(cert)
    except OSError:
        return "not_yet", None
    except signing.SigningSetupError:  # over 1 MB: no certificate
        return "other", None
    if not data:
        return "not_yet", None
    if (found := signing.leaf_in(data, public)) is None:
        return "other", None
    ends = found.not_valid_after_utc
    if ends <= now or (old is not None and ends <= old.cert_not_after):
        return "old", ends
    return "yes", ends


def _tell(cert: Path, verdict: Verdict, ends: datetime | None, csr: Path | None, store: str, alias: str) -> None:
    """The line for a certificate that doesn't count; the path is asked again."""
    if verdict == "old" and ends is not None:
        terminal.note(t("signing.cert_old", file=terminal.short_path(cert), date=signing.day(ends)))
    elif verdict == "not_yet":
        terminal.note(t("signing.cert_empty", file=terminal.short_path(cert)))
    elif csr is not None:
        terminal.note(t("signing.cert_other_key", file=terminal.short_path(cert), csr=csr.name))
    else:
        terminal.note(t("signing.cert_not_key", cert=cert.name, alias=_plain(alias), keystore=_plain(store)))


def _ask_cert(public: bytes, old: Key | None, csr: Path | None, store: str, alias: str) -> Path | None:
    """The certificate for this key, by the path the user drags or types; one that doesn't count is said and asked
    again (`store`: the key store's name as the customer knows it). None on Esc."""
    if csr is None:
        prompt = t("signing.cert_waiting")
    else:  # a renewal takes the passwords from the password store: nothing is asked again
        prompt = t("signing.renew.waiting" if old is not None else "signing.make.waiting", command=signing.command())
    while True:
        if (got := terminal.wait(prompt, lambda: None)) is None:
            return None
        p = Path(terminal.answer_path(got))
        if e := config.unreadable(p):
            _refused(e)
            continue
        if not p.is_file():
            terminal.note(t("signing.not_file", path=p))
            continue
        verdict, ends = _counts(p, public, old, datetime.now(timezone.utc))
        if verdict == "yes":
            return p
        _tell(p, verdict, ends, csr, store, alias)


def _certificate_tail(store: Path, alias: str, key_pwd: str, store_pwd: str, public: bytes, made: Made | None,
                      old: Key | None, *, first: bool = False, name: str | None = None) -> Key | None:
    """The certificate for this key, then the save. For a key harmonify made (`made`): its certificate request is
    written again first, with the AppGallery Connect steps. `old`: the saved key being renewed; only a certificate
    newer than its own counts. `first`: the store was just made, and is deleted when its request can't be written.
    `name`: the file name a saved copy keeps (the customer's own key store, renewed from harmonify's copy)."""
    csr = None
    if made is not None:
        if isinstance(got := signing.write_csr(store, store_pwd, public, Path(made.name).stem), Trouble):
            print(signing.describe(got))
            if first:
                _remove(store)
            return None
        csr = got
        terminal.note(t("signing.make.done", csr=csr))
        terminal.note(t("signing.make.agc", csr=csr.name, url=CERT_HELP_URL[messages.language()]))
    if made is None and old is not None:  # the customer's own key: their own request, never ours
        terminal.note(t("signing.renew_own"))
    cert = _ask_cert(public, old, csr, name or store.name, alias)
    if cert is None:
        return None
    try:
        key = signing.save_key(store, alias, cert, key_pwd, store_pwd, made=made, name=name)
        # a renewal's store is harmonify's own copy: never recorded as a file the customer gave
        signing.set_defaults(key.kid, given=Given(cert=cert, keystore=store if old is None else None))
    except signing.SigningSetupError as e:
        terminal.note(signing.describe(e.trouble) if e.trouble else str(e), err=True)
        return None
    except secret_store.SecretStoreError as e:
        LOG.info(f"the signing passwords couldn't be saved: {e}")  # the store's English reason: the log only
        terminal.note(t("secrets.fail", store=doctor._store()), err=True)
        return None
    if made is not None and old is None:  # a made/ store: saved under keys/ now (a renewal's store is that copy).
        _remove(store)  # never resolved: a link there is removed itself, never followed
    return key


def _made_password(store: Path, kid: str | None) -> tuple[str, bytes, bool] | None:
    """The password of a key store harmonify made (one for store and key), its public key, and whether it was asked:
    the stored one for the saved key `kid` when it still opens the store, else asked. A key still waiting (no `kid`)
    names the way out when its password is lost."""
    if kid is not None:
        try:
            pwd = secret_store.get(f"{signing.KEY_PWD}/{kid}")
        except secret_store.SecretStoreError:
            pwd = None
        if pwd and isinstance(public := signing.key_public(store, signing.MADE_ALIAS, pwd, pwd), bytes):
            return pwd, public, False
    tries = None if kid is not None else t("signing.made_tries", command=signing.command(),
                                           url=CERT_HELP_URL[messages.language()])
    got = _password(t("signing.made_pwd"), lambda p: signing.key_public(store, signing.MADE_ALIAS, p, p),
                    t("signing.key_pwd_wrong", alias=signing.MADE_ALIAS), tries)
    if got is None:
        return None
    pwd, public = got
    assert isinstance(public, bytes)
    return pwd, public, True


def _waiting(store: Path, made: Made) -> Key | None:
    """A key harmonify made that still waits for its certificate, picked: continued (its password), or forgotten when
    its password is lost (harmonify's own, never used to sign), then the picker again."""
    i = terminal.menu(t("signing.made_which", date=_on(made)),
                      [t("signing.made_continue", date=_on(made)), t("signing.made_forget")], default=0)
    if i is None:
        return None
    if i == 0:
        return resume(store, made)
    _remove(store)
    terminal.note(t("signing.made_new_note"))
    return give_signing_files()


def resume(store: Path, made: Made) -> Key | None:
    """A key harmonify made that waits for its certificate: its password once, then the certificate step."""
    if (got := _made_password(store, None)) is None:
        return None
    pwd, public, _ = got
    return _certificate_tail(store, signing.MADE_ALIAS, pwd, pwd, public, made, None)


def renew(key: Key) -> Key | None:
    """A saved key harmonify made, for a new certificate: the same key, a fresh certificate request."""
    store = signing.key_dir(key.kid) / "keystore.p12"
    if (got := _made_password(store, key.kid)) is None:
        return None
    pwd, public, _ = got
    return _certificate_tail(store, signing.MADE_ALIAS, pwd, pwd, public, key.made, key)


def _saved(key: Key) -> Key | None:
    """A saved key, picked again (a new phone, a new profile, the profile mode): kept as it is while its certificate
    is good, so no certificate is used up; asked when it ends soon; else a new certificate: a key harmonify made
    writes a new request first, the customer's own key store waits for the certificate they bring (never a request
    of harmonify's)."""
    now = datetime.now(timezone.utc)
    renewing = key.cert_not_after <= now
    if not renewing and signing.expires_soon(key, None, now) is not None:
        until = signing.day(key.cert_not_after)
        i = terminal.menu(t("signing.made_soon", until=until),
                          [t("signing.made_renew"), t("signing.made_keep", until=until)], default=0)
        if i is None:
            return None
        renewing = i == 0
    if renewing and key.made is not None:
        return renew(key)
    store = signing.key_dir(key.kid) / "keystore.p12"
    if (got := _stored_passwords(key, store)) is None:  # the stored passwords, checked
        return None
    key_pwd, store_pwd, public, asked = got
    if renewing:
        return _certificate_tail(store, key.alias, key_pwd, store_pwd, public, None, key, name=key.keystore_name)
    if asked:  # they were missing or no longer open it: the typed ones are kept
        try:
            secret_store.put(f"{signing.KEY_PWD}/{key.kid}", key_pwd)
            secret_store.put(f"{signing.KEYSTORE_PWD}/{key.kid}", store_pwd)
        except secret_store.SecretStoreError as e:
            LOG.info(f"the signing passwords couldn't be saved: {e}")
            terminal.note(t("secrets.fail", store=doctor._store()), err=True)
            return None
    if (signing.state() or {}).get("key") != key.kid:
        signing.set_defaults(key.kid)
    return key


def _stored_passwords(key: Key, store: Path) -> tuple[str, str, bytes, bool] | None:
    """A saved key's passwords (key, key store), its public key and whether they were asked: the stored ones when
    they still open its saved copy, else asked once (one password for a key harmonify made)."""
    if key.made is not None:
        if (got := _made_password(store, key.kid)) is None:
            return None
        return got[0], got[0], got[1], got[2]
    try:
        key_pwd = secret_store.get(f"{signing.KEY_PWD}/{key.kid}")
        store_pwd = secret_store.get(f"{signing.KEYSTORE_PWD}/{key.kid}")
    except secret_store.SecretStoreError:
        key_pwd = store_pwd = None
    if key_pwd and store_pwd and isinstance(
            public := signing.key_public(store, key.alias, key_pwd, store_pwd), bytes):
        return key_pwd, store_pwd, public, False
    if (asked := _ask_passwords(store, key.alias)) is None:
        return None
    return asked[1], asked[2], asked[3], True


def _on(made: Made) -> str:
    return signing.day(datetime.fromtimestamp(made.on, timezone.utc))


def _own_keys() -> list[tuple[str, object]]:
    """The saved keys for the picker: harmonify's own waiting for their certificate ((path, Made), newest first), then
    its saved ones (Key), then the customer's own saved key stores (Key); only the newest copy of each (a renewal
    keeps the old copy until it is confirmed)."""
    out: list[tuple[str, object]] = [(t("signing.made_waiting", date=_on(made)), (path, made))
                                     for path, made in signing.waiting_keys()]
    newest: dict[str, tuple[float, Key]] = {}
    keys = signing.signing_dir() / "keys"
    for d in sorted(keys.iterdir()) if keys.is_dir() else []:
        if (key := signing.key_facts(d.name)) is None or key.made is None or not (d / "keystore.p12").is_file():
            continue
        added = signing._json(d / "key.json").get("added")
        added = added if isinstance(added, (int, float)) else 0.0
        if key.made.name not in newest or added > newest[key.made.name][0]:
            newest[key.made.name] = (added, key)
    now = datetime.now(timezone.utc)
    for _, key in sorted(newest.values(), key=lambda v: v[0], reverse=True):
        assert key.made is not None
        label = "signing.made_expired" if key.cert_not_after <= now else "signing.made_saved"
        out.append((t(label, date=_on(key.made), until=signing.day(key.cert_not_after)), key))
    for key in _saved_own(now):
        label = "signing.own_expired" if key.cert_not_after <= now else "signing.own_saved"
        out.append((t(label, name=_plain(key.keystore_name), alias=_plain(key.alias),
                      until=signing.day(key.cert_not_after)), key))
    return out


def _saved_own(now: datetime) -> list[Key]:
    """The customer's own key stores saved under keys/, newest first: one entry per key store and key (a new
    certificate for the same key keeps the old copy until it is confirmed)."""
    newest: dict[tuple[str, str], tuple[float, Key]] = {}
    keys = signing.signing_dir() / "keys"
    for d in sorted(keys.iterdir()) if keys.is_dir() else []:
        if (key := signing.key_facts(d.name)) is None or key.made is not None or key.auto:
            continue  # files DevEco CLI made are made again, never picked: it makes a new key each time
        try:
            same = (signing._sha256(signing._capped(d / "keystore.p12")), key.alias)
        except (OSError, signing.SigningSetupError):  # not saved whole: never offered
            continue
        added = signing._json(d / "key.json").get("added")
        added = added if isinstance(added, (int, float)) else 0.0
        if same not in newest or added > newest[same][0]:
            newest[same] = (added, key)
    return [k for _, k in sorted(newest.values(), key=lambda v: v[0], reverse=True)]


def _new_password() -> str | None:
    """A new key's password, typed twice and kept to Huawei's rule; asked until it is, None on Esc."""
    print(t("signing.make.intro"))
    while True:
        if (pwd := terminal.secret(t("signing.make.pwd"), esc_cancels=True)) is None:
            return None
        if (why := signing.password_problem(pwd)) is not None:
            terminal.note(t("signing.make.pwd_weak") if why == "weak" else t("signing.non_ascii"))
            continue
        if (again := terminal.secret(t("signing.make.pwd_again"), esc_cancels=True)) is None:
            return None
        if again == pwd:
            return pwd
        terminal.note(t("signing.make.pwd_differs"))


def _dont_have() -> Key | None:
    """"I don't have signing files yet": harmonify makes the key (a key it made still waiting is continued, or deleted
    for a new one). Not offered yet; a waiting key whose password is lost is forgotten from the picker instead
    (_waiting)."""
    if waiting := signing.waiting_keys():
        path, made = waiting[0]
        i = terminal.menu(t("signing.made_which", date=_on(made)),
                          [t("signing.made_continue", date=_on(made)), t("signing.made_new")], default=0)
        if i is None:
            return None
        if i == 0:
            return resume(path, made)
        _remove(path)
        terminal.note(t("signing.made_new_note"))
    if (pwd := _new_password()) is None:
        return None
    if isinstance(got := signing.make_key(pwd), Trouble):
        print(signing.describe(got))
        return None
    store, public = got
    return _certificate_tail(store, signing.MADE_ALIAS, pwd, pwd, public, Made(store.name, time.time()), None,
                             first=True)


def give_profile(key: Key, bundle: str | None = None, udid: str | None = None, serial: str | None = None,
                 hint: str | None = None, phone: Callable[[], str | None] | None = None) -> Profile | None:
    """A debug profile made for `key`'s certificate, by the path the user drags or types; for `bundle` when one is
    recorded (any bundle when None), listing the phone `udid` (serial `serial`) when given. Saved; in "one
    profile for all apps" mode made the default. A refused profile is never copied in. `hint`: the bundle name the
    help suggests (the app's ID). `phone`: the device ID of a HarmonyOS phone plugged in meanwhile, shown once there
    (setup). None on Esc."""
    help_text = "\n".join(help_lines(bundle or hint, udid))  # behind ?: only the drag line shows
    plugged: list[str] = []

    def poll() -> None:
        if not udid and not plugged and phone is not None and (found := phone()):
            plugged.append(found)

    def hints(_waited: float) -> tuple[list[str], str]:
        return [t("signing.help.udid", udid=u) for u in plugged], ""

    while True:
        if (got := terminal.wait(t("signing.profile_path"), poll, more=help_text, hints=hints)) is None:
            return None
        path = Path(terminal.answer_path(got))
        if e := config.unreadable(path):
            _refused(e)
            continue
        if not path.is_file():
            terminal.note(t("signing.not_file", path=path))
            continue
        try:
            facts = signing.profile_facts(path)
            if bundle and facts.bundle != bundle:
                terminal.note(t("signing.other_bundle", other=facts.bundle, bundle=bundle))
                continue
            profile = signing.save_profile(path, key)
        except signing.SigningSetupError as e:
            terminal.note(signing.describe(e.trouble) if e.trouble else str(e), err=True)
            continue
        _show_checks(key, profile, udid, serial)
        if signing.mode() == "shared":
            try:
                signing.set_defaults(pid=profile.pid, given=Given(profile=path))
            except signing.SigningSetupError as e:  # newer files were given meanwhile (another flow)
                terminal.note(signing.describe(e.trouble) if e.trouble else str(e), err=True)
                return None
            terminal.note(t("signing.saved", bundle=profile.bundle))
        return profile


def _show_checks(key: Key, profile: Profile, udid: str | None, serial: str | None) -> None:
    ends = signing.day(min(key.cert_not_after, profile.not_after))
    lines = [Line("ok", t("signing.ok_together")), Line("ok", t("signing.valid_until", date=ends))]
    keep = [signing.command(), *([udid] if udid else [])]
    if not udid:
        lines.append(Line("warn", t("signing.no_phone_check")))
    elif udid in profile.udids:
        lines.append(Line("ok", t("signing.phone_in", serial=serial or signing.short(udid))))
    else:
        lines.append(Line("warn", t("signing.phone_not_in", serial=serial or signing.short(udid), udid=udid),
                          t("signing.phone_not_in.fix", command=signing.command())))
    terminal.note("\n".join(shown_lines(lines, keep=keep)), keep=keep)  # setup: on the next screen, not wiped by it


def harmony_phone(wait: bool = False, provider: str | None = None) -> tuple[str, str] | None:
    """(serial, device ID) of the HarmonyOS phone the signing files are for: a connected migration phone, else a
    connected one the customer confirms now, with the migration's own question. `wait`: until there is one,
    saying why each listed phone isn't used; None on Esc. Without it, None when there is none now. `provider`: where
    the question says the screenshots go, a migration's own AI provider; else the settings' AI's."""
    from harmonify.ai import backend

    provider = provider or backend.get(config.get("ai")[0]).provider
    declined: set[str] = set()
    why: list[str] = []
    said: list[str] = []

    def listed() -> list[matching.Device]:
        """The phones the pick may use or ask about (device ID read); `why` gets a line for each one it can't."""
        server = doctor._server("hdc", servers.hdc_port())  # started here, with the customer's own home
        trouble = server if isinstance(server, list) else []
        found = matching.listed("harmonyos", udids=True) if not trouble else []
        trouble = trouble + [x for x in doctor._devices({d.serial: d.state for d in found}, "connected", "phone.ok",
                                                        "HarmonyOS") if x.mark != "ok"]
        why[:] = [". ".join(filter(None, (x.text.rstrip("."), x.fix))) for x in trouble]
        why.extend(t("device.no_udid", serial=d.serial) for d in found if d.ready and not d.udid)
        why.extend(t("device.declined", serial=d.serial) for d in found if d.serial in declined)
        return [d for d in found if d.udid]

    def poll() -> bool | None:
        ready = any(matching._usable(d, "phone") and d.serial not in declined for d in listed())
        if terminal._frame is None and (new := [line for line in why if line not in said]):
            print("\n".join(new), flush=True)  # outside setup's screen nothing draws the hints: each said once
            said.extend(new)
        return ready or None

    while True:
        now = set(declined)  # pick forgets a no once the phone isn't listed: here a no lasts the flow
        d = matching.pick("harmonyos", "phone", listed(), now, provider=provider, pick_title=t("signing.pick_phone"))
        declined |= now
        if d is not None:
            return d.serial, d.udid
        if not wait or terminal.wait(t("signing.auto.phone"), poll, typed=False, why=[t("signing.auto.phone.why")],
                                     esc=t("term.esc"), hints=lambda waited: (why, "")) is None:
            return None


def make_signing_files(bundle: str | None = None, *, locked: bool = False, phone: tuple[str, str] | None = None,
                       provider: str | None = None) -> tuple[Key, Profile] | None:
    """Signing files made for the customer through Huawei's DevEco CLI (signing_deveco): what it takes is said first
    (a download, their Huawei ID in the browser, DevEco CLI's privacy statement) and asked, then the phone, the
    sign-in and the files, saved as the defaults. Only with one profile for all apps: whether an earlier app's files
    outlive the next ones is not known, so a profile for each app is refused here and in the setting. `bundle`: the
    bundle name a migration recorded; else the default profile's (the apps migrated so far keep installing), else the
    app template's. None when the customer stops or the tool refuses, said in plain words. `locked`: the caller holds
    the shared lock (a migration's pause, install). `phone`: the (serial, device ID) the caller makes them for,
    already plugged in; else harmony_phone's, waited for (`provider`: as there). What it says goes to the screen,
    never to stderr: under a migration's screen that is the log, and the tool's own words may name the account."""
    from harmonify.migration import index
    from harmonify.toolchain import deveco_cli

    if signing.mode() == "per_app":
        terminal.note(t("signing.auto.per_app"))
        return None
    try:  # what the tool and the save need, before a download or a certificate in the account that can't be kept
        config.harmonyos_tools_dir()
        config.java_home()
        program = deveco_cli.installed()
    except config.ConfigError as e:  # no tools yet, or the tool folder breaks a rule: doctor's words
        terminal.note(terminal.error_text(e))
        return None
    if (why := secret_store.available()) is not None:
        LOG.info(f"no password store for the signing passwords: {why}")
        terminal.note(t("secrets.fail", store=doctor._store()))
        return None
    signing.sweep_leftovers()  # a home a killed harmonify left an hour ago or more, with whatever sign-in it held
    why = [t("signing.auto.why"), t("signing.auto.accounts")]
    if program is None:
        why.append(t("signing.auto.download", size=toolchain.size(deveco_cli.download_size(), up=True)))
    # Esc here, and in the waits below, leaves the making, not setup: the footer says so
    if terminal.menu(t("signing.auto.ask"), [t("term.yes"), t("term.no")], default=0, why=why,
                     warn=[t("signing.auto.privacy", url=signing_deveco.PRIVACY)], esc=t("term.esc")) != 0:
        return None
    try:
        if program is None:
            with contextlib.ExitStack() as held:
                if not locked:
                    held.enter_context(index.shared("signing files"))
                program = deveco_cli.install()
    except config.ConfigError as e:
        terminal.note(terminal.error_text(e))
        return None
    if phone is None:
        # the phones first: DevEco CLI puts every plugged-in one in the profile, and hdc's server starts here with
        # the customer's own home (started by the tool, the phone would ask to be trusted again)
        if (phone := harmony_phone(wait=True, provider=provider)) is None:
            return None
    serial, udid = phone
    if bundle is None and (now := signing.saved_profile((signing.state() or {}).get("profile"))) is not None:
        bundle = now.bundle
    argv, links = [str(part) for part in program], []

    def opened(url: str) -> None:
        links.append(url)
        terminal.open_link(url)
        if terminal._frame is None:  # in setup's screen it is drawn under the wait line instead
            print(t("signing.auto.link", url=url), flush=True)

    try:
        with signing_deveco.home() as home:
            with signing_deveco.SignIn(argv, home, opened) as sign_in:
                if terminal.wait(t("signing.auto.sign_in"), sign_in.poll, every=0.5, typed=False,
                                 why=[t("signing.auto.sign_in.why")], esc=t("term.esc"),
                                 hints=lambda waited: ([], links[-1] if links else "")) is None:
                    return None
            terminal.page([t("signing.auto.making")], keep_notes=True)
            key, profile = signing_deveco.make(argv, home, bundle, udid)
    except signing_deveco.Refused as e:
        LOG.info(f"DevEco CLI refused: {e.reason}")  # its own words may name the account: the screen only
        terminal.note(t(f"signing.auto.refused.{e.reason}", said=e.said))
        return None
    except signing.SigningSetupError as e:
        terminal.note(signing.describe(e.trouble) if e.trouble else str(e))
        return None
    except secret_store.SecretStoreError as e:
        LOG.info(f"the signing passwords couldn't be saved: {e}")
        terminal.note(t("secrets.fail", store=doctor._store()))
        return None
    _show_checks(key, profile, udid, serial)
    terminal.note(t("signing.saved", bundle=profile.bundle))
    return key, profile


def ask_signing_files(bundle: str | None = None, *, locked: bool = False, phone: tuple[str, str] | None = None,
                      provider: str | None = None) -> Key | None:
    """Who makes the signing files: DevEco CLI for the customer (first: nothing to make by hand), or the customer
    (give_signing_files). `bundle`, `locked`, `phone`, `provider`: as make_signing_files."""
    i = terminal.menu(t("signing.which"), [t("signing.auto.offer"), t("signing.own.offer")], default=0,
                      about=[t("signing.auto.about"), t("signing.own.about")])
    if i is None:
        return None
    if i == 1:
        return give_signing_files()
    made = make_signing_files(bundle, locked=locked, phone=phone, provider=provider)
    return made[0] if made is not None else None


def give_pair(key: Key, bundle: str | None = None, udid: str | None = None, serial: str | None = None,
              hint: str | None = None, provider: str | None = None) -> tuple[Key, Profile] | None:
    """An updated profile for `key`, for a caller that records the pair and holds the shared lock: files DevEco CLI
    made are made again (with a new key: the tool makes one each time), any other key waits for the profile the
    customer brings (give_profile)."""
    if key.auto:
        return make_signing_files(bundle, locked=True, phone=(serial, udid) if serial and udid else None,
                                  provider=provider)
    profile = give_profile(key, bundle=bundle, udid=udid, serial=serial, hint=hint)
    return (key, profile) if profile is not None else None


def pick_mode() -> str:
    """profile_mode, asked with one line on what each means; Esc keeps the current one."""
    modes = ("shared", "per_app")
    now = signing.mode()
    i = terminal.menu(t("signing.pick_mode"), [t("signing.mode_shared"), t("signing.mode_per_app")],
                      default=modes.index(now) if now in modes else 0)
    if i is not None and modes[i] != now:
        config.set_value("profile_mode", modes[i])
    return now if i is None else modes[i]


def config_flow() -> None:
    """`harmonify config signing_files`: who makes the files; for the customer's own, the files, the profile mode
    and, for one profile for all apps, the profile."""
    key = ask_signing_files()
    if key is None or key.auto:  # made for them: the profile came with the key
        return
    if pick_mode() == "shared":  # Esc keeps a default profile made for this certificate (set_defaults kept it)
        serial, udid = harmony_phone() or (None, None)
        give_profile(key, udid=udid, serial=serial)
    else:
        print(t("signing.saved_per_app"))
