"""harmonify making the key and certificate request itself (keytool), and the certificate step after it.
Throwaway keys only."""

import hashlib
import json
import os
import stat
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.x509.oid import NameOID

from harmonify import config, signing, terminal
from harmonify.cli import signing_flow
from harmonify.messages import t
from harmonify.signing import Key, Made, Trouble
from harmonify.system import host, secret_store

AWK = ' pa ss"wo\\rd#1 '  # ASCII; leading and trailing spaces, a quote, a backslash, a hash


def test_make_key_and_csr_keep_the_password_off_argv(hap_tool, monkeypatch, tmp_path):
    monkeypatch.setattr(host, "downloads_dir", lambda: tmp_path / "dl")
    calls, real = [], subprocess.run
    monkeypatch.setattr(signing.subprocess, "run", lambda argv, **k: calls.append(argv) or real(argv, **k))
    store, public = signing.make_key(AWK)
    assert store.parent == signing.made_dir()
    csr = signing.write_csr(store, AWK, public, store.stem)
    assert csr == tmp_path / "dl" / f"{store.stem}.csr"
    if os.name != "nt":
        assert stat.S_IMODE(store.stat().st_mode) == stat.S_IMODE(csr.stat().st_mode) == 0o600
    assert signing.csr_public(csr) == public == signing.key_public(store, "harmonify", AWK, AWK)
    assert not any(AWK.strip() in " ".join(map(str, a)) for a in calls)
    own = tmp_path / "张三" / "mine.p12"  # a customer's store under a path Java can't read
    own.parent.mkdir()
    own.write_bytes(store.read_bytes())
    monkeypatch.setattr(config, "java_unreadable", lambda p, **k: str(p).startswith(str(own.parent)))
    calls.clear()
    argfiles, real_pf = [], signing._private_file
    monkeypatch.setattr(signing, "_private_file", lambda path, data: argfiles.append(data.decode() if isinstance(data, bytes) else data) or real_pf(path, data))
    assert signing.aliases(own, AWK) == ["harmonify"]
    assert signing.key_public(own, "harmonify", AWK, AWK) == public
    assert not any(str(own.parent) in " ".join(map(str, a)) for a in calls)
    hap_args = [x for x in argfiles if "generate-csr" in x]  # hap-sign-tool's argument file
    assert hap_args and all(str(own.parent) not in x and "keystore.p12" in x for x in hap_args)
    assert not any(AWK.strip() in " ".join(map(str, a)) for a in calls)
    assert not any(any(Path(p).glob(signing.PREFIX + "*")) for p in signing._temp_parents())


def test_a_waiting_made_key_is_exported_by_uninstall():
    signing._folder("made")
    (signing.made_dir() / "harmonify-key-20261027-120000.p12").write_bytes(b"x")
    assert "harmonify-key-20261027-120000.p12" in [n for _, n in signing.saved_files()]
    assert [p.name for p, _ in signing.waiting_keys()] == ["harmonify-key-20261027-120000.p12"]


# the certificate step's tests run keyless: key_public, the certificate request and the save are stubbed

PWD = "Pass-word1"


def _cert(key, *, before, after):
    """A self-signed certificate for `key`, valid from `before` days ago to `after` days ahead (DER)."""
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "harmonify")])
    now = datetime.now(timezone.utc)
    return x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()) \
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=before)) \
        .not_valid_after(now + timedelta(days=after)).sign(key, hashes.SHA256()).public_bytes(Encoding.DER)


@pytest.fixture
def step(monkeypatch, tmp_path):
    """The certificate step's fakes: one EC key whose password is PWD; the certificate question is answered with the
    paths in `typed`, then a new certificate for it."""
    dl = tmp_path / "dl"
    dl.mkdir()
    monkeypatch.setattr(host, "downloads_dir", lambda: dl)
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    s = SimpleNamespace(dl=dl, key=key, new_cer=dl / "new.cer", prompts=[], csr_calls=[], saved=[], waited=[], typed=[])
    monkeypatch.setattr(signing, "key_public", lambda store, alias, kp, sp: public if kp == sp == PWD
                        else Trouble("key_password", {"alias": alias}))
    monkeypatch.setattr(signing, "write_csr", lambda store, pwd, pub, stem: s.csr_calls.append(stem) or dl / f"{stem}.csr")

    def save(*a, **kw):
        s.saved.append((a, kw))
        return Key("f" * 16, a[1], "", datetime.now(timezone.utc), "k.p12", "c.cer")

    monkeypatch.setattr(signing, "save_key", save)
    monkeypatch.setattr(signing, "set_defaults", lambda *a, **kw: None)
    answers = iter([PWD])
    monkeypatch.setattr(terminal, "secret", lambda prompt, **k: s.prompts.append(prompt) or next(answers))

    def wait(prompt, poll, **k):
        s.waited.append(prompt)
        s.new_cer.write_bytes(_cert(key, before=0, after=365))
        return str(s.typed.pop(0) if s.typed else s.new_cer)

    monkeypatch.setattr(terminal, "wait", wait)
    return s


