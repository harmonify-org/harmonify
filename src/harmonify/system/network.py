"""The network every program harmonify starts goes through:

- `proxy()`: harmonify's `proxy` setting, else the environment, else the OS (Windows through WinHTTP, GNOME, KDE),
  resolved on first use and again at each AI session start (`forget`); its login comes from the address or from the
  password store, attached only to the proxy it was given for (`proxy_login_for`);
- `probe(host)` and `reachable(url)`: a child process that tells a proxy asking for a login, refusing one or wanting
  a Windows domain login apart, and (`tls`) a certificate this computer doesn't trust;
- `routes(hosts)`: repository hosts that work only directly go direct for this run;
- `tool_env()` / `emulator_env()`: what the programs harmonify starts get; `mirror(url)`: the China download servers;
- `urlopen(url)`: harmonify's own HTTPS, through the proxy, with this computer's certificates and the company file.

  python -I -m harmonify.system.network <host> <port> <tls 0|1> <timeout> [time]
      the probe child: reads {"proxy": url or null, "company": path or null} from stdin, so a proxy login is never on
      a command line; prints its state; with `time`, an ok as "ok <ms>": one successful connect, proxy tunnel and TLS
      handshake (`connect_ms`).
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit

Reach = Literal["ok", "unreachable", "login_needed", "login_refused", "domain_login", "untrusted"]
STATES: tuple[Reach, ...] = ("ok", "unreachable", "login_needed", "login_refused", "domain_login", "untrusted")
REACHABLE = ("ok", "login_needed", "login_refused", "domain_login")  # a proxy that answers isn't a lost network
DEFAULT = "https://api.anthropic.com"
# first set wins
ENV_NAMES: tuple[str, ...] = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
if os.name == "nt":  # one variable in either case there: each name once, or doctor says one refusal twice
    ENV_NAMES = ENV_NAMES[::2]
PROXY_VARS = {"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY"}  # dropped in either case before tool_env()
ALWAYS_DIRECT = ("localhost", "127.0.0.1", "::1")
DOMAIN_SCHEMES = {"ntlm", "negotiate", "kerberos"}
USER, PASSWORD = "proxy-user", "proxy-password"  # password-store entries (in the secret_names ledger)

# the China download servers: public server -> mirror; checksums always from the public source
MAVEN = {
    "https://repo.maven.apache.org/maven2": "https://maven.aliyun.com/repository/central",
    "https://repo1.maven.org/maven2": "https://maven.aliyun.com/repository/central",
    "https://dl.google.com/dl/android/maven2": "https://maven.aliyun.com/repository/google",
    "https://maven.google.com": "https://maven.aliyun.com/repository/google",
    "https://plugins.gradle.org/m2": "https://maven.aliyun.com/repository/gradle-plugin",
    "https://jcenter.bintray.com": "https://maven.aliyun.com/repository/jcenter",
}
GRADLE = ("https://services.gradle.org/distributions/", "https://mirrors.cloud.tencent.com/gradle/")


def mirror_hosts() -> tuple[str, ...]:
    """The China download servers a Gradle build may reach with China servers on: the Maven mirrors' and the Gradle
    distributions' hosts, from the tables above only (ohpm's registry is in China: it has none)."""
    return tuple(dict.fromkeys(urlsplit(u).hostname or "" for u in (*MAVEN.values(), GRADLE[1])))


TEMURIN = re.compile(r"https://github\.com/adoptium/temurin(\d+)-binaries/releases/download/[^/]+/"
                     r"(OpenJDK\d+U-jdk_(x64|aarch64)_(linux|windows|mac)_hotspot_[^/?#]+)")
TEMURIN_MIRROR = "https://mirrors.tuna.tsinghua.edu.cn/Adoptium/{major}/jdk/{arch}/{os}/{file}"
# the download servers doctor checks: what the tools reach (the Android SDK always from Google, ohpm's registry)
OFFICIAL = ("repo.maven.apache.org", "dl.google.com", "plugins.gradle.org", "services.gradle.org", "api.adoptium.net",
            "github.com", "ohpm.openharmony.cn")
CHINA = ("maven.aliyun.com", "mirrors.cloud.tencent.com", "mirrors.tuna.tsinghua.edu.cn", "dl.google.com",
         "services.gradle.org", "api.adoptium.net", "ohpm.openharmony.cn")
CHINA_ZONES = {"Asia/Shanghai", "Asia/Chongqing", "Asia/Chungking", "Asia/Harbin", "Asia/Urumqi", "Asia/Kashgar",
               "PRC"}


@dataclass(frozen=True)
class Proxy:
    host: str
    port: int
    user: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    bypass: tuple[str, ...] = ()
    source: Literal["set", "env", "windows", "system"] = "set"

    def hostport(self) -> str:
        return f"[{self.host}]:{self.port}" if ":" in self.host else f"{self.host}:{self.port}"

    def url(self, login: bool) -> str:
        auth = f"{quote(self.user, safe='')}:{quote(self.password, safe='')}@" if login and self.user else ""
        return f"http://{auth}{self.hostport()}"

    def shown(self) -> str:
        return ("***@" if self.user else "") + self.hostport()


@dataclass(frozen=True)
class Script:
    url: str


@dataclass(frozen=True)
class Refused:
    """A proxy in Windows or desktop settings harmonify can't use (SOCKS only, or not http://)."""
    shown: str
    source: Literal["windows", "system"]


