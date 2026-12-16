"""The Win32 calls harmonify makes, through ctypes over kernel32, advapi32, secur32, shell32 and ole32. Imported only on
Windows."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import functools
import msvcrt
import os
import subprocess
import uuid
from collections.abc import Iterator
from ctypes import wintypes
from typing import Literal

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

kernel32.GetUserDefaultUILanguage.restype = wintypes.WORD
kernel32.LCIDToLocaleName.argtypes = (wintypes.DWORD, wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD)


def ui_language() -> int:
    """The user's display language (an LCID, e.g. 0x0804 for Simplified Chinese)."""
    return kernel32.GetUserDefaultUILanguage()


def locale_name(lcid: int) -> str:
    """The LCID as a locale name (zh-CN, en-US), '' when Windows has none for it."""
    buf = ctypes.create_unicode_buffer(85)  # LOCALE_NAME_MAX_LENGTH
    return buf.value if kernel32.LCIDToLocaleName(lcid, buf, len(buf), 0) else ""


kernel32.GetSystemDirectoryW.argtypes = (wintypes.LPWSTR, wintypes.UINT)
kernel32.GetSystemDirectoryW.restype = wintypes.UINT


def system_dir() -> str:
    """Windows' System32 folder as Windows itself names it, never from the environment (an empty or relative
    SystemRoot would make it a folder under the current one)."""
    buf = ctypes.create_unicode_buffer(32768)
    n = kernel32.GetSystemDirectoryW(buf, len(buf))
    if not 0 < n < len(buf):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.value

DRIVE_REMOTE = 4

kernel32.GetVolumePathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
kernel32.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetVolumeInformationW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPDWORD,
                                           wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPWSTR, wintypes.DWORD)


def filesystem(path: object) -> str:
    """The volume's file system name (NTFS, exFAT, FAT32, ...), or "remote" for a network drive; '' when unknown."""
    root = ctypes.create_unicode_buffer(1024)
    if not kernel32.GetVolumePathNameW(os.fspath(path), root, len(root)):
        return ""
    if kernel32.GetDriveTypeW(root.value) == DRIVE_REMOTE:
        return "remote"
    name = ctypes.create_unicode_buffer(261)
    if not kernel32.GetVolumeInformationW(root.value, None, 0, None, None, None, name, len(name)):
        return ""
    return name.value


GENERIC_READ, GENERIC_WRITE, DELETE, FILE_READ_ATTRIBUTES = 0x80000000, 0x40000000, 0x00010000, 0x80
SHARE_READ, SHARE_WRITE, SHARE_DELETE = 1, 2, 4
CREATE_NEW, OPEN_EXISTING, OPEN_ALWAYS = 1, 3, 4
FLAG_BACKUP_SEMANTICS, FLAG_OPEN_REPARSE_POINT = 0x02000000, 0x00200000
# a named pipe reached through a swapped-in junction may only identify the caller, never act as it
SQOS_IDENTIFICATION = 0x00100000 | 0x00010000  # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
# FILE_GENERIC_WRITE without FILE_WRITE_DATA: every write goes to the end of the file, atomically (POSIX O_APPEND)
APPEND_ONLY = 0x00120116 & ~0x2
ATTR_DIRECTORY, ATTR_REPARSE_POINT = 0x10, 0x400
# a folder held against renames: Windows checks (and records) a handle's share mode only when it asks for data access,
# so FILE_LIST_DIRECTORY | FILE_TRAVERSE besides the attributes; without delete sharing nothing can rename it then
FOLDER_HOLD = FILE_READ_ATTRIBUTES | 0x1 | 0x20
ERROR_ALREADY_EXISTS = 183
INVALID_HANDLE = wintypes.HANDLE(-1).value
FILE_ATTRIBUTE_TAG_INFO, FILE_DISPOSITION_INFO = 9, 4

kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE)
kernel32.ReOpenFile.restype = wintypes.HANDLE
kernel32.ReOpenFile.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
kernel32.SetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
kernel32.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD


def _error(path: object) -> OSError:
    """The last Win32 error as Python raises it (FileNotFoundError for 2 and 3, PermissionError for 5, ...)."""
    code = ctypes.get_last_error()
    return OSError(0, ctypes.FormatError(code).strip(), str(path), code)


def long_path(p: object) -> str:
    r"""`p` absolute, with the \\?\ prefix: no 260-character limit, whatever the long-paths setting."""
    s = os.path.abspath(os.fspath(p))
    if s.startswith("\\\\?\\"):
        return s
    return "\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s


def _open(path: str, access: int, share: int, disposition: int, flags: int) -> int:
    h = kernel32.CreateFileW(long_path(path), access, share, None, disposition, flags, None)
    if h in (None, INVALID_HANDLE):
        raise _error(path)
    return h


def held_by_another(path: object) -> None:
    """Raises Windows' own error when another program holds `path` without sharing (32, 33): os.open goes through
    the C runtime, which keeps only its errno. Anything else, a permission denied included, returns."""
    try:
        close(_open(str(path), GENERIC_READ, SHARE_READ | SHARE_WRITE | SHARE_DELETE, OPEN_EXISTING,
                    FLAG_OPEN_REPARSE_POINT))
    except OSError as e:
        if e.winerror in (32, 33):
            raise