def test_resume_waits_and_saves_with_one_password(step):
    signing._folder("made")
    store = signing.made_dir() / "harmonify-key-20261027-120000.p12"  # kept; no certificate request, no .cer yet
    store.write_bytes(b"x")
    signing_flow.resume(store, Made(store.name, 0))
    assert step.prompts == [t("signing.made_pwd")]
    assert step.csr_calls == [store.stem] and step.waited
    args, kwargs = step.saved[-1]
    assert args[:5] == (store, "harmonify", step.new_cer, PWD, PWD) and kwargs["made"].name == store.name
    assert not store.exists()


def test_renewal_skips_the_old_certificate(step):
    old_cer = step.dl / "old.cer"  # this key's saved certificate, still valid 3 days, given first by mistake
    old_cer.write_bytes(_cert(step.key, before=11, after=3))
    step.typed.append(old_cer)
    leaf = hashlib.sha256(old_cer.read_bytes()).hexdigest()
    old = Key("1" * 16, "harmonify", leaf, datetime.now(timezone.utc) + timedelta(days=3),
              "harmonify-key-20261027-120000.p12", "old.cer", None, Made("harmonify-key-20261027-120000.p12", 0))
    signing._folder("keys", old.kid)
    (signing.key_dir(old.kid) / "keystore.p12").write_bytes(b"x")
    secret_store.put(f"{signing.KEY_PWD}/{old.kid}", PWD)
    signing_flow.renew(old)
    assert step.prompts == []
    assert all(a[2] != old_cer for a, _ in step.saved) and len(step.waited) == 2  # asked again after the old one
    args, kwargs = step.saved[-1]
    assert args[2] == step.new_cer and kwargs["made"] == old.made
    assert signing.key_dir(old.kid).exists()



def _waiting():
    signing._folder("made")
    path = signing.made_dir() / "harmonify-key-20261027-120000.p12"
    path.write_bytes(b"x")
    return path


def test_picker_offers_harmonifys_own_keys(monkeypatch):
    waiting = _waiting()
    expired = datetime.now(timezone.utc) - timedelta(days=1)
    signing._folder("keys", "2" * 16)
    (signing.key_dir("2" * 16) / "keystore.p12").write_bytes(b"x")
    (signing.key_dir("2" * 16) / "key.json").write_text(json.dumps({
        "alias": "harmonify", "keystore_name": "harmonify-key-20261001-090000.p12", "cert_name": "c.cer",
        "leaf_sha256": "", "cert_not_after": int(expired.timestamp()), "added": 0,
        "made": {"name": "harmonify-key-20261001-090000.p12", "on": 0}}))
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append((options, k["default"])) or None)
    signing_flow.give_signing_files()
    options, default = menus[0]
    made_on = signing.day(datetime.fromtimestamp(waiting.stat().st_mtime, timezone.utc))
    assert t("signing.made_waiting", date=made_on) in options
    assert t("signing.made_expired", date=signing.day(datetime.fromtimestamp(0, timezone.utc)),
             until=signing.day(expired)) in options
    assert default == 0  # something was found: not "I don't have"


def test_making_a_key_is_shown_as_not_supported_yet(monkeypatch, capsys):
    """Making the key isn't supported yet: with no saved signing files it says how and asks for the key store at once."""
    asked = []
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: pytest.fail("a menu with nothing to pick from"))
    monkeypatch.setattr(terminal, "text", lambda prompt, **k: asked.append(prompt) or "")
    monkeypatch.setattr(signing, "make_key", lambda pwd: pytest.fail("a key was made"))
    assert signing_flow.give_signing_files() is None
    assert asked == [t("signing.path", kind=".p12")]
    assert signing_flow.CERT_HELP_URL["en"] in capsys.readouterr().out


