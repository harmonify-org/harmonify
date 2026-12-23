"""The settings folder (~/.harmonify, on Windows %ProgramData%\\Harmonify\\settings, or $HARMONIFY_CONFIG_DIR), its
config.json, the settings schema and its one locked writer. Everything is looked up on use, never at import, and
reading never creates the folder; only a write does."""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harmonify import messages
from harmonify.ai import backend as ai_backend
from harmonify.system import files, host
from harmonify.messages import Key

RULE_CHARS = "\n*?[]{}()"  # would widen or break a permission rule holding the path
SERIAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9.:_-]*")
# hvigor refuses a project path with any other character in a folder name (non-ASCII and '+' fail, spaces pass), and a
# migration's project lives under migrations_dir
BUILD_PATH_CHAR = re.compile(r"[A-Za-z0-9 _.()@-]")

Source = Literal["default", "found", "set", "env", "windows", "system"]  # the last three: where a proxy was found


class ConfigError(SystemExit):
    """Exits with its English text: `.code` is what an uncaught exit prints and what the relay, hmfy and the loop pass
    on to the agent, so it never changes with the user's language. `keyed` also keeps the message key, which the
    harmonify commands print in the user's language."""

    key: str = ""  # "" for the plain-text form
    params: Mapping[str, object] = {}

    @classmethod
    def keyed(cls, key: str, /, **params: object) -> ConfigError:  # /: some texts have a {key} too
        e = cls(messages.english(key, **params))
        e.key, e.params = key, params
        return e


def _absolute(raw: str, what: str) -> Path:
    try:
        p = Path(raw).expanduser()
    except RuntimeError:  # ~someone who isn't a user here
        p = Path(raw)
    if not p.is_absolute():
        raise ConfigError.keyed("config.not_absolute", what=what, raw=raw)
    # normpath as the permission rules do, so a rule names the folder harmonify uses (`link/..` included)
    return root_checked(Path(os.path.normpath(p)))


def _rule_safe(p: Path, what: str) -> Path:
    if any(c in str(p) for c in RULE_CHARS):
        raise ConfigError.keyed("config.rule_chars", what=what, path=str(p))
    return p


def unwritable(path: os.PathLike[str] | str, error: BaseException | None) -> "ConfigError":
    """harmonify can't write to `path`: on macOS a privacy refusal names the setting to allow."""
    from harmonify.system import host

    if folder := host.privacy_folder(getattr(error, "filename", None) or path, error):
        return ConfigError.keyed("privacy.folder_write.macos", path=path, folder=folder)
    return ConfigError.keyed("folders.unwritable", path=path)


def unreadable(path: Path) -> ConfigError | None:
    """macOS: a path the privacy setting keeps harmonify out of is said as that, never as missing or damaged; None
    elsewhere."""
    if sys.platform != "darwin":
        return None
    from harmonify.system import host

    try:
        if stat.S_ISDIR(os.stat(path).st_mode):
            os.listdir(path)
        else:
            os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))  # nonblocking: a FIFO never hangs here
    except PermissionError as e:
        if folder := host.privacy_folder(path, e):
            return ConfigError.keyed("privacy.folder.macos", path=path, folder=folder)
    except OSError:  # gone, or a name rather than a path: the steps after say what it is
        pass
    return None


def private_dir(p: Path, kind: str | None = None, *, own: bool = False, refuse_link: bool = False) -> Path:
    """Creates `p` (mode 700) if missing; refuses an existing one another user owns or others can write. `own`: one of
    harmonify's own folders (Windows: _private_windows). `kind`: the marker only a folder this call made gets. The
    Windows root and its top folders are made private from their first moment. `refuse_link`: refuses `p` itself as a
    link or junction, for a folder an AI could swap to choose where harmonify writes."""
    if (parts := _under_root(p)) is not None:
        root = p.parents[len(parts) - 1] if parts else p
        _root_folder(root, "root")
        if not parts:
            for top in ROOT_TOPS:
                _root_check(root / top)
            return p
        top = root / parts[0]
        _root_folder(top, (kind or ROOT_KINDS.get(top.name)) if top == p else ROOT_KINDS.get(top.name))
        if top == p:
            return p
    made = False
    try:
        # a missing folder above it is never made writable by a group or others, whatever the umask (Debian: 002)
        if os.name == "nt":
            p.mkdir(mode=0o700, parents=True)
        else:  # each with its own mode, never mkdir's parents=True: that one makes them as the umask says
            for above in reversed([q for q in p.parents if not os.path.lexists(q)]):
                with contextlib.suppress(FileExistsError):
                    above.mkdir(mode=0o755)
            p.mkdir(mode=0o700)
        made = True
        p.chmod(0o700)
    except (FileExistsError, FileNotFoundError):  # there already; or a dangling link above it: not a folder, below
        pass
    except (NotADirectoryError, PermissionError) as e:  # a file above it, or a folder that can't be written
        from harmonify.system.host import existing

        top = existing(p)
        if isinstance(e, NotADirectoryError):
            raise ConfigError.keyed("config.not_folder", path=top) from None
        raise unwritable(top, e) from None
    if refuse_link and (p.is_symlink() or p.is_junction()) or not p.is_dir():
        raise ConfigError.keyed("config.not_folder", path=p)
    if os.name == "nt":
        _private_windows(p, made, own)
    else:
        st = p.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise ConfigError.keyed("config.not_private", path=p)
    if made and kind:
        files.mark(p, kind)
    return p


def _private_windows(p: Path, made: bool, own: bool) -> None:
    """Windows has no mode 700: a folder is private when this account owns it and only it, SYSTEM and Administrators
    may use it. One harmonify just `made` gets its own protected access list. Otherwise another account's is refused
    (never taken over), one harmonify keeps (`own`) or an empty one is made private, and a user's other folder is
    refused, never re-permissioned."""
    from harmonify.system import win32

    p = Path(os.path.realpath(p))  # a link's or junction's own rights don't count: its folder's do (POSIX stat too)
    try:
        if not made and win32.is_private(p):
            return
        owner, user = win32.security(p)[0], win32.user_sid()
    except PermissionError:  # its rights can't even be read: the owner always can, so it is another account's
        owner, user = "", win32.user_sid()
    if owner not in (user, win32.ADMINS):
        raise ConfigError.keyed("config.not_private.windows", path=p)
    try:
        empty = not any(p.iterdir())
    except OSError:
        empty = False
    if not (made or own or empty):
        raise ConfigError.keyed("config.open_folder.windows", path=p)
    try:
        win32.make_private(p)
    except PermissionError as e:
        if owner == win32.ADMINS:  # made from an administrator window: a normal one can't take it over
            raise ConfigError.keyed("config.admin_owned.windows", path=p, user=getpass.getuser()) from None
        raise unwritable(p, e) from None


