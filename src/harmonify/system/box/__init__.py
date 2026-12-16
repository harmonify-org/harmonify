"""The operating system's sandbox for everything an AI agent runs and every build of code it wrote: bubblewrap on
Linux, Seatbelt on macOS, an AppContainer on Windows. A box sees only its Policy's folders, network and environment.
There is no unsandboxed fallback: when `available()` says no, harmonify doesn't run the agent or the build."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Net = Literal["none", "fetch"]
# The only ways a box's environment differs from the unboxed one ("main") the same tool gets, by class. Every other
# name keeps main's value: a route starts from main's environment (like_main), and tests/box_env.py holds every
# route's box to this list. "secrets": every secret-looking name, removed unless the route's own tool needs it.
DIFFERENCES = {
    "temp": ("TMPDIR", "TMP", "TEMP", "TMPPREFIX", "CLAUDE_CODE_TMPDIR"),  # the box's own temp folder
    "proxy": ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY"),  # never the user's; a fetch box gets harmonify's
    "home": ("HOME", "CFFIXED_USER_HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH",
             "ZDOTDIR",  # private home and shell startup files, and the caches macOS's box puts in it
             "CLANG_MODULE_CACHE_PATH", "SWIFTPM_MODULECACHE_OVERRIDE",
             "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"),  # a build's git: the home's settings and the system's left out

    # what a box's mechanism adds so tools work in it: Java's temp folder and IPv4 loopback, settings read from files,
    # Xcode's own helper registry, the downloadable toolchains Xcode can't look up from inside; Codex's private
    # xcrun cache and explicit SDK when bypassing Apple's shims; pinned round values and Windows argument/UTF-8 setup.
    "box": ("JAVA_TOOL_OPTIONS", "__CFPREFERENCES_AVOID_DAEMON", "IBCLIServerForcedRegistryName",
            "EXTERNAL_TOOLCHAINS_DIR", "TOOLCHAINS", "xcrun_db", "SDKROOT", "HARMONIFY_CONFIG_DIR", "HARMONIFY_AGENT",
            "MSYS_NO_PATHCONV", "MSYS2_ARG_CONV_EXCL", "PYTHONUTF8",
            "NODE_OPTIONS",  # Windows Node's shared native-realpath/pipe bridge, appended to the user's options.
            # the box's own shell is one level more (SHLVL); macOS's CoreFoundation writes its text encoding into each
            # process's environment itself, the same encoding in another number format (0x1F8:0:0, 0x1F8:0x0:0x0)
            "SHLVL", "__CF_USER_TEXT_ENCODING",
            # Windows: what its programs need (Winsock, the crypto API) where a route names none, and the drive letters
            # its box gives a build's folders, for node (box.seen). And one difference by value, not name: a Windows
            # box's PATH has no MSYS or Cygwin folder (without_msys: none of their programs can start in one)
            "SYSTEMROOT", "WINDIR", "HARMONIFY_DRIVES"),
    "secrets": (),
}
_DIFFERENT = {n.upper(): kind for kind, names in DIFFERENCES.items() for n in names}


@dataclass(frozen=True)
class Policy:
    """What one box may do. Paths are absolute; one that doesn't exist is left out (never made)."""
    ro: tuple[Path, ...] = ()  # read only
    rw: tuple[Path, ...] = ()  # read and write
    ro_inside_rw: tuple[Path, ...] = ()  # read only again inside a writable one (a mailbox's replies/)
    hidden: tuple[Path, ...] = ()  # neither read nor write, inside any of the above (build-fix's withheld files)
    net: Net = "none"  # "fetch": only through harmonify's proxy, to `hosts`
    hosts: tuple[str, ...] = ()  # exact host names, for "fetch" only
    # its own processes reach each other over loopback (Gradle's daemon and workers); this computer's listeners never
    loopback: bool = False
    env: dict[str, str] = field(default_factory=dict)  # the box's whole environment
    cwd: Path = Path("/")
    data: Path | None = None  # trusted shared state for the round, independent of project-selected path names


@dataclass(frozen=True)
class Availability:
    ok: bool
    mechanism: str  # "bubblewrap", "Seatbelt", "AppContainer"
    why: str = ""  # why it can't start, "" when ok
    fix: str = ""  # the exact commands or steps that make it start, "" when ok or none is known


def own_temp(folder: Path, env: dict[str, str]) -> dict[str, str]:
    """`env` with every temporary file in `folder` (made here), which the box must be able to write: TMPDIR, TMP and
    TEMP for most programs, java.io.tmpdir for every JVM (macOS's Java ignores TMPDIR; quoted, as JDK 9 and later
    read JAVA_TOOL_OPTIONS). The computer's own temp folder is hidden in a box."""
    folder.mkdir(parents=True, exist_ok=True)
    java = " ".join(x for x in (env.get("JAVA_TOOL_OPTIONS", ""), f'"-Djava.io.tmpdir={folder}"') if x)
    return env | {"TMPDIR": str(folder), "TMP": str(folder), "TEMP": str(folder), "JAVA_TOOL_OPTIONS": java}


HOME_VARS = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "HOMEDRIVE", "HOMEPATH")
MSYS_DLLS = ("msys-2.0.dll", "cygwin1.dll")


def _msys(folder: str) -> bool:
    return any(os.path.isfile(os.path.join(folder, d)) for d in MSYS_DLLS)


def without_msys(path: str) -> str:
    """`path`, a PATH value, without its MSYS and Cygwin folders (one holding msys-2.0.dll or cygwin1.dll, or whose
    usr\\bin does). None of their programs can start in an AppContainer: the runtime makes its objects in Windows'
    global namespace, which an AppContainer may not (0xC0000142, measured). Git's bin\\ (its bash.exe starts usr\\bin's)
    gives way to its cmd\\, whose git.exe is the same launcher, so the same git is still found first."""
    out = []
    for p in path.split(os.pathsep):
        f = p.strip('"')
        up = os.path.join(f, os.pardir)
        if f and os.path.basename(os.path.normpath(f)).lower() != "cmd" and _msys(os.path.join(up, "usr", "bin")):
            git = os.path.normpath(os.path.join(up, "cmd"))
            if os.path.isfile(os.path.join(git, "git.exe")):
                out.append(git)
        elif not (f and (_msys(f) or _msys(os.path.join(f, "usr", "bin")))):
            out.append(p)
    return os.pathsep.join(out)


