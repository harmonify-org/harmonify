"""The certificates harmonify and the tools it runs trust: this computer's own store (Windows' ROOT
store minus `disallowed`; on Linux the system bundle) plus the company root certificate when one is given, plus (for
the tools) the user's own certificate files.

- `ssl_context()`: harmonify's own HTTPS, verified by the OS (`truststore`) plus the company file and the user's own
  certificate files;
- `bundle()`: `<settings>/network/trust.pem`, for Node (`NODE_EXTRA_CA_CERTS`) and Codex;
- `java_truststore(java_home)`: that JDK's own roots minus the ones this computer distrusts, plus the bundle, for
  Gradle (in the tool folder: builds only);
- `company()`: harmonify's copy of the company file, made by the `company_certificate` setting's check."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import warnings
from pathlib import Path

from harmonify.system import files
from harmonify.toolchain import paths

PEM = re.compile(rb"-----BEGIN CERTIFICATE-----\r?\n.+?\r?\n-----END CERTIFICATE-----", re.S)
LIMIT = 1 << 20  # a company certificate file larger than this isn't one
STORE_PASSWORD = "changeit"  # the JDK's public default for cacerts: the store holds no secret
LINUX_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem",
                 "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/ca-bundle.pem")
SERVER_AUTH = "1.3.6.1.5.5.7.3.1"
MAC_ROOTS = "/System/Library/Keychains/SystemRootCertificates.keychain"
MAC_SSL = bytes.fromhex("2a864886f763640103")  # 1.2.840.113635.100.1.3: macOS's SSL policy in a trust setting
MAC_USER, MAC_ADMIN, MAC_SYSTEM = 0, 1, 2  # SecTrustSettingsDomain
MAC_NO_SETTINGS = -25263  # errSecNoTrustSettings: the domain has none
MAC_TRUST_WAIT = 60  # seconds for one domain's trust settings, as `security` had
KEYTOOL_ENTRY = re.compile(r"^Alias name: (.+?)\r?\n.*?(-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----)",
                           re.S | re.M)  # `keytool -list -rfc` in English
MAC_CERT = re.compile(rb"^SHA-1 hash: ([0-9A-F]{40})\r?\n(-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----)",
                      re.S | re.M)
# the user's own certificate files stay trusted when harmonify points these at its bundle: adding never removes a root.
# Codex reads CODEX_CA_CERTIFICATE, then SSL_CERT_FILE; Node reads NODE_EXTRA_CA_CERTS. Our own bundle named
# there (a harmonify started by harmonify) adds nothing new: every certificate is kept once
OWN_VARS = ("NODE_EXTRA_CA_CERTS", "CODEX_CA_CERTIFICATE", "SSL_CERT_FILE")
_warm = threading.Lock()
_warmed: list[bool] = []
_skipped: set[tuple[str, str]] = set()  # the user's certificate files already logged as skipped


class Unusable(Exception):
    """Not a certificate file (.cer, .crt or .pem)."""


def company() -> Path:
    """harmonify's copy of the company root certificate (may not exist): the copy is what's used, so moving the
    original breaks nothing."""
    from harmonify import config

    return config.config_path() / "network" / "company.pem"


def read_certificates(data: bytes) -> bytes:
    """The certificates in `data` (PEM with one or more, or one DER) as PEM; raises Unusable for anything else."""
    from cryptography import x509

    if len(data) > LIMIT:
        raise Unusable
    blocks = PEM.findall(data)
    try:
        if blocks:
            certs = [x509.load_pem_x509_certificate(b) for b in blocks]
        else:
            certs = [x509.load_der_x509_certificate(data)]
    except ValueError:
        raise Unusable from None
    from cryptography.hazmat.primitives.serialization import Encoding

    return b"".join(c.public_bytes(Encoding.PEM) for c in certs)


def save_company(path: Path) -> None:
    """Checks the file at `path` and copies its certificates to `company()`; raises Unusable."""
    from harmonify import config

    try:
        with open(path, "rb") as f:
            data = f.read(LIMIT + 1)
    except OSError:
        raise Unusable from None
    pem = read_certificates(data)
    folder = config.private_dir(config.config_dir() / "network", own=True)
    files.atomic_write(folder / "company.pem", pem, mode=0o600, prefix=".company-")


def ssl_context(company_file: Path | None = None) -> ssl.SSLContext:
    """The OS verifier (Windows' own chain building, which fetches missing roots; Linux's OpenSSL store) plus the
    company file (`company()` unless given) and the user's own certificate files (OWN_VARS), as the tools get them.
    Only OpenSSL reads SSL_CERT_FILE, and there it replaces the system file: that file is added back, since adding
    never removes a root."""
    import truststore

    ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if (f := company_file or company()).is_file():
        ctx.load_verify_locations(cafile=str(f))
    own = b"".join(_own(var) for var in OWN_VARS)
    if os.environ.get("SSL_CERT_FILE") and sys.platform not in ("win32", "darwin"):
        own += _system_roots()
    for cert in dict.fromkeys(PEM.findall(own)):  # each once, one at a time: a damaged block in a user's file costs only itself
        with contextlib.suppress(ssl.SSLError, UnicodeDecodeError):
            ctx.load_verify_locations(cadata=cert.decode("ascii"))
    return ctx


def _windows_roots() -> bytes:
    """The current user's ROOT store (what IT installs by policy included), certificates trusted for server
    authentication only, minus every one in `disallowed`. Not the CA store: intermediates aren't anchors."""
    banned = {hashlib.sha256(c).digest() for c in _windows_disallowed()}
    return b"".join(ssl.DER_cert_to_PEM_cert(c).encode() for c, enc, trust in
                    ssl.enum_certificates("ROOT")  # type: ignore[attr-defined]
                    if enc == "x509_asn" and (trust is True or SERVER_AUTH in trust)
                    and hashlib.sha256(c).digest() not in banned)


