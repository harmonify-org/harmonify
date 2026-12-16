"""Windows: an AppContainer box, no admin step. Two profiles per install, recorded for uninstall: NAME, and FETCH for
fetch boxes, since loopback reaches every process of one profile and a box with no network must never reach a fetch
box's port. Windows' firewall gives them no network at all, loopback included: they carry no capability of Windows'.

Access comes from entries harmonify adds: read and run on harmonify's own program for the profile; each policy folder
for a capability of its own (`_cap`) that only boxes whose policy names that folder carry, so another migration's box
can't use them. Hidden and read-only-inside-writable paths get no entry: Windows ignores deny entries in an
AppContainer's access check (measured). Boxes get a window station and desktop of their own: without them node,
PowerShell and OpenSSL fail to start (0xC0000142, measured).

subprocess.Popen can't start an AppContainer, so popen() runs a small starter (`... windows start <file> -- <argv>`)
that holds the box in a job ending with it. A fetch box also runs `... windows bridge`, which listens on a free port of
the box's 127.0.0.1 (port numbers are shared with the whole computer) and carries each connection over named pipes,
whose access list names only that box, to harmonify's proxy."""

from __future__ import annotations

import atexit
import contextlib
import functools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harmonify.system.box import (CHECK_HIDDEN, Availability, LinkedFolder, Policy, View, made, private_paths,
                                  program_paths, secrets, toolchains)

if TYPE_CHECKING:
    from harmonify.system.box import proxy

# a round's command starts its box from Claude Code's prefix, so only what that needs is imported here

MECHANISM = "AppContainer"
NAME = "Harmonify.Sandbox"  # the AppContainer profile
FETCH = ".Fetch"  # NAME + FETCH: the fetch boxes' profile
CHANGE = "appcontainer"  # system_changes' "what" is CHANGE:<profile>: record_change keeps one record per "what"
WAITING = 4  # pipe instances waiting at once: ohpm opens several connections together
SERVICE_PIPES = 4  # a round's commands its service runs at once; one more waits for a free pipe instance
PIPE_FIRST, PIPE_LOCAL_ONLY = 0x80000, 0x8  # FILE_FLAG_FIRST_PIPE_INSTANCE, PIPE_REJECT_REMOTE_CLIENTS
RIGHTS = {"ro": "RX", "rw": "M"}
# a writable grant's folders on the way to a hole: never delete, so a box can't move one aside and put a folder of its
# own where the hole was; DELETE in an entry's mask
WAY = {"M": "RD,WD,AD,REA,WEA,X,RA,WA,RC,S"}
DELETE = 0x10000
EVERY_BOX = "S-1-15-2-1"  # ALL APPLICATION PACKAGES: Windows lets every AppContainer read Windows and Program Files
NODE_BOX = Path(__file__).with_name("node_box.js")  # every node in a box loads it first (_Letters.env)
LETTERS = "ZYXWVUTSRQPONMLKJIHGFE"  # the drive letters a build's folders may get, the last ones first
DDD_REMOVE, DDD_EXACT, DDD_QUIET = 0x2, 0x4, 0x8  # DefineDosDevice: remove, only that mapping, tell no window

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes as w

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _user = ctypes.WinDLL("userenv")
    _base = ctypes.WinDLL("kernelbase", use_last_error=True)
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    P = ctypes.c_void_p
    _user.CreateAppContainerProfile.argtypes = (w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, P, w.DWORD, ctypes.POINTER(P))
    _user.CreateAppContainerProfile.restype = ctypes.c_long
    _user.DeriveAppContainerSidFromAppContainerName.argtypes = (w.LPCWSTR, ctypes.POINTER(P))
    _user.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    _user.DeleteAppContainerProfile.argtypes = (w.LPCWSTR,)
    _user.DeleteAppContainerProfile.restype = ctypes.c_long
    _base.DeriveCapabilitySidsFromName.argtypes = (w.LPCWSTR, ctypes.POINTER(P), ctypes.POINTER(w.DWORD),
                                                   ctypes.POINTER(P), ctypes.POINTER(w.DWORD))
    _adv.ConvertSidToStringSidW.argtypes = (P, ctypes.POINTER(w.LPWSTR))
    _adv.ConvertStringSidToSidW.argtypes = (w.LPCWSTR, ctypes.POINTER(P))
    _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (w.LPCWSTR, w.DWORD, ctypes.POINTER(P), P)
    _adv.FreeSid.argtypes = (P,)
    _k32.LocalFree.argtypes = (P,)
    _k32.LocalFree.restype = P
    _k32.GetCurrentProcess.restype = w.HANDLE
    _k32.GetProcessMitigationPolicy.argtypes = (w.HANDLE, ctypes.c_int, P, ctypes.c_size_t)
    _k32.GetStdHandle.restype = w.HANDLE
    _k32.DuplicateHandle.argtypes = (w.HANDLE, w.HANDLE, w.HANDLE, ctypes.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD)
    _k32.CloseHandle.argtypes = (w.HANDLE,)
    _k32.OpenThread.restype = w.HANDLE
    _k32.OpenThread.argtypes = (w.DWORD, w.BOOL, w.DWORD)
    _k32.CancelSynchronousIo.argtypes = (w.HANDLE,)
    _k32.CancelIoEx.argtypes = (w.HANDLE, P)
    _k32.DefineDosDeviceW.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR)
    _k32.QueryDosDeviceW.argtypes = (w.LPCWSTR, w.LPWSTR, w.DWORD)
    _k32.InitializeProcThreadAttributeList.argtypes = (P, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_size_t))
    _k32.UpdateProcThreadAttribute.argtypes = (P, w.DWORD, ctypes.c_size_t, P, ctypes.c_size_t, P, P)
    _k32.DeleteProcThreadAttributeList.argtypes = (P,)
    _k32.ResumeThread.argtypes = (w.HANDLE,)
    _k32.WaitForSingleObject.argtypes = (w.HANDLE, w.DWORD)
    _k32.GetExitCodeProcess.argtypes = (w.HANDLE, ctypes.POINTER(w.DWORD))
    _k32.TerminateProcess.argtypes = (w.HANDLE, w.UINT)
    _k32.CreateFileW.restype = w.HANDLE
    _k32.CreateFileW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, P, w.DWORD, w.DWORD, w.HANDLE)
    _k32.CreateNamedPipeW.restype = w.HANDLE
    _k32.CreateNamedPipeW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, P)
    _k32.ConnectNamedPipe.argtypes = (w.HANDLE, P)
    _k32.DisconnectNamedPipe.argtypes = (w.HANDLE,)
    _k32.FlushFileBuffers.argtypes = (w.HANDLE,)
    _k32.PeekNamedPipe.argtypes = (w.HANDLE, P, w.DWORD, P, P, P)
    _k32.ReadFile.argtypes = (w.HANDLE, P, w.DWORD, ctypes.POINTER(w.DWORD), P)
    _k32.WriteFile.argtypes = (w.HANDLE, P, w.DWORD, ctypes.POINTER(w.DWORD), P)
    _u32.CreateWindowStationW.restype = w.HANDLE
    _u32.CreateWindowStationW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, P)
    _u32.CreateDesktopW.restype = w.HANDLE
    _u32.CreateDesktopW.argtypes = (w.LPCWSTR, P, P, w.DWORD, w.DWORD, P)
    _u32.GetProcessWindowStation.restype = w.HANDLE
    _u32.OpenWindowStationW.restype = w.HANDLE
    _u32.OpenWindowStationW.argtypes = (w.LPCWSTR, w.BOOL, w.DWORD)
    _u32.SetProcessWindowStation.argtypes = (w.HANDLE,)
    _u32.CloseDesktop.argtypes = (w.HANDLE,)
    _u32.CloseWindowStation.argtypes = (w.HANDLE,)
    _u32.GetUserObjectInformationW.argtypes = (w.HANDLE, ctypes.c_int, P, w.DWORD, ctypes.POINTER(w.DWORD))
    _adv.GetSecurityInfo.argtypes = (w.HANDLE, ctypes.c_int, w.DWORD, P, P, P, P, ctypes.POINTER(P))
    _adv.SetSecurityInfo.argtypes = (w.HANDLE, ctypes.c_int, w.DWORD, P, P, P, P)
    _adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = (P, w.DWORD, w.DWORD, ctypes.POINTER(w.LPWSTR),
                                                                         P)
    _adv.GetSecurityDescriptorDacl.argtypes = (P, ctypes.POINTER(w.BOOL), ctypes.POINTER(P), ctypes.POINTER(w.BOOL))
    _adv.GetSecurityDescriptorSacl.argtypes = (P, ctypes.POINTER(w.BOOL), ctypes.POINTER(P), ctypes.POINTER(w.BOOL))
    _adv.InitializeAcl.argtypes = (P, w.DWORD, w.DWORD)
    _nt = ctypes.WinDLL("ntdll")

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", w.USHORT), ("MaximumLength", w.USHORT), ("Buffer", w.LPWSTR)]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [("Length", w.ULONG), ("RootDirectory", w.HANDLE), ("ObjectName", ctypes.POINTER(_UnicodeString)),
                    ("Attributes", w.ULONG), ("SecurityDescriptor", P), ("SecurityQualityOfService", P)]

    _nt.NtOpenSymbolicLinkObject.argtypes = (ctypes.POINTER(w.HANDLE), w.DWORD, ctypes.POINTER(_ObjectAttributes))
    _nt.NtOpenSymbolicLinkObject.restype = w.ULONG

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", P), ("Attributes", w.DWORD)]

    class _SecurityCapabilities(ctypes.Structure):
        _fields_ = [("AppContainerSid", P), ("Capabilities", ctypes.POINTER(_SidAndAttributes)),
                    ("CapabilityCount", w.DWORD), ("Reserved", w.DWORD)]

    class _StartupInfo(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
                    ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                    ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                    ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD), ("lpReserved2", P),
                    ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE)]

    class _StartupInfoEx(ctypes.Structure):
        _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", P)]

    class _ProcessInformation(ctypes.Structure):
        _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", P), ("bInheritHandle", w.BOOL)]

    _k32.CreateProcessW.argtypes = (w.LPCWSTR, w.LPWSTR, P, P, w.BOOL, w.DWORD, P, w.LPCWSTR,
                                    ctypes.POINTER(_StartupInfoEx), ctypes.POINTER(_ProcessInformation))

HRESULT_EXISTS = -2147024713  # 0x800700B7, ERROR_ALREADY_EXISTS as an HRESULT
SE_GROUP_ENABLED = 0x4
EXTENDED_STARTUPINFO, SUSPENDED, NO_WINDOW, UNICODE_ENV = 0x80000, 0x4, 0x08000000, 0x400
ATTR_SECURITY_CAPABILITIES, ATTR_HANDLE_LIST = 0x20009, 0x20002
STARTF_USESTDHANDLES, INFINITE, STILL_ACTIVE = 0x100, 0xFFFFFFFF, 259
# a station's own rights, and READ_CONTROL and WRITE_DAC: _let_in reads and changes the access list of one this sign-in
# made earlier, whose own list (naming another profile) Windows keeps when it is opened again
WINSTA_ALL, DESKTOP_ALL = 0x37F | 0x20000 | 0x40000, 0x1FF
# where the account may make no station (a standard account's scheduled task or SSH sign-in), the box gets these rights
# on the sign-in's own station: the least node and PowerShell start with (READ_CONTROL, read attributes, global atoms;
# measured), so no clipboard, screen or desktop listing
STATION_RIGHTS = 0x20022
SHARED_STATION = 0x20000 | 0x40000 | 0x8  # READ_CONTROL, WRITE_DAC, WINSTA_CREATEDESKTOP
WRITE_OWNER = 0x80000  # what setting a station's label needs too
UOI_NAME, SE_KERNEL_OBJECT, SE_WINDOW_OBJECT, DACL_INFO, LABEL_INFO = 2, 6, 7, 0x4, 0x10
# a trusted native host's sandbox (Codex's MXC) gives each command its own AppContainer SID: its desktop names every
# restricted AppContainer, and it and its station carry a Low label (measured)
RESTRICTED_PACKAGES, LOW_LABEL = "S-1-15-2-2", "S:(ML;;NW;;;LW)"
LINK_QUERY = "0x1"  # SYMBOLIC_LINK_QUERY, as an SDDL right
PROFILE = "{5E6C858F-0E22-4760-9AFE-EA3317B67173}"  # FOLDERID_Profile
# the starter's words when Windows gave this sign-in no desktop for the box (available() looks for them): such a sign-in
# stops before a migration starts
NO_DESKTOP = "Windows gave this sign-in no desktop for harmonify's sandbox"


def _sid_text(sid: Any) -> str:
    text = w.LPWSTR()
    if not _adv.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return text.value or ""
    finally:
        _k32.LocalFree(ctypes.cast(text, P))


def _sid(text: str) -> Any:
    """The caller LocalFrees it."""
    p = P()
    if not _adv.ConvertStringSidToSidW(text, ctypes.byref(p)):
        raise ctypes.WinError(ctypes.get_last_error())
    return p


def profile(name: str = "") -> str:
    """The SID of harmonify's AppContainer profile, made when missing and recorded for uninstall (CHANGE)."""
    name = name or NAME
    sid = P()
    made = _user.CreateAppContainerProfile(name, name, "harmonify's sandbox", None, 0, ctypes.byref(sid))
    if made == HRESULT_EXISTS:
        hr = _user.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid))
    else:
        hr = made
    if hr != 0:
        raise OSError(f"Windows refused harmonify's sandbox profile {name} (HRESULT {hr & 0xFFFFFFFF:#010x})")
    try:
        text = _sid_text(sid)
    finally:
        _adv.FreeSid(sid)
    record(name)  # also one made before but not on record (a settings folder made again)
    return text


def record(name: str) -> None:
    from harmonify import config

    if not any(c.get("what") == f"{CHANGE}:{name}" for c in config.system_changes()):
        config.record_change(f"{CHANGE}:{name}", "harmonify uninstall deletes it", name=name)


def delete_profile(name: str) -> int:
    """Windows removes its firewall rules with it. Its HRESULT, 0 when done or already gone."""
    hr = _user.DeleteAppContainerProfile(name) & 0xFFFFFFFF
    return 0 if hr == 0x80070002 else hr  # not found: gone already


