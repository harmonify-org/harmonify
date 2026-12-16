"""Signs HAPs with the user's signing files through Huawei's hap-sign-tool, and reads and checks those files.

The passwords reach the tools only through files in a private folder (mode 700): hap-sign-tool's argument file
(`java @file`), keytool's `-storepass:file`. Both are deleted right after: never on a command line, in the
environment or in returned text (masked).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import stat
import subprocess
import tempfile
import time
import zipfile
from collections.abc import Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, NamedTuple

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from harmonify import config
from harmonify.agent.hmfy import locks
from harmonify.system import files, host, secret_store
from harmonify.toolchain import paths

FORMAT = 2  # of signing.json; anything else (the old stopgap's) reads as "not given"
# password-store names: each followed by /<key id>. The bare names are the old stopgap's, deleted by the sweep.
KEY_PWD = "signing-key-password"
KEYSTORE_PWD = "signing-keystore-password"
PREFIX = "harmonify-sign-"
HAPS = "haps"  # hap_dir's folders, under the signing folder
ID = re.compile(r"[0-9a-f]{16}")  # a key or profile id: the first 16 hex of a SHA-256
MADE_ALIAS = "harmonify"  # the one key in a key store harmonify made
MADE_NAME = re.compile(r"harmonify-key-\d{8}-\d{6}\.p12")  # a key store harmonify made (made/, key.json's `made`)
GRACE = 3600  # an unreferenced file this new may be a save in progress (a flow between its steps): the sweep waits
LOG = logging.getLogger("harmonify.system")  # migration.log's "system" part
CAP = 1_048_576  # the most read from a profile, a certificate or a HAP's module.json
SOON = timedelta(days=30)  # signing files ending within this are "expiring soon"

Problem = Literal["files_missing", "passwords_missing", "keystore_password", "alias_missing", "key_password",
                  "cert_not_key", "release_profile", "profile_not_cert", "cert_expired", "profile_expired",
                  "phone_not_in_profile", "profile_missing", "other_bundle", "not_keystore", "not_profile",
                  "install_refused", "make_failed", "csr_failed"]


class SigningSetupError(Exception):
    """The signing files can't be used; `trouble` says why when it is one of the checks' problems."""

    def __init__(self, text: str, trouble: Trouble | None = None):
        super().__init__(text)
        self.trouble = trouble


@dataclass(frozen=True)
class Signer:
    alias: str
    cert: Path
    keystore: Path
    profile: Path
    key_pwd: str = field(repr=False)
    keystore_pwd: str = field(repr=False)


@dataclass(frozen=True)
class Trouble:
    """A reason the signing files can't sign this app, with the names and dates its text shows (never a secret)."""

    problem: Problem
    details: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Profile:
    pid: str
    bundle: str
    type: str  # debug or release
    udids: frozenset[str]
    not_before: datetime  # UTC
    not_after: datetime
    dev_cert_sha256: str  # of the certificate the profile was made for (DER)
    name: str  # the file name it was given as


class Made(NamedTuple):
    """A key store harmonify made: its file name and when it was made (epoch seconds)."""

    name: str
    on: float


@dataclass(frozen=True)
class Key:
    kid: str
    alias: str
    leaf_sha256: str  # of the key's own certificate (DER)
    cert_not_after: datetime  # UTC
    keystore_name: str  # the file names they were given as
    cert_name: str
    cert_not_before: datetime | None = None  # None for keys saved before it was kept
    made: Made | None = None  # set when harmonify made the key store
    auto: bool = False  # Huawei's DevEco CLI made the key store, its certificate and the profiles (signing_deveco)


@dataclass(frozen=True)
class Given:
    """The paths the user gave for the current defaults (signing.json's `from`)."""

    cert: Path | None = None
    keystore: Path | None = None
    profile: Path | None = None


@dataclass(frozen=True)
class Choice:
    """The key and profile a migration signs with, and the bundle name they give it."""

    kid: str
    pid: str
    bundle: str

    def as_run(self) -> dict[str, object]:
        """The run settings that record it (`record["run"]`, read by choose); `auto` for files DevEco CLI made, which
        the report says (the key may be gone by then)."""
        key = key_facts(self.kid)
        auto: dict[str, object] = {"auto": True} if key is not None and key.auto else {}
        return {"bundle": self.bundle, "signing": {"key": self.kid, "profile": self.pid} | auto}


class Ready(NamedTuple):
    """ready()'s answer: the choice and its signer, or the trouble that pauses the run (with the choice when only
    the full check failed)."""

    choice: Choice | None
    signer: Signer | None
    trouble: Trouble | None


def jar() -> Path:
    return config.harmonyos_tools_dir() / "sdk/default/openharmony/toolchains/lib/hap-sign-tool.jar"


def signing_dir() -> Path:
    """~/.harmonify/signing, or %ProgramData%\\Harmonify\\signing on Windows: never created by a read."""
    if config.windows_root() is not None:
        return config.root_default("signing")  # never another account's or a link: planted files
    return config.config_path() / "signing"


def config_path() -> Path:
    return signing_dir() / "signing.json"


def mask(text: str, secrets: Iterable[str]) -> str:
    for s in sorted(secrets, key=len, reverse=True):  # longest first: one secret may contain another
        if len(s) >= 6:
            text = text.replace(s, "******")
    return text


def _runtime_dir() -> str | None:
    run = os.environ.get("XDG_RUNTIME_DIR")
    return run if run and os.path.isdir(run) else None


def _temp_parents() -> list[str]:
    """Where the private folders go, the first one for new ones. Windows: the private signing folder, never %TEMP%
    (Java reads the argument file's path in the ANSI code page)."""
    if os.name == "nt":
        return [str(signing_dir())]
    return [p for p in (_runtime_dir(), tempfile.gettempdir()) if p]


@contextmanager
def private_dir() -> Iterator[Path]:
    """A private folder for what must stay off the disk where it can: password files (a RAM disk on most Linux). Small
    files only: that RAM disk holds 10% of RAM by default; a HAP goes in hap_dir."""
    parent = _temp_parents()[0]
    if os.name == "nt":
        config.private_dir(Path(parent), own=True)  # its access list makes the folders inside private
    path = Path(tempfile.mkdtemp(prefix=PREFIX, dir=parent))  # mode 700 (POSIX)
    try:
        yield path
    finally:
        with contextlib.suppress(OSError):
            files.remove_tree(path)


@contextmanager
def hap_dir() -> Iterator[Path]:
    """A private folder on disk for one install's copies of a HAP, on every OS. In the signing folder, which no AI
    command, AI file tool or build of the agent's code can read or write (box.secrets, box.private_paths, Claude
    Code's rules). Code running as the user outside those can, as it can use the signing files themselves."""
    path = Path(tempfile.mkdtemp(prefix=PREFIX, dir=_folder(HAPS)))  # mode 700 (POSIX)
    try:
        yield path
    finally:
        with contextlib.suppress(OSError):
            files.remove_tree(path)