def _attributes(h: int, path: object) -> int:
    info = (wintypes.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO: the attributes, the reparse tag
    if not kernel32.GetFileInformationByHandleEx(h, FILE_ATTRIBUTE_TAG_INFO, info, ctypes.sizeof(info)):
        raise _error(path)
    return info[0]


def final_path(h: int, path: object) -> str:
    """Where the handle `h` really is (links and junctions resolved), normcased."""
    buf = ctypes.create_unicode_buffer(1024)
    while True:
        n = kernel32.GetFinalPathNameByHandleW(h, buf, len(buf), 0)
        if not n:
            raise _error(path)
        if n < len(buf):
            return os.path.normcase(buf.value)
        buf = ctypes.create_unicode_buffer(n + 1)


def _delete(h: int) -> None:
    """Deletes the file `h` is open on, through a second handle with DELETE (the first one never has it)."""
    d = kernel32.ReOpenFile(h, DELETE, SHARE_READ | SHARE_WRITE | SHARE_DELETE, 0)
    if d in (None, INVALID_HANDLE):
        return
    try:
        yes = wintypes.BOOLEAN(True)
        kernel32.SetFileInformationByHandle(d, FILE_DISPOSITION_INFO, ctypes.byref(yes), ctypes.sizeof(yes))
    finally:
        kernel32.CloseHandle(d)


def open_in(folder: object, name: str, flags: int, under: str | None = None) -> int:
    """files.open_in's Windows body: a CRT descriptor for `name` in `folder`, never through a link or junction. The
    folder is held without delete sharing (it can't be renamed or swapped meanwhile) and refused if it is a reparse
    point, as is the file. A held empty folder can still be turned into a junction in place, so the file's real path
    must lie under the folder's before anything is truncated or written; a file this call created is deleted again
    when it doesn't. `under`: the folder's real path as `held` found it; the folder opened again must still be it."""
    where = os.path.join(os.fspath(folder), name)
    d = _open(os.fspath(folder), FOLDER_HOLD, SHARE_READ | SHARE_WRITE, OPEN_EXISTING,
              FLAG_BACKUP_SEMANTICS | FLAG_OPEN_REPARSE_POINT)
    try:
        attrs = _attributes(d, folder)
        if attrs & ATTR_REPARSE_POINT:
            raise OSError(errno.ELOOP, "a link or junction, never followed", os.fspath(folder))
        if not attrs & ATTR_DIRECTORY:
            raise NotADirectoryError(errno.ENOTDIR, "not a folder", os.fspath(folder))
        root = final_path(d, folder)
        if under is not None and root != under:
            raise OSError(errno.ELOOP, "reached through a link or junction, never followed", os.fspath(folder))
        write = APPEND_ONLY if flags & os.O_APPEND else GENERIC_WRITE
        access = FILE_READ_ATTRIBUTES | {os.O_RDONLY: GENERIC_READ, os.O_WRONLY: write,
                                         os.O_RDWR: GENERIC_READ | write}[flags & 3]
        if flags & os.O_CREAT:
            disposition = CREATE_NEW if flags & os.O_EXCL else OPEN_ALWAYS  # never CREATE_ALWAYS: no truncate yet
        else:
            disposition = OPEN_EXISTING
        h = _open(where, access, SHARE_READ | SHARE_WRITE | SHARE_DELETE, disposition,
                  FLAG_OPEN_REPARSE_POINT | SQOS_IDENTIFICATION)
        created = disposition == CREATE_NEW or (disposition == OPEN_ALWAYS
                                               and ctypes.get_last_error() != ERROR_ALREADY_EXISTS)
        try:
            if _attributes(h, where) & ATTR_REPARSE_POINT:
                raise OSError(errno.ELOOP, "a link or junction, never followed", where)
            if not final_path(h, where).startswith(root.rstrip("\\") + "\\"):
                raise OSError(errno.ELOOP, "reached through a link or junction, never followed", where)
            fd = msvcrt.open_osfhandle(h, flags & os.O_APPEND)  # binary: no line-ending translation
        except BaseException:
            if created:
                _delete(h)
            kernel32.CloseHandle(h)
            raise
    finally:
        kernel32.CloseHandle(d)
    if flags & os.O_TRUNC and not created:
        try:
            os.ftruncate(fd, 0)
        except BaseException:
            os.close(fd)
            raise
    return fd


@contextlib.contextmanager
def held(root: object, parts: tuple[str, ...], make: bool) -> Iterator[tuple[str, str]]:
    """files' walk beneath `root` on Windows: `root` and each folder of `parts` opened in turn and held, without
    delete sharing (none of them can be renamed, deleted or swapped for a junction while held), until the caller's
    leaf is open. A reparse point or a non-folder on the way is refused, as is a
    folder whose real path isn't under the one before it (an empty held folder turned into a junction in place).
    Yields the last folder's path and its real path (open_in's `under`). `make`: missing folders are made on the
    way."""
    handles: list[int] = []
    folder, parent = os.fspath(root), ""
    try:
        for name in ("", *parts):
            if name:
                folder = os.path.join(folder, name)
                if make:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(long_path(folder))
            h = _open(folder, FOLDER_HOLD, SHARE_READ | SHARE_WRITE, OPEN_EXISTING,
                      FLAG_BACKUP_SEMANTICS | FLAG_OPEN_REPARSE_POINT)
            handles.append(h)
            attrs = _attributes(h, folder)
            if attrs & ATTR_REPARSE_POINT:
                raise OSError(errno.ELOOP, "a link or junction, never followed", folder)
            if not attrs & ATTR_DIRECTORY:
                raise NotADirectoryError(errno.ENOTDIR, "not a folder", folder)
            real = final_path(h, folder)
            if parent and not real.startswith(parent.rstrip("\\") + "\\"):
                raise OSError(errno.ELOOP, "reached through a link or junction, never followed", folder)
            parent = real
        yield folder, parent
    finally:
        for h in handles:
            kernel32.CloseHandle(h)


LOCK_EXCLUSIVE, LOCK_FAIL_IMMEDIATELY = 2, 1
ERROR_LOCK_VIOLATION, ERROR_NOT_LOCKED = 33, 158
# one byte far past the holder text: Windows locks are mandatory, and the text must stay readable
LOCK_AT = 0x7FFF_FFFF_0000_0000


class _Overlapped(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", wintypes.DWORD),
                ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]


kernel32.LockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                ctypes.POINTER(_Overlapped))
kernel32.UnlockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(_Overlapped))


