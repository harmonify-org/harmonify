"""Printed screens (migrate's end screen, doctor, status, install, remove, uninstall) in one style: a status line,
label/value rows, headed blocks of bullets and the don't-share warning last. Rows wrap to the window (CJK counting 2;
not when writing to a file or a pipe) at spaces and after a path's separators, never inside a `keep` part (a command,
a device ID). Without the terminal's colours the marks and words read the same."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Sequence
from typing import TextIO

from harmonify import terminal
from harmonify.messages import ESCAPED, t
from harmonify.terminal import keys

BULLET = "  · "
MARKS: dict[str, terminal.Colour] = {"✓": "green", "‖": "yellow", "✗": "red", "!": "yellow"}
UNWRAPPED = 10**6  # a width no text reaches
SEPARATOR = re.compile(rf"({ESCAPED.pattern})|[\\/]")  # an escaped character first: its backslash is no separator


def columns(stream: TextIO | None = None) -> int:
    """The width to wrap text written to `stream` (stdout) at: the window's; UNWRAPPED when it isn't a terminal, so a
    file, a pipe or a CI log keeps each text on one line and a path whole, as written."""
    try:
        fd = (stream or sys.stdout).fileno()
        tty = keys.tty.console(fd) if os.name == "nt" else os.isatty(fd)  # isatty() calls NUL a terminal on Windows
    except (AttributeError, ValueError, OSError):  # no stream, a closed one, or one with no descriptor
        tty = False
    return terminal._screen()[0] if tty else UNWRAPPED


def _breaks(text: str, keep: Sequence[str]) -> str:
    """A path may also break after each \\ or /, outside the kept parts and the escaped characters."""
    return " ".join(w if any(w in k for k in keep if k) else
                    SEPARATOR.sub(lambda m: m[0] if m[1] else m[0] + terminal.BREAK, w) for w in text.split(" "))


def _hang(lead: str, text: str, width: int, keep: Sequence[str] = ()) -> list[str]:
    """`text` after `lead`, its other rows and its own further lines under the text's start."""
    indent = " " * terminal._width(lead)
    rows: list[str] = []
    for part in text.split("\n"):
        hung = terminal.wrap(_breaks(part, keep), width, indent, keep)
        rows += hung if rows else [lead + hung[0][len(indent):], *hung[1:]]
    return rows


def _commands(rows: list[str], keep: Sequence[str]) -> list[str]:
    """The commands to type among `keep` (they start "harmonify "; a device ID stays plain) in cyan."""
    for k in keep:
        if k.startswith("harmonify "):
            rows = [row.replace(k, terminal.paint(k, "cyan")) for row in rows]
    return rows


def marked(mark: str, text: str, width: int | None = None, keep: Sequence[str] = ()) -> list[str]:
    """`text` under its coloured `mark` (✓ ‖ ✗ !), its other rows under the text's start."""
    rows = _hang(mark + " ", text, width or columns(), keep)
    return _commands([terminal.paint(mark, MARKS[mark]) + rows[0][1:], *rows[1:]], keep)


def status(mark: str, head: str, rest: str = "", width: int | None = None, keep: Sequence[str] = ()) -> list[str]:
    """The status line: `mark` and the bold `head`, then the plain `rest` on the same line."""
    rows = _hang(mark + " ", head + (" " + rest if rest else ""), width or columns(), keep)
    out, left = [], head
    for row in rows:  # the head in bold, wherever its rows broke
        body = row[2:]
        n = len(body) if left.startswith(body) else len(left) if body.startswith(left) else 0
        out.append(row[:2] + terminal.paint(body[:n], "bold") + body[n:] if n else row)
        left = left[n:].lstrip(" ")
    return _commands([terminal.paint(mark, MARKS[mark]) + out[0][1:], *out[1:]], keep)