def test_a_waiting_key_with_a_lost_password_can_be_forgotten(monkeypatch, capsys):
    """A waiting key whose password is lost can be forgotten, then the key store is asked for again."""
    waiting = _waiting()
    answers = iter([0, 1])  # the picker: the waiting key; made_which: forget it
    seen = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: seen.append(options) or next(answers))
    monkeypatch.setattr(terminal, "text", lambda prompt, **k: "")  # nothing saved now: its path, left empty
    monkeypatch.setattr(signing_flow, "resume", lambda *a: pytest.fail("asked for its password"))
    assert signing_flow.give_signing_files() is None
    assert not waiting.exists() and seen[1][1] == t("signing.made_forget") and len(seen) == 2
    out = capsys.readouterr().out
    assert signing_flow.CERT_HELP_URL["en"] in out and t("signing.made_new_note") in out


def test_dont_have_with_a_waiting_key_can_start_over(monkeypatch, capsys):
    """A waiting key harmonify made can be dropped for a new one."""
    old_waiting = _waiting()
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: 1)  # made_which: make a new key
    monkeypatch.setattr(signing_flow, "_new_password", lambda: PWD)
    made = []
    monkeypatch.setattr(signing, "make_key", lambda pwd: made.append(pwd) or (signing.made_dir() / "new.p12", b"k"))
    monkeypatch.setattr(signing_flow, "_certificate_tail", lambda *a, **k: None)
    signing_flow._dont_have()
    assert not old_waiting.exists() and t("signing.made_new_note") in capsys.readouterr().out and made == [PWD]



def _saved_made(s, *, days):
    """A saved key harmonify made whose certificate (for the step's key) ends in `days`, its password stored."""
    cert = s.dl.parent / "saved.cer"
    cert.write_bytes(_cert(s.key, before=1, after=days))
    leaf = signing.leaf(cert, s.key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo))
    kid = "3" * 16
    signing._folder("keys", kid)
    (signing.key_dir(kid) / "keystore.p12").write_bytes(b"x")
    (signing.key_dir(kid) / "key.json").write_text(json.dumps({
        "alias": "harmonify", "keystore_name": "harmonify-key-20261001-090000.p12", "cert_name": "saved.cer",
        "leaf_sha256": hashlib.sha256(cert.read_bytes()).hexdigest(),
        "cert_not_after": int(leaf.not_valid_after_utc.timestamp()),
        "cert_not_before": int(leaf.not_valid_before_utc.timestamp()), "added": 0,
        "made": {"name": "harmonify-key-20261001-090000.p12", "on": 0}}))
    secret_store.put(f"{signing.KEY_PWD}/{kid}", PWD)
    secret_store.put(f"{signing.KEYSTORE_PWD}/{kid}", PWD)
    return signing.key_facts(kid)


def test_a_made_key_with_a_good_certificate_goes_straight_to_the_profile(step, monkeypatch):
    key = _saved_made(step, days=365)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: 0)  # the key harmonify made
    monkeypatch.setattr(signing_flow, "pick_mode", lambda: "shared")
    monkeypatch.setattr(signing_flow, "harmony_phone", lambda wait=False, provider=None: None)
    profiles = []
    monkeypatch.setattr(signing_flow, "give_profile", lambda k, **kw: profiles.append(k))
    monkeypatch.setattr(signing_flow, "ask_signing_files", signing_flow.give_signing_files)  # "Choose my own files"
    signing_flow.config_flow()
    assert step.csr_calls == [] and step.waited == [] and step.saved == []
    assert [k.kid for k in profiles] == [key.kid]


def test_renewal_takes_only_a_certificate_newer_than_the_saved_one(step):
    old = _saved_made(step, days=3)
    (step.dl / "c1.cer").write_bytes(_cert(step.key, before=5, after=2))  # an earlier one, still valid
    (step.dl / "c2.cer").write_bytes(_cert(step.key, before=0, after=365))
    step.typed += [step.dl / "c1.cer", step.dl / "c2.cer"]
    signing_flow.renew(old)
    assert [a[2].name for a, _ in step.saved] == ["c2.cer"]


