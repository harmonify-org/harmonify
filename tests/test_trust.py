import datetime
import hashlib
import http.server
import ssl
import subprocess
import threading
import urllib.error

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from harmonify import config, toolchain
from harmonify.system import network, trust

UNTRUSTED = "CERTIFICATE_VERIFY_FAILED|not trusted"  # OpenSSL's words, Windows' and macOS's
JDK = config._java_found()  # this computer's JDK (~/jdk-21), found before any test moves the home folder


def _cert(name, key, issuer=None, issuer_key=None, ca=False):
    now = datetime.datetime.now(datetime.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
         .issuer_name(issuer or x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if not ca:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)  # macOS asks for it
    return b.sign(issuer_key or key, hashes.SHA256())


@pytest.fixture
def https(tmp_path, monkeypatch):
    """A local HTTPS server whose certificate a throwaway CA signed; yields (url, the CA's PEM file)."""
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "SSL_CERT_FILE"):
        monkeypatch.delenv(var, raising=False)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca = _cert("harmonify test CA", ca_key, ca=True)
    leaf = _cert("localhost", key, ca.subject, ca_key)
    (tmp_path / "ca.der").write_bytes(ca.public_bytes(serialization.Encoding.DER))
    (tmp_path / "leaf.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "leaf.pem")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.socket.setblocking(False)  # a client gone between select and accept: skipped, never a hung accept
    serving = threading.Thread(target=srv.serve_forever, daemon=True)
    serving.start()
    try:
        yield f"https://localhost:{srv.server_address[1]}/", tmp_path / "ca.der", ca
    finally:
        srv.shutdown()
        serving.join(5)  # the thread ends before its socket closes: never an accept on a reused fd number
        srv.server_close()


def test_company_certificate(https, tmp_path):
    """The company certificate makes harmonify's HTTPS trust a server it signed, through a copy; a non-certificate fails."""
    url, ca_file, ca = https
    with pytest.raises(urllib.error.URLError, match=UNTRUSTED):
        network.urlopen(url, timeout=5)
    config.set_value("company_certificate", str(ca_file))
    ca_file.rename(tmp_path / "moved.der")
    with network.urlopen(url, timeout=5) as r:
        assert r.status == 200
    assert ca.public_bytes(serialization.Encoding.PEM) in trust.bundle().read_bytes()
    (tmp_path / "x.pem").write_text("not a certificate", encoding="utf-8")
    with pytest.raises(SystemExit, match="isn't a certificate file"):
        config.set_value("company_certificate", str(tmp_path / "x.pem"))
    from harmonify.cli import config as config_cli

    config_cli._reset("company_certificate")  # the setting's own reset
    assert not trust.company().exists()


def test_windows_store(monkeypatch):
    """From Windows, only ROOT certificates trusted for server authentication and not disallowed; never intermediates."""
    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(4)]
    good, banned, signing_only, intermediate = [
        _cert(n, k, ca=True).public_bytes(serialization.Encoding.DER)
        for n, k in zip(("good", "banned", "code signing", "intermediate"), keys)]
    stores = {"ROOT": [(good, "x509_asn", True), (banned, "x509_asn", True),
                       (signing_only, "x509_asn", {"1.3.6.1.5.5.7.3.3"})],
              "CA": [(intermediate, "x509_asn", True)], "disallowed": [(banned, "x509_asn", True)]}
    monkeypatch.setattr(ssl, "enum_certificates", lambda store: stores[store], raising=False)
    got = trust._windows_roots()
    pems = {hashlib.sha256(ssl.PEM_cert_to_DER_cert(b.decode())).digest()
            for b in trust.PEM.findall(got)}
    assert pems == {hashlib.sha256(good).digest()}