def capability(name: str) -> str:
    """Any app may carry a capability; it opens only what an access list names it in."""
    groups, ngroups, sids, nsids = P(), w.DWORD(), P(), w.DWORD()
    if not _base.DeriveCapabilitySidsFromName(name, ctypes.byref(groups), ctypes.byref(ngroups), ctypes.byref(sids),
                                              ctypes.byref(nsids)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return _sid_text(ctypes.cast(sids, ctypes.POINTER(P))[0])
    finally:
        for arr, n in ((groups, ngroups.value), (sids, nsids.value)):
            for i in range(n):
                _k32.LocalFree(ctypes.cast(arr, ctypes.POINTER(P))[i])
            _k32.LocalFree(arr)


def _real(p: Path) -> str:
    return os.path.normcase(os.path.realpath(p))


def _cap(path: Path, access: str) -> str:
    import hashlib

    return capability(f"harmonify.box.{access}.{hashlib.sha256(_real(path).encode()).hexdigest()[:32]}")


def _inside(p: Path, folder: Path) -> bool:
    a, b = _real(p), _real(folder)
    return a != b and a.startswith(b.rstrip("\\") + "\\")


class _Letters(View):
    def __init__(self, mapped: list[tuple[str, str]]) -> None:
        self.mapped = sorted(mapped, key=lambda m: -len(m[1]))  # (letter, real folder), an inner folder before its own

    def __call__(self, path: Path) -> Path:
        real = Path(os.path.realpath(path))
        for d, f in self.mapped:
            if real.is_relative_to(f):
                return Path(d + "\\", real.relative_to(f))
        return path

    def env(self) -> dict[str, str]:
        return {"NODE_OPTIONS": f'--require "{self(NODE_BOX).as_posix()}"',
                "HARMONIFY_DRIVES": "|".join(d + f for d, f in self.mapped)}  # node_box.js puts realpaths back on them

    def back(self, text: str) -> str:
        for d, f in self.mapped:
            text = re.sub(rf"(?<![\w]){d[0]}:([\\/])", lambda m, f=f: (f if m[1] == "\\" else f.replace("\\", "/")) + m[1],
                          text, flags=re.IGNORECASE)
        return text

    def text(self, text: str) -> str:
        for d, f in self.mapped:  # an inner folder first, written with either slash
            for real, sep in ((f, "\\"), (f.replace("\\", "/"), "/")):
                text = re.sub(re.escape(real) + r"(?=([\\/])|$|[;,\"' ])", lambda m, d=d, sep=sep: d if m[1] else d + sep,
                              text, flags=re.IGNORECASE)
        return text


@contextlib.contextmanager
def letters(folders: Iterable[Path]) -> Iterator[View]:
    """`folders` (and harmonify's package, which holds NODE_BOX) each on a free drive letter of this sign-in while
    this lasts, as subst does. node and cmd in a box fail on a drive whose root they can't read, and only app silos may
    read C:\\'s root; a letter's root is the folder itself (measured). A box can't add, change or remove a letter
    (measured). Callers hold the build lock, so two builds never pick the same letter."""
    taken: list[tuple[str, str]] = []
    kept: list[tuple[str, str]] = []
    buf = ctypes.create_unicode_buffer(1024)
    sids = [profile(NAME), profile(NAME + FETCH)]  # a build runs both: Gradle's box fetches, some of hvigor's don't

    def names(c: str) -> str | None:  # what letter `c` names now, None: nothing (ERROR_FILE_NOT_FOUND)
        return buf.value if _k32.QueryDosDeviceW(c + ":", buf, len(buf)) else (
            None if ctypes.get_last_error() == 2 else "?")

    try:
        for f in dict.fromkeys(_lettered(os.path.realpath(p), sids) for p in (*folders, Path(__file__).parents[2])):
            # one a killed build left (it goes at sign-out) is used as it is: they never pile up to the last letter
            if d := next((c + ":" for c in LETTERS if names(c) == "\\??\\" + f), None):
                kept.append((d, f))
            else:
                d = next((c + ":" for c in LETTERS if names(c) is None), None)
                if d is None:
                    raise OSError("harmonify's sandbox found no free drive letter for the build")
                if not _k32.DefineDosDeviceW(DDD_QUIET, d, f):
                    raise ctypes.WinError(ctypes.get_last_error())
                taken.append((d, f))
            _let_query(d, sids)
        yield _Letters(taken + kept)
    finally:
        for d, f in taken:
            _k32.DefineDosDeviceW(DDD_REMOVE | DDD_EXACT | DDD_QUIET, d, f)


def _lettered(f: str, sids: list[str]) -> str:
    """The folder lettered for `f`: its parent where the boxes may read it, so `f` is never a drive's root, which a tool
    may take for no folder at all (Gradle 7's JavaToolchain, measured); else `f` itself."""
    from harmonify import toolchain

    parent = os.path.dirname(f)
    if parent == f:
        return f
    if _every_box_reads(Path(parent)):
        return parent
    tools = os.path.realpath(toolchain.tools_dir())
    if parent == tools or _inside(Path(parent), Path(tools)):
        h, _, _ = _self(parent, SET[DACL_INFO])
        try:
            for sid in sids:  # the folder only: what is in it keeps its own grants
                _change(h, DACL_INFO, lambda s, sid=sid: _granted(s, sid, MASK["RX"], True, False))
        finally:
            _k32.CloseHandle(h)
        return parent
    return f


def _let_query(d: str, sids: list[str]) -> None:
    """Lets the boxes query letter `d`'s link, which DefineDosDevice gives only the account, administrators and SYSTEM:
    without it GetVolumeInformationW fails on the letter's root in a box, and so does Java's File.createTempFile
    (measured). A box learns nothing new and still can't change or remove the letter."""
    name = "\\??\\" + d
    oa = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), None,
                           ctypes.pointer(_UnicodeString(len(name) * 2, len(name) * 2, name)), 0x40, None, None)
    h = w.HANDLE()
    # READ_CONTROL, WRITE_DAC
    if status := _nt.NtOpenSymbolicLinkObject(ctypes.byref(h), 0x20000 | 0x40000, ctypes.byref(oa)):
        raise OSError(0, f"harmonify's sandbox can't open drive letter {d}'s link (NTSTATUS {status:#010x})")
    try:
        for sid in sids:
            _let_in(h.value, sid, LINK_QUERY, SE_KERNEL_OBJECT, f"drive letter {d}")
    finally:
        _k32.CloseHandle(h)


def _icacls(path: Path, *args: str) -> None:
    """icacls on `path` itself: only for harmonify's own program (box.program_paths), where no box writes."""
    from harmonify.system import win32

    r = subprocess.run([os.path.join(win32.system_dir(), "icacls.exe"), os.path.realpath(path), *args, "/q"],
                       stdin=subprocess.DEVNULL, capture_output=True, encoding="oem", errors="replace")
    if r.returncode:
        raise OSError(f"harmonify couldn't let its sandbox use {path}: {(r.stdout + r.stderr).strip()[:300]}")


