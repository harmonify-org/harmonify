import base64
import json
import os
import re
import socket
import subprocess
import threading
import sys
import time
from pathlib import Path

import pytest

from harmonify import config, doctor, masking
from harmonify.ai.claude_code import ClaudeCode
from harmonify.messages import t
from harmonify.migration import agent_loop, layout
from harmonify.system import network, secret_store, trust
from harmonify.toolchain import gradle_network
from test_endings import CRASH, OK, QUIET, _loop
from test_records import stand_in_tools

REAL_CONNECT_MS = network.connect_ms  # conftest stands it in for every test (never a real AI host): the real one

def _login(host_port, user="proxy-user-1", password="pw@:#%/x1"):
    secret_store.put(network.USER, user)
    secret_store.put(network.PASSWORD, password)
    config.update(lambda data: data.update(proxy_login_for=host_port))
    network.forget()


def test_which_proxy_and_its_login(monkeypatch):
    """The setting beats the environment, which beats the OS; a login belongs to one proxy and never lands in a file."""
    monkeypatch.setattr(network, "_os_proxy", lambda: network.Proxy("os.corp", 3128, source="system"))
    assert network.proxy().source == "system"
    monkeypatch.setenv("https_proxy", "http://envuser:env-secret-9@env.corp:8080")
    monkeypatch.setenv("no_proxy", ".corp.local")  # lowercase: read for the bypass list too
    network.forget()
    p = network.proxy()
    assert (p.source, p.hostport(), p.shown()) == ("env", "env.corp:8080", "***@env.corp:8080")
    assert network.bypassed("api.corp.local", p.bypass) and not network.bypassed("api.anthropic.com", p.bypass)
    config.set_value("proxy", "http://set.corp:1")
    network.forget()
    assert network.proxy().hostport() == "set.corp:1" and not network.proxy().user
    config.set_value("proxy", "none")
    network.forget()
    assert network.proxy() is None
    with pytest.raises(SystemExit, match="Don't put the user name and password in the address"):
        config.set_value("proxy", "http://u:p@h:1")
    for bad in ("socks5://h:1", "https://h:1"):
        with pytest.raises(SystemExit, match="http:// proxy only"):
            config.set_value("proxy", bad)
    assert "env-secret-9" not in config.config_file().read_text(encoding="utf-8")

    # a stored login is attached only to the proxy it was given for; an empty proxy_login_for matches none
    config.set_value("proxy", "http://a.corp:1")
    _login("a.corp:1")
    assert network.proxy().user == "proxy-user-1"
    from harmonify.cli import config as config_cli

    assert config_cli._line("proxy_login") == f"proxy_login = ***@a.corp:1 ({t('config.source.set')})"  # "set" once
    config.set_value("proxy", "http://b.corp:2")
    network.forget()
    assert not network.proxy().user
    monkeypatch.setattr(network, "probe", lambda *a, **k: "login_needed")
    [line] = doctor._proxy()
    assert line.mark == "fail" and line.text == t("network.login_other_proxy", saved="a.corp:1", current="b.corp:2")
    config.update(lambda data: data.update(proxy_login_for=""))
    config.set_value("proxy", "http://a.corp:1")
    network.forget()
    assert not network.proxy().user

    _login("a.corp:1")
    env = network.child_env({"https_proxy": "http://x:1", "no_proxy": "y", "HTTP_PROXY": "http://z:1", "PATH": "/b"})
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == "http://proxy-user-1:pw%40%3A%23%25%2Fx1@a.corp:1"
    assert not {"https_proxy", "no_proxy"} & set(env) and env["PATH"] == "/b" and "localhost" in env["NO_PROXY"]
    assert network.parse(env["HTTPS_PROXY"], "env").password == "pw@:#%/x1"  # what every tool decodes