class BadProxy(ValueError):
    """Not an http:// proxy address."""


def parse(raw: str, source: Literal["set", "env", "windows", "system"]) -> Proxy:
    """`raw` (`http://[user:pw@]host[:port]` or `host:port`) as a Proxy; raises BadProxy for SOCKS, https:// or no
    host."""
    raw = raw.strip()
    u = urlsplit(raw if "://" in raw else "http://" + raw)
    try:
        port = u.port
    except ValueError:
        raise BadProxy(raw) from None
    if u.scheme.lower() != "http" or not u.hostname:
        raise BadProxy(raw)
    return Proxy(u.hostname, port or 80, unquote(u.username or ""), unquote(u.password or ""), (), source)


def _split(entries: str, sep: str = ",") -> tuple[str, ...]:
    return tuple(e.strip() for e in entries.replace(";", sep).split(sep) if e.strip())


def bypassed(host: str, entries: Iterable[str]) -> bool:
    """Whether `host` goes direct by the bypass list: `*`, a name or `.suffix` / `*.suffix` (subdomains too), an
    address or network, or Windows' `<local>` (names without a dot)."""
    host = host.lower().strip("[]")
    for e in entries:
        e = e.strip().lower()
        if e.count(":") == 1:  # host:port: the port doesn't matter here
            e = e.split(":")[0]
        e = e.strip("[]")
        if not e:
            continue
        if e == "*" or (e == "<local>" and "." not in host and ":" not in host):
            return True
        try:
            if ipaddress.ip_address(host) in ipaddress.ip_network(e, strict=False):
                return True
            continue
        except ValueError:
            pass
        name = e.lstrip("*").lstrip(".")
        if name and (host == name or host.endswith("." + name)):
            return True
    return False


_lock = threading.Lock()
_resolved: list[Proxy | Script | None] = []
_direct: list[str] = []  # this run's hosts routes() sends direct; kept across forget()
_os_refused: list[Refused] = []  # the settings' proxy the last resolve passed over (refused() says it)


def forget() -> None:
    """The proxy is resolved again at its next use (each AI session start)."""
    with _lock:
        _resolved.clear()


def proxy() -> Proxy | Script | None:
    """The proxy this process uses, resolved on first use (Windows auto-detection can take seconds)."""
    with _lock:
        if not _resolved:
            _resolved.append(_resolve())
        return _resolved[0]


def login_for() -> str:
    """The proxy (host:port) the saved login belongs to; '' for none."""
    from harmonify import config

    return config.value("proxy_login_for")


def found() -> Proxy | Script | None:
    """The proxy as found, without its stored login (`harmonify config` shows it without opening the store)."""
    return _resolve(login=False)


def _resolve(login: bool = True) -> Proxy | Script | None:
    from harmonify import config
    from harmonify.system import secret_store

    set_ = config.value("proxy")
    found: Proxy | Script | None
    if set_ == "none":
        return None
    env_bypass = _split(os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or "")
    if set_:
        found = replace(parse(set_, "set"), bypass=env_bypass)
    else:
        found = None
        for name in ENV_NAMES:
            if v := os.environ.get(name, "").strip():
                try:
                    found = replace(parse(v, "env"), bypass=env_bypass)
                    break
                except BadProxy:  # SOCKS or https://: no tool harmonify runs could use it; doctor says so
                    continue
        if found is None:
            found = _os_proxy()
            _os_refused[:] = [found] if isinstance(found, Refused) else []
            if isinstance(found, Refused):
                found = None
    if not isinstance(found, Proxy):
        return found
    # an empty saved one matches none
    if login and not found.user and (saved := login_for()) and saved == found.hostport():
        from harmonify.system import bounded

        try:  # bounded: a store asking to be unlocked, or a hung D-Bus, never stalls a run
            user, password = bounded(lambda: (secret_store.get(USER), secret_store.get(PASSWORD)),
                                     secret_store.DBUS_TIMEOUT, "secret-store")
        except (secret_store.SecretStoreError, TimeoutError):  # doctor's password-store line says why
            user = password = None
        if user:
            found = replace(found, user=user, password=password or "")
    return replace(found, bypass=tuple(dict.fromkeys((*found.bypass, *ALWAYS_DIRECT, *_direct))))


