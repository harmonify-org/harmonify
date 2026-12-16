"""Windows: a Claude round's box in Windows' own process container (the mechanism of Microsoft Execution Containers,
MXC, and of Codex's Windows sandbox), called directly through processmodel.dll. The command runs as this account at
Low integrity, reads what the account reads but box.secrets(), writes only the policy's writable folders and reaches no
network. Windows builds without it (before 24H2 26100.9278, 25H2 26200.9278, 26H2 26300.9550) keep the AppContainer box.

harmonify ships and runs none of MXC's code; the specification's layout is MXC's ProcessSecurityEnvironment.fbs (MIT,
THIRD_PARTY_NOTICES.md). MXC releases after contract 1.0.0 send diagnostics without asking, so bundling one needs the
user's decision first."""

from __future__ import annotations

import functools
import os
import struct
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from harmonify.system.box import Policy

MECHANISM = "MXC"  # Windows' process container, as Microsoft names its SDK for it
SPEC_VERSION = (1, 0)  # the specification's: native deny paths need 1.0, nothing here needs 1.1
FS_DENY = 0x1  # QueryProcessSecurityEnvironmentSupport: Windows can hide paths in the container
ATTR_SECURITY_ENVIRONMENT = 0x20023  # PROC_THREAD_ATTRIBUTE_SECURITY_ENVIRONMENT: 35 | PROC_THREAD_ATTRIBUTE_INPUT
CAPABILITIES = "registryRead"  # as Codex's request: the registry readable as the account reads it
# JOB_OBJECT_UILIMIT_*, as Codex sets them (UI stays on: PowerShell needs Win32k and its desktop at start):
# no clipboard, system or display settings, desktop switch, sign-out, IME change or input injection
UI_LIMITS = 0x2 | 0x4 | 0x8 | 0x10 | 0x40 | 0x80 | 0x100 | 0x200
DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_RAMDISK = 2, 3, 6  # GetDriveTypeW: the local volumes it reads (never a share)


class _Flat:
    """A FlatBuffer written front to back, as Windows reads the specification: each table's vtable before it, what its
    offsets name after it (an offset only points forward), every value at its own alignment from the start."""

    def __init__(self, ident: bytes) -> None:
        self.b = bytearray(4) + ident

    def _pad(self, n: int) -> None:
        self.b += bytes(-len(self.b) % n)

    def table(self, fields: list[tuple[int, str, Any]]) -> int:
        """`fields` are (slot, struct format, value) or (slot, "o", a write of what it names); returns its start."""
        slots = 1 + max(s for s, _, _ in fields)
        self._pad(2)
        vt = len(self.b)
        self.b += bytes(4 + 2 * slots)
        self._pad(8)
        at = len(self.b)
        self.b += struct.pack("<i", at - vt)  # where its vtable is: before it
        where, later = [0] * slots, []
        for slot, fmt, value in fields:
            self._pad(4 if fmt == "o" else 2 if fmt == "HH" else struct.calcsize("<" + fmt))
            where[slot] = len(self.b) - at
            if fmt == "o":
                later.append((len(self.b), value))
                self.b += bytes(4)
            else:
                self.b += struct.pack("<" + fmt, *(value if isinstance(value, tuple) else (value,)))
        struct.pack_into(f"<HH{slots}H", self.b, vt, 4 + 2 * slots, len(self.b) - at, *where)
        for pos, write in later:
            struct.pack_into("<I", self.b, pos, write(self) - pos)
        return at

    def string(self, s: str) -> int:
        self._pad(4)
        at, data = len(self.b), s.encode("utf-8")
        self.b += struct.pack("<I", len(data)) + data + b"\0"
        return at

    def strings(self, items: list[str]) -> int:
        self._pad(4)
        at = len(self.b)
        self.b += struct.pack("<I", len(items)) + bytes(4 * len(items))
        for i, s in enumerate(items):
            slot = at + 4 + 4 * i
            struct.pack_into("<I", self.b, slot, self.string(s) - slot)
        return at

    def done(self, root: int) -> bytes:
        struct.pack_into("<I", self.b, 0, root)
        self._pad(8)
        return bytes(self.b)


def spec(rw: Iterable[str], ro: Iterable[str], deny: Iterable[str]) -> bytes:
    """The container's ProcessSecurityEnvironment ("PSEC"); egress denied blocks every connection, loopback too
    (measured)."""
    f = _Flat(b"PSEC")
    fields: list[tuple[int, str, Any]] = [(0, "HH", SPEC_VERSION), (1, "o", lambda f: f.string(CAPABILITIES)),
                                          (3, "Q", UI_LIMITS)]
    for slot, paths in ((4, list(rw)), (5, list(ro)), (6, list(deny))):
        if paths:
            fields.append((slot, "o", lambda f, p=paths: f.strings(p)))
    egress: Callable[[_Flat], int] = lambda f: f.table([(0, "B", 0)])  # EndpointPolicy: default_action deny
    fields.append((7, "o", lambda f: f.table([(1, "o", egress)])))  # NetworkPolicy: egress
    return f.done(f.table(fields))


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes as w