def test_macos_proxy_settings(monkeypatch):
    """macOS: the script first, then the HTTPS proxy with its bypass list; a SOCKS proxy alone is refused."""
    import subprocess

    out = {"text": ""}
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, out["text"], ""))
    settings = ("<dictionary> {\n  ExceptionsList : <array> {\n    0 : *.local\n    1 : 169.254/16\n  }\n"
                "  HTTPEnable : 1\n  HTTPPort : 8080\n  HTTPProxy : web.corp\n"
                "  HTTPSEnable : 1\n  HTTPSPort : 3128\n  HTTPSProxy : proxy.corp\n"
                # each other service's own settings, after the system's: never read (the system's decide)
                "  __SCOPED__ : <dictionary> {\n    en1 : <dictionary> {\n      ExceptionsList : <array> {\n"
                "        0 : other.local\n      }\n      HTTPSEnable : 0\n      ProxyAutoConfigEnable : 1\n"
                "      ProxyAutoConfigURLString : http://other/proxy.pac\n    }\n  }\n}\n")
    out["text"] = settings
    got = network._macos()
    assert got.hostport() == "proxy.corp:3128" and got.bypass == ("*.local", "169.254.0.0/16") and got.source == "system"
    assert network.bypassed("169.254.10.1", got.bypass) and not network.bypassed("nexus", got.bypass)
    out["text"] = settings.replace("  __SCOPED__", "  ExcludeSimpleHostnames : 1\n  __SCOPED__")
    assert network.bypassed("nexus", network._macos().bypass)  # "Exclude simple hostnames": a dotless host direct
    out["text"] = settings.replace("  __SCOPED__", "  ProxyAutoConfigEnable : 1\n"
                                   "  ProxyAutoConfigURLString : http://wpad/proxy.pac\n  __SCOPED__")
    assert network._macos() == network.Script("http://wpad/proxy.pac")
    out["text"] = "<dictionary> {\n  SOCKSEnable : 1\n  SOCKSPort : 1080\n  SOCKSProxy : s.corp\n}\n"
    assert network._macos() == network.Refused("socks s.corp:1080", "system")
    out["text"] = "<dictionary> {\n  ExceptionsList : <array> {\n    0 : *.local\n  }\n  FTPPassive : 1\n}\n"
    assert network._macos() is None


def test_os_readers(monkeypatch):
    """A Windows https= entry comes first; a GNOME proxy script is a Script (doctor's ✗ and setup's question)."""
    assert network._manual("http=b:2;https=a:1", "<local>;*.corp", "windows").hostport() == "a:1"
    assert network._manual("a:1;b:2", "", "windows").hostport() == "a:1"  # b is the backup
    answers = {"mode": "auto", "autoconfig-url": "http://wpad/proxy.pac"}
    monkeypatch.setattr(network, "_gsettings", lambda schema, key: answers[key])
    monkeypatch.setattr("harmonify.system.host.which", lambda name: "/usr/bin/gsettings")
    assert network._gnome() == network.Script("http://wpad/proxy.pac")
    answers["autoconfig-url"] = ""
    assert network._gnome() is None  # "Automatic" with no script set: no proxy, not a blocking script
    # SOCKS only in the settings: refused (doctor says it), never a silent "no proxy"
    assert network._manual("socks=s.corp:1080", "", "windows") == network.Refused("socks=s.corp:1080", "windows")
    answers.update({"mode": "manual", "host": "", "port": 0})
    monkeypatch.setattr(network, "_gsettings", lambda schema, key: "s.corp" if schema.endswith("socks") and key ==
                        "host" else 1080 if key == "port" else answers[key])
    assert network._gnome() == network.Refused("socks s.corp:1080", "system")
    assert network.bypassed("intranet", ("<local>",)) and not network.bypassed("a.b", ("<local>",))
    assert network.bypassed("10.1.2.3", ("10.0.0.0/8",)) and network.bypassed("x.corp", ("*.corp",))