def _at() -> _Overlapped:
    return _Overlapped(Offset=LOCK_AT & 0xFFFFFFFF, OffsetHigh=LOCK_AT >> 32)


def lock_range(fd: int, shared: bool) -> None:
    """Takes the lock byte of `fd`'s file, shared or exclusive, without waiting: BlockingIOError when another handle
    (in this process too) holds it in a conflicting way. Freed with the handle or the process."""
    flags = LOCK_FAIL_IMMEDIATELY | (0 if shared else LOCK_EXCLUSIVE)
    if not kernel32.LockFileEx(msvcrt.get_osfhandle(fd), flags, 0, 1, 0, ctypes.byref(_at())):
        code = ctypes.get_last_error()
        if code == ERROR_LOCK_VIOLATION:
            raise BlockingIOError(errno.EAGAIN, "held by another", None)
        raise OSError(0, ctypes.FormatError(code).strip(), None, code)


def unlock_range(fd: int) -> None:
    """Frees the lock byte now (closing the handle frees it too, but not at once)."""
    kernel32.UnlockFileEx(msvcrt.get_osfhandle(fd), 0, 1, 0, ctypes.byref(_at()))


kernel32.WriteFile.argtypes = (wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPVOID)


def pipe_closed(fd: int) -> bool:
    """Whether `fd` refuses even an empty write, as a pipe its reader closed does. Only WriteFile tells: the C runtime's
    write() returns 0 for an empty write without asking Windows."""
    return not kernel32.WriteFile(msvcrt.get_osfhandle(fd), b"", 0, ctypes.byref(wintypes.DWORD()), None)


kernel32.SetFileAttributesW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD)


def set_attributes(path: object, attributes: int) -> None:
    if not kernel32.SetFileAttributesW(long_path(path), attributes):
        raise _error(path)


advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
SYSTEM, ADMINS = "S-1-5-18", "S-1-5-32-544"
OWNER_INFO, DACL_INFO, PROTECTED_DACL_INFO = 0x1, 0x4, 0x80000000
SE_FILE_OBJECT, SE_DACL_PROTECTED, TOKEN_QUERY, TOKEN_USER = 1, 0x1000, 0x8, 1
READ_CONTROL = 0x00020000
ALLOWED_ACE, DENIED_ACE = 0, 1


class _Acl(ctypes.Structure):
    _fields_ = [("AclRevision", ctypes.c_ubyte), ("Sbz1", ctypes.c_ubyte), ("AclSize", wintypes.WORD),
                ("AceCount", wintypes.WORD), ("Sbz2", wintypes.WORD)]


class _AceHeader(ctypes.Structure):
    _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]


P = ctypes.c_void_p
advapi32.GetNamedSecurityInfoW.argtypes = (wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(P),
                                           ctypes.POINTER(P), ctypes.POINTER(P), ctypes.POINTER(P), ctypes.POINTER(P))
advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
advapi32.GetSecurityInfo.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(P), ctypes.POINTER(P),
                                     ctypes.POINTER(P), ctypes.POINTER(P), ctypes.POINTER(P))
advapi32.GetSecurityInfo.restype = wintypes.DWORD
advapi32.SetNamedSecurityInfoW.argtypes = (wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, P, P, P, P)
advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
advapi32.GetSecurityDescriptorControl.argtypes = (P, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD))
advapi32.GetSecurityDescriptorDacl.argtypes = (P, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(P),
                                               ctypes.POINTER(wintypes.BOOL))
