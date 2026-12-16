"""Facts about this computer that differ per OS."""

from __future__ import annotations

import errno
import functools
import os
import platform
import re
import shlex
import struct
import subprocess
import sys
from pathlib import Path


def ui_locale() -> str:
    """The user's interface language as a locale name (e.g. zh_CN.UTF-8), '' when unknown: the first entry of
    LANGUAGE, else LC_ALL, LC_MESSAGES, LANG, in gettext's order; with none of them set on Windows, its display
    language (zh_CN), on macOS its first preferred language (zh-Hans-CN)."""
    first = os.environ.get("LANGUAGE", "").split(":")[0]
    found = first or next((v for k in ("LC_ALL", "LC_MESSAGES", "LANG") if (v := os.environ.get(k))), "")
    if found or os.name != "nt" and sys.platform != "darwin":
        return found
    if sys.platform == "darwin":
        return mac_language()
    from harmonify.system import win32

    return win32.locale_name(win32.ui_language()).replace("-", "_")


def mac_language() -> str:
    """macOS's first preferred language (zh-Hans-CN), "" when unread."""
    out = _run("/usr/bin/defaults", "read", "-g", "AppleLanguages")  # ( "en-TR", "tr-TR" ), or ( en )
    return m[1] if (m := re.search(r'^\s*"?([A-Za-z0-9_-]+)"?,?\s*$', out, re.M)) else ""


def system32(name: str) -> str:
    """A Windows program in System32 by its full path: a bare name is looked up in the current folder first (a planted
    powershell.exe or devmgmt.msc would run instead). The folder from Windows itself, never SystemRoot: an empty one
    would give a relative path, looked up in the current folder."""
    if os.name != "nt":  # only Windows runs these; another OS's checks build the same path
        return os.path.join(r"C:\Windows", "System32", name)
    from harmonify.system import win32

    return os.path.join(win32.system_dir(), name)


def _path_entries(path: str) -> list[str]:
    """The absolute entries of a PATH string; Windows allows an entry in double quotes, which are dropped."""
    entries = (e.strip('"') if sys.platform == "win32" else e for e in path.split(os.pathsep))
    return [e for e in entries if e and os.path.isabs(e)]