class FakeProxy:
    """A local proxy: `mode` "open" answers 200, "basic" wants `login` as Basic, "ntlm" offers only NTLM and
    Negotiate, "refuse" answers 403. Counts the CONNECT targets it saw. `delay`: seconds before a 407."""

    def __init__(self, mode, login=("proxy-user-1", "pw@:#%/x1"), delay=0.0):
        self.mode, self.login, self.seen, self.closing, self.delay = mode, login, [], False, delay
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if self.closing:
                conn.close()
                return
            with conn:
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    head += chunk
                text = head.decode("latin-1")
                self.seen.append(text.split(" ")[1] if " " in text else "")
                want = base64.b64encode(":".join(self.login).encode()).decode()
                if self.mode == "open" or (self.mode == "basic" and f"Basic {want}" in text):
                    conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                elif self.mode == "basic":
                    time.sleep(self.delay)
                    conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                                 b"Proxy-Authenticate: Basic realm=\"corp\"\r\nContent-Length: 0\r\n\r\n")
                elif self.mode == "ntlm":
                    conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: NTLM\r\n"
                                 b"Proxy-Authenticate: Negotiate\r\nContent-Length: 0\r\n\r\n")
                else:
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

    def close(self):
        """Ends the thread before the socket: closing a socket doesn't wake an accept() blocked on it, and a restarted
        accept would take the fd number again, by then another test's socket."""
        self.closing = True
        socket.create_connection(("127.0.0.1", self.port), timeout=5).close()
        self.thread.join(5)
        self.sock.close()


def test_probe_tells_logins_apart():
    """The probe tells logins apart without the login on its command line; routes() sends a refused host direct."""
    for mode, login, want in (("open", None, "ok"), ("basic", None, "login_needed"),
                              ("basic", ("proxy-user-1", "pw@:#%/x1"), "ok"), ("basic", ("proxy-user-1", "wrong-pw"),
                                                                               "login_refused"),
                              ("ntlm", ("proxy-user-1", "pw@:#%/x1"), "domain_login")):
        fake = FakeProxy(mode)
        try:
            config.set_value("proxy", f"http://127.0.0.1:{fake.port}")
            config.update(lambda data: data.pop("proxy_login_for", None))
            if login:
                _login(f"127.0.0.1:{fake.port}", *login)
            network.forget()
            assert network.probe("example.invalid") == want, mode
        finally:
            fake.close()
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    config.set_value("proxy", "none")
    network.forget()
    assert network.probe("127.0.0.1", port) == "unreachable"

    if sys.platform == "darwin":  # its only loopback address is 127.0.0.1
        return
    refusing = FakeProxy("refuse")
    with socket.socket() as direct:  # a "company" repository the proxy can't reach, answering directly
        direct.bind(("127.0.0.2", 0))
        direct.listen()
        repo = f"127.0.0.2:{direct.getsockname()[1]}"
        try:
            config.set_value("proxy", f"http://127.0.0.1:{refusing.port}")
            network.forget()
            assert network.routes([repo]) == ["127.0.0.2"]
            assert "127.0.0.2" in network.tool_env()["NO_PROXY"] and repo in refusing.seen
            network.forget()  # the next session's resolve keeps this run's direct hosts
            assert network.bypassed("127.0.0.2", network.proxy().bypass)
        finally:
            refusing.close()


def test_the_timed_probe(monkeypatch):
    """The timed probe gives ms only for an ok of the logged-in attempt; without `time` it prints the state alone."""
    fake = FakeProxy("open")
    try:
        def child(*more):
            return subprocess.run([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.system.network",
                                   "example.invalid", "443", "0", "5", *more], capture_output=True, encoding="utf-8",
                                  input=json.dumps({"proxy": f"http://127.0.0.1:{fake.port}", "company": None})).stdout

        assert child() == "ok\n" and re.fullmatch(r"ok \d+\n", child("time"))
    finally:
        fake.close()
    slow = FakeProxy("basic", delay=0.3)
    try:
        via = f"http://proxy-user-1:pw%40%3A%23%25%2Fx1@127.0.0.1:{slow.port}"
        reach, ms = network._probe("example.invalid", 443, False, via, None, 5, timed=True)
        assert reach == "ok" and 0 < ms < 300 and len(slow.seen) == 2
    finally:
        slow.close()
    for got in [(s, None) for s in network.STATES if s != "ok"] + [("ok", None)]:
        monkeypatch.setattr(network, "_child", lambda *a, got=got, **k: got)
        assert REAL_CONNECT_MS("https://chatgpt.com") is None
    monkeypatch.setattr(network, "_child", lambda *a, **k: ("ok", 42))
    assert REAL_CONNECT_MS("https://chatgpt.com") == 42