def own_home(folder: Path, env: dict[str, str]) -> dict[str, str]:
    """`env` with a home of the box's own in `folder` (made here): a tool that keeps its settings and caches under the
    home works as it does outside, while the real home stays out of the box. On Windows also
    USERPROFILE and its AppData folders; HOMEDRIVE and HOMEPATH, which name the real one, are left out."""
    home = {"HOME": folder}
    if sys.platform == "win32":
        home |= {"USERPROFILE": folder, "APPDATA": folder / "AppData" / "Roaming",
                 "LOCALAPPDATA": folder / "AppData" / "Local"}
    for p in home.values():
        p.mkdir(parents=True, exist_ok=True)
    return {k: v for k, v in env.items() if k.upper() not in HOME_VARS} | {k: str(p) for k, p in home.items()}


def difference(name: str) -> str:
    """The class (DIFFERENCES) by which a box's environment may differ from main's at `name`, "" for none."""
    from harmonify.android.withhold import secret_name

    return _DIFFERENT.get(name.upper()) or ("secrets" if secret_name(name) else "")


def like_main(main: dict[str, str], own: dict[str, str], keep_secrets: bool = False) -> dict[str, str]:
    """The unboxed environment a tool gets (`main`), as its box gets it: the user's proxies and (unless `keep_secrets`:
    a build's repository logins) every secret-looking name removed, the box's `own` values over the rest."""
    drop = ("proxy",) if keep_secrets else ("proxy", "secrets")
    return {k: v for k, v in main.items() if difference(k) not in drop} | own


def environment(policy: Policy) -> dict[str, str]:
    """The whole environment a command in a box of `policy` starts with, as this OS's box sets it: the policy's, and
    what the mechanism adds. NotImplementedError where this OS's box doesn't say yet."""
    mod = _os()
    if not hasattr(mod, "environment"):
        raise NotImplementedError(f"{mod.__name__}.environment")
    return mod.environment(policy)


def _os() -> Any:
    if sys.platform == "win32":
        from harmonify.system.box import windows as mod
    elif sys.platform == "darwin":
        from harmonify.system.box import macos as mod
    else:
        from harmonify.system.box import linux as mod
    return mod


def links_blocked() -> bool:
    """Whether this sign-in can't follow the folder links HarmonyOS builds make (Windows' RedirectionGuard: its SSH
    server's sign-ins, windows.links_blocked); never elsewhere."""
    if sys.platform != "win32":
        return False
    from harmonify.system.box import windows

    return windows.links_blocked()


def available(ai: str = "") -> Availability:
    """Whether this computer's box can start, proved by starting one, for the commands of the AI tool `ai` ("" for
    harmonify's own box only). On Linux, Claude Code's own sandbox needs socat beside bubblewrap, else every round
    stops at its first command."""
    try:
        got = _os().available()
    except NotImplementedError as e:
        return Availability(False, "AppContainer", f"harmonify's Windows sandbox isn't in this version yet ({e})",
                            "update harmonify")
    if sys.platform == "win32" and ai and got.ok:  # an AI's commands at Low need a window station of their own
        from harmonify.system.box import windows

        if windows.claude_box()[0] == windows.LOW:
            try:
                windows.low_desktop()
            except OSError as e:
                from harmonify.messages import t

                if windows.NO_DESKTOP in str(e):
                    return Availability(False, windows.LOW, t("box.no_desktop"), t("box.no_desktop_fix"))
                return Availability(False, windows.LOW, f"harmonify's sandbox couldn't start: {e}")
    if sys.platform == "linux" and ai == "claude" and shutil.which("socat") is None:
        from harmonify.system.box import linux

        why = "socat isn't installed (Claude Code's sandbox needs it beside bubblewrap)"
        return Availability(False, got.mechanism, f"{got.why}; {why}" if got.why else why,
                            "; ".join(f for f in (got.fix, linux.SOCAT) if f))
    return got


class LinkedFolder(OSError):
    """A box's folder is, or is reached through, a link where the AI can write (linked, opened): refused."""


LINKED = ("{} is a link (or junction) in a folder the AI can write; harmonify's sandbox follows no such link: "
          "remove it")


def _walks(policy: Policy) -> list[tuple[Path, Path, tuple[str, ...]]]:
    """Each ro, rw and ro_inside_rw entry a link the AI made could lead elsewhere, as (the entry, the folder to open
    following links, the names below it to open following none): one inside a migration's own folders, or at or below a
    folder this box writes. Other entries are ones nothing the AI runs writes. A link above where a walk starts stays
    fine (macOS's /var and /tmp, a migrations folder on another disk)."""
    from harmonify.migration import layout

    tops = [Path(os.path.abspath(r)) for r in policy.rw]
    out = []
    for e in dict.fromkeys(Path(os.path.abspath(p)) for p in (*policy.ro, *policy.rw, *policy.ro_inside_rw)):
        if layout.DATA in e.parts[2:]:
            start = Path(*e.parts[:e.parts.index(layout.DATA, 2)])
        elif under := [t for t in tops if e.is_relative_to(t)]:
            start = min(under, key=lambda t: len(t.parts)).parent
        else:
            continue
        out.append((e, start, e.relative_to(start).parts))
    return out


def linked(policy: Policy) -> str:
    """The first link (a symlink, a Windows junction) on the way of an entry _walks names, where the AI could have
    swapped a folder for a link to anywhere, which Linux's binds and Seatbelt's rules would follow: "" when none.
    A check only: a box's start opens what it shows (opened), so a link put there after this changes nothing."""
    from harmonify.system import files

    for _, start, names in _walks(policy):
        p = start
        for n in names:
            p = p / n
            if files.is_link(p):
                return str(p)
    return ""


