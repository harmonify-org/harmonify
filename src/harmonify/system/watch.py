"""Waiting for a file to appear in a folder (the mailbox's requests and replies) without polling: Linux inotify,
macOS kqueue, Windows change notifications. Each wait still ends at its timeout, and where the OS refuses a watch
(a sandbox that blocks it) `wait` only sleeps, so a caller that checks again after each wait works either way."""

from __future__ import annotations

import contextlib
import ctypes
import os
import select
import sys
import time
from pathlib import Path

TICK = 0.005  # where no watch can be made: a short poll, so a round trip still costs only milliseconds
IN_CREATE, IN_CLOSE_WRITE, IN_MOVED_TO = 0x100, 0x8, 0x80
FILE_NOTIFY_CHANGE_FILE_NAME, FILE_NOTIFY_CHANGE_LAST_WRITE, WAIT_OBJECT_0 = 0x1, 0x10, 0


class Folder:
    """`folder` watched from now on: `wait(seconds)` returns at its first change since the last wait, or at the
    timeout. `close()` when done (a context manager)."""

    def __init__(self, folder: Path):
        self._close = lambda: None
        self._wait = lambda seconds: time.sleep(min(seconds, TICK))
        with contextlib.suppress(OSError, AttributeError, ValueError):
            if sys.platform == "linux":
                self._inotify(folder)
            elif sys.platform == "darwin":
                self._kqueue(folder)
            elif sys.platform == "win32":
                self._windows(folder)

    def __enter__(self) -> Folder:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def wait(self, seconds: float) -> None:
        self._wait(max(seconds, 0.0))

    def close(self) -> None:
        self._close()
        self._close = lambda: None

    def _inotify(self, folder: Path) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")
        if libc.inotify_add_watch(fd, os.fsencode(folder), IN_CREATE | IN_CLOSE_WRITE | IN_MOVED_TO) < 0:
            os.close(fd)
            raise OSError(ctypes.get_errno(), "inotify_add_watch")

        def wait(seconds: float) -> None:
            if select.select([fd], [], [], seconds)[0]:
                with contextlib.suppress(BlockingIOError):
                    while os.read(fd, 65536):  # every queued event: the caller looks at the folder itself
                        pass

        self._wait, self._close = wait, lambda: os.close(fd)

    def _kqueue(self, folder: Path) -> None:
        fd = os.open(folder, getattr(os, "O_EVTONLY", 0x8000))
        try:
            kq = select.kqueue()
        except OSError:
            os.close(fd)
            raise
        kq.control([select.kevent(fd, select.KQ_FILTER_VNODE, select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                  select.KQ_NOTE_WRITE)], 0)  # an entry added, renamed in or removed

        def close() -> None:
            kq.close()
            os.close(fd)

        self._wait, self._close = lambda seconds: kq.control(None, 8, seconds), close

    def _windows(self, folder: Path) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        k32.FindFirstChangeNotificationW.restype = ctypes.c_void_p
        for f in (k32.WaitForSingleObject, k32.FindNextChangeNotification, k32.FindCloseChangeNotification):
            f.argtypes = [ctypes.c_void_p, *([ctypes.c_uint32] if f is k32.WaitForSingleObject else [])]
        h = k32.FindFirstChangeNotificationW(str(folder), False,
                                             FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_LAST_WRITE)
        if h in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_last_error(), "FindFirstChangeNotificationW")  # type: ignore[attr-defined]

        def wait(seconds: float) -> None:
            if k32.WaitForSingleObject(h, int(seconds * 1000)) == WAIT_OBJECT_0:
                k32.FindNextChangeNotification(h)

        self._wait, self._close = wait, lambda: k32.FindCloseChangeNotification(h)
