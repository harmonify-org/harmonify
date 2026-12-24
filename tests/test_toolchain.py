import contextlib
import datetime
import functools
import hashlib
import io
import ipaddress
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from harmonify import config, doctor, toolchain
from harmonify.system import host
from harmonify.toolchain import unpack

# (name, kind, data or link target, mode); a JDK-like archive with one top folder
JAVA = "bin/java.exe" if os.name == "nt" else "bin/java"  # the program paths.java names
GOOD = [("jdk/" + JAVA, "file", b"#!/bin/sh\necho 21\n", 0o755), ("jdk/lib/a.so", "file", b"lib", 0o644),
        ("jdk/bin/suid", "file", b"x", 0o4755), ("jdk/release", "file", b'JAVA_VERSION="21.0.1"\n', 0o644)]
LINK = ("jdk/lib/link.so", "link", "a.so", 0o777)


def targz(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, kind, data, mode in members:
            info = tarfile.TarInfo(name)
            info.mode = mode
            if kind == "link":
                info.type, info.linkname = tarfile.SYMTYPE, data
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def zipbytes(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, kind, data, mode in members:
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = ((stat.S_IFLNK if kind == "link" else stat.S_IFREG) | mode) << 16
            z.writestr(info, data)
    return buf.getvalue()


agents = []  # the User-Agent of every request: the Adoptium API refuses urllib's own


FIXTURES = Path(__file__).parent / "fixtures"


def cert():
    """A committed throwaway certificate for localhost and 127.0.0.1, for the local server only: downloads are https
    only, so it speaks TLS (no openssl needed on the test machine)."""
    key = FIXTURES / "test-only-tls-localhost.key.pem"
    return _short_cert(key) if sys.platform == "darwin" else FIXTURES / "test-only-tls-localhost.cert.pem", key


@functools.cache
def _short_cert(key: Path) -> Path:
    """macOS's verifier refuses the fixture: a server certificate needs a usage and at most 825 days."""
    private = serialization.load_pem_private_key(key.read_bytes(), None)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(private, hashes.SHA256()))
    path = Path(tempfile.mkdtemp(prefix="harmonify-test-cert-")) / "cert.pem"
    path.write_bytes(made.public_bytes(serialization.Encoding.PEM))
    return path


@contextlib.contextmanager
def server(routes):
    """A local HTTPS server: `routes` maps a path to (body, stall), or to ("redirect", url); a stalling route sends
    half its body, then waits. Yields (base URL, the paths asked for)."""
    hits, release = [], threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            agents.append(self.headers.get("User-Agent", ""))
            if (path := self.path.split("?")[0]) not in routes:
                self.send_error(404)
                return
            body, stall = routes[path]
            if body == "redirect":
                self.send_response(302)
                self.send_header("Location", stall)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[: len(body) // 2] if stall else body)
            self.wfile.flush()
            if stall:
                release.wait(60)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(*cert())
    srv.socket = tls.wrap_socket(srv.socket, server_side=True)
    srv.socket.setblocking(False)  # a client gone between select and accept: skipped, never a hung accept
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"https://127.0.0.1:{srv.server_port}", hits
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()


def tool(url, body, archive="tar.gz", algo="sha256", version="temurin-21.0.1+1", checksum=None):
    return toolchain.Tool("java", version, "tool.java", (("major", 21),), url, len(body),
                          (algo, checksum or hashlib.new(algo, body).hexdigest()), archive, 2 * len(body))


@pytest.fixture
def no_proxy(monkeypatch):
    """The local server reached directly, its certificate trusted by the download children."""
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert()[0]))


@pytest.mark.posix  # the tool folder is never set on Windows; its root's path rules: test_config's
def test_tool_folder_rules(tmp_path, monkeypatch):
    """A tools_dir with a space or a rule character is refused, as hvigor and the agent's rules misread it."""
    for bad, why in ((tmp_path / "my tools", "space"), (tmp_path / "t*", r"\*\?\[")):
        with pytest.raises(SystemExit, match=why):
            config.set_value("tools_dir", str(bad))
        config.update(lambda data: data.update(tools_dir=str(bad)))  # written by hand: refused on use too
        with pytest.raises(SystemExit, match=why):
            toolchain.tools_dir()
    # doctor: the rules matter once the folder exists (a space in the settings folder blocks nothing until then)
    assert [line.mark for line in doctor._folders()] == ["ok"] and not (tmp_path / "t*").exists()
    (tmp_path / "t*").mkdir()
    [line] = doctor._folders()
    assert line.mark == "fail" and "harmonify config tools_dir <folder>" in line.fix
    config.reset("tools_dir")
    assert toolchain.tools_dir() == config.config_path() / "tools" and not toolchain.tools_dir().exists()
    toolchain.tools_dir().mkdir(mode=0o700)
    assert doctor._folders()[-1].text.endswith(str(config.config_path() / "tools"))


@pytest.mark.windows