def test_macos_store(monkeypatch):
    """macOS: its roots minus admin-distrusted ones, plus ones the user trusted for SSL; unreadable trust settings stop."""
    import plistlib

    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(8)]
    names = ("root", "banned root", "company", "mail only", "one app", "just kept", "one host", "profile root")
    der = dict(zip(names, (_cert(n, k, ca=True).public_bytes(serialization.Encoding.DER) for n, k in zip(names, keys))))
    sha1 = {n: hashlib.sha1(d).hexdigest().upper() for n, d in der.items()}

    def listing(*which):
        return b"".join(f"SHA-256 hash: {'0' * 64}\nSHA-1 hash: {sha1[n]}\n".encode()
                        + ssl.DER_cert_to_PEM_cert(der[n]).encode() for n in which)
    ssl_policy = {"kSecTrustSettingsPolicy": trust.MAC_SSL, "kSecTrustSettingsPolicyName": "sslServer"}
    # the system's own domain bans a root; "Always Trust", or a profile's root, has an empty list or none at all
    domains = {trust.MAC_SYSTEM: {sha1["banned root"]: {"trustSettings": [ssl_policy | {"kSecTrustSettingsResult": 3}]}},
               trust.MAC_ADMIN: {sha1["profile root"]: {}},
               trust.MAC_USER: {sha1["company"]: {"trustSettings": []},
                    sha1["mail only"]: {"trustSettings": [{"kSecTrustSettingsPolicyName": "SMIME",
                                                           "kSecTrustSettingsResult": 1}]},
                    sha1["one app"]: {"trustSettings": [ssl_policy | {"kSecTrustSettingsApplication": b"app"}]},
                    sha1["one host"]: {"trustSettings": [ssl_policy | {"kSecTrustSettingsPolicyString": "a.corp"}]}}}

    def security(*args):
        return listing("root", "banned root") if trust.MAC_ROOTS in args else listing(
            "company", "mail only", "one app", "just kept", "one host", "profile root")
    monkeypatch.setattr(trust, "_mac", security)

    def export(domain):
        if domain not in domains:
            return trust.MAC_NO_SETTINGS, b""
        return 0, plistlib.dumps({"trustList": domains[domain], "trustVersion": 1})
    monkeypatch.setattr(trust, "_mac_trust_export", export)

    def got():
        return {hashlib.sha1(ssl.PEM_cert_to_DER_cert(b.decode())).hexdigest().upper()
                for b in trust.PEM.findall(trust._macos_roots())}
    assert got() == {sha1["root"], sha1["company"], sha1["profile root"]}
    del domains[trust.MAC_ADMIN]  # a domain with no settings is no setting: the profile root goes, nothing stops
    assert got() == {sha1["root"], sha1["company"]}
    for failed in ((-25300, b""), (0, b"not a plist")):  # any other status, or what isn't a trust list, stops
        monkeypatch.setattr(trust, "_mac_trust_export", lambda domain, f=failed: f if domain == trust.MAC_SYSTEM
                            else export(domain))
        with pytest.raises(config.ConfigError) as e:
            trust._macos_roots()
        assert e.value.key == "network.trust_unreadable.macos"
    stalled = threading.Event()  # trustd never answers: the same stop after the wait, never a hang
    monkeypatch.setattr(trust, "MAC_TRUST_WAIT", 0.1)
    monkeypatch.setattr(trust, "_mac_trust_export", lambda domain: stalled.wait() and (0, b""))
    try:
        with pytest.raises(config.ConfigError) as e:
            trust._macos_roots()
        assert e.value.key == "network.trust_unreadable.macos"
    finally:
        stalled.set()


def test_java_truststore(https):
    """The JDK's own roots stay, the company's are added (keytool lists both); skips without a JDK."""
    url, ca_file, ca = https
    if (jdk := JDK) is None:
        pytest.skip("no JDK")
    keytool = jdk / "bin/keytool"
    if not keytool.is_file():
        pytest.skip("no keytool")
    config.set_value("company_certificate", str(ca_file))
    store = trust.java_truststore(jdk)

    def entries(path, *password):
        out = subprocess.run([str(keytool), "-list", "-keystore", str(path), *password], capture_output=True,
                             encoding="utf-8", timeout=60, input="\n").stdout
        return out.count("trustedCertEntry"), out

    own, _ = entries(jdk / "lib/security/cacerts", "-storepass", "changeit")
    n, listed = entries(store, "-storepass", trust.STORE_PASSWORD, "-v")
    assert n > own and "harmonify test CA" in listed