def test_a_refused_proxy_login_waits(tmp_path, monkeypatch):
    """A refused proxy login pauses instead of counting as a crash; a login given meanwhile reaches the next session."""
    new = "N3w@pw#2"
    config.set_value("proxy", "http://127.0.0.1:3128")
    _login("127.0.0.1:3128", "proxy-user-1", "old-pw-111")
    states = iter(["login_refused", "login_refused", "ok", "login_needed", "ok", "login_refused", "ok"])

    def state(url):
        got = next(states)
        if got == "ok":  # `harmonify config proxy_login` ran meanwhile
            secret_store.put(network.PASSWORD, new)
        return got

    basic = base64.b64encode(f"proxy-user-1:{new}".encode()).decode()
    shows = f"echo \"proxy: $HTTPS_PROXY {new} Proxy-Authorization: Basic {basic}\"; echo '{OK}'"
    unmasked = []  # the emulator (started in _before_session) must never get a login the mask doesn't hide yet

    def before_session(*a):
        if secret_store.get(network.PASSWORD) == new:
            unmasked.append(masking.active().text(new) == new)

    o, n, slept, recs = _loop(tmp_path, monkeypatch, [CRASH, CRASH, CRASH, shows, QUIET], state=state,
                              before_session=before_session)
    assert unmasked and not any(unmasked)
    assert (o[0], n) == ("no-progress", 5)
    pauses = [r for r in recs if r["type"] == "pause"]
    assert [r["cause"] for r in pauses] == ["proxy-login"] * 3 and sum(slept) == 240
    assert [bool(r["params"].get("needed")) for r in pauses] == [False, True, False]
    written = b"".join(f.read_bytes() for f in (tmp_path / "harmonify-data/records").rglob("*") if f.is_file())
    assert b"proxy: http://******:******@127.0.0.1:3128" in written  # the session got it, masked
    for form in (new, "N3w%40pw%232", basic):
        assert form.encode() not in written, form


def test_ctrl_c_during_the_start_probes_is_a_plain_stop(tmp_path, monkeypatch):
    """Ctrl+C during the start's network probes ends as a plain stop, exit 130, never a traceback."""
    from types import SimpleNamespace

    from harmonify.cli import migrate

    order = []
    monkeypatch.setattr(migrate.index, "add", lambda m, record: None)
    monkeypatch.setattr(migrate.index, "twin", lambda entry: None)
    monkeypatch.setattr(migrate.phones, "start", lambda *a: SimpleNamespace(source="", hm="", sign=None,
                                                                          start_screens=lambda: [], set_back=lambda record: [],
                                                                          ask_replace=lambda apps: []))
    monkeypatch.setattr(migrate, "_ring_on_questions", lambda *a: None)
    monkeypatch.setattr(migrate.ai_backend, "of", lambda record: SimpleNamespace(
        login_kind=lambda m: "subscription", version=lambda: "1"))
    monkeypatch.setattr(migrate.agent_loop, "_handle", lambda handler: order.append("handler"))

    def probes(hosts, emulator):
        order.append("probes")
        raise KeyboardInterrupt

    monkeypatch.setattr(migrate.network, "before_run", probes)
    with pytest.raises(KeyboardInterrupt):
        migrate._run(layout.Migration(tmp_path / "App_20261025-120000"), {}, None, "b", None)
    assert order == ["probes"]


