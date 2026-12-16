"""Key reading (canvas.py: Textual reads them) and the terminal's mode around a question, kept by the per-OS
primitives (tty_posix.py: termios; tty_windows.py: the console)."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

if os.name == "nt":
    from harmonify.terminal import tty_windows as tty
else:
    from harmonify.terminal import tty_posix as tty


def continued() -> int:
    """How many times harmonify came back from Ctrl+Z during a question: its next draw starts on a fresh line."""
    return tty.continued


@contextlib.contextmanager
def cbreak(fd: int, *, signals: bool = True) -> Iterator[None]:
    """Keys one at a time, not echoed, the previous state back afterwards (tty_posix.cbreak says how). Keys read
    before the block never answer in it. `signals=False` (the live screen): Ctrl+C and Ctrl+Z are keys."""
    from harmonify.terminal import canvas

    with tty.cbreak(fd, signals=signals), canvas.keys(signals):
        yield


def _ready(fd: int, timeout: float | None) -> bool:
    """A key is already waiting: what follows a key at once is part of a paste."""
    from harmonify.terminal import canvas

    return canvas.ready()


def read_key(fd: int, timeout: float | None) -> str | None:
    """The next key: "up", "down", "left", "right", "enter", "esc", "backspace", "ctrl-c" and "ctrl-z" (only with the
    signal keys off), one character, "" for a key with no meaning here, or None when `timeout` seconds pass with no
    key. EOFError when the terminal is gone."""
    from harmonify.terminal import canvas

    return canvas.read_key(timeout)
