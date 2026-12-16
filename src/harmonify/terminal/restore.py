"""The live screen's terminal restorer: a small child in its own session (Windows: sharing the console, in no
job), started when the screen opens and fed through a pipe on stdin.

  python -I -m harmonify.terminal.restore --tty <path> --attrs <json> [--inline]
  python -I -m harmonify.terminal.restore --modes <stdin's console mode>,<stdout's> [--inline]     (Windows)

The screen writes b"clean" and closes the pipe when it has closed. EOF without it means harmonify died with the screen
up (a SIGKILL, the OOM killer): the restorer then turns off what the screen's Textual app turned on (the alternate
screen unless `--inline`, which was under the prompt), shows the cursor and sets the saved terminal attributes back
(echo, line editing, the signal keys), dropping what was typed meanwhile. A window that is gone has nothing to
restore: every error is ignored. On Windows it sets both console modes back instead."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sys

# what a Textual app turns on (canvas.py), off again: under the prompt, and on the whole window
LEAVE_INLINE = "\x1b[?2004l\x1b[<u\x1b[?1004l\x1b[?25h"
LEAVE = "\x1b[?2004l\x1b[?7h\x1b[?2048l\x1b[<u\x1b[?1004l\x1b[?25h\x1b[?1049l"


def attrs_json(attrs: list) -> str:
    """termios attributes as JSON: the control characters as numbers (tcsetattr takes either)."""
    return json.dumps([[c if isinstance(c, int) else ord(c) for c in a] if isinstance(a, list) else a for a in attrs])


def main(argv: list[str]) -> None:
    for name in ("SIGINT", "SIGHUP", "SIGTSTP", "SIGBREAK"):  # SIGBREAK: Ctrl+Break reaches the whole console
        if (s := getattr(signal, name, None)) is not None:
            signal.signal(s, signal.SIG_IGN)
    said = b""
    with contextlib.suppress(OSError):
        while chunk := os.read(0, 64):
            said += chunk
    if said == b"clean":
        return
    leave = LEAVE_INLINE if "--inline" in argv else LEAVE
    if "--modes" in argv:
        from harmonify.terminal import tty_windows

        tty_windows.restore(argv[argv.index("--modes") + 1], leave)
        return
    import termios  # POSIX only: the module is imported on every OS

    tty, attrs = argv[argv.index("--tty") + 1], json.loads(argv[argv.index("--attrs") + 1])
    try:
        fd = os.open(tty, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            os.write(fd, leave.encode())
        with contextlib.suppress(OSError, termios.error):
            termios.tcsetattr(fd, termios.TCSAFLUSH, attrs)
    finally:
        os.close(fd)


if __name__ == "__main__":
    main(sys.argv[1:])