def test_a_socks_or_https_variable_is_refused_with_its_text(monkeypatch):
    """A SOCKS or https:// proxy variable is never skipped silently: doctor's proxy line blocks on it."""
    monkeypatch.setenv("ALL_PROXY", "socks5://u:socks-pw-7@s.corp:1080")
    assert network.proxy() is None
    [line] = doctor._proxy()
    assert (line.mark, line.text) == ("fail", t("network.env_refused", var="ALL_PROXY=socks5://s.corp:1080"))
    monkeypatch.setenv("HTTPS_PROXY", "https://tls.corp:3129")
    monkeypatch.setenv("http_proxy", "http://plain.corp:3128")
    monkeypatch.setattr(network, "probe", lambda *a, **k: "ok")
    network.forget()
    assert network.proxy().hostport() == "plain.corp:3128"
    refused, used = doctor._proxy()
    assert (refused.mark, refused.text) == ("warn", t("network.env_refused", var="HTTPS_PROXY=https://tls.corp:3129"))
    assert used.mark == "ok"
    for name in ("ALL_PROXY", "HTTPS_PROXY", "http_proxy"):
        monkeypatch.delenv(name)
    monkeypatch.setattr(network, "_os_proxy", lambda: network.Refused("socks=s.corp:1080", "windows"))
    network.forget()
    [line] = doctor._proxy()
    assert (line.mark, line.text) == ("fail", t("network.os_refused", proxy="socks=s.corp:1080",
                                                source=t("config.source.windows")))
    config.set_value("proxy", "none")  # the fix doctor gives
    network.forget()
    assert [line.mark for line in doctor._proxy()] == ["ok"]


def _start_echoing_emulator(m, tmp_path, monkeypatch):
    """emulator._start with a stand-in emulator that prints its http_proxy, under a mask holding the proxy login."""
    import subprocess
    import time

    from harmonify.devices import emulator

    class EchoRun:
        work = m.work

        def start(self, name, argv, tag, **popen):
            self.p = subprocess.Popen([sys.executable, "-c", "import os; print('proxy', os.environ['http_proxy'])"],
                                      **popen)
            return self.p

    monkeypatch.setattr(emulator, "emulator_sdk", lambda: tmp_path / "sdk")
    monkeypatch.setattr(emulator, "adb_path", lambda: tmp_path / "sdk/platform-tools/adb")  # never this computer's
    monkeypatch.setattr(emulator, "image_revision", lambda: "1")
    monkeypatch.setattr(emulator, "create", lambda: None)
    monkeypatch.setattr(emulator.android_sdk, "revision", lambda sdk, path: "1")
    monkeypatch.setattr(config, "java_home", lambda: tmp_path / "jdk")
    run, log = EchoRun(), m.work / ".harmonify/emulator.log"
    with masking.activate(masking.Mask()) as mask:
        mask.pair(*network.secrets(), "secret.what.proxy", "proxy")
        emulator._start(run, lambda line: None, 5554)
        run.p.wait(10)
        end = time.monotonic() + 10
        while "127.0.0.1:3128" not in log.read_text(encoding="utf-8") and time.monotonic() < end:
            time.sleep(0.05)
    assert "127.0.0.1:3128" in log.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS's only loopback address is 127.0.0.1")
def test_a_redirect_never_carries_the_proxy_login():
    """A redirect to a host the bypass list sends direct never carries the proxy's Basic header."""
    import http.server

    seen = {}

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["target"] = self.headers.get("Proxy-Authorization")
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    target = http.server.ThreadingHTTPServer(("127.0.0.3", 0), Target)

    class Proxy(Target):
        def do_GET(self):
            seen["proxy"] = self.headers.get("Proxy-Authorization")
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.3:{target.server_address[1]}/x")
            self.send_header("Content-Length", "0")
            self.end_headers()

    proxy = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Proxy)
    for srv in (target, proxy):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        o = network.opener(f"http://user:s3cret@127.0.0.2:{proxy.server_address[1]}", ("127.0.0.3",))
        with o.open("http://example.invalid/", timeout=10) as r:
            assert r.status == 200
        assert seen["proxy"] and "target" in seen and seen["target"] is None
    finally:
        for srv in (target, proxy):
            srv.shutdown()
            srv.server_close()


