"""The terminal itself, through Textual: one app at a time shows the lines harmonify's kit made and hands
every key back. An app is up only while a question is asked or the live screen shows: between questions the
terminal is as the shell left it, for what harmonify prints or starts there. What a screen shows and how its keys
answer stays in terminal/__init__.py and screen.py.

Textual draws from a side thread: harmonify's code keeps the main thread and its signal handlers, where a stop is an
exception raised inside a blocking call. So Textual's POSIX drivers set no signal handlers here (Python allows them
on the main thread only; a resize is read on a timer instead), and Textual leaves sys.stdout and sys.stderr alone, so
masking, wrapping and the console check see the real streams. Both lean on Textual's internals: its version is
pinned in pyproject.toml. Its keys are read raw: Ctrl+C and Ctrl+Z come as keys, and act as the terminal's signal
keys would (`signals`) unless the live screen has them off."""

from __future__ import annotations

import codecs
import contextlib
import functools
import math
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from typing import Literal

from rich.cells import cell_len
from rich.text import Text
from textual import app as textual_app
from textual import events
from textual.app import App
from textual.driver import Driver
from textual.geometry import Region, Size
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget

from harmonify import masking

NAMES = {"up": "up", "down": "down", "left": "left", "right": "right", "enter": "enter", "ctrl+j": "enter",
         "escape": "esc", "backspace": "backspace", "ctrl+h": "backspace", "ctrl+c": "ctrl-c", "ctrl+z": "ctrl-z"}
# more keys, named only while a screen asks for them (`more`): every other screen keeps taking them as no key
MORE = {"ctrl+a": "ctrl-a", "ctrl+f": "ctrl-f", "ctrl+n": "ctrl-n", "ctrl+o": "ctrl-o", "ctrl+r": "ctrl-r", "ctrl+u": "ctrl-u",
        "tab": "tab", "pageup": "pageup", "pagedown": "pagedown"}
more = False
# a paste is typed as its characters; False while a page's letter keys act at once (terminal.browse): nothing;
# "text" while a page searches as it is typed in (terminal.settings): its characters without the line breaks
pastes: bool | str = True
CLEAR = "\x1b[H\x1b[J"  # the window cleared, the cursor at its top (terminal.CLEAR)
QUICK = 0.01  # seconds: the longest Textual's key reader waits at a time, so an app closes within a few hundredths
SIZE_EVERY = 0.5  # seconds between looks at the window's size (no resize signal off the main thread)
# the keys read, under keys.read_key's names, each with whether the terminal gave it as part of a paste
typed: queue.SimpleQueue[tuple[str, bool]] = queue.SimpleQueue()
pasted = False  # the key read_key gave last was part of a paste the terminal marked as one
signals = True  # Ctrl+C and Ctrl+Z act as the terminal's signal keys; keys.cbreak(signals=False) makes them keys
# where an app draws: under the prompt (a short question), from the top of the cleared window (a framed question),
# or on the whole window's alternate screen (the live screen)
Where = Literal["prompt", "top", "window"]
_ui: _UI | None = None  # the app that is up
_idle = threading.Event()  # Textual's key reader found nothing more to read, or is over: all it read is in `typed`
_idle.set()


class _Lines(Widget):
    """The lines an app shows, drawn a row at a time: a refresh of one row redraws only that row."""

    def __init__(self, id: str) -> None:  # noqa: A002
        super().__init__(id=id)
        self.rows = [Text("")]

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return len(self.rows)

    def render_line(self, y: int) -> Strip:
        width, style = self.size.width, self.rich_style
        if y >= len(self.rows):
            return Strip.blank(width, style)
        line = self.rows[y].copy()
        line.stylize_before(style)
        return Strip(line.render(self.app.console), line.cell_len).crop_extend(0, width, style)