def opened(policy: Policy) -> dict[str, tuple[int, int, str] | None]:
    """POSIX: each entry _walks names, opened one name at a time with no link followed, as (device, inode, its real
    path then), or None where it isn't there; LinkedFolder when a name on the way is a link. A box shows these, never
    what a later look-up by name finds (Linux checks its mounts against them, macOS's profile names these real paths),
    so a link swapped in after the check leads nowhere the box allows."""
    import errno
    import stat

    flags = getattr(os, "O_PATH", os.O_RDONLY | os.O_NONBLOCK) | os.O_NOFOLLOW | os.O_CLOEXEC
    got: dict[str, tuple[int, int, str] | None] = {}
    for entry, start, names in _walks(policy):
        try:
            fd = os.open(start, (flags & ~os.O_NOFOLLOW) | os.O_DIRECTORY)
        except (FileNotFoundError, NotADirectoryError):
            got[str(entry)] = None
            continue
        p = start
        try:
            for n in names:
                p = p / n
                nxt = os.open(n, flags, dir_fd=fd)
                os.close(fd)
                fd = nxt
                if stat.S_ISLNK(os.fstat(fd).st_mode):  # Linux's O_PATH opens the link itself
                    raise OSError(errno.ELOOP, "a link")
            st = os.fstat(fd)
            got[str(entry)] = (st.st_dev, st.st_ino, _path_of(fd))
        except (FileNotFoundError, NotADirectoryError):
            got[str(entry)] = None
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise LinkedFolder(LINKED.format(p)) from None
            raise
        finally:
            os.close(fd)
    return got


def _path_of(fd: int) -> str:
    """Where the file or folder open as `fd` is now: its real path."""
    if sys.platform == "darwin":
        import fcntl

        return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0")[0])
    return os.readlink(f"/proc/self/fd/{fd}")


def made(policy: Policy) -> Policy:
    """`policy`, each writable folder it names made now where missing: Linux binds, Windows' access lists and the
    round's launcher name only what exists, so a folder made later would stay unwritable. A folder reached through a
    link the AI could have made refuses the box (LinkedFolder): the text names the link, never where it leads."""
    from harmonify.system import files

    if link := linked(policy):
        raise LinkedFolder(LINKED.format(link))
    for p in policy.rw:
        if not os.path.lexists(p):
            top = Path(p).parent
            while not os.path.lexists(top):
                top = top.parent
            files.make_beneath(top, Path(p).relative_to(top))
    if sys.platform in ("linux", "darwin"):  # the toolchains every box reads; Windows' box grants them (windows.grant)
        found = toolchains()
        mine = [Path(os.path.realpath(p)) for p in policy.rw]  # the box's own folders: its own, credential or not
        policy = dataclasses.replace(policy, ro=tuple(dict.fromkeys((*policy.ro, *found.ro))), hidden=tuple(
            dict.fromkeys((*policy.hidden, *(h for h in found.hidden
                                             if not any(Path(os.path.realpath(h)).is_relative_to(r) for r in mine))))))
    if sys.platform == "darwin":
        _os().seed_temp(policy)
    return policy


def popen(policy: Policy, argv: list[str], **kw: Any) -> subprocess.Popen:
    """`argv` started in a box of `policy`. `kw` goes to subprocess.Popen (stdin, stdout, stderr, pass_fds...), except
    `env` and `cwd`, which only the policy sets. `start`: what starts the box's own command line instead of
    subprocess.Popen (a run's unit: processes.Run.start bound to its name). A "fetch" box's proxy ends with it."""
    if "env" in kw or "cwd" in kw:
        raise TypeError("a box takes its environment and folder from its policy only")
    if policy.net == "fetch" and not policy.hosts:
        raise ValueError("a fetch box names the hosts it may reach")
    policy = made(policy)
    if sys.platform != "darwin":
        return _os().popen(policy, argv, **kw)
    policy, short = short_temp(policy)
    try:
        p = _os().popen(policy, argv, **kw)
    except BaseException:
        _drop_short(short)
        raise
    if short is not None:
        from harmonify.system.box import proxy

        proxy.after_exit(p, lambda: _drop_short(short))
    return p


SOCKET_ROOM = 40  # what a tool adds below TMPDIR for a Unix socket (Python's multiprocessing: /pymp-<8>/listener-<8>)
SOCKET_PATH = 104  # macOS's limit for a Unix socket's path (sockaddr_un.sun_path)
SHORT_NAME = len("/hmfy-12345678/t")  # what short_temp adds below short_root(): mkdtemp's folder and the link


def short_temp(policy: Policy) -> tuple[Policy, Path | None]:
    """`policy` with a short name for its temp folder when a Unix socket there wouldn't fit macOS's 104 bytes: a private
    folder in short_root() holding a link to it, and that folder (None: none needed). Seatbelt checks the path a link
    leads to, so the box's rules stay as they are (measured). Never under /private: Xcode's icon renderer names such a
    folder without /private and can't find its own files there."""
    import tempfile

    tmp = policy.env.get("TMPDIR", "")
    if len(tmp) + SOCKET_ROOM <= SOCKET_PATH or not any(Path(tmp).is_relative_to(p) for p in policy.rw):
        return policy, None
    root = short_root()
    if root.is_symlink():
        raise OSError(f"{root} is a link")
    for old in root.glob("hmfy-*"):
        try:
            if (old.lstat().st_uid == os.getuid() and old.is_dir() and not old.is_symlink()
                    and (old / "t").is_symlink() and not (old / "t").exists()):
                _drop_short(old)
        except OSError:
            pass
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    short = Path(tempfile.mkdtemp(prefix="hmfy-", dir=root))
    try:
        (short / "t").symlink_to(tmp)
    except OSError:
        _drop_short(short)
        raise
    env = {k: str(short / "t") if v == tmp else v for k, v in policy.env.items()}  # TMPDIR, and TMP or TEMP with it
    return dataclasses.replace(policy, env=env), short


def short_root() -> Path:
    """The settings folder's tmp, unless it is under /private or too long for a socket below it: then /private/tmp."""
    from harmonify import config

    root = config.config_path() / "tmp"
    if root.resolve().is_relative_to("/private") or len(os.fsencode(root)) + SHORT_NAME + SOCKET_ROOM > SOCKET_PATH:
        return Path("/private/tmp")
    return root


def _drop_short(short: Path | None) -> None:
    """short_temp's folder gone: its link, never followed, then the folder."""
    if short is None:
        return
    for p in (short / "t", short):
        try:
            (os.unlink if p.is_symlink() else os.rmdir)(p)
        except OSError:
            pass


class View:
    """How a box's programs see harmonify's paths (seen): as they are, except on Windows (windows.letters)."""

    def env(self) -> dict[str, str]:
        """What every program in the box needs in its environment (node's NODE_OPTIONS, which come before others)."""
        return {}

    def __call__(self, path: Path) -> Path:
        return path

    def back(self, text: str) -> str:
        """`text` (a box's output) with the paths it names as harmonify sees them."""
        return text

    def text(self, text: str) -> str:
        """`text` (a box's command-line argument or environment value) with the paths it names as the box's programs
        see them: back's inverse."""
        return text