def which(name: str) -> Path | None:
    """The program `name` on PATH, never one in the current folder: only absolute PATH entries are searched. Windows'
    own lookup (shutil.which too) tries the current folder first, and an empty or relative entry is the current folder
    anywhere, so a planted codex.exe or git.exe where harmonify runs would be the one run. Windows: PATHEXT's endings
    for a name without one."""
    ends = [""]
    if sys.platform == "win32" and not os.path.splitext(name)[1]:
        ends = [e for e in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    for folder in _path_entries(os.environ.get("PATH", os.defpath)):
        for end in ends:
            if os.path.isfile(p := os.path.join(folder, name + end)) and os.access(p, os.X_OK):
                return Path(p)
    return None


def absolute_path() -> None:
    """PATH without its empty and relative entries (each is the current folder), once at the start: a program run by
    bare name (execvp, a child's own lookups) never comes from the folder harmonify runs in. Nothing left: unset, so
    POSIX falls back to os.defpath (/bin:/usr/bin) instead of the current folder an empty PATH would mean."""
    if (path := os.environ.get("PATH")) is None:
        return
    if kept := _path_entries(path):
        os.environ["PATH"] = os.pathsep.join(kept)
    else:
        del os.environ["PATH"]


def ps_literal(value: str) -> str:
    """A PowerShell single-quoted literal: ' and the typographic single quotes it also accepts are doubled, so no value
    can end its literal."""
    return "'" + re.sub("['\u2018\u2019\u201a\u201b]", lambda m: m[0] * 2, value) + "'"


WINDOWS_SHELLS = {"cmd.exe": "cmd", "powershell.exe": "powershell", "pwsh.exe": "pwsh", "bash.exe": "posix",
                  "sh.exe": "posix"}


@functools.cache  # the shell above harmonify doesn't change while it runs
def windows_shell() -> str:
    """The shell harmonify was typed into on Windows: "cmd", "powershell" (Windows PowerShell), "pwsh" (PowerShell 7),
    "posix" (Git Bash), or "" when the first process above harmonify's own and the launchers that start it (uv's
    harmonify.exe, the environment's Python, `uv run`, `uvx`, the py launcher) is none of them, as when Explorer or an
    editor started it."""
    import psutil

    try:
        for parent in psutil.Process().parents():  # psutil drops a parent whose number a newer process took
            name = parent.name().lower()
            if name not in ("harmonify.exe", "hmfy.exe", "python.exe", "pythonw.exe", "uv.exe", "uvx.exe", "py.exe",
                            "pyw.exe"):
                return WINDOWS_SHELLS.get(name, "")
    except psutil.Error:
        pass
    return ""


def shell_quote(word: str, shell: str | None = None) -> str:
    """`word` in a command harmonify prints, as the shell the user types it into reads it back: `shell`, else the
    one harmonify was typed into. shlex's quoting off Windows and in Git Bash; in PowerShell a plain word bare and any
    other a single-quoted literal, the backslashes ending one with whitespace doubled in Windows PowerShell
    ("powershell"), not in PowerShell 7 ("pwsh"). In cmd.exe: a plain word bare and any other in double quotes, a
    backslash run before a quote or the closing one doubled (the C runtime rule harmonify.exe reads its arguments by).
    With no shell known (""): those double quotes when cmd.exe, PowerShell and Git Bash all read them back, else shlex's
    quoting, which PowerShell and Git Bash read. A path with a backslash is never plain: Git Bash in another
    terminal drops a bare backslash."""
    if os.name != "nt" or (shell := windows_shell() if shell is None else shell) == "posix":
        return shlex.quote(word)
    if re.fullmatch(r"[A-Za-z0-9_\-.:/]+", word):
        return word
    if shell in ("powershell", "pwsh"):
        # Windows PowerShell 5.1 puts a value with whitespace in double quotes as it is, so its trailing backslashes
        # are doubled; PowerShell 7 passes such a value right (7.2.24, and 7.4.6 in Legacy argument passing too), so
        # its line keeps them as typed
        # shortcut: a line read later in either PowerShell (the Git Bash hint) takes 5.1's form; give the hint a
        # PowerShell 7 line if a user meets that
        # shortcut: 5.1, PowerShell 7 before 7.3 (7.2.24 checked) and Legacy argument passing also hand a program an
        # empty value or a " in a value wrongly; harmonify prints none such, only lines echoing typed arguments (the
        # Git Bash hint, _ran) can; 5.1 reads '""' and '\"' right, if a user ever types one
        double = shell == "powershell" and any(c.isspace() for c in word)
        return ps_literal(re.sub(r"(\\+)\Z", r"\1\1", word) if double else word)
    # double quotes: PowerShell and Git Bash expand $ and a backtick, Git Bash ! and \\, PowerShell ends them at a
    # typographic one, and a trailing backslash escapes the closing quote in Git Bash
    if shell == "" and re.search(r'[$`!"\u201c\u201d\u201e]|\\\\|\\\Z', word):
        return shlex.quote(word)
    # shortcut: cmd.exe expands %NAME% in double quotes, as with main's single quotes; a ^ after each % outside quotes
    # would keep it, if a user's folder name ever needs that
    quoted = re.sub(r'(\\*)"', r'\1\1\\"', word)
    return '"' + re.sub(r"(\\+)\Z", r"\1\1", quoted) + '"'


def shell_forms(words: list[str], shells: tuple[str, ...]) -> dict[str, str]:
    """`words` for a command read later or in another shell than harmonify's: {"": line} when one line reads
    back in cmd.exe, PowerShell and Git Bash alike (the no-shell form is cmd.exe's there), else {shell: line} for each
    of `shells`. Not checked: a bare word one of them splits or rewrites anyway (-a.b, /a), which no folder name is."""
    if all(shell_quote(w, "") == shell_quote(w, "cmd") for w in words):
        return {"": " ".join(shell_quote(w, "") for w in words)}
    return {s: " ".join(shell_quote(w, s) for w in words) for s in shells}


def powershell() -> str:
    return system32(r"WindowsPowerShell\v1.0\powershell.exe")


def cpu() -> str:
    """The processor architecture, lower case (x86_64, aarch64, ...)."""
    return platform.machine().lower()


@functools.cache  # never changes in a process; the download loops ask for every archive
def native_cpu() -> str:
    """The computer's own processor, lower case. Windows: the system's PROCESSOR_ARCHITECTURE (amd64, arm64, x86), as
    the installer reads it: an x64 Python emulated on an Arm computer reads amd64 in platform.machine(). macOS: arm64
    when hw.optional.arm64 is 1, which a Python under Rosetta (x86_64) reads too. Elsewhere cpu()."""
    if sys.platform == "darwin":
        return "arm64" if _run("/usr/sbin/sysctl", "-n", "hw.optional.arm64").strip() == "1" else cpu()  # Intel: none
    if sys.platform != "win32":
        return cpu()
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment") as key:
            return str(winreg.QueryValueEx(key, "PROCESSOR_ARCHITECTURE")[0]).lower()
    except OSError:
        return cpu()


def rosetta() -> bool:
    """macOS: this Mac runs a program built for Intel Macs (Rosetta is installed, or it is one)."""
    return sys.platform == "darwin" and _run("/usr/bin/arch", "-x86_64", "/bin/echo", "1").strip() == "1"


# Mach-O (mach-o/loader.h, mach-o/fat.h): a thin 64-bit header in the file's byte order, a fat one big-endian
MH_MAGIC_64, FAT_MAGIC, FAT_MAGIC_64 = 0xFEEDFACF, 0xCAFEBABE, 0xCAFEBABF
CPU_X86_64, CPU_ARM64 = 0x01000007, 0x0100000C


def _cpus(head: bytes) -> set[int]:
    """The processors a Mach-O header is built for; none for any other file (a script, a Java class file: it starts
    with FAT_MAGIC too, but its count is a version, 45 and up, where a fat file lists a few)."""
    if len(head) < 8:
        return set()
    for order in "<>":
        if struct.unpack_from(order + "I", head)[0] == MH_MAGIC_64:
            return {struct.unpack_from(order + "I", head, 4)[0]}
    magic, n = struct.unpack_from(">II", head)
    if magic not in (FAT_MAGIC, FAT_MAGIC_64) or not 0 < n < 20:
        return set()
    size = 20 if magic == FAT_MAGIC else 32  # fat_arch, fat_arch_64: the cputype first
    return {struct.unpack_from(">I", head, 8 + i * size)[0] for i in range(n) if 8 + (i + 1) * size <= len(head)}


def intel_only(program: Path) -> bool:
    """macOS: `program` is built for Intel Macs only (x86_64, no arm64) and this Mac can't run it (no Rosetta), read
    from its Mach-O header: never run. A script, any other file or one that can't be read: False."""
    if sys.platform != "darwin":
        return False
    try:
        with open(program, "rb") as f:
            cpus = _cpus(f.read(4096))
    except OSError:
        return False
    return CPU_X86_64 in cpus and CPU_ARM64 not in cpus and not rosetta()


def quarantined(program: Path) -> bool:
    """macOS: `program` has the downloaded-from-the-Internet mark and hasn't passed its first-run check (0x40 unset
    in the mark's flags, https://eclecticlight.co/2020/10/29/quarantine-and-the-quarantine-flag/), so its first run
    waits for a click on a macOS question. Read, never run."""
    if sys.platform != "darwin":
        return False
    flags = _run("/usr/bin/xattr", "-p", "com.apple.quarantine", str(program)).split(";")[0]
    return bool(re.fullmatch(r"[0-9a-fA-F]{4}", flags)) and not int(flags, 16) & 0x40


def windows_build() -> int:
    """Windows' build number (19045, 26100, ...) from the registry's CurrentBuildNumber, as the installer reads it (no
    manifest decides it), else platform.version()'s third part; 0 on every other OS."""
    if sys.platform != "win32":
        return 0
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            return int(winreg.QueryValueEx(key, "CurrentBuildNumber")[0])
    except (OSError, ValueError):
        return int(platform.version().split(".")[2])


OSRELEASE = Path("/proc/sys/kernel/osrelease")


def is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in OSRELEASE.read_text(encoding="utf-8").lower()
    except OSError:
        return False


def existing(path: Path) -> Path:
    """`path`, or its nearest folder that exists. A path that can't be looked at (EACCES above it) counts as missing:
    its nearest visible folder is then the one to test."""
    path = path.absolute()
    while not os.path.exists(path) and path != path.parent:  # os.path.exists is False on any OSError
        path = path.parent
    return path


def tool(path: Path) -> Path:
    """A program's file name on this OS: `path` itself on POSIX; on Windows the first of `.exe`, `.bat`, `.cmd` beside
    it that exists, else `.exe`."""
    if sys.platform != "win32":
        return path
    named = [path.with_name(path.name + s) for s in (".exe", ".bat", ".cmd")]
    return next((p for p in named if p.is_file()), named[0])


def node_bin(tools: Path) -> Path:
    """The folder holding node in the HarmonyOS command-line tools `tools`: `tool/node/bin` on POSIX, `tool/node`
    (node.exe beside npm.cmd) on Windows."""
    return tools / ("tool/node" if sys.platform == "win32" else "tool/node/bin")


def sac_state() -> str:
    """Windows Smart App Control: "off", "on" or "evaluation" (VerifiedAndReputablePolicyState 0, 1, 2); '' when
    unknown, and on every other OS."""
    if sys.platform != "win32":
        return ""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as key:
            value, _ = winreg.QueryValueEx(key, "VerifiedAndReputablePolicyState")
    except OSError:
        return ""
    return {0: "off", 1: "on", 2: "evaluation"}.get(value, "")


def long_paths() -> bool:
    """Paths past 260 characters work: Windows' LongPathsEnabled is 1; always on other OSes."""
    if sys.platform != "win32":
        return True
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


def filesystem(path: Path) -> str:
    """The file system type holding `path` (or its nearest existing folder); '' when unknown."""
    if sys.platform == "win32":
        from harmonify.system import win32

        return win32.filesystem(existing(path))
    return _mount(path)[1]


def _mount(path: Path) -> tuple[str, str, str]:
    """POSIX: the mount holding `path` (or its nearest existing folder) as (mount point, file system type, options),
    empty when unknown. On macOS the options hold `local` for a volume of this Mac (psutil reads MNT_LOCAL)."""
    target, best = str(canonical(existing(path))), ("", "", "")  # macOS: as the mount names it, not as typed
    if sys.platform == "darwin":  # no /proc: psutil's mount list (apfs, hfs, msdos, smbfs, ...), no wait on a share
        import psutil

        mounts = [(p.mountpoint, p.fstype, p.opts) for p in psutil.disk_partitions(all=True)]
    else:  # Linux's mountinfo
        try:
            lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
        except OSError:
            return best
        mounts = []
        for line in lines:
            fields, _, rest = line.partition(" - ")
            # \040 is a space
            point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields.split()[4])
            mounts.append((point, rest.split()[0], fields.split()[5]))
    for point, kind, opts in mounts:  # the mount with the longest matching mount point
        inside = target == point or target.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best[0]):
            best = (point, kind, opts)
    return best


