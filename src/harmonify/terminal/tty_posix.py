"""The POSIX terminal mode under keys.py: termios and tty."""

from __future__ import annotations

import contextlib
import signal
import termios
import threading
import tty
from collections.abc import Iterator

continued = 0  # how many times SIGCONT came during a cbreak: a question's next draw starts on a fresh line
before: list | None = None  # the terminal's attributes before the outermost cbreak: what a restorer sets back


def braille() -> bool:
    """The terminal can draw braille dots (a graph's fine line)."""
    return True


@contextlib.contextmanager
def cbreak(fd: int, *, signals: bool = True) -> Iterator[None]:
    """Keys one at a time, not echoed; the previous state comes back also on Ctrl+C (a shell without echo is
    unusable). After Ctrl+Z and `fg`, bash and zsh hand the terminal back echoing (a password would show), so SIGCONT
    sets cbreak again. `signals=False`: Ctrl+C, Ctrl+Z and Ctrl+S arrive as keys, no child gets them, and keys typed
    meanwhile are dropped at the end so they never run as shell commands."""
    global before
    old = termios.tcgetattr(fd)
    outermost = before is None
    if outermost:
        before = old
    main = threading.current_thread() is threading.main_thread()  # signal handlers can only be set there
    old_cont = signal.signal(signal.SIGCONT, lambda *_: _again(fd)) if main else None
    try:
        _set(fd, signals, termios.TCSAFLUSH)  # keys typed before the question can't answer it
        yield
    finally:
        if outermost:
            before = None
        if main:
            signal.signal(signal.SIGCONT, signal.SIG_DFL if old_cont is None else old_cont)  # None: set from C
        with contextlib.suppress(termios.error):  # a closed window: don't hide the exception on its way out
            termios.tcsetattr(fd, termios.TCSADRAIN if signals else termios.TCSAFLUSH, old)


def _set(fd: int, signals: bool, when: int) -> None:
    tty.setcbreak(fd, when)
    if not signals:
        mode = termios.tcgetattr(fd)
        mode[tty.LFLAG] &= ~termios.ISIG
        mode[tty.IFLAG] &= ~termios.IXON  # Ctrl+S would freeze the output, and the screen's key reader with it
        termios.tcsetattr(fd, termios.TCSANOW, mode)


def _again(fd: int) -> None:
    """After `fg`. Textual's app sets its own mode again at the same moment, from another thread: with the signal
    keys off here too, Ctrl+C and Ctrl+Z stay its keys whichever writes last (with them on, a later Ctrl+Z would
    stop harmonify and leave the app's modes to the shell)."""
    global continued
    continued += 1
    with contextlib.suppress(termios.error):  # a closing window sends SIGCONT with SIGHUP
        _set(fd, False, termios.TCSANOW)