def seen(folders: Iterable[Path]) -> contextlib.AbstractContextManager[View]:
    """`folders` and what is in them as a box's programs see them while this lasts: on Windows each on a drive letter
    of its own (windows.letters), elsewhere as they are. A policy keeps naming the real folders."""
    return _os().letters(folders) if sys.platform == "win32" else contextlib.nullcontext(View())


# the operating system's own folders, whole, read-only in every box
LINUX_SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/opt", "/sys")
MAC_SYSTEM = ("/System/Library", "/System/iOSSupport", "/System/Cryptexes", "/usr", "/bin", "/sbin", "/private/etc",
              "/Library/Apple", "/Library/Developer", "/Library/Frameworks", "/Library/Java", "/Library/Perl",
              "/Library/Python", "/Library/Ruby", "/opt")
# in a home, never read whatever names them: logins and keys, the AI tools' own homes, other apps' settings
NEVER = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".codex", ".claude", ".claude.json", ".config",
         ".password-store", ".local/share/keyrings", "Library/Keychains")
# a home's catch-all folders: never read whole (a toolchain inside one is, on its own)
WIDE = (".local", ".local/share", ".local/state", ".cache", "Library", "Library/Application Support",
        "Library/Caches", "AppData", "AppData/Local", "AppData/Roaming")
TEMPS = ("/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp", "/private/var/folders", "/run/user")
# Windows: the system folders every AppContainer reads already (windows._every_box_reads), by their variables;
# in a home, Windows' own credential stores and the browsers' profiles; the temp folders its variables name
WINDOWS_SYSTEM = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
WINDOWS_NEVER = ("AppData/Roaming/Microsoft", "AppData/Local/Microsoft/Credentials", "AppData/Local/Microsoft/Vault",
                 "AppData/Local/Microsoft/Edge", "AppData/Local/Google/Chrome", "AppData/Roaming/Mozilla")
WINDOWS_TEMPS = ("TEMP", "TMP")
# Windows' machine-wide data folders: never read whole (a toolchain in one is, on its own); C:\Users\All Users
# is a junction to ProgramData
WINDOWS_WIDE = ("ProgramData", "ALLUSERSPROFILE", "PUBLIC")
# credential files a store holds (beside withhold's key stores and credential files): Gradle's, Maven's, pip's, uv's
STORE_SECRETS = ("gradle.properties", "init.gradle", "init.gradle.kts", "settings.xml", "settings-security.xml",
                 ".pypirc", "pip.conf", ".git-credentials", "credentials.toml", ".yarnrc", ".yarnrc.yml", "auth.json")
DEPTH = 4  # how deep in a store credential files are looked for by name
# the secret places no AI command reads, on every route (Claude Code's sandbox denyRead, harmonify's box, Codex's
# profile), by OS ("posix": Linux and macOS), resolved by secrets(). `~` is the home, $NAME and %NAME% the
# environment's (a place under an unset one is left out)
SECRETS = {
    "all": (  # SSH and GPG keys; cloud, Git and registry logins; Codex's and Claude Code's own login files
        "~/.ssh", "~/.gnupg", "~/.aws", "~/.azure", "~/.kube", "~/.docker/config.json", "~/.git-credentials",
        "~/.npmrc", "~/.pypirc", "~/.pip/pip.conf", "~/.gradle/gradle.properties", "~/.m2/settings.xml",
        "~/.m2/settings-security.xml", "$GRADLE_USER_HOME/gradle.properties", "~/.yarnrc", "~/.yarnrc.yml",
        "~/.codex/auth.json", "$CODEX_HOME/auth.json", "~/.claude/.credentials.json",
        "$CLAUDE_CONFIG_DIR/.credentials.json",
        "~/.ohos/config"),  # DevEco Studio's signing files: its debug key stores and what opens their passwords
    "posix": ("~/.netrc", "~/.config/gh", "~/.config/gcloud", "~/.config/pip/pip.conf"),
    "linux": (  # browser profiles; the desktop's own credential stores (the class of the Mac's Keychains)
        "~/.mozilla", "~/.config/google-chrome", "~/.config/chromium", "~/.config/BraveSoftware",
        "~/.config/microsoft-edge", "~/.config/vivaldi", "~/.config/opera", "~/snap/firefox", "~/snap/chromium",
        "~/.var/app/org.mozilla.firefox", "~/.var/app/com.google.Chrome", "~/.var/app/org.chromium.Chromium",
        "~/.local/share/keyrings", "~/.local/share/kwalletd"),
    "darwin": (  # the Keychains; browser profiles; pip's settings by Apple's name
        "~/Library/Keychains", "~/Library/Application Support/Google/Chrome", "~/Library/Application Support/Firefox",
        "~/Library/Application Support/BraveSoftware", "~/Library/Application Support/Microsoft Edge",
        "~/Library/Application Support/Chromium", "~/Library/Application Support/Arc",
        "~/Library/Application Support/Vivaldi", "~/Library/Safari",
        "~/Library/Cookies", "~/Library/Containers/com.apple.Safari", "~/Library/Application Support/pip/pip.conf"),
    "win32": (  # Windows' names for the logins; Credential Manager's folders; browser profiles
        "~/_netrc", "~/.netrc", "%APPDATA%/GitHub CLI", "%APPDATA%/gcloud", "%APPDATA%/pip/pip.ini", "~/pip/pip.ini",
        "%APPDATA%/npm/etc/npmrc", "%APPDATA%/NuGet/NuGet.Config",
        "%APPDATA%/Microsoft/Credentials", "%LOCALAPPDATA%/Microsoft/Credentials", "%APPDATA%/Microsoft/Protect",
        "%APPDATA%/Microsoft/Vault", "%LOCALAPPDATA%/Microsoft/Vault", "%LOCALAPPDATA%/Google/Chrome/User Data",
        "%APPDATA%/Mozilla/Firefox", "%LOCALAPPDATA%/Microsoft/Edge/User Data",
        "%LOCALAPPDATA%/BraveSoftware/Brave-Browser/User Data", "%LOCALAPPDATA%/Chromium/User Data",
        "%LOCALAPPDATA%/Vivaldi/User Data",
        "%APPDATA%/Opera Software"),
}