advapi32.GetAce.argtypes = (P, wintypes.DWORD, ctypes.POINTER(P))
advapi32.ConvertSidToStringSidW.argtypes = (P, ctypes.POINTER(wintypes.LPWSTR))
advapi32.ConvertStringSidToSidW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(P))
advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD,
                                                                          ctypes.POINTER(P), P)
advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
advapi32.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, P, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD))
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.LocalFree.argtypes = (P,)


def _check(ok: object, path: object = None) -> None:
    if not ok:
        raise _error(path)


def _sid_text(sid: object) -> str:
    text = wintypes.LPWSTR()
    _check(advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)))
    try:
        return text.value or ""
    finally:
        kernel32.LocalFree(ctypes.cast(text, P))


@functools.cache
def user_sid() -> str:
    """The SID of the account this process runs as (S-1-5-21-...)."""
    token = wintypes.HANDLE()
    _check(advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)))
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, TOKEN_USER, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        _check(advapi32.GetTokenInformation(token, TOKEN_USER, buf, size, ctypes.byref(size)))
        return _sid_text(ctypes.cast(buf, ctypes.POINTER(P))[0])  # TOKEN_USER starts with the SID's address
    finally:
        kernel32.CloseHandle(token)


def security(path: object) -> tuple[str, bool, list[tuple[int, str]]]:
    """`path`'s owner SID, whether its access list is protected (inherits nothing), and its entries as (type, SID);
    no access list at all (everyone may do anything) reads as one entry for Everyone."""
    owner, dacl, sd = P(), P(), P()
    err = advapi32.GetNamedSecurityInfoW(os.fspath(path), SE_FILE_OBJECT, OWNER_INFO | DACL_INFO, ctypes.byref(owner),
                                         None, ctypes.byref(dacl), None, ctypes.byref(sd))
    return _walk(err, owner, dacl, sd, path)


def held_security(path: object) -> tuple[str, bool, list[tuple[int, str]]] | None:
    """security(path) read through one handle on the name itself, never followed: None when it is a link or junction
    (a reparse point). GetNamedSecurityInfoW follows one, so a name another account switches between its own folder
    and a junction to one of this account's could show this account's rights at one look and its folder at the next."""
    h = _open(os.fspath(path), READ_CONTROL | FILE_READ_ATTRIBUTES, SHARE_READ | SHARE_WRITE | SHARE_DELETE,
              OPEN_EXISTING, FLAG_BACKUP_SEMANTICS | FLAG_OPEN_REPARSE_POINT)
    try:
        if _attributes(h, path) & ATTR_REPARSE_POINT:
            return None
        owner, dacl, sd = P(), P(), P()
        err = advapi32.GetSecurityInfo(h, SE_FILE_OBJECT, OWNER_INFO | DACL_INFO, ctypes.byref(owner), None,
                                       ctypes.byref(dacl), None, ctypes.byref(sd))
        return _walk(err, owner, dacl, sd, path)
    finally:
        kernel32.CloseHandle(h)


def _walk(err: int, owner: P, dacl: P, sd: P, path: object) -> tuple[str, bool, list[tuple[int, str]]]:
    if err:
        raise OSError(0, ctypes.FormatError(err).strip(), os.fspath(path), err)
    try:
        control, revision = wintypes.WORD(), wintypes.DWORD()
        _check(advapi32.GetSecurityDescriptorControl(sd, ctypes.byref(control), ctypes.byref(revision)), path)
        if not dacl.value:
            return _sid_text(owner), False, [(ALLOWED_ACE, "S-1-1-0")]
        aces = []
        for i in range(ctypes.cast(dacl, ctypes.POINTER(_Acl)).contents.AceCount):
            ace = P()
            _check(advapi32.GetAce(dacl, i, ctypes.byref(ace)), path)
            kind = ctypes.cast(ace, ctypes.POINTER(_AceHeader)).contents.AceType
            # the plain allowed and denied entries hold the SID after the header and the mask; any other kind is
            # never one harmonify writes
            aces.append((kind, _sid_text(P(ace.value + 8)) if kind in (ALLOWED_ACE, DENIED_ACE) else ""))
        return _sid_text(owner), bool(control.value & SE_DACL_PROTECTED), aces
    finally:
        kernel32.LocalFree(sd)


# an app package's or a capability's entry (harmonify's sandbox, system.box.windows): Windows lets a process holding it
# in only when the access list also lets its account in, so it opens a folder to no other account
SANDBOXED = "S-1-15-"


def opens_to_others(aces: list[tuple[int, str]]) -> bool:
    """Whether access-list entries `aces` (security's) let in an account other than this one, SYSTEM and
    Administrators. A denied entry grants nothing; an entry of another kind than plain allowed or denied counts as a
    grant to someone else."""
    mine = user_sid()
    return any(sid not in (mine, SYSTEM, ADMINS) and not sid.startswith(SANDBOXED)
               for kind, sid in aces if kind != DENIED_ACE)


