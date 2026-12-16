"""Textual's Windows driver under the prompt (canvas.py): Textual has no inline mode on Windows (its app.py:
`elif inline and not WINDOWS`). This is its WindowsDriver without the alternate screen, saying it is inline so the
app draws its lines from where the cursor is and clears them when it stops, as Textual's Linux inline driver does."""

from __future__ import annotations

import asyncio

from textual.drivers import win32
from textual.drivers._writer_thread import WriterThread
from textual.drivers.windows_driver import WindowsDriver


class WindowsInlineDriver(WindowsDriver):
    @property
    def is_inline(self) -> bool:
        return True

    def start_application_mode(self) -> None:
        loop = asyncio.get_running_loop()
        self._restore_console = win32.enable_application_mode()
        self._writer_thread = WriterThread(self._file)
        self._writer_thread.start()
        self.write("\x1b[?25l")  # the cursor hidden; no alternate screen
        self.write("\x1b[?1004h")  # focus reports, as the Linux inline driver asks for
        self.write("\x1b[>1u")  # the keyboard protocol, as both of Textual's drivers ask for
        self.flush()
        self._enable_bracketed_paste()
        self._event_thread = win32.EventMonitor(loop, self._app, self.exit_event, self.process_message)
        self._event_thread.start()

    def stop_application_mode(self) -> None:
        self._disable_bracketed_paste()
        self.disable_input()
        self.write("\x1b[<u")
        self.write("\x1b[J")  # its lines cleared: the app left the cursor on their first row
        self.write("\x1b[?25h")
        self.write("\x1b[?1004l")
        self.flush()