def test_windows_disk_types(tmp_path, monkeypatch):
    """The Windows disk-type branch names exFAT and a network drive as unsuitable; the test's own disk is NTFS."""
    from harmonify.system import win32

    assert host.filesystem(tmp_path) == "NTFS"

    class Kernel32:
        def __init__(self, fs, kind):
            self.fs, self.kind = fs, kind

        def GetVolumePathNameW(self, path, buf, n):
            buf.value = "E:\\"
            return 1

        def GetDriveTypeW(self, root):
            return self.kind

        def GetVolumeInformationW(self, root, a, b, c, d, e, name, n):
            name.value = self.fs
            return 1

    for fs, kind, want in (("exFAT", 2, "exFAT"), ("NTFS", 4, "remote"), ("NTFS", 3, "NTFS")):
        monkeypatch.setattr(win32, "kernel32", Kernel32(fs, kind))
        assert host.filesystem(tmp_path) == want
        assert (want in doctor.WINDOWS_FS) == (want == "NTFS")


def leftovers(root):
    """What is in the tool folder besides its lock files (never deleted: unlinking one races a waiter) and its marker."""
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")
                  if not p.name.endswith(".lock") and p.name != ".harmonify-folder") if root.exists() else []


def test_downloads(tmp_path, monkeypatch, no_proxy, child_root):
    """A bad checksum never unpacks, a stalled download is killed and retried, a short disk refuses, a .part is swept."""
    body = targz([("jdk/" + JAVA, "file", os.urandom(300_000), 0o755), ("jdk/release", "file", b"", 0o644)])
    routes = {"/jdk": (body, False)}
    root = toolchain.tools_dir()
    with server(routes) as (base, hits):
        with pytest.raises(SystemExit, match="doesn't match its published checksum"):
            toolchain.install(tool(base + "/jdk", body, checksum="0" * 64), ask=lambda q: True)
        assert leftovers(root) == [".downloads", "java"]

        stall = toolchain.STALL
        monkeypatch.setattr(toolchain, "STALL", 2)
        routes["/jdk"] = (body, True)
        started = time.monotonic()
        with pytest.raises(SystemExit, match="no data for 60 s"):
            toolchain.install(tool(base + "/jdk", body), ask=lambda q: True)
        # 25 s, not the real 60: far past a 2 s stall on a busy runner (10 s was reached there: 10.9 s)
        assert time.monotonic() - started < 25 and leftovers(root) == [".downloads", "java"]
        # the parent held up after the last bytes (a busy machine, a paused terminal): the child's own timer ends
        # the download first, and the user still reads the stall, never the socket's raw English. The parent's own
        # timer is 30 s here, so only the child's exit can end it within 25 s
        real = toolchain._next
        monkeypatch.setattr(toolchain, "_next", lambda lines: lines.get(timeout=30))
        started = time.monotonic()
        with pytest.raises(SystemExit, match="no data for 60 s"):
            toolchain.install(tool(base + "/jdk", body), ask=lambda q: True)
        assert time.monotonic() - started < 25 and leftovers(root) == [".downloads", "java"]
        monkeypatch.setattr(toolchain, "_next", real)
        monkeypatch.setattr(toolchain, "STALL", stall)
        routes["/jdk"] = (body, False)
        got = toolchain.install(tool(base + "/jdk", body), ask=lambda q: True)
        assert got == root / "java/temurin-21.0.1+1" and toolchain.complete(got) and (got / JAVA).is_file()

        hits.clear()
        real = shutil.disk_usage
        monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**9, 10**9, 10**6))
        with pytest.raises(SystemExit, match=r"needs 1\.1 GB on the disk of .*; 1 MB is free"):
            toolchain.install(tool(base + "/jdk", body, version="temurin-21.0.2+1"), ask=lambda q: True)
        assert hits == []
        monkeypatch.setattr(shutil, "disk_usage", real)

        routes["/away"] = ("redirect", base.replace("https:", "http:") + "/jdk")
        for url, why in ((base.replace("https:", "http:") + "/jdk", "not an https address"),
                         (base + "/away", "a redirect away from https was refused")):
            with pytest.raises(SystemExit, match=why):
                toolchain.install(tool(url, body, version="temurin-21.0.4+1"), ask=lambda q: True)

    # the parent killed while its child downloads: the next install's sweep runs before its space check
    routes = {"/slow": (body, True)}
    with server(routes) as (base, hits):
        script = ("import sys; from harmonify import toolchain; from test_toolchain import tool; "
                  f"toolchain.install(tool({base + '/slow'!r}, bytes({len(body)}), version='temurin-21.0.3+1'), "
                  "ask=lambda q: True)")
        parent = subprocess.Popen([sys.executable, "-c", script], cwd=os.path.dirname(__file__),
                                  env=os.environ | {"PYTHONPATH": os.path.dirname(__file__)})
        deadline = time.monotonic() + 20
        while not ((found := list(root.glob(".downloads/java-temurin-21.0.3+1.tar.gz.*.part")))
                   and found[0].stat().st_size):
            assert time.monotonic() < deadline and parent.poll() is None
            time.sleep(0.05)
        part = found[0]
        parent.kill()  # SIGKILL; TerminateProcess on Windows
        parent.wait()
        time.sleep(1.5)  # the orphaned child ends itself within a second, its .part left behind
        assert part.exists()
        seen = []

        def usage(p):
            seen.append(part.exists())
            return shutil._ntuple_diskusage(10**6, 10**6, 10**6)

        monkeypatch.setattr(shutil, "disk_usage", usage)
        with pytest.raises(SystemExit, match="needs"):
            toolchain.install(tool(base + "/slow", body, version="temurin-21.0.3+1"), ask=lambda q: True)
        assert seen == [False] and not part.exists()