INHERITS, INHERITED = 0x3, 0x10  # OBJECT_INHERIT_ACE | CONTAINER_INHERIT_ACE; INHERITED_ACE


def entries(path: object) -> list[tuple[int, int, str, int]]:
    """`path`'s plain allowed and denied entries as (type, flags, SID, access mask): flags & INHERITS when they pass to
    what is inside, & INHERITED when they came from above. [] when its access list can't be read."""
    dacl, sd = P(), P()
    if advapi32.GetNamedSecurityInfoW(os.fspath(path), SE_FILE_OBJECT, DACL_INFO, None, None, ctypes.byref(dacl), None,
                                      ctypes.byref(sd)):
        return []
    try:
        found = []
        for i in range(ctypes.cast(dacl, ctypes.POINTER(_Acl)).contents.AceCount if dacl.value else 0):
            ace = P()
            _check(advapi32.GetAce(dacl, i, ctypes.byref(ace)), path)
            head = ctypes.cast(ace, ctypes.POINTER(_AceHeader)).contents
            if head.AceType in (ALLOWED_ACE, DENIED_ACE):
                found.append((head.AceType, head.AceFlags, _sid_text(P(ace.value + 8)),
                              ctypes.c_uint32.from_address(ace.value + 4).value))
        return found
    finally:
        kernel32.LocalFree(sd)


def is_private(path: object) -> bool:
    """Owned by this account, and its access list (inherited entries included) lets in only it, SYSTEM and
    Administrators (opens_to_others)."""
    owner, _, aces = security(path)
    return owner == user_sid() and not opens_to_others(aces)


def make_private(path: object) -> None:
    """Owner: this account; access: full control for it, SYSTEM and Administrators only, inherited by everything
    inside, nothing inherited from above. PermissionError when Windows refuses."""
    mine = user_sid()
    sd, sid = P(), P()
    _check(advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"D:P(A;OICI;FA;;;{mine})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", 1, ctypes.byref(sd), None))
    try:
        present, dacl, defaulted = wintypes.BOOL(), P(), wintypes.BOOL()
        _check(advapi32.GetSecurityDescriptorDacl(sd, ctypes.byref(present), ctypes.byref(dacl),
                                                  ctypes.byref(defaulted)))
        info = DACL_INFO | PROTECTED_DACL_INFO
        if security(path)[0] != mine:  # only when needed: the owner is the one part a normal window may not set
            _check(advapi32.ConvertStringSidToSidW(mine, ctypes.byref(sid)))
            info |= OWNER_INFO
        err = advapi32.SetNamedSecurityInfoW(os.fspath(path), SE_FILE_OBJECT, info, sid, None, dacl, None)
        if err:
            raise OSError(0, ctypes.FormatError(err).strip(), os.fspath(path), err)
    finally:
        kernel32.LocalFree(sd)
        if sid.value:
            kernel32.LocalFree(sid)


UNPROTECTED_DACL_INFO, GRANT_ACCESS = 0x20000000, 1


class _Trustee(ctypes.Structure):
    _fields_ = [("pMultipleTrustee", P), ("MultipleTrusteeOperation", ctypes.c_int), ("TrusteeForm", ctypes.c_int),
                ("TrusteeType", ctypes.c_int), ("ptstrName", P)]  # TrusteeForm 0: ptstrName is a SID


class _ExplicitAccess(ctypes.Structure):
    _fields_ = [("grfAccessPermissions", wintypes.DWORD), ("grfAccessMode", ctypes.c_int),
                ("grfInheritance", wintypes.DWORD), ("Trustee", _Trustee)]


advapi32.SetEntriesInAclW.argtypes = (wintypes.ULONG, ctypes.POINTER(_ExplicitAccess), P, ctypes.POINTER(P))
advapi32.SetEntriesInAclW.restype = wintypes.DWORD