def _run(*argv: str) -> str:
    """A system program's output; "" when it fails or can't start."""
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def apfs_key(name: str) -> str:
    """A name as APFS compares it: Unicode-normalised (NFD) and case-folded. Checked on APFS: Straße and STRASSE,
    σ and ς, ﬁ and fi, é composed and decomposed are each one name. The one macOS name rule (host.fold,
    project.windows_names, unpack)."""
    import unicodedata

    return unicodedata.normalize("NFD", name).casefold()


def fold(path: str | os.PathLike[str]) -> str:
    """`path` as this computer's file system compares names: case-folded on Windows (os.path.normcase) and on macOS
    (apfs_key); as is on Linux. shortcut: a case-sensitive APFS volume is treated as case-insensitive (rare, and the
    safe side for deny rules)."""
    if sys.platform == "darwin":
        return apfs_key(os.fspath(path))
    return os.path.normcase(path)


F_GETPATH = 50  # macOS fcntl: the path the file system holds for an open file


def canonical(path: str | os.PathLike[str]) -> Path:
    """`path` resolved, as the file system names it: on macOS realpath keeps the typed case (APFS opens
    ~/harmonifyprojects/... all the same), so an existing one is asked for its own name (F_GETPATH)."""
    real = os.path.realpath(path)
    if sys.platform != "darwin":
        return Path(real)
    import fcntl

    try:
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return Path(real)
    try:
        return Path(os.fsdecode(fcntl.fcntl(fd, F_GETPATH, b"\0" * 1024).split(b"\0", 1)[0]) or real)
    except OSError:
        return Path(real)
    finally:
        os.close(fd)