@pytest.mark.symlinks
def test_unpack(tmp_path, monkeypatch):
    """The one unpacker keeps exec bits and safe links, clears unsafe modes, refuses escaping members, checks space."""
    for kind, build, unpacker in (("tar", targz, unpack.untar), ("zip", zipbytes, unpack.unzip)):
        members = [*GOOD, LINK, ("jdk/bin/open", "file", b"x", 0o777)]
        if os.name == "nt" and kind == "zip":  # Windows' unzip refuses a link: symlinks need admin or Developer Mode
            (archive := tmp_path / "link.zip").write_bytes(build(members))
            with pytest.raises(unpack.Unsafe):
                unpacker(archive, tmp_path / "out-link")
            members.remove(LINK)
        (archive := tmp_path / f"good.{kind}").write_bytes(build(members))
        dest = tmp_path / f"out-{kind}"
        unpacker(archive, dest)
        assert os.access(dest / "jdk" / JAVA, os.X_OK)
        if LINK in members:
            assert os.readlink(dest / "jdk/lib/link.so") == "a.so"
            from conftest import links_followable  # here: a child imports this module without conftest

            if links_followable():  # else nobody can read through a link made here (Windows 11 26H2, standard user)
                assert (dest / "jdk/lib/link.so").read_bytes() == b"lib"
        if os.name != "nt":  # Unix modes: Windows keeps none
            assert stat.S_IMODE(os.stat(dest / "jdk/bin/open").st_mode) == 0o755  # never group or other write
            assert not os.stat(dest / "jdk/bin/suid").st_mode & (stat.S_ISUID | stat.S_ISGID)
        bad = [[("../x", "file", b"x", 0o644)], [("jdk/l", "link", "../../etc/passwd", 0o777)],
               [("e", "link", ".", 0o777), ("l", "link", "e/..", 0o777)]]  # inside by name, outside on disk
        if kind == "zip":
            bad += [[("C:/x", "file", b"x", 0o644)], [("n", "link", "a\0b", 0o777)],
                    [("e", "link", ".", 0o777), ("l", "link", "E/..", 0o777)],  # one folder on macOS and Windows
                    # and two on Linux: E/ is a real folder there, so x climbs out from it
                    [("E/", "file", b"", 0o755), ("e", "link", "a/b/c/d/e/f/g", 0o777),
                     ("x", "link", "E/../../../../../../..", 0o777)],
                    [("a", "link", "b", 0o777), ("b/", "file", b"", 0o755), ("a/c", "file", b"x", 0o644)]]
        for i, members in enumerate(bad):
            (archive := tmp_path / f"bad{i}.{kind}").write_bytes(build([("ok", "file", b"ok", 0o644), *members]))
            out = tmp_path / f"bad{i}-{kind}"
            if kind == "tar" and i == 2:  # refused, or (Windows; Python 3.14+ rewrites the target to ".") e/.. read
                try:  # as text: e's folder, inside, so it unpacks and nothing reaches outside the destination
                    unpacker(archive, out)
                except unpack.Unsafe:
                    assert os.name != "nt"
                else:
                    from conftest import links_followable

                    assert not links_followable() or (out / "l/ok").read_bytes() == b"ok"
                assert not os.path.lexists(out / "l") or os.path.realpath(out / "l") == os.path.realpath(out)
            else:
                with pytest.raises(unpack.Unsafe):
                    unpacker(archive, out)
                assert not out.exists(), (kind, members)
            assert not (tmp_path / "x").exists() and not (tmp_path / "etc").exists()

    # install from the user's own archive: checked in place, only read
    local = tmp_path / "user.zip"
    local.write_bytes(zipbytes(GOOD))
    before = local.stat()
    sha1 = hashlib.sha1(local.read_bytes()).hexdigest()
    wrong = toolchain.Tool("java", "temurin-21.0.9+1", "tool.java", (("major", 21),), "", before.st_size,
                           ("sha1", "0" * 40), "zip", 100)
    with pytest.raises(SystemExit, match="doesn't match"):
        toolchain.install(wrong, ask=lambda q: True, local=local)

    def fails(home):
        assert (home / JAVA).is_file() and not (home / ".complete").exists()  # before the marker
        raise ValueError("bad tools")

    good = toolchain.Tool(**{**wrong.__dict__, "checksum": ("sha1", sha1)})
    with pytest.raises(ValueError, match="bad tools"):
        toolchain.install(good, ask=lambda q: True, local=local, verify=fails)
    root = toolchain.tools_dir()
    assert leftovers(root) == ["java"]  # no tool folder, no .complete, no .setup-*

    real, unzip = shutil.disk_usage, unpack.unzip
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**12, 10**12, 10**9 + 5))
    monkeypatch.setattr(unpack, "unzip", lambda *a, **k: pytest.fail("unpacking started"))
    with pytest.raises(SystemExit, match="needs .* on the disk of"):  # the estimate passed; the exact total doesn't
        toolchain.install(toolchain.Tool(**{**good.__dict__, "unpacked": 1}), ask=lambda q: True, local=local)
    monkeypatch.setattr(unpack, "unzip", unzip)
    monkeypatch.setattr(shutil, "disk_usage", real)

    # a marker without the program (a sweep raced an unpack before the install lock): not ready, replaced
    (root / "java/temurin-21.0.9+1/lib").mkdir(parents=True)
    (root / "java/temurin-21.0.9+1/.complete").write_text('{"kind": "java", "version": "temurin-21.0.9+1"}')
    assert not toolchain.complete(root / "java/temurin-21.0.9+1")
    (root / ".setup-java-killed").mkdir()  # a killed unpack's, a minute old: swept
    os.utime(root / ".setup-java-killed", (time.time() - 61,) * 2)
    got = toolchain.install(good, ask=lambda q: True, local=local)
    assert toolchain.complete(got) and (got / JAVA).is_file() and not (root / ".setup-java-killed").exists()
    assert local.stat().st_size == before.st_size and local.stat().st_mtime == before.st_mtime
    assert not (root / ".downloads").exists() and not list(root.glob(".setup-*"))

    def broken(archive, dest):
        (dest / "half").write_text("x")
        raise KeyboardInterrupt

    untar = unpack.untar
    monkeypatch.setattr(unpack, "untar", broken)
    tar = tmp_path / "t.tar.gz"
    tar.write_bytes(targz(GOOD))
    with pytest.raises(KeyboardInterrupt):
        toolchain.install(toolchain.Tool(**{**good.__dict__, "version": "temurin-21.0.8+1", "archive": "tar.gz",
                                            "checksum": None}), ask=lambda q: True, local=tar)
    assert not (root / "java/temurin-21.0.8+1").exists() and not list(root.glob(".setup-*"))

    monkeypatch.setattr(sys, "version_info", (3, 12, 10, "final", 0))
    with pytest.raises(SystemExit, match="Update Python"):
        untar(tar, tmp_path / "old")
    assert not (tmp_path / "old").exists()