def sweep_leftovers() -> int:
    """Remove private folders a killed run left behind (SIGKILL skips `finally`): only this user's real
    folders, untouched for an hour (another run may be signing right now: a request can hold its folder through a
    600 s lock wait and up to three 600 s hdc calls)."""
    cutoff, removed = time.time() - 3600, 0
    for parent in {*_temp_parents(), str(signing_dir() / HAPS)}:
        for entry in Path(parent).glob(PREFIX + "*"):
            try:
                st = os.lstat(entry)
            except OSError:
                continue
            mine = os.name == "nt" or st.st_uid == os.getuid()  # Windows: the folder swept is the user's own
            if stat.S_ISDIR(st.st_mode) and mine and st.st_mtime < cutoff:
                with contextlib.suppress(OSError):
                    files.remove_tree(entry)
                removed += 1
    return removed


def _java_env(jdk: Path) -> dict[str, str]:
    if os.name == "nt":  # Java needs SYSTEMROOT, TEMP and the rest
        from harmonify.system import env as system_env

        return system_env.allowed() | {"JAVA_HOME": str(jdk)}
    # LANG pinned so the JVM reads the argument file as UTF-8 whatever the user's locale.
    return {"JAVA_HOME": str(jdk), "PATH": os.environ.get("PATH", os.defpath), "HOME": str(Path.home()),
            "LANG": "C.UTF-8"}


def _private_file(path: Path, data: str | bytes) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode("utf-8") if isinstance(data, str) else data)


# Java's launcher reads its argument file in the ANSI code page on Windows ("mbcs": strict, never a best-fit
# character), as it reads its command line; UTF-8 elsewhere
ARGFILE_ENCODING = "mbcs" if os.name == "nt" else "utf-8"


def argfile(args: list[str], encoding: str = ARGFILE_ENCODING) -> bytes:
    """Java's argument file for `args`, one quoted argument a line, escaped after encoding: in a double-byte code page
    a character's second byte can be 0x5C, which Java's parser reads as a backslash (許 is b3 5c in cp950)."""
    return b"".join(b'"' + a.encode(encoding).replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"\n'
                    for a in args)


def java_reads(text: str) -> bool:
    """Whether Java gets `text` back from its argument file on this computer."""
    try:
        text.encode(ARGFILE_ENCODING)
    except UnicodeEncodeError:
        return False
    return True