def keep_box_entries(old: object, new: object) -> None:
    """Gives `new`, about to take the place of `old` (files.replace), the sandbox entries (SANDBOXED) `old` had of its
    own and those `old`'s folder passes on, so a box let read `old` or its folder (system.box.windows.grant) reads
    what takes its place. Without them a file made elsewhere and moved in (a private mkdtemp folder passes nothing on)
    is unreadable to the box. Everything `new` had stays (SetEntriesInAcl merges), protected or not as it was."""
    folder = os.path.isdir(new)
    keep = (lambda f: f & INHERITS) if folder else (lambda f: f & 0x1)  # OBJECT_INHERIT_ACE: passed on to a file
    have = {(s, mask, f & INHERITS if folder else 0) for kind, f, s, mask in entries(new) if kind == ALLOWED_ACE}
    want = dict.fromkeys(
        [(s, mask, f & INHERITS if folder else 0) for kind, f, s, mask in entries(old)
         if kind == ALLOWED_ACE and s.startswith(SANDBOXED) and not f & INHERITED]
        + [(s, mask, f & INHERITS if folder else 0) for kind, f, s, mask in entries(os.path.dirname(os.path.abspath(old)))
           if kind == ALLOWED_ACE and s.startswith(SANDBOXED) and keep(f)])
    own = [e for e in want if e not in have]
    if not own:
        return
    path, sids = os.fspath(new), [P() for _ in own]

    def check(err: int) -> None:
        if err:
            raise OSError(0, ctypes.FormatError(err).strip(), path, err)

    dacl, sd, merged = P(), P(), P()
    try:
        for (s, _, _), sid in zip(own, sids):
            _check(advapi32.ConvertStringSidToSidW(s, ctypes.byref(sid)))
        grants = (_ExplicitAccess * len(own))(*(_ExplicitAccess(mask, GRANT_ACCESS, passes, _Trustee(None, 0, 0, 0, sid))
                                                for (_, mask, passes), sid in zip(own, sids)))
        check(advapi32.GetNamedSecurityInfoW(path, SE_FILE_OBJECT, DACL_INFO, None, None, ctypes.byref(dacl), None,
                                             ctypes.byref(sd)))
        check(advapi32.SetEntriesInAclW(len(own), grants, dacl, ctypes.byref(merged)))
        protect = PROTECTED_DACL_INFO if security(new)[1] else UNPROTECTED_DACL_INFO
        check(advapi32.SetNamedSecurityInfoW(path, SE_FILE_OBJECT, DACL_INFO | protect, None, None, merged, None))
    finally:
        for p in (merged, sd, *sids):
            if p.value:
                kernel32.LocalFree(p)


def inherit(path: object) -> None:
    """The file `path` takes what its folder passes on, now and later (a grant made on the folder after it too), as a
    file made there does; its own entries stay. The Java trust store (trust.java_truststore) comes out of a private
    temporary folder taking nothing from its folder (measured: SYSTEM, Administrators and OWNER RIGHTS only), so a
    build box let into the tools' network folder couldn't read it otherwise ("Could not initialize SSL context")."""
    path, dacl, sd = os.fspath(path), P(), P()
    if err := advapi32.GetNamedSecurityInfoW(path, SE_FILE_OBJECT, DACL_INFO, None, None, ctypes.byref(dacl), None,
                                             ctypes.byref(sd)):
        raise OSError(0, ctypes.FormatError(err).strip(), path, err)
    try:
        if err := advapi32.SetNamedSecurityInfoW(path, SE_FILE_OBJECT, DACL_INFO | UNPROTECTED_DACL_INFO, None, None,
                                                 dacl, None):
            raise OSError(0, ctypes.FormatError(err).strip(), path, err)
    finally:
        kernel32.LocalFree(sd)


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", P), ("bInheritHandle", wintypes.BOOL)]


kernel32.CreateDirectoryW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(_SecurityAttributes))


def make_private_dir(path: object) -> None:
    """Creates the folder `path` private from its first moment, as make_private leaves one (owner this account; full
    control for it, SYSTEM and Administrators, inherited inside; nothing from above): FileExistsError when anything
    is there already, never touched."""
    mine = user_sid()
    sd = P()
    _check(advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"O:{mine}D:P(A;OICI;FA;;;{mine})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", 1, ctypes.byref(sd), None))
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
        if not kernel32.CreateDirectoryW(long_path(path), ctypes.byref(attributes)):
            raise _error(path)  # 183 (already there): FileExistsError
    finally:
        kernel32.LocalFree(sd)


TOKEN_ELEVATION, NAME_SAM_COMPATIBLE = 20, 2
SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC, SW_HIDE, WAIT_TIMEOUT = 0x40, 0x100, 0, 0x102
ERROR_CANCELLED = 1223  # the user dismissed the UAC prompt

secur32 = ctypes.WinDLL("secur32", use_last_error=True)
secur32.GetUserNameExW.argtypes = (ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG))
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))


class _ShellExecuteInfo(ctypes.Structure):  # SHELLEXECUTEINFOW
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


shell32.ShellExecuteExW.argtypes = (ctypes.POINTER(_ShellExecuteInfo),)
shell32.ShellExecuteExW.restype = wintypes.BOOL

FOLDERID_DOWNLOADS = "{374DE290-123F-4565-9164-39C4925E467B}"
FOLDERID_PROGRAM_DATA = "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}"
ole32 = ctypes.WinDLL("ole32")
shell32.SHGetKnownFolderPath.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                         ctypes.POINTER(ctypes.c_void_p))
shell32.SHGetKnownFolderPath.restype = ctypes.c_long  # HRESULT
ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)


def downloads() -> str:
    """The user's Downloads known folder, wherever it was moved (another drive, OneDrive)."""
    return known_folder(FOLDERID_DOWNLOADS)


@functools.cache  # every saved path is checked against it (config.root_checked); it doesn't move while harmonify runs
def program_data() -> str:
    """The ProgramData known folder (C:\\ProgramData by default), where Windows puts it, not where %ProgramData% says."""
    return known_folder(FOLDERID_PROGRAM_DATA)