def test_migrations_record_their_tools(tmp_path, monkeypatch, capsys):
    """A migration on harmonify's Java records it so `cache clean` keeps it, even on an unplugged drive."""
    from test_migrate import Harness, project

    from harmonify.migration import index

    migrate = Harness(tmp_path, monkeypatch, capsys)
    temurin = fake_jdk(toolchain.tools_dir() / "java/temurin-21.0.1+1", 21, complete=True)
    config.update(lambda data: data.update(java_home=str(temurin)))
    code, out = migrate(project(tmp_path / "Cool"))
    assert code == 0, out
    [(m, record)] = migrate.runs
    assert record["run"]["tools"] == [str(temurin)] and index.entries()[0].tools == (str(temurin),)
    config.update(lambda data: data.update(java_home=str(fake_jdk(tmp_path / "own", 21))))
    code, out = migrate(m.name)
    assert code == 0, out
    assert layout_run(m)["tools"] == [] and index.entries()[0].tools == ()


def fake_jdk(home, major, complete=False):
    (home / "bin").mkdir(parents=True)
    (home / JAVA).write_text("#!/bin/sh\n")
    (home / JAVA).chmod(0o755)
    (home / "release").write_text(f'JAVA_VERSION="{major}.0.1"\n')
    if complete:
        (home / ".complete").write_text(f'{{"kind": "{home.parent.name}", "version": "{home.name}"}}')
    return home


def layout_run(m):
    from harmonify.migration import layout

    return layout.open(m.folder)[1]["run"]


def adoptium_record(url, body, version="21.0.13+9"):
    return json.dumps([{"release_name": f"jdk-{version}", "binary": {"package": {
        "name": "OpenJDK21U-jdk_x64_linux_hotspot.tar.gz", "link": url, "size": len(body),
        "checksum": hashlib.sha256(body).hexdigest()}}}]).encode()


@pytest.mark.filterwarnings("ignore:This process")  # forkpty beside the local server thread