PRIVACY_FOLDERS = {  # under the home folder: macOS asks before a terminal app reads these
    "Desktop": "privacy.desktop", "Documents": "privacy.documents", "Downloads": "privacy.downloads",
    "Library/Mobile Documents/com~apple~CloudDocs": "privacy.icloud"}


def privacy_folder(path: str | os.PathLike | None, error: BaseException | None) -> str | None:
    """macOS: the place (Desktop, Documents, Downloads, iCloud Drive, a removable or a network volume, as a message
    key) whose privacy setting refused `error` on `path`; None elsewhere or for another error. macOS refuses with EPERM
    (a file's own permissions give EACCES), and then refuses listing that place too: an EPERM it lists fine (an
    immutable file, say) is another cause."""
    if sys.platform != "darwin" or getattr(error, "errno", None) != errno.EPERM or not isinstance(
            path := os.fspath(path) if isinstance(path, os.PathLike) else path, str):  # an OSError's int or bytes filename
        return None
    p = fold(os.path.realpath(path))  # APFS ignores case: ~/documents/Cool is in Documents too
    for name, key in PRIVACY_FOLDERS.items():
        folder = os.path.realpath(Path.home() / name)
        if p == fold(folder) or p.startswith(fold(folder).rstrip("/") + "/"):
            break
    else:  # a volume other than the startup disk: Removable Volumes when it is this Mac's own, else Network Volumes
        folder, _, opts = _mount(Path(path))
        if folder in ("", "/"):
            return None
        key = "privacy.removable" if "local" in opts.split(",") else "privacy.network"
    try:
        os.listdir(folder)
    except PermissionError as e:
        if e.errno != errno.EPERM:
            return None
        from harmonify.messages import Key

        return Key(key)  # its name as macOS shows it, in the text's language
    except OSError:
        return None
    return None