def refused() -> list[str]:
    """Doctor's texts for the proxies passed over for not being http://, never with a login: the variables
    before the first usable one (`NAME=scheme://host:port`), then the Windows or desktop settings' proxy when nothing
    else was found. [] when the proxy is set."""
    from harmonify import config
    from harmonify.messages import Key, t

    if config.value("proxy"):
        return []
    out = []
    for name in ENV_NAMES:
        if v := os.environ.get(name, "").strip():
            try:
                parse(v, "env")
                break
            except BadProxy:
                scheme, sep, rest = v.partition("://")
                out.append(t("network.env_refused", var=f"{name}={scheme}{sep}{rest.rpartition('@')[2]}" if sep
                             else f"{name}={v.rpartition('@')[2]}"))
    proxy()  # resolved: the settings' refused proxy is known
    return out + [t("network.os_refused", proxy=r.shown, source=Key(f"config.source.{r.source}"))
                  for r in _os_refused]


def _os_proxy() -> Proxy | Script | Refused | None:
    if sys.platform == "win32":
        return _windows()
    if sys.platform == "darwin":
        return _macos()
    if "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
        return _kde()
    return _gnome()


def _manual(entries: str, bypass: str, source: Literal["windows", "system"]) -> Proxy | Refused | None:
    """A Windows proxy string (`host:port`, or `https=h:p;http=h:p` with the https entry first) as a Proxy; a SOCKS
    entry alone, or an address that isn't http://, is Refused."""
    parts: dict[str, str] = {}
    for p in _split(entries, ";"):  # the first of each kind: a script's "PROXY a; PROXY b" lists b as the backup
        kind, _, address = p.rpartition("=")
        parts.setdefault(kind.lower(), address)
    pick = parts.get("https") or parts.get("") or parts.get("http")
    if not pick:
        return Refused(f"socks={parts['socks']}", source) if parts.get("socks") else None
    try:
        return replace(parse(pick, source), bypass=_split(bypass, ";"))
    except BadProxy:
        return Refused(pick.rpartition("@")[2], source)


def _windows() -> Proxy | Refused | None:
    from harmonify.system import bounded, winhttp

    auto, script, manual, bypass = winhttp.user_settings()
    if manual:
        return _manual(manual, bypass, "windows")
    if auto or script:  # Windows runs the script for the AI tool's address: no question
        try:
            # the first address the script sends through a proxy: a proxy that one of them needs is the one to use
            got = bounded(lambda: next((g for u in _api_urls() if (g := winhttp.for_url(u, auto, script)) and g[0]),
                                       None), 5)
        except TimeoutError:
            got = None
        if got and got[0]:
            return _manual(got[0], got[1], "windows")
    return _manual(*winhttp.machine(), "windows")


def _gsettings(*args: str) -> Any:
    import ast

    r = subprocess.run(["gsettings", "get", *args], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                       timeout=10)
    return ast.literal_eval(r.stdout.strip().removeprefix("@as ")) if r.returncode == 0 else None


def _gnome() -> Proxy | Script | Refused | None:
    from harmonify.system import host

    if not host.which("gsettings"):
        return None
    try:
        mode = _gsettings("org.gnome.system.proxy", "mode")
        if mode == "auto":  # "Automatic" with no script set is no proxy
            url = str(_gsettings("org.gnome.system.proxy", "autoconfig-url") or "")
            return Script(url) if url else None
        if mode != "manual":
            return None
        for kind in ("https", "http"):
            host, port = _gsettings(f"org.gnome.system.proxy.{kind}", "host"), \
                _gsettings(f"org.gnome.system.proxy.{kind}", "port")
            if host:
                ignore = _gsettings("org.gnome.system.proxy", "ignore-hosts") or []
                return replace(parse(f"{host}:{port or 80}", "system"), bypass=tuple(ignore))
        if host := _gsettings("org.gnome.system.proxy.socks", "host"):
            return Refused(f"socks {host}:{_gsettings('org.gnome.system.proxy.socks', 'port')}", "system")
    except (OSError, subprocess.TimeoutExpired, ValueError, SyntaxError):
        return None
    return None