def test_java_truststore_leaves_out_the_roots_the_system_distrusts(https, tmp_path, monkeypatch):
    """A root this computer distrusts is left out of the Java trust store, and a change to that list remakes the store."""
    url, ca_file, ca = https
    if (jdk := JDK) is None or not (keytool := jdk / "bin/keytool").is_file():
        pytest.skip("no JDK")
    cacerts = tmp_path / "jdk/lib/security/cacerts"
    cacerts.parent.mkdir(parents=True)
    cacerts.write_bytes((jdk / "lib/security/cacerts").read_bytes())
    subprocess.run([str(keytool), "-importcert", "-noprompt", "-alias", "a root the system distrusts", "-file",
                    str(ca_file), "-keystore", str(cacerts), "-storepass", "changeit"], capture_output=True, check=True)
    monkeypatch.setattr(trust.paths, "keytool", lambda home: keytool)
    sha1 = hashlib.sha1(ca.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
    for distrusted, kept in ((frozenset(), True), (frozenset({sha1}), False)):
        monkeypatch.setattr(trust, "_distrusted", lambda d=distrusted: d)
        store = trust.java_truststore(tmp_path / "jdk")
        listed = subprocess.run([str(keytool), "-list", "-v", "-keystore", str(store), "-storepass", trust.STORE_PASSWORD],
                                capture_output=True, encoding="utf-8", timeout=60).stdout
        assert ("harmonify test CA" in listed) is kept and "trustedCertEntry" in listed


def test_a_bundle_without_certificates_makes_the_jdks_own_roots_the_store(tmp_path, monkeypatch):
    """With no CA bundle and no company file, the Java trust store is the JDK's own roots."""
    (tmp_path / "jdk/lib/security").mkdir(parents=True)
    (tmp_path / "jdk/lib/security/cacerts").write_bytes(b"the JDK's own roots")
    (tmp_path / "trust.pem").write_bytes(b"")
    (tmp_path / "network").mkdir()
    monkeypatch.setattr(trust, "bundle", lambda: tmp_path / "trust.pem")
    monkeypatch.setattr(trust, "_tools_network", lambda: tmp_path / "network")
    monkeypatch.setattr(trust, "_distrusted", frozenset)  # whatever this computer distrusts
    monkeypatch.setattr(trust.paths, "keytool", lambda home: pytest.fail("keytool ran"))
    assert trust.java_truststore(tmp_path / "jdk").read_bytes() == b"the JDK's own roots"


def test_users_own_node_certificates_stay(https, tmp_path, monkeypatch):
    """A user's own NODE_EXTRA_CA_CERTS stays trusted when harmonify points the variable at its bundle, never growing."""
    url, ca_file, ca = https
    pem = ca.public_bytes(serialization.Encoding.PEM)
    (tmp_path / "corp.pem").write_bytes(pem)
    monkeypatch.setenv("NODE_EXTRA_CA_CERTS", str(tmp_path / "corp.pem"))
    config.config_dir()
    env = network.child_env({"NODE_EXTRA_CA_CERTS": str(tmp_path / "corp.pem")})
    bundle = trust.bundle()
    assert env["NODE_EXTRA_CA_CERTS"] == str(bundle) and pem in bundle.read_bytes()
    before = bundle.read_bytes()
    monkeypatch.setenv("NODE_EXTRA_CA_CERTS", str(bundle))
    assert trust.bundle().read_bytes() == before


def test_users_own_codex_certificates_stay(tmp_path, monkeypatch):
    """A GPT user's own CODEX_CA_CERTIFICATE stays trusted when harmonify points Codex at its bundle."""
    from harmonify.ai.codex import Codex

    ca = _cert("own proxy CA", ec.generate_private_key(ec.SECP256R1()), ca=True)
    pem = ca.public_bytes(serialization.Encoding.PEM)
    (tmp_path / "own.pem").write_bytes(pem)
    monkeypatch.setenv("CODEX_CA_CERTIFICATE", str(tmp_path / "own.pem"))
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path))
    config.config_dir()
    codex = Codex()
    for env in (codex.sign_in_env(), codex._base_env(None)):
        for var in ("CODEX_CA_CERTIFICATE", "SSL_CERT_FILE"):
            assert pem in open(env[var], "rb").read(), var


def test_own_https_trusts_users_certificate_files(https, tmp_path, monkeypatch):
    """harmonify's own HTTPS trusts the user's certificate variables as the tools do; a damaged block costs only itself."""
    url, ca_file, ca = https
    with pytest.raises(urllib.error.URLError, match=UNTRUSTED):
        network.urlopen(url, timeout=5)
    damaged = b"-----BEGIN CERTIFICATE-----\nnot base64 \xff\n-----END CERTIFICATE-----\n"
    (tmp_path / "own.pem").write_bytes(damaged + ca.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setenv("CODEX_CA_CERTIFICATE", str(tmp_path / "own.pem"))
    with network.urlopen(url, timeout=5) as r:
        assert r.status == 200


def test_warm_up_is_quiet(monkeypatch):
    """Offline, in China or behind a proxy some warm-up hosts fail: never a thread traceback on the user's screen."""
    import threading as th

    errors = []
    monkeypatch.setattr(th, "excepthook", errors.append)
    monkeypatch.setattr(trust, "_warmed", [])
    monkeypatch.setattr(trust, "ssl_context", lambda *a: (_ for _ in ()).throw(ssl.SSLError("no")))
    trust.warm_up(("127.0.0.1", "nonexistent.invalid"))
    assert errors == []


def test_the_ai_steps_sign_in_trusts_the_company_root_and_makes_no_tool_folder(tmp_path):
    """The AI step's sign-in trusts the company root before the tools step, and puts nothing in the tool folder."""
    from harmonify.ai.claude_code import ClaudeCode
    from harmonify.ai.codex import Codex

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _cert("company proxy CA", ca_key, ca=True)
    (tmp_path / "corp.der").write_bytes(ca.public_bytes(serialization.Encoding.DER))
    config.config_dir()
    trust.save_company(tmp_path / "corp.der")
    pem = ca.public_bytes(serialization.Encoding.PEM)
    codex = Codex().tool_env()
    for path in (network.child_env({})["NODE_EXTRA_CA_CERTS"], ClaudeCode()._base_env(None)["NODE_EXTRA_CA_CERTS"],
                 codex["CODEX_CA_CERTIFICATE"], codex["SSL_CERT_FILE"]):
        assert pem in open(path, "rb").read(), path
    assert not toolchain.tools_dir().exists()
    old = toolchain.tools_dir() / toolchain.NETWORK / "trust.pem"
    old.parent.mkdir(parents=True)
    old.write_bytes(pem)
    assert trust.bundle() != old and not old.exists()