def kvm_usable() -> bool:
    return os.access("/dev/kvm", os.R_OK | os.W_OK)  # shortcut: Linux's KVM only; other hypervisors aren't checked


def downloads_dir() -> Path:
    """The user's Downloads folder: on Windows the Downloads known folder (users move it, often to D:\\ or
    OneDrive); else XDG_DOWNLOAD_DIR in user-dirs.dirs ($HOME expanded), else ~/Downloads."""
    home = Path.home()
    if sys.platform == "win32":
        from harmonify.system import win32

        try:
            return Path(win32.downloads())
        except OSError:
            return home / "Downloads"
    dirs = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        m = re.search(r'^XDG_DOWNLOAD_DIR="([^"]*)"', dirs.read_text(encoding="utf-8", errors="replace"), re.M)
    except OSError:
        m = None
    raw = m[1].replace("$HOME", str(home)) if m else ""
    return Path(raw) if os.path.isabs(raw) else home / "Downloads"


def elevated() -> bool:
    """Running as root (POSIX) or in an elevated Windows process (the token's elevation)."""
    if sys.platform != "win32":
        return os.geteuid() == 0
    from harmonify.system import win32

    return win32.elevated()


def account() -> str:
    """This process's account as Windows names it (DOMAIN\\user), read from the token, never the environment;
    the user name elsewhere."""
    if sys.platform != "win32":
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    from harmonify.system import win32

    return win32.account()