def known_folder(folder_id: str) -> str:
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(folder_id).bytes_le)
    out = ctypes.c_void_p()
    hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out))
    try:
        if hr != 0:
            raise OSError(f"SHGetKnownFolderPath({folder_id}) failed: HRESULT {hr & 0xFFFFFFFF:#010x}")
        return ctypes.wstring_at(out.value)
    finally:
        ole32.CoTaskMemFree(out)  # also when it failed: the out pointer is then NULL or must still be freed


def elevated() -> bool:
    token, elevation, size = wintypes.HANDLE(), wintypes.DWORD(), wintypes.DWORD()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        return False
    try:
        if not advapi32.GetTokenInformation(token, TOKEN_ELEVATION, ctypes.byref(elevation),
                                            ctypes.sizeof(elevation), ctypes.byref(size)):
            return False
    finally:
        kernel32.CloseHandle(token)
    return bool(elevation.value)


def account() -> str:
    """This process's account as Windows names it (DOMAIN\\user), from the token."""
    size = wintypes.ULONG(0)
    secur32.GetUserNameExW(NAME_SAM_COMPATIBLE, None, ctypes.byref(size))  # the size needed
    buf = ctypes.create_unicode_buffer(size.value + 1)
    if not secur32.GetUserNameExW(NAME_SAM_COMPATIBLE, buf, ctypes.byref(size)):
        raise OSError(ctypes.get_last_error(), "GetUserNameExW failed")
    return buf.value


def run_as_admin(argv: list[str]) -> Literal["ok", "refused", "unavailable", "failed"]:
    """Runs `argv` elevated through the UAC prompt and waits: "ok", "failed" (a non-zero exit), "refused" (the prompt
    dismissed) or "unavailable"."""
    info = _ShellExecuteInfo(cbSize=ctypes.sizeof(_ShellExecuteInfo), fMask=SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC,
                             lpVerb="runas", lpFile=argv[0], lpParameters=subprocess.list2cmdline(list(argv[1:])),
                             nShow=SW_HIDE)
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return "refused" if ctypes.get_last_error() == ERROR_CANCELLED else "unavailable"
    if not info.hProcess:  # no process to wait for (shouldn't happen for an .exe)
        return "failed"
    try:
        while kernel32.WaitForSingleObject(info.hProcess, 500) == WAIT_TIMEOUT:  # short waits: Ctrl+C gets through
            pass
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    finally:
        kernel32.CloseHandle(info.hProcess)
    return "ok" if code.value == 0 else "failed"


JOB_KILL_ON_CLOSE = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no BREAKAWAY_OK flag: a child can't leave the job
JOB_PROCESS_IDS, JOB_EXTENDED_LIMITS = 3, 9
SYNCHRONIZE = 0x00100000
ERROR_FILE_NOT_FOUND, ERROR_ACCESS_DENIED = 2, 5


class _BasicLimits(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _ExtendedLimits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _ProcessIds(ctypes.Structure):  # JOBOBJECT_BASIC_PROCESS_ID_LIST, room for 1024 (a unit's tree is far smaller)
    _fields_ = [("NumberOfAssignedProcesses", wintypes.DWORD), ("NumberOfProcessIdsInList", wintypes.DWORD),
                ("ProcessIdList", ctypes.c_size_t * 1024)]


kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
kernel32.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
                                               wintypes.LPDWORD)
kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.OpenMutexW.restype = wintypes.HANDLE
kernel32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)


def close(h: int) -> None:
    kernel32.CloseHandle(h)


def job() -> int:
    """A new Job Object: closing its last handle (harmonify's, or harmonify ending) kills every process in it."""
    h = kernel32.CreateJobObjectW(None, None)
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = JOB_KILL_ON_CLOSE
    if not kernel32.SetInformationJobObject(h, JOB_EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)):
        err = ctypes.get_last_error()
        close(h)
        raise ctypes.WinError(err)
    return h


def assign(job_: int, process: int) -> None:
    if not kernel32.AssignProcessToJobObject(job_, process):
        raise ctypes.WinError(ctypes.get_last_error())


def terminate(job_: int) -> None:
    kernel32.TerminateJobObject(job_, 1)


def job_pids(job_: int) -> list[int]:
    """The IDs of the processes in the job ([] when it can't be asked). Not a count of the live ones after
    TerminateJobObject: a process told to end leaves the job's lists at once, while it may still be running."""
    info = _ProcessIds()
    if not kernel32.QueryInformationJobObject(job_, JOB_PROCESS_IDS, ctypes.byref(info), ctypes.sizeof(info), None):
        return []
    return list(info.ProcessIdList[:info.NumberOfProcessIdsInList])


kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE


def process_handle(pid: int) -> int | None:
    """A handle to wait on process `pid` (it pins that process, so a reused ID can't stand in), or None when it is
    gone or may not be opened (another account's process)."""
    return kernel32.OpenProcess(SYNCHRONIZE, False, pid) or None


def wait_handle(h: int, seconds: float) -> bool:
    """Whether the process behind `h` ended within `seconds`."""
    return kernel32.WaitForSingleObject(h, max(0, int(seconds * 1000))) == 0  # WAIT_OBJECT_0