def test_temurin(tmp_path, monkeypatch, no_proxy):
    """The finder skips misfit and incomplete Javas for harmonify's Temurin; with none fitting, migrate offers it."""
    from conftest import PRETEND_X64
    from test_migrate import project
    from test_terminal import ask

    from harmonify.toolchain import temurin

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    tools = tmp_path / "hmos"
    (tools / "sdk/default").mkdir(parents=True)
    (tools / "sdk/default/sdk-pkg.json").write_text('{"data": {"platformVersion": "6.0.1"}}')
    config.update(lambda data: data.update(harmonyos_tools_dir=str(tools), migrations_dir=str(tmp_path / "w"),
                                           auto_download="off"))
    jdk = targz([("jdk-21.0.13+9/" + JAVA, "file", b"#!/bin/sh\n", 0o755),
                 ("jdk-21.0.13+9/release", "file", b'JAVA_VERSION="21.0.13"\n', 0o644)])
    routes = {"/jdk.tar.gz": (jdk, False)}
    with server(routes) as (base, hits):
        routes["/api"] = (adoptium_record(base + "/jdk.tar.gz", jdk), False)
        monkeypatch.setattr(temurin, "API", base + "/api?{major}{os}")
        agents.clear()
        t = temurin.latest(21, windows=False)
        assert agents and all(a.startswith("harmonify/") for a in agents)
        assert (t.version, t.url, t.size, t.checksum, t.archive) == (
            "temurin-21.0.13+9", base + "/jdk.tar.gz", len(jdk), ("sha256", hashlib.sha256(jdk).hexdigest()), "tar.gz")
        routes["/api"] = (b"[\n]", False)  # Adoptium's answer for a major it never published (14)
        with pytest.raises(temurin.NoRelease):
            temurin.latest(14, windows=False)
        routes["/api"] = (b"[{}]", False)  # an odd answer is no "never published"
        with pytest.raises(config.ConfigError) as odd:
            temurin.latest(21, windows=False)
        assert not isinstance(odd.value, temurin.NoRelease)
        routes["/api"] = (adoptium_record(base + "/jdk.tar.gz", jdk), False)
        del hits[1:]  # those two lookups: the rest counts from the first

        monkeypatch.setenv("JAVA_HOME", str(fake_jdk(tmp_path / "jdk11", 11)))
        fake_jdk(toolchain.tools_dir() / "java/temurin-21.0.9+1", 21)  # no marker: half unpacked, never used
        assert config.java_home() == tmp_path / "jdk11"  # nothing fits: the first, doctor says why
        assert [line.mark for line in doctor._java()] == ["fail"]
        made = fake_jdk(toolchain.tools_dir() / "java/temurin-21.0.1+1", 21, complete=True)
        assert config.java_home() == made and [line.mark for line in doctor._java()] == ["ok"]
        config.update(lambda data: data.update(java_home=str(tmp_path / "jdk11")))  # an explicit misfit: said
        assert config.java_home() == made and [line.mark for line in doctor._java()] == ["warn", "ok"]
        monkeypatch.setenv("JAVA_HOME", "jdk")  # relative: one candidate skipped, never a refusal
        assert config.java_home() == made
        config.update(lambda data: data.pop("java_home"))
        shutil.rmtree(toolchain.tools_dir())
        monkeypatch.delenv("JAVA_HOME")

        from harmonify import consent

        for provider in consent.VERSIONS:  # agreed already: the migrate below gets to its step 7
            consent.record(provider, "consent")
            consent.record(provider, "ack")
        pre = (f"import os; os.environ['HOME'] = {str(home)!r}\n"
               "from harmonify.toolchain import huawei, java, temurin\n"
               "java.SYSTEM = java.STUDIO_SYSTEM = java.MAC_SYSTEM = java.MAC_STUDIO = ()\n"
               "huawei._elsewhere = lambda: []\n"  # nor this computer's other HarmonyOS tools, as conftest's
               f"temurin.API = {base + '/api?{major}{os}'!r}\n"
               "from harmonify import cli, doctor; doctor.start_checks = lambda *a: [doctor.Line('fail', 'STOP')]\n"
               "from harmonify.cli import migrate; migrate._android_tools = lambda kind, also: None\n"
               "from harmonify import setup; setup.STEPS[:] = [s for s in setup.STEPS if not s.required]")  # conftest's
        if PRETEND_X64:  # conftest's reaches this process, not the migrate below
            pre += "\nfrom harmonify.system import host; host.cpu = lambda: 'x86_64'"
        if os.name == "nt":  # the rest answers migrate's questions on a real pty: POSIX's (Windows' keys: test_terminal)
            return
        call = f"cli.main(['migrate', {str(project(tmp_path / 'Cool'))!r}])"
        early = pre + "\ndoctor.early_failures = lambda: [doctor.Line('fail', 'EARLY')]"
        answer, _, screen = ask(tmp_path, call, "never shown", pre=early)  # refused before 200 MB is fetched
        assert answer == "SystemExit:''" and "EARLY" in screen and "Enter" not in screen and not hits[1:], screen
        config.update(lambda data: data.update(tools_dir=str(tmp_path / "my tools")))  # refused: its own fix line
        answer, _, screen = ask(tmp_path, call, "never shown", pre=pre)
        assert answer == "SystemExit:''" and "Choose another folder: harmonify config tools_dir <folder>" in screen, screen
        config.update(lambda data: data.pop("tools_dir"))
        offline = pre + f"\ntemurin.API = {base + '/gone'!r}"
        answer, _, screen = ask(tmp_path, call, "never shown", pre=offline)
        assert answer == "SystemExit:''" and "Downloading Java 21 (Temurin) failed" in screen
        assert "tell harmonify where it is: harmonify config java_home <folder>" in " ".join(screen.split()), screen
        answer, _, screen = ask(tmp_path, call, "Enter", b"2", pre=pre)
        assert answer == 1 and "harmonify needs Java 17/21. Point it to one you have" in screen, screen
        assert "fits the HarmonyOS tools 6.0.1" in screen and not (tmp_path / "w").exists()
        assert hits.count("/jdk.tar.gz") == 0 and not toolchain.tools_dir().exists()

        answer, _, screen = ask(tmp_path, call, "Enter", b"1", pre=pre)
        assert answer == "SystemExit:''" and "STOP" in screen and "is ready in" in screen, screen
        assert config.java_home() == toolchain.tools_dir() / "java/temurin-21.0.13+9"
        assert [line.mark for line in doctor._java()] == ["ok"]