def rows(pairs: Sequence[tuple[str, str] | tuple[str, str, terminal.Colour]], width: int | None = None,
         keep: Sequence[str] = (), pad: int | None = None) -> list[str]:
    """Label/value rows indented 2, the labels padded to the longest (or to `pad` columns, to line up with rows made
    apart); a value in the pair's colour, if it has one; a pair with no value is left out."""
    pairs = [pair for pair in pairs if pair[1]]
    if not pairs:
        return []
    pad = pad or max(terminal._width(pair[0]) for pair in pairs) + 3
    w = width or columns()
    out = []
    for label, value, *colour in pairs:
        lead = "  " + label + " " * (pad - terminal._width(label))
        hung = _hang(lead, value, w, keep)
        cut = [len(lead), *[terminal._width(lead)] * (len(hung) - 1)]  # the value's start on each row
        out += [row[:n] + terminal.paint(row[n:], colour[0]) for row, n in zip(hung, cut)] if colour else hung
    return _commands(out, keep)


def painted(lines: list[str], parts: Sequence[tuple[str, terminal.Colour]]) -> list[str]:
    """`lines` with each of `parts` (a text none of the others holds, kept on one row) in its colour, where it first
    shows."""
    out = list(lines)
    for text, colour in parts:
        if text and (i := next((i for i, row in enumerate(out) if text in row), None)) is not None:
            out[i] = out[i].replace(text, terminal.paint(text, colour), 1)
    return out


def block(heading: str, items: Sequence[str], width: int | None = None, keep: Sequence[str] = ()) -> list[str]:
    """A bold `heading`, then one bullet per item (an item's own lines under its text); none without items."""
    if not items:
        return []
    w = width or columns()
    head = [terminal.paint(row, "bold") for row in terminal.wrap(heading, w)]
    return head + _commands([row for item in items for row in _hang(BULLET, item, w, keep)], keep)


def counts_line(counts: tuple[int, int, int, int, int], *, final: bool, width: int | None = None,
                lead: str | None = None, own: str = "") -> str:
    """The feature counts (features.counts) as one coloured line after `lead`, wrapped between its parts, then the
    grey "(the AI's own count)" (or `own`). A zero is left out; "" when every count is. `final` (a migration that
    can't be continued) puts in progress and to do together as "N not finished", after blocked."""
    working, platform, progress, todo, blocked = counts
    differ = t("screen.so_far_platform_one") if platform == 1 else t("screen.so_far_platform", platform=platform)
    parts: list[tuple[int, str, terminal.Colour | None]] = [
        (working, t("counts.working", n=working), "green"), (platform, differ.lstrip(", ，"), None),
        *(() if final else ((progress, t("counts.progress", n=progress), "yellow"),
                            (todo, t("counts.todo", n=todo), None))),
        (blocked, t("counts.blocked", n=blocked), "red"),
        *(((progress + todo, t("counts.not_finished", n=progress + todo), None),) if final else ())]
    shown = [(text, colour) for n, text, colour in parts if n]
    if not shown:
        return ""
    own = own or t("counts.own")
    text = " · ".join(s for s, _ in shown) + "   " + own
    label = t("counts.label")  # a full-width colon holds its own space
    out = _hang(label + " " * (not label.endswith("：")) if lead is None else lead, text, width or columns(),
                [*(s for s, _ in shown), own])
    return "\n".join(painted(out, [(s, c) for s, c in [*shown, (own, "grey")] if c]))


def warn(text: str, width: int | None = None) -> list[str]:
    """A warning under a yellow "!": the don't-share line, last on a screen."""
    return marked("!", text, width)


def screen(*parts: list[str]) -> list[str]:
    """The parts that have rows, a blank line between them."""
    out: list[str] = []
    for part in parts:
        if part:
            out += [""] * bool(out) + part
    return out


def wrapped(text: str, width: int | None = None, keep: Sequence[str] = ()) -> list[str]:
    """Free text's rows: a line's leading spaces indent all its rows, a point line (·, •, ✓, ✗) hangs under its
    text."""
    return terminal._note_rows("\n".join(_breaks(line, keep) for line in text.split("\n")), width or columns(), keep)


def say(text: str, *, err: bool = False, keep: Sequence[str] = ()) -> None:
    """`text` printed wrapped to the window (to stderr with `err`), unwrapped when that stream isn't a terminal."""
    stream = sys.stderr if err else sys.stdout
    print("\n".join(wrapped(text, columns(stream), keep)), file=stream, flush=True)