def test_a_profile_under_a_path_java_cant_read_is_copied_first(signing_chain, monkeypatch, tmp_path):
    folder = tmp_path / "张三"
    folder.mkdir()
    profile = folder / "debug.p7b"
    profile.write_bytes(signing_chain.profile.read_bytes())
    monkeypatch.setattr(config, "java_unreadable", lambda p, **k: str(p).startswith(str(folder)))
    argfiles, real_pf = [], signing._private_file
    monkeypatch.setattr(signing, "_private_file", lambda path, data: argfiles.append(data.decode() if isinstance(data, bytes) else data) or real_pf(path, data))
    assert signing.profile_facts(profile).bundle == signing_chain.bundle
    assert argfiles and not any(str(folder) in x for x in argfiles)


def test_a_saved_own_key_store_is_offered_and_kept_without_giving_it_again(step, monkeypatch):
    cert = step.dl.parent / "debug.cer"  # the customer's own key store, given once, saved under keys/
    cert.write_bytes(_cert(step.key, before=1, after=365))
    public = step.key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    ends = signing.leaf(cert, public).not_valid_after_utc
    kid = "4" * 16
    signing._folder("keys", kid)
    (signing.key_dir(kid) / "keystore.p12").write_bytes(b"x")
    (signing.key_dir(kid) / "key.json").write_text(json.dumps({
        "alias": "debugKey", "keystore_name": "debug.p12", "cert_name": "debug.cer", "leaf_sha256": "",
        "cert_not_after": int(ends.timestamp()), "added": 0}))
    secret_store.put(f"{signing.KEY_PWD}/{kid}", PWD)
    secret_store.put(f"{signing.KEYSTORE_PWD}/{kid}", PWD)
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append(options) or 0)
    monkeypatch.setattr(terminal, "text", lambda *a, **k: pytest.fail("the key store was asked for again"))
    monkeypatch.setattr(signing_flow, "pick_mode", lambda: "shared")
    monkeypatch.setattr(signing_flow, "harmony_phone", lambda wait=False, provider=None: None)
    profiles = []
    monkeypatch.setattr(signing_flow, "give_profile", lambda k, **kw: profiles.append(k))
    monkeypatch.setattr(signing_flow, "ask_signing_files", signing_flow.give_signing_files)  # "Choose my own files"
    signing_flow.config_flow()
    assert t("signing.own_saved", name="debug.p12", alias="debugKey", until=signing.day(ends)) == menus[0][0]
    assert [k.kid for k in profiles] == [kid] and step.prompts == [] and step.waited == [] and step.saved == []


def test_an_own_key_store_with_an_expired_certificate_waits_for_the_new_one_and_writes_no_request(step):
    kid = "5" * 16
    signing._folder("keys", kid)
    (signing.key_dir(kid) / "keystore.p12").write_bytes(b"x")
    (signing.key_dir(kid) / "key.json").write_text(json.dumps({
        "alias": "debugKey", "keystore_name": "debug.p12", "cert_name": "debug.cer", "leaf_sha256": "",
        "cert_not_after": int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp()), "added": 0}))
    secret_store.put(f"{signing.KEY_PWD}/{kid}", PWD)
    secret_store.put(f"{signing.KEYSTORE_PWD}/{kid}", PWD)
    signing_flow._saved(signing.key_facts(kid))
    args, kwargs = step.saved[-1]
    assert step.csr_calls == [] and args[1:3] == ("debugKey", step.new_cer) and kwargs["name"] == "debug.p12"


def test_a_renewed_own_key_store_is_listed_once_and_preferred(monkeypatch):
    ends = datetime.now(timezone.utc) + timedelta(days=300)
    for kid, added in (("6" * 16, 1), ("7" * 16, 2)):  # the old copy and the renewed one: same key store, same key
        signing._folder("keys", kid)
        (signing.key_dir(kid) / "keystore.p12").write_bytes(b"the store")
        (signing.key_dir(kid) / "key.json").write_text(json.dumps({
            "alias": "debugKey", "keystore_name": "debug.p12", "cert_name": "debug.cer", "leaf_sha256": "",
            "cert_not_after": int(ends.timestamp()) + added, "added": added}))
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append((options, k["default"])) or None)
    signing_flow.give_signing_files()
    options, default = menus[0]
    own = [o for o in options if o.startswith(t("signing.own_saved", name="debug.p12", alias="debugKey", until="")[:20])]
    assert len(own) == 1 and own[0].endswith(signing.day(datetime.fromtimestamp(int(ends.timestamp()) + 2,
                                                                                    timezone.utc)))
    assert options[default] == own[0]  # the saved one: no password typed again