def run_tool(args: list[str], folder: Path, secrets: Sequence[str], timeout: float = 120) -> tuple[int, str]:
    if any("\r" in a or "\n" in a for a in args):  # would split an argument file line into more arguments
        return 2, "an argument holds a line break"
    if not all(java_reads(a) for a in args):
        return 2, "an argument has characters Java can't read on this computer"
    jdk, tool = config.java_home(), jar()
    path = folder / "args.txt"
    try:
        # The JVM copies its expanded command line (passwords included) into perf data, a crash log and a core
        # dump: no perf data, no core dump, and a crash log only inside the private folder (cwd too).
        # shortcut: the paths written into this file aren't checked with java_reads; add it if a Windows path breaks
        _private_file(path, argfile(["-XX:-UsePerfData", "-XX:-CreateCoredumpOnCrash",
                                     f"-XX:ErrorFile={folder}/hs_err_%p.log", "-jar", str(tool), *args]))
        try:
            r = subprocess.run([str(paths.java(jdk)), "@" + str(path)], env=_java_env(jdk), cwd=folder,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "signing tool timed out"
        return r.returncode, mask(r.stdout + r.stderr, secrets)
    finally:
        files.remove_tree(path)


def sign(s: Signer, unsigned: Path, out: Path) -> tuple[bool, str]:
    """Signs into `out`; the argument file, which holds the passwords, is in a private_dir of its own while the tool
    runs, wherever `out` is."""
    with private_dir() as d:
        rc, text = run_tool(["sign-app", "-mode", "localSign", "-keyAlias", s.alias, "-keyPwd", s.key_pwd,
                             "-keystoreFile", str(s.keystore), "-keystorePwd", s.keystore_pwd,
                             "-appCertFile", str(s.cert), "-profileFile", str(s.profile),
                             "-inFile", str(unsigned), "-outFile", str(out),
                             "-signAlg", "SHA256withECDSA", "-compatibleVersion", "12", "-signCode", "1"],
                            d, [s.key_pwd, s.keystore_pwd], timeout=600)  # a 4 GB HAP on a slow disk
    return rc == 0 and out.is_file(), text


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _capped(path: Path) -> bytes:
    with path.open("rb") as f:
        data = f.read(CAP + 1)
    if len(data) > CAP:
        raise SigningSetupError(f"{path.name} is over 1 MB")
    return data


def _utc(seconds: object) -> datetime:
    if not isinstance(seconds, int) or isinstance(seconds, bool):
        raise ValueError("not epoch seconds")
    return datetime.fromtimestamp(seconds, timezone.utc)


def profile_facts(path: Path) -> Profile:
    """The profile's facts through Huawei's own parser (`verify-profile`, no password). SigningSetupError when it
    isn't a profile hap-sign-tool can read."""
    not_profile = _refuse(Trouble("not_profile", {"file": path.name}))
    try:
        pid = _sha256(_capped(path))[:16]
    except (OSError, SigningSetupError):
        raise not_profile from None
    with private_dir() as d:
        if isinstance(src := _java_path(path, d, "profile.p7b"), Trouble):
            raise not_profile
        out = d / "profile.json"
        run_tool(["verify-profile", "-inFile", str(src), "-outFile", str(out)], d, [])
        try:
            result = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            result = None
    try:
        if not (isinstance(result, dict) and result.get("verifiedPassed") is True):
            raise ValueError("not verified")
        c = result["content"]
        c = json.loads(c) if isinstance(c, str) else c
        info = c["bundle-info"]
        pem = info.get("development-certificate") or info.get("distribution-certificate") or ""
        dev = _sha256(x509.load_pem_x509_certificate(pem.encode()).public_bytes(Encoding.DER)) if pem else ""
        ids = (c.get("debug-info") or {}).get("device-ids") or []
        bundle, kind = info["bundle-name"], c["type"]
        if not (isinstance(bundle, str) and bundle.isprintable() and isinstance(kind, str)
                and all(isinstance(i, str) for i in ids)):  # a bundle name with control characters never reaches a text
            raise ValueError("bad field")
        return Profile(pid, bundle, kind, frozenset(ids), _utc(c["validity"]["not-before"]),
                       _utc(c["validity"]["not-after"]), dev, path.name)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise not_profile from None


def _keytool(args: list[str], folder: Path, secrets: Sequence[str]) -> tuple[int, str]:
    jdk = config.java_home()
    argv = [str(paths.keytool(jdk)), "-J-Duser.language=en", "-J-Dstdout.encoding=UTF-8", "-J-XX:-UsePerfData",
            "-J-XX:-CreateCoredumpOnCrash", *args]
    try:
        r = subprocess.run(argv, env=_java_env(jdk), cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60)
    except subprocess.TimeoutExpired:
        return 124, "keytool timed out"
    return r.returncode, mask(r.stdout + r.stderr, secrets)


def _java_path(path: Path, d: Path, name: str = "keystore.p12") -> Path | Trouble:
    """The file's path for Java: a copy named `name` in the private folder `d` when Java can't read its own path (a
    customer's file under a Chinese profile name on Windows); the not_keystore trouble when it can't be read."""
    path = path.resolve()
    if not config.java_unreadable(path):
        return path
    try:
        _write(d / name, _capped(path))
    except (OSError, SigningSetupError):
        return Trouble("not_keystore", {"keystore": path.name, "file": path.name})
    return d / name


def aliases(keystore: Path, store_pwd: str) -> list[str] | Trouble:
    """The aliases of the key store's private keys (certificate-only entries left out, and any with control
    characters: none reaches the terminal, and save_key refuses one), or the keystore_password trouble when the
    password doesn't open it."""
    with private_dir() as d:
        if isinstance(src := _java_path(keystore, d), Trouble):
            return src
        _private_file(d / "store", store_pwd)
        rc, text = _keytool(["-list", "-v", "-keystore", str(src), "-storetype", "PKCS12",
                             "-storepass:file", str(d / "store")], d, [store_pwd])
    if rc != 0:  # keytool's English (user.language pinned): a real key store says so, anything else isn't one
        kind = "keystore_password" if "password was incorrect" in text else "not_keystore"
        return Trouble(kind, {"keystore": keystore.name, "file": keystore.name})
    found, alias = [], None
    for line in text.splitlines():
        if line.startswith("Alias name: "):
            alias = line.removeprefix("Alias name: ")
        elif line.strip() == "Entry type: PrivateKeyEntry" and alias is not None and alias.isprintable():
            found.append(alias)
    return found


def named(names: list[str], alias: str) -> bool:
    """Whether a key store that lists `names` holds a key named `alias`. Java lists the names in lower case and finds
    a key by its name in any case, so a name as its maker wrote it (DevEco's "debugKey", listed as "debugkey") is
    that key; harmonify keeps it as written, as Huawei's own tools use it."""
    return alias in names or alias.lower() in [n.lower() for n in names]


def key_public(keystore: Path, alias: str, key_pwd: str, store_pwd: str) -> bytes | Trouble:
    """The key's public key (DER SubjectPublicKeyInfo), from a CSR nobody uses: it also proves both passwords. The
    key_password trouble when the key can't be opened (the store password and alias are checked before);
    alias_chars when Java can't be given the alias on this computer."""
    if not java_reads(alias):
        return Trouble("alias_chars", {"alias": alias})
    with private_dir() as d:
        if isinstance(src := _java_path(keystore, d), Trouble):
            return src
        csr = d / "key.csr"
        rc, _ = run_tool(["generate-csr", "-keyAlias", alias, "-keyPwd", key_pwd, "-keystoreFile",
                          str(src), "-keystorePwd", store_pwd, "-subject", "C=CN,O=harmonify,CN=check",
                          "-signAlg", "SHA256withECDSA", "-outFile", str(csr)], d, [key_pwd, store_pwd])
        public = csr_public(csr) if rc == 0 else None
    # no CSR, or a key type cryptography doesn't support: this key can't be used
    return Trouble("key_password", {"alias": alias}) if public is None else public


def csr_public(path: Path) -> bytes | None:
    """The public key (DER SubjectPublicKeyInfo) of a certificate request file; None when it isn't one."""
    try:  # "NEW CERTIFICATE REQUEST" armour, which cryptography's PEM reader refuses: the base64 body as DER
        pem = path.read_text(encoding="ascii", errors="replace")
        body = "".join(line for line in pem.splitlines() if line and not line.startswith("-----"))
        return x509.load_der_x509_csr(base64.b64decode(body)).public_key().public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    except Exception:
        return None


def made_dir() -> Path:
    """Where a key harmonify made waits for its certificate: never created by a read."""
    return signing_dir() / "made"


def password_problem(pwd: str) -> Literal["line_break", "non_ascii", "weak"] | None:
    """Why `pwd` can't be a new key's password: refusal()'s reasons, or Huawei's rule (at least 8 characters from at
    least two of capital letters, small letters, digits and symbols)."""
    if (why := refusal(pwd)) is not None:
        return "line_break" if why == "line_break" else "non_ascii"
    kinds = sum(any(f(c) for c in pwd) for f in (str.isupper, str.islower, str.isdigit, lambda c: not c.isalnum()))
    return "weak" if len(pwd) < 8 or kinds < 2 else None


def _make_failed(detail: str) -> Trouble:
    first = next((line.strip() for line in detail.splitlines() if line.strip()), "")
    return Trouble("make_failed", {"detail": first})


def make_key(pwd: str) -> tuple[Path, bytes] | Trouble:
    """A new EC P-256 key store (one password for store and key), kept in made/ once hap-sign-tool opens it: its path
    and the key's public key. The password reaches keytool only through a private file."""
    sweep_leftovers()  # a private folder (with a password) a killed setup left
    try:
        with private_dir() as d:
            _private_file(d / "pw", pwd)
            made = d / "key.p12"
            rc, text = _keytool(["-genkeypair", "-alias", MADE_ALIAS, "-keyalg", "EC", "-groupname", "secp256r1",
                                 "-sigalg", "SHA256withECDSA", "-dname", "CN=harmonify", "-validity", "9125",
                                 "-storetype", "PKCS12", "-keystore", str(made), "-storepass:file", str(d / "pw"),
                                 "-keypass:file", str(d / "pw")], d, [pwd])
            if rc != 0:
                return _make_failed(text)
            public = key_public(made, MADE_ALIAS, pwd, pwd)  # the signer opens it, on the same Java
            if isinstance(public, Trouble):
                return _make_failed(describe(public))
            data = _capped(made)
            store = _folder("made") / f"harmonify-key-{time.strftime('%Y%m%d-%H%M%S')}.p12"
            _write(store, data)  # a write, never a move: the private folder may be on another file system
    except (OSError, SigningSetupError) as e:
        return _make_failed(type(e).__name__)
    return store, public


def _csr_failed(detail: str) -> Trouble:
    return Trouble("csr_failed", {"folder": str(host.downloads_dir()), "detail": _make_failed(detail).details["detail"]})


def write_csr(store: Path, pwd: str, public: bytes, stem: str) -> Path | Trouble:
    """A fresh certificate request for the made key store `store`, written to Downloads as `stem`.csr once its public
    key is `public`; the csr_failed trouble (where and why) when it can't be."""
    try:
        with private_dir() as d:
            if isinstance(src := _java_path(store, d), Trouble):
                return _csr_failed(describe(src))
            _private_file(d / "pw", pwd)
            rc, text = _keytool(["-certreq", "-alias", MADE_ALIAS, "-sigalg", "SHA256withECDSA", "-storetype",
                                 "PKCS12", "-keystore", str(src), "-storepass:file", str(d / "pw"), "-file",
                                 str(d / "request.csr")], d, [pwd])
            if rc != 0:
                return _csr_failed(text)
            if csr_public(d / "request.csr") != public:
                return _csr_failed("the certificate request is for another key")
            data = (d / "request.csr").read_bytes()
        downloads = host.downloads_dir()
        downloads.mkdir(parents=True, exist_ok=True)
        out = downloads / f"{stem}.csr"
        _write(out, data)
    except (OSError, SigningSetupError) as e:
        return _csr_failed(type(e).__name__)
    return out


def waiting_keys() -> list[tuple[Path, Made]]:
    """The key stores harmonify made that wait for their certificate (regular files with a made name), newest
    first."""
    try:
        entries = list(os.scandir(made_dir()))
    except OSError:
        return []
    found = []
    for e in entries:
        with contextlib.suppress(OSError):
            if MADE_NAME.fullmatch(e.name) and e.is_file(follow_symlinks=False):
                found.append((Path(e.path), Made(e.name, e.stat(follow_symlinks=False).st_mtime)))
    return sorted(found, key=lambda f: f[1].on, reverse=True)


def leaf(cert_path: Path, public: bytes) -> x509.Certificate | None:
    """The certificate in the file (PEM chain in any order, or DER) whose public key is `public`; None if none is."""
    try:
        data = _capped(cert_path)
    except Exception:
        return None
    return leaf_in(data, public)


def leaf_in(data: bytes, public: bytes) -> x509.Certificate | None:
    """leaf() on a certificate file's bytes, read once."""
    try:
        certs = x509.load_pem_x509_certificates(data) if b"-----BEGIN" in data else \
            [x509.load_der_x509_certificate(data)]
    except Exception:  # an untrusted file: anything it makes the parser raise means "not this key's"
        return None
    for c in certs:
        try:
            if c.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo) == public:
                return c
        except Exception:  # a key type cryptography doesn't support (an SM2 certificate): not this key's
            continue
    return None