class EntryRefused(OSError):
    """A file of harmonify's own that a box can't start without refused the box's entry (_ensure)."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"harmonify couldn't give its sandbox access to {path}: {reason}")
        self.path, self.reason = path, reason


_ENSURED: set[tuple[str, str, tuple[str, ...]]] = set()  # (program folder, sid, files lacking) already walked for


def _ensure(path: Path, sid: str, rights: str, needs: tuple[Path, ...] = ()) -> None:
    """An entry allowing `sid` `rights` on harmonify's own `path`, inherited by everything in it, unless present already
    and on each of `needs`. An update's files can keep access lists that take nothing from their folder (measured), so
    then each file gets the entry itself, never following a link. Once per folder and process: a file that refuses
    (another owner's, an antivirus lock) is named once; one a box can't start without stops the box."""
    from harmonify.system import win32

    def holds(p: Path) -> bool:
        return any(kind == win32.ALLOWED_ACE and s == sid for kind, _, s, _ in win32.entries(p))

    mine = [f for kind, f, s, _ in win32.entries(path) if kind == win32.ALLOWED_ACE and s == sid]
    folder = os.path.isdir(path)
    lacking = [n for n in needs if not holds(n)]
    if mine and not lacking and (not folder or any(f & win32.INHERITS or f & win32.INHERITED for f in mine)):
        return
    key = (os.path.normcase(os.path.abspath(path)), sid, tuple(sorted(os.path.normcase(str(n)) for n in lacking)))
    first = key not in _ENSURED
    if first:
        _ENSURED.add(key)
        try:
            _icacls(path, "/grant", f"*{sid}:{'(OI)(CI)' if folder else ''}({rights})")
        except OSError as e:  # one file in it that refused: the rest has it, and the walk below tries that one again
            if not any(kind == win32.ALLOWED_ACE and s == sid for kind, _, s, _ in win32.entries(path)):
                raise
            LOG.warning(str(e))
        if folder and any(not holds(n) for n in lacking):  # once per such update
            with _held_at(path, (), SET[DACL_INFO]) as (h, _, real):
                _down(h, real, DACL_INFO, lambda s, f: _granted(s, sid, MASK[rights], f, True), strict=False,
                      every=True)
    still = [n for n in lacking if not holds(n)]
    if still and first:
        LOG.warning(f"harmonify's sandbox couldn't give its box an entry on {', '.join(map(str, still))}")
    for n in (n for n in still if n.suffix.lower() != ".pth"):
        try:  # once more through its own handle, for Windows' own error (the walk skips what refuses it)
            with _held_at(n, (), SET[DACL_INFO]) as (h, _, _):
                _change(h, DACL_INFO, lambda s: _granted(s, sid, MASK[rights], False, True))
        except OSError as e:
            raise EntryRefused(n, e.strerror or str(e)) from e


# Security is set through handles, never by a path: each thing is opened by its own name (a link is never followed) and
# each folder held without delete sharing from the writable folder down, so nothing can be swapped for a link meanwhile.
# SetKernelObjectSecurity passes nothing on by a path, unlike icacls and SetSecurityInfo.
MASK = {"RX": 0x1200A9, "M": 0x1301BF, WAY["M"]: 0x1201BF}  # icacls' rights as access masks
READ_CONTROL, WRITE_DAC = 0x20000, 0x40000
SET = {DACL_INFO: READ_CONTROL | WRITE_DAC, LABEL_INFO: READ_CONTROL | WRITE_OWNER}
SE_FILE_OBJECT = 1

if sys.platform == "win32":
    _adv.SetKernelObjectSecurity.argtypes = (w.HANDLE, w.DWORD, P)
    _adv.GetKernelObjectSecurity.argtypes = (w.HANDLE, w.DWORD, P, w.DWORD, ctypes.POINTER(w.DWORD))
    _adv.InitializeSecurityDescriptor.argtypes = (P, w.DWORD)
    _adv.SetSecurityDescriptorDacl.argtypes = (P, w.BOOL, P, w.BOOL)
    _adv.SetSecurityDescriptorSacl.argtypes = (P, w.BOOL, P, w.BOOL)
    _adv.GetSecurityDescriptorControl.argtypes = (P, ctypes.POINTER(w.WORD), ctypes.POINTER(w.DWORD))
    _adv.SetSecurityDescriptorControl.argtypes = (P, w.WORD, w.WORD)


def _parse(sddl: str) -> tuple[str, list[list[str]]]:
    """An access list's or label's SDDL as its head ("D:PAI", "S:") and its entries, each split at ";"."""
    head, _, rest = sddl.partition("(")
    return head, [a.split(";") for a in re.findall(r"\(([^()]*)\)", "(" + rest)] if rest else []


def _sddl_text(head: str, aces: list[list[str]]) -> str:
    return head + "".join("(" + ";".join(a) + ")" for a in aces)


def _flags(ace: list[str]) -> set[str]:
    return {ace[1][i:i + 2] for i in range(0, len(ace[1]), 2)}


def _mask(ace: list[str]) -> int:
    try:
        return int(ace[2], 0)
    except ValueError:  # a named right (FA, FR, ...): never one harmonify writes
        return -1


def _granted(sddl: str, sid: str, mask: int, folder: bool, inherit: bool) -> str:
    """`sddl` with `mask` as `sid`'s only own entry, unless it is so already or inherits the same."""
    head, aces = _parse(sddl)
    flags = "OICI" if inherit and folder else ""
    own = [a for a in aces if a[-1] == sid and "ID" not in _flags(a)]
    if [(a[1], _mask(a)) for a in own] == [(flags, mask)]:
        return sddl
    if inherit and any(a[-1] == sid and "ID" in _flags(a) and _mask(a) == mask and (not folder or {"OI", "CI"} <=
                                                                                     _flags(a)) for a in aces):
        return sddl
    rest = [a for a in aces if a not in own]
    i = next((k for k, a in enumerate(rest) if "ID" in _flags(a)), len(rest))  # own entries before inherited ones
    return _sddl_text(head, [*rest[:i], ["A", flags, hex(mask), "", "", sid], *rest[i:]])


def _passed(sddl: str, sid: str, mask: int, folder: bool, through: bool = False) -> str | None:
    """`sddl` with `sid`'s entry inherited, as Windows passes it on; None when it is protected, unless `through` (a
    read-only folder read whole, a tool's private folders too) gives it the entry as its own."""
    head, aces = _parse(sddl)
    if "P" in head[2:].replace("AI", "").replace("AR", ""):
        return _granted(sddl, sid, mask, folder, True) if through else None
    rest = [a for a in aces if not (a[-1] == sid and "ID" in _flags(a))]
    return _sddl_text(head, [*rest, ["A", "OICIID" if folder else "ID", hex(mask), "", "", sid]])


def _without(sddl: str, sids: Iterable[str], inherited: bool) -> str | None:
    """None when it is protected and only inherited entries go."""
    head, aces = _parse(sddl)
    if inherited and "P" in head[2:].replace("AI", "").replace("AR", ""):
        return None
    gone = set(sids)
    return _sddl_text(head, [a for a in aces if not (a[-1] in gone and (not inherited or "ID" in _flags(a)))])


def _sddl(h: int, info: int) -> str:
    """GetKernelObjectSecurity, never GetSecurityInfo: that one misreports inherited entries and protection on a
    descriptor not marked as inheriting automatically (measured)."""
    n = w.DWORD()
    _adv.GetKernelObjectSecurity(h, info, None, 0, ctypes.byref(n))
    sd, text = ctypes.create_string_buffer(max(n.value, 1)), w.LPWSTR()
    if not _adv.GetKernelObjectSecurity(h, info, sd, n, ctypes.byref(n)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not _adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, info, ctypes.byref(text), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return text.value or ""
    finally:
        _k32.LocalFree(ctypes.cast(text, P))


def _put(h: int, sddl: str, info: int) -> None:
    """On what `h` is open on only: SetKernelObjectSecurity passes nothing on by a path."""
    made = _descriptor(sddl if _parse(sddl)[1] or info == DACL_INFO else "D:")
    try:
        present, defaulted, acl = w.BOOL(), w.BOOL(), P()
        get = _adv.GetSecurityDescriptorDacl if info == DACL_INFO else _adv.GetSecurityDescriptorSacl
        get(made, ctypes.byref(present), ctypes.byref(acl), ctypes.byref(defaulted))
        empty = ctypes.create_string_buffer(8)
        if not acl.value and info == LABEL_INFO:
            _adv.InitializeAcl(empty, len(empty), 2)  # ACL_REVISION: an empty label list removes the label
            acl = ctypes.cast(empty, P)
        sd = ctypes.create_string_buffer(64)  # SECURITY_DESCRIPTOR, absolute (40 bytes on 64-bit Windows)
        _adv.InitializeSecurityDescriptor(sd, 1)
        if info == DACL_INFO:
            _adv.SetSecurityDescriptorDacl(sd, True, acl, False)
            control, revision = w.WORD(), w.DWORD()
            _adv.GetSecurityDescriptorControl(made, ctypes.byref(control), ctypes.byref(revision))
            marks = control.value & (0x1000 | 0x400)  # SE_DACL_PROTECTED, SE_DACL_AUTO_INHERITED
            _adv.SetSecurityDescriptorControl(sd, 0x1000 | 0x400, marks)
        else:
            _adv.SetSecurityDescriptorSacl(sd, True, acl, False)
        if not _adv.SetKernelObjectSecurity(h, info, sd):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _k32.LocalFree(made)


def _self(path: str, access: int, under: str = "") -> tuple[int, int, str]:
    """`path` opened by its own name, never followed; a folder held without delete sharing, with its real path ('' for
    anything else). What it opens must lie under `under` (else ELOOP)."""
    import errno

    from harmonify.system import win32

    flags = win32.FLAG_BACKUP_SEMANTICS | win32.FLAG_OPEN_REPARSE_POINT
    h = win32._open(path, win32.FILE_READ_ATTRIBUTES | access, 7, win32.OPEN_EXISTING, flags)
    try:
        attrs = win32._attributes(h, path)
        if not attrs & win32.ATTR_DIRECTORY or attrs & win32.ATTR_REPARSE_POINT:
            # a held empty folder can still be turned into a junction in place (win32.open_in): the file is checked
            if under and not win32.final_path(h, path).startswith(under.rstrip("\\") + "\\"):
                raise OSError(errno.ELOOP, "reached through a link or junction, never followed", path)
            return h, attrs, ""
        # list and traverse rights make Windows check sharing (ReOpenFile refuses them, measured), so the folder is
        # opened again by its name and must be the same one
        held = win32._open(path, win32.FOLDER_HOLD | access, win32.SHARE_READ | win32.SHARE_WRITE, win32.OPEN_EXISTING,
                           flags)
        try:
            real = win32.final_path(held, path)
            if real != win32.final_path(h, path) or win32._attributes(held, path) & win32.ATTR_REPARSE_POINT:
                raise OSError(errno.ELOOP, "swapped while harmonify opened it, never followed", path)
        except BaseException:
            _k32.CloseHandle(held)
            raise
    except BaseException:
        _k32.CloseHandle(h)
        raise
    _k32.CloseHandle(h)
    try:
        if under and not real.startswith(under.rstrip("\\") + "\\"):
            raise OSError(errno.ELOOP, "reached through a link or junction, never followed", path)
        return held, attrs, real
    except BaseException:
        _k32.CloseHandle(held)
        raise


def _sddl_of(path: Path, info: int = DACL_INFO) -> str:
    h, _, _ = _self(os.path.abspath(path), READ_CONTROL)
    try:
        return _sddl(h, info)
    finally:
        _k32.CloseHandle(h)


@contextlib.contextmanager
def _held_at(path: Path, tops: Iterable[Path], access: int) -> Iterator[tuple[int, int, str]]:
    """`path` opened as _self does, each folder down to it from its writable folder held while this lasts; a link on
    the way is refused (ELOOP)."""
    import errno

    from harmonify.system import win32

    def given(p: object) -> str:  # never by where it leads now: a folder on its way may be a junction this moment
        return os.path.normcase(os.path.abspath(p))

    top = next((Path(t) for t in tops if given(path) == given(t)
                or given(path).startswith(given(t).rstrip("\\") + "\\")), None)
    parts = Path(os.path.abspath(path)).relative_to(os.path.abspath(top)).parts if top is not None else ()
    with contextlib.ExitStack() as stack:
        under = ""
        if parts:
            folder, under = stack.enter_context(win32.held(os.path.abspath(top), parts[:-1], False))
            name = os.path.join(folder, parts[-1])
        else:
            name = os.path.abspath(path)
        h, attrs, real = _self(name, access, under)
        stack.callback(_k32.CloseHandle, h)
        if attrs & win32.ATTR_REPARSE_POINT:
            raise OSError(errno.ELOOP, "a link or junction, never followed", str(path))
        yield h, attrs, real


def _change(h: int, info: int, change: Callable[[str], str | None]) -> bool:
    old = _sddl(h, info)
    new = change(old)
    if new is None or new == old:
        return False
    _put(h, new, info)
    return True


def _down(h: int, real: str, info: int, change: Callable[[str, bool], str | None], strict: bool,
          every: bool = False) -> None:
    """Everything in the held folder `real` gets change(its SDDL, is folder) through its own handle, a link on itself
    only. What `change` leaves stays, with what is in it unless `every`. One that can't be changed is left unless
    `strict`. A folder turned into a link meanwhile stops it (ELOOP)."""
    import errno

    from harmonify.system import win32

    with os.scandir(real) as it:
        names = [e.name for e in it]
    for name in names:
        p = real.rstrip("\\") + "\\" + name
        try:
            c, attrs, sub = _self(p, SET[info], real)
        except FileNotFoundError:
            continue
        except OSError as e:
            if strict or e.errno == errno.ELOOP:
                raise
            continue
        try:
            if win32._attributes(h, real) & win32.ATTR_REPARSE_POINT:  # its folder is a link now: never followed
                raise OSError(errno.ELOOP, "turned into a link or junction while harmonify set it up", real)
            folder = bool(attrs & win32.ATTR_DIRECTORY)
            try:
                changed = _change(c, info, lambda s, folder=folder: change(s, folder))
            except OSError:
                if strict:
                    raise
                continue
            if sub and (changed or every):
                _down(c, sub, info, change, strict, every)
        finally:
            _k32.CloseHandle(c)


def _each(path: Path, tops: Iterable[Path], info: int, own: Callable[[str, bool], str | None],
          passed: Callable[[str, bool], str | None], strict: bool = True) -> bool:
    """`path` gets own(...) and, when that changed it, everything in it passed(...); whether it changed."""
    from harmonify.system import win32

    with _held_at(path, tops, SET[info]) as (h, attrs, real):
        folder = bool(attrs & win32.ATTR_DIRECTORY)
        if not _change(h, info, lambda s: own(s, folder)):
            return False
        if real:
            _down(h, real, info, passed, strict)
        return True


def _grant_tree(top: Path, sid: str, rights: str, holes: list[Path], cut: Iterable[Path] = (),
                tops: Iterable[Path] = (), through: bool = False) -> None:
    """`sid` gets `rights` on `top` and everything in it except `holes`: Windows ignores an AppContainer's deny entries
    (measured), so what it mustn't use simply gets nothing. Never through a link. On the way to a hole each folder's
    entry stays its own and each other thing in it gets one. `through`: a read-only folder read whole, private
    folders too, mended at every start (_mend)."""
    with _held_at(top, (*tops, top), SET[DACL_INFO]) as (h, attrs, real):
        _grant_in(h, attrs, real, sid, MASK[rights], [x for x in holes if _inside(x, top)], tuple(cut), through)


def _grant_in(h: int, attrs: int, real: str, sid: str, mask: int, holes: list[Path], cut: tuple[Path, ...],
              through: bool = False) -> None:
    import errno

    from harmonify.system import win32

    folder = bool(attrs & win32.ATTR_DIRECTORY)
    inner = [x for x in holes if real and _inside_real(x, real)]
    if not inner:
        if _change(h, DACL_INFO, lambda s: _granted(s, sid, mask, folder, True)) and real:
            _down(h, real, DACL_INFO, lambda s, f: _passed(s, sid, mask, f, through), strict=False)
        elif real and through:
            _mend(real, sid, mask)
        return
    if _change(h, DACL_INFO, lambda s: _granted(s, sid, mask & ~DELETE, folder, False)):
        # an earlier grant passed it on to a hole, or let it be moved
        _down(h, real, DACL_INFO, lambda s, f: _without(s, (sid,), True), strict=True)
    skip = {os.path.normcase(_real(x)) for x in (*inner, *cut)}
    with os.scandir(real) as it:
        names = [e.name for e in it]
    for name in names:
        p = real.rstrip("\\") + "\\" + name
        if os.path.normcase(_plain(p)) in skip:
            continue
        try:
            c, cattrs, sub = _self(p, SET[DACL_INFO], real)
        except FileNotFoundError:
            continue
        try:
            if win32._attributes(h, real) & win32.ATTR_REPARSE_POINT:
                raise OSError(errno.ELOOP, "turned into a link or junction while harmonify set it up", real)
            if cattrs & win32.ATTR_REPARSE_POINT:
                continue  # never through a link: neither it nor what it leads to gets anything
            _grant_in(c, cattrs, sub, sid, mask, inner, cut, through)
        finally:
            _k32.CloseHandle(c)


def _mend(real: str, sid: str, mask: int, depth: int = 2) -> None:
    """What within `depth` levels of the read-only folder `real` has no entry for `sid` gets it: a tool installed later
    keeps private folders and the access lists it was unpacked with. Never through a link."""
    from harmonify.system import win32

    with os.scandir(real) as it:
        names = [e.name for e in it]
    for name in names:
        p = real.rstrip("\\") + "\\" + name
        try:
            c, attrs, sub = _self(p, SET[DACL_INFO], real)
        except OSError:
            continue
        try:
            if attrs & win32.ATTR_REPARSE_POINT:
                continue
            folder = bool(attrs & win32.ATTR_DIRECTORY)
            if not any(a[-1] == sid for a in _parse(_sddl(c, DACL_INFO))[1]):
                if _change(c, DACL_INFO, lambda s, folder=folder: _passed(s, sid, mask, folder, True)) and sub:
                    _down(c, sub, DACL_INFO, lambda s, f: _passed(s, sid, mask, f, True), strict=False)
            elif sub and depth > 1:
                _mend(sub, sid, mask, depth - 1)
        except OSError:
            continue
        finally:
            _k32.CloseHandle(c)


def _plain(real: str) -> str:
    """A real path as final_path gives it (\\\\?\\c:\\...), as _real gives one (c:\\...)."""
    if real.startswith("\\\\?\\UNC\\"):
        return "\\\\" + real[8:]
    return real[4:] if real.startswith("\\\\?\\") else real


def _inside_real(p: Path, real: str) -> bool:
    a, b = _real(p), _plain(real)
    return a != b and a.startswith(b.rstrip("\\") + "\\")


PROGRAM = "harmonify.box.program"  # the capability every box reads harmonify's own program with


def unpackage() -> None:
    """Removes the profiles' app package SIDs from harmonify's own program: a file with such an entry is unreadable at
    Low integrity (measured), so harmonify's Python wouldn't start in the older-Windows box."""
    from harmonify.system import win32

    packages = set()
    for name in (NAME, NAME + FETCH):
        sid = P()
        if _user.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid)) == 0:
            try:
                packages.add(_sid_text(sid))
            finally:
                _adv.FreeSid(sid)
    for p in program_paths():
        if not p.exists() or not any(s in packages for _, _, s, _ in win32.entries(p)):
            continue
        with _held_at(p, (), SET[DACL_INFO]) as (h, _, real):
            _change(h, DACL_INFO, lambda s: _without(s, packages, False))
            if real:
                _down(h, real, DACL_INFO, lambda s, f: _without(s, packages, False), strict=False, every=True)


def _every_box_reads(path: Path) -> bool:
    """Whether Windows already lets every AppContainer read `path` (Program Files, a JDK or Python installed there):
    no entry of harmonify's is needed, nor could a standard account add one."""
    from harmonify.system import win32

    return any(kind == win32.ALLOWED_ACE and sid == EVERY_BOX for kind, _, sid, _ in win32.entries(path))


def usable(path: Path) -> bool:
    """Whether a box can be given `path` to read: every box reads it already, or this account may add an entry to it
    (a standard account can't on an administrator's folder outside Program Files)."""
    if not os.path.exists(path) or _every_box_reads(path) or _reads(path):
        return True
    try:
        h, _, _ = _self(os.path.abspath(path), SET[DACL_INFO])
    except PermissionError:
        return False
    _k32.CloseHandle(h)
    return True


def _reads(path: Path) -> bool:
    """Whether `path` already passes its box capability's read entry on, given by an administrator or an earlier
    grant."""
    from harmonify.system import win32

    cap = _cap(path, "ro")
    return any(kind == win32.ALLOWED_ACE and sid == cap and flags & win32.INHERITS and mask & MASK["RX"] == MASK["RX"]
               for kind, flags, sid, mask in win32.entries(path))


def _unusable(path: Path) -> str:
    from harmonify.messages import t
    from harmonify.toolchain import paths

    if paths.java(path).is_file():
        return t("box.java_admin", path=path)
    return (f"harmonify's sandbox can't use {path}: only an administrator can give the sandbox access to that "
            "folder")


