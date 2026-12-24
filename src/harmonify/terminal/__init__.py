"""The terminal kit: menus, yes/no and typed questions with an optional countdown, hidden input, colours, the bell,
not-a-terminal errors and path cleaning. Questions redraw only their own lines, never wider than the terminal (CJK
counts 2 columns), so a redraw can't break on the terminal's wrapping. Outside `framed` a question is a block that
shrinks to one `✓` line when answered; inside it (setup) every question is a screen, cleared and drawn whole on each
change. Only the key primitives under keys.py are per-OS."""

from __future__ import annotations

import contextlib
import errno
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TextIO, TypeVar

from harmonify import messages
from harmonify.messages import printable, t
from harmonify.terminal import keys

if TYPE_CHECKING:
    from harmonify.config import ConfigError

Colour = Literal["green", "yellow", "grey", "blue", "red", "cyan", "magenta", "bold"]
CODES: dict[Colour, str] = {"green": "32", "yellow": "33", "grey": "90", "blue": "34", "red": "31", "cyan": "36",
                            "magenta": "35", "bold": "1"}
STATE_COLOUR: dict[str, Colour] = {
    "running": "green", "waiting": "yellow", "answer": "yellow", "stopped": "grey", "done": "blue", "missing": "red",
    "unavailable": "red", "✓": "green", "✗": "red", "!": "yellow",  # doctor's marks
}
T = TypeVar("T")
_NONE = object()  # a key that doesn't answer the question
asked: Callable[[], object] | None = None  # called as each question is asked (harmonify migrate rings the user)
CLEAR = "\x1b[H\x1b[J"  # every framed draw starts with it
NOTE = "\x1b[0m"  # every drawn row of a note starts with it: invisible, it marks the notes block
FRESH = 5.0  # seconds a browse page shows what it read before it reads again
ENDS = 15  # the columns of a long row's end a browse page keeps: a migration's date and time
OPENED = 1.0  # seconds the system's opener gets to say it could not open a folder or a file
RESIZED = 0.5  # seconds between a framed question's looks at the window: resized, it is drawn again
GONE = "\x1b[m"  # a drawn row starts with it when it goes once its question is answered: invisible, as NOTE
PANES = (71, 16)  # what a steps frame's two panes need of `_screen` (its columns: a 72-column window's)
CHOICE = 44  # a steps frame's selected choice is a bar this wide
# a key's name in a key line, bold; never a drive's letter (C:\)
KEY = re.compile(r"(↑↓|←→|Esc|Enter|回车|Tab|PgDn|[?？]|\b[COR]\b(?!:[\\/]))")
ASIDE = re.compile(r"(.*\S)\s*[（(]([^()（）]+)[)）]")  # a choice ending in brackets: their words go under it


@dataclass(frozen=True)
class Steps:
    """What a frame shows around its questions when the window holds two panes: the top line (`page` on its chip,
    `place` at its right end), one piece of line per step with `done` and `left` under it, and the `rows` under
    `title` beside the question, which stands under `now`. With neither `done` nor `left` there is no line of
    pieces: the rows are not steps to count (config's settings beside the one being changed)."""
    page: str
    place: str
    title: str
    now: str
    done: str
    left: str
    # each step's state, name and answer; "other": a row that is no step (a setting beside the one being changed)
    rows: Sequence[tuple[Literal["done", "now", "todo", "skipped", "other"], str, str]]


_fit = 0  # how one screen of a steps frame is drawn: 0 roomy, 1 without its blank rows, 2 plain (it was too tall)
_frame: tuple[str, str, bool, Steps | None] | None = None  # (header, Esc words, grey footer, steps) of the innermost framed()
Note = tuple[str, bool, bool, tuple[str, ...]]  # (text, to stderr, wrapped, parts never broken)
NUMBERED = re.compile(r"\d\. ")  # a numbered step ("1. Open Settings"): its wrapped rest goes on under its text
POINT = re.compile(r"  [·•✓✗] ")  # a point, or a summary's ✓/✗ line: its wrapped rest goes on under its text
WARNING = "! "  # a note or help line that starts so is a warning: its mark yellow, its other rows under its text
BREAK = "\x01"  # in a text to wrap: a place it may break with no space (a path after its separators)
MORE = ("?", "\uff1f")  # the `?` key; Chinese input methods type the full-width one for Shift+/
_notes: list[Note] = []  # kept for the next screen
Drawn = tuple[list[str], int | None, int | None, int]  # a draw's rows, the cursor's row and column, rows printed for good
BAR = 28  # the selected choice's filled bar outside a frame is at least this wide
DONE_PAD = 24  # a ✓ line's label and the spaces after it
SGR = re.compile(r"\x1b\[[0-9;]*m")  # a colour code: no width
EDGE = 1  # the columns " ┃ " adds to a question's row under the live screen (`under`): it takes the 2-column indent
INDENT = re.compile(r"^((?:\x1b\[[0-9;]*m)*)  ")  # a question row's 2-column indent, after its colour codes
MIN_TOP = 2  # the live screen's rows kept over a question at least: its title and the current step


class Under:
    """A question asked under the live screen (terminal.screen.Live.asking), worked out again on each draw (a resize,
    `?`) for the window's width then: `top(width, rows)` gives the screen's top part (title, steps, notices) in at most
    `rows` rows; `foot(width)` the footer's lines with their priorities (higher stays longer), the highest the stop
    line. The question gets the rows it needs: the footer gives way first (down to the stop line), then the top (down
    to MIN_TOP); a question taller than that loses its first rows (the `?` text goes before the options). Every row of
    the question goes on the pause block's yellow edge."""

    def __init__(self, top: Callable[[int, int], list[str]], foot: Callable[[int], Sequence[tuple[int, Sequence[str]]]]):
        self.top, self.foot = top, foot

    def _foot(self, width: int) -> tuple[list[tuple[int, list[str]]], int | None, int]:
        """The footer for `width`: its lines by priority, the stop line's index and its rows."""
        foot = [(priority, list(rows)) for priority, rows in self.foot(width)]
        stop = max(range(len(foot)), key=lambda i: foot[i][0], default=None)
        return foot, stop, 0 if stop is None else len(foot[stop][1])

    def rows(self, height: int) -> int:
        """The rows a question may take in a window `height` rows tall (the last row stays free, two blank lines)."""
        return height - 3 - MIN_TOP - self._foot(_window()[0])[2]

    def compose(self, lines: list[str], row: int) -> tuple[list[str], int]:
        """The whole window for the question's `lines` (row `row` the cursor's): the top, the lines on the edge, the
        footer; and the cursor's row in it."""
        width, height = _window()
        footer, stop, stop_rows = self._foot(width)
        first = 1 if lines and not lines[0] else 0  # the question's own blank line over it: ours instead
        edge = " " + paint("┃", "yellow")
        body = [edge + " " + INDENT.sub(r"\1", line, 1) if line else edge for line in lines[first:]]
        shown = body[-max(height - 3 - MIN_TOP - stop_rows, 1):]
        left = height - 3 - len(shown)  # for the top and the footer
        size = max(min(len(self.top(width, height)), left - stop_rows), MIN_TOP)  # the top, before the footer gives way
        spare, kept = left - size - stop_rows, {stop}
        for i in sorted(range(len(footer)), key=lambda i: -footer[i][0]):
            if i not in kept and len(footer[i][1]) <= spare:
                kept.add(i)
                spare -= len(footer[i][1])
        foot = [r for i, (_, rows) in enumerate(footer) if i in kept for r in rows]
        top = self.top(width, max(left - len(foot), MIN_TOP))
        return [*top, "", *shown, "", *foot], len(top) + 1 + max(row - first - (len(body) - len(shown)), 0)


def _window() -> tuple[int, int]:
    """The window's columns (one spare, as the live screen keeps) and rows, read now."""
    size = shutil.get_terminal_size()
    return max(size.columns - 1, 10), max(size.lines, 4)


under: Under | None = None  # set while a question is asked under the live screen


class NotATerminal(Exception):
    """A question with no terminal to ask in. The message says what to do; `choices` are the valid answers."""

    def __init__(self, message: str, choices: Sequence[str] = ()):
        super().__init__(message)
        self.choices = tuple(choices)


def is_interactive() -> bool:
    try:
        if os.name == "nt":  # isatty() calls NUL a terminal, and Git Bash's own window none
            terminal = keys.tty.console(sys.stdin.fileno()) and keys.tty.console(sys.stdout.fileno())
        else:
            terminal = sys.stdin.isatty() and sys.stdout.isatty()
        return terminal and os.environ.get("TERM") != "dumb"
    except (AttributeError, ValueError):  # a stream that is None or closed
        return False


def _refusal(text: str) -> str:
    """`text`, or in Git Bash's own window (Windows) the line saying where to type the same command instead."""
    if os.name == "nt" and keys.tty.mintty():
        from harmonify.system import host

        # the line names Windows Terminal, whose shell may be cmd.exe or PowerShell, or PowerShell: one form both read,
        # else one for each
        forms = host.shell_forms(sys.argv[1:], ("powershell", "cmd"))
        return t("term.mintty", command=forms[""]) if "" in forms else t("term.mintty_shells", **forms)
    return text


def require_terminal(command: str) -> None:
    if not is_interactive():
        raise NotATerminal(_refusal(t("term.need_terminal", command=command)))


@contextlib.contextmanager
def vt_output() -> Iterator[None]:
    """Windows: the console shows the escape codes (colours, the screens) while harmonify runs. Elsewhere nothing."""
    if os.name != "nt" or sys.stdout is None:
        yield
        return
    try:
        fd = sys.stdout.fileno()
    except (AttributeError, ValueError, OSError):  # a stream with no descriptor
        yield
        return
    with keys.tty.vt(fd):
        yield


def _coloured() -> bool:
    return is_interactive() and not os.environ.get("NO_COLOR")


def paint(text: str, colour: Colour) -> str:
    if not _coloured():
        return text
    return f"\x1b[{CODES[colour]}m{text}\x1b[0m"


def bell(note: str = "") -> None:
    """The bell, then `note` (macOS: the terminal's notification sequence, notify.sequence)."""
    if is_interactive():
        sys.stdout.write("\a" + note)
        sys.stdout.flush()


