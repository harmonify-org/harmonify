"""Keeping the computer awake while a migration runs, and whether it runs on battery. The lock is a handle harmonify's
own process holds (Linux: a logind inhibitor's file descriptor; Windows: a power request; macOS: an IOKit power
assertion), never a child: it ends with the process however the process ends. Only sleep is held off: the screen
may still turn off, and a closed lid still sleeps (logind ignores sleep inhibitors for the lid switch by default; a Mac
sleeps with its lid closed unless it is on power with an external display)."""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
import threading
from collections.abc import Iterator

import psutil

NO_LOGIND = "no login manager on the system bus"
LOGIND_SECONDS = 7  # the whole Inhibit call, connection included
# winbase.h: POWER_REQUEST_CONTEXT_VERSION, POWER_REQUEST_CONTEXT_SIMPLE_STRING; POWER_REQUEST_TYPE values
CONTEXT_VERSION, SIMPLE_STRING = 0, 0x1
SYSTEM_REQUIRED, EXECUTION_REQUIRED = 1, 3
INVALID_HANDLE = ctypes.c_void_p(-1).value
UTF8 = 0x08000100  # kCFStringEncodingUTF8
ASSERTION_ON = 255  # kIOPMAssertionLevelOn


@contextlib.contextmanager
def awake(why: str) -> Iterator[str | None]:
    """Holds sleep off for the block: yields None when the computer is kept awake, else the reason it can't be. Never
    raises for the lock; the lock is released on leaving, also on an exception."""
    if sys.platform.startswith("linux"):
        held = _logind(why)
    elif sys.platform == "win32":
        held = _power_request(why)
    elif sys.platform == "darwin":
        held = _assertion(why)
    else:
        held = "not on this OS"
    if isinstance(held, str):
        yield held
        return
    release = held
    try:
        yield None
    finally:
        with contextlib.suppress(OSError):
            release()


def _assertion(why: str):
    """macOS: a "PreventUserIdleSystemSleep" power assertion, which macOS releases when the process ends. Returns the
    releaser, or the reason."""
    try:
        iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        iokit.IOPMAssertionCreateWithName.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                                      ctypes.POINTER(ctypes.c_uint32)]
        iokit.IOPMAssertionCreateWithName.restype = ctypes.c_int32
        iokit.IOPMAssertionRelease.argtypes = [ctypes.c_uint32]
        kind = cf.CFStringCreateWithCString(None, b"PreventUserIdleSystemSleep", UTF8)
        name = cf.CFStringCreateWithCString(None, why.encode(), UTF8)
        aid = ctypes.c_uint32(0)
        try:
            if not kind or not name:
                return "IOKit: the assertion's name couldn't be made"
            rc = iokit.IOPMAssertionCreateWithName(kind, ASSERTION_ON, name, ctypes.byref(aid))
        finally:  # each one made is released, also when the other wasn't
            for made in (kind, name):
                if made:
                    cf.CFRelease(made)
    except (OSError, AttributeError) as e:
        return f"IOKit: {e}"
    if rc != 0:
        return f"IOPMAssertionCreateWithName returned {rc & 0xFFFFFFFF:#x}"
    return lambda: iokit.IOPMAssertionRelease(aid)


def _logind(why: str):
    """logind's Inhibit("sleep", ..., "block"): the lock lasts while its file descriptor is open. Returns the closer,
    or the reason. Bounded as a whole (jeepney doesn't bound the bus Hello); a reply that comes after the bound has
    its descriptor closed as it arrives, so the computer is never kept awake while harmonify thinks it isn't."""
    from harmonify.system import dbus

    box: dict[str, object] = {}
    lock = threading.Lock()

    def work() -> None:
        try:
            reply = dbus.call("SYSTEM", "org.freedesktop.login1", "/org/freedesktop/login1",
                              "org.freedesktop.login1.Manager", "Inhibit", "ssss", ("sleep", "harmonify", why, "block"))
            fd = reply[0].to_raw_fd()
            os.set_inheritable(fd, False)  # received without CLOEXEC: a child that outlives harmonify must not hold it
        except BaseException as e:
            box["error"] = e
            return
        with lock:
            if box.get("late"):
                os.close(fd)
            else:
                box["fd"] = fd

    th = threading.Thread(target=work, daemon=True, name="logind")
    th.start()
    th.join(LOGIND_SECONDS)
    with lock:
        box["late"] = True
        fd, error = box.get("fd"), box.get("error")
    if isinstance(fd, int):
        return lambda: os.close(fd)
    if isinstance(error, dbus.Refused) and error.name not in ("org.freedesktop.DBus.Error.ServiceUnknown",
                                                              "org.freedesktop.DBus.Error.NameHasNoOwner"):
        return f"refused: {error.name}"
    return NO_LOGIND  # no system bus, no answer in time, a reply without a descriptor


class _Reason(ctypes.Structure):
    """REASON_CONTEXT with a simple reason string (the union's first member)."""
    _fields_ = [("Version", ctypes.c_ulong), ("Flags", ctypes.c_ulong), ("SimpleReasonString", ctypes.c_wchar_p)]


def _kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]


def _power_request(why: str):
    """PowerCreateRequest with SystemRequired and ExecutionRequired (ExecutionRequired keeps a Modern Standby laptop
    running with the display off). Returns the closer, or the reason. Windows closes the handle if the process dies."""
    try:
        k = _kernel32()
        k.PowerCreateRequest.restype = ctypes.c_void_p
        k.PowerCreateRequest.argtypes = [ctypes.POINTER(_Reason)]
        k.PowerSetRequest.argtypes = [ctypes.c_void_p, ctypes.c_int]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        reason = _Reason(CONTEXT_VERSION, SIMPLE_STRING, why)
        handle = k.PowerCreateRequest(ctypes.byref(reason))
        if not handle or handle == INVALID_HANDLE:
            return f"PowerCreateRequest failed: {ctypes.get_last_error()}"  # type: ignore[attr-defined]
        for kind in (SYSTEM_REQUIRED, EXECUTION_REQUIRED):
            if not k.PowerSetRequest(handle, kind):
                error = ctypes.get_last_error()  # type: ignore[attr-defined]
                k.CloseHandle(handle)
                return f"PowerSetRequest failed: {error}"
    except Exception as e:  # no kernel32 entry point (an old Windows), a ctypes error
        return f"PowerCreateRequest failed: {type(e).__name__}"
    return lambda: k.CloseHandle(handle)


def on_battery() -> bool | None:
    """True on battery, False plugged in, None without a battery (a desktop) or when it can't be read."""
    try:
        battery = psutil.sensors_battery()
    except Exception:
        return None
    return None if battery is None or battery.power_plugged is None else not battery.power_plugged
