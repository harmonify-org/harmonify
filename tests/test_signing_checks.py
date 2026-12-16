"""Reading and checking signing files: throwaway keys, certificates and profiles from hap-sign-tool only."""

import functools
import hashlib
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from harmonify import config, signing
from harmonify.signing import Key, Signer

AWKWARD = ['pa ss"wo\\rd#1', "it's $HOME *", "şifreĞü-密码12", "@other.txt"]
FAR = datetime(2100, 1, 1, tzinfo=timezone.utc)
KEY = Key("k", "app", "", FAR, "keys.p12", "app.cer")  # check reads the files; the key gives only names


def own_store(path, alias, pw):
    """A customer's key store with one key named `alias`, made without Java's command line (which Windows gives Java
    in the ANSI code page); returns the key's public key (DER)."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "own")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    path.write_bytes(pkcs12.serialize_key_and_certificates(alias.encode(), key, cert, None,
                                                           serialization.BestAvailableEncryption(pw.encode())))
    return key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


@functools.cache
def facts(path):
    return signing.profile_facts(path)


def problems(c, profile, udid=None, now=None, *, alias=None, key_pwd=None, store_pwd=None):
    s = Signer(alias or c.alias, c.cert, c.keystore, profile, key_pwd or c.pwd, store_pwd or c.pwd)
    return [t.problem for t in signing.check(KEY, facts(profile), s, udid, now)]


def test_check_gives_each_problem(signing_chain, profiles, monkeypatch):
    c, p = signing_chain, profiles
    # each distinct Java call runs once (it starts a JVM): most cases differ only in the profile, read in Python
    monkeypatch.setattr(signing, "aliases", functools.cache(signing.aliases))
    monkeypatch.setattr(signing, "key_public", functools.cache(signing.key_public))
    assert problems(c, p.good, p.udid) == []
    assert problems(c, p.good, p.udid, alias=p.alias2) == ["cert_not_key"]  # the second key, the first certificate
    assert problems(c, p.other_cert, p.udid) == ["profile_not_cert"]  # hap-sign-tool signs with it without complaint
    assert problems(c, p.release, p.udid) == ["release_profile"]
    assert problems(c, p.expired, p.udid) == ["profile_expired"]
    public = signing.key_public(c.keystore, c.alias, c.pwd, c.pwd)
    cert_end = signing.leaf(c.cert, public).not_valid_after_utc
    assert cert_end < facts(p.good).not_after
    assert problems(c, p.good, p.udid, now=cert_end + timedelta(days=1)) == ["cert_expired"]
    assert problems(c, p.soon, p.udid) == []
    soon = facts(p.soon)
    assert signing.expires_soon(KEY, soon, datetime.now(timezone.utc)) == soon.not_after.astimezone().date()
    assert signing.expires_soon(KEY, facts(p.good), datetime.now(timezone.utc)) is None
    assert problems(c, p.good, p.other_udid) == ["phone_not_in_profile"]
    assert problems(c, p.good, p.udid.lower()) == ["phone_not_in_profile"]  # the phone refuses it in another case
    assert problems(c, p.good, p.udid, store_pwd="wrong-store-1") == ["keystore_password"]
    assert problems(c, p.good, p.udid, key_pwd="wrong-key-12") == ["key_password"]
    assert problems(c, p.good, p.udid, alias="no such key") == ["alias_missing"]


def test_aliases_lists_private_keys_only(tmp_path, hap_tool, signing_chain):
    ks, pw = tmp_path / "two.p12", "two-pass-12"
    own_store(ks, "a b键", pw)
    hap_tool("generate-keypair", "-keyAlias", "plain", "-keyPwd", pw, "-keyAlg", "ECC", "-keySize", "NIST-P-256",
             "-keystoreFile", ks, "-keystorePwd", pw)
    subprocess.run([config.java_home() / "bin/keytool", "-importcert", "-noprompt", "-alias", "only cert", "-file",
                    signing_chain.keystore.parent / "root.cer", "-keystore", ks, "-storetype", "PKCS12",
                    "-storepass", pw], check=True, capture_output=True)
    assert sorted(signing.aliases(ks, pw)) == ["a b键", "plain"]
    assert signing.aliases(ks, "wrong-pass-1").problem == "keystore_password"
    (tmp_path / "junk.p12").write_bytes(b"not a key store")
    assert signing.aliases(tmp_path / "junk.p12", pw).problem == "not_keystore"


def test_a_key_name_java_reads_opens_and_one_it_cant_is_said(tmp_path, hap_tool):
    """A non-English key name opens the key when Java can read it; one it can't is said so, never as a wrong password."""
    pw = "own-pass-12"
    for i, alias in enumerate(("café", "a b键", "om \u0950")):
        ks = tmp_path / f"own{i}.p12"
        public = own_store(ks, alias, pw)
        got = signing.key_public(ks, alias, pw, pw)
        if signing.java_reads(alias):
            assert got == public, alias
        else:
            assert got.problem == "alias_chars" and alias in signing.describe(got), alias