def _macos() -> Proxy | Script | Refused | None:
    """macOS's network settings (`scutil --proxy`, what urllib's getproxies reads too, with the bypass list and the
    script): a script, else the HTTPS then the HTTP proxy; a SOCKS proxy alone is Refused."""
    from harmonify.system import host

    out = host._run("/usr/sbin/scutil", "--proxy") or ""
    # the system's own settings only, two spaces in: __SCOPED__ holds each service's, nested deeper
    v = dict(re.findall(r"^  ([A-Za-z]+) : (.*?)\s*$", out, re.M))
    exceptions = m[1] if (m := re.search(r"^  ExceptionsList : <array> \{\n(.*?)^  \}", out, re.M | re.S)) else ""
    # macOS writes 169.254/16 for 169.254.0.0/16; "Exclude simple hostnames" is a dotless host, as Windows' <local>
    bypass = tuple(f"{m[1]}{'.0' * (3 - m[1].count('.'))}/{m[2]}" if (m := re.fullmatch(r"(\d+(?:\.\d+){0,2})/(\d+)", b))
                   else b for b in re.findall(r"^    \d+ : (.*?)\s*$", exceptions, re.M))
    bypass += ("<local>",) if v.get("ExcludeSimpleHostnames") == "1" else ()
    if v.get("ProxyAutoConfigEnable") == "1" and (url := v.get("ProxyAutoConfigURLString", "")):
        return Script(url)
    for kind in ("HTTPS", "HTTP"):
        if v.get(f"{kind}Enable") == "1" and (host := v.get(f"{kind}Proxy")):
            try:
                return replace(parse(f"{host}:{v.get(f'{kind}Port') or 80}", "system"), bypass=bypass)
            except BadProxy:
                return Refused(host, "system")
    if v.get("SOCKSEnable") == "1" and (host := v.get("SOCKSProxy")):
        return Refused(f"socks {host}:{v.get('SOCKSPort', '')}", "system")
    return None


def _kde() -> Proxy | Script | Refused | None:
    import configparser

    folder = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    ini = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        ini.read(os.path.join(folder, "kioslaverc"), encoding="utf-8")
        s = ini["Proxy Settings"]
    except (KeyError, configparser.Error, UnicodeDecodeError):
        return None
    kind = s.get("ProxyType", "0").strip()
    if kind in ("2", "3"):  # a script; without one set, no proxy
        url = s.get("Proxy Config Script", "").strip()
        return Script(url) if url else None
    if kind != "1":
        return None
    raw = (s.get("httpsProxy", "") or s.get("httpProxy", "")).strip()
    if not raw:
        socks = s.get("socksProxy", "").strip()
        return Refused(socks.replace(" ", ":", 1).rpartition("@")[2], "system") if socks else None
    if " " in raw:  # KDE writes "http://host 8080"
        raw = raw.replace(" ", ":", 1)
    try:
        return replace(parse(raw, "system"), bypass=_split(s.get("NoProxyFor", "")))
    except BadProxy:
        return Refused(raw.rpartition("@")[2], "system")


def _api_urls() -> tuple[str, ...]:
    """The AI tool's API addresses (the ones a proxy script is asked about), from the login kind already known: working
    it out here would ask the tool, whose environment needs this module's proxy and bundle (a loop). Not known yet:
    the address of every kind (Codex: chatgpt.com for a subscription, api.openai.com for a key)."""
    from harmonify import config
    from harmonify.ai import backend

    try:
        b = backend.get(config.get("ai")[0])
        kind = b.known_kind()
        return tuple(dict.fromkeys(b.api_url(k) for k in ((kind,) if kind else backend.LOGINS)))
    except (SystemExit, KeyError, ValueError):
        return (DEFAULT,)


def secrets() -> tuple[str, str] | None:
    """The proxy login (user, password) for the mask, as a pair."""
    p = proxy()
    return (p.user, p.password) if isinstance(p, Proxy) and p.user else None



def probe(host: str, port: int = 443, tls: bool = False, timeout: float = 10) -> Reach:
    """`host` as the tools reach it: through the proxy (unless the bypass list sends it direct), with the login when
    one belongs to it; with `tls`, a verified TLS handshake after the connect."""
    return _child(host, port, tls, *_route(host), timeout)[0]


def connect_ms(url: str) -> int | None:
    """The time to open a secure connection to `url`'s host as the AI tool does (name lookup, TCP connect, the proxy
    tunnel with its login, the verified TLS handshake), in ms; None when it couldn't (any state but ok, a timeout).
    No HTTP request is sent."""
    host = urlsplit(url).hostname or ""
    reach, ms = _child(host, urlsplit(url).port or 443, True, *_route(host), 5, timed=True)
    return ms if reach == "ok" else None


def _route(host: str) -> tuple[str | None, str | None]:
    """The proxy (with its login) `host` goes through, None when direct; the company certificate file, if any."""
    from harmonify.system import trust

    p = proxy()
    via = p.url(login=True) if isinstance(p, Proxy) and not bypassed(host, p.bypass) else None
    company = trust.company()
    return via, str(company) if company.is_file() else None