@functools.cache
def _api() -> Any:
    """processmodel.dll from System32 only; OSError or AttributeError where Windows lacks it."""
    dll = ctypes.WinDLL("processmodel.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    dll.CreateProcessSecurityEnvironment.argtypes = (ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(w.HANDLE))
    dll.CreateProcessSecurityEnvironment.restype = ctypes.c_long
    dll.QueryProcessSecurityEnvironmentSupport.argtypes = (ctypes.POINTER(ctypes.c_uint64),)
    dll.QueryProcessSecurityEnvironmentSupport.restype = ctypes.c_long
    dll.CloseProcessSecurityEnvironment.argtypes = (w.HANDLE,)
    dll.CloseProcessSecurityEnvironment.restype = None
    return dll


def environment(data: bytes) -> int:
    """close() it once its processes have ended."""
    buf = ctypes.create_string_buffer(data, len(data))
    h = w.HANDLE()
    hr = _api().CreateProcessSecurityEnvironment(buf, len(data), 0, ctypes.byref(h))
    if hr < 0 or not h.value:
        raise OSError(f"Windows refused harmonify's sandbox container (HRESULT {hr & 0xFFFFFFFF:#010x})")
    return h.value


def close(h: int | None) -> None:
    if h:
        _api().CloseProcessSecurityEnvironment(h)


def volumes() -> list[str]:
    """Local volume roots, never a network share: a read-only grant of a root reaches the whole volume."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetDriveTypeW.argtypes = (w.LPCWSTR,)
    mask = k32.GetLogicalDrives()
    out = []
    for i in range(26):
        root = f"{chr(65 + i)}:\\"
        if mask & (1 << i) and k32.GetDriveTypeW(root) in (DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_RAMDISK) \
                and os.path.isdir(root):  # a card reader without a card: none
            out.append(root)
    return out


def rules(policy: Policy, held: dict[str, str] | None = None) -> tuple[list[str], list[str], list[str]]:
    """What a box of `policy` writes, reads and is denied. A read-only path inside a writable folder stays read-only
    (the more specific path wins, measured); the round's own folder is never denied, or Node and PowerShell break.
    Missing paths are left out: Windows refuses a container with a deny path whose folder is missing. `held`: real
    names already held against swaps until the container exists (windows._holding)."""
    from harmonify.system.box import program_paths, secrets

    def real(p: str | os.PathLike[str]) -> str:
        return (held or {}).get(os.path.abspath(p)) or os.path.realpath(p)

    deny = dict.fromkeys(real(p) for p in (*secrets(keep=policy.cwd), *policy.hidden) if os.path.lexists(p))
    rw = dict.fromkeys(r for p in policy.rw if os.path.isdir(r := real(p)) and r not in deny)
    fixed = dict.fromkeys(real(p) for p in policy.ro_inside_rw if os.path.exists(p))
    places = (*volumes(), *(os.environ.get(k, "") for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)",
                                                            "ProgramData")))
    ro = dict.fromkeys(r for p in (*places, *policy.ro, *policy.ro_inside_rw, *program_paths())
                       if p and os.path.exists(r := real(p)) and r not in deny and (r not in rw or r in fixed))
    return list(rw), list(ro), list(deny)


def env(policy: Policy) -> dict[str, str]:
    """SYSTEMROOT and WINDIR are needed by Winsock and the crypto API; without PATHEXT Windows PowerShell silently runs
    no program and exits 0 (measured). Windows sets no container temp folder or LOCALAPPDATA, so both get the
    round's."""
    from harmonify.system.box import windows

    out = windows._box_env(policy)
    up = {k.upper(): k for k in out}
    tmp = out.get(up.get("TMPDIR", ""), "") or str(policy.rw[0] if policy.rw else policy.cwd)
    names = ("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC")
    out = {k: os.environ[k] for k in names if k in os.environ and k not in up} | {
        k: v for k, v in out.items() if k.upper() not in ("TEMP", "TMP")} | {"TEMP": tmp, "TMP": tmp}
    if "LOCALAPPDATA" not in up:
        out["LOCALAPPDATA"] = tmp
    return out


def block(policy: Policy) -> Any:
    """env() as CreateProcessW's environment block, its temp folder made first."""
    e = env(policy)
    Path(e["TEMP"]).mkdir(parents=True, exist_ok=True)
    return ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in e.items()) + "\0")


CHECK = "import sys\nopen('ok.txt', 'w').write('ok')\ntry:\n    open(sys.argv[1], 'rb').read()\nexcept OSError:\n" \
        "    sys.exit(0)\nsys.exit(3)\n"


@functools.cache
def available() -> tuple[bool, str]:
    """Whether a round's box can be a process container here, with why not. A real one is started and checked: the
    API's presence is not enough, Windows' own feature switches decide too."""
    if sys.platform != "win32":
        return False, "Windows' process containers exist only on Windows"
    import shutil
    import tempfile

    from harmonify.system.box import Policy, windows

    try:
        flags = ctypes.c_uint64()
        if _api().QueryProcessSecurityEnvironmentSupport(ctypes.byref(flags)) < 0 or not flags.value & FS_DENY:
            return False, "this Windows can't hide a path in a process container"
        close(environment(spec([], [], [])))
    except (OSError, AttributeError) as e:
        return False, f"this Windows has no process containers ({e})"
    folder = Path(tempfile.mkdtemp(prefix="harmonify-mxc-check-"))
    try:
        (folder / "denied").mkdir()
        (folder / "denied" / "decoy.txt").write_text("decoy", encoding="utf-8")
        policy = Policy(rw=(folder / "w",), hidden=(folder / "denied",), cwd=folder / "w")
        (folder / "w").mkdir()
        code = windows.start(policy, "", "", [], [sys.executable, "-I", "-c", CHECK, str(folder / "denied" / "decoy.txt")],
                             windows.native_desktop(), stdin=False, contained=True, quiet=True)
        wrote = (folder / "w" / "ok.txt").is_file()
    except OSError as e:
        return False, f"a process container couldn't start here ({e})"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if code == 3:
        return False, "a process container could still read a path denied to it"
    if code or not wrote:
        return False, f"a process container couldn't run harmonify's check (exit {code & 0xFFFFFFFF:#x})"
    return True, ""