def _windows_disallowed() -> list[bytes]:
    return [c for c, enc, _ in ssl.enum_certificates("disallowed") if enc == "x509_asn"]  # type: ignore[attr-defined]


def _distrusted() -> frozenset[str]:
    """SHA-1s (hex, upper case) of the certificates this computer distrusts: Windows' `disallowed` store, the ones
    macOS's trust settings mark untrusted for SSL; none on Linux, whose bundle just leaves them out."""
    if sys.platform == "win32":
        return frozenset(hashlib.sha1(c).hexdigest().upper() for c in _windows_disallowed())
    if sys.platform == "darwin":
        return frozenset(_mac_verdicts()[1])
    return frozenset()


def warm_up(hosts: tuple[str, ...]) -> None:
    """Windows adds some trusted roots only when a connection needs them: one verified handshake to each host
    harmonify will use, once per process, before the store is read."""
    import socket

    from harmonify.system import bounded

    with _warm:
        if _warmed:
            return
        _warmed.append(True)

    from harmonify.system import network

    p = network.proxy()

    def shake(host: str) -> None:  # through the proxy when one applies: a proxy-only network fails every direct try
        via = p.url(login=True) if isinstance(p, network.Proxy) and not network.bypassed(host, p.bypass) else None
        if via is None:
            s = socket.create_connection((host, 443), 5)
        else:
            s, status, _ = network._tunnel(host, 443, via, 5, login=bool(p.user))
            if status != 200:
                s.close()
                return
        with s, ssl_context().wrap_socket(s, server_hostname=host):
            pass

    def quiet(host: str) -> None:  # a host that fails (offline, blocked) is skipped without a word
        try:
            bounded(lambda: shake(host), 6)
        except BaseException:
            pass

    threads = [threading.Thread(target=quiet, args=(h,), daemon=True) for h in hosts]
    for th in threads:
        th.start()
    for th in threads:
        th.join(7)


def _system_roots() -> bytes:
    if sys.platform == "win32":
        from harmonify.system import network

        warm_up(network.warm_hosts())
        return _windows_roots()
    if sys.platform == "darwin":
        return _macos_roots()
    cafile = ssl.get_default_verify_paths().openssl_cafile  # the system's own file: a user's SSL_CERT_FILE is added
    for f in (cafile, *LINUX_BUNDLES):
        if f and os.path.isfile(f):
            with open(f, "rb") as fh:
                return b"".join(m + b"\n" for m in PEM.findall(fh.read()))
    return b""


def _macos_roots() -> bytes:
    """macOS's roots, minus any marked untrusted, plus the certificates the user or an admin (a profile included)
    trusted for SSL: what macOS's own verifier accepts, as a file for the tools. A setting for one app, or for
    another use than SSL, doesn't count."""
    trusted, denied = _mac_verdicts()
    roots = MAC_CERT.findall(_mac("find-certificate", "-a", "-Z", "-p", MAC_ROOTS))
    others = MAC_CERT.findall(_mac("find-certificate", "-a", "-Z", "-p"))  # the user's keychains and the System one
    chosen = [pem for sha1, pem in roots if sha1.decode() not in denied]
    chosen += [pem for sha1, pem in others if sha1.decode() in trusted - denied]
    return b"".join(pem + b"\n" for pem in dict.fromkeys(chosen))


def _mac_verdicts() -> tuple[set[str], set[str]]:
    """(trusted, denied) for SSL across macOS's trust settings domains, as SHA-1s (hex, upper case)."""
    trusted, denied = set(), set()
    for domain in (MAC_SYSTEM, MAC_ADMIN, MAC_USER):
        for sha1, entry in _mac_trust_settings(domain).items():
            if (verdict := _mac_ssl_verdict(entry)) is not None:
                (trusted if verdict else denied).add(sha1.upper())
    return trusted, denied


