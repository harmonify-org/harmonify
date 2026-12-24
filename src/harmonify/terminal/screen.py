"""harmonify migrate's live screen: a full-screen view in the alternate screen (canvas.py), repainted every TICK
seconds by one ticker thread (between ticks, every FAST seconds the rows its working mark changed); the only painter while it is up. The log has every event, so the view isn't kept.

The terminal's signal keys are off, so Ctrl+C and Ctrl+Z reach no child of harmonify. The ticker reads them as keys:
the second Ctrl+C within STOP_WINDOW seconds, and a window that is gone, reach the main thread as a real signal, which
also wakes a blocking call there. A restorer child (restore.py) sets the terminal back if harmonify is killed."""

from __future__ import annotations

import _thread
import contextlib
import io
import logging
import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import TypeVar

from harmonify import terminal
from harmonify.messages import t
from harmonify.terminal import canvas, keys
from harmonify.terminal.restore import attrs_json

TICK = 0.5
FAST = 0.1  # seconds between frames while the screen's working mark turns (`fast`): only its row is drawn again
STOP_WINDOW = 5  # seconds in which a second Ctrl+C stops; a notice shows as long
ENTER = "\x1b[?1049h\x1b[?25l"  # the alternate screen, the cursor hidden
LEAVE = "\x1b[?25h\x1b[?1049l"
QUESTION_ROWS = 10  # left under the static frame for a flow's questions (`asking` without `block`)
T = TypeVar("T")
live: Live | None = None  # the live screen that is up


def frame_time() -> float:
    """Seconds between the frames the live screen that is up draws: FAST while its working mark turns, else TICK."""
    return FAST if live is not None and live.fast() else TICK