def grant(policy: Policy, sid: str, *, finder: bool = True) -> list[str]:
    """Adds the entries `policy` needs (each once); the capabilities a box of it carries. `finder`: also every
    toolchain box.toolchains finds (the build box)."""
    import importlib.util
    import sysconfig

    import harmonify
    import harmonify_tools

    # what a box opens first of harmonify's own, the .pth files and psutil's compiled part: uv links them from its
    # cache with the cache's own entries ("DLL load failed while importing _psutil_windows: Access is denied")
    spec = importlib.util.find_spec("psutil")
    needs = [Path(sys.executable), Path(harmonify.__file__), Path(harmonify_tools.__file__),
             *Path(sysconfig.get_paths()["purelib"]).glob("*.pth"),
             *(Path(spec.origin).parent.glob("_psutil_windows*.pyd") if spec and spec.origin else ())]
    program = capability(PROGRAM)
    for p in program_paths():  # the tools a box uses are in its policy, wherever they are configured
        if p.exists() and not _every_box_reads(p):
            _ensure(p, program, "RX", needs=tuple(n for n in needs if _inside(n, p)))
    unpackage()
    caps: list[str] = [program]
    # harmonify's own folders: no policy folder above one passes its entry into it; a Claude round's box hides every
    # secret place too, wherever a folder it reads holds one
    hidden = [Path(h) for h in (*policy.hidden, *private_paths(policy), *(() if finder else secrets(keep=policy.cwd)))
              if os.path.lexists(h)]
    if bad := next((h for h in hidden if _every_box_reads(h)), None):
        raise OSError(f"harmonify's sandbox can't hide {bad}: Windows lets every sandboxed program read it")
    # every toolchain found, read-only, its credential files hidden by name; never in the box's own writable folders
    found = toolchains() if finder else None
    mine = [Path(r) for r in policy.rw]

    def own(p: Path) -> bool:
        return any(_real(p) == _real(r) or _inside(p, r) for r in mine)

    hidden += [Path(h) for h in (found.hidden if found else ())
               if os.path.lexists(h) and not own(Path(h)) and not _every_box_reads(Path(h))]
    cut = _cut_off(policy)
    tops = tuple(Path(r) for r in policy.rw)
    for p in cut:  # before the writable folder's entry passes into it
        _cut(p, [_cap(Path(r), "rw") for r in policy.rw if _inside(p, Path(r))], tops)
    inner = _inner(policy)
    for access, paths, holes in (("ro", [*policy.ro, *policy.ro_inside_rw], hidden), ("rw", policy.rw, [*hidden, *inner])):
        for p in paths:
            if access == "ro" and _every_box_reads(Path(p)):
                continue
            if access == "rw" and _covered(Path(p), policy.rw, holes):
                continue
            if os.path.exists(p):
                caps.append(c := _cap(p, access))
                if access == "rw":
                    _grant_writable(Path(p), c, holes, cut, tops)
                else:
                    try:
                        _grant_tree(Path(p), c, RIGHTS[access], holes, [], tops, through=True)
                    except PermissionError as e:  # an administrator's folder: this account may not add the entry
                        if not _reads(Path(p)):
                            raise OSError(_unusable(Path(p))) from e
    for p in found.ro if found else ():
        if not os.path.exists(p) or own(p) or _every_box_reads(p):
            continue
        try:  # the first box pays the entry's way into everything in it once (~/.gradle: ~220k files)
            _grant_tree(p, c := _cap(p, "ro"), RIGHTS["ro"], hidden, through=True)
        except OSError:  # one this account may not add an entry to (an administrator's, outside Program Files): unread
            continue
        caps.append(c)
    return list(dict.fromkeys(caps))


def _covered(p: Path, rw: tuple[Path, ...], holes: list[Path]) -> bool:
    """Whether another writable folder with nothing hidden in it already covers `p`: an entry of `p`'s own would only
    make Windows write it into every file already there."""
    return any(_inside(p, Path(r)) and os.path.isdir(r) and not any(_inside(h, Path(r)) for h in holes) for r in rw)


def _holes(policy: Policy) -> list[Path]:
    """The policy's hidden paths inside a folder it shows, whose new neighbours need their entry first (run)."""
    shown = [Path(p) for p in (*policy.rw, *policy.ro, *policy.ro_inside_rw)]
    return [Path(h) for h in policy.hidden if any(_real(Path(h)) == _real(f) or _inside(Path(h), f) for f in shown)]


def _inner(policy: Policy) -> list[Path]:
    """Read-only inside writable, named so or not: no writable entry may reach it, so the grant walks round it."""
    cut = {_real(p) for p in _cut_off(policy)}
    return [Path(p) for p in (*policy.ro_inside_rw, *policy.ro)
            if _real(Path(p)) not in cut and any(_inside(Path(p), Path(r)) for r in policy.rw)]


def _cut_off(policy: Policy) -> list[Path]:
    """Read-only right inside a writable folder no other writable one holds (a round's ./source): it takes nothing from
    above (_cut). Deeper, the folders on the way would be the box's to move and replace, so they are walked round."""
    rw = [Path(r) for r in policy.rw]
    return [Path(p) for p in policy.ro_inside_rw
            if any(_real(Path(p).parent) == _real(r) and not any(_inside(r, o) for o in rw) for r in rw)]


def _cut(p: Path, caps: list[str], tops: Iterable[Path] = (), way: int = 0) -> None:
    """`p` takes nothing from above any more and drops `caps`' entries: Windows ignores a box's deny entries (measured),
    so this is how a folder's entry stops at `p`. The box can't undo it. `way`: a folder on the way to a hole gets
    caps[0]'s entry `way` on itself only."""
    if not os.path.lexists(p):
        return

    def own(sddl: str, folder: bool) -> str:
        head, aces = _parse(sddl)
        marks = head[2:]
        if "P" not in marks.replace("AI", "").replace("AR", ""):
            head = head[:2] + "P" + marks
        text = _sddl_text(head, [[a[0], "".join(sorted(_flags(a) - {"ID"})), *a[2:]] for a in aces
                                 if a[-1] not in caps])
        return _granted(text, caps[0], way, folder, False) if way else text

    _each(p, tops, DACL_INFO, own, lambda s, f: _without(s, caps, True))


def _grant_writable(top: Path, sid: str, holes: list[Path], cut: list[Path], tops: tuple[Path, ...]) -> None:
    """Writable `top`'s entry passed on to everything in it, so what a build makes there mid-run is the box's too
    (measured). What right inside it is, or holds, a hole is cut off first: a hole gets nothing, a folder on the way
    an entry the box can't move it with. One that can't be cut (another account's) leaves the whole folder walked."""
    import errno

    t, rights = Path(_real(top)), RIGHTS["rw"]
    skip = {_real(c) for c in cut}  # read-only, walked by their own grant
    near: dict[str, Path] = {}  # what right inside `top` is, or holds, a hole
    for x in holes:
        if _inside(x, top):
            d = top / Path(_real(x)).relative_to(t).parts[0]
            if _real(d) not in skip and os.path.lexists(d):
                near[_real(d)] = d
    shut = {_real(x) for x in holes}
    ways = [d for k, d in near.items() if k not in shut and any(_inside(x, d) for x in holes)]  # a hole: nothing
    try:
        for d in near.values():  # before the folder's entry passes into it
            _cut(d, [sid], tops, MASK[rights] & ~DELETE if d in ways else 0)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise
        _grant_tree(top, sid, rights, holes, cut, tops)
        return
    _grant_tree(top, sid, rights, [], cut, tops)
    for d in ways:
        _grant_tree(d, sid, rights, holes, cut, tops)


def _starter_env() -> dict[str, str]:
    return {k: v for k in ("SYSTEMROOT", "WINDIR", "PATH") if (v := os.environ.get(k))}


def popen(policy: Policy, argv: list[str], *, start: Any = subprocess.Popen, **kw: Any) -> subprocess.Popen:
    import secrets

    from harmonify.system.box import launcher, proxy

    name = _profile_name(policy)
    sid = profile(name)
    with _said_if_slow("box.preparing_tools"):  # once per toolchain folder: its entry is in everything there after
        caps = grant(policy, sid)
    desktop = _kept(sid)  # before anything that needs ending
    pipes = server = None
    cmd = argv
    if policy.net == "fetch":
        caps.append(net := capability(f"harmonify.box.net.{secrets.token_hex(16)}"))  # only this box may open its pipes
        server = proxy.Server(policy.hosts).start()
        pipes = _Pipes(net, int(server.address)).start()
        cmd = [sys.executable, "-I", "-m", "harmonify.system.box.windows", "bridge", pipes.up, pipes.down, "--", *argv]
    fd, path = tempfile.mkstemp(prefix="harmonify-box-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"policy": launcher.dump(policy).decode(), "name": name, "sid": sid, "caps": caps,
                   "desktop": desktop}, f)
    try:
        p = start([sys.executable, "-I", "-m", "harmonify.system.box.windows", "start", path, "--", *cmd],
                  env=_starter_env(), **kw)
    except BaseException:
        os.unlink(path)
        if server is not None:
            _end(server, pipes)
        raise
    if server is not None:
        p.box_proxy = server  # type: ignore[attr-defined]  # what the fetch reached and what it was refused
        proxy.after_exit(p, lambda: _end(server, pipes))
    return p


def _end(server: proxy.Server, pipes: _Pipes | None) -> None:
    if pipes is not None:
        pipes.close()
    server.close()


_DESKTOPS: dict[tuple[str, bool | str], tuple[str, Any, Any]] = {}  # per profile (and label, or LOW): kept open
_PREPARING = threading.Lock()  # one prepare's profile and entries at a time


def _kept(sid: str, low: bool = False) -> str:
    """"station\\desktop" for the boxes of profile `sid`, made once and kept for this process's life."""
    from harmonify.system import win32

    with _OWNER:
        if (sid, low) not in _DESKTOPS:
            _DESKTOPS[sid, low] = _desktop(win32.user_sid(), sid, low)
        return _DESKTOPS[sid, low][0]


def native_desktop() -> str:
    """"station\\desktop" for a trusted native host's sandbox (Codex's MXC), whose commands each get their own
    AppContainer SID: one every restricted AppContainer may use, Low-labelled. OSError when Windows gave this sign-in
    no desktop for it."""
    return _kept(RESTRICTED_PACKAGES, low=True)


def prepare(policy: Policy, programs: dict[str, list[str]], key: str = "round", service: bool = True) -> bytes:
    """What a round's commands need to start their box at once (run). `key`: whose commands its service serves; one of
    that key's started before ends first, its labels undone. `service`: a command service for them where it can."""
    from harmonify.system.box import mxc

    end_services(key=key)  # the last round of this kind's, if its session didn't end it
    if mxc.available()[0]:  # Windows' own process container, no entry on any folder
        made(policy)
        record = {"engine": mxc.MECHANISM, "desktop": native_desktop(), "programs": programs,
                  "blocked": _blocked(policy)}
    else:  # each command at Low integrity, the policy's folders labelled for it
        unpackage()
        left = unlabel(orphans=True)  # a round killed before it undid its labels: its folders are Low-writable still
        for k in list(_UNDONE):  # and one of this process's that couldn't: tried again, or no round starts
            if more := unlabel(k):
                left += more
            else:
                _UNDONE.discard(k)
                _LABELLED.discard(k)
        from harmonify import config, messages

        if changed := _changed(policy):  # in this process or an earlier one
            # keyed: .code stays English, the screen is the user's language
            raise config.ConfigError.keyed("box.stopped_copy", path=changed[0])
        if left or _CHANGED:
            parts = [("box.stopped_changed", c) for c in _CHANGED] + [("box.stopped_label", x) for x in left]

            def joined(render: object) -> str:
                return render("box.stopped_and").join(render(key, path=p) for key, p in parts)

            # .code (English) and the screen's params are built apart: one language each
            stop = config.ConfigError(messages.english("box.stopped", what=joined(messages.english)))
            stop.key, stop.params = "box.stopped", {"what": messages.Own(joined(messages.t))}
            raise stop
        policy = low_labels(policy, key)
        record = {"engine": LOW, "desktop": low_desktop(), "programs": programs, "blocked": _blocked(policy)}
    # a hidden path inside its folders: each command's new files get their label or the container its path first (run)
    if service and not (_holes(policy) or (record["engine"] == mxc.MECHANISM and _inner(policy))):
        record["pipe"] = serve(policy, record, key)
    return json.dumps(record).encode()


def claude_box() -> tuple[str, str]:
    """Which box a round's commands run in here: Windows' process container, else the Low-integrity box, with why."""
    from harmonify.system.box import mxc

    ok, why = mxc.available()
    return (mxc.MECHANISM, "") if ok else (LOW, why)


# Older Windows: the AI tool at Medium integrity, each of its commands with this account's token lowered to Low.
# Integrity labels then decide: a Medium no-read-up label hides a place, a Low label lets it write; its network stays
# the account's. A writable folder's label goes when its round ends; a hidden place's stays until uninstall, since a
# round still running at Low could read it, and it stops only programs below Medium. Each is recorded first.
LOW = "low integrity"
LOW_SID = "S-1-16-4096"
# "held": a folder on the way to a read-only or hidden path, so a Low command can't move it aside and put its own in
# its place (measured)
LABELS = {"rw": "S:(ML;OICI;NW;;;LW)", "ro": "S:(ML;OICI;NW;;;ME)", "hidden": "S:(ML;OICI;NWNRNX;;;ME)",
          "held": "S:(ML;;NW;;;ME)"}
# on a writable folder holding a read-only or hidden path: nothing in it is removed through the folder.
# FILE_DELETE_CHILD as a mask: SDDL's "DC" is a folder's add-file right here (measured)
NO_MOVES = "(D;;0x40;;;WD)"


def _a_no_moves(ace: list[str]) -> bool:
    """Whether `ace` is NO_MOVES, as written or as Windows reads it back ("DT")."""
    return ace[0] == "D" and not ace[1] and ace[2] in ("0x40", "DT") and ace[-1] == "WD"

LABEL = "label"
_LABELLED: set[str] = set()  # round keys this process has labels on record for
_OWNER_MUTEX: list[tuple[str, int]] = []  # held for this process's life
LOG = logging.getLogger("harmonify.system")
_UNDONE: set[str] = set()  # round keys whose labels this process couldn't undo at their end
_CHANGED: list[str] = []  # what a round's command moved, swapped or unprotected (unlabel): no round starts after it


def _owner() -> str:
    """The named mutex this process holds while it lives: each label record names it, so the next prepare in any
    process knows a record whose owner was killed before it could undo its labels."""
    from harmonify.system import win32

    if not _OWNER_MUTEX:
        name = f"Global\\harmonify-labels-{os.getpid()}-{os.urandom(4).hex()}"
        _OWNER_MUTEX.append((name, win32.hold_mutex(name)))
    return _OWNER_MUTEX[0][0]


def _file_id(h: int) -> str:
    """Volume and file number: tells the same thing at a path from another put in its place."""
    import struct

    info = ctypes.create_string_buffer(52)  # BY_HANDLE_FILE_INFORMATION
    if not _k32.GetFileInformationByHandle(h, info):
        raise ctypes.WinError(ctypes.get_last_error())
    volume, high, low = struct.unpack_from("<I", info, 28)[0], *struct.unpack_from("<II", info, 44)
    return f"{volume:08x}:{high:08x}{low:08x}"

if sys.platform == "win32":
    _k32.GetFileInformationByHandle.argtypes = (w.HANDLE, P)
    _adv.OpenProcessToken.argtypes = (w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE))
    _adv.DuplicateTokenEx.argtypes = (w.HANDLE, w.DWORD, P, ctypes.c_int, ctypes.c_int, ctypes.POINTER(w.HANDLE))
    _adv.SetTokenInformation.argtypes = (w.HANDLE, ctypes.c_int, P, w.DWORD)
    _adv.GetTokenInformation.argtypes = (w.HANDLE, ctypes.c_int, P, w.DWORD, ctypes.POINTER(w.DWORD))
    _adv.GetLengthSid.argtypes = (P,)
    _adv.CreateProcessAsUserW.argtypes = (w.HANDLE, w.LPCWSTR, w.LPWSTR, P, P, w.BOOL, w.DWORD, P, w.LPCWSTR,
                                          ctypes.POINTER(_StartupInfoEx), ctypes.POINTER(_ProcessInformation))


