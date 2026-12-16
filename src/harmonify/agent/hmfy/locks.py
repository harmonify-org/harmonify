"""The phone, emulator, build, run, shared and settings locks: one lock file per resource, released by the kernel
when its holder dies. POSIX: flock. Windows: LockFileEx on one byte far past the holder text."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from harmonify.system import files

if os.name == "nt":
    from harmonify.system import win32
else:
    import fcntl

QUICK = 5  # tries about 10 ms apart before the 1 s polls, for every wait (0 too): a probe (held()) holds a lock for
# microseconds, so one in progress when a take starts is over by the next quick try


@contextmanager
def lock(path: Path, what: str, wait: float = 900, stop: threading.Event | None = None, *,
         make_folder: bool = True, shared: bool = False) -> Iterator[int]:
    """Holds `path`'s lock, waiting up to `wait` seconds (BUSY after), or until `stop` is set ("stopping").
    `shared`: several shared holders at once (report rebuilds); held() reads a lock held only shared as free."""
    if make_folder:
        path.parent.mkdir(exist_ok=True)  # a cleaned-out workspace has no lock folder; only that one level
    # never deleted: unlinking races a waiter. POSIX: only the lock file itself may not be a link (its folder may be
    # one: a user's tool folder on another disk); Windows: files.open_in, its folder a real one too
    fd = _open(path, os.O_RDWR | os.O_CREAT)
    taken = False
    try:
        end = time.monotonic() + wait
        idle = threading.Event()
        quick = QUICK
        while True:
            try:
                _take(fd, shared)
                taken = True
                break
            except BlockingIOError:
                if stop is not None and stop.is_set():
                    raise SystemExit("stopping") from None
                if quick:
                    quick -= 1
                    (stop or idle).wait(0.01)
                    continue
                if time.monotonic() >= end:
                    held = _text(fd)
                    raise SystemExit(f"BUSY: {path.name} is held by another user ({held}); try later") from None
                (stop or idle).wait(min(1, end - time.monotonic()))
        os.ftruncate(fd, 0)
        # surrogateescape: a folder name in `what` that isn't UTF-8 is written as its own bytes, never a crash
        text = f"harmonify hmfy {what}, pid {os.getpid()}\n".encode(errors="surrogateescape")
        if os.name == "nt":
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, text)
        else:
            os.pwrite(fd, text, 0)
        yield fd
    finally:
        if taken and os.name == "nt":
            win32.unlock_range(fd)
        os.close(fd)


def held(path: Path) -> str | None:
    """The holder text of a lock someone holds now, else None (missing, free, or held only shared). Takes it shared
    for a moment to tell, so a lock that is probed is only ever taken with lock()'s quick tries and a wait of 1 s or
    more."""
    try:
        fd = _open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        _take(fd, shared=True)
        if os.name == "nt":
            win32.unlock_range(fd)
        return None
    except BlockingIOError:
        return _text(fd)
    finally:
        os.close(fd)


def _open(path: Path, flags: int) -> int:
    if os.name == "nt":
        return files.open_in(path.parent, path.name, flags)
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def _take(fd: int, shared: bool) -> None:
    """The lock without waiting; BlockingIOError when someone holds it in a conflicting way."""
    if os.name == "nt":
        win32.lock_range(fd, shared)
    else:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)


def _text(fd: int) -> str:
    """The holder text at the start of the lock file."""
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        data = os.read(fd, 200)
    else:
        data = os.pread(fd, 200, 0)
    return data.decode(errors="replace").strip()