def test_china_mirrors(monkeypatch):
    """Only the public servers move to their mirrors, never a company repository or the Android SDK."""
    dist = "https://services.gradle.org/distributions/gradle-8.11.1-bin.zip"
    jar = "https://repo.maven.apache.org/maven2/com/squareup/okio/okio/3.9.0/okio-3.9.0.jar"
    temurin = ("https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.5%2B11/"
               "OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz")
    keep = ["https://repo.corp.example/maven2/a.jar", "https://dl.google.com/android/repository/platform-36_r01.zip",
            "https://repo.maven.apache.org.evil.example/maven2/x"]
    assert network.mirror(dist, on=True) == "https://mirrors.cloud.tencent.com/gradle/gradle-8.11.1-bin.zip"
    assert network.mirror(jar, on=True).startswith("https://maven.aliyun.com/repository/central/com/squareup/okio/")
    assert network.mirror(temurin, on=True) == ("https://mirrors.tuna.tsinghua.edu.cn/Adoptium/21/jdk/x64/linux/"
                                                "OpenJDK21U-jdk_x64_linux_hotspot_21.0.5_11.tar.gz")
    assert [network.mirror(u, on=True) for u in keep] == keep and network.mirror(dist, on=False) == dist
    mac = temurin.replace("x64_linux", "aarch64_mac")  # Apple silicon's build: its own folder on the mirror
    assert network.mirror(mac, on=True) == ("https://mirrors.tuna.tsinghua.edu.cn/Adoptium/21/jdk/aarch64/mac/"
                                            "OpenJDK21U-jdk_aarch64_mac_hotspot_21.0.5_11.tar.gz")


def test_no_proxy_password_in_any_file(tmp_path, monkeypatch):
    """Nothing harmonify writes holds a stored proxy password or its Basic header form."""
    password = "Sekr1t-proxy-pw"
    stand_in_tools(monkeypatch)
    config.set_value("proxy", "http://127.0.0.1:3128")
    _login("127.0.0.1:3128", "proxy-user-1", password)
    jdk = tmp_path / "jdk"
    (jdk / "lib/security").mkdir(parents=True)
    (jdk / "lib/security/cacerts").write_bytes(b"")
    monkeypatch.setattr(trust, "java_truststore", lambda home: Path("/stand-in/java.p12"))  # test_trust makes one
    m = layout.Migration(tmp_path / "App_20261025-120000")
    (m.work / "migrated").mkdir(parents=True)
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "x"})
    env = ClaudeCode().env(m)
    assert password in env["HTTPS_PROXY"]  # given to the tool's process only
    agent_loop.write_agent_files(m.work, (4321, "tok", "com.x"), source_device="emulator")
    gradle_network.prepare(tmp_path / "gradle-home", m.build_copy, jdk)
    assert network.emulator_env()["http_proxy"].startswith("http://proxy-user-1:")
    _start_echoing_emulator(m, tmp_path, monkeypatch)  # its log, under the migration's folder: checked below
    basic = base64.b64encode(f"proxy-user-1:{password}".encode())
    roots = (config.config_path(), m.folder, config.config_path() / "tools", tmp_path / "gradle-home")
    for root in roots:
        for f in Path(root).rglob("*"):
            if f.is_file():
                data = f.read_bytes()
                assert password.encode() not in data and basic not in data, f
    data = json.loads((tmp_path / "gradle-home/init.d/harmonify-network.json").read_text(encoding="utf-8"))
    assert set(data) == {"trustStore", "mirrors"}  # no proxy: the script reads the build's own environment
    assert os.path.isfile(tmp_path / "gradle-home/init.d/harmonify-network.init.gradle")


def test_no_to_a_detected_proxy_saves_none(monkeypatch):
    from harmonify import terminal
    monkeypatch.setattr(network, "_os_proxy", lambda: network.parse("http://proxy:3128", "system"))
    network.forget()
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: options.index(t("term.no")))
    assert network.ask_proxy() is True and config.value("proxy") == "none"


def test_yes_then_enter_on_a_detected_proxy_saves_nothing(monkeypatch):
    from harmonify import terminal
    monkeypatch.setattr(network, "_os_proxy", lambda: network.parse("http://proxy:3128", "system"))
    network.forget()
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: options.index(t("term.yes")))
    monkeypatch.setattr(terminal, "text", lambda prompt, **k: k["default"])
    monkeypatch.setattr(network, "api_probe", lambda: "ok")  # no real probe through the made-up proxy
    assert network.ask_proxy() is True and not config.value("proxy")