def _child(host: str, port: int, tls: bool, via: str | None, company: str | None, timeout: float,
           timed: bool = False) -> tuple[Reach, int | None]:
    try:
        # -X utf8: its stdin and output in UTF-8 on every OS (-I ignores PYTHONIOENCODING)
        r = subprocess.run([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.system.network", host, str(port),
                            "1" if tls else "0", str(timeout), *(["time"] if timed else [])],
                           input=json.dumps({"proxy": via, "company": company}),
                           capture_output=True, encoding="utf-8", timeout=timeout * 2 + 5)
    except (subprocess.TimeoutExpired, OSError):
        return "unreachable", None
    word, ms = r.stdout.strip(), None
    if timed and word.startswith("ok ") and word[3:].isdigit():
        word, ms = "ok", int(word[3:])
    return (word if word in STATES else "unreachable"), ms  # type: ignore[return-value]


def reachable(url: str, timeout: float = 10) -> bool:
    """The AI tool's API host answers (directly, or a proxy answers for it)."""
    return state(url, timeout) in REACHABLE


def state(url: str, timeout: float = 10) -> Reach:
    parts = urlsplit(url)
    return probe(parts.hostname or "", parts.port or (443 if (parts.scheme or "https") == "https" else 80),
                 timeout=timeout)