@pytest.mark.symlinks
def test_sweep_spares_a_live_install(tmp_path):
    """A sweep leaves another harmonify's live .part and .setup-* folders alone, fresh unlocked ones too."""
    from harmonify.agent.hmfy import locks

    root = toolchain.tools_dir()
    (root / ".downloads").mkdir(parents=True)
    (part := root / ".downloads/java-temurin-21.0.1+1.tar.gz.part").write_bytes(b"half")
    (setup := root / ".setup-java-live").mkdir()
    os.utime(setup, (time.time() - 600,) * 2)
    with locks.lock(root / toolchain.INSTALL_LOCK, "another harmonify installing", shared=True):
        toolchain.sweep()
        assert part.exists() and setup.exists()
    (young := root / ".setup-java-new").mkdir()
    toolchain.sweep()
    assert not part.exists() and not setup.exists() and young.exists()

    (root / ".downloads").symlink_to(tmp_path / "home")  # a link planted at harmonify's own folder: never followed
    (tmp_path / "home").mkdir()
    (tmp_path / "home/keep").write_text("x")
    toolchain.sweep()
    assert not os.path.lexists(root / ".downloads") and (tmp_path / "home/keep").exists()


def test_a_jar_is_installed_as_it_is(no_proxy):
    """bundletool's jar runs as it is: installed as its one file, where bundletool.jar() looks."""
    from harmonify.toolchain import bundletool

    body = os.urandom(5000)
    with server({"/bundletool.jar": (body, False)}) as (base, hits):
        jar = toolchain.Tool(**{**bundletool.tool().__dict__, "url": base + "/bundletool.jar", "size": len(body),
                                "checksum": ("sha256", hashlib.sha256(body).hexdigest())})
        folder = toolchain.install(jar, ask=lambda q: True)
    assert toolchain.complete(folder) and bundletool.jar().read_bytes() == body
    assert sorted(p.name for p in folder.iterdir()) == [".complete", "bundletool.jar"]


def test_shared_tool_folder_installs(tmp_path, monkeypatch, capsys, no_proxy):
    """Another harmonify's download of the same version is waited for with a line; a killed one's .part never fails it."""
    from harmonify.agent.hmfy import locks

    body = targz(GOOD)
    root = toolchain.tools_dir()
    (root / "java").mkdir(parents=True)
    monkeypatch.setattr(toolchain, "VERSION_WAIT", 0.5)
    with server({"/jdk": (body, False)}) as (base, hits):
        with locks.lock(root / "java/.temurin-21.0.1+1.lock", "another harmonify"):
            with pytest.raises(SystemExit, match="still downloading this tool"):
                toolchain.install(tool(base + "/jdk", body), ask=lambda q: True)
        assert "downloading the same tool. Waiting" in capsys.readouterr().out and hits == []
        with locks.lock(root / toolchain.INSTALL_LOCK, "another install", shared=True):  # so no sweep runs
            (root / ".downloads").mkdir()
            (root / ".downloads/java-temurin-21.0.1+1.tar.gz.0a1b2c3d.part").write_bytes(b"left by a killed one")
            assert toolchain.complete(toolchain.install(tool(base + "/jdk", body), ask=lambda q: True))


@pytest.mark.symlinks
@pytest.mark.posix  # the tool folder is never set on Windows, and a junction in the root is refused there
def test_a_linked_tool_folder_installs(tmp_path):
    """A tool folder that is a symlink to another disk installs, its locks taken where the link points."""
    disk, link = tmp_path / "other-disk", tmp_path / "tools"
    disk.mkdir()
    link.symlink_to(disk)
    config.set_value("tools_dir", str(link))
    body = targz([("jdk/" + JAVA, "file", b"x", 0o755), ("jdk/release", "file", b'JAVA_VERSION="21.0.1"\n', 0o644)])
    (tmp_path / "jdk.tar.gz").write_bytes(body)
    got = toolchain.install(tool("https://unused", body), ask=lambda q: True, local=tmp_path / "jdk.tar.gz")
    assert toolchain.complete(got) and (disk / "java/temurin-21.0.1+1/release").is_file()
    assert (disk / toolchain.INSTALL_LOCK).is_file()


def test_each_download_has_its_own_part(tmp_path, monkeypatch):
    """Each download writes its own .part, so a killed harmonify's dying child never touches the next one's."""
    body = targz(GOOD)
    root = toolchain.tools_dir()
    (root / ".downloads").mkdir(parents=True)
    (other := root / ".downloads/java-temurin-21.0.2+1.tar.gz.0a1b2c3d.part").write_bytes(b"another version's")
    parts = []

    def fetch(t, part, what):
        parts.append(part)
        part.write_bytes(b"half")
        if len(parts) == 1:
            raise SystemExit("killed")  # SIGKILL: nothing cleaned up, its child still running
        parts[0].unlink(missing_ok=True)  # the dying child's error path, by its own path
        assert part.read_bytes() == b"half", "the dying child deleted this download's part"
        archive = part.with_name(part.name.removesuffix(".part"))
        archive.write_bytes(body)
        part.unlink()
        return archive

    from harmonify.agent.hmfy import locks

    monkeypatch.setattr(toolchain, "_fetch", fetch)
    with locks.lock(root / toolchain.INSTALL_LOCK, "another install", shared=True):  # so no sweep runs
        with pytest.raises(SystemExit, match="killed"):
            toolchain.install(tool("https://x/jdk", body), ask=lambda q: True)
        assert parts[0].exists()
        assert toolchain.complete(toolchain.install(tool("https://x/jdk", body), ask=lambda q: True))
    assert parts[0] != parts[1] and other.exists()