def _mac(*args: str) -> bytes:
    try:
        return subprocess.run(["/usr/bin/security", *args], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=60).stdout or b""
    except (OSError, subprocess.SubprocessError):
        return b""


def _mac_trust_export(domain: int) -> tuple[int, bytes]:
    """(status, plist) of SecTrustSettingsCreateExternalRepresentation, what `security trust-settings-export` prints
    as text: the status is the same in every language, its message isn't."""
    import ctypes

    sec = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    sec.SecTrustSettingsCreateExternalRepresentation.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    sec.SecTrustSettingsCreateExternalRepresentation.restype = ctypes.c_int32
    cf.CFDataGetLength.argtypes = cf.CFDataGetBytePtr.argtypes = cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFDataGetLength.restype = ctypes.c_long
    cf.CFDataGetBytePtr.restype = ctypes.c_void_p
    data = ctypes.c_void_p()
    status = sec.SecTrustSettingsCreateExternalRepresentation(domain, ctypes.byref(data))
    if status or not data.value:
        return status, b""
    try:
        return 0, ctypes.string_at(cf.CFDataGetBytePtr(data), cf.CFDataGetLength(data))
    finally:
        cf.CFRelease(data)


def _mac_trust_settings(domain: int) -> dict:
    """{SHA-1: entry} of one trust settings domain; {} when it has none. Any other failure stops: a root an admin
    distrusted must never reach the tools because its settings couldn't be read."""
    import plistlib

    from harmonify import config
    from harmonify.system import bounded

    try:  # trustd answers over XPC with no deadline of its own: a stalled one is a failure, never a hang
        status, raw = bounded(lambda: _mac_trust_export(domain), MAC_TRUST_WAIT, key=f"mac-trust-{domain}")
    except (OSError, AttributeError):  # no answer in time (TimeoutError), or Security.framework not loadable
        status, raw = -1, b""
    if status == MAC_NO_SETTINGS:
        return {}
    try:
        found = plistlib.loads(raw).get("trustList", {}) if not status else None
    except (plistlib.InvalidFileException, AttributeError, ValueError):
        found = None
    if not isinstance(found, dict):
        raise config.ConfigError.keyed("network.trust_unreadable.macos", status=status)
    return found


def _mac_ssl_verdict(entry: object) -> bool | None:
    """True: trusted for SSL; False: marked untrusted for it; None: no say (another use, one app, one host or key
    use, unspecified). No settings, or an empty list, is trust for every use."""
    settings = entry.get("trustSettings") if isinstance(entry, dict) else None
    if settings is None or settings == []:
        return True
    verdict = None
    for s in settings if isinstance(settings, list) else []:
        if not isinstance(s, dict) or "kSecTrustSettingsApplication" in s:
            continue
        narrow = "kSecTrustSettingsPolicyString" in s or "kSecTrustSettingsKeyUsage" in s  # one host, or one key use
        name, policy = s.get("kSecTrustSettingsPolicyName"), s.get("kSecTrustSettingsPolicy")
        if name not in (None, "sslServer") or name is None and policy is not None and bytes(policy) != MAC_SSL:
            continue
        result = s.get("kSecTrustSettingsResult", 1)  # 1 trust as root, 2 trust, 3 deny, 4 unspecified
        if result == 3:
            return False
        if result in (1, 2) and not narrow:  # trust for one host isn't trust for every host the tools reach
            verdict = True
    return verdict


def _tools_network() -> Path:
    """`<tools_dir>/network`, made private where missing (the Java trust stores: only builds use them, after setup's
    tools question)."""
    from harmonify import config, toolchain

    root = toolchain.tools_dir()
    own = root == config.default_tools_dir()  # as toolchain.install: Windows repairs only harmonify's own folders
    if own:
        config.config_dir()  # made private first, as toolchain.install does
    return config.private_dir(config.private_dir(root, "tools", own=own) / toolchain.NETWORK, own=True)


def _drop_old_bundle() -> None:
    """Older versions kept the bundle in the tool folder's network/: harmonify's own file there is deleted, never
    through a link, and nothing is made."""
    import contextlib

    from harmonify import config, toolchain

    with contextlib.suppress(OSError, files.Replaced, config.ConfigError):
        if (root := toolchain.tools_dir()).is_dir():
            files.unlink_beneath(root, f"{toolchain.NETWORK}/trust.pem")