def secrets(keep: Path | None = None) -> tuple[Path, ...]:
    """SECRETS on this OS for this account, each place that is there and that this account can open: by its name and,
    when a link is on its way, where it leads; in a folder, where each link at its top leads (~/.ssh/config into a
    dotfiles folder). A place it can't open stays out: no command reads it anyway, and Codex's Windows sandbox doesn't
    start with a deny on one. Every migration's private folders too (`private`), but `keep`, the round's own folder."""
    from harmonify import config, signing

    names = [*SECRETS["all"], *(SECRETS["posix"] if sys.platform != "win32" else ()), *SECRETS.get(sys.platform, ())]
    found: list[str] = []
    for n in names:
        p = os.path.expandvars(os.path.expanduser(n))
        if os.path.isabs(p) and "$" not in p and "%" not in p:
            found.append(p)
    try:
        found.append(str(signing.signing_dir()))
    except config.ConfigError:
        pass
    found += private(keep)
    links = []
    for p in found:
        try:
            with os.scandir(p) as it:
                links += [e.path for e in it if e.is_symlink()]
        except OSError:  # a file, or not there
            pass
    return tuple(dict.fromkeys(Path(q) for p in (*found, *links)
                               for q in (os.path.abspath(p), os.path.realpath(p)) if _opens(q)))


def private(keep: Path | None = None) -> list[str]:
    """The folders of every migration harmonify knows that hold what it withholds from the AI: the original copy (the
    key stores), the build copy, the good build's folder and the records. Never the migrations folder or a migration's
    own: hiding a folder the round works under broke Node on macOS and Windows (measured). Never `keep` or a folder
    holding it: a build-fix round works in its build copy."""
    from harmonify.migration import layout

    own = os.path.realpath(keep) if keep is not None else None
    places = []
    for f in _known():
        m = layout.Migration(f)
        # android-build: build.py's; then the customer's own HarmonyOS project a migration was made into and the
        # signing files it names: the round has its copy, without them
        for p in (m.original, m.build_root, m.data / "android-build", m.records, *_own_project(m)):
            if own is None or not Path(own).is_relative_to(os.path.realpath(p)):
                places.append(str(p))
    return places


def _own_project(m: Any) -> list[Path]:  # a layout.Migration
    from harmonify import config

    try:
        own = config._load(m.record_file).get("into")
    except config.ConfigError:
        return []
    places = [own.get("project"), *(own.get("signing") or [])] if isinstance(own, dict) else []
    return [Path(p) for p in places if isinstance(p, str) and os.path.isabs(p)]


def _known() -> list[Path]:
    """Every migration folder harmonify knows: migrations.json's and every folder in the migrations folder holding
    harmonify-data/, with a record or not (a scaffold stopped midway, an old one)."""
    from harmonify import config
    from harmonify.migration import index, layout

    try:
        folders = [e.folder for e in index.entries(save=False)]  # migrations.json, with the migrations folder's own
    except config.ConfigError:  # an index that can't be read
        folders = []
    try:
        with os.scandir(config.migrations_path()) as it:
            folders += [Path(e.path) for e in it if os.path.isdir(os.path.join(e.path, layout.DATA))]
    except (OSError, config.ConfigError):
        pass
    return folders


# harmonify's own folders in a migration's harmonify-data/, each with the round kinds that need it: the agent tools'
# values (a round's relay token), the migrate and build-fix mailboxes, Claude Code's and Codex's own folders, and the
# project's Git history, which only harmonify's builds read
HARMONIFYS: dict[str, tuple[str, ...]] = {"agent": ("migrate", "build-fix"), "relay": ("migrate",),
                                          "relay-build": ("build-fix",), "claude": (), "codex": (),
                                          "inventory-codex": (), "git": (), "git-build": ()}
# in the migration's own harmonify-data/, what the code check's session never reads beside HARMONIFYS: the list with
# the phone's results and its copies, the agent's journal and screenshots. Never a list pass's: it runs beside the
# rounds, and on Windows without a process container a hidden label is the file's own, for every process at Low
# (windows.SHARED takes these back when the check ends)
CHECK_HIDDEN = ("features.json", "features.before.json", "features.json.bad", "work/JOURNAL.md", "work/screenshots")


def private_to_harmonify(folder: Path, kind: str, check: bool = False) -> tuple[Path, ...]:
    """harmonify's own folders (HARMONIFYS) in every migration it knows, except the ones a round of `kind` ("migrate",
    "build-fix", "inventory") in the migration at `folder` needs. `check`: the code check's session (CHECK_HIDDEN too).
    As secrets(): each place that is there and this account can open, by its name and where a link on its way leads."""
    from harmonify.migration import layout

    here = os.path.realpath(folder)
    places = [os.path.join(f, layout.DATA, name) for f in dict.fromkeys(map(str, (folder, *_known())))
              for name, kinds in HARMONIFYS.items() if kind not in kinds or os.path.realpath(f) != here]
    if kind == "inventory" and check:  # the code check's session (Backend.checking)
        places += [os.path.join(folder, layout.DATA, name) for name in CHECK_HIDDEN]
    return tuple(dict.fromkeys(Path(q) for p in places for q in (os.path.abspath(p), os.path.realpath(p)) if _opens(q)))


def _opens(p: str) -> bool:
    """This account can open `p`, a folder or a plain file (nothing is read)."""
    try:
        if os.path.isdir(p):
            with os.scandir(p):
                return True
        if os.path.isfile(p):
            os.close(os.open(p, os.O_RDONLY))
            return True
    except OSError:
        pass
    return False


@dataclass(frozen=True)
class Toolchains:
    """What every box reads (box.toolchains)."""
    system: tuple[Path, ...]  # the OS's own folders, whole
    ro: tuple[Path, ...]  # every toolchain found, as written (a box shows its resolved path there too)
    hidden: tuple[Path, ...]  # credential files inside the stores and PATH folders found, by name
    system_hidden: tuple[Path, ...] = ()  # macOS: the system folders' links into this Mac's data (an allowlist's)


def toolchains(*using: str | os.PathLike[str]) -> Toolchains:
    """The one finder of what every box reads: the OS's own folders, harmonify's programs and `using`, PATH folders and
    their installs, the configured SDKs and the package stores. Never the home itself, WIDE, NEVER, the temp folders or
    harmonify's private folders. Credential files are hidden by name, except in vendor SDKs, whose own tools need the
    key stores they ship (OpenHarmony.p12, Android's debug key store)."""
    return _toolchains(tuple(os.path.abspath(p) for p in using))