def day(when: datetime) -> str:
    """The day `when` falls on here (local time), as the user reads dates."""
    return when.astimezone().date().isoformat()


def _profile_troubles(leaf_sha256: str, cert_not_after: datetime, profile: Profile, udid: str | None,
                      now: datetime) -> list[Trouble]:
    """What needs no password: the profile's type and certificate, both end dates and the phone."""
    out = []
    if profile.type != "debug":
        out.append(Trouble("release_profile", {"file": profile.name}))
    elif profile.dev_cert_sha256 != leaf_sha256:
        out.append(Trouble("profile_not_cert", {"profile": profile.name}))
    if cert_not_after <= now:
        out.append(Trouble("cert_expired", {"date": day(cert_not_after)}))
    if profile.not_after <= now:
        out.append(Trouble("profile_expired", {"date": day(profile.not_after), "bundle": profile.bundle}))
    if udid and udid not in profile.udids:  # as written: the phone refuses a profile listing it in another case
        out.append(Trouble("phone_not_in_profile", {"udid": udid}))
    return out


def check(key: Key, profile: Profile, signer: Signer, udid: str | None = None,
          now: datetime | None = None) -> list[Trouble]:
    """Every problem with signing this app on the phone `udid`, from the files themselves (Java, the passwords). A
    problem that leaves the next checks meaningless is the only one returned."""
    now = now or datetime.now(timezone.utc)
    if missing := [p.name for p in (signer.cert, signer.keystore, signer.profile) if not p.is_file()]:
        return [Trouble("files_missing", {"files": ", ".join(missing)})]
    if not (signer.key_pwd and signer.keystore_pwd):
        return [Trouble("passwords_missing")]
    names = aliases(signer.keystore, signer.keystore_pwd)
    if isinstance(names, Trouble):
        return [names]
    if not named(names, signer.alias):
        return [Trouble("alias_missing", {"alias": signer.alias, "keystore": key.keystore_name})]
    public = key_public(signer.keystore, signer.alias, signer.key_pwd, signer.keystore_pwd)
    if isinstance(public, Trouble):
        return [public]
    if (cert := leaf(signer.cert, public)) is None:
        return [Trouble("cert_not_key", {"cert": key.cert_name, "alias": signer.alias, "keystore": key.keystore_name})]
    return _profile_troubles(_sha256(cert.public_bytes(Encoding.DER)), cert.not_valid_after_utc, profile, udid, now)


def expires_soon(key: Key, profile: Profile | None, now: datetime) -> date | None:
    """The day the first of the certificate and the profile ends, when that is within min(30 days, a third of its
    life) and not past: a 14-day certificate doesn't warn from its first day."""
    spans = [(key.cert_not_after, key.cert_not_before)] + ([(profile.not_after, profile.not_before)] if profile else [])
    ends, begins = min(spans, key=lambda s: s[0])
    window = min(SOON, (ends - begins) / 3) if begins is not None else SOON
    return ends.astimezone().date() if now < ends <= now + window else None


def hap_bundle(hap: Path) -> str | None:
    """`app.bundleName` from the HAP's module.json (read at most 1 MB), or None. The agent makes the HAP:
    any failure to read it (deep nesting, an encrypted member, a broken zip) is None."""
    try:
        with zipfile.ZipFile(hap) as zf, zf.open("module.json") as f:
            raw = f.read(CAP + 1)
        data = json.loads(raw) if len(raw) <= CAP else None
    except Exception:
        return None
    app = data.get("app") if isinstance(data, dict) else None
    name = app.get("bundleName") if isinstance(app, dict) else None
    return name if isinstance(name, str) else None


# signing/signing.json (the defaults), keys/<kid>/{keystore.p12, cert.cer, key.json}, profiles/<pid>.{p7b, json}.
# Content-addressed, so a new debug.cer never overwrites the one an unfinished migration still signs with.


def key_dir(kid: str) -> Path:
    return signing_dir() / "keys" / kid