def _own(var: str) -> bytes:
    """The certificates in the file the user's own `var` names (a link to one counts): a regular file, PEM only, the
    first LIMIT * 8 bytes. Anything else is skipped with a log line (once per process for each variable and path),
    never an error. Opened without blocking before it is checked, so a pipe or device named there never hangs."""
    if not (path := os.environ.get(var)):
        return b""
    found: list[bytes] = []
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise OSError("not a file")
            found = PEM.findall(f.read(LIMIT * 8))
        why = "" if found else "holds no PEM certificate"
    except OSError as e:
        why = str(e)
    if why and (var, path) not in _skipped:
        _skipped.add((var, path))
        logging.getLogger("harmonify.system").warning(f"{var} ({path}) is skipped: {why}")
    return b"".join(m + b"\n" for m in found)


def bundle() -> Path:
    """`<settings>/network/trust.pem`, beside the company file: this computer's roots, the company file and the user's
    own certificate files (OWN_VARS), rewritten (atomic, mode 600) only when its content changes. In the settings folder,
    which setup makes first: setup's AI step signs in with it before the tools question, and nothing goes into the tool
    folder before that."""
    from harmonify import config

    data = _system_roots()
    if (c := company()).is_file():
        data += c.read_bytes()
    out = config.private_dir(config.config_dir() / "network", own=True) / "trust.pem"
    _drop_old_bundle()
    data += b"".join(_own(var) for var in OWN_VARS)
    data = b"".join(m + b"\n" for m in dict.fromkeys(PEM.findall(data)))
    try:
        same = out.read_bytes() == data
    except OSError:
        same = False
    if not same:
        files.atomic_write(out, data, mode=0o600, prefix=".trust-")
    return out


def java_truststore(java_home: Path) -> Path:
    """`<tools_dir>/network/java-<hash>.p12` for the JDK at `java_home`: its own cacerts minus the roots this computer
    distrusts, plus the bundle's certificates; made again when it is missing or older than either."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12

    pem = bundle()
    distrusted = _distrusted()
    cacerts = java_home / "lib/security/cacerts"
    named = "\n".join([str(java_home), *sorted(distrusted)])  # another distrust list is another store, made new
    out = _tools_network() / f"java-{hashlib.sha256(named.encode()).hexdigest()[:16]}.p12"
    try:
        if out.stat().st_mtime >= max(pem.stat().st_mtime, cacerts.stat().st_mtime):
            return _readable(out)  # one an older harmonify left, which only its owner could read
    except OSError:
        pass
    certs = []
    with warnings.catch_warnings():  # a system root with a negative serial (Java's own store has one) still counts
        warnings.simplefilter("ignore")
        for block in PEM.findall(pem.read_bytes()):
            try:
                certs.append(x509.load_pem_x509_certificate(block))
            except ValueError:  # one odd root in a system bundle never costs the others
                continue
    entries = [pkcs12.PKCS12Certificate(c, f"harmonify-{i}".encode()) for i, c in enumerate(certs)]
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".java-") as tmp:
        added, merged = Path(tmp) / "added.p12", Path(tmp) / "merged.p12"
        merged.write_bytes(cacerts.read_bytes())
        merged.chmod(0o600)
        if distrusted:
            keytool = paths.keytool(java_home)
            listed = _keytool(keytool, "-list", "-rfc", "-keystore", str(merged), "-storepass", STORE_PASSWORD)
            for alias, cert in KEYTOOL_ENTRY.findall(listed):
                if hashlib.sha1(ssl.PEM_cert_to_DER_cert(cert)).hexdigest().upper() in distrusted:
                    _keytool(keytool, "-delete", "-alias", alias, "-keystore", str(merged), "-storepass", STORE_PASSWORD)
        if entries:  # none (a Linux without a CA bundle or company file): the JDK's own roots; an empty PKCS12 fails
            password = BestAvailableEncryption(STORE_PASSWORD.encode())
            added.write_bytes(pkcs12.serialize_java_truststore(entries, password))
            _keytool(paths.keytool(java_home), "-importkeystore", "-noprompt", "-srckeystore", str(added),
                     "-srcstoretype", "PKCS12", "-srcstorepass", STORE_PASSWORD, "-destkeystore", str(merged),
                     "-deststorepass", STORE_PASSWORD)
        files.replace(merged, out)
    files.fsync_dir(out.parent)
    return _readable(out)


def _keytool(keytool: Path, *args: str) -> str:
    r = subprocess.run([str(keytool), "-J-Duser.language=en", "-J-Duser.country=US", *args], stdin=subprocess.DEVNULL,
                       capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    if r.returncode:
        raise OSError(f"keytool couldn't make the Java trust store: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def _readable(store: Path) -> Path:
    """`store`, which a build's box reads where its folder lets it (Windows: what the folder passes on, now and when a
    box is let in later; win32.inherit)."""
    if os.name == "nt":
        from harmonify.system import win32

        win32.inherit(store)
    return store