def _cols(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def _width(s: str) -> int:
    return sum(map(_cols, SGR.sub("", s) if "\x1b" in s else s))


def _cut(s: str, width: int) -> str:
    """The longest start of `s` that fits in `width` columns; colour codes take none, and a cut one is ended."""
    used, i = 0, 0
    while i < len(s):
        if s[i] == "\x1b" and (code := SGR.match(s, i)):
            i = code.end()
            continue
        used += _cols(s[i])
        if used > width:
            return s[:i] + ("\x1b[0m" if "\x1b" in s[:i] else "")
        i += 1
    return s


OPENS, CLOSES = "（《「『“‘〈【", "，。、；：？！）》」』”’〉】…"  # no row ends with the first, none starts with the second


def _break(s: str, room: int) -> int:
    """Where `s` breaks to fit `room` columns: after its last character there that has a Chinese character on one
    side (never inside a word of letters), not before closing punctuation or after an opening bracket; 0 for nowhere."""
    used, at, i = 0, 0, 0
    while i < len(s):
        if s[i] == "\x1b" and (code := SGR.match(s, i)):
            i = code.end()
            continue
        used += _cols(s[i])
        if used > room:
            break
        i += 1
        if i < len(s) and 2 in (_cols(s[i - 1]), _cols(s[i])) and s[i] not in CLOSES and s[i - 1] not in OPENS:
            at = i
    return at


def wrap(text: str, width: int, indent: str = "", keep: str | Sequence[str] = "") -> list[str]:
    """`text` in lines of at most `width` columns, each starting with `indent`, broken at spaces and between Chinese
    characters (`_break`); only a word wider than a line with no such place is cut anywhere, never inside an escaped
    character (printable's \\x1b) that fits a line. `keep` (a command to type, a device ID; one or several) is a
    word of its own, even right between Chinese characters; one wider than a line is wrapped at its spaces. Spaces
    stay as written inside a line and at the start of the first; a break drops the spaces it falls on."""
    width = max(width, _width(indent) + 2)
    glue, start = "\x00", BREAK  # a space inside the command (one column, as the space); a break with no space
    for k in [keep] if isinstance(keep, str) else keep:
        if k and _width(k) <= width - _width(indent):
            text = text.replace(k, start + k.replace(" ", glue) + start)
    lines: list[str] = []
    line, gap = indent, 0  # gap: the spaces written before the next part
    for i, word in enumerate(text.split(" ")):
        gap += i > 0
        for part in word.split(start):
            if not part:
                continue
            lead = line + " " * gap if line != indent or not lines else line
            joined, gap_was, gap = lead + part, gap, 0
            if _width(joined) <= width:
                line = joined
                continue
            soft = start not in word  # a kept command or a path's part is never broken between its characters
            hugs = part[0] in CLOSES + ")" or line[-1:] in OPENS + "("  # ") @": the row's last word comes down with it
            head, _, last = line.rpartition(" ")
            both = f"{indent}{last}{' ' * gap_was}{part}"
            if hugs and " " in line[len(indent):].strip() and _width(both) <= width:
                lines.append(head.rstrip(" "))
                line = both
            elif line != indent and soft and (at := _break(part, width - _width(lead))):
                lines.append(lead + part[:at])
                line = indent + part[at:]
            elif line != indent:
                lines.append(line)
                line = indent + part
            else:
                line = joined
            while _width(line) > width:
                if soft and (at := _break(line[len(indent):], width - _width(indent))):
                    lines.append(line[:len(indent) + at])
                    line = indent + line[len(indent) + at:]
                    continue
                head = _cut(line, width)
                cut = len(head.removesuffix("\x1b[0m"))  # where line is cut, without the reset _cut adds after a colour
                for e in messages.ESCAPED.finditer(line, len(indent) + 1):  # one starting the row is wider than it
                    if e.start() < cut < e.end():
                        cut = e.start()
                        head = _cut(line, _width(line[:cut]))  # line up to the escape, a cut colour ended
                lines.append(head)
                line = indent + line[cut:]
    return [part.replace(glue, " ") for part in [*lines, line]]


def pad(s: str, width: int) -> str:
    """`s` with spaces up to `width` columns (CJK counts 2), for aligned columns."""
    return s + " " * max(0, width - _width(s))


def middle(path: str, width: int) -> str:
    """`path` in `width` columns: its first part, "…", then as much of its end as fits from a folder boundary, so
    folders that start alike stay apart ("/home/…/tmp/x/HarmonifyProjects"); the end cut when even that can't fit."""
    if _width(path) <= width:
        return path
    sep = "\\" if "\\" in path else "/"
    head = path[:path.find(sep, 1) + 1] if sep in path[1:] else ""
    room = width - _width(head) - 1
    if not head or room < 4:
        return _cut(path, width - 1) + "…"
    tail = _tail(path[len(head):], room)
    return head + "…" + (tail[tail.find(sep):] if sep in tail else tail)


def _tail(s: str, width: int) -> str:
    """The longest end of `s` that fits in `width` columns."""
    return _cut(s[::-1], width)[::-1]


def _screen() -> tuple[int, int]:
    """The window's columns (one spare: writing the last one wraps on some) and rows; under the live screen, what a
    question has of them."""
    size = shutil.get_terminal_size()
    if under is not None:
        return max(size.columns - 1 - EDGE, 10), max(under.rows(size.lines), 4)
    return max(size.columns - 1, 10), max(size.lines, 4)


def _clock(seconds: float) -> str:
    s = math.ceil(seconds)
    return f"{s // 60}:{s % 60:02d}"


def _countdown(answer: str, left: float | None) -> str:
    return "" if left is None else "   " + t("term.countdown", answer=answer, time=_clock(left))


class _Lines:
    """The redrawn part of a question, under the prompt (canvas.py: an inline app), the cursor at (row, col); its
    last lines stay printed when it closes. Under the live screen, the whole window: the screen's top, the lines on
    the edge, the footer (Under)."""

    def __init__(self) -> None:
        self.last: list[str] = []

    def draw(self, lines: list[str], row: int | None = None, col: int | None = None, kept: int = 0) -> None:
        """`kept`: the first lines are printed for good, left above and never redrawn."""
        from harmonify.terminal import canvas

        row = len(lines) - 1 if row is None else row
        if under is not None:  # the whole window, drawn again: its size or the question's may have changed
            shift = EDGE if INDENT.match(lines[row]) else 3  # the columns the edge moves the cursor's row by
            lines, row = under.compose(lines, row)
            canvas.show(lines, row, None if col is None else col + shift, where="window")
            return
        if kept:
            canvas.close()
            _write("\n".join(lines[:kept]) + "\n")
            lines, row = lines[kept:], row - kept
        self.last = lines
        canvas.show(lines, row, col, where="prompt")

    def close(self, keep: bool = True) -> None:
        """The redrawn lines end, their last state printed in their place for good unless not `keep`."""
        from harmonify.terminal import canvas

        if under is None:
            canvas.close(self.last if keep else ())


def _write(out: str) -> None:
    try:
        sys.stdout.write(out)
        sys.stdout.flush()
    except OSError as e:
        if e.errno == errno.EIO:  # the window was closed: the same as the key reader's EOF
            raise EOFError from e
        raise


class _Screen:
    """A framed question's screen: the window cleared, then its lines from the top (canvas.py: an inline app), drawn
    again when they changed, the cursor at (row, col). It ends with its question, its last lines left printed: what
    is printed or started next (a note, a download's progress, the AI tool's sign-in) has the terminal."""

    def __init__(self) -> None:
        self.shown: tuple[list[str], int | None, int | None] | None = None
        self.window: os.terminal_size | None = None  # at the last draw: a taller one shows more of the same lines

    def draw(self, lines: list[str], row: int | None = None, col: int | None = None) -> None:
        from harmonify.terminal import canvas

        if (self.shown, self.window) != ((lines, row, col), window := shutil.get_terminal_size()):
            self.shown, self.window = (lines, row, col), window
            over = max(len(lines) - shutil.get_terminal_size().lines, 0)  # taller than the window (its ? text open):
            canvas.show(lines[over:], row and max(row - over, 0), col, where="top")  # its end, as a terminal scrolls to

    def close(self) -> None:
        from harmonify.terminal import canvas

        canvas.close([line for line in self.shown[0] if not line.startswith(GONE)] if self.shown else ())


@contextlib.contextmanager
def framed(header: str, esc: str, *, grey: bool = False, steps: Steps | None = None) -> Iterator[None]:
    """Questions asked inside draw as screens under `header`; `esc` is the footer's Esc words ("" = Esc does nothing
    here). `grey`: the footer drawn grey (config's screens; setup's stay as they are). `steps`: drawn beside the
    questions in a window that holds it (`Steps`), instead of `header`. A nested frame replaces the
    outer one until it closes. Notes still kept when the last frame closes print."""
    global _frame
    outer, _frame = _frame, (header, esc, grey, steps)
    try:
        yield
    finally:
        _frame = outer
        if outer is None:
            flush_notes()


def note(text: str, *, err: bool = False, wrap: bool = True, keep: Sequence[str] = ()) -> None:
    """Outside a frame printed now (to stderr with `err`); inside, kept and drawn under the next screen's header.
    `wrap=False` (a command to copy): its lines drawn as they are, never broken and never cut for room, so a copy
    gives back the exact text; the terminal wraps a long one. `keep`: parts of a wrapped note never broken across
    rows (a command to type, a device ID); a line's leading spaces indent all its rows."""
    if _frame is None:
        print(text, file=sys.stderr if err else sys.stdout, flush=True)
    else:
        _notes.append((text, err, wrap, tuple(keep)))


def _take_notes() -> list[Note]:
    kept = _notes[:]
    _notes.clear()
    return kept


def flush_notes() -> None:
    """Prints and forgets the kept notes, wrapped to the window as a screen draws them (a `wrap=False` one as it is)."""
    for text, err, wrapped, keep in _take_notes():
        if wrapped and is_interactive():
            text = "\n".join(_rows(text, _screen()[0], keep))
        print(text, file=sys.stderr if err else sys.stdout, flush=True)


def _rows(text: str, width: int, keep: Sequence[str] = ()) -> list[str]:
    """`text` wrapped, `keep` never broken; the wrapped rest of a POINT line, a numbered step or an indented line
    goes on under its text."""
    rows = []
    for part in text.split("\n"):
        if POINT.match(part):
            hung = wrap(part[4:], width, "    ", keep)
            rows += [part[:4] + hung[0][4:], *hung[1:]]
        elif n := NUMBERED.match(part):
            hung = wrap(part[n.end():], width, " " * n.end(), keep)
            rows += [part[:n.end()] + hung[0][n.end():], *hung[1:]]
        else:  # a line written further in (a fix under its problem) stays that far in on all its rows
            rows += wrap(part.lstrip(" "), width, part[:len(part) - len(part.lstrip(" "))], keep)
    return rows


def _warning(text: str, width: int, lead: str = "", keep: Sequence[str] = ()) -> list[str]:
    """`text`, which starts with WARNING, after `lead`: its `!` yellow, its other rows under its text, a path broken
    only after a separator."""
    from harmonify.terminal import blocks  # it imports this module

    rows = wrap(blocks._breaks(text[len(WARNING):], keep), width, lead + " " * len(WARNING), keep)
    return [lead + paint("!", "yellow") + rows[0][len(lead) + 1:], *rows[1:]]


def _note_rows(text: str, width: int, keep: Sequence[str]) -> list[str]:
    """A wrapped note's rows: `keep` never broken, a line's leading spaces (a fix under its finding) on all its rows,
    an indented point (`  · `, or an item under one further in) hung under its text as in `_rows`."""
    rows = []
    for part in text.split("\n"):
        body = part.lstrip(" ")
        lead = part[:len(part) - len(body)]
        if body.startswith(WARNING):
            rows += _warning(body, width, lead, keep)
            continue
        mark = body[:2] if lead and POINT.match("  " + body[:2]) else ""
        hung = wrap(body[len(mark):], width, lead + " " * len(mark), keep)
        rows += [lead + mark + hung[0][len(lead) + len(mark):], *hung[1:]]
    return rows


def _indented(text: str, width: int) -> list[str]:
    """`text` wrapped 2 columns in, all its rows (a question block's)."""
    return _note_rows("\n".join(f"  {line}" for line in text.split("\n")), width, ())


def _keys_rows(parts: Sequence[str], width: int, sep: str = "  ·  ") -> list[str]:
    """A keys line's parts joined by `sep`, broken only between parts (a part wider than a line is wrapped)."""
    rows: list[str] = []
    for part in parts:
        if rows and _width(joined := f"{rows[-1]}{sep}{part}") <= width:
            rows[-1] = joined
        else:
            rows += _rows(part, width)
    return rows


def _esc_words(esc_cancels: bool, esc: str | None = None) -> str:
    """The footer's Esc words for a framed question; "" when Esc does nothing there."""
    if not esc_cancels or _frame is None:
        return ""
    return _frame[1] if esc is None else esc


def _links(link: str | tuple[str, ...]) -> tuple[str, ...]:
    """One link or several, as a tuple ("" stays one empty link)."""
    return (link,) if isinstance(link, str) else link


def _steps() -> Steps | None:
    """The innermost frame's steps, when the window holds their two panes."""
    width, height = _screen()
    return _frame[3] if _frame is not None and _fit < 2 and width >= PANES[0] and height >= PANES[1] else None


def _panes() -> tuple[int, int]:
    """A steps frame's left pane and the gap after it, in columns."""
    width = _screen()[0]
    return min(max(width // 3, 28), 40), 4 if width < 100 else 6


def _room() -> int:
    """The columns a framed screen's own rows may use: the window, or the pane beside the steps."""
    return _screen()[0] - sum(_panes()) if _steps() is not None else _screen()[0]


def _title_row(page: str, place: str, width: int) -> str:
    """A page's top line: harmonify in bold, the page's name on its chip, `place` at the right end."""
    left = f"{paint('harmonify', 'bold')}  " + (f"\x1b[7m {page} \x1b[0m" if _coloured() else page)
    place = middle(place, max(width - _width(left) - 2, 0)) if _width(place) > 4 else place  # a long folder: its ends
    return left + " " * max(width - _width(left) - _width(place), 1) + paint(place, "grey")


def _key_rows(parts: Sequence[str], width: int) -> list[str]:
    """A page's key line: the parts four columns apart, each key's name bold and the words grey."""
    return ["".join(paint(part, "bold" if i % 2 else "grey") for i, part in enumerate(KEY.split(row)) if part)
            for row in _keys_rows(parts, width, "    ")]


def _top_rows(steps: Steps, width: int) -> list[str]:
    """The top line, then one piece of line per step (done green, the one asked now cyan, the rest grey) over the count."""
    head, n = _title_row(steps.page, steps.place, width), max(len(steps.rows), 1)
    if not (steps.done or steps.left):
        return [head, ""]
    ends = [round(i * (width + 1) / n) for i in range(n + 1)]
    colours: dict[str, Colour] = {"done": "green", "now": "cyan", "todo": "grey", "skipped": "grey", "other": "grey"}
    bar = " ".join(paint("─" * max(ends[i + 1] - ends[i] - 1, 0), colours[state])
                   for i, (state, _, _) in enumerate(steps.rows))
    return [head, *([] if _fit else [""]), bar, paint(steps.done, "green") + (f"  ·  {steps.left}" if steps.left else ""), ""]


def _step_rows(steps: Steps, width: int, rows: int | None = None) -> list[str]:
    """The steps under their title: a done step's answer at its row's right end, or whole on the rows under it when
    it is too long for that (never cut: the summary leaves its answers to these rows). `rows`: at most that many
    of them, around the one asked now."""
    out: list[str] = []
    at = 0
    for state, name, answer in steps.rows:
        name = _cut(name, width - 2)
        if state == "now":
            at = len(out)
        if state == "other":  # its value beside it when there is room, in grey as its name
            fits = answer and _width(answer) <= width - 2 - _width(name) - 2
            out.append(paint(f"  {name}" + (" " * (width - 2 - _width(name) - _width(answer)) + answer if fits else ""), "grey"))
            continue
        if state != "done":
            out.append(f"{paint('●', 'cyan')} {paint(name, 'bold')}" if state == "now" else
                       paint(f"{'–' if state == 'skipped' else '○'} {name}", "grey"))
            continue
        answer = m[1] if (m := ASIDE.fullmatch(answer)) else answer
        beside = _width(answer) <= width - 2 - _width(name) - 2
        out.append(f"{paint('✓', 'green')} {name}" + (" " * (width - 2 - _width(name) - _width(answer))
                                                    + paint(answer, "grey") if answer and beside else ""))
        out += [] if beside else [paint(row, "grey") for row in wrap(answer, width, "  ")]
    if rows is not None:
        first = max(0, min(at - rows // 2, len(out) - rows))
        out = out[first:first + max(rows, 1)]
    return [f"{paint(steps.title, 'bold')}  {paint(str(len(steps.rows)), 'grey')}", "", *out]


def _choices(items: Sequence[str], plain: int, sel: int | None, disabled: Collection[int], mark: str,
             width: int) -> list[str]:
    """A steps frame's choices, every one whole (a long one over several rows: two folders must not be cut to the
    same text): the number, the choice, the words of its closing brackets in grey under it (the first `plain`
    items only: a "more" item keeps its brackets), the selected one on a bar (">" says it without colour). A
    blank row between choices when one of them has a second row."""
    split = [(m[1], m[2]) if i < plain and (m := ASIDE.fullmatch(item)) else (item, "") for i, item in enumerate(items)]
    out: list[str] = []
    for i, (name, aside) in enumerate(split):
        number = f"{i + 1}  "
        for j, row in enumerate(wrap(name + (mark if i in disabled else ""), max(width - 2 - len(number), 1))):
            lead = number if j == 0 else " " * len(number)
            if i in disabled:
                out.append(paint(f" {lead}{row}", "grey"))
            elif i == sel:
                out.append(f"\x1b[7m{pad(f' {lead}{row} ', min(CHOICE, width))}\x1b[0m" if _coloured() else
                           f"{'>' if j == 0 else ' '}{lead}{row}")
            else:
                out.append(f" {paint(lead, 'grey')}{row}")
        out += [paint(row, "grey") for row in wrap(aside, width, " " * (1 + len(number)))] if aside else []
        if any(more for _, more in split) and i < len(split) - 1:
            out.append("")
    return out


def _framed_rows(question: str, body: Callable[[int | None], tuple[list[str], int | None]], *,
                 notes: Sequence[Note], why: Sequence[str] = (), link: str | tuple[str, ...] = "", more: str = "",
                 expanded: bool = False, keys_hint: str = "", box: str | None = None, esc: str = "",
                 extra: Sequence[str] = (), opened: str = "", below: Sequence[str] = (),
                 hint: str = "") -> tuple[list[str], int | None, int | None]:
    """A framed screen: header, notes, why lines and the link, the question and its `?` text, the body (`body(rows
    it may use)` gives its rows and the one to park the cursor on), `extra` and `opened` lines, `below` lines
    (grey), the footer (`hint` last on it); blocks apart by a blank line. `box`: the typed text when there is a box
    (? and O work only while it is empty). Too tall: the notes, then the header, then ordinary why lines go, then the
    body gets what is left. A why block of more than 2 lines, the expanded `?` text or an unwrapped note is never cut:
    that screen may scroll. With the frame's steps (`_steps`) those blocks are the right pane and the steps the left;
    under both go the unwrapped notes and a link too long for the pane (whole: a broken address can't be copied or
    clicked), then the key line. Nothing is dropped there: a screen too tall beside the steps is drawn without its
    blank rows, and if still too tall as a plain frame (`_fit`)."""
    global _fit
    assert _frame is not None
    steps = _steps()
    full, height = _screen()
    width = _room()
    empty = not box
    link_rows: list[str] = []
    if web := [x for x in _links(link) if x.startswith(("http://", "https://"))]:
        press = t("term.press_o" if len(web) == 1 else "term.press_o.both")
        link_rows = [row for x in web for row in _rows(x, width)] + (_rows(press, width) if empty else [])
    elif any(_links(link)) and empty:
        link_rows = _rows(t("term.press_o.devmgmt"), width)
    header = [paint(row, "bold") for row in _rows(steps.now, width)] if steps else _rows(_frame[0], width)
    noted = [(NOTE + row, not wrapped) for text, _, wrapped, keep in notes
             for row in (_note_rows(text, width, keep) if wrapped else text.split("\n"))]
    kept = [row for row, unwrapped in noted if unwrapped]
    note_rows = [row for row, unwrapped in noted if not (steps and unwrapped)]
    whole = kept if steps else []  # a steps frame's unwrapped notes: under both panes, the window's width theirs
    if steps:
        kept = []
        if any(_width(x) > width for x in web):  # split only by a window narrower than it, as a plain frame's
            whole, link_rows = [*whole, *(row for x in web for row in _rows(x, full)), *(_rows(press, full) if empty else [])], []
    soft = sum(max(1, math.ceil(_width(row) / full)) - 1 for row in kept or whole)  # the terminal's wrapping
    why_rows = [row for line in why for row in _rows(line, width)]
    asked_rows = (_rows(question, width) if question else []) + (_rows(more, width) if expanded and more else [])
    tail = [row for line in (*extra, opened) if line for row in _rows(line, width)]
    footer = [part for part in (keys_hint, t("term.more") if more and empty else "", esc, hint) if part]
    if steps:
        foot = _key_rows(footer, full)
    else:
        foot = [paint(row, "grey") if _frame[2] else row for row in _keys_rows(footer, width)]
    below_rows = [row for line in below for row in (_warning(line, width) if line.startswith(WARNING) else
                                                   [paint(r, "grey") for r in _rows(line, width)])]
    top = _top_rows(steps, full) if steps else []
    outside = len(top) + (len(whole) + 1 if whole else 0) + (len(foot) + 1 - _fit if steps and foot else 0)

    def blocks(body_rows: list[str]) -> list[tuple[list[str], bool]]:
        return [(b, i == 4) for i, b in enumerate((header, note_rows, why_rows + link_rows, asked_rows,
                                                   body_rows + tail, below_rows, [] if steps else foot)) if b]

    def size(body_rows: list[str]) -> int:
        shown = blocks(body_rows)
        return sum(len(b) for b, _ in shown) + max(0, len(shown) - 1) + soft

    room = None
    budget = height - 1 - outside  # the newline after the answer must not scroll a full screen
    if not expanded and len(why) <= 2:
        full_body = body(None)[0]
        while not steps and size(full_body) > budget and (len(note_rows) > len(kept) or header or why_rows):
            if len(note_rows) > len(kept):
                note_rows = kept
            elif header:
                header = []
            else:
                why_rows.pop()
        room = max(1, budget - size([]) - (0 if tail else 1))  # without rows the body block had no blank line
    body_rows, park = body(room)
    lines: list[str] = []
    row = None
    for block, is_body in blocks(body_rows):
        if lines:
            lines.append("")
        if is_body and park is not None:
            row = len(lines) + park
        lines.extend(block)
    if not steps:
        return lines, row, None if row is None else _width(lines[row])
    if len(lines) > budget - soft:
        _fit += 1
        try:
            return _framed_rows(question, body, notes=notes, why=why, link=link, more=more, expanded=expanded,
                                keys_hint=keys_hint, box=box, esc=esc, extra=extra, opened=opened, below=below, hint=hint)
        finally:
            _fit -= 1
    left_width, gap = _panes()
    left = _step_rows(steps, left_width, budget - soft - 2)
    col = None if row is None else left_width + gap + _width(lines[row])
    rows = max(len(left), len(lines))
    panes = [(pad(a, left_width) + " " * gap + b).rstrip(" ")
             for a, b in zip(left + [""] * (rows - len(left)), lines + [""] * (rows - len(lines)))]
    fill = [GONE] * max(budget - soft - rows, 0) if foot else []
    return ([*top, *panes, *(["", *whole] if whole else []), *fill,
             *([*([] if _fit else [GONE]), *(GONE + f for f in foot)] if foot else [])],
            None if row is None else len(top) + row, col)


def page(lines: Sequence[str], *, keep_notes: bool = False, keep: Sequence[str] = (),
         beside: Sequence[str] | None = None) -> None:
    """A framed screen with no question: header, notes, `lines`. Outside a frame `lines` print. `keep_notes`: the
    kept notes aren't drawn here but stay for the next screen (a passing "checking" page). `keep`: parts never
    broken across rows (a command to type). `beside`: the lines instead when the screen is drawn beside the
    frame's steps (without what the steps already say; nothing kept whole in the narrower pane)."""
    if _frame is None:
        for line in lines:
            print(line, flush=True)
        return

    def body(room: int | None) -> tuple[list[str], None]:  # chosen here: a page too tall beside the steps is plain
        steps = _steps()  # `beside` only when every step is on the screen: its answers are read there
        listed = steps is not None and \
            len(_step_rows(steps, _panes()[0])) < _screen()[1] - len(_top_rows(steps, _screen()[0]))
        said, whole = (beside, ()) if beside is not None and listed else (lines, keep)
        return [row for line in said for row in _rows(line, _room(), whole)], None

    shown = _framed_rows("", body, notes=[] if keep_notes else _take_notes())[0]
    _write(CLEAR + "\r\n".join(shown) + "\r\n")


def go_on() -> None:
    """`term.go_on` below whatever is on the terminal (no clear), then waits for Enter or Esc: for a child's output
    the next screen would wipe."""
    if not is_interactive():
        return
    fd, lines = sys.stdin.fileno(), _Lines()
    with keys.cbreak(fd):
        try:
            lines.draw(["", t("term.go_on")])
            while keys.read_key(fd, None) not in ("enter", "esc"):
                pass
        finally:
            lines.close()


def open_link(target: str) -> str | None:
    """The `O` key: the one place harmonify opens anything. A web link in the browser (not on Linux without a
    display: a console browser would take this terminal), a folder or file that is there in the system's own
    viewer (a report in the browser), anything else a Windows program path. The line to show when nothing opened,
    else None."""
    web = target.startswith(("http://", "https://"))
    there = not web and os.path.exists(target)
    try:
        if there and sys.platform != "win32":
            headless = sys.platform.startswith("linux") and not (os.environ.get("DISPLAY")
                                                                 or os.environ.get("WAYLAND_DISPLAY"))
            opener = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
            if opener and not headless:  # its own session and no output: it must not draw on, or die with, this screen
                started = subprocess.Popen([opener, target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
                with contextlib.suppress(subprocess.TimeoutExpired):  # still at it after a moment: it opened something
                    if started.wait(OPENED):
                        return t("term.no_open", path=short_path(target))
                return None
            return t("term.no_open", path=short_path(target))
        if web:
            if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY")
                                                         or os.environ.get("WAYLAND_DISPLAY")):
                return t("term.no_browser")
            if webbrowser.open(target):
                return None
        elif sys.platform == "win32":
            os.startfile(target)  # type: ignore[attr-defined]
            return None
    except (OSError, webbrowser.Error):
        pass
    return t("term.no_open", path=short_path(target)) if there else t("term.no_browser" if web else "term.no_devmgmt")


def roomy() -> bool:
    """A terminal whose window holds a two-pane page (`browse`, a steps frame)."""
    return is_interactive() and _screen()[0] >= PANES[0] and _screen()[1] >= PANES[1]


def browse(page: str, place: str, summary: Callable[[], Sequence[str]], title: str,
           listed: Callable[[], Sequence[tuple[str, str]]], detail: Callable[[int, int], Sequence[str]], *,
           sel: int = 0, hint: Sequence[str] = (), more: str = "", leave: str = "",
           on: Mapping[str, tuple[str, Callable[[int], str | None]]] | None = None) -> int:
    """A page to look around in, in two panes: `listed()`'s rows (each its text, its mark first, and what stands at
    its right end when there is room; a text too long keeps its start and its end) under `title` with a cursor on the
    left, `detail(row, columns)` of the one under the cursor on the right; over both the top line (`page`, `place`)
    and `summary()` (its parts, on as many rows as they need). All three are asked again every FRESH seconds: a page
    left open beside a run doesn't go stale. Returns the cursor's row: nothing of the page stays printed, so the
    caller prints what the customer may want to keep or copy. ↑↓ move, Esc or q leaves (`leave` says so), PgDn
    (named by `more`) shows the rest of a detail taller than its pane, a key of `on` (a letter, either case; with its
    words for the key line) calls its function with the cursor's row, and the line it gives shows over the key line.
    Enter does nothing: a page that only shows."""
    from harmonify.terminal import canvas

    on = on or {}
    at, said, step = 0, "", 1  # the detail's first row shown; what the last key said; the rows PgDn moves by
    cache: dict[tuple[int, int], list[str]] = {}
    rows: Sequence[tuple[str, str]] = ()
    counts: Sequence[str] = ()
    read = -FRESH
    pasting = False  # the key before this one had more input behind it

    def render(left: float | None) -> tuple[list[str], int | None, int | None]:
        nonlocal at, step, rows, counts, read
        if time.monotonic() - read >= FRESH:
            rows, counts, read = listed(), summary(), time.monotonic()
            cache.clear()
        full, height = _screen()
        left_width, gap = _panes()
        width = full - left_width - gap
        if (sel, width) not in cache:
            cache[sel, width] = list(detail(sel, width))
        shown = cache[sel, width]
        keys_now = [words for words, _ in on.values()]
        top = [_title_row(page, place, full), "", *_keys_rows(counts, full), ""]
        tail = [row for row in _rows(said, full)] if said else []
        for tall in (False, True):  # the key line names PgDn for a tall detail, which may take it a row more
            foot = _key_rows([*hint, *keys_now, *([more] if tall else []), *([leave] if leave else [])], full)
            room = max(height - 1 - len(top) - 1 - len(foot) - (len(tail) + 1 if tail else 0), 3)
            if len(shown) <= room:
                break
        step = max(room - 1, 1)  # the row "…" stands for comes first on the next page: none is skipped
        at = min(at, max(len(shown) - room, 0))
        right = [*shown[at:at + room - 1], paint("…", "grey")] if at + room < len(shown) else shown[at:at + room]
        first = max(0, min(sel - (room - 2) // 2, len(rows) - (room - 2)))
        left_rows = [f"{paint(title, 'bold')}  {paint(str(len(rows)), 'grey')}", ""]
        for i, (text, end) in list(enumerate(rows))[first:first + max(room - 2, 1)]:
            end = end if _width(text) + _width(end) + 3 <= left_width else ""
            if _width(text) > left_width - 2:  # two runs of one app differ at their names' end: both ends stay
                text = _cut(text, left_width - 3 - ENDS) + "…" + _tail(SGR.sub("", text), ENDS)
            spaces = " " * (left_width - 1 - _width(text) - _width(end))
            plain = SGR.sub("", text)
            left_rows.append(f"\x1b[7m {plain}{spaces}{end}\x1b[0m" if i == sel and _coloured() else
                             f"{'>' if i == sel else ' '}{text}{spaces}{paint(end, 'grey')}")
        count = max(len(left_rows), len(right))
        panes = [(pad(a, left_width) + " " * gap + b).rstrip(" ")
                 for a, b in zip(left_rows + [""] * (count - len(left_rows)), right + [""] * (count - len(right)))]
        fill = [""] * max(room - count, 0)
        return [GONE + row for row in (*top, *panes, *fill, *(["", *tail] if tail else []), "", *foot)], None, None

    def on_key(key: str) -> object:
        nonlocal sel, at, said, pasting
        alone, pasting = _alone() and not pasting, not _alone()  # a paste's last character has nothing after it either
        if key in ("esc", "q", "Q"):
            return None
        said = ""
        if key in ("up", "down") and rows:
            sel, at = (sel + (1 if key == "down" else -1)) % len(rows), 0
        elif key in ("pagedown", " "):
            at += step
        elif key == "pageup":
            at = max(at - step, 0)
        elif key.lower() in on and alone:  # typed alone: a paste holding the letter opens nothing
            said = on[key.lower()][1](sel) or ""
        return _NONE

    canvas.more, canvas.pastes = True, False  # PgUp and PgDn are keys here, and a paste is nothing: its o opens nothing
    try:
        with framed("", ""):
            _ask(render, on_key, None, lambda: None)
    finally:
        canvas.more, canvas.pastes = False, True
    return sel


def short_path(p: str | os.PathLike[str]) -> str:
    """A path for a sentence: under the home folder as ~/... (Linux, macOS); on Windows the Downloads known folder
    (OneDrive moves it) or the profile, by the names File Explorer gives them. Anything else unchanged."""
    from harmonify.system import host

    path = Path(p)
    if sys.platform == "win32":
        places, sep = ((host.downloads_dir(), t("term.downloads")), (Path.home(), t("term.profile"))), "\\"
    else:
        places, sep = ((Path.home(), "~"),), "/"
    for base, name in places:
        try:
            rest = path.relative_to(base)
        except ValueError:
            continue
        return name + "".join(sep + part for part in rest.parts)
    return os.fspath(p)


def _ask(render: Callable[[float | None], tuple[list[str], int | None, int | None] | Drawn],
         on_key: Callable[[str], object], timeout: float | None, on_timeout: Callable[[], object],
         hook: Callable[[str], object] | None = None) -> object:
    """Draws `render(seconds left)` (a 4th item: how many first rows are printed for good, `_Lines.draw`), feeds keys
    to `on_key` until it returns an answer (anything but _NONE), or gives `on_timeout()` at the deadline. Redraws once a
    second while a countdown runs. The terminal is restored on every exit, Ctrl+C included. "ctrl-c" and "ctrl-z" (keys
    only while the live screen has the signal keys off) go to `hook`, so Ctrl+C twice still stops a migration during a
    question."""
    fd = sys.stdin.fileno()
    if asked is not None:
        asked()
    lines: _Lines | _Screen = _Screen() if _frame is not None else _Lines()
    with keys.cbreak(fd, signals=hook is None):  # a hook: asked under the live screen, whose signal keys stay off
        # counted from here: a command's first question loads Textual above, and that is not the customer's time
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            while True:
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    answer = on_timeout()
                    break
                lines.draw(*render(left))
                tick = RESIZED if isinstance(lines, _Screen) else None  # a screen is drawn again for a new window size
                key = keys.read_key(fd, tick if left is None else left - math.ceil(left) + 1)  # to the next tick
                if key in ("ctrl-c", "ctrl-z"):
                    if hook is not None:
                        hook(key)
                elif key is not None and (answer := on_key(key)) is not _NONE:
                    break
            lines.draw(*render(None))  # the answered state, no countdown
        finally:
            lines.close()
    return answer


def _done(label: str, value: str, width: int) -> list[str]:
    """A ✓ line: the green mark, `label` padded to DONE_PAD, `value` grey (its other rows under its start)."""
    lead = "✓ " + pad(label, DONE_PAD - 2) + "  "
    indent = " " * _width(lead)
    rows = wrap(value, width, indent)
    return [(paint("✓", "green") + lead[1:] if i == 0 else indent) + paint(row[len(indent):], "grey")
            for i, row in enumerate(rows)]


class _Watched:
    """A stream that notes whether anything was written to it (`working`)."""

    def __init__(self, stream: TextIO) -> None:
        self.stream, self.wrote = stream, False

    def write(self, text: str) -> int:
        self.wrote = self.wrote or bool(text)
        return self.stream.write(text)

    def __getattr__(self, name: str) -> object:
        return getattr(self.stream, name)


SPIN, SPIN_PLAIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", "|/-\\"  # a step under way's turning mark; the plain one where braille can't show
# harmonify's working mark: six pieces cross from the original to the HarmonyOS side, 16 frames of
# 3 cells; U+2800 is a blank cell, never a space, so its width never changes
WORKING = "⠿⠀⠀⠷⠁⠀⠷⠀⠁⠧⠂⠁⠧⠀⠃⠇⠄⠃⠇⠀⠇⠆⠁⠇⠆⠈⠇⠄⠊⠇⠄⠘⠇⠀⠜⠇⠀⠸⠇⠀⠸⠇⠀⠸⠇⠿⠀⠀"


def turning(n: int) -> str:
    """Frame `n` of the working mark; |/-\\ where braille can't show."""
    if not keys.tty.braille():
        return SPIN_PLAIN[n % len(SPIN_PLAIN)]
    k = n % (len(WORKING) // 3)
    return WORKING[3 * k:3 * k + 3]


@contextlib.contextmanager
def working(text: str, clock: bool = False) -> Iterator[None]:
    """`text`, a step under way ("Checking this computer…"), on its own line while the block runs; in a terminal it is
    erased after the block when nothing else was printed meanwhile, so the ✓ line printed next takes its place. Not
    a terminal, or something said in between (a question, a warning): it stays, as a plain line. `clock`: a step
    that takes a while (an AI session): in a terminal a line under it turns and counts the seconds, so the screen
    never looks stuck; it goes with the step."""
    print(text, flush=True)
    if not is_interactive():
        yield
        return
    out, err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = watched = _Watched(out), _Watched(err)  # type: ignore[assignment]
    stop, ticker = threading.Event(), None
    if clock:
        marks = SPIN if keys.tty.braille() else SPIN_PLAIN

        def tick() -> None:
            t0, k = time.monotonic(), 0
            while not stop.wait(0.2 if k else 0) and not any(w.wrote for w in watched):  # said in between: still
                out.write(f"\r\x1b[K  {marks[k % len(marks)]} {t('working.seconds', n=int(time.monotonic() - t0))}")
                out.flush()
                k += 1
            out.write("\r\x1b[K")  # its line empty again: the step's rows below are erased or kept as they are
            out.flush()

        ticker = threading.Thread(target=tick, daemon=True, name="working")
        ticker.start()
    try:
        yield
    finally:  # after Ctrl+C too: "Stopped." takes the line's place
        if ticker is not None:
            stop.set()
            ticker.join()
        sys.stdout, sys.stderr = out, err
        if not any(w.wrote for w in watched):  # its rows: the window wraps a long one
            cols = max(shutil.get_terminal_size().columns, 1)
            _erase(sum(max(-(-_width(line) // cols), 1) for line in text.split("\n")))


def _erase(rows: int) -> None:
    """Up onto the first of the last `rows` rows printed, cleared to the end: what's printed next takes their place.
    Only for rows the caller knows it printed, with nothing printed since."""
    _write(f"\r\x1b[{rows}A\x1b[J")


def collapse(shown: Sequence[tuple[str, str]], label: str, value: str) -> None:
    """The ✓ lines `shown` ((label, value) each, as `answered` or a question's `done` printed them, the last rows
    printed) replaced by one, `✓ {label}  {value}`. Their rows are counted at the width they were drawn with."""
    width = _screen()[0]
    _erase(sum(len(_done(name, said, width)) for name, said in shown))
    answered(label, value)


def answered(label: str, value: str) -> None:
    """Prints a ✓ line like an answered question's, for a fact harmonify found ("Android project")."""
    from harmonify.terminal import blocks

    print("\n".join(_done(label, value, _screen()[0] if is_interactive() else blocks.UNWRAPPED)), flush=True)


def _static(*texts: str) -> None:
    """Printed once, above the redrawn lines; the terminal wraps it."""
    for text in texts:
        if text:
            print(text, flush=True)


def _alone() -> bool:
    """A key typed alone, not part of a paste (more input already waiting): only then do `?` and `O` act."""
    return not keys._ready(sys.stdin.fileno(), 0)


def option(i: int, text: str, selected: bool, width: int, grey: bool = False) -> str:
    """The row of choice `i` (0-based) in a question block outside a frame: the selected one on the filled bar (">"
    says it without colour), a `grey` one that can't be chosen."""
    bar = selected and _coloured()
    line = _cut(f"  {'>' if selected and not bar else ' '} {i + 1}  {text}", width)
    at = 6 + len(str(i + 1))  # where the choice's own text starts: its number before it is grey
    return paint(line, "grey") if grey else f"  \x1b[7m{pad(line[2:], min(BAR, width - 2))}\x1b[0m" if bar else \
        line[:4] + paint(line[4:at], "grey") + line[at:]


def menu(title: str, options: Sequence[str], *, default: int | None = 0, disabled: Collection[int] = (),
         esc_cancels: bool = True, timeout: float | None = None, hook: Callable[[str], object] | None = None,
         why: Sequence[str] = (), more: str = "", more_item: str = "", link: str = "",
         esc: str | None = None, below: Sequence[str] = (), warn: Sequence[str] = (), done: str = "",
         unanswered: object = _NONE, hint: str = "", note: str = "", answers: Sequence[str] = (),
         about: Sequence[str] = (), letter: str = "", spread: bool = False) -> int | None:
    """The chosen option's index, or None on Esc (when `esc_cancels`). Arrow keys and Enter, or a number: one digit
    picks at once below 10 options, otherwise digits then Enter. Disabled options show grey and can't be chosen.
    With a timeout, a countdown shows and `default` is chosen at 0 (`unanswered`, when given, is returned instead).
    `default=None`: nothing selected, Enter alone is refused, the first arrow selects the first (down) or last (up)
    option. `?` shows `more`. `esc` replaces the Esc words (in a frame: Esc that goes on). In a frame there is no
    countdown, choosing `more_item` (drawn as the last item, never returned) shows `more` too, `O` opens `link`,
    `below` lines go under the options, then `about[selected]` (a line per option explaining it), `warn` and `note`
    lines go with the why lines, `hint` ends the footer and the `letter` key (either case) answers len(options).
    Outside one the question is a block: the bold `title`, each `warn` as a `·` line (data loss, secrets leaving: never
    hidden behind `?`), `note` as a plain paragraph, the options, the key line (`hint` last on it); with `spread`,
    each option's `about` in grey under it and a blank line between options, while the window holds that; answered,
    it shrinks to one line, `✓ {done}  {answer}` with `done` (the answer as `answers` words it, else the option), else
    `{title} {answer}`. `why` and `link` print above it, and so do, once, the parts the window can't hold: the `?`
    text, then the title, the warnings and the note."""
    allowed = [i for i in range(len(options)) if i not in disabled]
    if default is not None and default not in allowed:
        raise ValueError(f"default {default} isn't a choosable option")
    if timeout is not None and default is None:
        raise ValueError("a question that times out needs a default")
    if not is_interactive():
        raise NotATerminal(_refusal(t("term.need_choice", choices=", ".join(options[i] for i in allowed))),
                           [options[i] for i in allowed])
    inframe = _frame is not None
    items = [*options, more_item] if inframe and more_item else list(options)
    choosable = allowed + ([len(options)] if len(items) > len(options) else [])
    sel, digits, expanded, opened, answer, above = default, "", False, "", _NONE, set()
    notes, esc = (_take_notes(), _esc_words(esc_cancels, esc)) if inframe else \
        ([], (t("term.esc") if esc is None else esc) if esc_cancels else "")
    cancels = bool(esc) if inframe else esc_cancels
    if inframe:
        # the frame wraps to its own width: a warning's own line break goes (Chinese needs no space there)
        timeout, why = None, [*why, *([""] if why and warn else []),
                         *("  · " + w.replace("\n", " " if w.isascii() else "") for w in warn),
                         *([note] if note else [])]
    else:
        _static(*why, link)
    unavailable = "" if _coloured() else " " + t("term.unavailable")  # grey says it when there is colour

    def rows(shown: int, width: int) -> list[str]:
        first = max(0, min((sel or 0) - shown // 2, len(items) - shown))
        lines = []
        for i in range(first, first + shown):
            mark = unavailable if i in disabled else ""
            if inframe:
                line = _cut(f"{'>' if i == sel else ' '} {i + 1}  {items[i]}{mark}", width)
                lines.append(paint(line, "grey") if i in disabled else f"\x1b[7m{line}\x1b[0m" if i == sel else line)
                continue
            lines.append(option(i, f"{items[i]}{mark}", i == sel, width, i in disabled))
        return lines

    def spread_rows(width: int) -> list[str]:
        lines: list[str] = []
        for i, item in enumerate(items):
            said = about[i] if i < len(about) else ""
            lines += [option(i, item + (unavailable if i in disabled else ""), i == sel, width, i in disabled),
                      *(["", *(paint(row, "grey") for row in wrap(said, width, " " * (6 + len(str(i + 1)))))] if said
                        else []), ""]
        return lines[:-1]

    def block(left: float | None, width: int, height: int) -> tuple[list[str], int]:
        """The question outside a frame, and how many of its first rows are printed for good: a redraw taller than the
        window would leave a copy in the scrollback each time. One line once answered."""
        if answer is not _NONE:
            said = "" if answer is None else (answers or options)[answer]  # type: ignore[index]
            return (_done(done, said, width) if done and said else _rows(f"{title} {said}".strip(), width)), 0
        parts = {"title": [paint(row, "bold") for row in _indented(title, width)] if title else [],
                 "warn": [row for w in warn for row in _note_rows("  · " + w.replace("\n", "\n    "), width, ())],
                 "note": _indented(note, width) if note else [],
                 "more": [paint(row, "grey") for row in _indented(more, width)] if expanded and more else []}
        countdown = t("term.countdown_hint", answer=options[default], time=_clock(left)) \
            if left is not None and default is not None else ""
        keys_hint = [t("term.keys.menu") + (f"   {digits}" if digits else ""),
                     t("term.more") if more else "", esc, countdown, hint]
        foot = ["  " + row for row in _key_rows([h for h in keys_hint if h], width - 2)]
        shown = [name for name, part in parts.items() if part and name not in above]

        def room() -> int:  # the rows left for the options beside the shown parts
            return height - 1 - sum(len(parts[name]) + 1 for name in shown) - len(foot) - 2

        if under is not None and "more" in shown and room() < len(items):  # under the live screen, where nothing
            fit = len(parts["more"]) - (len(items) - room())  # is printed above: the ? text ends before the options
            if fit <= 0:
                shown.remove("more")
            else:
                last = parts["more"][fit - 1]
                parts["more"][fit - 1:] = [(_cut(last, width - 1) if _width(last) >= width else last)
                                           + paint("…", "grey")]
        kept = []
        for name, need in (("more", len(items)), ("title", 1), ("warn", 1), ("note", 1)):  # the ? text first
            if name in shown and room() < need:
                shown.remove(name)
                kept.append(name)
        above.update(kept)
        out: list[str] = []
        listed = spread_rows(width) if spread else []
        if not listed or len(listed) > room():  # a window too short for the descriptions: the options alone
            listed = rows(max(1, min(len(items), room())), width)
        for part in [parts[name] for name in kept] + [parts[name] for name in shown] + [listed, foot]:
            out += [""] + part  # a blank line apart, the first from what is above
        return out, sum(len(parts[name]) + 1 for name in kept)

    def render(left: float | None) -> tuple[list[str], int | None, int | None] | Drawn:
        width, height = _screen()
        if inframe:
            keys_hint = t("term.keys.choose" if sel is None else "term.keys.menu") + (f"   {digits}" if digits else "")

            def listed(room: int | None) -> tuple[list[str], None]:
                width = _room()  # asked here: a screen too tall beside the steps is drawn again as a plain frame
                if _steps():  # every choice whole, whatever the room: too tall, the screen is a plain frame
                    return _choices(items, len(options), sel, disabled, unavailable, width), None
                return rows(len(items) if room is None else min(len(items), room), width), None

            return _framed_rows(title, listed,
                                notes=notes, why=why, link=link, more=more, expanded=expanded, keys_hint=keys_hint,
                                esc=esc, opened=opened, hint=hint,
                                below=[*below, *([about[sel]] if sel is not None and sel < len(about) else [])])
        lines, kept = block(left, width, height)
        return lines, None, None, kept

    def pick(n: int) -> object:
        nonlocal sel, expanded, answer
        sel = n
        if n < len(options):
            answer = n
            return n
        expanded = not expanded  # the more item
        return _NONE

    def on_key(key: str) -> object:
        nonlocal sel, digits, expanded, opened, answer
        if key in MORE and more and _alone():
            expanded = not expanded
        elif inframe and key in ("o", "O") and link and _alone():
            opened = open_link(link) or ""
        elif inframe and letter and key.lower() == letter.lower() and _alone():
            answer = len(options)
            return answer
        elif key in ("up", "down"):
            step = 1 if key == "down" else -1
            if sel is None:
                sel = choosable[0 if key == "down" else -1]
            else:
                sel = choosable[(choosable.index(sel) + step) % len(choosable)]
            digits = ""
        elif key == "esc" and cancels:
            answer = None
            return None
        elif key == "backspace":
            digits = digits[:-1]
        elif key.isdigit() and key.isascii():
            digits += key
            if len(items) < 10:
                n, digits = int(digits) - 1, ""
                if n in choosable:
                    return pick(n)
                bell()
        elif key == "enter":
            if digits:
                n, digits = int(digits) - 1, ""
                if n in choosable:
                    return pick(n)
                bell()
            elif sel is None:
                bell()
            else:
                return pick(sel)
        return _NONE

    def on_timeout() -> object:
        nonlocal sel, answer
        sel = answer = default  # the last drawn state shows what was chosen
        return default if unanswered is _NONE else unanswered

    return _ask(render, on_key, timeout, on_timeout, hook)  # type: ignore[return-value]


# a settings() row: its label, its value's lines, its mark when it was changed ("(changed)"; "" = not), its
# description, whether the value is a path, the choices it can be changed to in place (none: Enter gives the row to
# the caller) with the current one's index (-1: none of them), and whether Enter takes the other of two at once
Setting = tuple[str, Sequence[str], str, str, bool, Sequence[str], int, bool]
SETTINGS_WIDE = 96  # the columns a settings() list uses at most: a value stays near its label in a wide window


def settings(page: str, rows: Callable[[], Sequence[Setting]], *, sel: int = 0, search: str = "",
             words: Mapping[str, str], count: Callable[[int, int], str],
             more: Callable[[int], str]) -> tuple[int, int | None, str] | None:
    """Every setting in one list, drawn whole on each change: the page's top line (how many of them show at its
    right end), the search line, each row's label and value (a changed value bold, or with its mark after it where
    there is no colour; a path cut in its middle, another value at its end; a value's further lines under it), the
    selected row's description, the kept notes (what the last change said) and the key line. ↑↓ move; typing
    searches the labels and values and Backspace takes a letter back; Esc clears a search, else closes (None). Enter on a row with choices opens them under it (the current one
    marked; ↑↓, Enter, Esc there), or takes the other one at once for an on/off row; on any other row it gives the
    row; a pasted line break is no Enter. The answer: (the row among all `rows()`, the choice picked or None for a
    row to change on its own screen, the search to open again with). `count(shown, all)` and `more(rows below)` word
    those numbers; `words`: search, type, none and the key line's parts move, change, select, close, back, clear.
    Nothing of it stays printed."""
    if not is_interactive():
        raise NotATerminal(_refusal(t("term.need_answer")))
    from harmonify.terminal import canvas

    every, notes = list(rows()), _take_notes()
    opened, pick, pasting, arrow = False, 0, False, False  # pasting: inside text with more input behind it

    def shown() -> list[int]:
        want = search.casefold()
        return [i for i, r in enumerate(every) if want in r[0].casefold() or any(want in v.casefold() for v in r[1])]

    at = shown().index(sel) if sel in shown() else 0

    def render(left: float | None) -> tuple[list[str], int | None, int | None]:
        full, height = _screen()
        wide, listed = min(full, SETTINGS_WIDE), shown()
        top = [_title_row(page, count(len(listed), len(every)), full), "",
               f"{paint(words['search'], 'grey')}  " + (search + paint("▏", "cyan") if search else paint(words["type"], "grey")),
               ""]
        labels = max((_width(every[i][0]) for i in listed), default=0)
        lw = min(labels, max(wide * 3 // 5 - 4, 10))
        vw = max(wide - lw - 5, 8)
        body, first, last, focus = [], 0, 0, None  # focus: the row of the choice under the cursor, when they are open
        for n, i in enumerate(listed):
            label, values, mark, _, path, choices, now, _ = every[i]
            name = label if _width(label) <= lw else _cut(label, lw - 1) + "…"
            first, warned = len(body) if n == at else first, []
            for j, v in enumerate(values or [""]):
                if j and v.startswith(WARNING):  # under the row across the list, never cut
                    warned += _warning(v, wide - 3, "   ")
                    continue
                said = f"  {mark}" if mark and not j and not _coloured() else ""
                if vw - _width(said) < 6:  # no room for the mark beside the value: the value
                    said = ""
                room = vw - _width(said)
                v = (middle(v, room) if path else v if _width(v) <= room else _cut(v, room - 1) + "…") + said
                lead = f"{'>' if n == at and not j and not _coloured() else ' '}{pad('' if j else name, lw)}    "
                if n == at and _coloured():  # on the bar a changed value is bold too
                    value = f"\x1b[1m{v}\x1b[22m" if mark else v
                    body.append(f"\x1b[7m{lead}{value}{' ' * max(wide - _width(lead + v), 0)}\x1b[0m")
                else:
                    body.append(lead + (v if n == at else paint(v, "bold" if mark else "grey")))
            if n == at and opened:
                # under the value where every choice fits there, else further left; cut only past the list's width
                inset = lw + 4 if all(_width(c) <= vw - 3 for c in choices) else 1
                for k, choice in enumerate(choices):
                    sign = "●" if k == now else "○"
                    choice = choice if _width(choice) <= wide - inset - 4 else _cut(choice, wide - inset - 5) + "…"
                    focus = len(body) if k == pick else focus
                    body.append(" " * inset + (f" \x1b[7m{sign} {choice} \x1b[0m" if k == pick and _coloured() else
                                                  f"{'>' if k == pick else ' '}{sign} {choice}" if not _coloured() else
                                                  f" {paint(sign, 'green' if k == now else 'grey')} {choice}"))
            last = len(body) if n == at else last
            body += warned  # past `last`: in a small window the row's own lines come first
        about = [paint(row, "grey") for row in _rows(every[listed[at]][3] if listed else words["none"], full)]
        said = [row for text, _, wrapped, keep in notes
                for row in (_note_rows(text, full, keep) if wrapped else text.split("\n"))]
        parts = [words["move"], words["select" if opened else "change"],
                 words["back" if opened else "clear" if search else "close"]]
        foot = _key_rows(parts, full)
        # the selected row's lines are never left out, nor the keys; with its choices open, the one under the cursor
        need = last - first if focus is None else 1
        # too short: the description goes first, then the search, the count, the blank rows and, last, what a
        # change said (a refusal's reason)
        for gone in range(6):
            head = top if gone < 1 else top[:1] if gone < 2 else []
            gap = [""] if gone < 4 else []
            tail = [*(["", *about] if gone < 1 else []), *([*gap, *said] if said and gone < 5 else []), *gap, *foot]
            room = height - 1 - len(head) - len(tail) - 1
            if room >= max(need, 3 if gone < 3 else 1):
                break
        room = max(room, 1)
        anchor = first if focus is None else focus
        start = max(0, min(anchor - (room - need) // 2, len(body) - room))
        if focus is not None and first < start and focus - first < room:  # the row whose choices these are, when
            start = first  # it and the one under the cursor both fit
        below = paint("  " + more(len(body) - start - room), "grey") if start + room < len(body) else ""
        mid = body[start:start + room]
        return [GONE + row for row in (*head, *mid, *[""] * (room - len(mid)), below, *tail)], None, None

    def on_key(key: str) -> object:
        nonlocal at, search, opened, pick, pasting, arrow
        alone, text = _alone(), len(key) == 1 and key.isprintable()
        # a paste typed as keys: Enter changes nothing behind its text (every line break of a run of them), nor with
        # more input behind it, unless an arrow came just before (Down and Enter read together still confirm)
        ignored = key == "enter" and (pasting or (not alone and not arrow))
        pasting, arrow = (text or ignored) and not alone, key in ("up", "down")
        listed = shown()
        row = every[listed[at]] if listed else None
        if ignored:
            return _NONE
        if opened and row is not None:
            if key in ("up", "down"):
                pick = (pick + (1 if key == "down" else -1)) % len(row[5])
            elif key == "enter":
                return listed[at], pick, search
            elif key == "esc":
                opened = False
        elif key == "esc":
            if not search:
                return None
            search, at = "", 0
        elif key in ("up", "down") and listed:
            at = (at + (1 if key == "down" else -1)) % len(listed)
        elif key == "enter" and row is not None:
            if not row[5]:
                return listed[at], None, search
            if row[7]:
                return listed[at], 1 - row[6], search
            opened, pick = True, max(row[6], 0)
        elif key == "backspace":
            search, at = search[:-1], 0
        elif len(key) == 1 and key.isprintable() and (search or not key.isspace()):
            search, at = search + key, 0
        return _NONE

    canvas.pastes = "text"  # a paste is search text: its line breaks are no Enter
    try:
        with framed("", ""):  # a screen, whatever frame it is asked in
            return _ask(render, on_key, None, lambda: None)  # type: ignore[return-value]
    finally:
        canvas.pastes = True


def confirm(question: str, *, default: bool | None, details: str = "", esc_cancels: bool = True,
            timeout: float | None = None, hook: Callable[[str], object] | None = None,
            unanswered: object = _NONE, why: Sequence[str] = (), warn: Sequence[str] = (), done: str = "",
            yes: str = "", no: str = "", hint: str = "", note: str = "", answers: Sequence[str] = ()) -> bool | None:
    """A `yes` / `no` menu (Yes / No unless given), `details` behind `?`: True, False, or None on Esc (when
    `esc_cancels`). `default=None` means no default: nothing selected, Enter alone is refused (consent, confirming a
    migration phone). With a timeout, a countdown shows and `default` applies at 0; a timeout needs a default, so a
    question without one never answers itself. `unanswered`: returned at the timeout instead of `default` (still shown
    as the answer), for a caller that must tell "no answer" from the default. `warn`, `done`, `hint`, `note` and
    `answers` as in `menu`."""
    choice = menu(question, [yes or t("term.yes"), no or t("term.no")], default={True: 0, False: 1, None: None}[default],
                  esc_cancels=esc_cancels, timeout=timeout, hook=hook, why=why, more=details, warn=warn, done=done,
                  unanswered=unanswered, hint=hint, note=note, answers=answers)
    return choice == 0 if type(choice) is int else choice  # type: ignore[return-value]


def _line(prompt: str, default: str, hidden: bool, timeout: float | None,
          hook: Callable[[str], object] | None = None, esc_cancels: bool = False, why: Sequence[str] = (),
          more: str = "", link: str = "", title: str = "", none: str = "") -> str | None:
    """The shared line reader of text() and secret(): Enter takes what's typed, or `default` when nothing is.
    `default` (or None when empty) at the timeout; None on Esc with `esc_cancels`. In a frame `default` starts in the
    box (editable), Enter takes the box, there is no countdown, and `?` and `O` act while the box is empty. Outside
    one, with a `title`, the question is a block like a menu's: the bold title, the prompt with the typed line, the
    grey key line with any countdown, which names `none` (what no answer means) when there is no `default`. With
    `none` and no `title`, the block is the prompt and the key line, and it goes once answered: the caller says what
    the answer was (a ✓ line, `answered`) once it has checked it."""
    if not is_interactive():
        raise NotATerminal(_refusal(t("term.need_answer")))
    inframe = _frame is not None
    typed, expanded, opened, over = default if inframe else "", False, "", False
    notes, esc = (_take_notes(), _esc_words(esc_cancels)) if inframe else ([], "")
    cancels = bool(esc) if inframe else esc_cancels
    if inframe:
        timeout = None
    else:
        _static(*why, link)
    shown_default = default or t("term.none")

    def render(left: float | None) -> tuple[list[str], int | None, int | None]:
        width = _screen()[0]
        if inframe:
            def box(room: int | None) -> tuple[list[str], int]:
                shown = _tail("" if hidden else typed, _room() - 2)
                return ([f"{paint('›', 'cyan')} {shown}", paint("─" * _room(), "grey")] if _steps()
                        else [f"> {shown}"]), 0

            return _framed_rows(prompt, box, notes=notes, why=why, link=link, more=more,
                                expanded=expanded, keys_hint=t("term.keys.text"), box=typed, esc=esc, opened=opened)
        if title or none:
            if over and not title:
                return [], None, None
            asked = wrap(prompt, width, "  ")
            shown, room = "" if hidden else typed, width - _width(asked[-1]) - 2  # a column spare: no wrap
            if room < 2:  # the prompt's last row (nearly) fills the window: what is typed goes on its own row
                asked.append("  " + _tail(shown, width - 3))
            else:
                asked[-1] += " " + _tail(shown, room)
            timed = t("term.countdown_hint", answer=default or none or t("term.none"), time=_clock(left)) \
                if left is not None else ""
            head = ["", *([*(paint(row, "bold") for row in _indented(title, width)), ""] if title else []), *asked]
            return [*head, "", *("  " + row for row in _key_rows([h for h in (t("term.keys.text"), timed) if h],
                                                                  width - 2))], len(head) - 1, \
                _width(asked[-1])
        head = _cut(prompt, width)
        line = head + _tail("" if hidden else typed, width - _width(head))
        countdown = _countdown(shown_default, left)
        return [line, _cut(countdown.strip(), width)] if countdown else [line], 0, _width(line)

    def on_key(key: str) -> object:
        nonlocal typed, expanded, opened, over
        if key == "enter":
            over = True
            return typed if inframe else typed or default
        if key == "esc" and cancels:
            over = True
            return None
        if inframe and not typed and key in MORE and more and _alone():
            expanded = not expanded
        elif inframe and not typed and key in ("o", "O") and link and _alone():
            opened = open_link(link) or ""
        elif key == "backspace":
            typed = typed[:-1]
        elif len(key) == 1 and key.isprintable():
            typed += key
        return _NONE

    def on_timeout() -> object:
        nonlocal typed, over
        typed, over = default, True  # the last drawn state shows what was used, not a half-typed answer
        return default or None

    return _ask(render, on_key, timeout, on_timeout, hook)  # type: ignore[return-value]


def text(prompt: str, *, default: str = "", timeout: float | None = None,
         hook: Callable[[str], object] | None = None, esc_cancels: bool = False, why: Sequence[str] = (),
         more: str = "", link: str = "", title: str = "", none: str = "") -> str | None:
    """A typed answer (paths, names); Chinese input works. None when the timeout passes with no default, or on Esc
    with `esc_cancels` (setup's skippable steps). `title`, `none`: a block, as in `_line`."""
    return _line(prompt, default, False, timeout, hook, esc_cancels, why, more, link, title, none)


def wait(prompt: str, poll: Callable[[], T | None], *, every: float = 2.0, typed: bool = True,
         why: Sequence[str] = (), more: str = "", link: str | tuple[str, ...] = "", esc: str | None = None,
         hints: Callable[[float], tuple[list[str], str]] | None = None) -> T | str | None:
    """Waits for something outside harmonify (a download, an install, a phone): `poll()` runs every `every`
    seconds between keys, and its first non-None result is returned. With `typed`, a line typed and Enter returns
    the text instead (a path); what is being typed survives the polls. Esc returns None. No timeout of its own. In a
    frame the screen redraws in place when it changed: `esc` replaces the frame's Esc words ("" = Esc does nothing),
    `hints(seconds waited)` gives lines under the wait line and a link that, when not "", replaces `link`. `link`
    may be several: each shows, and O opens them all in order. Outside a frame `why`, `link` and `more` print above."""
    if not is_interactive():
        raise NotATerminal(_refusal(t("term.need_answer")))
    if _frame is not None:
        return _framed_wait(prompt, poll, every, typed, why, more, link, _esc_words(True, esc), hints)
    _static(*why, *_links(link), more, prompt)
    fd, line, entered = sys.stdin.fileno(), "", _Lines()
    with keys.cbreak(fd):
        try:
            if not typed:
                entered.draw([""])  # nothing to show, but Esc is read; its blank line stays
            due = 0.0
            while True:
                if time.monotonic() >= due:
                    if (found := poll()) is not None:
                        return found
                    due = time.monotonic() + every
                if typed:
                    width = _screen()[0]
                    shown = "> " + _tail(line, width - 2)
                    entered.draw([shown], 0, _width(shown))
                key = keys.read_key(fd, max(0.0, due - time.monotonic()))
                if key == "esc":
                    return None
                if not typed or key is None:
                    continue
                if key == "enter" and line.strip():
                    return line
                if key == "backspace":
                    line = line[:-1]
                elif len(key) == 1 and key.isprintable():
                    line += key
        finally:
            entered.close()


def _framed_wait(prompt: str, poll: Callable[[], T | None], every: float, typed: bool, why: Sequence[str], more: str,
                 link: str | tuple[str, ...], esc: str,
                 hints: Callable[[float], tuple[list[str], str]] | None) -> T | str | None:
    fd, line, expanded, opened, notes, screen = sys.stdin.fileno(), "", False, "", _take_notes(), _Screen()
    with keys.cbreak(fd):
        try:
            due, start = 0.0, time.monotonic()
            while True:
                if time.monotonic() >= due:
                    if (found := poll()) is not None:
                        return found
                    due = time.monotonic() + every
                extra, hinted = hints(time.monotonic() - start) if hints else ([], "")
                shown_link = hinted or link

                def body(room: int | None) -> tuple[list[str], int | None]:
                    width = _room()
                    rows = _rows(prompt, width)
                    if _steps() and not typed:  # a wait with nothing to type: its line says it is alive
                        rows = [("  " if i else f"{paint('●', 'cyan')} ") + paint(row, "bold")
                                for i, row in enumerate(_rows(prompt, width - 2))]
                    if typed and _steps():  # as a typed answer's: its own row, a rule under it
                        return [*rows, f"{paint('›', 'cyan')} " + _tail(line, width - 2), paint("─" * width, "grey")], len(rows)
                    if typed:
                        room_left = width - _width(rows[-1]) - 1
                        if room_left < 10:  # too little beside the prompt: the typed text on its own line
                            rows.append("> " + _tail(line, width - 2))
                        else:
                            rows[-1] += " " + _tail(line, room_left)
                    return rows, len(rows) - 1 if typed else None

                screen.draw(*_framed_rows("", body, notes=notes, why=why, link=shown_link, more=more,
                                          expanded=expanded, keys_hint=t("term.keys.text") if typed else "",
                                          box=line if typed else None, esc=esc, extra=extra, opened=opened))
                key = keys.read_key(fd, max(0.0, due - time.monotonic()))
                if key == "esc" and esc:
                    return None
                if key is None:
                    continue
                if not line and key in MORE and more and _alone():
                    expanded = not expanded
                elif not line and key in ("o", "O") and shown_link and _alone():
                    said = [open_link(x) for x in _links(shown_link)]  # every link, in order
                    opened = next((s for s in said if s), "")
                    if len(said) > 1 and opened == t("term.no_browser"):
                        opened = t("term.no_browser.both")
                elif not typed:
                    continue
                elif key == "enter" and line.strip():
                    return line
                elif key == "backspace":
                    line = line[:-1]
                elif len(key) == 1 and key.isprintable():
                    line += key
        finally:
            screen.close()


def secret(prompt: str, *, timeout: float | None = None, hook: Callable[[str], object] | None = None,
           esc_cancels: bool = False, title: str = "", none: str = "") -> str | None:
    """A typed answer that is never echoed. None = no answer (the timeout passed, or Esc with `esc_cancels`).
    `title`, `none`: a block, as in `_line`."""
    return _line(prompt, "", True, timeout, hook, esc_cancels, title=title, none=none)


def error_text(e: ConfigError, *, short: bool = False) -> str:
    """`e`'s text in the user's language, its names escaped (render escapes every value: a project's file name can
    hold ESC or a line break). Without a key, `.code`'s lines are escaped one by one: its own line breaks stay.
    `short`: paths as short_path. `.code`, the English text for the agent, is left as it is."""
    if not e.key:
        return messages.Own("\n".join(map(printable, str(e.code).split("\n"))))
    return t(e.key, **{k: short_path(v) if short and isinstance(v, Path) else v for k, v in e.params.items()})


def clean_path(raw: str) -> str:
    """A path made usable: outer spaces, one pair of matching outer quotes, a trailing backslash (a Windows paste) and
    `~`. It decodes nothing, so a path cleaned twice (setters clean what callers already cleaned) and a command-line
    argument the shell already decoded stay as they are; an answer typed or dropped into a question goes through
    answer_path first."""
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        s = s[1:-1]
    if s.endswith("\\") and len(s) > 1:
        s = s[:-1]
    return os.path.expanduser(s)


def answer_path(raw: str) -> str:
    """A path typed or dropped into a question. Off Windows the terminal writes a dropped path in shell syntax
    (Finder's `tools\\ \\(1\\).zip`, `a\\&b`; GNOME Terminal's `'it'\\''s.zip'`), so it is read as the shell reads it:
    shlex.split before any strip, one word is the path; several words or none (typed by hand: `/a b/c`, `/x/it's`)
    leave the text as typed. Then clean_path. Windows: clean_path alone. A name that ends in a space (`Folder\\ `)
    keeps it here, and where the caller uses the path as given; a setting saved through config._path loses it there,
    as clean_path strips outer spaces. Decode only what the user typed: an offered default is used as offered."""
    if os.name != "nt":
        try:
            words = shlex.split(raw)
        except ValueError:
            words = []
        if len(words) == 1:
            return os.path.expanduser(words[0])
    return clean_path(raw)


def joined_path(parts: Sequence[str]) -> str | None:
    """For a path split into several arguments by missing quotes: the joined path when it exists, so the caller can
    explain the quotes (term.split_path); else None."""
    if len(parts) < 2:
        return None
    path = clean_path(" ".join(parts))
    return path if os.path.exists(path) else None
