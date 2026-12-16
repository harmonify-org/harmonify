"""macOS: Seatbelt (sandbox-exec), as Claude Code, Codex and Chrome use it. Designed by category: everything is
allowed except what the box protects (private folders, other apps' settings, DENIED_SERVICES and every XPC service,
input devices, the account's shared memory). Writes only to the policy's folders and new entries of its own in
SHARED_TEMP. Paths are written resolved: Seatbelt checks resolved paths (/tmp is /private/tmp)."""

from __future__ import annotations

import functools
import hashlib
import os
import re
import shlex
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from harmonify.system.box import Availability, Policy, _walks, command_shell, denials, opened, private_paths, proxy

EXEC = "/usr/bin/sandbox-exec"
NETSTAT = "/usr/sbin/netstat"
NETTOP = "/usr/bin/nettop"
NETTOP_ROW = re.compile(r"(?:tcp|udp|quic)\d+ (\S+?)<->")  # a socket's row and its local address
MECHANISM = "Seatbelt"
# no box reads them: homes, other disks, every account's temp folders, and the system's logs (the unified log's
# store and its strings, the old logs, power history, crash and diagnostic reports)
HIDE = ("/Users", "/Volumes", "/private/var/folders", "/private/tmp", "/private/var/tmp", "/private/var/log",
        "/private/var/db/diagnostics", "/private/var/db/uuidtext", "/private/var/db/powerlog", "/Library/Logs")
TAG = denials.TAG
# macOS's services no box reaches, as name prefixes, by what a service could do for the box (the classes
# a denial's record counts them by), whether it is looked up by its global name or as an XPC service; every other
# global service is open, so a toolchain's helpers work without a list of them
SERVICES = {
    # fetch, send or resolve for the caller: data leaving the computer
    "network": ("com.apple.nsurlsession", "com.apple.nsurlstorage", "com.apple.cookied", "com.apple.cloudd",
                "com.apple.bird", "com.apple.CloudDocs", "com.apple.icloud", "com.apple.iCloud", "com.apple.cloudphotod",
                "com.apple.sharingd", "com.apple.imagent", "com.apple.identityservices", "com.apple.apsd",
                "com.apple.mobileassetd", "com.apple.softwareupdate", "com.apple.appstore", "com.apple.commerce",
                "com.apple.storeaccount", "com.apple.nehelper", "com.apple.networkextension", "com.apple.airport",
                "com.apple.wifi", "com.apple.bluetooth", "com.apple.locationd"),
    "dns": ("com.apple.mDNSResponder", "com.apple.dnssd"),
    # hold secrets: keychain, smart cards, authorization, accounts and sign-in, Kerberos
    "keychain": ("com.apple.SecurityServer", "com.apple.securityd", "com.apple.secd", "com.apple.security.",
                 "com.apple.ctkd", "com.apple.CryptoTokenKit", "com.apple.authd", "com.apple.accountsd", "com.apple.akd",
                 "com.apple.ak.", "com.apple.AppSSO", "com.apple.GSSCred", "com.apple.gssd", "com.apple.KerberosHelper"),
    # hold the user's data: Spotlight, file providers, contacts, calendars, photos, mail, browsing, activity
    "user data": ("com.apple.metadata.mds", "com.apple.FileProvider", "com.apple.fileprovider", "com.apple.contactsd",
                  "com.apple.AddressBook", "com.apple.CalendarAgent", "com.apple.calaccessd", "com.apple.remindd",
                  "com.apple.photo", "com.apple.mediaanalysisd", "com.apple.mail", "com.apple.Safari",
                  "com.apple.knowledge", "com.apple.biome", "com.apple.BiomeAgent",
                  "com.apple.FSEvents"),  # the names of files changed in folders the box can't read
    # act outside the box: other apps, opening things, launchd jobs and login items, the desktop and its input
    "outside": ("com.apple.coreservices.appleevents", "com.apple.coreservices.launchservicesd", "com.apple.lsd.modifydb",
                "com.apple.lsd.open", "com.apple.xpc.smd", "com.apple.backgroundtaskmanagement",
                "com.apple.windowserver", "com.apple.dock", "com.apple.screencapture", "com.apple.replayd",
                "com.apple.pasteboard", "com.apple.pboard", "com.apple.accessibility", "com.apple.axserver",
                "com.apple.universalaccess", "com.apple.hiservices", "com.apple.inputmethodkit", "com.apple.TextInput",
                "com.apple.audio", "com.apple.cmio", "com.apple.usernotifications", "com.apple.notificationcenterui",
                "com.apple.loginwindow",
                "com.apple.distributed_notifications"),  # messages to and from the user's apps, both ways
    # start programs for the caller outside the box: the Simulator ran one it was asked to, unsandboxed, that read and
    # wrote the user's files and reached the network; CoreDevice does on paired devices
    "devices": ("com.apple.CoreSimulator", "com.apple.CoreDevice"),
    # name and make the account's own temp and cache folders (confstr asks the first for the account's ID): without
    # them confstr and Foundation give the box its own (TMPDIR, and Caches in its home), and the account's stay
    # closed, so no tool fails on a folder it may not use (measured on macOS 26: membership's denial alone does it)
    "account folders": ("com.apple.system.opendirectoryd.membership", "com.apple.bsd.dirhelper"),
}
DENIED_SERVICES = tuple(n for names in SERVICES.values() for n in names)
INPUT = ("IOHIDLibUserClient", "IOHIDParamUserClient")  # IOKit's keyboard and mouse: input of the user's session
# the temp folders every account shares, which scripts and Apple's helpers write by name (actool's agent makes its
# folder in /tmp): no box can have its own, so it makes new entries there (_temp_rules)
SHARED_TEMP = ("/private/tmp", "/private/var/tmp")
XCRUN_DB = "xcrun_db"  # in the account's temp folder, and copied into a box's or a round's (seed_xcrun_db)
# a name written into a profile's expression as it is (dots escaped); a longer one, or another character, is quoted
NAME = re.compile(r"[A-Za-z0-9_.,+=@~ -]{1,200}")
EXPRESSION = 900  # characters in one: Seatbelt's reader refuses a string of 2,000 (measured on macOS 26)


