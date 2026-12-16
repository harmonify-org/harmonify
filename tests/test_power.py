import ctypes
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from harmonify.system import dbus, power


def _open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


@pytest.mark.linux  # logind
def test_logind_lock_lives_exactly_as_long_as_the_block(monkeypatch):
    """A leaked lock keeps the computer awake for good; a raised error would stop a migration over a nicety."""
    fds = []

    def inhibit(bus, dest, path, iface, member, sig, args, timeout=5):
        assert (bus, member, args[0], args[3]) == ("SYSTEM", "Inhibit", "sleep", "block")
        r, w = os.pipe()
        os.close(w)
        fds.append(r)
        return (SimpleNamespace(to_raw_fd=lambda: r),)

    monkeypatch.setattr(dbus, "call", inhibit)
    with power.awake("x") as why:
        assert why is None and _open(fds[-1])
    assert not _open(fds[-1])
    with pytest.raises(ZeroDivisionError):
        with power.awake("x"):
            1 / 0
    assert not _open(fds[-1])

    def refused(*a, **k):
        raise dbus.Refused("org.freedesktop.DBus.Error.AccessDenied")

    monkeypatch.setattr(dbus, "call", refused)
    with power.awake("x") as why:
        assert why == "refused: org.freedesktop.DBus.Error.AccessDenied"


def test_windows_power_request(monkeypatch):
    calls = []

    def fn(name, result):
        def call(*args):
            calls.append((name, *args[1:2]) if name != "PowerCreateRequest" else (name,))
            return result
        return call

    def kernel32(handle):
        return SimpleNamespace(PowerCreateRequest=fn("PowerCreateRequest", handle),
                               PowerSetRequest=fn("PowerSetRequest", 1), CloseHandle=fn("CloseHandle", 1))

    monkeypatch.setattr(power, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(power, "_kernel32", lambda: kernel32(1234))
    with power.awake("x") as why:
        assert why is None
        assert calls == [("PowerCreateRequest",), ("PowerSetRequest", power.SYSTEM_REQUIRED),
                         ("PowerSetRequest", power.EXECUTION_REQUIRED)]
    assert calls[-1] == ("CloseHandle",)
    monkeypatch.setattr(power, "_kernel32", lambda: kernel32(power.INVALID_HANDLE))
    with power.awake("x") as why:
        assert why == "PowerCreateRequest failed: 5"


@pytest.mark.linux  # logind
def test_a_late_logind_reply_never_holds_the_lock(monkeypatch):
    """A reply after the bound: harmonify said it can't keep awake, so the lock must not be held behind its back."""
    fds = []

    def slow(*a, **k):
        time.sleep(0.3)
        r, w = os.pipe()
        os.close(w)
        fds.append(r)
        return (SimpleNamespace(to_raw_fd=lambda: r),)

    monkeypatch.setattr(dbus, "call", slow)
    monkeypatch.setattr(power, "LOGIND_SECONDS", 0.05)
    with power.awake("x") as why:
        assert why == power.NO_LOGIND
    for th in [t for t in threading.enumerate() if t.name == "logind"]:
        th.join(5)  # the late reply has arrived and been handled
    assert fds and not _open(fds[0])


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's IOKit")
def test_macos_holds_sleep_off_while_the_block_runs():
    import subprocess

    def held():
        out = subprocess.run(["/usr/bin/pmset", "-g", "assertions"], capture_output=True, text=True).stdout
        return "harmonify test keep-awake" in out
    with power.awake("harmonify test keep-awake") as why:
        assert why is None and held()
    assert not held()
