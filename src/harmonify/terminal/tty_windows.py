"""The Windows console under keys.py: its input mode around a question, its output mode (VT), Git Bash's own window,
and the restorer's Windows half."""

from __future__ import annotations

import contextlib
import os
import re
import sys
from collections.abc import Iterator

from harmonify.system import win32

continued = 0  # Windows has no Ctrl+Z suspend to come back from
MINTTY = re.compile(r"\\(msys|cygwin)-[0-9a-f]+-pty\d+-")  # Git Bash's own window gives harmonify pipes, no console
saved_output: int | None = None  # stdout's console mode before vt() turned on the escape codes: the restorer's to set
before: int | None = None  # stdin's console mode before the outermost cbreak: what a restorer sets back


def console(fd: int) -> bool:
    return win32.console_mode(fd) is not None


def braille() -> bool:
    """The terminal can draw braille dots (a graph's fine line): Windows Terminal's fonts have them, the classic
    console's usual ones (Consolas, the raster fonts) show a box for each."""
    return bool(os.environ.get("WT_SESSION"))


def mintty() -> bool:
    """stdin is Git Bash's own window (mintty), which harmonify can't ask questions in."""
    try:
        return bool(MINTTY.match(win32.pipe_name(sys.stdin.fileno())))
    except (AttributeError, ValueError, OSError):  # no stdin, or a closed one
        return False


@contextlib.contextmanager
def vt(fd: int) -> Iterator[None]:
    """While harmonify runs, the console `fd` reads the escape codes its screens write; the old mode back after."""
    global saved_output
    old = win32.console_mode(fd)
    if old is None or not win32.set_console_mode(fd, old | win32.PROCESSED_OUTPUT | win32.VT_OUTPUT):
        yield
        return
    saved_output = old
    try:
        yield
    finally:
        win32.set_console_mode(fd, old)
        saved_output = None


@contextlib.contextmanager
def cbreak(fd: int, *, signals: bool = True) -> Iterator[None]:
    """Keys one at a time, not echoed; the previous mode comes back also on Ctrl+C. `signals=False`: Ctrl+C is a key,
    QuickEdit (a click would freeze every write) and mouse input (it takes Windows Terminal's selecting) are off, and
    keys typed meanwhile are dropped at the end. Inside another block the mode stays that block's: read there it can be
    Textual's, which doesn't say QuickEdit, and setting that back would turn QuickEdit on under the screen."""
    global before
    old = win32.console_mode(fd)
    if old is None:
        from harmonify.messages import t
        from harmonify.terminal import NotATerminal

        raise NotATerminal(t("term.need_answer"))
    mode = old & ~(win32.LINE_INPUT | win32.ECHO_INPUT)
    if not signals:
        mode = mode & ~(win32.PROCESSED_INPUT | win32.QUICK_EDIT | win32.MOUSE_INPUT) | win32.EXTENDED_FLAGS
    outermost = before is None
    _drop(fd)  # keys typed before the question can't answer it
    if outermost:
        before = old
        win32.set_console_mode(fd, mode)
    try:
        yield
    finally:
        if not signals:
            _drop(fd)
        if outermost:
            before = None
            win32.set_console_mode(fd, old if signals else extended(old))


def extended(mode: int) -> int:
    """`mode` with QuickEdit and Insert set back as they were. A mode read without EXTENDED_FLAGS doesn't say
    them (a program set the mode without any): both back on then, Windows' own default."""
    if mode & win32.EXTENDED_FLAGS:
        return mode
    return mode | win32.EXTENDED_FLAGS | win32.QUICK_EDIT | win32.INSERT


def _drop(fd: int) -> None:
    win32.flush_input(fd)


def modes(fd: int) -> str:
    """The restorer's --modes: stdin's console mode before harmonify's question or screen, and stdout's before
    harmonify changed it."""
    out = saved_output if saved_output is not None else win32.console_mode(sys.stdout.fileno())
    return f"{(before if before is not None else win32.console_mode(fd)) or 0},{out or 0}"


def restore(arg: str, leave: str) -> None:
    """The restorer's Windows half: leaves the alternate screen and sets both console modes back, dropping what was
    typed meanwhile. A console that is gone has nothing to restore: every error is ignored."""
    in_mode, out_mode = (int(x) for x in arg.split(","))
    for name, mode in (("CONOUT$", None), ("CONOUT$", out_mode), ("CONIN$", in_mode)):
        try:
            fd = os.open(name, os.O_RDWR | getattr(os, "O_BINARY", 0))
        except OSError:
            continue
        try:
            if mode is None:  # through a handle of its own: leaving ends the screen buffer that handle is on
                with contextlib.suppress(OSError):
                    os.write(fd, leave.encode())
            elif mode:
                win32.set_console_mode(fd, extended(mode) if name == "CONIN$" else mode)
                if name == "CONIN$":
                    win32.flush_input(fd)
        finally:
            os.close(fd)