def profile_file(pid: str, suffix: str = ".p7b") -> Path:
    return signing_dir() / "profiles" / f"{pid}{suffix}"


def _lock() -> contextlib.AbstractContextManager[int]:
    return locks.lock(config.lock_file("signing.lock"), "signing", wait=30)


def _folder(*parts: str) -> Path:
    """A folder under signing/, created private (700) for a write; signing/ itself first, private too (made only
    as the folder above a sub-folder it was left readable by others)."""
    config.config_dir()
    config.private_dir(signing_dir(), own=True)
    return config.private_dir(signing_dir().joinpath(*parts), own=True)


def _write(path: Path, data: bytes) -> None:
    files.atomic_write(path, data, mode=0o600, prefix=".tmp-")


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def state() -> dict | None:
    """signing.json when harmonify keeps its files this way (format 2); None when no files were given (the old
    stopgap's file counts as none: nothing was shipped, so nothing is converted)."""
    data = _json(config_path())
    return data if data.get("format") == FORMAT else None


def mode() -> str:
    """profile_mode: "shared" (one profile for all apps, the default) or "per_app"."""
    return config.value("profile_mode") or "shared"


def key_facts(kid: object) -> Key | None:
    """A saved key's facts (no Java, no password); None when it isn't saved whole."""
    if not (isinstance(kid, str) and ID.fullmatch(kid)):
        return None
    k = _json(key_dir(kid) / "key.json")
    try:
        if not all(isinstance(n, str) and n and Path(n).name == n for n in (k["keystore_name"], k["cert_name"])):
            return None  # names only, never a path: uninstall joins them onto its export folder
        return Key(kid, k["alias"], k["leaf_sha256"], _utc(k["cert_not_after"]), k["keystore_name"], k["cert_name"],
                   _not_before(k.get("cert_not_before")), _made(k.get("made")), k.get("auto") is True)
    except (KeyError, ValueError):
        return None


def _not_before(seconds: object) -> datetime | None:
    try:
        return _utc(seconds)
    except ValueError:
        return None


def _made(value: object) -> Made | None:
    """key.json's `made`, or None for anything but a made file name and a number (never trusted as a path)."""
    if not isinstance(value, dict):
        return None
    name, on = value.get("name"), value.get("on")
    if isinstance(name, str) and MADE_NAME.fullmatch(name) and isinstance(on, (int, float)) and not isinstance(on, bool):
        return Made(name, float(on))
    return None


_read_again: dict[str, frozenset[str] | None] = {}  # an old save's IDs from its .p7b, once a run (a JVM); None: unread


def _device_ids(pid: str, p: dict) -> frozenset[str]:
    """The saved device IDs as the profile lists them. A save from before they kept their case has only lower-cased
    `udids`: its .p7b is read again, by Huawei's parser, once a run, until the sweep or a save under the lock adds
    `device_ids` (_add_device_ids). When that read fails, they match in either case, as they did then."""
    if "device_ids" in p:
        return frozenset(p["device_ids"])
    if pid not in _read_again:
        try:
            read = profile_facts(profile_file(pid))
        except (SigningSetupError, OSError, config.ConfigError):
            read = None
        _read_again[pid] = read.udids if read is not None and read.pid == pid else None
    if (ids := _read_again[pid]) is not None:
        return ids
    return frozenset(p["udids"]) | {u.upper() for u in p["udids"]}


def _add_device_ids(pid: str) -> None:
    """Under the signing lock: an old save whose .p7b was read again gains `device_ids`, keeping its age (GRACE).
    Not when the sweep already deleted it: facts without their .p7b would make a later save of it skip the copy."""
    path, ids = profile_file(pid, ".json"), _read_again.get(pid)
    if ids is None or not profile_file(pid).is_file() or not (p := _json(path)) or "device_ids" in p:
        return
    with contextlib.suppress(OSError):  # unwritten: read again next run
        was = path.stat()
        _write(path, json.dumps({**p, "device_ids": sorted(ids)}).encode())
        os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))