class Live:
    """`with Live(render, stop_prompt):` shows `render(width, height, notice)` (the lines to paint; `notice` the line
    set by notice(), or None) until the block ends, also on an exception. `stop_prompt` is shown at the first
    Ctrl+C. `pick` gets "up", "down", "enter" and "1" to "9" typed on the screen (a pause's offers). `top(width,
    rows)` and `foot(width)`: the screen without its footer and the footer's lines with their priorities, for a
    question asked as a block (terminal.Under). `fast()`: True while the screen's working mark turns."""

    def __init__(self, render: Callable[[int, int, str | None], list[str]], stop_prompt: str,
                 pick: Callable[[str], None] | None = None, top: Callable[[int, int], list[str]] | None = None,
                 foot: Callable[[int], list[tuple[int, list[str]]]] | None = None,
                 leave: Callable[[], bool] | None = None, more_keys: bool = False,
                 fast: Callable[[], bool] = lambda: False):
        self.render, self.stop_prompt, self.pick, self.top, self.foot = render, stop_prompt, pick, top, foot
        # `leave`: asked at the second Ctrl+C; True when the screen's owner ends in order itself (no stop signal).
        # `more_keys`: the keys canvas.MORE names reach `pick` too
        self.leave, self.more_keys, self.fast = leave, more_keys, fast
        self._whole = -float("inf")  # when every row was last drawn (monotonic): once a tick
        self._notice: tuple[str, float] = ("", 0.0)
        self._pressed = -float("inf")  # when Ctrl+C was last pressed (monotonic)
        self._stop = threading.Event()
        self._ticker = threading.Thread(target=self._tick, daemon=True, name="screen")
        self._failed = self._gone = self._stopping = self._still = self._first = False
        self._writing = threading.Lock()  # a frame and the screen's leaving never interleave

    def notice(self, text: str, seconds: float) -> None:
        """Shows `text` under the steps for `seconds`."""
        self._notice = (text, time.monotonic() + seconds)

    def alone(self) -> bool:
        """The key being handled was typed alone, not as part of a paste: the terminal didn't mark it as one, and no
        key came with it, before or after (a paste's last key has nothing waiting after it either)."""
        return self._first and not canvas.pasted and not keys._ready(self.fd, 0)

    def bell(self, note: str = "") -> None:
        """One bell, then `note` (macOS: the terminal's notification sequence): written by the screen's app between
        its frames (one writer); while it is down (a flow asked under the screen, or after the screen closed) at
        once."""
        if canvas.up():
            canvas.bell(note)
            return
        with self._writing, contextlib.suppress(OSError):
            self._write("\a" + note)

    def key(self, name: str) -> None:
        """The hook for "ctrl-c" and "ctrl-z", from the ticker or a question asked under the screen."""
        if self._stopping:  # the stop runs: it says so until harmonify ends
            return
        if name == "ctrl-z":  # a suspended harmonify would block the session's output and answer nothing
            self.notice(t("screen.ctrl_z"), STOP_WINDOW)
        elif name == "ctrl-c":
            if time.monotonic() - self._pressed <= STOP_WINDOW and self.leave is not None and self.leave():
                self._notice, self._pressed = ("", 0.0), -float("inf")
                return
            if time.monotonic() - self._pressed <= STOP_WINDOW:
                self._stopping = True
                self.notice(t("screen.stopping"), math.inf)
                _signal_main(signal.SIGINT)  # the handler raises Stopped("stopped") in the main thread
            else:
                self.notice(self.stop_prompt, STOP_WINDOW)
            self._pressed = time.monotonic()

    def asking(self, question: Callable[[Callable[[str], None]], T], block: bool = False) -> T:
        """Runs `question(hook)` (one of terminal's widgets) under one static frame of the screen: the ticker is
        stopped and joined first, so it neither paints over the question nor reads its keys. `hook` takes the
        widget's Ctrl+C and Ctrl+Z, so Ctrl+C twice still stops. The ticker starts again after the answer. `block`
        (one question): drawn as the pause block, in the screen's place for it, with the rows it needs
        (terminal.Under); else a flow's questions and lines go under the frame."""
        self._stop.set()
        self._ticker.join()
        try:
            width, height = self._size()
            if block and self.top is not None and self.foot is not None:
                terminal.under = terminal.Under(self.top, self.foot)  # the width read on each draw: a resize
                return question(self.key)
            with self._writing:  # the flow's questions and lines go under one still frame, as printed
                lines = self.render(width, max(height - QUESTION_ROWS, 4), None)
                canvas.close()
                self._still = True
                self._write(ENTER + "\x1b[H\x1b[2J" + "\r\n".join(lines) + "\r\n\r\n")
            return question(self.key)
        finally:
            terminal.under = None
            self._stop.clear()
            self._ticker = threading.Thread(target=self._tick, daemon=True, name="screen")
            self._ticker.start()

    def __enter__(self) -> Live:
        global live
        self.fd = sys.stdin.fileno()
        self._stdout = sys.stdout  # kept: a download redirecting stdout to the log never takes the screen with it
        self._restorer = restorer(self.fd)
        self._keys = keys.cbreak(self.fd, signals=False)
        try:
            self._keys.__enter__()
            canvas.more = self.more_keys
            live = self
            self._stderr, sys.stderr = sys.stderr, _ToLog()  # harmonify's own stderr lines: never over the screen
            self._ticker.start()
        except BaseException:
            live = None
            sys.stderr = getattr(self, "_stderr", sys.stderr)
            self._keys.__exit__(None, None, None)
            release(self._restorer)
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        global live
        self._stop.set()
        canvas.more = False
        try:
            sys.stderr = self._stderr
            if self._ticker.is_alive():
                self._ticker.join(2)
            with self._writing:  # a frame being painted finishes first; none after
                canvas.close()
                if self._still:  # a flow's still frame entered the alternate screen by hand
                    with contextlib.suppress(OSError):  # a closed window
                        self._write(LEAVE)
        finally:
            live = None
            try:
                self._keys.__exit__(None, None, None)  # what was typed during the run is thrown away
            finally:
                release(self._restorer)

    def _write(self, text: str) -> None:
        self._stdout.write(text)
        self._stdout.flush()

    def _tick(self) -> None:
        while not self._stop.is_set():
            try:
                self._paint()
            except EOFError:  # the window is gone
                return self._window_gone()
            except Exception:  # a layout bug, a text the terminal can't take: the keys are still read
                self._log_once()
            try:
                name, self._first = keys.read_key(self.fd, FAST if self.fast() else TICK), True
                while name is not None:  # all that was typed (a paste), then one frame
                    try:
                        if name in ("ctrl-c", "ctrl-z"):
                            self.key(name)
                        elif name and self.pick is not None:
                            self.pick(name)
                    except Exception:
                        self._log_once()
                    # every other key is dropped: typing can't garble the screen or reach the shell later
                    name, self._first = keys.read_key(self.fd, 0), False
            except EOFError:
                return self._window_gone()

    def _log_once(self) -> None:
        """Logs the exception being handled, once the migration's log is open (the screen opens before it)."""
        log = logging.getLogger("harmonify.screen")
        opened = any(not isinstance(h, logging.NullHandler) for h in log.parent.handlers)  # type: ignore[union-attr]
        if not self._failed and opened:
            self._failed = True
            log.exception("the live screen failed; it goes on")

    def _paint(self) -> None:
        """One frame. EOFError: the window is gone; any other exception goes to _tick, which logs it once. A frame
        that can't be made still brings the screen's app up when none is (the first frame, or the first after a
        flow): it is what reads the keys."""
        width, height = self._size()
        text, until = self._notice
        lines, failed = None, None
        try:
            lines = self.render(width, height, text if time.monotonic() < until else None)[:height]
        except Exception as e:
            failed = e
        with self._writing:
            # the screen is closing, or a flow is asked: never a frame over it
            if not self._stop.is_set() and (lines is not None or not canvas.up()):
                now = time.monotonic()
                whole = now - self._whole >= TICK
                self._whole = now if whole else self._whole
                canvas.show(lines or [], where="window", whole=whole)
        if failed is not None:
            raise failed

    def _size(self) -> tuple[int, int]:
        try:
            size = os.get_terminal_size(self._stdout.fileno())
        except OSError:
            size = os.terminal_size((80, 24))
        columns, rows = size.columns or 80, size.lines or 24  # 0: a terminal that doesn't say
        return max(columns - 1, 10), max(rows, 4)  # one column spare: writing the last one wraps on some

    def _window_gone(self) -> None:
        """The same stop as a real SIGHUP (closing a window sends one too): one path, recorded as interrupted."""
        self._stop.set()
        if not self._gone:
            self._gone = True
            _signal_main(getattr(signal, "SIGHUP", signal.SIGTERM))  # Windows: interrupted, as SIGHUP is