def low_token() -> int:
    """This process's own token, only its integrity lowered to Low (CloseHandle it)."""
    own, new = w.HANDLE(), w.HANDLE()
    # TOKEN_ASSIGN_PRIMARY, TOKEN_DUPLICATE, TOKEN_QUERY, TOKEN_ADJUST_DEFAULT
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), 0x1 | 0x2 | 0x8 | 0x80, ctypes.byref(own)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:  # MAXIMUM_ALLOWED, SecurityImpersonation, TokenPrimary
        if not _adv.DuplicateTokenEx(own, 0x02000000, None, 2, 1, ctypes.byref(new)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _k32.CloseHandle(own)
    sid = _sid(LOW_SID)
    try:
        label = _SidAndAttributes(sid, 0x20)  # SE_GROUP_INTEGRITY; TokenIntegrityLevel
        if not _adv.SetTokenInformation(new, 25, ctypes.byref(label), ctypes.sizeof(label) + _adv.GetLengthSid(sid)):
            err = ctypes.get_last_error()
            _k32.CloseHandle(new)
            raise ctypes.WinError(err)
    finally:
        _k32.LocalFree(sid)
    return new.value


def low_restricted() -> bool:
    """Whether a Low box's commands run with a write-restricted token: never, only its integrity is lowered."""
    return False


def integrity(process: int) -> int:
    """The integrity level of a running process's token, as its RID (0x1000: Low; 0x2000: Medium)."""
    token = w.HANDLE()
    if not _adv.OpenProcessToken(process, 0x8, ctypes.byref(token)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = w.DWORD()
        _adv.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not _adv.GetTokenInformation(token, 25, buf, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(_sid_text(ctypes.cast(buf, ctypes.POINTER(P))[0]).rsplit("-", 1)[1])
    finally:
        _k32.CloseHandle(token)


def low_desktop() -> str:
    """"station\\desktop" a Low box's commands start on, Low-labelled, kept for this process's life. OSError
    (NO_DESKTOP) where this sign-in has none."""
    from harmonify.system import win32

    user = win32.user_sid()
    with _OWNER:
        if (user, LOW) not in _DESKTOPS:
            _DESKTOPS[user, LOW] = _desktop(user, user, True, _low_station(user))
        return _DESKTOPS[user, LOW][0]


def _plain_label(sddl: str) -> list[list[str]]:
    """A label's entries without the marks Windows adds when it passes one on (ID), for comparing."""
    return [[a[0], "".join(sorted(_flags(a) - {"ID"})), "".join(sorted(_flags([a[0], a[2]]))), *a[3:]]
            for a in _parse(sddl)[1]]


def low_labels(policy: Policy, key: str = "round") -> Policy:
    """`policy`'s folders labelled for a Low box's commands, idempotently. A hidden place never holds the round's own
    folders: Node and PowerShell read every folder on their way (measured). Writable and read-only labels, and hidden
    ones on the migration's SHARED folders (another pass reads them later), are `key`'s, undone with unlabel(key);
    every other hidden place stays hidden."""
    policy = made(policy)
    tops = tuple(Path(r) for r in policy.rw)
    own = [Path(x) for x in (*policy.rw, policy.cwd)]
    hidden = [Path(h) for h in dict.fromkeys((*policy.hidden, *secrets(keep=policy.cwd), *listeners()))
              if os.path.lexists(h) and not any(_real(o) == _real(Path(h)) or _inside(o, Path(h)) for o in own)]
    data = policy.data
    with _PREPARING, _said_if_slow():
        if data is not None:
            _unhide(data)
        for r in tops:
            _label(r, "rw", tops, key)
        for r in policy.ro_inside_rw:
            if os.path.lexists(r):
                _label(Path(r), "ro", tops, key)
        for h in hidden:
            if data is not None and _shared(h, data):
                _label(h, "hidden", tops, key)
            else:
                _label(h, "hidden", tops, None, moves=key)
    return policy




# a migration's folders (in its harmonify-data) one of its passes reads or writes and another hides, so they are hidden
# for a round only (low_labels)
SHARED = ("agent", "relay", "relay-build", "build-copy", "git", "git-build", *CHECK_HIDDEN)


def _shared(p: Path, data: Path) -> bool:
    return any(_real(p) == _real(data / n) or _inside(p, data / n) for n in SHARED)


def _unhide(data: Path) -> None:
    """Hidden labels kept for good on `data`'s SHARED folders put back as they were, so a round hides them only for
    itself."""
    from harmonify import config

    for c in reversed(config.system_changes()):
        what, path = str(c.get("what", "")), Path(str(c.get("path", "")))
        if (what.startswith(LABEL + ":") and "label" in c and not (c.get("owner") or c.get("moves") or c.get("changed"))
                and _shared(path, data)):
            if os.path.lexists(path):
                _relabel(path, str(c.get("label", "")))
            config.remove_change(what)


def listeners() -> list[Path]:
    """Where a build daemon or kernel this account runs at Medium keeps the port and key it listens with on loopback. A
    Low command keeps the account's network, so with one it could hand that daemon work to run at Medium: hidden like
    secrets(). A missing folder is made first, so a daemon that starts later puts its key under the label too."""
    env, home = os.environ, Path(os.path.expanduser("~"))
    places = [Path(env.get("GRADLE_USER_HOME") or home / ".gradle") / "daemon",
              Path(env.get("HVIGOR_USER_HOME") or home / ".hvigor") / "daemon",
              *([Path(env["LOCALAPPDATA"], "kotlin", "daemon")] if env.get("LOCALAPPDATA") else []),
              *([Path(env["JUPYTER_RUNTIME_DIR"])] if env.get("JUPYTER_RUNTIME_DIR") else
                [Path(env["APPDATA"], "jupyter", "runtime")] if env.get("APPDATA") else [])]
    for p in places:
        if p.parent.is_dir() and not os.path.lexists(p):
            with contextlib.suppress(OSError):
                p.mkdir()
    return places


def _label(p: Path, kind: str, tops: tuple[Path, ...], key: str | None, record: bool = True,
           moves: str | None = None) -> None:
    """`p` labelled LABELS[kind] through a handle, recorded first. A read-only or hidden path inside a writable folder
    gives its folder NO_MOVES, and each folder on its way "held". A hidden link outside the box's folders is left:
    box.secrets() names where it leads too."""
    import errno

    from harmonify import config
    from harmonify.system import win32

    what = f"{LABEL}:{os.path.normcase(os.path.abspath(p))}"
    try:
        with _held_at(p, tops, SET[LABEL_INFO]) as (h, attrs, real):
            folder = bool(attrs & win32.ATTR_DIRECTORY)
            want = LABELS[kind] if folder else LABELS[kind].replace("OICI", "")
            old = _sddl(h, LABEL_INFO)
            known = next((c for c in config.system_changes() if c.get("what") == what), None) if record else None
            if kind == "held" and any(a[0] == "ML" and "ID" not in _flags(a) and a[-1] != "LW" for a in _parse(old)[1]):
                want = old  # its own read-only or hidden label already keeps it
            changed = _plain_label(old) != _plain_label(want)
            if record and key is not None and (changed or (known is not None and not known.get("owner"))):
                # owned, so it goes back when the round ends or, the round killed, at the next prepare
                before = old if known is None else str(known.get("label", ""))
                config.record_change(what, "harmonify uninstall puts it back", path=str(p), label=before, kind=kind,
                                     owner=_owner(), key=key)
            elif record and changed and known is None:  # a hiding one: until uninstall
                config.record_change(what, "harmonify uninstall puts it back", path=str(p), label=old)
            if changed:
                _put(h, want, LABEL_INFO)
                if real and kind != "held":
                    _down(h, real, LABEL_INFO, lambda s, f: _passed_label(s, want, f, kind), strict=kind == "hidden")
            if key is not None:
                _LABELLED.add(key)
                if not atexit_registered[0]:
                    atexit.register(lambda: [unlabel(k) for k in list(_LABELLED)])
                    atexit_registered[0] = True
            kept = _file_id(h)
        if kind != "rw" and (key or moves) and any(_inside(p, t) for t in tops):
            _no_moves(p.parent, tops, key or moves, record, {os.path.normcase(os.path.abspath(p)): kept})
            if not any(_real(p.parent) == _real(t) for t in tops):
                _label(p.parent, "held", tops, key or moves, record)
    except OSError as e:
        if kind == "hidden" and e.errno == errno.ELOOP and not any(_real(p) == _real(t) or _inside(p, t) for t in tops):
            return
        raise OSError(e.errno, f"harmonify's sandbox can't set up {p} ({e.strerror or e})", str(p)) from e


atexit_registered = [False]


def _passed_label(sddl: str, top: str, folder: bool, kind: str) -> str | None:
    """The label `top` passes on, as Windows does; None keeps a label of its own (in a hidden place, only one that
    already hides)."""
    own = [a for a in _parse(sddl)[1] if a[0] == "ML" and "ID" not in _flags(a)]
    if own and (kind != "hidden" or "NR" in own[0][2]):
        return None
    (t,) = _parse(top)[1]
    return f"S:(ML;{'OICIID' if folder else 'ID'};{t[2]};;;{t[5]})"


def _no_moves(folder: Path, tops: tuple[Path, ...], key: str, record: bool, ids: dict[str, str]) -> None:
    """NO_MOVES on `folder`: a Low command could otherwise remove or swap a protected path through the folder's
    delete-child right. The folder is Low-writable, so a Low command may take NO_MOVES off again; the record keeps each
    path's `ids` and unlabel checks both."""
    from harmonify import config

    what = f"{LABEL}:{os.path.normcase(os.path.abspath(folder))}:moves"

    def add(sddl: str, _: bool) -> str:
        head, aces = _parse(sddl)
        return sddl if any(map(_a_no_moves, aces)) else _sddl_text(head, [NO_MOVES[1:-1].split(";"), *aces])

    with _held_at(folder, tops, SET[DACL_INFO]) as (h, _, _):
        if record:
            known = next((c for c in config.system_changes() if c.get("what") == what), {})
            had = known.get("ids") if known.get("owner") == _owner() and known.get("key") == key else {}
            config.record_change(what, "harmonify uninstall removes it", path=str(folder), moves=True, owner=_owner(),
                                 key=key, ids={**(had if isinstance(had, dict) else {}), **ids})
        _change(h, DACL_INFO, lambda s: add(s, True))
        _LABELLED.add(key)


def unlabel(key: str | None = None, orphans: bool = False) -> list[str]:
    """`key`'s labels and NO_MOVES back as they were; with `orphans`, those of every round whose process is gone; with
    neither (uninstall), all on record. A record stays until its path is back; the paths it couldn't, with why. A
    protected path moved, swapped or unprotected meanwhile goes to _CHANGED: no round starts after it."""
    from harmonify import config

    records = [c for c in config.system_changes() if str(c.get("what", "")).startswith(LABEL + ":")]
    if orphans:
        from harmonify.system import win32

        mine = _OWNER_MUTEX[0][0] if _OWNER_MUTEX else ""
        records = [c for c in records if c.get("owner") and c.get("owner") != mine
                   and not win32.mutex_exists(str(c.get("owner")))]
    elif key is not None:
        records = [c for c in records if c.get("owner") == _owner() and c.get("key") == key]
    left: list[str] = []
    back: list[Path] = []
    for c in reversed(records):
        path = str(c.get("path", ""))
        if c.get("changed"):  # kept until uninstall: prepare refuses rounds there
            if key is None and not orphans:
                config.remove_change(str(c.get("what")))
            continue
        try:
            if c.get("moves"):
                if (key is not None or orphans) and (found := _moved(Path(path), c.get("ids"))):
                    _CHANGED.extend(found)
                    config.record_change(f"{LABEL}:changed:{os.path.normcase(os.path.abspath(path))}",
                                         "harmonify uninstall forgets it", path=path, changed=found, id=_id_at(path))
                _each(Path(path), (), DACL_INFO, lambda s, f: _without_deny(s), lambda s, f: None, strict=False)
            else:
                _relabel(Path(path), str(c.get("label", "")))
                back.append(Path(path))
        except FileNotFoundError:
            pass
        except OSError as e:
            left.append(f"{path} ({e.strerror or e})")
            continue
        config.remove_change(str(c.get("what")))
    if key is not None and back:  # another live round's labels inside what went back are put on again
        for c in config.system_changes():
            path = Path(str(c.get("path", "")))
            if (str(c.get("what", "")).startswith(LABEL + ":") and c.get("owner") == _owner() and c.get("kind")
                    and c.get("key") not in (None, key) and any(_real(path) == _real(b) or _inside(path, b) for b in back)):
                try:
                    _label(path, str(c["kind"]), (), str(c["key"]))
                except FileNotFoundError:
                    pass
                except OSError as e:
                    left.append(f"{path} ({e.strerror or e})")
    return left


def _changed(policy: Policy) -> list[str]:
    """The policy's folders a round's command changed what harmonify protects in; a record whose folder is gone or
    replaced is dropped."""
    from harmonify import config

    found = []
    for c in config.system_changes():
        if not (str(c.get("what", "")).startswith(LABEL + ":") and c.get("changed")):
            continue
        path = Path(str(c.get("path", "")))
        if _id_at(str(path)) != c.get("id"):
            config.remove_change(str(c.get("what")))
        elif any(_real(path) == _real(Path(r)) or _inside(path, Path(r)) or _inside(Path(r), path) for r in policy.rw):
            found.append(str(path))
    return found


def _moved(folder: Path, ids: object) -> list[str]:
    """What a round's command did to `folder`'s protected paths: took NO_MOVES off, or moved or swapped one."""
    found = [] if any(map(_a_no_moves, _parse(_sddl_of(folder))[1])) else [f"{folder} (no longer kept from moves)"]
    for path, was in (ids.items() if isinstance(ids, dict) else ()):
        if _id_at(path) != was:
            found.append(f"{path} (moved or replaced)")
    return found


def _id_at(path: str) -> str:
    """Never followed; "" for nothing there."""
    try:
        h, _, _ = _self(path, 0)
        try:
            return _file_id(h)
        finally:
            _k32.CloseHandle(h)
    except OSError:
        return ""


def _without_deny(sddl: str) -> str:
    head, aces = _parse(sddl)
    return _sddl_text(head, [a for a in aces if not _a_no_moves(a)])


def _relabel(p: Path, label: str) -> None:
    """`p`'s label set to `label` ("" for none), passed on as Windows does; a Medium label of its own stays."""
    from harmonify.system import win32

    with _held_at(p, (), SET[LABEL_INFO]) as (h, attrs, real):
        folder = bool(attrs & win32.ATTR_DIRECTORY)
        _put(h, label if folder or not label else label.replace("OICI", ""), LABEL_INFO)
        top = [a for a in _parse(label)[1] if {"OI", "CI"} & _flags(a)]

        def back(sddl: str, f: bool) -> str | None:
            own = [a for a in _parse(sddl)[1] if a[0] == "ML" and "ID" not in _flags(a)]
            if own and own[0][-1] != "LW":
                return None
            return f"S:(ML;{'OICIID' if f else 'ID'};{top[0][2]};;;{top[0][5]})" if top else "S:"

        if real:
            _down(h, real, LABEL_INFO, back, strict=False)


def _blocked(policy: Policy) -> dict[str, Any]:
    """What the round's commands' error output is judged by (harmonify_tools.boxed.Said), as box.command_shell's filter
    on Linux and macOS: the folders the box shows and what it keeps out, each by its own and its real name."""
    from harmonify.messages import english

    def names(paths: Iterable[str | os.PathLike[str]]) -> list[str]:
        return sorted({os.path.normcase(f(p)) for p in paths for f in (os.path.abspath, os.path.realpath)})

    shown = (*policy.ro, *policy.ro_inside_rw, *program_paths())  # what every box reads too
    return {"rw": names(policy.rw), "ro": names(shown), "fixed": names(policy.ro_inside_rw),
            "roots": names((os.path.expanduser("~"), *private_paths(policy), *policy.hidden, *secrets(keep=policy.cwd))),
            "pre": english("box.blocked", what="\0").partition("\0")[0],
            "texts": {c: english("box.blocked_" + c) for c in ("private", "write", "network")}}


SLOW = 2.0  # seconds a round's box may take to set up before the run's screen says why
NOTICE: Callable[[str], Callable[[], None]] | None = None  # shows a line, returns its end


@contextlib.contextmanager
def _said_if_slow(what: str = "box.preparing") -> Iterator[None]:
    """While this lasts past SLOW, the run's screen says what it waits for: the first box writes its entry into every
    file of a folder once (about 0.23 ms each, measured; ~/.gradle holds ~220k)."""
    if NOTICE is None:
        yield
        return
    from harmonify.messages import t

    lock, ends, done = threading.Lock(), [], [False]

    def show() -> None:
        with lock:
            if not done[0] and NOTICE is not None:
                ends.append(NOTICE(t(what)))

    timer = threading.Timer(SLOW, show)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        with lock:
            done[0] = True
        for end in ends:
            end()


# the round services' processes, jobs, pipes, keys, process containers and their pipes' relays (end_services)
_SERVICES: list[tuple[int, int, str, str, int | None, _Mux | None]] = []
# the round's pipe: this account's only and never a Low process's, since a Low box's command reads what the account
# reads
PIPE_SD = "D:P(A;;GA;;;{user})S:(ML;;NWNR;;;ME)"


def serve(policy: Policy, record: dict[str, Any], key: str) -> str:
    """The round's command service: one box for all of the round's commands, so a command costs no box start. Serves
    a named pipe only this account may open; returns its name. It ends with end_services or this process."""
    import base64
    import secrets

    from harmonify.system import win32

    name = rf"\\.\pipe\harmonify-round-{secrets.token_hex(16)}"
    sd = P()
    if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(PIPE_SD.format(user=win32.user_sid()), 1,
                                                                     ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    servers: list[int] = []
    try:
        sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, True)  # inherited by the service only
        for i in range(SERVICE_PIPES):
            h = _k32.CreateNamedPipeW(name, 3 | (0 if i else PIPE_FIRST), PIPE_LOCAL_ONLY, SERVICE_PIPES, 65536, 65536,
                                      0, ctypes.byref(sa))
            if not h or h == w.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            servers.append(h)
        programs = base64.b64encode(json.dumps(record["programs"]).encode()).decode()
        secenv = _container(policy, record)
        handles, mux = _std_handles(quiet=True), None
        try:  # a process container serves no pipe (measured), nor does a Low box get it: this process serves it
            feed, back = _io_pipes(handles)
            token = low_token() if record["engine"] == LOW else None
            try:
                argv = [sys.executable, "-I", "-X", "utf8", "-m", "harmonify.system.box.service", programs, "--stdio"]
                service = _spawn(policy, "", "", [], argv, record["desktop"], handles, secenv=secenv, token=token)
            except BaseException:
                _k32.CloseHandle(feed)
                _k32.CloseHandle(back)
                raise
            finally:
                if token is not None:
                    _k32.CloseHandle(token)
            mux = _Mux(servers, feed, back).start()
            servers = []  # the relay's now
        except BaseException:
            _close_container(secenv)
            raise
    finally:
        _k32.LocalFree(sd)
        for h in servers:  # the service has its own
            _k32.CloseHandle(h)
    _SERVICES.append((*service, name, key, secenv, mux))
    return name


def _io_pipes(handles: list[int]) -> tuple[int, int]:
    """`handles`' input and output replaced by inheritable pipe ends; returns this side's write and read ends."""
    import _winapi

    me, ends = _k32.GetCurrentProcess(), []
    for i in (0, 1):
        read, write = _winapi.CreatePipe(None, 0)
        given, kept = (read, write) if i == 0 else (write, read)
        dup = w.HANDLE()
        ok = _k32.DuplicateHandle(me, given, me, ctypes.byref(dup), 0, True, 2)  # inheritable, DUPLICATE_SAME_ACCESS
        err = ctypes.get_last_error()
        _k32.CloseHandle(given)
        if not ok:
            for h in (kept, *ends):
                _k32.CloseHandle(h)
            raise ctypes.WinError(err)
        _k32.CloseHandle(handles[i])
        handles[i] = dup.value
        ends.append(kept)
    return ends[0], ends[1]


class _Mux:
    """Relays a contained round service's pipe instances, each a slot, to the service's stdio. When the service ends,
    the instances close and a prefix starts a box of its own."""

    def __init__(self, instances: list[int], feed: int, back: int) -> None:
        import queue

        self.instances, self.feed, self.back = list(instances), feed, back
        self.queues: dict[int, queue.Queue] = {i: queue.Queue() for i in range(len(instances))}
        self.lock, self.closed = threading.Lock(), False
        self.threads = [threading.Thread(target=self._serve, args=(i, h), daemon=True, name="box-mux")
                        for i, h in enumerate(self.instances)]

    def start(self) -> _Mux:
        for t in self.threads:
            t.start()
        threading.Thread(target=self._read, daemon=True, name="box-mux-read").start()
        return self

    def _send(self, kind: bytes, slot: int, data: bytes = b"") -> bool:
        with self.lock:
            return _write(self.feed, kind + bytes([slot]) + len(data).to_bytes(4, "little") + data)

    def _read(self) -> None:
        while len(head := _exact(self.back, 6)) == 6:
            self.queues[head[1]].put((head[:1], _exact(self.back, int.from_bytes(head[2:], "little"))))
        for q in self.queues.values():  # the service has ended
            q.put(None)
        self.close()

    def _serve(self, slot: int, h: int) -> None:
        import queue

        q = self.queues[slot]
        while not self.closed:
            if not _k32.ConnectNamedPipe(h, None) and (err := ctypes.get_last_error()) != 535:  # PIPE_CONNECTED
                if err != 232 or self.closed:  # ERROR_NO_DATA: a prefix that came and went
                    return
                _k32.DisconnectNamedPipe(h)
                continue
            request = _exact(h, int.from_bytes(_exact(h, 4), "little"))
            told = False
            if request and self._send(b"r", slot, request):
                while True:
                    try:
                        item = q.get(timeout=0.25)
                    except queue.Empty:
                        if not told and not _k32.PeekNamedPipe(h, None, 0, None, None, None):  # its prefix has gone
                            told = True
                            self._send(b"k", slot)
                        continue
                    if item is None:  # the service has ended
                        return
                    _write(h, item[0] + len(item[1]).to_bytes(4, "little") + item[1])
                    if item[0] == b"x":
                        break
            _k32.FlushFileBuffers(h)  # until the prefix has read it all
            _k32.DisconnectNamedPipe(h)

    def close(self) -> None:
        """Ends every slot's thread and closes every handle, once."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
        me = threading.current_thread()
        for t in self.threads:
            while t.is_alive() and t is not me:
                _cancel_io(t)  # its ConnectNamedPipe, or its read of a prefix's request
                t.join(0.05)
        for h in (*self.instances, self.feed, self.back):
            _k32.CloseHandle(h)


def _exact(h: int, n: int) -> bytes:
    data = b""
    while len(data) < n and (chunk := _read(h, n - len(data))):
        data += chunk
    return data


def _container(policy: Policy, record: dict[str, Any]) -> int | None:
    """A process container of `policy` when `record`'s engine is Windows' own, else None."""
    from harmonify.system.box import mxc

    if record.get("engine") != mxc.MECHANISM:
        return None
    with _holding(policy) as real:  # until Windows has the container, so its paths name these folders, no link
        return mxc.environment(mxc.spec(*mxc.rules(policy, real)))


@contextlib.contextmanager
def _holding(policy: Policy) -> Iterator[dict[str, str]]:
    """While this lasts, each writable folder of `policy` and each read-only one inside one is held, so none can be
    swapped for a link; their real names. Windows matches each access's final path against the container's paths
    (measured), so a path that was no link when the container was made never leads anywhere else."""
    import errno

    from harmonify.system import win32

    tops = tuple(Path(r) for r in policy.rw if os.path.isdir(r))
    real: dict[str, str] = {}
    with contextlib.ExitStack() as stack:
        for p in (*tops, *(Path(x) for x in policy.ro_inside_rw if os.path.isdir(x))):
            _, _, final = stack.enter_context(_held_at(p, tops, 0))
            name = os.path.realpath(p)
            if win32.long_path(os.path.normcase(name)) != final:
                raise LinkedFolder(errno.ELOOP, "reached through a link or junction, never followed", str(p))
            real[os.path.abspath(p)] = name
        yield real


def _close_container(secenv: int | None) -> None:
    from harmonify.system.box import mxc

    mxc.close(secenv)


def end_services(key: str | None = None) -> None:
    """Ends every round service this process started (or those of `key` only), with all it runs and its pipe."""
    import _winapi

    from harmonify.system import jobs, win32

    for service in [x for x in _SERVICES if key in (None, x[3])]:
        _SERVICES.remove(service)
        process, job, name, _, secenv, mux = service
        win32.close(process)
        jobs._end(job)  # each waited on: one still ending may hold the round's folder
        if mux is not None:
            mux.close()
        _close_container(secenv)  # once nothing runs in it
        deadline = time.monotonic() + 2  # an ended service's pipe goes a moment later (measured: 5 ms)
        while time.monotonic() < deadline:
            try:
                _winapi.WaitNamedPipe(name, 1)
            except OSError as e:
                if e.winerror in (2, 3):  # no such pipe
                    break
            time.sleep(0.005)
    for k in [k for k in _LABELLED if key in (None, k)]:  # once nothing of that round runs any more
        if left := unlabel(k):  # kept on record: the next prepare tries again and refuses to start before
            LOG.error(f"harmonify's sandbox couldn't undo its labels: {'; '.join(left)}")
            _UNDONE.add(k)
        else:
            _LABELLED.discard(k)
            _UNDONE.discard(k)
    if _CHANGED:
        LOG.error(f"a round's command changed what harmonify keeps: {'; '.join(_CHANGED)}")


def ready(policy_file: Path) -> dict[str, Any]:
    """prepare's record, written beside the round's policy file."""
    return json.loads(policy_file.with_suffix(".windows.json").read_text(encoding="utf-8"))


def run(policy_file: Path, prepared: dict[str, Any], argv: list[str], stdin: bool = False) -> int:
    """A round's command, started from this process in the box `prepared` names; its exit code. In the Low box, its
    writable folders must carry their labels, else OSError: nothing runs outside the box."""
    from harmonify.system.box import launcher, mxc

    # made(): a writable folder swapped for a link since prepare is never followed (the container reads its folders
    # again for each command, measured)
    policy = made(launcher.load(policy_file.read_bytes()))
    if prepared.get("engine") == mxc.MECHANISM:
        return start(policy, "", "", [], argv, prepared["desktop"], stdin=stdin, contained=True)
    if prepared.get("engine") != LOW:
        raise OSError("this round's sandbox was prepared by an older harmonify")
    tops = tuple(Path(r) for r in policy.rw)
    for top in tops:
        if not os.path.isdir(top) or _plain_label(_sddl_of(top, LABEL_INFO)) != _plain_label(LABELS["rw"]):
            raise OSError(f"{top} isn't set up for harmonify's sandbox (the round's box wasn't prepared)")
    for h in _holes(policy):
        _label(h, "hidden", tops, None, record=False)
    return start(policy, "", "", [], argv, prepared["desktop"], stdin=stdin, low=True)


_PROBE = ("import json, os, sys\nfor p in json.loads(sys.argv[1]):\n    try:\n"
          "        f = os.path.join(p, '.harmonify-check-%d' % os.getpid())\n        open(f, 'x').close()\n"
          "        os.remove(f)\n    except OSError:\n        print(\"can't write\", p)\n"
          "for p in json.loads(sys.argv[2]):\n    try:\n"
          "        os.listdir(p) if os.path.isdir(p) else open(p, 'rb').close()\n    except OSError:\n"
          "        print(\"can't read\", p)\nprint('checked')\n")


def probe(policy_file: Path, write: list[str], read: list[str]) -> list[str]:
    """File checks from inside the round's box: what failed, as "can't write <path>" or "can't read <path>"."""
    code = ("import sys\nfrom pathlib import Path\nfrom harmonify.system.box import windows\nf = Path(sys.argv[1])\n"
            "sys.exit(windows.run(f, windows.ready(f), [sys.executable, '-I', '-c', windows._PROBE, *sys.argv[2:]]))")
    try:
        r = subprocess.run([sys.executable, "-I", "-c", code, str(policy_file), json.dumps(write), json.dumps(read)],
                           stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                           timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [f"the sandbox's file check didn't start ({e})"]
    lines = r.stdout.splitlines()
    if "checked" not in lines:
        said = " ".join((r.stdout + r.stderr).split())[-200:] or f"exit {r.returncode}"
        return [f"the sandbox's file check didn't run in it ({said})"]
    return [x for x in lines if x.startswith(("can't write ", "can't read "))]


REDIRECTION_TRUST = 16  # ProcessRedirectionTrustPolicy


def links_blocked() -> bool:
    """Whether this sign-in follows only folder links an administrator made (RedirectionGuard enforced). Windows' SSH
    server turns it on for its sign-ins, unchangeable (measured, 26H2): a junction ohpm or pnpm makes then fails to
    open (error 448)."""
    flags = w.DWORD()
    return bool(_k32.GetProcessMitigationPolicy(_k32.GetCurrentProcess(), REDIRECTION_TRUST, ctypes.byref(flags), 4)
                and flags.value & 1)  # EnforceRedirectionTrust; 2 is audit only


@functools.cache
def available() -> Availability:
    """Starts a box that must write its own folder, must load user32 (without it node, PowerShell and OpenSSL fail
    with 0xC0000142) and must not list this account's home folder."""
    if sys.platform != "win32":
        return Availability(False, MECHANISM, "an AppContainer exists only on Windows")
    from harmonify.system import win32

    home = win32.known_folder(PROFILE)  # never from the environment
    folder = Path(tempfile.mkdtemp(prefix="harmonify-box-check-"))
    script = ("import ctypes,os,sys\nopen('ok.txt','w').write('ok')\n"
              "try:\n ctypes.WinDLL('user32')\nexcept OSError:\n sys.exit(4)\n"
              f"try:\n os.listdir({home!r})\nexcept PermissionError:\n sys.exit(0)\nsys.exit(3)\n")
    try:
        p = popen(Policy(rw=(folder,), cwd=folder), [sys.executable, "-I", "-c", script],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=60)[0].decode("utf-8", "replace").strip()
        wrote = (folder / "ok.txt").is_file()
    except (OSError, subprocess.TimeoutExpired) as e:
        if NO_DESKTOP in str(e):
            return verdict(0, str(e), False)
        if isinstance(e, EntryRefused):
            from harmonify.messages import t

            return Availability(False, MECHANISM, t("box.entry_refused", path=e.path, reason=e.reason),
                                t("box.entry_refused_fix"))
        return Availability(False, MECHANISM, f"Windows' AppContainer sandbox couldn't start: {e}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return verdict(p.returncode, out, wrote)


def verdict(code: int, out: str, wrote: bool) -> Availability:
    """What available()'s probe box showed: `code` 3 means it could list the home folder, 4 its desktop didn't let it
    load user32."""
    if code == 3:
        return Availability(False, MECHANISM, "a program in Windows' AppContainer sandbox could still read your home "
                                              "folder")
    if NO_DESKTOP in out or code == 4:
        from harmonify.messages import t

        return Availability(False, MECHANISM, t("box.no_desktop"), t("box.no_desktop_fix"))
    if code or not wrote:
        said = (out.splitlines() or [f"exit {code & 0xFFFFFFFF:#x}"])[-1][:300]
        return Availability(False, MECHANISM, f"Windows' AppContainer sandbox couldn't run harmonify's check: {said}")
    return Availability(True, MECHANISM)


def launch_line(policy: Policy, profile: Path) -> str:
    """Not used on Windows: no shell can start an AppContainer, so a round's commands go through claude_windows."""
    raise NotImplementedError("Windows starts a round's commands through claude_windows")


class _Pipes:
    """The fetch box's two named pipes to the proxy, one direction per handle so plain blocking I/O works, that only
    this account and the capability `cap` may open; each pair a connection to 127.0.0.1:`port`."""

    def __init__(self, cap: str, port: int):
        import secrets

        from harmonify.system import win32

        name = rf"\\.\pipe\harmonify-box-{secrets.token_hex(16)}"
        self.up, self.down, self.port = f"{name}-up", f"{name}-down", port
        sd = P()
        if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                f"D:P(A;;GA;;;{win32.user_sid()})(A;;GRGW;;;{cap})", 1, ctypes.byref(sd), None):
            raise ctypes.WinError(ctypes.get_last_error())
        self._sd = sd
        self._sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
        self._halves: dict[bytes, dict[str, int]] = {}
        self._live: dict[int, tuple[Any, int, int]] = {}  # each relay's socket and pipe handles, while it runs
        self._threads: list[threading.Thread] = []
        self._lock = threading.RLock()  # _accept starts a relay while holding it
        self._closed = False

    def _thread(self, target: Any, *args: object) -> None:
        t = threading.Thread(target=target, args=args, daemon=True, name="box-pipe")
        with self._lock:
            self._threads = [x for x in self._threads if x.is_alive()] + [t]
        t.start()

    def start(self) -> _Pipes:
        for name, key in ((self.up, "up"), (self.down, "down")):
            for _ in range(WAITING):
                self._thread(self._accept, name, key)
        return self

    def close(self) -> None:
        """Ends every relay and every thread's blocking pipe call until every thread has ended."""
        import socket

        self._closed = True
        with self._lock:
            for s, _, _ in self._live.values():
                with contextlib.suppress(OSError):
                    s.shutdown(socket.SHUT_RDWR)
        for _ in range(100):
            with self._lock:
                alive = [t for t in self._threads if t.is_alive()]
                socks = [s for s, _, _ in self._live.values()]
            if not alive:
                break
            for s in socks:  # Windows' shutdown leaves a blocking recv waiting (measured); cancelling its I/O ends it
                if s.fileno() != -1:
                    _k32.CancelIoEx(s.fileno(), None)
            for t in alive:
                _cancel_io(t)
                t.join(0.05)
        with self._lock:
            for h in (h for pair in self._halves.values() for h in pair.values()):
                _k32.DisconnectNamedPipe(h)
            for pair in self._halves.values():
                for h in pair.values():
                    _k32.CloseHandle(h)
            self._halves.clear()

    def _accept(self, name: str, key: str) -> None:
        while not self._closed:
            h = _k32.CreateNamedPipeW(name, 3, 0, 255, 65536, 65536, 0, ctypes.byref(self._sa))
            if not h or h == w.HANDLE(-1).value:
                return
            if not (_k32.ConnectNamedPipe(h, None) or ctypes.get_last_error() == 535) or self._closed:  # 535: early
                _k32.CloseHandle(h)
                continue
            cid = _read(h, 16)
            if len(cid) != 16:
                _k32.CloseHandle(h)
                continue
            with self._lock:
                if self._closed:
                    _k32.CloseHandle(h)
                    return
                pair = self._halves.setdefault(cid, {})
                pair[key] = h
                if len(pair) == 2:
                    del self._halves[cid]
                    self._thread(self._relay, pair["up"], pair["down"])

    def _relay(self, up: int, down: int) -> None:
        import socket

        from harmonify.system.box import proxy

        try:
            s = socket.create_connection(("127.0.0.1", self.port), timeout=proxy.TIMEOUT)
            s.settimeout(None)
        except OSError:
            for h in (up, down):
                _k32.CloseHandle(h)
            return
        with self._lock:
            self._live[up] = (s, up, down)
            if self._closed:  # close() ran before this relay was on its list
                s.shutdown(socket.SHUT_RDWR)

        def upward() -> None:
            try:
                while data := _read(up, 65536):
                    s.sendall(data)
            except OSError:
                pass
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_WR)

        t = threading.Thread(target=upward, daemon=True, name="box-pipe-up")
        t.start()
        try:
            while data := s.recv(65536):
                if not _write(down, data):
                    break
        except OSError:
            pass
        _k32.FlushFileBuffers(down)
        while t.is_alive():  # never waited behind
            _cancel_io(t)
            t.join(0.05)
        for h in (down, up):
            _k32.DisconnectNamedPipe(h)
        with self._lock:
            del self._live[up]
            for h in (down, up):
                _k32.CloseHandle(h)
        s.close()


def _cancel_io(t: threading.Thread) -> None:
    """Ends `t`'s blocking pipe call, which then fails. Never another call on the same handle instead: synchronous I/O
    on one handle runs one call at a time, so a DisconnectNamedPipe waits behind a read that never ends (measured)."""
    if t.native_id and (h := _k32.OpenThread(0x0001, False, t.native_id)):  # THREAD_TERMINATE
        _k32.CancelSynchronousIo(h)
        _k32.CloseHandle(h)


def _read(h: int, n: int) -> bytes:
    buf, got = ctypes.create_string_buffer(n), w.DWORD()
    if not _k32.ReadFile(h, buf, n, ctypes.byref(got), None):
        return b""
    return buf.raw[:got.value]


def _write(h: int, data: bytes) -> bool:
    done = w.DWORD()
    return bool(_k32.WriteFile(h, data, len(data), ctypes.byref(done), None))


def _name(h: int) -> str:
    buf, n = ctypes.create_unicode_buffer(256), w.DWORD()
    _u32.GetUserObjectInformationW(h, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(n))
    return buf.value


def _let_in(h: int, sid: str, rights: str = "GA", kind: int = SE_WINDOW_OBJECT,
            what: str = "this sign-in's window station") -> None:
    """Lets `sid` into the window station `h` (or `what` of `kind`) with `rights`. OSError when it can't: a box on a
    station it can't open ends silently at its start (0xC0000142)."""
    sd, text = P(), w.LPWSTR()
    if err := _adv.GetSecurityInfo(h, kind, DACL_INFO, None, None, None, None, ctypes.byref(sd)):
        raise OSError(0, f"harmonify's sandbox can't read {what} ({ctypes.FormatError(err)})")
    try:
        if not _adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, DACL_INFO, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        sddl = text.value or ""
        _k32.LocalFree(ctypes.cast(text, P))
    finally:
        _k32.LocalFree(sd)
    if f";;;{sid})" in sddl:  # the whole SID: S-1-15-2-2 begins some AppContainers' own
        return
    new = P()
    if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(f"{sddl}(A;;{rights};;;{sid})", 1,
                                                                     ctypes.byref(new), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present, dacl, defaulted = w.BOOL(), P(), w.BOOL()
        _adv.GetSecurityDescriptorDacl(new, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted))
        if err := _adv.SetSecurityInfo(h, kind, DACL_INFO, None, None, dacl, None):
            raise OSError(0, f"harmonify's sandbox can't let its box into {what} ({ctypes.FormatError(err)})")
    finally:
        _k32.LocalFree(new)


_OWNER = threading.RLock()  # this process's one window station for boxes and its desktops
_STATION: dict[str, Any] = {}  # its name, handle, a box's rights there, its security as found, whether it got a label
_LOW_STATION: dict[str, Any] = {}  # the Low box's: its name, handle, whether it is the sign-in's own
# the Low box's job: nothing of its station's but its own desktop: no clipboard, global atoms, other processes' windows
# or handles, desktop switch, system or display settings, sign-out
LOW_UI = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40 | 0x80


def _station(user: str) -> dict[str, Any]:
    """This process's window station for every box it starts, away from the user's clipboard and screen, made once:
    the one Windows names after this sign-in (a standard account may make only that one, as in Chromium's sandbox),
    else one of its own, else (a standard account's scheduled task or SSH, measured) the sign-in's own non-interactive
    station, never WinSta0, with STATION_RIGHTS only. What it changed goes back when this process ends."""
    with _OWNER:
        if _STATION:
            return _STATION
        sd = _descriptor(f"D:(A;;GA;;;{user})")
        try:
            sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
            current = _u32.GetProcessWindowStation()
            ws = _u32.CreateWindowStationW(None, 0, WINSTA_ALL | WRITE_OWNER, ctypes.byref(sa))
            if ws and _name(ws) == _name(current):  # this sign-in's own is the one it already uses: not a box's
                _u32.CloseWindowStation(ws)
                ws = None
            if not ws:
                ws = _u32.CreateWindowStationW(f"harmonify-box-{os.getpid()}", 0, WINSTA_ALL | WRITE_OWNER,
                                               ctypes.byref(sa))
        finally:
            _k32.LocalFree(sd)
        rights, name = "GA", _name(ws) if ws else _name(current)  # a handle opened for its rights can't read it
        if not ws:
            err = ctypes.get_last_error()
            if name.lower() == "winsta0" or not (ws := _u32.OpenWindowStationW(name, False, SHARED_STATION | WRITE_OWNER)
                                                 or _u32.OpenWindowStationW(name, False, SHARED_STATION)):
                raise OSError(0, f"{NO_DESKTOP} ({ctypes.FormatError(err).strip()})", None, err)
            rights = hex(STATION_RIGHTS)
        found = P()
        if err := _adv.GetSecurityInfo(ws, SE_WINDOW_OBJECT, DACL_INFO | LABEL_INFO, None, None, None, None,
                                       ctypes.byref(found)):
            _u32.CloseWindowStation(ws)
            raise OSError(0, f"harmonify's sandbox can't read this sign-in's window station ({ctypes.FormatError(err)})")
        _STATION.update(name=name, handle=ws, rights=rights, found=found, labelled=False)
        atexit.register(_close_station)
        return _STATION


def _low_station(user: str) -> dict[str, Any]:
    """The Low box's window station, never the AppContainer boxes': once one has run there, every Low process after it
    ends at its start (0xC0000142, measured). On the Windows desktop, WinSta0 as Chromium's sandbox uses it, its
    clipboard, atoms and windows kept from the commands by LOW_UI; else a station of its own; else NO_DESKTOP (a
    standard account over SSH or in a scheduled task)."""
    with _OWNER:
        if _LOW_STATION:
            return _LOW_STATION
        current = _u32.GetProcessWindowStation()
        if _name(current).lower() == "winsta0":
            own, me = w.HANDLE(), _k32.GetCurrentProcess()
            if not _k32.DuplicateHandle(me, current, me, ctypes.byref(own), 0, False, 2):  # DUPLICATE_SAME_ACCESS
                raise ctypes.WinError(ctypes.get_last_error())
            _LOW_STATION.update(name=_name(current), handle=own.value, shared=True, rights="GA", labelled=True)
        else:
            sd = _descriptor(f"D:(A;;GA;;;{user})")
            try:
                sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
                ws = _u32.CreateWindowStationW(f"harmonify-low-{os.getpid()}", 0, WINSTA_ALL | WRITE_OWNER,
                                               ctypes.byref(sa))
                err = ctypes.get_last_error()
            finally:
                _k32.LocalFree(sd)
            if not ws:
                raise OSError(0, f"{NO_DESKTOP} ({ctypes.FormatError(err).strip()})", None, err)
            _LOW_STATION.update(name=_name(ws), handle=ws, shared=False, rights="GA", labelled=False)
        atexit.register(_close_station)
        return _LOW_STATION


def _desktop(user: str, sid: str, low: bool = False, st: dict[str, Any] | None = None) -> tuple[str, int, int]:
    """A new desktop for the box in this process's station, which lets `sid` in too; `low`: Low-labelled, for a native
    host. "station\\desktop", a station handle and the desktop's. They go when the last handle does."""
    import secrets

    with _OWNER:  # making it switches this process's station
        st = _station(user) if st is None else st
        ws = st["handle"]
        if not st.get("shared"):  # never the sign-in's screen station
            _let_in(ws, sid, hex(STATION_RIGHTS) if low else st["rights"])
        if low and not st["labelled"]:
            label = _descriptor(LOW_LABEL)
            try:
                _set_security(ws, label, LABEL_INFO)
            finally:
                _k32.LocalFree(label)
            st["labelled"] = True
        # a new name each time: Windows opens a desktop whose name exists with its first access list, which may name
        # another profile only (its boxes then end silently at their start, 0xC0000142)
        desk = f"harmonify-box-{os.getpid()}-{secrets.token_hex(4)}"
        sd = _descriptor(f"D:(A;;GA;;;{user})(A;;GA;;;{sid})" + (LOW_LABEL if low else ""))
        try:
            sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
            current = _u32.GetProcessWindowStation()
            _u32.SetProcessWindowStation(ws)
            dk = _u32.CreateDesktopW(desk, None, None, 0, DESKTOP_ALL, ctypes.byref(sa))
            err = ctypes.get_last_error()
            _u32.SetProcessWindowStation(current)
        finally:
            _k32.LocalFree(sd)
        if not dk:
            raise ctypes.WinError(err)
        own, me = w.HANDLE(), _k32.GetCurrentProcess()
        if not _k32.DuplicateHandle(me, ws, me, ctypes.byref(own), 0, False, 2):  # DUPLICATE_SAME_ACCESS
            err = ctypes.get_last_error()
            _u32.CloseDesktop(dk)
            raise ctypes.WinError(err)
        return f"{st['name']}\\{desk}", own.value, dk


def _descriptor(sddl: str) -> Any:
    """The caller LocalFrees it."""
    sd = P()
    if not _adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return sd


def _set_security(h: int, sd: Any, flags: int) -> None:
    """No label in `sd` clears `h`'s, through an empty list: a missing one keeps the label (measured)."""
    present, defaulted, dacl, sacl = w.BOOL(), w.BOOL(), P(), P()
    _adv.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted))
    _adv.GetSecurityDescriptorSacl(sd, ctypes.byref(present), ctypes.byref(sacl), ctypes.byref(defaulted))
    empty = ctypes.create_string_buffer(8)
    if flags & LABEL_INFO and not sacl.value:
        if not _adv.InitializeAcl(empty, len(empty), 2):  # ACL_REVISION
            raise ctypes.WinError(ctypes.get_last_error())
        sacl = ctypes.cast(empty, P)
    if err := _adv.SetSecurityInfo(h, SE_WINDOW_OBJECT, flags, None, None, dacl if flags & DACL_INFO else None,
                                   sacl if flags & LABEL_INFO else None):
        raise OSError(0, f"harmonify's sandbox can't set this sign-in's window station ({ctypes.FormatError(err)})")


def _close_station() -> None:
    """This process's station put back as it found it, once, at its end. A box started after would not start."""
    with _OWNER:
        for _, ws, dk in _DESKTOPS.values():
            _u32.CloseDesktop(dk)
            _u32.CloseWindowStation(ws)
        _DESKTOPS.clear()
        if _LOW_STATION:  # its own goes with its handle, the sign-in's is left as it was
            _u32.CloseWindowStation(_LOW_STATION.pop("handle"))
            _LOW_STATION.clear()
        if not _STATION:
            return
        st = dict(_STATION)
        _STATION.clear()
        try:
            _set_security(st["handle"], st["found"], DACL_INFO | (LABEL_INFO if st["labelled"] else 0))
        finally:
            _k32.LocalFree(st["found"])
            _u32.CloseWindowStation(st["handle"])


def _std_handles(stdin: bool = True, quiet: bool = False) -> list[int]:
    """This process's standard handles as inheritable copies (NUL for a missing one)."""
    me, out = _k32.GetCurrentProcess(), []
    for n in (-10, -11, -12):
        h = _k32.GetStdHandle(n) if (stdin or n != -10) and not quiet else None
        if not h or h == w.HANDLE(-1).value:
            h = _k32.CreateFileW("NUL", 0xC0000000, 3, None, 3, 0, None)
        dup = w.HANDLE()
        if not _k32.DuplicateHandle(me, h, me, ctypes.byref(dup), 0, True, 2):  # DUPLICATE_SAME_ACCESS
            raise ctypes.WinError(ctypes.get_last_error())
        out.append(dup.value)
    return out


def _profile_name(policy: Policy) -> str:
    return NAME + FETCH if policy.net == "fetch" else NAME


def _local(policy: Policy, env: dict[str, str]) -> str:
    """The LOCALAPPDATA the box's block names, which Windows requires (error 203 without, measured)."""
    up = {k.upper(): v for k, v in env.items()}
    return up.get("LOCALAPPDATA") or up.get("TEMP") or up.get("TMP") or str(policy.rw[0] if policy.rw else policy.cwd)


def environment(policy: Policy, port: int = 0, name: str = "") -> dict[str, str]:
    """The whole environment a command in a box of `policy` starts with. Windows sets an AppContainer's LOCALAPPDATA,
    TEMP and TMP under <LOCALAPPDATA>\\Packages\\<profile>\\AC whatever the block says. A fetch box's proxy is
    uppercase only."""
    env = _box_env(policy)
    up = {k.upper() for k in env}
    ac = Path(_local(policy, env)) / "Packages" / (name or _profile_name(policy)).lower() / "AC"
    out = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ and k not in up}
    out |= {k: v for k, v in env.items() if k.upper() not in ("LOCALAPPDATA", "TEMP", "TMP")}
    out |= {"LOCALAPPDATA": str(ac), "TEMP": str(ac / "Temp"), "TMP": str(ac / "Temp")}
    if policy.net == "fetch":
        out |= {"HTTPS_PROXY": f"http://127.0.0.1:{port}", "HTTP_PROXY": f"http://127.0.0.1:{port}"}
    return out


