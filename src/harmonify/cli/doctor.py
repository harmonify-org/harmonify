"""harmonify doctor: one row per area (✓ ✗ ! and a grey note), every area every time; an area with a problem opens
with its ✗ and ! lines, its fix said once, then its fine lines; the count of areas with problems last. In a terminal,
with problems: C copies a prompt for the user's own AI agent, ? says what it is. Exit 1 when any line is ✗."""

from __future__ import annotations

import platform
import sys
from collections.abc import Sequence

from harmonify import config, doctor, terminal
from harmonify.messages import t
from harmonify.system import clipboard
from harmonify.terminal import blocks, keys

MARKS = {"ok": "✓", "fail": "✗", "warn": "!"}
COLOURS: dict[str, terminal.Colour] = {"ok": "green", "fail": "red", "warn": "yellow"}
KEEP = ("harmonify setup", "harmonify doctor")  # never broken, in cyan
PROMPT_FILE = "harmonify-fix-prompt.txt"


def shown_lines(lines: list[doctor.Line], width: int | None = None, keep: Sequence[str] = ()) -> list[str]:
    """One line per finding under its mark, the fix indented under it, wrapped to the window (`keep` never broken);
    migrate prints its ✗ lines the same way."""
    w = width or blocks.columns()
    shown = []
    for line in lines:
        shown += blocks.marked(MARKS[line.mark], line.text, w, keep)
        if line.command:  # as written: the terminal wraps a long one, so a copy gives it back whole
            shown.append("    " + terminal.paint(line.command, "cyan"))
        if line.fix:
            shown += blocks.wrapped("\n".join("    " + x for x in line.fix.split("\n")), w, keep)
    return shown


def print_lines(lines: list[doctor.Line]) -> None:
    for row in shown_lines(lines):
        print(row)


def _point(mark: str, colour: terminal.Colour, text: str, width: int) -> list[str]:
    """`text` as a sentence under its coloured `mark`, indented under its area."""
    rows = blocks._hang(f"    {mark} ", doctor.sentence(text), width, KEEP)
    return [rows[0][:4] + terminal.paint(mark, colour) + rows[0][5:], *rows[1:]]


def shown_areas(found: list[doctor.Area], width: int | None = None) -> list[str]:
    """Each area's row ([✓] name  (note), the note grey); under one with a problem its ✗ and ! lines, each fix once,
    then its fine lines."""
    w = width or blocks.columns()
    rows: list[str] = []
    for area in found:
        lead = f"[{MARKS[area.mark]}] "
        head = blocks._hang(lead, area.name + ("  " + t("doctor.note", note=area.note) if area.note else ""), w)
        n = len(lead) + len(area.name)
        rows.append(terminal.paint(lead[:3], COLOURS[area.mark]) + head[0][3:n] +
                    (terminal.paint(head[0][n:], "grey") if head[0][n:] else ""))
        rows += [terminal.paint(row, "grey") for row in head[1:]]
        bad = [line for line in area.lines if line.mark != "ok"]
        if not bad:
            continue
        by_fix: dict[str, list[doctor.Line]] = {}  # lines sharing a fix together, the fix said once under them
        for line in bad:
            by_fix.setdefault(line.fix, []).append(line)
        for fix, group in by_fix.items():
            for line in group:
                rows += _point(MARKS[line.mark], COLOURS[line.mark], line.text, w)
                if line.command:  # as written: the terminal wraps a long one, so a copy gives it back whole
                    rows.append("      " + terminal.paint(line.command, "cyan"))
            if fix:
                rows += blocks.wrapped("\n".join("      " + x for x in fix.split("\n")), w, KEEP)
        for line in area.lines:
            if line.mark == "ok":
                rows += _point("•", "green", line.text, w)
    return blocks._commands(rows, KEEP)


def print_areas(lines: list[doctor.Line], ai: str | None = None) -> None:
    """The areas that have `lines` (migrate's ✗ lines that block its start), as doctor shows them."""
    for row in shown_areas([area for area in doctor.areas(lines, ai) if area.lines]):
        print(row)


def _system() -> str:
    """This computer's system for the prompt: "Linux, CachyOS", "Windows 11"."""
    if sys.platform == "win32":
        return f"Windows {platform.release()}"
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    try:
        name = platform.freedesktop_os_release().get("NAME", "").removesuffix(" Linux")  # "Fedora Linux"
    except OSError:
        name = ""
    return f"Linux, {name}" if name else "Linux"


def _tail(more: bool) -> list[str]:
    """The rows under the list: with `more` what C does (grey), then the keys, each key's name bold."""
    w = terminal._screen()[0]
    rows = [*blocks.wrapped(t("doctor.more"), w, KEEP), ""] if more else []
    keys_rows = terminal.wrap(t("doctor.hint_less" if more else "doctor.hint"), w)
    return ["", *(terminal.paint(row, "grey") if row else "" for row in rows),
            *("".join(terminal.paint(part, "bold" if i % 2 else "grey") for i, part in enumerate(terminal.KEY.split(row))
                      if part) for row in keys_rows)]


def _offer() -> str | None:
    """The keys under the list: ? shows or hides what C does; C (the key it returns), Enter or Esc close."""
    fd, lines = sys.stdin.fileno(), terminal._Lines()
    more = False
    with keys.cbreak(fd):
        try:
            while True:
                lines.draw(_tail(more))
                key = keys.read_key(fd, None)
                while key not in ("?", "c", "C", "enter", "esc"):
                    key = keys.read_key(fd, None)
                if key != "?":
                    return key if key in ("c", "C") else None
                more = not more
        finally:
            lines.close(keep=False)


def _copy(found: list[doctor.Area]) -> None:
    """The fix prompt on the clipboard; without a clipboard tool saved in the migrations folder (doctor makes no
    folder), else printed."""
    prompt = doctor.fix_prompt(found, _system())
    said = t("doctor.copied") if clipboard.copy(prompt) else ""
    if not said:
        try:
            path = config.migrations_dir() / PROMPT_FILE
            if not path.parent.is_dir():
                raise FileNotFoundError(path.parent)
            path.write_text(prompt, encoding="utf-8")
            said = t("doctor.saved", path=terminal.short_path(path))
        except (OSError, config.ConfigError):
            print("\n".join(["", t("doctor.shown"), "", prompt]), flush=True)
            return
    print("\n".join(["", *blocks.marked("✓", said)]), flush=True)


def run(args: list[str]) -> int:
    if args:
        from harmonify.cli import _unknown

        return _unknown(" ".join(["doctor", *args]))
    if terminal.is_interactive() and blocks.columns() != blocks.UNWRAPPED:
        with terminal.working(t("doctor.checking")):  # the checks take a few seconds: its line goes when they end
            results = doctor.run()
    else:
        results = doctor.run()
    found = doctor.areas([line for _, lines in results for line in lines])
    for row in shown_areas(found):
        print(row)
    if n := sum(area.mark != "ok" for area in found):
        print("\n".join(["", *blocks.marked("!", t("doctor.problems", n=n) if n > 1 else t("doctor.problems_one"))]),
              flush=True)
        if terminal.is_interactive() and _offer():
            _copy(found)
    return 1 if doctor.failed(results) else 0
