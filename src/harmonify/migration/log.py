"""The migration's log, harmonify-001.log, -002.log, ... in English, always at DEBUG, known secrets masked. Written
only by the process holding the migration's run lock; parts are never renamed or truncated, only appended to."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from harmonify import masking
from harmonify.migration.layout import Migration
from harmonify.system import files

PART_BYTES = 10 * 2**20
MESSAGE_CHARS = 2000  # the default cut; a record's `cut` (extra={"cut": n}) sets another; a traceback is never cut
PARTS = ("loop", "session", "agent", "relay", "emulator", "servers", "system", "report", "scaffold", "rules", "devices")
PART_NAME = re.compile(r"harmonify-(\d{3,})\.log")


def logger(part: str) -> logging.Logger:
    """One of PARTS."""
    return logging.getLogger(f"harmonify.{part}")


class SplitFile(logging.Handler):
    """Appends to the highest harmonify-NNN.log in `folder` (or starts 001); once a part holds PART_BYTES, the next
    line opens NNN+1. Python's rotating handlers rename and delete old files: this one never does."""

    def __init__(self, folder: Path):
        super().__init__(logging.DEBUG)
        self.folder = folder
        self._failed: set[tuple[str, object]] = set()  # the kinds of failure already said
        self.on_fail: Callable[[], object] | None = None  # also told at each new kind (watch(): the screen's notice)
        self._n, self._listed, self._fd, self._size, self._torn = 1, False, -1, 0, False
        try:
            self._open()
        except OSError as e:  # a log that can't be written never stops a run: said once, tried again each line
            self._fail(e)

    def _open(self) -> None:
        if not self._listed:  # a failed listing retries from scratch, never appends to part 1
            self._n = max((int(m[1]) for n in os.listdir(self.folder) if (m := PART_NAME.fullmatch(n))), default=1)
            self._listed = True
        # read too: the last byte tells whether a kill left a torn line; a planted link (at the folder too) is refused
        fd = files.open_in(self.folder, f"harmonify-{self._n:03d}.log", os.O_RDWR | os.O_APPEND | os.O_CREAT)
        try:
            size = os.fstat(fd).st_size
            if size and os.lseek(fd, size - 1, os.SEEK_SET) >= 0 and os.read(fd, 1) != b"\n":
                size += os.write(fd, b"\n")  # the next line never runs into the torn one
        except BaseException:
            os.close(fd)
            raise
        self._fd, self._size, self._torn = fd, size, False

    def watch(self, on_fail: Callable[[], object]) -> None:
        """`on_fail` is told at each new kind of failure, and at once when one happened already (a log that couldn't
        be opened at the start)."""
        self.on_fail = on_fail
        if self._failed:
            with contextlib.suppress(Exception):
                on_fail()

    def line(self, record: logging.LogRecord) -> bytes:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z"
        mask = masking.active()
        text = mask.text(record.getMessage())  # masked before the cut: no secret is cut in two
        cut = getattr(record, "cut", MESSAGE_CHARS)
        if len(text) > cut:
            text = text[:cut] + "..."
        if record.exc_info:
            text += "\n" + mask.text(logging.Formatter().formatException(record.exc_info))
        first, *rest = text.splitlines() or [""]
        # continuation lines indented: nothing in a message (a command, a traceback) can pass for a line of its own
        body = first + "".join("\n    " + r for r in rest)
        # backslashreplace: a lone surrogate (a tool result cut inside an emoji) is written, never a failed line
        line = f"{stamp} {record.levelname:<7} {record.name.removeprefix('harmonify.'):<8} {body}\n"
        return line.encode(errors="backslashreplace")

    def emit(self, record: logging.LogRecord) -> None:
        """Under the handler's own lock (Handler.handle): the loop's threads write whole lines, one os.write each."""
        try:
            data = self.line(record)
            if self._fd >= 0 and self._size >= PART_BYTES:
                fd, self._fd = self._fd, -1  # never a closed fd left behind, even when close fails
                self._n += 1
                os.close(fd)
            if self._fd < 0:  # the next part, or this one again after a failed open
                self._open()
            self._write(b"\n" + data if self._torn else data)
        except Exception as e:
            self._fail(e)

    def _write(self, data: bytes) -> None:
        """All of `data`, however many writes it takes; a line cut short by a failure is marked torn, so the next one
        starts on a line of its own."""
        done = 0
        try:
            while done < len(data):
                done += os.write(self._fd, data[done:])
        finally:
            self._size += done
            self._torn = self._torn if done == 0 else done < len(data)

    def _fail(self, e: Exception) -> None:
        """Once per kind of failure, on stderr: never through logging or _say, which would come back here."""
        kind = (type(e).__name__, getattr(e, "errno", None))
        if kind not in self._failed:
            self._failed.add(kind)
            with contextlib.suppress(OSError):
                from harmonify.terminal import printable  # not at import: terminal is the UI layer

                print(f"harmonify: couldn't write the migration's log in {printable(str(self.folder))}: {e!r}",
                      file=sys.stderr)
            if self.on_fail is not None:
                with contextlib.suppress(Exception):
                    self.on_fail()

    def close(self) -> None:
        with self.lock:  # type: ignore[union-attr]
            if (fd := self._fd) >= 0:
                self._fd = -1
                with contextlib.suppress(OSError):
                    os.close(fd)
        super().close()


@contextlib.contextmanager
def opened(m: Migration) -> Iterator[SplitFile]:
    """The migration's log attached to the `harmonify` logger at DEBUG for the block. Only for the holder of the
    migration's run lock."""
    with contextlib.suppress(OSError):  # the handler says why it can't write (a link here included: it refuses one)
        files.make_beneath(m.data, m.logs.relative_to(m.data))  # through the pinned harmonify-data/
    handler = SplitFile(m.logs)
    top = logging.getLogger("harmonify")
    level = top.level
    top.addHandler(handler)
    top.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        top.removeHandler(handler)
        top.setLevel(level)
        handler.close()