def _env_block(policy: Policy, name: str, env: dict[str, str]) -> Any:
    """Windows refuses a block without LOCALAPPDATA (error 203, measured), so it is a folder of the box's own, with its
    AppContainer Temp folder made first."""
    up = {k.upper() for k in env}
    own = _local(policy, env)
    (Path(own) / "Packages" / name.lower() / "AC" / "Temp").mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in env.items() if k.upper() != "LOCALAPPDATA"} | {"LOCALAPPDATA": own}
    # Windows programs need SYSTEMROOT (Winsock, the crypto API) whatever the policy names
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ and k not in up} | env
    return ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in env.items()) + "\0")


def _box_env(policy: Policy) -> dict[str, str]:
    """The policy's environment with its PATH's MSYS and Cygwin folders left out."""
    from harmonify.system.box import without_msys

    return {k: without_msys(v) if k.upper() == "PATH" else v for k, v in policy.env.items()}


def _which(name: str, env: dict[str, str]) -> str:
    if os.path.isabs(name):
        return name
    found = shutil.which(name, path=next((v for k, v in env.items() if k.upper() == "PATH"), ""))
    if found is None:
        raise OSError(f"{name}: not found on the sandbox's PATH")
    return found


def start(policy: Policy, name: str, sid: str, caps: list[str], argv: list[str], desktop: str,
          stdin: bool = True, contained: bool = False, quiet: bool = False, low: bool = False) -> int:
    """Runs `argv` in the AppContainer `sid`, or (`contained`) in a process container made for `policy`; its exit code.
    The job ends the box when this process ends; a container's ends when the command does, like Codex's, so nothing it
    left running outlives it."""
    from harmonify.system import win32
    from harmonify.system.box import mxc

    secenv = _container(policy, {"engine": mxc.MECHANISM} if contained else {})
    token = low_token() if low else None
    try:
        process, job = _spawn(policy, name, sid, caps, argv, desktop, _std_handles(stdin, quiet), secenv=secenv,
                              token=token)
        _k32.WaitForSingleObject(process, INFINITE)
        code = w.DWORD()
        _k32.GetExitCodeProcess(process, ctypes.byref(code))
        if secenv is not None or low:
            win32.close(process)
            win32.close(job)
    finally:
        _close_container(secenv)
        if token is not None:
            _k32.CloseHandle(token)
    if code.value >= 0xC0000000:  # Windows' own status, not the program's exit: it may never have run to say why
        print(f"harmonify: Windows ended the command in the sandbox with status {code.value:#x}", file=sys.stderr,
              flush=True)
    return code.value