def _q(p: Path | str) -> str:
    return '"' + os.path.realpath(p).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _paths(paths: Iterable[Path | str]) -> str:
    return " ".join(f"(subpath {_q(p)})" for p in paths)


def _host_ports(protos: tuple[str, ...] = ("tcp", "udp")) -> list[int]:
    """Every TCP port this computer listens on and every UDP port bound now, any user's: what a build box's loopback
    must not reach (a local proxy or DNS server would be a way out). Both netstat and nettop: macOS 27 hands netstat no
    socket when a program Apple didn't sign started it (measured). OSError when they can't be listed, or neither shows a
    socket: the box doesn't start rather than open them."""
    ports: set[int] = set()
    for proto in protos:
        try:
            out = subprocess.run([NETSTAT, "-an", "-p", proto], stdin=subprocess.DEVNULL, capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=30, check=True).stdout
        except (OSError, subprocess.SubprocessError) as e:
            raise OSError(f"this Mac's listening ports can't be listed: {e}") from e
        try:  # one sample, no names, its rows as they are: "tcp4 127.0.0.1:8021<->*:*,Listen," ("tcp6 ::1.8021")
            top = subprocess.run([NETTOP, "-L", "1", "-n", "-x", "-m", proto, "-J", "state"],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            top = ""
        rows = [f for f in (line.split() for line in out.splitlines()) if len(f) >= 4 and f[0].startswith(proto)]
        found = [(m.group(1), x) for x in top.splitlines() if (m := NETTOP_ROW.match(x))]
        if not rows and not found:
            raise OSError(f"this Mac's listening ports can't be listed: netstat and nettop show no {proto} socket")
        local = [f[3].rpartition(".")[2] for f in rows if proto == "udp" or f[-1] == "LISTEN"]
        local += [re.split(r"[:.]", a)[-1] for a, x in found if proto == "udp" or ",Listen," in x]
        ports |= {int(p) for p in local if p.isdigit()}
    return sorted(ports)


def _phone_ports(env: Mapping[str, str]) -> set[int]:
    """The ports of the phones' debug servers (devices.servers: hdc's and adb's, by default and as their variables
    name them, here or in the box's environment). Such a server pushes and pulls files and forwards ports, to this
    computer and the phone (hdc fport, adb reverse): fixed rules, so one that starts after the box stays out too."""
    from harmonify.devices import servers

    named = (e.get(n, "") for e in (os.environ, env) for n in servers.PORTS)
    return {*servers.PORTS.values(), *(int(v) for v in named if v.isascii() and v.isdigit() and 0 < int(v) < 65536)}


def _s(p: str) -> str:
    """`p` as a profile's string, as it is: never resolved (a link planted in /tmp names itself, not its target)."""
    return '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _re(text: str) -> str:
    """`text` (NAME's characters, and /) matched as it is in a profile's expression."""
    return re.sub(r"[.+]", r"\\\g<0>", text)


def _temp_rules(say: str, mine: Iterable[str] = ()) -> list[str]:
    """A box's own new entries in SHARED_TEMP, where no box can have its own folder: what was there when it started
    stays unreadable and unwritable, the folder can't be listed, and no symbolic or hard link is made outside `mine`, so
    nothing the box leaves can lead a later reader elsewhere. Names in expressions: 200 of them cost a box's start 12 ms
    (40 ms as subpaths)."""
    out: list[str] = []
    for f in SHARED_TEMP:
        try:
            names = os.listdir(f)
        except OSError:
            continue
        own = " ".join(f"(require-not (subpath {_s(p)}))" for p in mine if p.startswith(f + "/"))
        out += [f"(allow file-read* file-write* (subpath {_s(f)}))",
                f"(deny file-read-data file-write* (literal {_s(f)}) {say})",
                f"(deny file-write-create (require-all (subpath {_s(f)}) (vnode-type SYMLINK) {own}) {say})",
                f"(deny file-link (require-all (subpath {_s(f)}) {own}) {say})"]
        plain = [_re(n) for n in names if NAME.fullmatch(n)] if re.fullmatch(r"[A-Za-z0-9_/.-]+", f) else []
        found = [f"(subpath {_s(os.path.join(f, n))})" for n in names if not (plain and NAME.fullmatch(n))]
        head, chunk = f'(regex #"^{_re(f)}/(', []
        for n in plain:
            if chunk and len(head) + sum(map(len, chunk)) + len(chunk) + len(n) > EXPRESSION:
                found.append(head + "|".join(chunk) + ')(/|$)")')
                chunk = []
            chunk.append(n)
        found += [head + "|".join(chunk) + ')(/|$)")'] if chunk else []
        if found:
            out.append(f"(deny file-read* file-write* {' '.join(found)} {say})")
    return out


def expected(op: str, target: str, fetch: bool) -> str:
    """The class of a denial every toolchain gets by design (a record counts it only), or "" for one it keeps in full:
    settings (cfprefsd, the real home's), the closed services by SERVICES' class (DNS only in a box that fetches) and
    the other XPC services, DNS's socket likewise, the system's own (dtrace, fsctl, NVRAM, launchd jobs), other
    processes, input devices, a listing of a shared temp folder, a write of shared memory."""
    if op.startswith("user-preference") or target.endswith("/.CFUserTextEncoding") or "/Library/Preferences/" in target:
        return "settings"
    if op == "mach-lookup":  # an XPC service's target ends " (xpc)"
        kind = next((k for k, names in SERVICES.items() if target.startswith(names)),
                    "xpc services" if target.endswith(" (xpc)") else "")
        return "" if kind == "dns" and not fetch else kind
    if op == "network-outbound" and target == "/private/var/run/mDNSResponder":
        return "dns" if fetch else ""
    if target == "/dev/dtracehelper" or op.startswith(("system-", "nvram", "job-creation")):
        return "system"
    if op.startswith(("process-info", "signal")):
        return "other processes"
    if op.startswith("iokit"):
        return "input"
    if op == "file-read-data" and target in SHARED_TEMP:
        return "shared temp listing"
    if op.startswith("ipc-posix-shm-write"):
        return "shared memory"
    return ""


def profile(policy: Policy, port: int | None = None, tag: str = TAG, temp: bool = True,
            listening: Iterable[int] | None = None) -> str:
    """The Seatbelt profile of `policy`: whole categories allowed, then what the box protects denied. `temp`: its own
    entries in SHARED_TEMP, for a box started once. Each folder the AI could swap for a link is written by the real path
    box.opened opened there, never looked up again: Seatbelt matches the real path a command reaches, so a link put
    there later leads nowhere this profile allows."""
    walked = opened(policy)
    real = {str(e): (walked[str(e)] or (0, 0, os.path.join(os.path.realpath(start), *names)))[2]
            for e, start, names in _walks(policy)}

    def where(p: Path | str) -> str:
        return real.get(os.path.abspath(p)) or os.path.realpath(p)

    say = f'(with message "{tag}")'
    lines = [
        "(version 1)",
        f"(deny default {say})",
        # programs, their processes and the system's information: whole categories
        "(allow process-exec* process-fork)",
        "(allow signal (target same-sandbox))",
        "(allow process-info* (target same-sandbox))",
        # its own processes' priority (zsh lowers a background job's: BG_NICE); another's stays refused (measured)
        "(allow system-sched (target same-sandbox))",
        "(allow sysctl-read)",
        "(allow pseudo-tty file-ioctl file-map-executable dynamic-code-generation system-socket)",
        "(allow ipc-posix* ipc-sysv*)",
        # the account's shared memory is read (the system publishes its state there), never made or written: a segment
        # is every program's of this account, so Xcode's helpers find each other through one, and the user's own
        # build used a box's; a box's own registry of them is allowed below
        f"(deny ipc-posix-shm-write-create ipc-posix-shm-write-data ipc-posix-shm-write-unlink {say})",
        "(allow iokit-open iokit-get-properties)",
        "(deny iokit-open " + " ".join(f'(iokit-user-client-class "{c}")' for c in INPUT) + f" {say})",
        # every global service but the protected ones, by either name (an XPC service's look-up never matches a
        # global name), and no XPC service: launchd starts one outside the box for whoever asks, so what it does is
        # out of the box's reach (settings through cfprefsd stay denied: user-preference-*, the real home's)
        "(allow mach-lookup)",
        f'(deny mach-lookup (xpc-service-name-regex #".") {say})',
        "(deny mach-lookup " + " ".join(f'(global-name-prefix "{n}") (xpc-service-name-prefix "{n}")'
                                        for n in DENIED_SERVICES) + f" {say})",
        "(allow file-read*)",
        # a look-up by name anywhere (realpath, a folder's existence): an operation's own rule beats a later rule
        # of its whole class, so it holds in the folders denied below; their contents and listings stay denied
        "(allow file-read-metadata)",
        '(allow file-write-data (literal "/dev/null") (literal "/dev/tty") (literal "/dev/dtracehelper"))',
        # a process's own descriptors by name (<(…), >(…), /dev/stdout, /dev/stderr): opening /dev/fd/N copies
        # descriptor N, never with more access than it has (the kernel refuses a wider mode), so nothing new is reached
        '(allow file-read* file-write-data (literal "/dev/fd") (regex #"^/dev/fd/[0-9]+$"))',
    ]
    # the protected folders, and a home outside /Users too; then the temp folders every account shares; then
    # harmonify's own folders wherever they are (box.private_paths) and each of the policy's, parents first (the later
    # rule wins): a folder inside another keeps its own, whichever list names it (a read-only Gradle distribution
    # inside the writable Gradle home; the policy's folders inside a hidden one or a temp folder)
    lines += [f"(deny file-read* {_paths([p])} {say})" for p in (*HIDE, os.path.expanduser("~"))]
    lines += _temp_rules(say, [where(p) for p in policy.rw]) if temp else []
    rules = [(p, "deny file-read*") for p in private_paths(policy)]
    rules += [(p, "allow file-read*") for p in policy.ro] + [(p, "deny file-write*") for p in policy.ro]
    rules += [(p, "allow file-read* file-write*") for p in policy.rw]
    rules += [(p, "deny file-write*") for p in policy.ro_inside_rw]
    rules += [(p, "deny file-read* file-write*") for p in policy.hidden]
    lines += [f"({what} (subpath {_s(where(p))}){' ' + say if what.startswith('deny') else ''})"
              for p, what in sorted(rules, key=lambda r: where(r[0]).count("/"))]
    if policy.rw:  # Unix sockets in the box's own folders (a build's servers and their clients)
        socks = " ".join(f"(subpath {_s(where(p))})" for p in policy.rw)
        lines += [f"(allow network-bind network-inbound (local unix-socket {socks}))",
                  f"(allow network-outbound (remote unix-socket {socks}))"]
    if policy.loopback:  # Seatbelt can't tell whose listener a port is: every one this computer has now stays out,
        # and the phones' debug servers whenever they start. The allow goes by the local address: macOS 26 ignores most
        # port denies under a remote localhost:* allow (measured: 3 of 40 held), and a deny and an allow of one port
        # don't mix (so the proxy's isn't denied)
        lines += ['(allow network-bind network-inbound (local ip "localhost:*"))',
                  '(allow network-outbound (local ip "localhost:*"))',
                  *(f'(deny network-outbound (remote ip "localhost:{p}") {say})'
                    for p in sorted({*(_host_ports() if listening is None else listening), *_phone_ports(policy.env)})
                    if p != port)]
    if port is not None:
        lines.append(f'(allow network-outbound (remote ip "localhost:{port}"))')
    if not policy.loopback:  # its own registry of Xcode's helpers: the one segment it makes and writes (_env names it)
        lines.append("(allow ipc-posix-shm-write-create ipc-posix-shm-write-data ipc-posix-shm-write-unlink "
                     f'(ipc-posix-name "{ib_registry(policy)}"))')
    return "\n".join(lines) + "\n"


def launch_line(policy: Policy, profile_path: Path) -> str:
    """The launcher script's command (launcher.script): sandbox-exec with this box's profile (written to
    `profile_path`, beside the script) running "$1" (Claude Code's invocation) in "$shell" (command_shell), in
    "$here", with the box's environment only."""
    from harmonify.system import files

    if policy.net != "none" or policy.loopback:  # an AI session's commands: no network, no loopback, ever
        raise ValueError("a command box reaches no network")
    tag = f"{TAG}-{os.getpid()}-{profile_path.stem}"  # the run's reader records its denials under its name
    files.replace_beneath(profile_path.parent, Path(profile_path.name), profile(policy, tag=tag, temp=False).encode(),
                          0o600)
    env = " ".join(shlex.quote(f"{k}={v}") for k, v in _env(policy).items())
    shell = " ".join(shlex.quote(x) for x in command_shell(policy))  # the agent's line when the box refuses
    return f'cd "$here" && exec /usr/bin/env -i {env} {EXEC} -f {shlex.quote(str(profile_path))} {shell} "$shell" "$1"'


@functools.cache
def available() -> Availability:
    if not os.access(EXEC, os.X_OK):
        return Availability(False, MECHANISM, f"{EXEC} isn't on this Mac", "")
    try:
        r = subprocess.run([EXEC, "-p", profile(Policy()), "/usr/bin/true"], env={}, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return Availability(False, MECHANISM, f"sandbox-exec couldn't start: {e}", "")
    if r.returncode == 0:
        return Availability(True, MECHANISM)
    said = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1][:300]
    return Availability(False, MECHANISM, f"sandbox-exec can't make its sandbox here: {said}", "")


def ib_registry(policy: Policy) -> str:
    """The name of a box's own registry of Xcode's ibtoold helpers. In the account's default one the user's own builds
    used a box's helper and failed; with none, every actool call starts its own helper (about 1.2 s each, measured).
    Named by the box's rights, so only a box with the same rights reuses a helper. Not for a loopback box: its rights
    change with each start, and Xcode isn't run there."""
    rights = [sorted(os.path.realpath(p) for p in getattr(policy, f)) for f in ("ro", "rw", "ro_inside_rw", "hidden")]
    return "hmfyib" + hashlib.sha256(repr([*rights, policy.net, sorted(policy.hosts)]).encode()).hexdigest()[:20]


def seed_temp(policy: Policy) -> None:
    """seed_xcrun_db into the box's temp folder (TMPDIR), when one of its writable folders holds it: in a box xcrun
    keeps its list in TMPDIR, and builds it by running xcodebuild (2.6–3.1 s, measured)."""
    tmp = os.path.abspath(policy.env.get("TMPDIR") or "/")
    root = next((Path(p) for p in policy.rw if Path(tmp).is_relative_to(os.path.abspath(p))), None)
    if root is not None:
        seed_xcrun_db(root, os.path.relpath(tmp, os.path.abspath(root)))


def seed_xcrun_db(root: Path, relative_temp: str | os.PathLike[str]) -> None:
    """A copy of this account's xcrun_db (xcrun's list of where each developer tool is) in `relative_temp` under
    `root` when it has none, for every route whose temp folder is new each time (harmonify's boxes, Codex's rounds,
    which point xcrun there). A copy only: never through a link on the way or at the file, never over a file there
    (O_EXCL), never back into the account's."""
    from harmonify.system import files

    try:
        if not (account := os.confstr(65537)):  # _CS_DARWIN_USER_TEMP_DIR, as macrun's
            return
        data = Path(account, XCRUN_DB).read_bytes()
        fd = files.open_beneath(root, Path(relative_temp, XCRUN_DB), os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except OSError:  # the account has none yet, the temp folder isn't there, or it holds one already
        pass


def _env(policy: Policy) -> dict[str, str]:
    """The box's environment: HOME is also the home of Apple's frameworks and of clang's and Swift's module caches,
    which would otherwise go to the account's cache folder (unboxed compilers load what is there). With loopback, Java
    uses its IPv4 stack: it binds 127.0.0.1 as ::ffff:127.0.0.1, which Seatbelt's localhost doesn't match (measured)."""
    env = dict(policy.env)
    if "HOME" in env:
        cache = os.path.join(env["HOME"], "Library/Caches/ModuleCache")
        env = {"CLANG_MODULE_CACHE_PATH": cache, "SWIFTPM_MODULECACHE_OVERRIDE": cache} | env
        env["CFFIXED_USER_HOME"] = env["HOME"]
        # CFPreferences reads settings files itself, not through cfprefsd, which serves the account's settings and so
        # is denied every read, uncached (xcodebuild: 5,800 per warm build, 0.4 s, measured). The files go by the box's
        # file rules, so the box reads only what it could read anyway
        env["__CFPREFERENCES_AVOID_DAEMON"] = "1"
    if policy.loopback:
        env["JAVA_TOOL_OPTIONS"] = f"{env.get('JAVA_TOOL_OPTIONS', '')} -Djava.net.preferIPv4Stack=true".strip()
    else:
        env["IBCLIServerForcedRegistryName"] = ib_registry(policy)
    return env


def environment(policy: Policy, port: int = 0) -> dict[str, str]:
    """The box's whole environment, and in a fetch box its proxy (`port`), uppercase only (see linux.environment)."""
    url = f"http://127.0.0.1:{port}"
    return _env(policy) | ({"HTTPS_PROXY": url, "HTTP_PROXY": url} if policy.net == "fetch" else {})


def later_listeners(before: set[int]) -> list[str]:
    """The TCP listeners this computer has now that it didn't have in `before` (a loopback box's start), as "port
    (program)": a box could reach them (Seatbelt can't tell whose a port is), so its record names them. Another
    account's program shows as such (lsof sees this account's only)."""
    found = sorted(set(_host_ports(("tcp",))) - before)
    if not found:
        return []
    r = subprocess.run(["/usr/sbin/lsof", "-nP", "-iTCP:" + ",".join(map(str, found)), "-sTCP:LISTEN", "-Fcn"],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=30)  # one lsof for them all: a process's "c" line, then an "n" line per socket
    names: dict[str, set[str]] = {}
    program = ""
    for x in r.stdout.splitlines():
        if x.startswith("c"):
            program = x[1:]
        elif x.startswith("n"):
            names.setdefault(x.rpartition(":")[2], set()).add(program)
    return [f"{port} ({', '.join(sorted(names.get(str(port), ()))) or 'another account'})" for port in found]


def popen(policy: Policy, argv: list[str], *, start: Any = subprocess.Popen, **kw: Any) -> subprocess.Popen:
    tag = denials.tag()  # its denials' records (denials.ended)
    # this computer's listeners, listed once: the profile keeps them out, and the record names what opens later
    before = set(_host_ports(("tcp",))) if policy.loopback else None
    listening = {*before, *_host_ports(("udp",))} if before is not None else None
    if policy.net != "fetch":
        p = start([EXEC, "-p", profile(policy, tag=tag, listening=listening), *argv], env=_env(policy), cwd=policy.cwd,
                  **kw)
        p.box_tag, p.box_listeners = tag, before
        return p
    server = proxy.Server(policy.hosts).start()
    env = environment(policy, int(server.address))
    try:
        p = start([EXEC, "-p", profile(policy, int(server.address), tag=tag, listening=listening), *argv], env=env,
                  cwd=policy.cwd, **kw)
    except BaseException:
        server.close()
        raise
    p.box_proxy, p.box_tag, p.box_listeners = server, tag, before  # type: ignore[attr-defined]
    proxy.after_exit(p, server.close)
    return p