@functools.cache
def _toolchains(using: tuple[str, ...]) -> Toolchains:
    private = private_paths(Policy())
    stores = [p for p in _stores() if _found(p, private)]
    paths = [Path(e) for e in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(e) and os.path.isdir(e)]
    paths = [p for p in paths if _found(p, private)]
    led = [r for p in paths if not _system(p) for r in (*_led(p), *_prefix(p))]
    programs_ = [r for x in (*programs(), *using) for r in _roots(Path(x))]
    sdks = _sdks()
    found = [*program_paths(), *(Path(x) for x in using), *programs_, *sdks, *paths, *led, *stores]
    # what is in the OS's own folders, every box reads already (and Linux shows /bin as its link to usr/bin)
    ro = tuple(dict.fromkeys(Path(os.path.abspath(p)) for p in found if _found(p, private) and not _system(p)))
    # by name, DEPTH deep: every folder found but the vendor SDKs (harmonify's own runtime and commands too); a PATH
    # folder's own, wherever it is
    vendor = [Path(os.path.realpath(s)) for s in sdks]
    hidden = tuple(dict.fromkeys((
        *(h for p in ro if not any(Path(os.path.realpath(p)).is_relative_to(v) for v in vendor)
          for h in _secrets(str(p), DEPTH)),
        *(h for p in paths if not _system(p) for h in _secrets(str(p), 1)))))
    system = (LINUX_SYSTEM if sys.platform.startswith("linux") else MAC_SYSTEM if sys.platform == "darwin"
              else tuple(v for k in WINDOWS_SYSTEM if os.path.isabs(v := os.environ.get(k, ""))))
    return Toolchains(tuple(Path(d) for d in system if os.path.isdir(d)), ro, hidden, _firmlinks())


def _system(p: Path) -> bool:
    if sys.platform == "win32":  # what every AppContainer reads already: Windows, Program Files and what is in them
        try:
            return bool(_os()._every_box_reads(Path(p)))
        except OSError:
            return False
    return any(os.path.realpath(x) == d or os.path.realpath(x).startswith(d + "/") or os.path.abspath(x) == d
               or os.path.abspath(x).startswith(d + "/") for x in (p,) for d in (*LINUX_SYSTEM, *MAC_SYSTEM))