def test_argfile_escapes_a_double_byte_names_backslash_byte():
    """A double-byte name whose second byte is 0x5C (a backslash to Java) reaches Java whole through the argument file."""
    assert signing.argfile(["許"], "cp950") == b'"\xb3\\\\"\n'
    assert signing.argfile(["表 \\x"], "cp932") == b'"\x95\\\\ \\\\x"\n'


def test_no_password_in_troubles_or_left_behind(tmp_path, signing_chain, profiles):
    c = signing_chain
    for pw in AWKWARD:
        for wrong in ({"store_pwd": pw}, {"key_pwd": pw}):
            s = Signer(c.alias, c.cert, c.keystore, profiles.good, wrong.get("key_pwd", c.pwd),
                       wrong.get("store_pwd", c.pwd))
            troubles = signing.check(KEY, facts(profiles.good), s)
            assert troubles and pw not in repr(troubles), (pw, wrong)
    assert not list((tmp_path / "run").glob("harmonify-sign-*"))


def test_a_certificate_cryptography_cant_read_is_skipped(tmp_path, monkeypatch):
    """An SM2 certificate (common in China) is "not this key's", never a crash of the flow."""
    from cryptography import x509 as x
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from cryptography.x509.oid import NameOID

    from harmonify.cli import signing_flow

    def cert(key, name):
        subject = x.Name([x.NameAttribute(NameOID.COMMON_NAME, name)])
        now = datetime.now(timezone.utc)
        return x.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key()) \
            .serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=1)) \
            .sign(key, hashes.SHA256()).public_bytes(Encoding.DER)

    mine = ec.generate_private_key(ec.SECP256R1())
    p256 = bytes.fromhex("06082a8648ce3d030107")  # the curve OID prime256v1
    sm2 = cert(ec.generate_private_key(ec.SECP256R1()), "bank").replace(p256, bytes.fromhex("06082a811ccf5501822d"))
    (tmp_path / "bank.cer").write_bytes(sm2)  # 1.2.156.10197.1.301, the SM2 curve
    (tmp_path / "app.cer").write_bytes(cert(mine, "app"))
    public = mine.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    assert signing.leaf(tmp_path / "bank.cer", public) is None
    answers = iter([str(tmp_path / "bank.cer"), str(tmp_path / "app.cer")])  # dragged one after the other
    monkeypatch.setattr(signing_flow.terminal, "wait", lambda prompt, poll, **k: next(answers))
    assert signing_flow._ask_cert(public, None, None, "keys.p12", "app") == tmp_path / "app.cer"


def test_expiry_warning_scales_with_the_certificates_life():
    now = datetime.now(timezone.utc)

    def key(before, after):
        return Key("k", "app", "", now + timedelta(days=after), "keys.p12", "app.cer",
                   cert_not_before=now - timedelta(days=before))

    assert signing.expires_soon(key(2, 12), None, now) is None  # 14-day certificate, day 2
    assert signing.expires_soon(key(11, 3), None, now) is not None  # 14-day certificate, 3 days left
    assert signing.expires_soon(key(336, 29), None, now) is not None  # 1-year certificate, 29 days left


def test_an_old_save_reads_its_device_ids_again_as_the_profile_lists_them(signing_chain, profiles, monkeypatch):
    """A save with lower-cased device IDs reads them again as the profile lists them, keeping the save's age."""
    monkeypatch.setattr(signing, "_read_again", {})
    both = {profiles.udid.lower(), profiles.udid}
    given = signing_chain.make_profile("both", signing_chain.cert, udids=sorted(both))
    pid = hashlib.sha256(given.read_bytes()).hexdigest()[:16]
    signing.profile_file(pid).parent.mkdir(parents=True)
    signing.profile_file(pid).write_bytes(given.read_bytes())
    path = signing.profile_file(pid, ".json")
    path.write_text(json.dumps({"bundle": signing_chain.bundle, "type": "debug", "udids": [profiles.udid.lower()],
                                "not_before": 1, "not_after": 2000000000, "dev_cert_sha256": "x", "name": "both.p7b",
                                "added": 0}))
    os.utime(path, (1000, 1000))
    assert signing.saved_profile(pid).udids == both and "device_ids" not in json.loads(path.read_text())
    signing.config_path().write_text(json.dumps({"format": 2, "key": None, "profile": pid}))
    signing.sweep_retired()
    assert set(json.loads(path.read_text())["device_ids"]) == both and path.stat().st_mtime == 1000