class _ToLog(io.TextIOBase):
    """sys.stderr while the screen is up: each line goes to the migration's log instead of over the screen. Lines
    starting "harmonify: " are dropped: _say logs those itself, and the log's own failure line can't go to the log.
    Without a log yet (the run-lock wait) logging's last resort writes back here: that is dropped too."""

    def __init__(self) -> None:
        self._line = ""
        self._busy = threading.local()

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if getattr(self._busy, "on", False):
            return len(text)
        self._busy.on = True
        try:
            self._line += text
            *lines, self._line = self._line.split("\n")
            for line in lines:
                if line.strip() and not line.startswith("harmonify: "):
                    logging.getLogger("harmonify.stderr").warning(line)
        finally:
            self._busy.on = False
        return len(text)


# the restorer outlives harmonify. POSIX: in its own session, so a closing window's SIGHUP leaves it to restore after
# harmonify. Windows: it shares the console, and no job of harmonify's or uv's holds it (uv's lets children go)
_OWN_SESSION: dict[str, bool] = {} if os.name == "nt" else {"start_new_session": True}


def restorer(fd: int, *, inline: bool = False) -> subprocess.Popen:
    """The restorer child for a screen about to go up: `inline` under the prompt, else the whole window."""
    return subprocess.Popen([sys.executable, "-I", "-m", "harmonify.terminal.restore", *_saved(fd),
                             *(["--inline"] if inline else [])], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **_OWN_SESSION)


def release(child: subprocess.Popen) -> None:
    """Tells the restorer the screen closed in order."""
    with contextlib.suppress(OSError):
        assert child.stdin is not None
        child.stdin.write(b"clean")
    with contextlib.suppress(OSError):
        child.stdin.close()  # type: ignore[union-attr]
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(5)


def _saved(fd: int) -> list[str]:
    """The restorer's arguments: what to set back, as it was before harmonify's question or screen took the
    terminal. POSIX: the terminal and its attributes; Windows: the console's input and output modes."""
    if os.name == "nt":
        return ["--modes", keys.tty.modes(fd)]
    import termios

    attrs = keys.tty.before if keys.tty.before is not None else termios.tcgetattr(fd)
    return ["--tty", os.ttyname(fd), "--attrs", attrs_json(attrs)]


def _signal_main(signum: int) -> None:
    """A real signal to the main thread: it interrupts a blocking call there (an Event.wait, a subprocess wait), where
    _thread.interrupt_main would only run the handler after the call ended. Windows has only that: its long waits
    wait in short slices (system.wait), so the handler runs within one."""
    if os.name == "nt":
        _thread.interrupt_main(signum)
    else:
        signal.pthread_kill(threading.main_thread().ident, signum)  # type: ignore[arg-type]