def config_path() -> Path:
    default = str(root / "settings") if (root := windows_root()) is not None else "~/.harmonify"
    p = _absolute(os.environ.get("HARMONIFY_CONFIG_DIR") or default, "HARMONIFY_CONFIG_DIR")
    return _rule_safe(p, Key("config.what.config_dir"))


def config_dir() -> Path:
    """The config folder, created if missing: for writers. Readers go through config_file(), which never creates it
    (nor the Windows root: a writer claims that first)."""
    if not os.environ.get("HARMONIFY_CONFIG_DIR") and (root := windows_root()) is not None:
        private_dir(root)
    return private_dir(config_path(), "settings", own=True)


def config_file() -> Path:
    p = config_path()
    from harmonify.system.host import existing

    try:  # stat, not exists(): from Python 3.14 exists() returns False instead of raising PermissionError
        p.stat()
        exists = True
    except PermissionError as e:  # a folder above it can't be entered: name that folder, not a traceback
        raise unwritable(existing(p), e) from None
    except OSError:  # missing, a file above it, a link loop: as exists() reads them
        exists = False
    if exists:  # an existing folder must still be private; a missing one stays missing
        private_dir(p, own=True)
    elif not (top := existing(p)).is_dir():  # a file above it: name it, never "can't read" per key
        raise ConfigError.keyed("config.not_folder", path=top)
    return p / "config.json"