def test_a_download_address_is_never_on_a_command_line_or_in_an_error(monkeypatch):
    """A download address, which may hold a token, reaches the child on stdin, and errors name only its host."""
    url = "http://mirror.example/token-abc123/gradle-8.4-bin.zip"
    seen, real = [], subprocess.run

    def run(argv, **kw):
        seen.append(argv)
        return real(argv, **kw)

    monkeypatch.setattr(toolchain.subprocess, "run", run)
    spaced = "https://mirror.example/token abc123/gradle-8.4-bin.zip"  # http.client's own error quotes the path
    for call, address in ((toolchain.size_of, url), (toolchain.get, url), (toolchain.size_of, spaced)):
        with pytest.raises(config.ConfigError) as e:
            call(address, "Gradle 8.4")
        why = str(e.value.params["why"])
        assert e.value.key == "download.failed" and "mirror.example" in why and "token" not in why, why
    assert len(seen) == 3 and not any(a in arg for argv in seen for arg in argv for a in (url, spaced))


def test_only_pythons_own_socket_timer_is_a_stall():
    """Only Python's own socket timer is a stall; an OS connect timeout is said in its own words."""
    import errno
    import socket
    import urllib.error

    from harmonify.toolchain import fetch

    refused = TimeoutError(errno.ETIMEDOUT, "Connection timed out")
    ours = socket.timeout("timed out")
    assert not fetch._stalled(refused) and not fetch._stalled(urllib.error.URLError(refused))
    assert fetch._stalled(ours) and fetch._stalled(urllib.error.URLError(ours))


def test_a_crashed_download_child_is_said_in_its_own_words(tmp_path, monkeypatch):
    """A crashed download child is said with its last words, never read as a stall or a silent server."""
    crash = "import sys; sys.stderr.write('Fatal Python error: boom\\n'); sys.exit(3)"
    real = subprocess.Popen
    monkeypatch.setattr(toolchain.subprocess, "Popen", lambda argv, **kw: real([sys.executable, "-c", crash], **kw))
    with pytest.raises(SystemExit, match="Fatal Python error: boom"):
        toolchain._fetch(tool("https://127.0.0.1:9/jdk", b"x"), tmp_path / "jdk.part", "Java")
    for call in (toolchain.get, toolchain.size_of):
        with pytest.raises(SystemExit, match="Fatal Python error: boom"):
            call("https://127.0.0.1:9/record", "the record")


@pytest.mark.parametrize("key, apart, one", [
    ("_ntfs_key", [("Straße.txt", "STRASSE.txt"), ("caf\u00e9", "cafe\u0301"), ("\U00010428", "\U00010400")],
     ("xt_MARK.h", "xt_mark.h")),
    ("_apfs_key", [], ("café", "CAFÉ"))])
def test_names_fold_as_the_os_folds_them(monkeypatch, key, apart, one):
    """A pair of names the OS sees as one drops the second; a pair it keeps apart keeps both files."""
    monkeypatch.setattr(unpack, "CASE_INSENSITIVE", True)
    monkeypatch.setattr(unpack, "_key", getattr(unpack, key))
    for pair, kept in [*((p, 2) for p in apart), (one, 1)]:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n in pair:
                z.writestr(n, n)
        with zipfile.ZipFile(buf) as z:
            assert [n for n, _, _ in unpack._plan(z, windows=False)[0]] == list(pair)[:kept], pair


def test_a_record_that_never_comes_is_said_in_the_users_language(no_proxy, monkeypatch):  # noqa: F811
    """A publisher's record that never comes reads in the user's language, whichever timer ends it."""
    import socket

    from harmonify.messages import TEXTS, render

    def translated(e):  # what a zh user reads: str(ConfigError) is English whatever the language
        return TEXTS["zh"]["download.no_answer"] in render("zh", e.value.key, **e.value.params)

    with server({"/record": (b"{}", True)}) as (base, _):
        with pytest.raises(SystemExit) as e:
            toolchain.get(base + "/record", "the record", timeout=1)
        assert translated(e)
    # the child's 15 s socket timer cut to half a second, the parent's left at 30 s: a server that never answers the handshake
    quick = ("from harmonify.toolchain import fetch; o = fetch._open; "
             "fetch._open = lambda url, timeout, *method: o(url, 0.5, *method); fetch.main()")
    real = subprocess.run
    monkeypatch.setattr(toolchain.subprocess, "run", lambda argv, **kw: real([*argv[:4], "-c", quick, *argv[6:]], **kw))
    with socket.create_server(("127.0.0.1", 0)) as silent:
        for call in (toolchain.get, toolchain.size_of):
            started = time.monotonic()
            with pytest.raises(SystemExit) as e:
                call(f"https://127.0.0.1:{silent.getsockname()[1]}/record", "the record", timeout=30)
            assert translated(e) and time.monotonic() - started < 15, call