def _found(p: str | os.PathLike[str], private: tuple[str, ...]) -> bool:
    """Whether a found path may be read: never the home or above it, WIDE or NEVER in it, a temp folder, harmonify's
    private folders or what holds one, or an AI tool's own home wherever it is."""
    r = Path(os.path.realpath(p))
    homes = [Path(os.path.realpath(os.path.expanduser("~")))]
    if hasattr(os, "getuid"):  # the account's own home too, whatever HOME says
        import pwd

        try:
            homes.append(Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)))
        except KeyError:
            pass
    elif sys.platform == "win32":  # the account's own profile folder as Windows names it, whatever USERPROFILE says
        from harmonify.system import win32

        with contextlib.suppress(OSError):
            homes.append(Path(os.path.realpath(win32.known_folder("{5E6C858F-0E22-4760-9AFE-EA3317B67173}"))))
    temps = (*TEMPS, *(os.path.realpath(v) for k in WINDOWS_TEMPS if sys.platform == "win32"
                       and os.path.isabs(v := os.environ.get(k, ""))))
    if not r.exists() or any(h.is_relative_to(r) for h in homes) or any(r.is_relative_to(t) for t in temps):
        return False
    home = next((h for h in homes if r.is_relative_to(h)), homes[0])
    if sys.platform == "win32" and any(r == Path(os.path.realpath(v)) for k in WINDOWS_WIDE
                                       if os.path.isabs(v := os.environ.get(k, ""))):
        return False
    if sys.platform == "win32" and len(r.parts) > 2 and r.parts[1].lower() == "users" and not r.is_relative_to(home):
        return False  # another account's profile folder (C:\Users\<other>, Public): never read
    if len(r.parts) > 2 and r.parts[1] in ("home", "Users") and not r.is_relative_to(home) and hasattr(os, "getuid"):
        try:  # another account's home, whatever names it (Linuxbrew's /home/linuxbrew)
            if os.stat(Path(*r.parts[:3])).st_uid != os.getuid():
                return False
        except OSError:
            return False
    if any(r.is_relative_to(x) or Path(x).is_relative_to(r) for x in private):
        return False
    ai = [os.environ[k] for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR") if os.path.isabs(os.environ.get(k, ""))]
    # Codex's standalone install (bin/, codex-path/, codex-resources/): one release's program files, the only part of
    # an AI tool's home a box reads; never the home itself, its logins, settings or sessions
    codex = [h / ".codex" for h in homes]
    if os.path.isabs(os.environ.get("CODEX_HOME", "")):
        codex.append(Path(os.environ["CODEX_HOME"]))
    releases = [Path(os.path.realpath(c)) / "packages/standalone/releases" for c in codex]
    release = any(r.is_relative_to(d) and r != d for d in releases)
    if not release and any(r.is_relative_to(os.path.realpath(a)) for a in ai):
        return False
    if r.is_relative_to(home):
        rel = r.relative_to(home)
        return release or (rel.as_posix() not in WIDE and not any(rel.is_relative_to(n) for n in (*NEVER, *WINDOWS_NEVER)))
    return True


def _roots(p: Path) -> list[Path]:
    """The folder a program is installed in at the end of its links: an npm package's own folder and its platform
    packages beside it (codex-<platform>), else the install its folder is part of (_install), else its own folder; a
    folder as it is."""
    if os.path.isdir(p):  # not Path.is_dir: it raises on a standard user's own Windows link (WinError 448)
        return [p]
    if sys.platform == "win32":  # link_chain's links are POSIX ones: Windows' symlinks and junctions by realpath
        end = Path(os.path.realpath(p))
    else:
        got = link_chain(str(p))
        end = Path(got[1]) if got else p
    parts = end.parts
    if "node_modules" in parts:
        i = len(parts) - 1 - parts[::-1].index("node_modules")
        pkg = Path(*parts[:i + (3 if parts[i + 1:i + 2] and parts[i + 1].startswith("@") else 2)])
        return [pkg, *pkg.parent.glob(pkg.name + "-*")]
    folder = end.parent
    root = _install(folder)
    return [root if _found(root, ()) else folder]


def _led(folder: Path) -> list[Path]:
    """Where the links in a PATH folder lead: each one's installed folder (_roots)."""
    out: list[Path] = []
    try:
        with os.scandir(folder) as entries:
            for i, e in enumerate(entries):
                if i >= 2000:  # shortcut: a PATH folder of 2,000 entries is a system one; follow its first only
                    break
                if e.is_symlink():
                    out += _roots(Path(e.path))
    except OSError:
        pass
    return out


def _install(folder: Path) -> Path:
    """The install a program's folder is part of: the folder above a bin/ or sbin/ (Windows: Scripts/ too, Python's),
    unless that is a git work tree (a project's own bin/ on PATH: its project stays unread); else the folder itself.
    _found still guards it: never the home or above, a catch-all (~/.local, AppData/Local), another account's or a
    private one, where only the bin/ is read."""
    win = sys.platform == "win32"
    name = folder.name.lower() if win else folder.name
    top = folder.parent
    return top if name in ("bin", "sbin", *(("scripts",) if win else ())) and not os.path.lexists(top / ".git") else folder


def _prefix(folder: Path) -> list[Path]:
    """The install a PATH folder is the bin/ of, at the end of its links (_install): a JDK's lib/libjli.so and conf/,
    the HarmonyOS tools' hvigor/ (bin/hvigorw runs ../hvigor), a Node install's lib/node_modules (npm's ../lib
    links)."""
    r = Path(os.path.realpath(folder))
    return [top] if (top := _install(r)) != r else []


def _sdks() -> list[Path]:
    """The SDKs harmonify is set up with or finds: Java, the HarmonyOS tools, the Android SDK; on a Mac, Xcode's
    developer folder and its downloadable toolchains (the Metal compiler)."""
    from harmonify import config

    out = [Path(v) for k in ("JAVA_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT") if os.path.isabs(v := os.environ.get(k, ""))]
    for get in (config.java_home, config.harmonyos_tools_dir, config.android_sdk_dir):
        try:
            if (p := get()) is not None:
                out.append(Path(p))
        except (config.ConfigError, OSError):
            continue
    if sys.platform == "darwin":
        from harmonify.toolchain import xcode

        if (x := xcode.installed()) is not None:
            out.append(Path(x.developer))
            found = getattr(xcode, "downloaded_toolchains", lambda developer: ())(x.developer)
            out += [Path(folder) for _, folder in found]
    return out


def _stores() -> list[Path]:
    """The package stores, as their tools name them: Gradle's home, Maven's, npm's cache, uv's cache and Pythons,
    pnpm's."""
    from harmonify.android import repos

    home, env = Path.home(), os.environ
    if sys.platform == "win32":  # where Windows' npm, uv and pnpm keep them: uv's Pythons and logins in APPDATA\uv
        local = Path(env.get("LOCALAPPDATA") or home / "AppData/Local")
        roaming = Path(env.get("APPDATA") or home / "AppData/Roaming")
        return [repos.user_home(), home / ".m2", Path(env.get("npm_config_cache") or local / "npm-cache"),
                Path(env.get("UV_CACHE_DIR") or local / "uv/cache"), Path(env.get("UV_PYTHON_INSTALL_DIR") or roaming / "uv"),
                Path(env.get("PNPM_HOME") or local / "pnpm")]
    mac = sys.platform == "darwin"
    cache = Path(env.get("XDG_CACHE_HOME") or home / ".cache") if not mac else home / "Library/Caches"
    data = Path(env.get("XDG_DATA_HOME") or home / ".local/share")
    return [repos.user_home(), home / ".m2", Path(env.get("npm_config_cache") or home / ".npm"),
            Path(env.get("UV_CACHE_DIR") or cache / "uv"), Path(env.get("UV_PYTHON_INSTALL_DIR") or data / "uv"),
            Path(env.get("PNPM_HOME") or (home / "Library/pnpm" if mac else data / "pnpm"))]


@functools.cache
def _secrets(top: str, deep: int) -> tuple[Path, ...]:
    """The credential files in `top` by name, `deep` folders deep, never through a link (kept for the process)."""
    from fnmatch import translate

    from harmonify.android import withhold

    # one pattern for every name: a tool folder holds hundreds of thousands of files (the name is lower case already)
    named = re.compile("|".join(translate(pattern) for pattern, _ in withhold.NAMES)).match

    def secret(name: str) -> bool:
        low = name.lower()
        return os.path.splitext(low)[1] in withhold.KEY_EXTENSIONS or low in STORE_SECRETS or named(low) is not None

    out, todo = [], [(top, 0)]
    while todo:
        folder, depth = todo.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                if e.name.lower() == "init.d":  # Gradle's init scripts: repository logins
                    out.append(Path(e.path))
                elif depth + 1 < deep:
                    todo.append((e.path, depth + 1))
            elif secret(e.name):
                out.append(Path(e.path))
    return tuple(sorted(out))


def _firmlinks() -> tuple[Path, ...]:
    """macOS: the system folders' links into this Mac's data volume (/usr/share/firmlinks: Caches, AssetsV2...),
    which an allowlist that reads /System/Library keeps out."""
    try:
        lines = Path("/usr/share/firmlinks").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    return tuple(Path(x.split("\t")[0]) for x in lines if x.startswith("/System/Library/"))


def program_paths() -> tuple[Path, ...]:
    """What harmonify's own commands need to read inside a box: its Python (the venv and the Python under it), its
    package, and the folder of its commands (hmfy, harmonify-build)."""
    import harmonify
    from harmonify.system import env

    found = [Path(sys.prefix), Path(sys.base_prefix), Path(sys.executable).resolve().parent.parent,
             Path(harmonify.__file__).resolve().parent.parent, env.tools_dir()]
    return tuple(dict.fromkeys(p.resolve() for p in found))


def programs() -> tuple[Path, ...]:
    """harmonify's own Python as a box starts it, as written (never resolved): the venv's interpreter and the one its
    pyvenv.cfg names. The way there can pass links outside program_paths (uv's venv names cpython-3.13, a folder link
    to cpython-3.13.13), which a Linux box shows too (linux.args)."""
    return tuple(dict.fromkeys(Path(os.path.abspath(p))
                               for p in (sys.executable, getattr(sys, "_base_executable", "")) if p))


def link_chain(path: str) -> tuple[list[tuple[str, str]], str] | None:
    """Every POSIX link resolving `path` passes, as (where, its text), and the real endpoint; None for a loop.

    Shared by the Linux build box and Codex's native read profile: show the link hops, never their parent folders.
    """
    hops, cur, parts = [], "/", path.split("/")
    while parts:
        name = parts.pop(0)
        if name in ("", "."):
            continue
        if name == "..":
            cur = os.path.dirname(cur)
            continue
        nxt = os.path.join(cur, name)
        if not os.path.islink(nxt):
            cur = nxt
            continue
        try:
            text = os.readlink(nxt)
        except OSError:
            return None
        if len(hops) == 40:
            return None
        hops.append((nxt, text))
        cur = "/" if text.startswith("/") else cur
        parts = text.split("/") + parts
    return hops, cur



AWK = "/usr/bin/awk"
# the agent's command's error output, line by line as it comes, and at its end (the marker line, with its exit code)
# one line for what the box refused it, by class (denials.CLASSES): a write to a read-only folder, a hidden path
# (outside the folders it shows), the network; macOS's refusal of a write elsewhere. LC_ALL=C: bytes as they are
FILTER = r"""
function hide(l,   i, j, k, r) {
  for (i = 1; i <= nr; i++) if ((j = index(l, R[i])) > 0) {
    r = substr(l, j); for (k = 1; k <= ns; k++) if (index(r, S[k]) == 1) return 0
    return 1 }
  return 0 }
BEGIN { nr = split(roots, R, "\036"); ns = split(shown, S, "\036") }
index($0, mark) == 1 { w = ""  # the command ended: a blank line held is the marker's own
  if (B["private"]) w = w (w ? "; " : "") tp; if (B["write"]) w = w (w ? "; " : "") tw
  if (B["network"]) w = w (w ? "; " : "") tn
  if (w != "") { print pre w; fflush() }
  exit substr($0, length(mark) + 1) + 0 }
held { print ""; held = 0 }
$0 == "" { held = 1; next }
{ print; fflush(); l = tolower($0)  # zsh says the system's errors in lower case ("zsh:1: read-only file system: ...")
  if (l ~ /network is unreachable|could not resolve host|temporary failure in name resolution|name or service not known|nodename nor servname provided/ || $0 ~ /ENOTFOUND|EAI_AGAIN|ENETUNREACH/) B["network"] = 1
  else if (l ~ /read-only file system/ || $0 ~ /EROFS/) B["write"] = 1
  else if (l ~ /no such file or directory|permission denied|operation not permitted/ || $0 ~ /ENOENT|EACCES|EPERM/) {
    if (hide($0)) B["private"] = 1; else if (mac && l ~ /operation not permitted/ && $0 ~ /\//) B["write"] = 1 } }
"""


def command_shell(policy: Policy) -> list[str]:
    """How a box runs the agent's shell invocation, given the shell and the invocation after these: as Claude Code runs
    it unboxed (`<shell> -c <invocation>`, $SHELL the shell), its error output through FILTER, which ends on a marker
    written after the command, so a program the command left running never holds it. The output is untouched, plus the
    agent's one line when the box refused it something (denials.blocked). Where the box has no awk, the shell alone."""
    from harmonify.messages import english

    if not os.access(AWK, os.X_OK):
        return ["/bin/sh", "-c", 'SHELL=$1; export SHELL; exec "$1" -c "$2"', "/bin/sh"]
    mark = "\x1fharmonify-command-ended:"
    shown = dict.fromkeys(f"{q.rstrip('/')}/" for p in (*policy.ro, *policy.rw, *policy.ro_inside_rw)
                          for q in (os.path.abspath(p), os.path.realpath(p)))
    roots = dict.fromkeys(f"{q.rstrip('/')}/" for p in (os.path.expanduser("~"), *private_paths(policy), *policy.hidden,
                                                       *(("/Users", "/Volumes") if sys.platform == "darwin" else ()))
                          for q in (os.path.abspath(p), os.path.realpath(p)))
    pre = english("box.blocked", what="\0").partition("\0")[0]
    texts = {f"t{c[0]}": english("box.blocked_" + c) for c in ("private", "write", "network")}
    sep = "\x1e"  # between paths: awk's -v reads backslashes, and some awks no line break
    clean = [x for x in (*roots, *shown) if "\\" not in x and "\n" not in x and sep not in x]
    # mawk (Debian's and Ubuntu's awk) fills its buffer from a pipe before it reads a line, so it would wait for the
    # program a command left running instead of ending on the marker: its interactive mode reads line by line
    line_by_line = ["-W", "interactive"] if os.path.basename(os.path.realpath(AWK)).startswith("mawk") else []
    awk = [AWK, *line_by_line, "-v", f"mark={mark}", "-v", f"roots={sep.join(r for r in roots if r in clean)}",
           "-v", f"shown={sep.join(s for s in shown if s in clean)}", "-v", f"pre={pre}",
           "-v", f"mac={int(sys.platform == 'darwin')}", *(x for k, v in texts.items() for x in ("-v", f"{k}={v}")),
           FILTER]
    line = " ".join(shlex.quote(x) for x in awk)
    script = (f'__hmfy_s=$1 __hmfy_c=$2; set --; exec 3>&1; '
              f'{{ SHELL=$__hmfy_s "$__hmfy_s" -c "$__hmfy_c" 2>&1 1>&3 3>&-; '
              f"printf '\\n%s%d\\n' {shlex.quote(mark)} $?; }} | LC_ALL=C {line} >&2 3>&-")
    return ["/bin/bash", "-c", script, "/bin/bash"]


def private_paths(policy: Policy) -> tuple[str, ...]:
    """harmonify's own folders no box reads, wherever the user put them, resolved: the migrations folder, the settings
    folder, the signing folder, and the folder holding each migration `policy` names a folder of. The policy's own
    folders inside them are shown again. OSError when the settings can't be read: no box starts rather than show
    them."""
    from harmonify import config, signing
    from harmonify.migration import layout

    try:
        found = [config.migrations_path(), config.config_path(), signing.signing_dir()]
    except config.ConfigError as e:
        raise OSError(f"harmonify's settings can't be read: {e.code}") from e
    for p in (*policy.ro, *policy.rw, *policy.ro_inside_rw):
        parts = Path(os.path.realpath(p)).parts
        if layout.DATA in parts[2:]:  # <holder>/<migration>/harmonify-data/...
            found.append(Path(*parts[:parts.index(layout.DATA, 2) - 1]))
    return tuple(dict.fromkeys(r for p in found if (r := os.path.realpath(p)) != "/"))