def saved_profile(pid: object) -> Profile | None:
    """A saved profile's facts; None when it isn't saved whole."""
    if not (isinstance(pid, str) and ID.fullmatch(pid)):
        return None
    p = _json(profile_file(pid, ".json"))
    try:
        return Profile(pid, p["bundle"], p["type"], _device_ids(pid, p), _utc(p["not_before"]), _utc(p["not_after"]),
                       p["dev_cert_sha256"], p["name"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _newest(profile: Profile) -> tuple[datetime, float]:
    added = _json(profile_file(profile.pid, ".json")).get("added")
    return profile.not_before, added if isinstance(added, (int, float)) else 0.0


def saved_profiles() -> list[Profile]:
    """Every saved profile, newest first (by issue date, then when it was given)."""
    folder = signing_dir() / "profiles"
    found = [p for f in (folder.glob("*.json") if folder.is_dir() else ()) if (p := saved_profile(f.stem))]
    return sorted(found, key=_newest, reverse=True)


def refusal(*passwords: str) -> str | None:
    """Why a password the user typed can't be passed to the signing tools, or None. Java refuses a non-ASCII
    PKCS12 password on Windows, so it is refused on every OS; a line break would end the argument file's line."""
    if any("\r" in p or "\n" in p for p in passwords):
        return "line_break"
    if not all(p.isascii() for p in passwords):
        return "non_ascii"
    return None


def _refuse(trouble: Trouble) -> SigningSetupError:
    return SigningSetupError(trouble.problem, trouble)


def save_key(keystore: Path, alias: str, cert: Path, key_pwd: str, store_pwd: str, made: Made | None = None,
             name: str | None = None, auto: bool = False) -> Key:
    """Checks the key store, its key and the certificate, then keeps copies and both passwords. Saving the same
    files again is harmless. `made`: harmonify made the key store (its file name is then the one kept); `name`: the
    file name to keep instead of `keystore`'s own (a saved copy given again); `auto`: DevEco CLI made them."""
    if (why := refusal(key_pwd, store_pwd)) is not None:
        raise SigningSetupError(why)
    keystore, cert = keystore.resolve(), cert.resolve()  # the tools run inside a private folder
    ks_bytes, cert_bytes = _capped(keystore), _capped(cert)
    names = aliases(keystore, store_pwd)
    if isinstance(names, Trouble):
        raise _refuse(names)
    if not named(names, alias):
        raise _refuse(Trouble("alias_missing", {"alias": alias, "keystore": keystore.name}))
    public = key_public(keystore, alias, key_pwd, store_pwd)
    if isinstance(public, Trouble):
        raise _refuse(public)
    if (found := leaf(cert, public)) is None:
        raise _refuse(Trouble("cert_not_key", {"cert": cert.name, "alias": alias, "keystore": keystore.name}))
    kid = _sha256(b"".join(hashlib.sha256(x).digest() for x in (ks_bytes, alias.encode(), cert_bytes)))[:16]
    key = Key(kid, alias, _sha256(found.public_bytes(Encoding.DER)), found.not_valid_after_utc,
              made.name if made else name or keystore.name, cert.name, found.not_valid_before_utc, made, auto)
    with _lock():
        keys = _folder("keys")
        whole = key_facts(kid) is not None and all((key_dir(kid) / f).is_file() for f in ("keystore.p12", "cert.cer"))
        if whole:
            os.utime(key_dir(kid))  # given again: newer than GRACE, so a sweep elsewhere leaves it until it's a default
        else:
            tmp = Path(tempfile.mkdtemp(prefix=f".{kid}.tmp-", dir=keys))  # mode 700
            _write(tmp / "keystore.p12", ks_bytes)
            _write(tmp / "cert.cer", cert_bytes)
            facts = {"alias": alias, "keystore_name": key.keystore_name, "cert_name": key.cert_name,
                     "leaf_sha256": key.leaf_sha256, "cert_not_after": int(key.cert_not_after.timestamp()),
                     "cert_not_before": int(found.not_valid_before_utc.timestamp()), "added": time.time()}
            if made:
                facts["made"] = {"name": made.name, "on": made.on}
            if auto:
                facts["auto"] = True
            _write(tmp / "key.json", json.dumps(facts).encode())
            if os.path.lexists(key_dir(kid)):  # an earlier copy missing a file: never complete
                files.remove_tree(key_dir(kid))
            files.replace(tmp, key_dir(kid))  # retried on Windows while another program has it open
    # after the files: a kill in between leaves an unreferenced folder, which the sweep deletes with its passwords
    secret_store.put(f"{KEY_PWD}/{kid}", key_pwd)
    secret_store.put(f"{KEYSTORE_PWD}/{kid}", store_pwd)
    return key


def save_profile(path: Path, key: Key, now: datetime | None = None) -> Profile:
    """Checks the profile against the key's stored facts (debug, made for its certificate, not expired), then keeps
    a copy."""
    profile = profile_facts(path)
    data = _capped(path)
    troubles = _profile_troubles(key.leaf_sha256, key.cert_not_after, profile, None, now or datetime.now(timezone.utc))
    if troubles:
        raise _refuse(troubles[0])
    _read_again[profile.pid] = profile.udids  # read just now: an old save of it needs no JVM under the lock
    with _lock():
        _folder("profiles")
        _add_device_ids(profile.pid)
        if saved_profile(profile.pid) is None:
            _write(profile_file(profile.pid), data)
            facts = {"bundle": profile.bundle, "type": profile.type, "device_ids": sorted(profile.udids),
                     "udids": sorted({u.lower() for u in profile.udids}),  # what an older harmonify reads
                     "not_before": int(profile.not_before.timestamp()), "not_after": int(profile.not_after.timestamp()),
                     "dev_cert_sha256": profile.dev_cert_sha256, "name": profile.name, "added": time.time()}
            _write(profile_file(profile.pid, ".json"), json.dumps(facts).encode())  # last: it makes the save whole
    return profile


def _given(p: Path | None) -> str | None:
    return None if p is None else str(Path(p).resolve())


def set_defaults(kid: str | None = None, pid: str | None = None, given: Given = Given()) -> None:
    """Makes the saved key and/or profile the defaults, recording where the user's files came from (`from`). A new
    key keeps the default profile only when that was made for its certificate. The pair replaced stays as
    `previous` until an install with the new one succeeds (confirmed), unless an unconfirmed one is kept already:
    that is the last pair known to be there before. Then the sweep runs. A profile not made for the default key's
    certificate is refused (SigningSetupError, profile_not_cert)."""
    for read in ((state() or {}).get("profile"), pid):  # an old save is read again (a JVM) before the lock, as the sweep does
        saved_profile(read)
    with _lock():
        data = state() or {"format": FORMAT, "key": None, "profile": None, "previous": None}
        old = {"key": data.get("key"), "profile": data.get("profile")}
        source = data.get("from") if isinstance(data.get("from"), dict) else {}
        if kid is not None:
            key, current = key_facts(kid), saved_profile(old["profile"])
            keep = pid is None and mode() == "shared" and key is not None and current is not None and \
                current.dev_cert_sha256 == key.leaf_sha256
            data["key"], data["profile"] = kid, old["profile"] if keep else pid
            source = {"cert": _given(given.cert), "keystore": _given(given.keystore),
                      "profile": source.get("profile") if keep else _given(given.profile) if pid else None}
        elif pid is not None:
            data["profile"] = pid
            source = {"cert": source.get("cert"), "keystore": source.get("keystore"), "profile": _given(given.profile)}
        key, profile = key_facts(data["key"]), saved_profile(pid)
        if pid is not None and (key is None or profile is None or profile.dev_cert_sha256 != key.leaf_sha256):
            # a profile made for another key's certificate (a flow that began before newer files were given)
            raise _refuse(Trouble("profile_not_cert", {"profile": profile.name if profile else pid}))
        if old["key"] and old != {"key": data["key"], "profile": data["profile"]} and not data.get("previous"):
            data["previous"] = old
        data["from"] = source
        _folder()
        files.atomic_write(config_path(), (json.dumps(data, indent=2) + "\n").encode(), mode=0o600,
                           prefix="signing-tmp-", suffix=".json")
    sweep_retired()


def confirmed(kid: str, pid: str) -> None:
    """An install with this pair succeeded: when it is the current default, the replaced pair can go. In "a
    profile for each app" mode the key alone decides."""
    with _lock():
        data = state()
        if data and data.get("previous") and data.get("key") == kid and (
                mode() == "per_app" or data.get("profile") in (pid, None)):  # per app: a default profile left from
            # shared mode (the mode switched) never decides
            data["previous"] = None
            files.atomic_write(config_path(), (json.dumps(data, indent=2) + "\n").encode(), mode=0o600,
                               prefix="signing-tmp-", suffix=".json")


def quick_check(key: Key, profile: Profile, udid: str | None = None, now: datetime | None = None) -> list[Trouble]:
    """check() minus everything that needs a password or Java: the saved copies present, the stored facts (type,
    certificate, end dates, phones). Milliseconds: doctor, device matching, the pause poll and the relay use it."""
    copies = ((key.keystore_name, key_dir(key.kid) / "keystore.p12"), (key.cert_name, key_dir(key.kid) / "cert.cer"),
              (profile.name, profile_file(profile.pid)))
    if missing := [name for name, p in copies if not p.is_file()]:
        return [Trouble("files_missing", {"files": ", ".join(missing)})]
    return _profile_troubles(key.leaf_sha256, key.cert_not_after, profile, udid, now or datetime.now(timezone.utc))


def command() -> str:
    """Where the user gives signing files: setup (its step 11 continues there) while the defaults or their passwords
    are missing or unusable; once step 11 holds (only the phone missing from the profile, say), the files flow."""
    from harmonify.setup import signing_files

    return "harmonify config signing_files" if signing_files.holds() else "harmonify setup"


def fix() -> str:
    return f"give harmonify your signing files: {command()}"


def load(kid: str, pid: str) -> Signer:
    """The signer for a chosen key and profile, with the passwords from the password store."""
    if (key := key_facts(kid)) is None or saved_profile(pid) is None:
        raise _refuse(Trouble("files_missing"))
    try:
        key_pwd, keystore_pwd = secret_store.get(f"{KEY_PWD}/{kid}"), secret_store.get(f"{KEYSTORE_PWD}/{kid}")
    except secret_store.SecretStoreError as e:  # the store's own words (a cancelled Keychain dialog): the files are here
        raise SigningSetupError(str(e)) from None
    if not key_pwd or not keystore_pwd:
        raise SigningSetupError(f"the signing passwords are not in the password store; {fix()}",
                                Trouble("passwords_missing"))
    d = key_dir(kid)
    return Signer(key.alias, d / "cert.cer", d / "keystore.p12", profile_file(pid), key_pwd, keystore_pwd)


def deveco_material(kid: str, pid: str) -> dict[str, str]:
    """A signing config's `material` for DevEco Studio's build: the saved key store, certificate and profile
    by their paths (forward slashes, as DevEco Studio writes them on every OS) and the two passwords sealed for the
    material folder beside the key store, made here when it is missing. Raises SigningSetupError (the files or the
    passwords), OSError or ValueError (the material folder)."""
    from harmonify import signing_material

    s = load(kid, pid)
    if not all(p.is_file() for p in (s.keystore, s.cert, s.profile)):  # a config never points to a missing file
        raise _refuse(Trouble("files_missing"))
    with _lock():  # one material folder per key, whoever finishes first
        store, key = (signing_material.encrypt(key_dir(kid), p) for p in (s.keystore_pwd, s.key_pwd))
    return {"certpath": s.cert.as_posix(), "keyAlias": s.alias, "keyPassword": key, "profile": s.profile.as_posix(),
            "signAlg": "SHA256withECDSA", "storeFile": s.keystore.as_posix(), "storePassword": store}


def choose(run: dict, udids: Collection[str]) -> Choice | Trouble:
    """The key and profile a migration signs with, from its recorded run settings (`record["run"]`):
    the recorded pair, else the current default (one profile for all apps: when its bundle is the recorded one, or
    none is recorded yet; a profile for each app: the newest profile for the recorded bundle made for the default
    key). The first that passes quick_check (and holds one of `udids`, when given); else the first one's problem.
    The only place a continued migration's bundle changes: the caller records the Choice."""
    rec = run.get("signing") if isinstance(run.get("signing"), dict) else {}
    data = state()
    if data is None:  # no files given to harmonify; a recorded pair may still be there (a project's own)
        if not rec:
            return Trouble("files_missing")
        data = {}
    bundle = run.get("bundle") if isinstance(run.get("bundle"), str) else ""
    candidates = [(rec.get("key"), rec.get("profile"))] if rec else []
    default = saved_profile(data.get("profile"))
    if mode() == "per_app":
        if bundle and (key := key_facts(data.get("key"))) is not None:
            mine = [p for p in saved_profiles() if p.bundle == bundle and p.dev_cert_sha256 == key.leaf_sha256]
            candidates += [(key.kid, mine[0].pid)] if mine else []
    elif default is not None and (not bundle or default.bundle == bundle):
        candidates.append((data.get("key"), default.pid))
    first = None
    for kid, pid in dict.fromkeys(candidates):
        key, profile = key_facts(kid), saved_profile(pid)
        if key is None or profile is None:
            troubles = [Trouble("files_missing")]
        else:
            troubles = quick_check(key, profile)
            if not troubles and udids and not profile.udids & set(udids):
                troubles = [Trouble("phone_not_in_profile", {"udid": sorted(udids)[0]})]
        if not troubles:
            assert key is not None and profile is not None
            return Choice(key.kid, profile.pid, profile.bundle)
        first = first or troubles[0]
    if first is not None:
        return first
    if mode() == "shared" and default is not None:  # a recorded bundle the default isn't for
        return Trouble("other_bundle", {"other": default.bundle, "bundle": bundle})
    return Trouble("profile_missing", {"bundle": bundle})


def ready(run: dict) -> Ready:
    """The run's signing check: choose, then the passwords and the full check (Java). Any problem is the Ready's
    trouble; the phone is device matching's."""
    choice = choose(run, ())
    if isinstance(choice, Trouble):
        return Ready(None, None, choice)
    try:
        signer = load(choice.kid, choice.pid)
    except SigningSetupError as e:
        LOG.info(f"the signing files can't be loaded: {e}")
        return Ready(choice, None, e.trouble or Trouble("passwords_missing"))
    key, profile = key_facts(choice.kid), saved_profile(choice.pid)
    troubles = check(key, profile, signer) if key and profile else [Trouble("files_missing")]
    return Ready(choice, signer if not troubles else None, troubles[0] if troubles else None)


def _old_enough(path: Path, cutoff: float) -> bool:
    try:
        return os.lstat(path).st_mtime < cutoff
    except OSError:
        return False


def sweep_retired() -> None:
    """Deletes the signing files new ones replaced, with their passwords, once nothing needs them. Kept: the defaults,
    an unconfirmed `previous`, the newest profile per bundle name, everything an unfinished migration or a finished
    project (project_signing) uses, and anything newer than GRACE. Also the old stopgap's files and passwords, once new
    files exist. Nothing when the index can't be read; a failed delete is a log line, tried again next time."""
    from harmonify.migration import index  # not at import: index imports what imports this module

    try:
        used = [(v.entry.signing_key, v.entry.profile) for v in index.views()
                if v.state != "done" or v.entry.project_signing]
    except config.ConfigError:  # index.unreadable: never taken for "nothing unfinished"
        return
    if not signing_dir().is_dir():
        return
    saved_profiles()  # old saves are read again (a JVM each) before the lock other harmonify commands wait 30 s for
    with _lock():
        data = state()
        if data is None:  # no new files yet: an old setup is kept until they are given
            return
        previous = data.get("previous") if isinstance(data.get("previous"), dict) else {}
        keep_keys = {data.get("key"), previous.get("key"), *(k for k, _ in used)}
        keep_profiles = {data.get("profile"), previous.get("profile"), *(p for _, p in used)}
        newest: dict[str, str] = {}
        for p in saved_profiles():  # newest first
            newest.setdefault(p.bundle, p.pid)
        keep_profiles |= set(newest.values())
        cutoff = time.time() - GRACE
        keys = signing_dir() / "keys"
        for entry in sorted(keys.iterdir()) if keys.is_dir() else []:
            if entry.name in keep_keys or not _old_enough(entry, cutoff):
                continue
            if (key := key_facts(entry.name)) is not None and key.made is not None and not _export_made(entry, key):
                continue
            try:
                if ID.fullmatch(entry.name):  # a whole save had its passwords stored after the files
                    secret_store.delete(f"{KEY_PWD}/{entry.name}")
                    secret_store.delete(f"{KEYSTORE_PWD}/{entry.name}")
                    (entry / "key.json").unlink(missing_ok=True)  # first: a half-deleted key never reads as whole
                files.remove_tree(entry)
            except (secret_store.SecretStoreError, OSError) as e:
                LOG.info(f"couldn't delete the retired signing key {entry.name}: {type(e).__name__}")
        profiles = signing_dir() / "profiles"
        for entry in sorted(profiles.iterdir()) if profiles.is_dir() else []:
            if entry.name.partition(".")[0] in keep_profiles or not _old_enough(entry, cutoff):
                continue
            try:
                entry.unlink()
            except OSError as e:
                LOG.info(f"couldn't delete the retired signing profile {entry.name}: {type(e).__name__}")
        for pid in list(_read_again):
            _add_device_ids(pid)
        # the old stopgap kept its files directly under signing/; format 2 keeps only signing.json there
        old = [e for e in signing_dir().iterdir() if e.name != "signing.json" and not e.is_dir()]
        try:
            if any(not e.name.startswith("signing-tmp-") for e in old):
                for name in (KEY_PWD, KEYSTORE_PWD):  # the stopgap's put never listed them: removed from the store
                    secret_store._remove(name)  # itself, then from the list should a later put have listed them
                    secret_store.delete(name)
            for e in old:
                e.unlink()
        except (secret_store.SecretStoreError, OSError) as e:
            LOG.info(f"couldn't delete the old signing setup: {type(e).__name__}")


def _export_made(entry: Path, key: Key) -> bool:
    """Before a retired key harmonify made is deleted: when it is the key's last copy (a renewal's old copy isn't),
    its key store and certificate go to Downloads/harmonify-signing once, so the customer keeps the key. False when
    the copy failed: the key is kept and tried again next sweep."""
    from harmonify import uninstall
    from harmonify.messages import t

    assert key.made is not None
    others = (e for e in entry.parent.iterdir() if e != entry)
    if any((k := key_facts(e.name)) is not None and k.made is not None and k.made.name == key.made.name
           for e in others) or "exported" in _json(entry / "key.json"):
        return True
    try:
        dest = uninstall.save_signing([(entry / "keystore.p12", key.keystore_name), (entry / "cert.cer", key.cert_name)],
                                      host.downloads_dir() / "harmonify-signing")
        _write(entry / "key.json", json.dumps(_json(entry / "key.json") | {"exported": str(dest)}).encode())
    except OSError as e:
        why = "macOS's privacy setting for Downloads" if host.privacy_folder(e.filename or host.downloads_dir(), e) \
            else type(e).__name__
        LOG.info(f"couldn't copy the retired key harmonify made ({entry.name}) to Downloads: {why}")
        return False
    LOG.info(f"copied the retired key harmonify made ({entry.name}) to {dest}")
    print(t("signing.made_exported", date=day(datetime.fromtimestamp(key.made.on, timezone.utc)), folder=dest))
    return True


def saved_files() -> list[tuple[Path, str]]:
    """Each saved file with the name it was given as (uninstall copies them to one folder): a later file whose
    name is taken gets -2, -3, ... before its suffix."""
    out, taken = [], set()

    def add(path: Path, name: str) -> None:
        stem, dot, suffix = name.rpartition(".") if "." in name else (name, "", "")
        unique, n = name, 1
        while unique.casefold() in taken:
            n += 1
            unique = f"{stem}-{n}{dot}{suffix}"
        taken.add(unique.casefold())
        out.append((path, unique))

    keys = signing_dir() / "keys"
    for d in sorted(keys.iterdir()) if keys.is_dir() else []:
        if (key := key_facts(d.name)) is not None:
            add(d / "keystore.p12", key.keystore_name)
            add(d / "cert.cer", key.cert_name)
    for p in saved_profiles():
        add(profile_file(p.pid), p.name)
    for path, made in waiting_keys():  # a key still waiting for its certificate is never lost
        add(path, made.name)
    return out


def describe(trouble: Trouble) -> str:
    """The trouble in the user's language."""
    from harmonify.messages import t  # not at import: hmfy imports this module

    d = trouble.details
    match trouble.problem:
        case "passwords_missing":
            return t("signing.no_passwords")
        case "keystore_password":
            return t("signing.keystore_pwd_wrong")
        case "key_password":
            return t("signing.key_pwd_wrong", alias=d.get("alias", ""))
        case "alias_chars":
            return t("signing.alias_chars", alias=d.get("alias", ""))
        case "cert_not_key":
            return t("signing.cert_not_key", cert=d.get("cert", ""), alias=d.get("alias", ""),
                     keystore=d.get("keystore", ""))
        case "release_profile":
            return t("signing.profile_release", file=d.get("file", ""))
        case "profile_not_cert":
            return t("signing.profile_not_cert", profile=d.get("profile", ""))
        case "cert_expired":
            return t("signing.cert_expired", date=d.get("date", ""))
        case "profile_expired":
            return t("signing.profile_expired", date=d.get("date", ""))
        case "phone_not_in_profile":
            return t("signing.phone_not_in", serial=d.get("serial") or short(d.get("udid", "")), udid=d.get("udid", ""))
        case "not_keystore":
            return t("signing.not_keystore", file=d.get("file", ""))
        case "not_profile":
            return t("signing.not_profile", file=d.get("file", ""))
        case "other_bundle":
            return t("signing.other_bundle", other=d.get("other", ""), bundle=d.get("bundle", ""))
        case "make_failed":
            return t("signing.make.failed", detail=d.get("detail", ""))
        case "csr_failed":
            return t("signing.csr_failed", folder=d.get("folder", ""), detail=d.get("detail", ""))
        case "install_refused":  # the phone's own words
            return d.get("why", "")
    return t("signing.no_setup")  # files or the default profile missing, an alias gone


def short(udid: str) -> str:
    """A device ID as a phone is named when its serial isn't known: 4f1a…c2."""
    return f"{udid[:4]}…{udid[-2:]}" if len(udid) > 8 else udid