def test_a_zip_made_on_a_mac_unpacks_without_its_metadata_folder(tmp_path):
    """A Mac-made zip's __MACOSX/ folder is never written, so the single top folder is still found."""
    archive = tmp_path / "tools.zip"
    archive.write_bytes(zipbytes([("command-line-tools/sdk/default/sdk-pkg.json", "file", b"{}", 0o644),
                                  ("__MACOSX/command-line-tools/._version.txt", "file", b"\0\5\26\7", 0o644),
                                  ("command-line-tools/version.txt", "file", b"x", 0o644)]))
    unpack.unzip(archive, tmp_path / "out")
    assert os.listdir(tmp_path / "out") == ["command-line-tools"]


@pytest.mark.posix  # macOS's bundle layout, faked on a POSIX system (Windows' java is java.exe)
def test_macos_java_apple_silicon_and_its_bundle_layout(tmp_path, monkeypatch):
    """On macOS, Adoptium's Apple silicon build and JDK bundles are used by their Contents/Home."""
    from harmonify.toolchain import java, temurin

    asked = []
    monkeypatch.setattr(temurin, "get", lambda url, what: asked.append(url) or json.dumps([{
        "release_name": "jdk-21.0.13+9", "binary": {"package": {"link": "https://example.invalid/jdk.tar.gz",
                                                               "size": 100, "checksum": "a" * 64, "name": "j.tar.gz"}}}]))
    temurin.latest(21, windows=False, mac=True)
    assert "os=mac&architecture=aarch64" in asked[0]
    monkeypatch.setattr(sys, "platform", "darwin")
    bundle = toolchain.tools_dir() / "java/temurin-21.0.13+9"
    (bundle / "Contents").mkdir(parents=True)
    assert not toolchain.complete(bundle)  # a half-unpacked bundle: no java in its home yet
    fake_jdk(bundle / "Contents/Home", 21)
    (bundle / ".complete").write_text('{"kind": "java", "version": "temurin-21.0.13+9"}')
    assert toolchain.complete(bundle)
    system = fake_jdk(tmp_path / "JVM/zulu-17.jdk/Contents/Home", 17)
    monkeypatch.setattr(java, "MAC_SYSTEM", (tmp_path / "JVM",))
    found = {j.home: j.major for j in java.find()}
    assert found[bundle / "Contents/Home"] == 21 and found[system] == 17


@pytest.mark.posix
def test_macos_setup_keeps_a_java_bundle_by_its_home(tmp_path, monkeypatch):
    """macOS setup keeps a downloaded or typed .jdk bundle by its Contents/Home, so the Java step holds."""
    from harmonify import terminal
    from harmonify.setup import tools
    from harmonify.toolchain import temurin

    monkeypatch.setattr(sys, "platform", "darwin")
    bundle = tmp_path / "temurin-21.0.13+9"
    fake_jdk(bundle / "Contents/Home", 21)
    monkeypatch.setattr(temurin, "latest", lambda major: types.SimpleNamespace(size=100))
    monkeypatch.setattr(toolchain, "install", lambda tool, **kw: bundle)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **kw: True)
    config.set_value("java_home", str(tools._temurin(None).home))  # type: ignore[union-attr]
    assert tools._java_holds() and tools._java_answer() == "Java 21.0.1"
    assert config.set_value("java_home", str(bundle)) == str(bundle / "Contents/Home")


def test_temurin_names_java_8_and_newer_releases_alike(monkeypatch):
    """Adoptium names Java 8 "jdk8u504-b01" (no dash after jdk) and newer ones "jdk-17.0.21+9": both download."""
    from harmonify.toolchain import temurin

    def answer(name: str) -> str:
        return json.dumps([{"release_name": name, "binary": {"package": {
            "link": "https://example.invalid/jdk.tar.gz", "size": 100, "checksum": "a" * 64, "name": "jdk.tar.gz"}}}])

    for release, version in (("jdk8u504-b01", "temurin-8u504-b01"), ("jdk-17.0.21+9", "temurin-17.0.21+9")):
        monkeypatch.setattr(temurin, "get", lambda url, what, r=release: answer(r))
        assert temurin.latest(8 if release.startswith("jdk8") else 17, windows=False).version == version


@pytest.mark.posix  # a faked macOS
def test_macos_never_picks_an_intel_only_java(tmp_path, monkeypatch):
    """On macOS without Rosetta an Intel-only Java is refused as java_home, never picked, and doctor says why."""
    from harmonify.messages import t
    from harmonify.toolchain import java

    from test_host import X86_64, macho

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "rosetta", lambda: False)
    intel = fake_jdk(tmp_path / "intel", 21)
    (intel / JAVA).write_bytes(macho(X86_64))
    with pytest.raises(config.ConfigError) as e:
        config.set_value("java_home", str(intel))
    assert e.value.key == "intel_only.macos" and e.value.params["tool"] == intel / JAVA
    monkeypatch.setenv("JAVA_HOME", str(intel))
    assert [line.text for line in doctor._java()] == [t("intel_only.macos", tool=intel / JAVA)]
    runs = fake_jdk(Path.home() / ".jdks/runs", 21)
    assert [j.version for j in java.find()] == [None, "21.0.1"] and config.java_home() == runs