def _head(sock: socket.socket) -> tuple[int, list[str]]:
    """The proxy's answer to CONNECT: its status and its Proxy-Authenticate schemes (lower case)."""
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 65536:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    lines = data.split(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    schemes = [v.split(":", 1)[1].strip().split(" ")[0].lower() for v in lines[1:]
               if v.lower().startswith("proxy-authenticate:") and v.split(":", 1)[1].strip()]
    return status, schemes


def _tunnel(host: str, port: int, via: str, timeout: float, login: bool) -> tuple[socket.socket, int, list[str]]:
    p = urlsplit(via)
    sock = socket.create_connection((p.hostname or "", p.port or 80), timeout)
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    auth = ""
    if login:
        basic = base64.b64encode(f"{unquote(p.username or '')}:{unquote(p.password or '')}".encode()).decode()
        auth = f"Proxy-Authorization: Basic {basic}\r\n"
    sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{auth}\r\n".encode())
    status, schemes = _head(sock)
    return sock, status, schemes


def _probe(host: str, port: int, tls: bool, via: str | None, company: str | None, timeout: float,
           timed: bool = False) -> tuple[Reach, float]:
    """The state and, for ok, the ms the last attempt took: `timed` builds the TLS context before the clock starts
    (loading the certificate stores isn't the network), and a login the proxy asked for restarts it (the tools send
    the login on their first CONNECT)."""
    from harmonify.system import trust

    ctx = None
    if tls and timed:
        try:
            ctx = trust.ssl_context(Path(company) if company else None)
        except (OSError, ssl.SSLError):
            return "unreachable", 0
    began = time.perf_counter()
    if via is None:
        sock = socket.create_connection((host, port), timeout)
    else:
        sock, status, schemes = _tunnel(host, port, via, timeout, login=False)
        if status == 407:
            sock.close()
            if "basic" not in schemes and DOMAIN_SCHEMES & set(schemes):
                return "domain_login", 0
            if not urlsplit(via).username:
                return "login_needed", 0
            began = time.perf_counter()
            sock, status, _ = _tunnel(host, port, via, timeout, login=True)
            if status == 407:
                sock.close()
                return "login_refused", 0
        if status != 200:
            sock.close()
            return "unreachable", 0
    with sock:
        if tls:
            try:
                with (ctx or trust.ssl_context(Path(company) if company else None)).wrap_socket(
                        sock, server_hostname=host):
                    pass
            except ssl.SSLCertVerificationError as e:
                # an unknown issuer (an HTTPS-inspecting network); an expired or misnamed certificate is another fault
                return ("untrusted" if getattr(e, "verify_code", 20) in (2, 18, 19, 20, 21) else "unreachable"), 0
            except (OSError, ssl.SSLError):
                return "unreachable", 0
    return "ok", (time.perf_counter() - began) * 1000


def main() -> None:
    host, port, tls, timeout = sys.argv[1], int(sys.argv[2]), sys.argv[3] == "1", float(sys.argv[4])
    timed = sys.argv[5:6] == ["time"]  # without it the output is the state word alone, as older parents read it
    if hasattr(signal, "alarm"):  # POSIX: ends itself even when its parent was killed during a slow DNS lookup
        signal.alarm(int(timeout * 2) + 5)
    given = json.loads(sys.stdin.read() or "{}")
    try:
        reach, ms = _probe(host, port, tls, given.get("proxy"), given.get("company"), timeout, timed)
        print(f"ok {round(ms)}" if timed and reach == "ok" else reach)
    except (OSError, ValueError):
        print("unreachable")



def routes(hosts: Collection[str], said: list[str] | None = None) -> list[str]:
    """The project's repository hosts (`host` or `host:port`) that must go direct for this run: on Windows
    those its proxy script sends DIRECT, and on every OS those the proxy can't reach that answer directly. They join
    the bypass list (so tool_env()'s NO_PROXY and Gradle's nonProxyHosts), one line each (into `said`, else printed);
    returns their names."""
    from harmonify.messages import t

    lines: list[str] = []

    p = proxy()
    if not isinstance(p, Proxy):
        return []
    direct = []
    for entry in dict.fromkeys(hosts):
        u = urlsplit("//" + entry)
        host, port = u.hostname or "", u.port or 443
        if not host or bypassed(host, p.bypass) or host in direct:
            continue
        if sys.platform == "win32":
            from harmonify.system import bounded, winhttp

            auto, script, manual, _ = winhttp.user_settings()
            if not manual and (auto or script):
                try:
                    got = bounded(lambda: winhttp.for_url(f"https://{host}/", auto, script), 5)
                except TimeoutError:
                    got = None
                if got is not None and not got[0]:
                    direct.append(host)
                    continue
                if got is not None and (other := _manual(got[0], "", "windows")) and other.hostport() != p.hostport():
                    lines.append(t("network.route_other", host=host, proxy=other.hostport()))
                    continue
        if probe(host, port) == "unreachable" and _child(host, port, False, None, None, 10)[0] == "ok":
            direct.append(host)
    lines += [t("network.route_direct", host=host) for host in direct]
    if said is None:
        for line in lines:
            print(line, flush=True)
    else:
        said += lines
    with _lock:
        _direct.extend(h for h in direct if h not in _direct)
        if _resolved and isinstance(_resolved[0], Proxy):
            _resolved[0] = replace(_resolved[0], bypass=tuple(dict.fromkeys((*_resolved[0].bypass, *direct))))
    return direct


def no_proxy(p: Proxy) -> str:
    """The bypass list as the tools read NO_PROXY: `*.x` as `.x`; Windows' `<local>` has no NO_PROXY form."""
    return ",".join(dict.fromkeys("." + e[2:] if e.startswith("*.") else e for e in p.bypass if e != "<local>"))


def tool_env() -> dict[str, str]:
    """For programs harmonify starts outside Codex's sandbox (its downloads' children, Claude Code, builds under
    Claude Code): uppercase HTTPS_PROXY / HTTP_PROXY (login percent-encoded) and NO_PROXY, and NODE_EXTRA_CA_CERTS
    (Node 18 in the HarmonyOS tools can't read the OS store; Claude Code's sign-in needs the company root). Before
    setup (no settings folder) the certificate bundle is left out: nothing runs then, and doctor makes no folder."""
    from harmonify import config
    from harmonify.system import trust

    env = {"NODE_EXTRA_CA_CERTS": str(trust.bundle())} if config.config_path().is_dir() else {}
    return env | proxy_env()


def proxy_env() -> dict[str, str]:
    """HTTPS_PROXY, HTTP_PROXY (the login percent-encoded) and NO_PROXY; {} without a proxy."""
    p = proxy()
    if not isinstance(p, Proxy):
        return {}
    return {"HTTPS_PROXY": p.url(login=True), "HTTP_PROXY": p.url(login=True), "NO_PROXY": no_proxy(p)}


def child_env(base: dict[str, str], certificates: bool = True) -> dict[str, str]:
    """`base` without any proxy variable (either case: a lowercase https_proxy breaks ohpm), plus tool_env()
    (`certificates` False: the proxy only, for harmonify's download children, which make no tool folder before the
    user said yes)."""
    extra = tool_env() if certificates else proxy_env()
    return {k: v for k, v in base.items() if k.upper() not in PROXY_VARS} | extra


def emulator_env() -> dict[str, str]:
    """For the Android emulator's process only: `http_proxy` with the login (the emulator reads it when
    -http-proxy isn't given; a command line would show the login)."""
    p = proxy()
    return {"http_proxy": p.url(login=True)} if isinstance(p, Proxy) else {}


def china() -> bool:
    from harmonify import config

    return config.get("china_servers")[0] == "on"


def region_is_china() -> bool:
    """Windows: the user's region is CN. Linux: a _CN locale or a China time zone."""
    if sys.platform == "win32":
        from harmonify.system import winhttp

        try:
            return winhttp.region() == "CN"
        except OSError:
            return False
    if any("_CN" in os.environ.get(k, "") for k in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE")):
        return True
    zone = os.environ.get("TZ", "").lstrip(":")
    if not zone:
        try:
            zone = os.readlink("/etc/localtime").split("zoneinfo/")[-1]
        except OSError:
            zone = ""
    return zone in CHINA_ZONES


def mirror(url: str, on: bool | None = None) -> str:
    """`url` on its China download server when China servers are on (`on`: the setting unless given); else as is.
    Never a project's or a company's repository, never the Android SDK."""
    if not (china() if on is None else on):
        return url
    for public, copy in MAVEN.items():
        if url == public or url.startswith(public + "/"):
            return copy + url[len(public):]
    if url.startswith(GRADLE[0]):
        return GRADLE[1] + url[len(GRADLE[0]):]
    if m := TEMURIN.fullmatch(url):
        return TEMURIN_MIRROR.format(major=m[1], arch=m[3], os=m[4], file=m[2])
    return url


def download_hosts() -> tuple[str, ...]:
    """The download servers this computer will use (with China servers on: the mirrors and the official checksum
    hosts)."""
    return CHINA if china() else OFFICIAL


def warm_hosts() -> tuple[str, ...]:
    """The hosts a Windows warm-up handshakes with, so the store holds their roots."""
    return tuple(dict.fromkeys((*_api_hosts(), *OFFICIAL, *CHINA)))



class _Via(urllib.request.BaseHandler):
    """Sends a request through `url` unless the bypass list sends its host direct; the login as a Basic header,
    which urllib moves into the CONNECT for https. Never the environment's proxy settings."""

    handler_order = 100  # before the http and https handlers, as urllib's ProxyHandler

    def __init__(self, url: str | None, bypass: tuple[str, ...]):
        self.url, self.bypass = url, bypass

    def _route(self, req: urllib.request.Request) -> None:
        if not self.url or bypassed(urlsplit(req.full_url).hostname or "", self.bypass):
            return None
        p = urlsplit(self.url)
        if p.username is not None:
            basic = base64.b64encode(f"{unquote(p.username)}:{unquote(p.password or '')}".encode()).decode()
            # never copied onto a redirect: one to a bypassed host would get the login in clear
            req.add_unredirected_header("Proxy-authorization", "Basic " + basic)
        req.set_proxy(p.netloc.rpartition("@")[2], "http")
        return None

    http_open = https_open = _route


def opener(via: str | None, bypass: tuple[str, ...], *handlers: urllib.request.BaseHandler,
           company: Path | None = None) -> urllib.request.OpenerDirector:
    """Through `via` (unless `bypass` sends the host direct), verified by the OS plus the company file; requests name
    harmonify (the Adoptium API refuses urllib's own User-Agent)."""
    import importlib.metadata

    from harmonify.system import trust

    o = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Via(via, bypass),
                                    urllib.request.HTTPSHandler(context=trust.ssl_context(company)), *handlers)
    try:
        version = importlib.metadata.version("harmonify")
    except importlib.metadata.PackageNotFoundError:
        version = "0"
    o.addheaders = [("User-Agent", f"harmonify/{version}")]
    return o


def env_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    """For a child harmonify started with tool_env(): the proxy from its HTTPS_PROXY / NO_PROXY (it never reads the
    password store)."""
    return opener(os.environ.get("HTTPS_PROXY") or None, _split(os.environ.get("NO_PROXY", "")), *handlers)


def urlopen(url: str | urllib.request.Request, timeout: float = 30, *handlers: urllib.request.BaseHandler) -> Any:
    """harmonify's own HTTPS (and HTTP): direct or through the proxy by the bypass list, verified by the OS plus the
    company file."""
    p = proxy()
    o = opener(p.url(login=True), p.bypass, *handlers) if isinstance(p, Proxy) else opener(None, (), *handlers)
    return o.open(url, timeout=timeout)



def _api_hosts() -> tuple[str, ...]:
    return tuple(urlsplit(u).hostname or "api.anthropic.com" for u in _api_urls())


def api_probe() -> Reach:
    """`probe` of the AI's API hosts side by side; a proxy login state any of them meets first (each host may go
    through the proxy or not by the bypass list), else the first host's state."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor() as pool:
        got = list(pool.map(probe, _api_hosts()))
    return min(got, key=lambda g: g not in ("login_needed", "login_refused", "domain_login"))  # min: the first


def ask_china() -> bool:
    """China download servers on or off; the default is on in China (the region). False on Esc."""
    from harmonify import config, terminal
    from harmonify.messages import t

    on = terminal.menu(t("network.china_ask"), [t("term.no"), t("term.yes")], default=int(region_is_china()),
                       why=[t("network.china_why")], more=t("network.china_details"))
    if on is None:
        return False
    config.set_value("china_servers", "on" if on else "off")
    return True


def ask_proxy() -> bool:
    """Whether this computer needs a proxy (found one is the default); a proxy script harmonify can't read asks its
    address. A proxy asking for a login then asks it; one wanting a domain login says what to do. False on Esc."""
    from harmonify import config, terminal
    from harmonify.messages import Key, t

    p = proxy()
    if isinstance(p, Script):
        raw = terminal.text(t("network.script", url=p.url), esc_cancels=True)
        if raw is None:
            return False
    else:
        store = "network.store.windows" if sys.platform == "win32" else "network.store.system"
        yes = terminal.menu(t("network.proxy_need"), [t("term.no"), t("term.yes")], default=int(p is not None),
                            more=t("network.proxy_more") + "\n\n" + t("network.cert_store", store=Key(store)))
        if yes is None:
            return False
        raw = ""
        if yes:
            raw = terminal.text(t("network.proxy_ask"), default=p.url(login=False) if isinstance(p, Proxy) else "",
                                esc_cancels=True)
            if raw is None:
                return False
            if isinstance(p, Proxy) and raw.strip() == p.url(login=False):
                raw = ""  # Enter on the found proxy keeps following the system's, saves nothing
        elif p is not None:
            raw = "none"
    if raw.strip():
        config.set_value("proxy", raw)
        forget()
    p = proxy()
    if not isinstance(p, Proxy):
        return True
    match api_probe():
        case "login_needed" | "login_refused":
            ask_login(p)
        case "domain_login":
            terminal.note(t("network.domain_login", host=p.hostport()))
            terminal.note(t("network.domain_login.fix"))
    return True


def ask_login(p: Proxy | Script | None = None) -> None:
    """`harmonify config proxy_login`: the proxy's user name and password with hidden input, stored for this proxy
    (`proxy_login_for`), then a probe through it. Refused while there is no proxy address."""
    from harmonify import config, terminal
    from harmonify.messages import t
    from harmonify.system import secret_store

    p = proxy() if p is None else p
    if not isinstance(p, Proxy):
        raise config.ConfigError.keyed("network.login.no_proxy")
    terminal.require_terminal("config proxy_login")
    terminal.note(t("network.login_needed", host=p.hostport()))  # setup: drawn on the user name screen
    terminal.note(t("network.login_advice"))
    user = (terminal.secret(t("network.login_user")) or "").strip()
    password = terminal.secret(t("network.login_pwd")) or ""
    if not user:
        return
    # untied first: a failed second write never gives the old proxy half of the new login
    config.update(lambda data: data.pop("proxy_login_for", None))
    try:
        secret_store.put(USER, user)
        secret_store.put(PASSWORD, password)
    except secret_store.SecretStoreError as e:
        raise config.ConfigError(str(e)) from None
    config.update(lambda data: data.update(proxy_login_for=p.hostport()))
    forget()
    if api_probe() == "login_refused":
        terminal.note(t("network.login_refused", host=p.hostport()))
        terminal.note(t("network.login.fix"), keep=["harmonify config proxy_login"])
        return
    terminal.note(t("config.saved", label=t("config.label.proxy_login"), value=t("config.login.set", shown=p.shown())))


def reset_login() -> None:
    """`config reset proxy_login`: both password-store entries and `proxy_login_for`."""
    from harmonify import config
    from harmonify.system import secret_store

    try:
        secret_store.delete(USER)
        secret_store.delete(PASSWORD)
    except secret_store.SecretStoreError as e:
        raise config.ConfigError(str(e)) from None
    config.update(lambda data: data.pop("proxy_login_for", None))
    forget()


def ask_certificate() -> None:
    """Asked only when even the OS verifier rejects a download server's certificate: give the company root
    certificate's file, or skip (doctor keeps its line and fix)."""
    from harmonify import config, terminal
    from harmonify.messages import t

    while terminal.menu(t("network.cert_ask"), [t("network.cert_give"), t("network.cert_skip")], default=0) == 0:
        raw = terminal.text(t("config.ask_value", label=t("config.label.company_certificate"))) or ""
        try:
            config.set_value("company_certificate", terminal.answer_path(raw))  # a dropped file, decoded once
            return
        except config.ConfigError as e:
            terminal.note(terminal.error_text(e), err=True)  # on the menu asked again


def before_run(hosts: Collection[str], emulator: bool) -> list[str]:
    """The lines migrate prints before a run: one per repository host reached directly (`routes`), the emulator's
    missing bypass list for them, and doctor's "untrusted" download-servers line once, when it fails."""
    from harmonify.messages import t

    lines: list[str] = []
    direct = routes(hosts, lines)
    if emulator and direct:
        lines.append(t("network.emulator_direct", hosts=", ".join(direct)))
    states = probe_all(download_hosts())
    for host, got in states.items():
        if got == "untrusted":
            lines += [t("network.untrusted", host=host), t("network.untrusted.fix")]
            break
    return lines


def probe_all(hosts: Iterable[str]) -> dict[str, Reach]:
    """Each host's TLS probe, side by side."""
    hosts, got = tuple(hosts), {}
    threads = [threading.Thread(target=lambda h=h: got.__setitem__(h, probe(h, tls=True)), daemon=True)
               for h in hosts]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    return {h: got.get(h, "unreachable") for h in hosts}


if __name__ == "__main__":
    main()