def _load(path: Path) -> dict[str, object]:
    """config.json as a dict, {} when missing. Opened non-blocking and refused unless a regular file: a FIFO in its
    place would hang every read."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise ConfigError.keyed("config.unreadable", path=path, error=type(e).__name__) from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):  # before fdopen, which raises for a folder
        os.close(fd)
        raise ConfigError.keyed("config.unreadable", path=path, error="not a regular file")
    with os.fdopen(fd, "rb") as f:
        try:
            data = json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError, RecursionError) as e:  # RecursionError: nested past the parser's limit
            raise ConfigError.keyed("config.unreadable", path=path, error=type(e).__name__) from None
    if not isinstance(data, dict):
        raise ConfigError.keyed("config.not_object", path=path)
    return data


def value(key: str) -> str:
    """The raw config.json value of `key`; '' when the file or the key is missing."""
    path = config_file()
    data = _load(path)
    v = data[key] if key in data else next((data[old] for old, new in OLD_KEYS.items() if new == key and old in data), "")
    if not isinstance(v, str):
        raise ConfigError.keyed("config.not_text", key=key, path=path)
    return v


def _candidates(*env: str, home: tuple[str, ...]) -> Path | None:
    """The first of the environment variables and home folders that exists."""
    found = [_absolute(os.environ[e], e) for e in env if os.environ.get(e)] + [Path.home() / h for h in home]
    return next((p for p in found if p.exists()), None)


def _find(key: str, *env: str, home: tuple[str, ...]) -> Path | None:
    """The config value (need not exist yet), else the first candidate that exists."""
    if v := value(key):
        return _absolute(v, f"{key} in {config_file()}")
    return _candidates(*env, home=home)


def _tools_found() -> Path | None:
    """The first HarmonyOS tools folder that works (toolchain.huawei.find: the set one first, then harmonify's
    imports and the user's own, newest first), else the first found, whose problems doctor names."""
    from harmonify.toolchain import huawei

    found = huawei.find()
    return next((tl.root for tl in found if not huawei.check(tl)), found[0].root if found else None)


def harmonyos_tools_dir() -> Path:
    # the round's resolved value first: the agent's tool runs with the allowed-list environment
    v = os.environ.get("HARMONIFY_SDK_HOME")
    p = _absolute(v, "HARMONIFY_SDK_HOME") if v else _tools_found()
    if p is None:
        raise ConfigError.keyed("config.no_tools", file=config_file())
    # the folder the run's allow rule names (agent_loop normalises it too), whoever wrote the value
    return _java_readable(_rule_safe(Path(os.path.normpath(p)), "harmonyos_tools_dir"))


def java_unreadable(p: Path, *, build: bool = False) -> bool:
    """Windows: a tool path with a character Java can't read: it reads its command line (the signing tool's jar path)
    in the ANSI code page. `build`: the tool folder, which holds the build homes, also keeps to the characters
    hvigor takes in a project path (BUILD_PATH_CHAR); the HarmonyOS tools' folder may have a space (DevEco Studio's)."""
    rest = str(p)[len(p.anchor):].replace("\\", "").replace("/", "")
    return sys.platform == "win32" and any(not c.isascii() or build and not BUILD_PATH_CHAR.fullmatch(c) for c in rest)


def _java_readable(p: Path, *, build: bool = False) -> Path:
    if java_unreadable(p, build=build):
        raise ConfigError.keyed("config.tools_dir_chars" if build else "config.harmonyos_tools_chars", path=p)
    return p


def java_home() -> Path:
    """The round's resolved Java (HARMONIFY_JAVA_HOME: the agent's narrowed tool has no JAVA_HOME and must build
    with the Java migrate checked), else the first Java found that fits the HarmonyOS tools, skipping one that
    doesn't: a JAVA_HOME at Java 11 never hides a fitting one. With none fitting, the first found: doctor says why."""
    if v := os.environ.get("HARMONIFY_JAVA_HOME"):
        return _absolute(v, "HARMONIFY_JAVA_HOME")
    from harmonify.toolchain import java

    try:
        tools = java.tools_version(harmonyos_tools_dir())
    except ConfigError:  # doctor's tools check says why
        tools = None
    if (jdk := java.pick(java.find(), tools)) is None:
        raise ConfigError.keyed("config.no_java", file=config_file())
    return jdk.home


def _java_found() -> Path | None:
    try:
        return java_home()
    except ConfigError:
        return None


def android_sdk_dir() -> Path | None:
    if v := os.environ.get("HARMONIFY_ANDROID_SDK_HOME"):  # the round's resolved value first, as above
        return _absolute(v, "HARMONIFY_ANDROID_SDK_HOME")
    return _find("android_sdk_dir", "ANDROID_HOME", "ANDROID_SDK_ROOT", home=_android_homes())


def _android_homes() -> tuple[str, ...]:
    """Where Android Studio puts the SDK, below the home folder; an absolute one replaces the home in the join: on
    Windows its default, %LOCALAPPDATA%\\Android\\Sdk, comes first; on macOS ~/Library/Android/sdk does."""
    local = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    mac = ("Library/Android/sdk",) if sys.platform == "darwin" else ()
    return (*([str(Path(local) / "Android/Sdk")] if local else []), *mac, "Android/Sdk", "android-cmdline-tools")


def check_serial(s: str) -> str:
    if not SERIAL.fullmatch(s):
        raise ConfigError.keyed("config.bad_serial", s=s)
    return s


def claude_safe(path: Path, room: int) -> None:
    """Refuses a path whose Claude Code projects-folder name would differ from the one harmonify computes for its
    permission rules and cleanup: Claude Code replaces each UTF-16 unit outside [a-zA-Z0-9] with '-' and cuts names
    over 200 units (adding a hash). `room`: characters left for what goes under `path`."""
    if bad := next((c for c in str(path) if ord(c) > 0xFFFF), None):  # two UTF-16 units, one Python character
        raise ConfigError.keyed("config.claude_char", path=path, char=bad)
    if len(str(path)) > (limit := 200 - room):
        raise ConfigError.keyed("config.claude_too_long", path=path, limit=limit)


def _migrations_safe(p: Path) -> None:
    """The migrations folder's rules, on the resolved path: what Claude Code and hvigor see."""
    r = p.resolve()
    claude_safe(r, 80)  # room for a migration's own folders under it
    if bad := next((c for part in r.parts[1:] for c in part if not BUILD_PATH_CHAR.fullmatch(c)), None):
        raise ConfigError.keyed("config.build_char", path=r, char=bad)
    if os.name == "nt" and len(str(r)) > (most := 260 - PATH_ROOM):  # long paths on or off: PATH_ROOM
        raise ConfigError.keyed("config.path_too_long", path=r, n=len(str(r)), max=most)
    if key := _shared(r):  # an existing one other users can open is refused, never re-permissioned
        raise ConfigError.keyed(key, path=r, user=getpass.getuser())


def _shared(r: Path) -> str | None:
    """The refusal of an existing folder other users can open, the most specific text first; None otherwise.
    Windows: as private_dir says it (another account's, Administrators', then open); an empty one of the user's
    isn't refused, private_dir makes it private."""
    if not r.is_dir():
        return None
    if os.name != "nt":
        return "config.migrations_open" if r.stat().st_mode & 0o077 else None
    from harmonify.system import win32

    try:
        if win32.is_private(r):
            return None
        owner = win32.security(r)[0]
    except PermissionError:  # its rights can't be read: another account's
        return "config.not_private.windows"
    if owner == win32.ADMINS:  # made from an administrator window: the text with its fix
        return "config.admin_owned.windows"
    if owner != win32.user_sid():
        return "config.not_private.windows"
    try:
        return "config.open_folder.windows" if any(r.iterdir()) else None
    except OSError:  # its own folder it can't list: as one whose rights can't be read
        return "config.not_private.windows"


def default_migrations_dir() -> Path:
    if windows_root() is not None:
        return root_default("Projects")
    return Path.home() / "HarmonifyProjects"  # a function: tests replace it, so none writes in the real home


def migrations_path() -> Path:
    """migrations_dir in config.json, else default_migrations_dir(), before its rules (doctor reports them apart).
    Windows: always <root>\\Projects."""
    if windows_root() is not None:
        return default_migrations_dir()
    v = value("migrations_dir")
    return _absolute(v, f"migrations_dir in {config_file()}") if v else default_migrations_dir()


def migrations_dir() -> Path:
    """Where new migrations go (need not exist yet), refused when it breaks a rule."""
    p = migrations_path()
    _migrations_safe(p)  # the default too: a home folder with such characters breaks it
    return p


# Measured on Windows 11 (tools 6.1.1.280): the template, built as a migration with the longest folder name, builds
# under a migrations folder of 89 characters and fails at 90 (es2abc can't open its input), long paths on or off;
# hvigor refuses any path past 259 itself.
# shortcut: measured on the template; an app whose sources sit in deeper folders needs that much more room
PATH_ROOM = 260 - 89
# the root's own folders and their markers: uninstall deletes only these; Projects holds migrations, never marked
ROOT_KINDS = {"settings": "settings", "tools": "tools", "signing": "signing", "tmp": "temp"}
ROOT_TOPS = (*ROOT_KINDS, "Projects")


def windows_root() -> Path | None:
    """Windows: where all of harmonify's own folders live, whatever the home folder: Harmonify in the ProgramData
    known folder (hidden in Explorer: setup names its full path), in which every account may make folders, so it is
    made private and checked (private_dir, root_checked); one Windows account per PC. None off Windows."""
    if os.name != "nt":
        return None
    from harmonify.system import win32

    try:
        return Path(win32.program_data()) / "Harmonify"
    except OSError as e:  # without it no path there can be checked: stop, never a bare traceback
        raise ConfigError.keyed("config.program_data.windows", error=str(e)) from None


def _under_root(p: Path) -> tuple[str, ...] | None:
    """`p`'s parts below windows_root() (() for the root itself), None when it isn't there."""
    root = windows_root()
    if root is not None and (p == root or root in p.parents):
        return p.relative_to(root).parts
    return None


def root_default(top: str) -> Path:
    """A default under the root, refused when the root's own path can't hold builds (a moved ProgramData with a space,
    another script or no room): no quiet fallback elsewhere."""
    root = windows_root()
    assert root is not None  # Windows only
    rest = "".join(root.parts[1:])  # the drive isn't the folder's own; a space breaks the tools there (tools_dir_space)
    if any(not BUILD_PATH_CHAR.fullmatch(c) or c == " " for c in rest) or len(str(root / "Projects")) > 260 - PATH_ROOM:
        raise ConfigError.keyed("config.root_unsafe.windows", path=root)
    return root_checked(root / top)


def root_problem(p: Path) -> str | None:
    """Why harmonify can't use the root or a top folder in it, `p`, as found (the refusal's key), None when it can. It
    never repairs their rights: a new access list would pass down and make what another account put inside look
    private. So `p` must be no link or junction (its maker can repoint it), owned by this account (or Administrators)
    and open to nobody else."""
    from harmonify.system import win32

    try:  # one handle on the name itself: a name switched to a junction between two looks can't pass (held_security)
        found = win32.held_security(p)
    except OSError:  # gone, or its rights can't be read: another account's
        return "config.root_taken.windows"
    if found is None:  # a link or junction
        return "config.root_taken.windows"
    owner, _, aces = found
    mine = win32.user_sid()
    if owner not in (mine, win32.ADMINS):
        return "config.root_taken.windows"
    if win32.opens_to_others(aces):
        # Projects holds the migrations: its rights reset to the root's (/reset), never "remove it" first
        return "config.root_open_projects.windows" if _under_root(p) == ("Projects",) else "config.root_open.windows"
    return None


def _root_check(p: Path) -> None:
    if os.path.lexists(p) and (key := root_problem(p)):
        raise ConfigError.keyed(key, path=p)


def _root_folder(p: Path, kind: str | None) -> None:
    """The root or a top folder in it: made private from its first moment (never a moment with ProgramData's inherited
    rights, in which other accounts can read it or plant something), else the one already there checked as found,
    also when it appeared between a check and the making."""
    from harmonify.system import win32

    try:
        win32.make_private_dir(p)
    except FileExistsError:
        # there, then gone (another account moving its own in and out): root_problem's lstat fails, root_taken
        if key := root_problem(p):
            raise ConfigError.keyed(key, path=p) from None
        return
    except PermissionError as e:
        raise unwritable(p, e) from None
    if kind:
        files.mark(p, kind)


def root_checked(p: Path) -> Path:
    """`p`, refused when it lies in the root and the root or its top folder fails root_problem: another account may
    have made the root again since a path in it was saved. Finding a path never makes the root (a read must leave a
    missing one missing), and a missing root is refused, never passed: another account could move its own in first."""
    if (parts := _under_root(p)) is not None:
        root = p.parents[len(parts) - 1] if parts else p
        if not os.path.lexists(root):
            raise ConfigError.keyed("config.root_missing.windows", path=root, parent=root.parent)
        if key := root_problem(root):  # root_problem itself, not _root_check: gone by now is root_taken, never a pass
            raise ConfigError.keyed(key, path=root)
        if parts:
            _root_check(root / parts[0])
    return p


def default_tools_dir() -> Path:
    if windows_root() is not None:
        return root_default("tools")  # never another account's: its tools would be listed and their programs run
    return config_path() / "tools"


def tools_dir_safe(p: Path) -> Path:
    """The tool folder's rules: no space (hvigor falls back to ~/.hvigor on one) and no rule character (the tools sit
    under Claude Code's permission rules)."""
    _rule_safe(p, "tools_dir")
    if " " in str(p):
        raise ConfigError.keyed("config.tools_dir_space", path=p)
    return _java_readable(p, build=True)


def program_dir() -> Path:
    """harmonify's own program folder: its uv, Python, tool environment and command."""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "Programs/harmonify"
    return Path.home() / ".local/share/harmonify"


SHARED_LOCK = "harmonify.lock"  # one tool-using harmonify command at a time (harmonify.migration.index.shared)


def lock_file(name: str) -> Path:
    return private_dir(config_dir() / "locks", own=True) / name


def lock_name(prefix: str, serial: str) -> str:
    """`<prefix>-<serial>.lock`. Windows: ':' would make an NTFS stream name there (two serials sharing one file), so
    it becomes '+', which no serial holds."""
    return f"{prefix}-{serial.replace(':', '+') if os.name == 'nt' else serial}.lock"


@dataclass(frozen=True)
class Setting:
    """One `harmonify config` key."""

    key: str
    group: str  # general, folders, tools, phones, signing
    check: Callable[[str], str]  # the cleaned, normalised value ("" = unset), or a ConfigError
    find: Callable[[], tuple[str, Source]]  # the value when config.json doesn't set it; "" = not found
    choices: tuple[str, ...] = ()
    path: bool = False
    refused_while_running: bool = True
    listed: bool = False  # a JSON object shown one entry per line, never set by `config KEY VALUE` (migration_phones)
    # set by answering questions in a terminal (secrets are never values): no typed value
    flow: Callable[[], None] | None = None
    reset: Callable[[], None] | None = None  # what `config reset KEY` does instead of dropping the value


def _path(raw: str, key: str) -> Path:
    from harmonify.terminal import clean_path  # not at import: hmfy imports this module

    p = _absolute(clean_path(raw), key)
    if e := unreadable(p):  # macOS's privacy setting, said as that before a setter calls it "not a certificate" etc.
        raise e
    return p


def _one_of(key: str, choices: tuple[str, ...]) -> Callable[[str], str]:
    def check(raw: str) -> str:
        if (v := raw.strip()) not in choices:
            raise ConfigError.keyed("config.bad_choice", key=key, choices=", ".join(choices))
        return v

    return check


def _one_place() -> None:
    """Windows keeps the migrations and tools in the root, never elsewhere."""
    if (root := windows_root()) is not None:
        raise ConfigError.keyed("config.one_place.windows", root=root)


def _check_migrations(raw: str) -> str:
    _one_place()
    p = _path(raw, "migrations_dir")
    if p.exists() and not p.is_dir():  # both follow links: the resolved path
        raise ConfigError.keyed("config.not_folder", path=p)
    _migrations_safe(p)
    return str(p)


def _check_tools(raw: str) -> str:
    # normalised before the check: the run's allow rule names the normpath, so `link/..` must check that folder
    p = _java_readable(_rule_safe(Path(os.path.normpath(_path(raw, "harmonyos_tools_dir"))), "harmonyos_tools_dir"))
    if not (p / "sdk/default").is_dir():
        raise ConfigError.keyed("config.no_tools_here", path=p)
    return str(p)


def _check_tools_dir(raw: str) -> str:
    _one_place()
    p = Path(os.path.normpath(_path(raw, "tools_dir")))
    if p.exists() and not p.is_dir():
        raise ConfigError.keyed("config.not_folder", path=p)
    return str(tools_dir_safe(p))


def _check_java(raw: str) -> str:
    from harmonify.toolchain import paths

    p = paths.jdk_home(_path(raw, "java_home"))  # a macOS bundle (x.jdk): its Contents/Home
    java = paths.java(p)
    if not (java.is_file() and os.access(java, os.X_OK)):
        raise ConfigError.keyed("config.no_java_here", path=p)
    _runs_here(java)
    return str(p)


def _runs_here(program: Path) -> None:
    """macOS: a program the user brings (their Java, Android SDK) refused when this Mac can't run it."""
    if host.intel_only(program):
        raise ConfigError.keyed("intel_only.macos", tool=program)


def _check_sdk(raw: str) -> str:
    from harmonify.toolchain import paths

    p = Path(_check_folder("android_sdk_dir")(raw))
    _runs_here(paths.adb(p))
    return str(p)


def _check_folder(key: str) -> Callable[[str], str]:
    def check(raw: str) -> str:
        p = _path(raw, key)
        if not p.is_dir():
            raise ConfigError.keyed("config.not_folder", path=p)
        return str(p)

    return check


MODEL = re.compile(r"[A-Za-z0-9._:/@-]{1,100}")  # characters only: any model the AI tool accepts works


def _check_model(key: str) -> Callable[[str], str]:
    def check(raw: str) -> str:
        if not MODEL.fullmatch(v := raw.strip()):
            raise ConfigError.keyed("config.bad_model", key=key)
        return v

    return check


def _ai(name: str) -> list[Setting]:
    """One AI's login choice, model and effort (the AI tool's own effort words); a run reads them at its start. The
    login choice counts only when the tool has both a subscription and an API key."""
    from harmonify.ai import backend

    model, effort = backend.DEFAULTS[name]
    return [Setting(f"{name}_login", "ai", _one_of(f"{name}_login", LOGIN_CHOICES), lambda: ("subscription", "default"),
                    choices=LOGIN_CHOICES),
            # the customer's own skills in harmonify's runs: off = switched off for each run; harmonify's own
            # instructions and tools load either way
            Setting(f"{name}_own_skills", "ai", _one_of(f"{name}_own_skills", ON_OFF), lambda: ("off", "default"),
                    choices=ON_OFF),
            Setting(f"{name}_model", "ai", _check_model(f"{name}_model"), lambda: (model, "default"),
                    refused_while_running=False),
            Setting(f"{name}_effort", "ai", _one_of(f"{name}_effort", EFFORTS), lambda: (effort, "default"),
                    choices=EFFORTS, refused_while_running=False)]


def _not_set(raw: str) -> str:
    raise ConfigError.keyed("config.migration_phones.set_refused")


def _check_timeout(raw: str) -> str:
    v = raw.strip().lower()
    if v == "off" or (v.isascii() and v.isdigit() and 1 <= int(v) <= 60):
        return v if v == "off" else str(int(v))
    raise ConfigError.keyed("config.bad_timeout")


TIMEOUTS = (*map(str, range(1, 61)), "off")


def question_timeout() -> float | None:
    """The timed questions' timeout in seconds, None for off. Read at each question: a change applies at once."""
    v = _check_timeout(get("question_timeout")[0])
    return None if v == "off" else int(v) * 60


def _check_proxy(raw: str) -> str:
    """`http://host:port` or `none`; a login in the address or another scheme is refused."""
    from harmonify.system import network

    if not (v := raw.strip()):
        return ""
    if v.lower() == "none":
        return "none"
    try:
        p = network.parse(v, "set")
    except network.BadProxy:
        raise ConfigError.keyed("network.bad_scheme") from None
    if p.user or "@" in v:
        raise ConfigError.keyed("network.login_in_address")
    return p.url(login=False)


def _found_proxy() -> tuple[str, Source]:
    """The proxy found in the environment or the OS, and where."""
    from harmonify.system import network

    p = network.found()
    return (p.url(login=False), p.source) if isinstance(p, network.Proxy) else ("", "found")


def _proxy_login() -> tuple[str, Source]:
    """The proxy (host:port) the saved login is for, "" for none: read from config.json, never the store."""
    from harmonify.system import network, secret_store

    try:
        saved = value("proxy_login_for") if secret_store.listed(network.PASSWORD) else ""
    except secret_store.SecretStoreError:
        saved = ""
    return (saved, "set") if saved else ("", "default")


def _custom(key: str) -> list[Setting]:
    """Your own AI service (harmonify.ai.custom): its address, format, model and effort level, saved together by its
    questions once its test passed, and its key, of which only the host it is for is ever shown."""
    def flow() -> None:
        from harmonify.cli import custom_flow  # not at import: the flow imports this module

        custom_flow.run()

    def effort_flow() -> None:
        from harmonify.cli import custom_flow

        custom_flow.run_effort()

    def key_host() -> tuple[str, Source]:
        from harmonify.ai import custom

        return (custom.saved().host, "set") if custom.saved().key else ("", "default")

    def forget() -> None:
        from harmonify.ai import custom

        custom.forget_key()

    # refused while a migration runs: its sessions read the one stored key, kept for the one host in the settings
    return [*(Setting(f"custom_{k}", "ai", _flow_only(f"custom_{k}"), lambda: ("", "default"), flow=flow)
              for k in ("url", "format", "model")),
            # reset: no level sent, as before one was chosen (nothing to test)
            Setting("custom_effort", "ai", _flow_only("custom_effort"), lambda: ("", "default"), flow=effort_flow),
            Setting(key, "ai", _flow_only(key), key_host, flow=flow, reset=forget)]


def _check_certificate(raw: str) -> str:
    """A PEM or DER certificate file; its certificates are copied into harmonify's folder (the copy is used)."""
    from harmonify.system import trust

    p = _path(raw, "company_certificate")
    try:
        trust.save_company(p)
    except trust.Unusable:
        raise ConfigError.keyed("network.cert_bad", path=p) from None
    return str(p)


def _reset_certificate() -> None:
    from harmonify.system import trust

    trust.company().unlink(missing_ok=True)
    update(lambda data: data.pop("company_certificate", None))


def _ask_login() -> None:
    from harmonify.system import network

    network.ask_login()


def _reset_login() -> None:
    from harmonify.system import network

    network.reset_login()


def _china_found() -> tuple[str, Source]:
    from harmonify.system import network

    return ("on" if network.region_is_china() else "off"), "found"


def _found(p: Path | None) -> tuple[str, Source]:
    return ("" if p is None else str(p)), "found"


def _flow_only(key: str) -> Callable[[str], str]:
    def check(raw: str) -> str:
        raise ConfigError.keyed("config.flow_only", key=key)

    return check


def _profile_mode(raw: str) -> str:
    """A profile for each app only with the customer's own signing files: whether an earlier app's files outlive
    the next ones DevEco CLI makes is not known."""
    mode = _one_of("profile_mode", PROFILE_MODES)(raw)
    if mode == "per_app":
        from harmonify import signing  # not at import: signing imports this module

        if (key := signing.key_facts((signing.state() or {}).get("key"))) is not None and key.auto:
            raise ConfigError.keyed("config.profile_mode.auto")
    return mode


def _signing_flow() -> None:
    from harmonify.cli import signing_flow  # not at import: the flows import this module

    signing_flow.config_flow()


def _refuse_signing_reset() -> None:
    raise ConfigError.keyed("config.signing.reset_refused")


LANGUAGES = ("en", "zh")
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # both tools' words (Codex's ultra hands work to sub-agents)
ANDROID_DEVICES = ("phone", "emulator")
SOURCE_APPS = ("android", "ios", "both")  # setup's Your apps on a Mac
LOGIN_CHOICES = ("subscription", "api_key")
ON_OFF = ("on", "off")
YES_NO = ("yes", "no")
PROFILE_MODES = ("shared", "per_app")
SOURCE_APPS_SETTING = Setting("source_apps", "phones", _one_of("source_apps", SOURCE_APPS), lambda: ("android", "default"),
                              choices=SOURCE_APPS)
IOS_DEVICES = ("simulator", "iphone")  # where the original iOS app runs


def _ios_flow() -> None:
    from harmonify.setup import devices  # not at import: setup imports this module

    devices.ios()


def _ios_reset() -> None:
    from harmonify.setup import devices

    devices.to_simulator()


# the iPhone needs a few steps (harmonify's app on it, the Apple team): `config ios_device` runs them, and every way back
# to the Simulator removes that app
IOS_DEVICE_SETTING = Setting("ios_device", "phones", _one_of("ios_device", IOS_DEVICES), lambda: ("simulator", "default"),
                             choices=IOS_DEVICES, flow=_ios_flow, reset=_ios_reset)
# no default: "" is "not asked yet", and nothing is written to a finished project until it is "on"
PROJECT_SIGNING_SETTING = Setting("project_signing", "signing", _one_of("project_signing", ON_OFF),
                                  lambda: ("", "default"), choices=ON_OFF, refused_while_running=False)
SETTINGS: dict[str, Setting] = {s.key: s for s in (  # registration order is the menu order
    Setting("language", "general", _one_of("language", LANGUAGES), lambda: (messages.detected(), "found"),
            choices=LANGUAGES, refused_while_running=False),
    Setting("question_timeout", "general", _check_timeout, lambda: ("5", "default"), choices=TIMEOUTS,
            refused_while_running=False),
    Setting("auto_download", "general", _one_of("auto_download", ON_OFF), lambda: ("on", "default"),
            choices=ON_OFF, refused_while_running=False),
    # whether the AI fixes a failed Android or iOS build (read at step 3); never asked at a run's start
    Setting("fix_original_build", "general", _one_of("fix_original_build", YES_NO), lambda: ("yes", "default"),
            choices=YES_NO, refused_while_running=False),
    # the AI for new migrations: GPT through Codex is the shipped default
    Setting("ai", "ai", _one_of("ai", ai_backend.AVAILABLE), lambda: ("gpt", "default"),
            choices=ai_backend.AVAILABLE, refused_while_running=False),
    *_ai("gpt"),
    # Codex's fast service tier for GPT migrations: off by default, asked once at a new GPT migration's start
    # (FAST_DECLINED); read when each session starts, and off for a Codex that doesn't list it (codex.fast_supported)
    Setting("gpt_fast", "ai", _one_of("gpt_fast", ON_OFF), lambda: ("off", "default"), choices=ON_OFF,
            refused_while_running=False),
    *_ai("claude"),
    *_custom("custom_key"),
    Setting("keep_awake", "general", _one_of("keep_awake", ON_OFF), lambda: ("on", "default"), choices=ON_OFF,
            refused_while_running=False),
    Setting("notifications", "general", _one_of("notifications", ON_OFF), lambda: ("on", "default"), choices=ON_OFF,
            refused_while_running=False),  # read at each event: a change applies at the next one
    Setting("migrations_dir", "folders", _check_migrations, lambda: (str(default_migrations_dir()), "default"),
            path=True),
    Setting("tools_dir", "folders", _check_tools_dir, lambda: (str(default_tools_dir()), "default"), path=True),
    Setting("harmonyos_tools_dir", "tools", _check_tools, lambda: _found(_tools_found()), path=True),
    Setting("java_home", "tools", _check_java, lambda: _found(_java_found()), path=True),
    Setting("android_sdk_dir", "tools", _check_sdk,
            lambda: _found(_candidates("ANDROID_HOME", "ANDROID_SDK_ROOT", home=_android_homes())),
            path=True),
    # Windows: the Git whose Git Bash Claude Code runs the agent's commands in (system.git); unset, git.bash() looks
    *([Setting("git_dir", "tools", _check_folder("git_dir"), lambda: ("", "default"), path=True)]
      if os.name == "nt" else []),
    *([SOURCE_APPS_SETTING] if sys.platform == "darwin" else []),  # iOS apps migrate on a Mac only
    Setting("android_device", "phones", _one_of("android_device", ANDROID_DEVICES), lambda: ("phone", "default"),
            choices=ANDROID_DEVICES),  # a real phone by default; a migration keeps the kind it started with
    *([IOS_DEVICE_SETTING] if sys.platform == "darwin" else []),
    Setting("migration_phones", "phones", _not_set, lambda: ("", "default"), listed=True),
    Setting("signing_files", "signing", _flow_only("signing_files"), lambda: ("", "default"), flow=_signing_flow,
            reset=_refuse_signing_reset),
    Setting("profile_mode", "signing", _profile_mode, lambda: ("shared", "default"),
            choices=PROFILE_MODES),
    *([PROJECT_SIGNING_SETTING] if sys.platform != "linux" else []),  # where DevEco Studio runs
    # read at the next session: none refused while a migration runs
    Setting("china_servers", "network", _one_of("china_servers", ON_OFF), _china_found, choices=ON_OFF,
            refused_while_running=False),
    Setting("proxy", "network", _check_proxy, _found_proxy, refused_while_running=False),
    Setting("proxy_login", "network", _flow_only("proxy_login"), _proxy_login, refused_while_running=False,
            flow=_ask_login, reset=_reset_login),
    Setting("company_certificate", "network", _check_certificate, lambda: ("", "default"),
            refused_while_running=False, reset=_reset_certificate),
)}


def get(key: str) -> tuple[str, Source]:
    if v := value(key):
        return v, "set"
    return SETTINGS[key].find()


def source_apps() -> str:
    """The apps setup prepares this computer for: a Mac's Your apps pick, "android" until it is made; elsewhere
    "android", as iOS apps migrate on a Mac only."""
    if sys.platform != "darwin":
        return "android"
    return v if (v := value("source_apps")) in SOURCE_APPS else "android"


def running_migration() -> str | None:
    """The shared lock's holder line (a migration's run, or another tool-using command), else None. Never creates the
    lock folder."""
    from harmonify.agent.hmfy.locks import held

    holder = held(config_path() / "locks" / SHARED_LOCK)
    return None if holder is None else holder or SHARED_LOCK


class _Busy(Exception):
    """Raised inside update()'s change, caught after it returned: the migration is named outside config.lock."""

    def __init__(self, holder: str):
        self.holder = holder


def _refuse_if_running(s: Setting) -> None:
    # under config.lock: a run that took the shared lock first is seen here; one that takes it later waits in
    # settled() until this change has landed, before it reads any setting
    if s.refused_while_running and (holder := running_migration()) is not None:
        raise _Busy(holder)


def refuse_if_running(key: str) -> None:
    """For a key changed outside update() (a flow, a reset of its own): refused while a migration runs, as
    set_value refuses."""
    if SETTINGS[key].refused_while_running and (holder := running_migration()) is not None:
        raise _refused(_Busy(holder))


def _refused(busy: _Busy) -> ConfigError:
    """config.running naming the running migration, else config.busy with the holder line. Called after config.lock
    is released: the index is never read under it (its writers take config.lock themselves)."""
    from harmonify.migration import index  # not at import: hmfy imports this module

    if (entry := index.running()) is not None:
        return ConfigError.keyed("config.running", name=entry.name)
    return ConfigError.keyed("config.busy", holder=busy.holder)


def settled() -> None:
    """Takes and releases config.lock once. The loop calls it right after taking the shared lock and before reading
    any setting: a config change in progress lands first, and a later one sees the shared lock and is refused."""
    from harmonify.agent.hmfy.locks import lock

    with lock(lock_file("config.lock"), "settings", wait=10):
        pass


def update_file(name: str, change: Callable[[dict[str, object]], object]) -> None:
    """The one writer of a JSON object in the settings folder (config.json, phone-settings.json): read, `change`,
    write a private temp file beside it and rename it over, all under the settings lock, so two writers never lose
    each other's change and a failed write changes nothing. Unknown keys are kept: an older harmonify never drops a
    newer one's."""
    from harmonify.agent.hmfy.locks import lock

    stem = name.removesuffix(".json")
    with lock(lock_file("config.lock"), "settings", wait=10):
        path = config_file().parent / name
        for stale in path.parent.glob(f"{stem}-tmp-*.json"):  # left by a writer killed mid-write
            with contextlib.suppress(OSError):  # e.g. a folder of that name: not ours to remove
                stale.unlink()
        data = _load(path)
        for old, new in {OLD_PHONES: "migration_phones", **OLD_KEYS}.items() if name == "config.json" else ():
            if old in data:  # an earlier harmonify's name: saved under today's
                data.setdefault(new, data.pop(old))
        change(data)
        # no leading dot and .json: the agent's Read(<cfg>/*.json) deny covers the temp file too. ASCII escapes: a
        # path that isn't UTF-8 (a surrogate escape) round-trips as the same bytes
        files.atomic_write(path, (json.dumps(data, indent=2) + "\n").encode(), mode=0o600,
                           prefix=f"{stem}-tmp-", suffix=".json")


def update(change: Callable[[dict[str, object]], object]) -> None:
    update_file("config.json", change)
    messages.language.cache_clear()  # the language may have changed


def set_value(key: str, raw: str) -> str:
    """Checks `raw` and saves it; returns the saved value ("" unsets it: the default or found value applies)."""
    s = SETTINGS[key]
    v = s.check(raw)

    def change(data: dict[str, object]) -> None:
        _refuse_if_running(s)  # under the settings lock: a migration that started while we waited for it counts
        if v:
            data[key] = v
        else:
            data.pop(key, None)

    try:
        update(change)
    except _Busy as busy:
        raise _refused(busy) from None
    return v


PHONE_KINDS = ("harmonyos", "android")
OLD_PHONES = "test_phones"  # the setting's earlier name: read until config.json's next write saves it as migration_phones
# settings' earlier names: read until config.json's next write saves them under today's; `harmonify config` still takes them
OLD_KEYS = {"fix_android_build": "fix_original_build"}


# the confirm question's wording a phone is confirmed under now: 2 says Android's original app is uninstalled with its
# data first and a HarmonyOS phone's same-bundle app is replaced without asking. An entry is {"serial", "wording"}; a
# bare serial (an earlier harmonify's) was confirmed under wording 1
PHONE_WORDING = 2


def wordings_in(data: Mapping[str, object]) -> dict[str, dict[str, int]]:
    """config.json's migration_phones as {kind: {serial: wording}} for both kinds. Entries that aren't a serial are left
    out: a phone counts as confirmed only when the value says so plainly."""
    key = "migration_phones" if "migration_phones" in data else OLD_PHONES
    raw = data.get(key, {})
    if not isinstance(raw, dict):
        raise ConfigError.keyed("config.value_not_object", key=key, path=config_file())
    out: dict[str, dict[str, int]] = {}
    for k in PHONE_KINDS:
        out[k] = {}
        for e in v if isinstance(v := raw.get(k), list) else []:
            s, n = (e, 1) if isinstance(e, str) else (e.get("serial"), e.get("wording")) if isinstance(e, dict) else ("", 0)
            if isinstance(s, str) and SERIAL.fullmatch(s) and type(n) is int and n >= 1:
                out[k].setdefault(s, n)
    return out


def phones_out(wordings: Mapping[str, Mapping[str, int]]) -> dict[str, list[object]]:
    """`wordings_in`'s form as saved: a phone confirmed under wording 1 stays a bare serial."""
    return {k: [s if n == 1 else {"serial": s, "wording": n} for s, n in v.items()] for k, v in wordings.items()}


def phones_in(data: Mapping[str, object]) -> dict[str, list[str]]:
    """config.json's migration_phones as {kind: [serial, ...]} for both kinds (`wordings_in`)."""
    return {k: list(v) for k, v in wordings_in(data).items()}


def phones() -> dict[str, list[str]]:
    """The confirmed migration phones, by kind."""
    return phones_in(_load(config_file()))


def phone_wordings() -> dict[str, dict[str, int]]:
    """The confirmed migration phones, by kind, with the confirm question's wording each was confirmed under."""
    return wordings_in(_load(config_file()))


PHONES_DECLINED = "migration_phones_declined"  # {kind: {serial: wording}}: asked again under that wording, said no


def ask_again(kind: str, serial: str) -> bool:
    """`serial` is confirmed under an older wording than today's and wasn't declined under today's: asked
    again, once (a no is kept by decline_again; Esc or no answer asks next time)."""
    data = _load(config_file())
    n = wordings_in(data).get(kind, {}).get(serial)
    declined = data.get(PHONES_DECLINED)
    said = declined.get(kind) if isinstance(declined, dict) else None
    said_no = isinstance(said, dict) and said.get(serial) == PHONE_WORDING
    return n is not None and n < PHONE_WORDING and not said_no


FAST_DECLINED = "gpt_fast_declined"  # True: "don't ask again" to the fast tier's question; turning gpt_fast on clears it


def fast_declined() -> bool:
    return _load(config_file()).get(FAST_DECLINED) is True


def decline_fast(declined: bool = True) -> None:
    """Keeps (or, turning gpt_fast on, clears) the answer "don't ask again" to the fast tier's question."""
    update(lambda data: data.__setitem__(FAST_DECLINED, True) if declined else data.pop(FAST_DECLINED, None))


def decline_again(kind: str, serial: str) -> None:
    """Records a no to ask_again's question: the phone stays confirmed under its old wording, not asked again under
    today's."""
    def change(data: dict[str, object]) -> None:
        old = data.get(PHONES_DECLINED)
        old = old if isinstance(old, dict) else {}
        mine = old.get(kind)
        data[PHONES_DECLINED] = {**old, kind: {**(mine if isinstance(mine, dict) else {}), serial: PHONE_WORDING}}

    update(change)


def remove_phone(serial: str) -> bool:
    """Forgets one confirmed phone (of either kind); False when it wasn't one. Refused while a migration runs."""
    removed = []

    def change(data: dict[str, object]) -> None:
        _refuse_if_running(SETTINGS["migration_phones"])
        found = wordings_in(data)
        kept = {k: {s: n for s, n in v.items() if s != serial} for k, v in found.items()}
        if kept != found:
            removed.append(serial)
            if any(kept.values()):
                data["migration_phones"] = phones_out(kept)
            else:  # the last one: back to the default, "none yet"
                data.pop("migration_phones", None)

    try:
        update(change)
    except _Busy as busy:
        raise _refused(busy) from None
    return bool(removed)


def reset(key: str) -> None:
    def change(data: dict[str, object]) -> None:
        _refuse_if_running(SETTINGS[key])
        data.pop(key, None)

    try:
        update(change)
    except _Busy as busy:
        raise _refused(busy) from None


SYSTEM_CHANGES = "system_changes"  # in config.json: what harmonify changed outside its own folders, for uninstall


def system_changes() -> list[dict[str, object]]:
    raw = _load(config_file()).get(SYSTEM_CHANGES)
    return [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []


def record_change(what: str, undo: str, **more: object) -> None:
    """Appends one system change (what, when, how to undo it), right after it succeeded; an earlier record of the
    same `what` is replaced."""
    from datetime import datetime, timezone

    entry = {"what": what, "when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "undo": undo, **more}

    def change(data: dict[str, object]) -> None:
        old = data.get(SYSTEM_CHANGES)
        kept = [c for c in old if not (isinstance(c, dict) and c.get("what") == what)] if isinstance(old, list) else []
        data[SYSTEM_CHANGES] = [*kept, entry]

    update(change)


def remove_change(what: str) -> None:
    """Drops the record of `what`: a change recorded before it ran (a prompt that may be killed), which then didn't."""
    def change(data: dict[str, object]) -> None:
        old = data.get(SYSTEM_CHANGES)
        if isinstance(old, list):
            data[SYSTEM_CHANGES] = [c for c in old if not (isinstance(c, dict) and c.get("what") == what)]

    update(change)