def _spawn(policy: Policy, name: str, sid: str, caps: list[str], argv: list[str], station: str, handles: list[int],
           inherit: list[int] | tuple[int, ...] = (), secenv: int | None = None,
           token: int | None = None) -> tuple[int, int]:
    """`argv` started in the AppContainer `sid`, the process container `secenv` or, with `token`, the Low box; `handles`
    are closed here once given. Its process handle and the job that ends it and all it starts."""
    from harmonify.system import win32
    from harmonify.system.box import mxc

    if token is not None:  # the Low box: this account's own token, only its integrity lowered
        box_ = None
    elif secenv is None:
        own = [_sid(sid), *(_sid(c) for c in caps)]
        arr = (_SidAndAttributes * max(1, len(caps)))()
        for i, c in enumerate(own[1:]):
            arr[i].Sid, arr[i].Attributes = c, SE_GROUP_ENABLED
        sc = _SecurityCapabilities(own[0], arr if caps else None, len(caps), 0)
        box_ = (ATTR_SECURITY_CAPABILITIES, ctypes.byref(sc), ctypes.sizeof(sc))
    else:
        held = w.HANDLE(secenv)
        box_ = (mxc.ATTR_SECURITY_ENVIRONMENT, ctypes.byref(held), ctypes.sizeof(held))
    given = [*handles, *inherit]
    hl = (w.HANDLE * len(given))(*given)
    size = ctypes.c_size_t()
    listed = [a for a in (box_, (ATTR_HANDLE_LIST, hl, ctypes.sizeof(hl))) if a is not None]
    _k32.InitializeProcThreadAttributeList(None, len(listed), 0, ctypes.byref(size))
    attrs = ctypes.create_string_buffer(size.value)
    if not _k32.InitializeProcThreadAttributeList(attrs, len(listed), 0, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for attr, value, n in listed:
            if not _k32.UpdateProcThreadAttribute(attrs, 0, attr, ctypes.cast(value, P), n, None, None):
                raise ctypes.WinError(ctypes.get_last_error())
        si = _StartupInfoEx()
        si.StartupInfo.cb = ctypes.sizeof(_StartupInfoEx)
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = handles
        desk = ctypes.create_unicode_buffer(station)
        si.StartupInfo.lpDesktop = ctypes.cast(desk, w.LPWSTR)
        si.lpAttributeList = ctypes.cast(attrs, P)
        app = secenv is None and token is None
        seen = _box_env(policy) if app else mxc.env(policy)
        env = _env_block(policy, name, seen) if app else mxc.block(policy)
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline([_which(argv[0], seen), *argv[1:]]))
        pi = _ProcessInformation()
        flags = EXTENDED_STARTUPINFO | SUSPENDED | NO_WINDOW | UNICODE_ENV
        if token is not None:
            ok = _adv.CreateProcessAsUserW(token, None, line, None, None, True, flags, env, str(policy.cwd),
                                           ctypes.byref(si), ctypes.byref(pi))
        else:
            ok = _k32.CreateProcessW(None, line, None, None, True, flags, env, str(policy.cwd), ctypes.byref(si),
                                     ctypes.byref(pi))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _k32.DeleteProcThreadAttributeList(attrs)
        for h in handles:
            _k32.CloseHandle(h)
    job = win32.job()
    try:
        ui = ctypes.c_uint32(LOW_UI)  # JobObjectBasicUIRestrictions
        if token is not None and not win32.kernel32.SetInformationJobObject(job, 4, ctypes.byref(ui), 4):
            raise ctypes.WinError(ctypes.get_last_error())
        win32.assign(job, pi.hProcess)
    except OSError:
        _k32.TerminateProcess(pi.hProcess, 1)
        win32.close(job)
        raise
    _k32.ResumeThread(pi.hThread)
    _k32.CloseHandle(pi.hThread)
    return pi.hProcess, job