def hold_mutex(name: str) -> int:
    """A handle on the named mutex (made if new): it exists while some process holds one."""
    h = kernel32.CreateMutexW(None, True, name)
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    return h


def mutex_exists(name: str) -> bool:
    """A process holds the named mutex (one we may not open counts too: someone holds it)."""
    h = kernel32.OpenMutexW(SYNCHRONIZE, False, name)
    if h:
        close(h)
        return True
    return ctypes.get_last_error() == ERROR_ACCESS_DENIED


SAC_BLOCKED = (4551, 1260)  # ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION, ERROR_ACCESS_DISABLED_BY_POLICY


def sac_error(exc: OSError, path: object) -> OSError | None:
    """The error to raise for a program that failed to start: Smart App Control named with the program's path
    (`sac.blocked`) when Windows says a policy blocked it, or for any failure while SAC is on (it doesn't always say
    so), except a missing file, which no policy causes; None otherwise (the original error stands)."""
    from harmonify.messages import t
    from harmonify.system import host

    if getattr(exc, "winerror", None) in SAC_BLOCKED or (
            not isinstance(exc, FileNotFoundError) and host.sac_state() == "on"):
        return OSError(t("sac.blocked", path=path))
    return None


PROCESSED_INPUT, LINE_INPUT, ECHO_INPUT, MOUSE_INPUT, INSERT, QUICK_EDIT, EXTENDED_FLAGS = (0x1, 0x2, 0x4, 0x10, 0x20,
                                                                                0x40, 0x80)
PROCESSED_OUTPUT, VT_OUTPUT = 0x1, 0x4
FILE_TYPE_PIPE, FILE_NAME_INFO, KEY_EVENT = 3, 2, 1
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28


class _KeyEvent(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD), ("wVirtualKeyCode", wintypes.WORD),
                ("wVirtualScanCode", wintypes.WORD), ("uChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]


class _InputRecord(ctypes.Structure):  # INPUT_RECORD: only key events are read; no other event is larger (16 bytes)
    _fields_ = [("EventType", wintypes.WORD), ("Event", _KeyEvent)]


kernel32.GetConsoleMode.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
kernel32.SetConsoleMode.argtypes = (wintypes.HANDLE, wintypes.DWORD)
kernel32.FlushConsoleInputBuffer.argtypes = (wintypes.HANDLE,)
kernel32.GetNumberOfConsoleInputEvents.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
kernel32.ReadConsoleInputW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_InputRecord), wintypes.DWORD,
                                       wintypes.LPDWORD)
kernel32.GetFileType.argtypes = (wintypes.HANDLE,)


def _os_handle(fd: int) -> int | None:
    try:
        return msvcrt.get_osfhandle(fd)
    except OSError:  # a closed or invalid descriptor
        return None


def console_mode(fd: int) -> int | None:
    """`fd`'s console mode; None when it isn't a console (a file, a pipe, NUL, which isatty() calls a terminal)."""
    h, mode = _os_handle(fd), wintypes.DWORD()
    return mode.value if h is not None and kernel32.GetConsoleMode(h, ctypes.byref(mode)) else None


def set_console_mode(fd: int, mode: int) -> bool:
    h = _os_handle(fd)
    return h is not None and bool(kernel32.SetConsoleMode(h, mode))


def flush_input(fd: int) -> None:
    """Throws away the keys typed and not read yet."""
    if (h := _os_handle(fd)) is not None:
        kernel32.FlushConsoleInputBuffer(h)


def keys_typed(fd: int) -> list[tuple[str, int]]:
    """Every key press waiting in the console `fd`, without waiting for one: (character, virtual key code), the
    character "\\0" for a key without one (an arrow). Key releases, mouse, focus and size events are read and dropped."""
    h, n = _os_handle(fd), wintypes.DWORD()
    if h is None or not kernel32.GetNumberOfConsoleInputEvents(h, ctypes.byref(n)) or not n.value:
        return []
    records = (_InputRecord * n.value)()
    if not kernel32.ReadConsoleInputW(h, records, n.value, ctypes.byref(n)):
        return []
    return [(r.Event.uChar, r.Event.wVirtualKeyCode) for r in records[:n.value] if r.EventType == KEY_EVENT
            and r.Event.bKeyDown for _ in range(max(r.Event.wRepeatCount, 1))]


def pipe_name(fd: int) -> str:
    r"""The name of the pipe `fd` is (\msys-...-pty0-from-master for Git Bash's own window); '' for anything else."""
    h = _os_handle(fd)
    if h is None or kernel32.GetFileType(h) != FILE_TYPE_PIPE:
        return ""
    info = ctypes.create_string_buffer(4 + 2 * 1024)  # FILE_NAME_INFO: the name's length in bytes, then the name
    if not kernel32.GetFileInformationByHandleEx(h, FILE_NAME_INFO, info, len(info)):
        return ""
    size = int.from_bytes(info.raw[:4], "little")
    return info.raw[4:4 + size].decode("utf-16-le", "replace")