class _Canvas(App, inherit_bindings=False):  # no Ctrl+Q quit, no Ctrl+C notice, no Ctrl+Z of its own
    ENABLE_COMMAND_PALETTE = False
    INLINE_PADDING = 0
    CSS = """
    Screen { background: ansi_default; color: ansi_default; overflow: hidden hidden; }
    Screen:inline { border: none; height: auto; min-height: 1; }
    #lines { height: auto; }
    """

    def compose(self):  # noqa: ANN201
        yield _Lines(id="lines")

    def on_mount(self) -> None:
        self.theme = "ansi-dark"  # the terminal's own colours
        if os.name != "nt":
            self.set_interval(SIZE_EVERY, self._resized)

    def _resized(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            size = Size(*os.get_terminal_size(sys.__stdout__.fileno()))
            if size != self.size:
                self.post_message(events.Resize(size, size))

    def paint(self, lines: list[str], row: int | None, col: int | None, clear: bool = False,
              whole: bool = True) -> None:
        """`clear`: the window first (a framed screen after a resize: the terminal moved its rows). `whole`: every
        cell of the live screen again; else only the rows that changed (its working mark between two ticks)."""
        if clear and self._driver is not None:
            self._driver.write(CLEAR)
        rows = [Text.from_ansi(line) for line in lines] or [Text("")]
        if row is not None and col is not None and row < len(rows):  # the cursor, as a filled cell
            line = rows[row]
            line.pad_right(max(col + 1 - line.cell_len, 0))
            at = next(i for i in range(len(line.plain) + 1) if cell_len(line.plain[:i]) >= col)
            line.stylize("reverse", at, at + 1)
        shown = self.query_one(_Lines)
        before, shown.rows = shown.rows, rows
        if clear:
            shown.refresh(layout=True)
            self.refresh(repaint=True)  # every cell again
        elif whole or len(rows) != len(before):  # every row again, each to the window's edge
            shown.refresh(layout=len(rows) != len(before))
        else:  # a refresh of the app too would leave the rows' own refresh pending: drawn again with the next one
            shown.refresh(*(Region(0, y, shown.size.width, 1) for y, (a, b) in enumerate(zip(before, rows)) if a != b))

    def ring(self, note: str) -> None:
        driver = self._driver
        if driver is not None:
            driver.write("\a" + note)
            driver.flush()


def _key(name: str, paste: bool = False) -> None:
    """A key from Textual's key reader. With the signal keys on, Ctrl+C stops harmonify as the terminal's signal would
    (KeyboardInterrupt, or the handler a run set), and Ctrl+Z suspends it (POSIX)."""
    if signals and name == "ctrl-c":
        from harmonify.terminal.screen import _signal_main

        _signal_main(signal.SIGINT)
    elif signals and name == "ctrl-z":
        if os.name != "nt" and (ui := _ui) is not None:
            ui.app.call_later(_suspend)  # on the app's thread: it ends this reader and starts the next
    else:
        typed.put((name, paste))


def _suspend() -> None:
    """Ctrl+Z: the terminal back as it was, harmonify stopped, and the app again after `fg` (Textual's thread). The
    stop reaches this thread a moment after the signal is sent, so it could take the terminal again before the shell
    had it: the app comes back only once harmonify was continued (keys.continued, counted on SIGCONT), which also
    makes its mode the last one set."""
    from harmonify.terminal import keys as kit_keys

    if (ui := _ui) is None:
        return
    driver, before = ui.app._driver, kit_keys.continued()
    driver.suspend_application_mode()
    os.kill(os.getpid(), signal.SIGTSTP)
    for _ in range(200):  # a second of running at most: a question asked off the main thread counts no SIGCONT
        if kit_keys.continued() != before:
            break
        time.sleep(0.005)
    driver.resume_application_mode()  # also when the question ended meanwhile (a stop sent while suspended): its
    ui.app.refresh(layout=True)  # close waits for this app, which then leaves the terminal in order


class _UI:
    """An app in a side thread, drawing `where`. Outside the live screen (which has its own) a restorer child sets
    the terminal back if harmonify is killed with the app up."""

    def __init__(self, where: Where, restorer: bool) -> None:
        self.where, self.inline = where, (inline := where != "window")
        self.size = shutil.get_terminal_size()  # the window's, at the last paint
        self.painted: object = None  # what the last paint drew
        self.restorer = _restorer(inline) if restorer else None
        self.app = _Canvas(ansi_color=True, driver_class=_driver(inline))
        self.failed: BaseException | None = None
        self.dropped = False  # a stop came while the thread itself was starting: it runs nothing when it starts
        self.thread = threading.Thread(target=self._run, daemon=True, name="textual")
        try:
            self.thread.start()
            while not self.app.is_running:
                if not self.thread.is_alive():
                    raise EOFError("the terminal is gone") from self.failed  # as the key reader's EOF
                time.sleep(0.005)
        except BaseException:  # the terminal gone, or a stop (Ctrl+C) while the app starts: it never outlives this
            self.dropped = True
            while self.thread.is_alive() and not self.app.is_running:
                time.sleep(0.005)
            self.stop()
            raise

    def _run(self) -> None:
        if self.dropped:
            return
        try:
            self.app.run(mouse=False)  # never inline=True: Textual would take its own inline driver, not ours
        except BaseException as e:  # a window that is gone: the caller sees the thread end
            self.failed = e

    def alive(self) -> bool:
        return self.thread.is_alive() and self.app.is_running

    def paint(self, lines: list[str], row: int | None = None, col: int | None = None, whole: bool = True) -> None:
        size, before = shutil.get_terminal_size(), self.size
        self.size = size
        if (lines, row, col, size) == self.painted:  # the live screen asks twice a second: drawn once per change
            return
        if self.alive():
            self.app.call_from_thread(self.app.paint, lines, row, col, self.where == "top" and size != before, whole)
            self.painted = (lines, row, col, size)

    def stop(self) -> None:
        if self.alive():
            with contextlib.suppress(RuntimeError):  # it ended meanwhile
                self.app.call_from_thread(self.app.exit)
        try:
            if self.thread.is_alive():  # not one a stop caught before it had started: join() refuses that
                self.thread.join(5)
        finally:
            _idle.set()
            if self.restorer is not None:
                _release(self.restorer)


def show(lines: list[str], row: int | None = None, col: int | None = None, *, where: Where, whole: bool = True) -> None:
    """`lines` on the app that is up, or on a new one drawing `where`. Each line masked, and refused here
    (UnicodeEncodeError) when the terminal can't take it, not in Textual's thread. `whole`: every row again (False:
    only the rows that changed)."""
    global _ui
    if _ui is not None and (_ui.where != where or not _ui.alive()):
        close()
    lines = [masking.active().text(line) for line in lines]
    encoding = getattr(sys.__stdout__, "encoding", None) or "utf-8"
    errors = getattr(sys.__stdout__, "errors", None) or "strict"  # cli.main: "replace", a "?" for what can't show
    if _ui is None:  # up before the lines are checked: a frame that can't be shown still leaves the keys read
        from harmonify.terminal import screen

        if where == "top":  # cleared and drawn in one write: no blank window while its app starts
            with contextlib.suppress(OSError, ValueError, UnicodeEncodeError):  # a window that is gone: the app says so
                "".join(lines).encode(encoding, errors)
                sys.__stdout__.write(CLEAR + "\r\n".join(lines) + CLEAR[:3])  # the app draws from the top, over them
                sys.__stdout__.flush()
        _ui = _UI(where, restorer=screen.live is None)
    for line in lines:
        line.encode(encoding, errors)
    _ui.paint(lines, row, col, whole)


def close(keep: Sequence[str] = ()) -> None:
    """The app that is up ends: the whole window's leaves the alternate screen, another clears its lines. `keep`:
    the lines printed in their place for good."""
    global _ui
    ui, _ui = _ui, None
    if ui is not None:
        ui.stop()
    if keep:
        with contextlib.suppress(OSError):  # a closed window: don't hide the exception on its way out
            sys.stdout.write("\n".join(keep) + "\n")
            sys.stdout.flush()


def up() -> bool:
    """An app is up and drawing."""
    return _ui is not None and _ui.alive()


def bell(note: str = "") -> None:
    if _ui is not None and _ui.alive():
        _ui.app.call_from_thread(_ui.app.ring, masking.active().text(note))


def read_key(timeout: float | None) -> str | None:
    """The next key read, as keys.read_key gives it; None when `timeout` seconds pass with none."""
    global pasted
    end = math.inf if timeout is None else time.monotonic() + timeout
    while True:
        try:
            # short waits: signals get their turn
            name, pasted = typed.get(timeout=max(min(end - time.monotonic(), 0.1), 0))
            return name
        except queue.Empty:
            if _ui is not None and not _ui.thread.is_alive():
                raise EOFError("the terminal is gone") from _ui.failed  # as the key reader's EOF
            if time.monotonic() >= end:
                return None


def ready() -> bool:
    """A key is waiting. What follows a key at once is part of a paste, so this waits until the reader has handed over
    all the terminal had for it (a second at most: a reader that died there must not hold a question)."""
    _idle.wait(1)
    return not typed.empty()


@contextlib.contextmanager
def keys(signal_keys: bool) -> Iterator[None]:
    """Keys for one question: what was read before it never answers it; `signal_keys` as the block's, and never on
    inside a block that has them off (a question under the live screen without a hook: its Ctrl+C is a key nobody
    takes, as the terminal there gives it)."""
    global signals
    before, signals = signals, signals and signal_keys
    while not typed.empty():
        typed.get()
    try:
        yield
    finally:
        signals = before


def _driver(inline: bool) -> type | None:
    if os.name == "nt":
        if not inline:
            return None  # Textual's own
        from harmonify.terminal.win_inline import WindowsInlineDriver

        return WindowsInlineDriver
    return _PosixInline if inline else _PosixFull


def _restorer(inline: bool) -> subprocess.Popen | None:
    from harmonify.terminal import screen

    with contextlib.suppress(OSError, ValueError):
        return screen.restorer(sys.__stdin__.fileno(), inline=inline)
    return None


def _release(restorer: subprocess.Popen | None) -> None:
    from harmonify.terminal import screen

    if restorer is not None:
        screen.release(restorer)


class _NoSignals:
    """`signal` for Textual's POSIX drivers: everything as it is, but handlers are never set."""

    def __getattr__(self, name: str) -> object:
        return getattr(signal, name)

    @staticmethod
    def signal(*args: object) -> None:
        return None


class _NoRedirect(contextlib.nullcontext):
    """Textual's redirect of sys.stdout and sys.stderr to its own stand-in, for the whole process: not done."""

    def __init__(self, stream: object) -> None:
        super().__init__()


textual_app.redirect_stdout = textual_app.redirect_stderr = _NoRedirect  # type: ignore[attr-defined, assignment]

_post = Driver.process_message


def _take(driver: Driver, message: Message) -> None:
    """Keys go from Textual's key reader straight to `typed`, never through the app's own queue: one read's keys are
    all there before the reader waits again, which is how a paste is told from a key typed alone."""
    if isinstance(message, events.Key):
        _key(NAMES.get(message.key) or (more and MORE.get(message.key))
             or (message.character if message.is_printable and message.character else ""))
    elif isinstance(message, events.Paste):
        for ch in message.text if pastes else "":  # as typed, so a pasted path's newline still enters it
            if ch not in "\r\n" or pastes is True:
                _key("enter" if ch in "\r\n" else ch, True)
    else:
        _post(driver, message)


Driver.process_message = _take  # type: ignore[method-assign]

if os.name == "nt":
    from textual.drivers import win32 as _console

    _wait = _console.wait_for_handles  # Textual's key reader waits 0.1 s at a time, and an app's close waits for it

    def _waiting(handles: list, timeout: int = -1) -> object:
        if (got := _wait(handles, 0)) is None:  # nothing more to read: a paste is whole in `typed`
            _idle.set()
            try:
                got = _wait(handles, min(timeout, int(QUICK * 1000)) if timeout >= 0 else timeout)
            finally:
                _idle.clear()
        return got

    _console.wait_for_handles = _waiting  # type: ignore[assignment]
else:
    import selectors

    from textual.drivers import linux_driver, linux_inline_driver

    class _Quick(selectors.SelectSelector):  # Textual's key reader polls every 0.1 s, and an app's close waits for
        def select(self, timeout: float | None = None):  # noqa: ANN201   two polls
            if not (got := super().select(0)):  # nothing more to read: a paste is whole in `typed`
                _idle.set()
                try:
                    got = super().select(timeout and min(timeout, QUICK))
                finally:
                    _idle.clear()
            return got

    class _Selectors:
        def __getattr__(self, name: str) -> object:
            return getattr(selectors, name)

        SelectSelector = _Quick

    class _Os:
        """`os` for Textual's key reader: a terminal that is gone ends it (Textual reads on, empty, forever)."""

        def __getattr__(self, name: str) -> object:
            return getattr(os, name)

        @staticmethod
        def read(fd: int, n: int) -> bytes:
            data = os.read(fd, n)
            if not data:
                raise EOFError("the terminal is gone")
            return data

    def _replacing(encoding: str) -> functools.partial:
        """Textual's key reader decodes strictly: one byte that isn't UTF-8 (a Latin-1 terminal's é) would end it, and
        with it the question or the run. Such a byte becomes a character nobody can show."""
        return functools.partial(codecs.getincrementaldecoder(encoding), errors="replace")

    for _module in (linux_driver, linux_inline_driver):
        _module.signal = _NoSignals()  # type: ignore[attr-defined]
        _module.selectors = _Selectors()  # type: ignore[attr-defined]
        _module.os = _Os()  # type: ignore[attr-defined]
        _module.getincrementaldecoder = _replacing  # type: ignore[attr-defined]

    class _Out:
        """harmonify's screens go to sys.__stdout__ (Textual's own: stderr). A window that is gone fails
        every write (EIO): the stop that follows is harmonify's (SIGHUP, the key reader's EOF), not a traceback from
        Textual's writer thread."""

        def __getattr__(self, name: str) -> object:
            return getattr(sys.__stdout__, name)

        @staticmethod
        def write(text: str) -> None:
            with contextlib.suppress(OSError, ValueError):
                sys.__stdout__.write(text)

        @staticmethod
        def flush() -> None:
            with contextlib.suppress(OSError, ValueError):
                sys.__stdout__.flush()

    class _Gone:
        """Textual's key reader on a terminal that is gone (EOF, or EIO on macOS) ends the app quietly: Textual's own
        answer is a panic, a traceback written over the screen and into the log."""

        _app: App

        def run_input_thread(self) -> None:
            try:
                super().run_input_thread()  # type: ignore[misc]
            except (EOFError, OSError):
                self._app.call_later(self._app.exit)

    class _PosixFull(_Gone, linux_driver.LinuxDriver):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]
            self._file = _Out()

    class _PosixInline(_Gone, linux_inline_driver.LinuxInlineDriver):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]
            self._file = _Out()