def bridge(up: str, down: str, argv: list[str]) -> int:
    """Inside a fetch box: listens on a free port of 127.0.0.1, carries each connection over a pipe pair, runs `argv`
    with that port as its proxy."""
    import secrets
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)

    def pipe(name: str) -> Any:
        for _ in range(100):  # every waiting instance taken: the next one comes within moments
            try:
                return open(name, "r+b", buffering=0)  # noqa: SIM115
            except OSError:
                time.sleep(0.05)
        return open(name, "r+b", buffering=0)  # noqa: SIM115

    def one(c: socket.socket) -> None:
        cid = secrets.token_bytes(16)
        try:
            u = pipe(up)
            d = pipe(down)
            u.write(cid)
            d.write(cid)
        except OSError:
            c.close()
            return

        def upward() -> None:
            try:
                while data := c.recv(65536):
                    u.write(data)
            except OSError:
                pass
            with contextlib.suppress(OSError):
                u.close()

        threading.Thread(target=upward, daemon=True).start()
        try:
            while data := d.read(65536):
                c.sendall(data)
        except OSError:
            pass
        with contextlib.suppress(OSError):
            c.shutdown(socket.SHUT_RDWR)
        c.close()
        d.close()

    def serve() -> None:
        while True:
            c, _ = srv.accept()
            threading.Thread(target=one, args=(c,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    proxy_url = f"http://127.0.0.1:{srv.getsockname()[1]}"  # uppercase only: a lowercase one makes ohpm CONNECT
    return subprocess.call(argv, env=dict(os.environ, HTTPS_PROXY=proxy_url, HTTP_PROXY=proxy_url))


def main(argv: list[str]) -> int:
    from harmonify.system.box import launcher

    mode, rest = argv[0], argv[1:]
    sep = rest.index("--")
    if mode == "bridge":
        up, down = rest[:sep]
        return bridge(up, down, rest[sep + 1:])
    if mode == "low":  # a host's command through the round's Low box
        (path,) = rest[:sep]
        try:
            code = run(Path(path), ready(Path(path)), rest[sep + 1:], stdin=True)
        except (OSError, KeyError, ValueError) as e:
            print(f"harmonify: the sandbox couldn't start: {getattr(e, 'strerror', None) or e}", file=sys.stderr)
            return launcher.REFUSED
        return code - 2**32 if code >= 2**31 else code
    (path,) = rest[:sep]
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    os.unlink(path)
    try:
        code = start(launcher.load(data["policy"].encode()), data["name"], data["sid"], data["caps"], rest[sep + 1:],
                     data["desktop"])
    except OSError as e:
        print(f"harmonify: the sandbox couldn't start: {e.strerror or e}", file=sys.stderr)
        return launcher.REFUSED
    return code - 2**32 if code >= 2**31 else code  # sys.exit takes a signed int; Windows reads it back unsigned


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
