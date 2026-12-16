import ast
import contextlib
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
import types

import pytest

from harmonify import terminal
from harmonify.messages import t
from harmonify.terminal import canvas

from conftest import git_bash, pasted

if os.name != "nt":  # real ptys
    import pty
    import termios

# The child calls one widget on a real pty and writes its answer, and whether the terminal's settings came back, to a
# file: a test may close the terminal. As conftest's `isolate`, it never finds this computer's Codex or Claude Code.
CHILD = """
import os, sys, termios
from harmonify import terminal
from harmonify.ai import codex, claude_code
codex.Codex.program = claude_code.ClaudeCode.program = lambda self: None
{pre}
before = termios.tcgetattr(1)
before[3] &= ~termios.PENDIN  # macOS's kernel sets it when a question ends
try:
    r = {call}
except BaseException as e:
    r = type(e).__name__ + ":" + repr(getattr(e, "choices", ""))
try:
    after = termios.tcgetattr(1)
    after[3] &= ~termios.PENDIN
    same = after == before
except termios.error:  # the terminal is gone
    same = None
open({out!r}, "w").write(repr((r, same)))
"""


def ask(tmp_path, call, ready, keys=b"", pre="", shell=""):
    """Runs `call` in a child on a fresh pty; once `ready` shows, types `keys` (or calls `keys(fd, pid, screen)`,
    which returns True when it closed the pty). `shell`: the child runs as a job of bash with job control, which
    runs these commands after the job stops. Returns (answer, tty restored, everything the child printed)."""
    env = {k: v for k, v in os.environ.items() if k not in ("NO_COLOR", "LANGUAGE", "COLUMNS", "LINES")}
    env |= {"TERM": "xterm", "LC_ALL": "C.UTF-8"}
    out = tmp_path / "answer"
    out.unlink(missing_ok=True)
    script = CHILD.format(call=call, pre=pre, out=str(out))
    pid, fd = pty.fork()
    if pid == 0:
        try:
            if shell:  # a job of a shell with job control: Ctrl+Z can stop it (a session leader's can't)
                os.execve("/bin/bash", ["bash", "--norc", "--noprofile", "-i", "-c", f'"$0" -I -c "$1"; {shell}',
                                        sys.executable, script], env)
            os.execve(sys.executable, [sys.executable, "-I", "-c", script], env)
        finally:
            os._exit(127)
    screen, acted, deadline, open_fd, quiet = b"", False, time.monotonic() + 20, True, False
    try:
        while not os.waitpid(pid, os.WNOHANG)[0]:
            assert time.monotonic() < deadline, screen
            # typed once the child printed nothing for 50 ms, so it waits for a key: a Ctrl+C that lands just before
            # its read starts reaches Python only when that read ends
            if not acted and quiet and ready.encode() in screen:
                acted = True
                if callable(keys):
                    open_fd = not keys(fd, pid, screen)
                else:
                    os.write(fd, keys)
            quiet = not (open_fd and select.select([fd], [], [], 0.05)[0])
            if not quiet:
                try:
                    screen += os.read(fd, 4096)
                except OSError:
                    pass
            elif not open_fd:
                time.sleep(0.05)
        while open_fd and select.select([fd], [], [], 0.05)[0]:  # what the child printed before it ended
            try:
                if not (chunk := os.read(fd, 4096)):
                    break
            except OSError:
                break
            screen += chunk
    finally:
        if open_fd:
            os.close(fd)
    answer, same = ast.literal_eval(out.read_text())
    return answer, same, screen.decode("utf-8", "replace")


def fake_canvas(monkeypatch):
    """The screens written to stdout as Textual shows them (canvas.py), with no terminal: the window cleared and
    drawn (`terminal.CLEAR` first), or under the prompt, each draw replacing the last and the lines cleared when the
    app closes."""
    shown, window = [0], [False]  # the rows drawn under the prompt now; the window holds a drawn screen

    def show(lines, row=None, col=None, *, where):
        if where != "prompt":
            close()
            sys.stdout.write(terminal.CLEAR + "\r\n".join(lines))
            window[0] = True
            return
        sys.stdout.write(_back(shown[0]) + "\n".join(lines))
        shown[0] = len(lines)

    def close(keep=()):
        if window[0]:  # its lines stay as drawn, what follows goes under them
            out = "\r\n" if keep else ""
        else:
            out = _back(shown[0]) + ("\n".join(keep) + "\n" if keep else "")
        shown[0], window[0] = 0, False
        if out:
            sys.stdout.write(out)

    def _back(rows):  # to the first of the last `rows` rows written, clearing them
        return "\r" + (f"\x1b[{rows - 1}A" if rows > 1 else "") + "\x1b[J" if rows else ""

    monkeypatch.setattr(canvas, "show", show)
    monkeypatch.setattr(canvas, "close", close)


def fake_keys(monkeypatch, keys, width=100, height=30):
    """Every widget reads `keys` (names as keys.read_key returns them; None = a tick with no key) with no terminal:
    is_interactive True, cbreak a no-op, stdin fd 0, keys._ready False (no paste), the window width x height,
    time.monotonic advanced 10 s per tick, the screens as fake_canvas writes them. Running out of keys fails the
    test. Returns the list each framed draw is appended to (its lines, escape codes stripped)."""
    left, frames, clock = list(keys), [], [0.0]

    def read_key(fd, timeout):
        if not left:
            pytest.fail(f"the widget wanted more keys than {keys!r}")
        clock[0] += 10
        return left.pop(0)

    def write(text):
        for draw in text.split(terminal.CLEAR)[1:]:
            frames.append(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", draw).split("\r\n"))
        return len(text)

    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    fake_canvas(monkeypatch)
    monkeypatch.setattr(terminal.keys, "cbreak", lambda fd, signals=True: contextlib.nullcontext())
    monkeypatch.setattr(terminal.keys, "read_key", read_key)
    monkeypatch.setattr(terminal.keys, "_ready", lambda fd, timeout: False)
    monkeypatch.setattr(terminal.time, "monotonic", lambda: clock[0])
    # shutil's own (pytest -v sizes its lines with it, fallback=...): every argument it takes
    monkeypatch.setattr(terminal.shutil, "get_terminal_size", lambda *a, **k: os.terminal_size((width, height)))
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(fileno=lambda: 0))
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(write=write, flush=lambda: None))
    return frames


class Screen:
    """A terminal's rows (scrollback and the `height` rows of its window) as a widget outside a frame leaves them: \\r,
    \\n, the cursor moves (never up past the window's top) and \\x1b[J played, colour codes kept, modes and queries
    dropped. `shots` holds the rows after each write (a redraw is one write)."""

    def __init__(self, height=30):
        self.rows, self.r, self.c, self.shots, self.height = [""], 0, 0, [], height

    def write(self, text):
        for part in re.split(r"(\x1b\[\d*[ABCJH]|\r|\n|\x1b\[[?<>][0-9;]*[A-Za-z]|\x1b\[\d*n|\x1b\][^\x07]*\x07)", text):
            if part.startswith(("\x1b[?", "\x1b[<", "\x1b[>", "\x1b]")) or re.fullmatch(r"\x1b\[\d*n", part or "-"):
                continue  # a mode, a query or a title: nothing on the screen
            if part == "\x1b[H":  # the window's top left
                self.r, self.c = max(len(self.rows) - self.height, 0), 0
            elif part == "\r":
                self.c = 0
            elif part == "\n":
                self.r, self.c = self.r + 1, 0
            elif part == "\x1b[J":
                self.rows[self.r] = self.rows[self.r][:self.c]
                del self.rows[self.r + 1:]
            elif part.startswith("\x1b[") and part[-1] in "ABC":
                n = int(part[2:-1] or 1)
                self.r, self.c = self.r - n * (part[-1] == "A") + n * (part[-1] == "B"), self.c + n * (part[-1] == "C")
                self.r = max(self.r, len(self.rows) - self.height, 0)
            elif part:
                row = self.rows[self.r]
                self.rows[self.r] = row[:self.c] + part + row[self.c + len(part):]
                self.c += len(part)
            self.rows += [""] * (self.r + 1 - len(self.rows))
        self.shots.append(self.rows[:])
        return len(text)

    def flush(self):
        pass


def on_screen(monkeypatch, keys, width=100, height=30):
    """fake_keys with stdout a Screen: for the question block outside a frame."""
    fake_keys(monkeypatch, keys, width, height)
    screen = Screen(height)
    monkeypatch.setattr(sys, "stdout", screen)
    return screen


def plain(row):
    return re.sub(r"\x1b\[[0-9;]*m", "", row)


def printed(screen):
    """What a question left printed for good: after its lines were cleared, without escape codes."""
    return re.sub(r"\x1b\[[?<>0-9;]*[A-Za-z]", "", screen.split("\x1b[J")[-1]).strip()


DOWN, ESC = b"\x1b[B", b"\x1b"
HINT = "Enter"  # the key line: its key names are bold, so only a name or its words are whole in the bytes
NULL_STDIN = "os.dup2(os.open(os.devnull, os.O_RDONLY), 0)"
SHOW_TTY = "print('TTY=' + os.ttyname(1), flush=True)"


@pytest.mark.posix  # a real pty
def test_ctrl_c_restores_the_terminal(tmp_path):
    """A shell left in cbreak with echo off after Ctrl+C would be unusable."""
    answer, same, _ = ask(tmp_path, 'terminal.text("Path: ")', "Path: ", b"\x03")
    assert (answer, same) == ("KeyboardInterrupt:''", True)


@pytest.mark.posix  # a real pty
@pytest.mark.parametrize("pre", ["os.dup2(os.open(os.devnull, os.O_WRONLY), 2)",  # harmonify ... 2>errors.txt
                                 "sys.stdout.reconfigure(encoding='ascii', errors='replace')"])  # as cli.main sets it
def test_a_question_is_asked_on_stdout_as_its_terminal_takes_it(tmp_path, pre):
    """The question shows on the terminal when stderr goes elsewhere, and arrows it can't show are replaced, no error."""
    answer, same, _ = ask(tmp_path, 'terminal.menu("Pick", ["a", "b"])', HINT, b"2", pre=pre)
    assert (answer, same) == (1, True)


@pytest.mark.posix  # a real pty
def test_ctrl_c_is_a_key_nobody_takes_at_a_question_under_the_live_screens_keys(tmp_path):
    """A question under the live screen without a hook never ends the run on one Ctrl+C."""
    pre = "from harmonify.terminal import keys\nrun = keys.cbreak(0, signals=False)\nrun.__enter__()"
    answer, _, _ = ask(tmp_path, 'terminal.confirm("Go?", default=None)', "Go?", b"\x031", pre=pre)
    assert answer is True


@pytest.mark.posix  # a real pty
def test_between_a_frames_questions_the_terminal_is_the_programs_own(tmp_path):
    """A tool run between a frame's questions owns the terminal, and after the frame the shell has its echo back."""
    pre = ("import subprocess\n"
           "def flow():\n"
           "    with terminal.framed('H', 'Esc: skip'):\n"
           "        first = terminal.menu('First', ['a', 'b'])\n"
           "        tool = subprocess.run([sys.executable, '-c', 'print(\"TOOL GOT\", input(\"TOOL ASKS \"))'])\n"
           "        return first, tool.returncode, terminal.menu('Second', ['a', 'b'])\n")

    def keys(fd, pid, shown):
        out, deadline = b"", time.monotonic() + 10
        for typed, wanted in ((b"\r", b"TOOL ASKS "), (b"typed\n", b"Second"), (b"\x1b[B", b"> 2  b")):
            os.write(fd, typed)
            while wanted not in out:
                assert time.monotonic() < deadline, out
                if select.select([fd], [], [], 0.1)[0]:
                    out += os.read(fd, 4096)
        seen.append(out.decode("utf-8", "replace"))
        os.write(fd, b"\r")

    seen: list[str] = []
    answer, same, _ = ask(tmp_path, "flow()", "First", keys, pre=pre)
    assert (answer, same) == ((0, 0, 1), True)
    assert "TOOL GOT typed" in seen[0] and "\x1b[?1049h" not in seen[0]  # on the screen the tool wrote to


@pytest.mark.posix  # a real pty
def test_a_stop_sent_while_suspended_ends_the_question_without_a_traceback(tmp_path):
    """Ctrl+Z, `kill -INT`, then fg ends the question as Ctrl+C does, without a traceback."""
    answer, same, screen = ask(tmp_path, 'terminal.menu("Pick", ["a", "b"])', HINT,
                               lambda fd, pid, shown: os.write(fd, b"\x1a") and None, shell="kill -INT %1; fg")
    assert (answer, same) == ("KeyboardInterrupt:''", True) and "Traceback" not in screen, screen


@pytest.mark.posix  # a real pty
def test_closed_window_keeps_the_real_exception(tmp_path):
    """Closing the window mid-question still raises EOFError, so the run ends as stopped, not as a crash."""
    def close(fd, pid, screen):
        os.close(fd)
        return True

    answer, _, _ = ask(tmp_path, 'terminal.text("Path: ")', "Path: ", close,
                       pre="import signal; signal.signal(signal.SIGHUP, signal.SIG_IGN)")
    assert answer == "EOFError:''"


@pytest.mark.posix  # a real pty
def test_fg_after_ctrl_z_hides_the_secret_again(tmp_path):
    """After Ctrl+Z and fg a typed password is hidden again, though the shell gave the terminal back echoing."""
    def shell_fg(fd, pid, screen):
        slave = os.open(re.search(rb"TTY=(\S+)", screen)[1], os.O_RDWR | os.O_NOCTTY)
        mode = termios.tcgetattr(slave)
        mode[3] |= termios.ECHO | termios.ICANON
        termios.tcsetattr(slave, termios.TCSANOW, mode)
        os.kill(pid, signal.SIGCONT)
        deadline = time.monotonic() + 5
        while termios.tcgetattr(slave)[3] & termios.ECHO and time.monotonic() < deadline:
            time.sleep(0.02)
        os.close(slave)
        os.write(fd, b"hunter2\r")

    answer, same, screen = ask(tmp_path, 'terminal.secret("Password: ")', "Password: ", shell_fg, pre=SHOW_TTY)
    assert (answer, same) == ("hunter2", True) and "hunter2" not in screen, screen


@pytest.mark.posix  # a real pty
def test_menu_keys(tmp_path):
    menu = 'terminal.menu("Pick", ["a", "b", "c", "d"]{})'
    cases = [("", DOWN + DOWN + b"\r", 2), ("", b"3", 2), ("", ESC, None),
             (", disabled={1}", DOWN + b"\r", 2)]  # the arrow skips the disabled item
    for more, keys, expected in cases:
        answer, same, screen = ask(tmp_path, menu.format(more), HINT, keys)
        assert (answer, same) == (expected, True), (more, keys, screen)


@pytest.mark.posix  # a real pty
def test_confirm_takes_the_default_at_the_timeout(tmp_path):
    answer, same, screen = ask(tmp_path, 'terminal.confirm("Go?", default=True, timeout=1)', HINT)
    assert (answer, same) == (True, True) and "Yes in 0:01 if you don't answer" in screen, screen
    # inside migrate Esc does nothing: the question stays until the timeout
    call = 'terminal.confirm("Go?", default=True, timeout=1, esc_cancels=False)'
    answer, same, screen = ask(tmp_path, call, HINT, ESC)
    assert (answer, same) == (True, True) and printed(screen) == "Go? Yes", screen
    # a menu moved away from its default and left: the default is chosen, and the screen shows it, not the moved one
    answer, same, screen = ask(tmp_path, 'terminal.menu("Pick", ["a", "b", "c"], timeout=1)', HINT, DOWN + DOWN)
    assert (answer, same) == (0, True) and printed(screen) == "Pick a", screen


@pytest.mark.posix  # a real pty
def test_text_takes_chinese_and_erases_wide_characters(tmp_path):
    keys = "/home/me/项目x".encode() + b"\x7f\x7f" + "目".encode() + b"\r"  # erase x and the wide 目, retype 目
    answer, same, screen = ask(tmp_path, 'terminal.text("Path: ")', "Path: ", keys)
    assert (answer, same) == ("/home/me/项目", True), screen


@pytest.mark.posix  # a real pty
def test_a_byte_that_is_not_utf8_never_ends_a_question(tmp_path):
    """A byte that isn't UTF-8 is taken as a character the question can't show, and it goes on."""
    answer, same, screen = ask(tmp_path, 'terminal.text("Path: ")', "Path: ", b"a\xe9b\r")
    assert (answer.replace("\ufffd", ""), same) == ("ab", True), screen  # the byte: nothing, or the mark for it


@pytest.mark.posix  # a real pty
def test_no_terminal_names_the_valid_choices(tmp_path):
    """stdout is a terminal, stdin isn't: nothing can be asked."""
    answer, _, screen = ask(tmp_path, 'terminal.menu("Pick", ["a", "b", "c"], disabled={1})', "", pre=NULL_STDIN)
    assert answer == "NotATerminal:('a', 'c')", screen


def test_clean_and_joined_paths(tmp_path):
    home = os.path.expanduser("~")
    cases = [('  "/a b/c"  ', "/a b/c"), ("'/a b'", "/a b"), ("~/x", f"{home}/x"),
             ("C:\\Users\\me\\", "C:\\Users\\me"), ("\"/a b'", "\"/a b'"),
             ("/tmp/a\\&b", "/tmp/a\\&b")]  # an argument the shell already decoded: the folder is really `a\&b`
    for raw, clean in cases:
        assert terminal.clean_path(raw) == clean, raw
        assert terminal.clean_path(clean) == clean, clean  # setters clean a path their callers already cleaned
    # an answer typed or dropped into a question is read as the shell reads it, once
    answers = [("/Users/m/tools\\ \\(1\\).zip ", "/Users/m/tools (1).zip"),  # Finder, its trailing space too
               ("/Users/m/a\\&b.zip", "/Users/m/a&b.zip"), ("/Users/m/x\\'s.zip", "/Users/m/x's.zip"),
               ("'/home/u/it'\\''s.zip'", "/home/u/it's.zip"),  # GNOME Terminal
               ("/Users/m/Folder\\ ", "/Users/m/Folder "),  # a name ending in a space keeps it
               ("/a b/c", "/a b/c"), ("/x/it's", "/x/it's"), ("~/x", f"{home}/x")]  # typed by hand: as typed
    for raw, path in answers if os.name != "nt" else []:  # Windows: answer_path is clean_path, its table above
        assert terminal.answer_path(raw) == path, raw
    (tmp_path / "My Project").mkdir()
    assert terminal.joined_path([f"{tmp_path}/My", "Project"]) == f"{tmp_path}/My Project"
    assert terminal.joined_path([f"{tmp_path}/No", "Such"]) is None



def test_no_selection_menu_refuses_enter(monkeypatch):
    frames = fake_keys(monkeypatch, ["enter", "enter", "up", "enter"])
    with terminal.framed("H", "Esc: stop setup (continue later)"):
        assert terminal.menu("Agree?", ["Yes, I agree", "No"], default=None) == 1  # up from nothing: the last
    assert "Choose with ↑↓ or a number" in frames[0][-1] and "Esc: stop setup (continue later)" in frames[0][-1]
    assert not any(line.startswith(">") for line in frames[0])


STEPS = terminal.Steps(page="Setup", place="Step 2 of 3", title="Steps", now="AI", done="1 done", left="2 to go",
                       rows=[("done", "Language", "English"), ("now", "AI", ""), ("todo", "Summary", "")])


@pytest.mark.parametrize("width, height, points, beside", [
    (100, 30, 2, True), (80, 24, 2, True), (72, 16, 0, True),
    (100, 30, 12, False), (80, 24, 6, False),  # too tall beside the steps: plain, as a frame without steps
    (60, 30, 2, False), (100, 12, 2, False),  # a window too small for two panes
])
def test_a_steps_frame_holds_its_whole_screen_or_goes_plain(monkeypatch, width, height, points, beside):
    """Setup's steps sit beside the question only when the window holds both whole; otherwise the screen goes plain."""
    why = ["Read this first.", *(f"  · point {i} " + "long words " * 12 for i in range(points))]
    frames = fake_keys(monkeypatch, ["enter"], width, height)
    with terminal.framed("H", "Esc: skip", steps=STEPS):
        assert terminal.menu("Which AI?", ["GPT (through Codex)", "Claude"], why=why) == 0
    rows, text = frames[0], " ".join(" ".join(frames[0]).split())
    assert ("Step 2 of 3" in rows[0] and any(r.startswith("✓ Language") for r in rows)) is beside, rows
    assert all(terminal._width(r) <= width for r in rows), rows
    if beside:
        assert len(rows) < height, rows
        for said in ("Which AI?", "Read this first.", "GPT", "through Codex", "Claude", "Esc: skip",
                     *(f"· point {i} long" for i in range(points))):
            assert said in text, (said, rows)


@pytest.mark.parametrize("height, beside", [(30, True), (16, False)])
def test_a_page_says_what_the_steps_say_when_it_is_drawn_without_them(monkeypatch, height, beside):
    """Setup's summary: beside the steps it leaves the answers to them; too tall for that, it is the whole page."""
    frames = fake_keys(monkeypatch, [], 100, height)
    with terminal.framed("H", "", steps=STEPS):
        terminal.page(["Ready", "  ✓ English · Claude", *(f"line {i}" for i in range(9)), "  ✗ Sign in    codex login"],
                      beside=["Ready", *(f"line {i}" for i in range(9)), "  ✗ Sign in", "    codex " + "login " * 20])
    text = "\n".join(frames[0])
    assert ("✓ Language" in text) is beside and ("✓ English · Claude" in text) is not beside, frames[0]
    assert ("  ✗ Sign in    codex login" in text) is not beside, frames[0]
    if beside:  # a fix's wrapped rest stays under the fix, in the pane
        rest = [r for r in frames[0] if r.strip().startswith("login") and "codex" not in r]
        fix = next(r for r in frames[0] if "codex login" in r)
        assert rest and all(r.index("login") == fix.index("codex") for r in rest), frames[0]


def test_a_page_keeps_its_answers_when_the_window_lists_only_some_steps(monkeypatch):
    """A short window lists the steps around the current one: an answer at a step off the list must be on the page."""
    import dataclasses

    many = dataclasses.replace(STEPS, rows=[("done", f"Step {i}", f"answer {i}") for i in range(12)] + [("now", "Summary", "")])
    frames = fake_keys(monkeypatch, [], 100, 16)
    with terminal.framed("H", "", steps=many):
        terminal.page(["Ready", "  ✓ answer 0 · answer 1"], beside=["Ready"])
    text = "\n".join(frames[0])
    assert "Step 0" not in text and "✓ answer 0 · answer 1" in text, frames[0]
    long = dataclasses.replace(STEPS, rows=[("done", "HarmonyOS tools", "Command Line Tools 26.0.0.865 in a folder"),
                                            ("now", "Summary", "")])
    frames = fake_keys(monkeypatch, [], 80, 24)  # an answer too long for its step's row: whole under it, never cut
    with terminal.framed("H", "", steps=long):
        terminal.page(["Ready", "  ✓ the answers"], beside=["Ready"])
    text = "\n".join(frames[0])
    assert "Command Line Tools 26.0.0.865 in a" in " ".join(text.split()) and "…" not in text, frames[0]
    assert "✓ the answers" not in text, frames[0]


LINK = "https://developer.huawei.com/consumer/en/download/command-line-tools"


@pytest.mark.parametrize("height, beside", [(30, True), (16, False)])
def test_a_steps_frames_choices_are_whole(monkeypatch, height, beside):
    """Choices that differ only at their end stay apart: long ones wrap, and a list too tall goes plain, never cut."""
    homes = [f"/home/someone/very/long/folder/names/in/a/row/jdk-21.0.{n}" for n in (5, 8)]
    frames = fake_keys(monkeypatch, ["enter"], 80, height)
    with terminal.framed("H", "Esc: skip", steps=STEPS):
        assert terminal.menu("Which Java?", [f"Java 21 in {h}" for h in homes] + [f"Java {n}" for n in range(8, 14)],
                             link=LINK) == 0
    rows = frames[0]
    assert LINK in rows, rows  # longer than the pane: whole on a row of its own, to copy or click
    assert any(r.startswith("✓ Language") for r in rows) is beside, rows
    assert all(h in "".join("".join(rows).split()) for h in homes) and all(terminal._width(r) <= 80 for r in rows), rows
    assert all(f"Java {n}" in " ".join(rows) for n in range(8, 14)), rows


@pytest.mark.parametrize("width, height", [(120, 30), (80, 24), (72, 16)])
def test_browse_shows_the_row_under_the_cursor_and_only_shows(monkeypatch, width, height):
    """`harmonify list` browses rows with a detail pane; Enter does nothing, PgDn pages, Esc leaves the rows printed."""
    frames = fake_keys(monkeypatch, ["down", "enter", "o", "pagedown", "up", "up", "esc"], width, height)
    kept: list[list[str]] = []
    monkeypatch.setattr(canvas, "close", lambda keep=(): kept.append(list(keep)))
    asked = []
    reads = []
    rows = [("● Notes_20261204-091200", "started 2 h ago"), ("‖ apps-android-wikipedia_20261203-101500", "yesterday"),
            ("‖ apps-android-wikipedia_20261130-083000", "Nov 30")]
    left_on = terminal.browse(
        "Migrations", "~/Projects", lambda: ["1 running", "2 stopped"], "Migrations", lambda: reads.append(1) or rows,
        lambda i, columns: [f"detail of row {i}", *(f"line {n} of row {i}" for n in range(40 if i == 1 else 2))],
        hint=["↑↓: choose"], more="PgDn: the rest", leave="Esc: leave",
        on={"o": ("O: open its folder", lambda i: asked.append(i) or f"opened row {i}"),
            "r": ("R: open its report", lambda i: None)})
    assert left_on == 2 and len(reads) > 1  # read again while it is up (the test's clock: 10 s a key)
    assert "101500" in "\n".join(frames[0]) and "083000" in "\n".join(frames[0])  # one app's two runs stay apart
    first, down, opened, paged, _, last = ("\n".join(f) for f in frames)  # six draws: Enter changed nothing
    assert all(terminal._width(row) <= width and len(f) < height for f in frames for row in f), frames
    assert "detail of row 0" in first and "detail of row 1" in down
    assert asked == [1] and "opened row 1" in opened and "opened row 1" not in paged
    assert "PgDn: the rest" in down and "PgDn" not in first  # named only for a detail taller than its pane
    assert "line 39 of row 1" not in down and "detail of row 1" not in paged and "of row 1" in paged
    seen, after = ([int(n) for n in re.findall(r"line (\d+) of row 1", f)] for f in (opened, paged))
    assert min(after) <= max(seen) + 1 < max(after), (opened, paged)  # PgDn skips no row
    assert "detail of row 2" in last  # up from the first row: the last one
    assert kept[-1] == []  # nothing of the page stays: the command prints its lines after it
    pasted = fake_keys(monkeypatch, ["f", "o", "o", "o", "esc"], width, height)  # "foo" pasted, then o typed
    monkeypatch.setattr(canvas, "close", lambda keep=(): None)
    behind = iter([True, True, True, True, False, False, False, False, False, False])  # asked twice a key
    monkeypatch.setattr(terminal.keys, "_ready", lambda fd, timeout: next(behind))
    terminal.browse("Migrations", "~/" + "long/" * 30 + "Projects", lambda: ["1 running"], "Migrations",
                    lambda: [("● Notes_1", "")], lambda i, columns: ["detail"],
                    on={"o": ("O: open its folder", lambda i: asked.append("pasted"))})
    assert asked.count("pasted") == 1 and all(terminal._width(row) <= width for f in pasted for row in f), (asked, pasted)


@pytest.mark.parametrize("platform, display, opener, opens", [
    ("linux", ":0", "/usr/bin/xdg-open", True), ("linux", "", "/usr/bin/xdg-open", False),  # no display: nothing opens
    ("linux", ":0", None, False), ("darwin", "", "/usr/bin/open", True)])
def test_open_link_opens_a_folder_with_the_systems_own_opener(monkeypatch, tmp_path, platform, display, opener, opens):
    """The list's O key opens a folder with the system's opener, or says where it is when nothing can open it."""
    started = []
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("DISPLAY", display)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(terminal.shutil, "which", lambda name: opener)
    code = [0]
    monkeypatch.setattr(terminal.subprocess, "Popen", lambda argv, **kw: started.append((argv, kw)) or
                        types.SimpleNamespace(wait=lambda timeout: code[0]))
    said = terminal.open_link(str(tmp_path))
    assert (said is None) is opens and bool(started) is opens
    code[0] = 4  # the opener says it could not: the line names the place
    assert tmp_path.name in terminal.open_link(str(tmp_path))
    if opens:
        assert started[0][0] == [opener, str(tmp_path)] and started[0][1]["start_new_session"]
    else:
        assert tmp_path.name in said


@pytest.mark.parametrize("width, height", [(100, 24), (50, 12), (30, 8)])
def test_a_settings_list_keeps_the_choice_under_the_cursor_and_a_refusal_in_view(monkeypatch, width, height):
    """In a small window `harmonify config` keeps the choice under the cursor and a refusal in view."""
    monkeypatch.setenv("NO_COLOR", "1")
    rows = [(f"Setting {i}", [f"value {i}"], "(changed)" if i == 3 else "", f"About setting {i}. " * 4, False,
             [f"choice {k} of a setting with a long name" for k in range(6)] if i == 3 else [], 0, False)
            for i in range(12)]
    warning = "a saved value isn't used: " + "its reason, in words that need more than one row " * 2
    rows[0][1].append("! " + warning)
    frames = fake_keys(monkeypatch, ["down", "down", "down", "enter", "up", "enter"], width, height)
    words = dict.fromkeys(("search", "type", "none", "move", "change", "select", "close", "back", "clear"), "w")
    with terminal.framed("", ""):
        terminal.note("refused: a migration is running\nstop it first\nthen change this", err=True)
        picked = terminal.settings("Settings", lambda: rows, words=words, count=lambda n, total: f"{n} of {total}",
                                   more=lambda n: f"{n} more")
    assert picked == (3, 5, "")  # Up from the first choice: the last one
    if height >= 24:  # a warning under its row: whole, its rows hung under its text, never cut
        assert "! " + warning.strip() in " ".join(row.strip() for row in frames[0]), frames[0]
    for frame in frames:
        assert len(frame) < height and all(terminal._width(row) < width for row in frame), frame
        assert any("then change this" in row for row in frame), frame
    assert any(row.lstrip().startswith(">○ choice 5") for row in frames[-1]), frames[-1]
    if height >= 24:  # the row whose choices these are stays over them when it and the one under the cursor fit
        assert any(row.startswith(" Setting 3") or row.startswith(">Setting 3") for row in frames[-1]), frames[-1]
    if width >= 50:  # a choice too long for the value's column moves left before it is cut
        assert any("choice 5 of a setting with a long name" in row for row in frames[-1]), frames[-1]
    assert any("value 3"[:5] in row and row.startswith(">") for row in frames[2]), frames[2]  # its value, not only the mark


def test_a_paste_into_a_searching_page_types_no_enter(monkeypatch):
    """A paste into a searching page never types Enter; a paste answering a question still enters it."""
    from textual import events

    for mode, keys in (("text", list("awakex")), (True, [*"awake", "enter", "x"]), (False, [])):
        monkeypatch.setattr(canvas, "pastes", mode)
        canvas._take(None, events.Paste("awake\nx"))  # type: ignore[arg-type]
        typed = list(iter(lambda: canvas.read_key(0), None))
        assert typed == keys, (mode, typed)


def test_a_steps_frame_leaves_no_key_line_once_answered(monkeypatch):
    """A steps frame's key line goes once the question is answered, so what prints next follows the screen."""
    frames = fake_keys(monkeypatch, ["enter"], 100, 30)
    kept: list[list[str]] = []
    monkeypatch.setattr(canvas, "close", lambda keep=(): kept.append(list(keep)))
    with terminal.framed("H", "Esc: skip", steps=STEPS):
        assert terminal.confirm("Go on?", default=True) is True
    assert len(frames[0]) == 29 and "Esc: skip" in frames[0][-1]
    left = [re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", row) for row in kept[-1]]
    assert any("Go on?" in row for row in left) and not any("Esc: skip" in row for row in left), left
    assert left[-1].strip(), left


def test_wrap_breaks_chinese_between_characters():
    """Chinese wraps between characters to fill each row, keeps Latin words whole, and no row starts with closing marks."""
    said = "它使用您的 ChatGPT 套餐。您套餐的条款适用于此，请确认条款允许这种使用（harmonify 会在每次会话前检查）。"
    for width in range(16, 70):
        rows = terminal.wrap(said, width, "  ")
        assert all(terminal._width(row) <= width for row in rows), (width, rows)
        assert not any(row.strip()[0] in "，。）" for row in rows), (width, rows)
        assert sum("ChatGPT" in row for row in rows) == 1 and sum("harmonify" in row for row in rows) == 1, (width, rows)
        assert all(terminal._width(row) >= width - 10 for row in rows[:-1]), (width, rows)  # filled, not ragged
    assert terminal.wrap("打开设置（关于手机）", 10) == ["打开设置", "（关于手", "机）"]  # no row ends with an opening bracket
    assert terminal.wrap("空格和 - _ . ( ) @ 的文件夹", 15) == ["空格和 - _ .", "( ) @ 的文件夹"]  # nor at a space
    assert terminal.wrap("alpha ( longword", 8) == ["alpha (", "longword"]  # unless that would cut a word that fits
    assert terminal._rows("1. Open Settings and tap the build number", 22) == \
        ["1. Open Settings and", "   tap the build", "   number"]  # a numbered step's rest under its text


def test_framed_yes_no_is_a_menu_without_countdown(monkeypatch):
    frames = fake_keys(monkeypatch, ["enter"])
    with terminal.framed("H", "Esc: skip"):
        assert terminal.confirm("Q?", default=False, timeout=5, details="LONG") is False
    text = "\n".join(frames[0])
    assert "1  Yes" in text and "2  No" in text and "[y/N]" not in text and "left)" not in text
    assert "LONG" not in text and "? tells you more" in frames[0][-1]


def test_question_block_layout(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    screen = on_screen(monkeypatch, ["enter"])
    assert terminal.confirm("Go on?", default=True, warn=["It sends your code."], esc_cancels=False,
                            hint="asked once") is True
    rows = screen.shots[0]
    assert [plain(row).strip() for row in rows] == ["", "Go on?", "", "· It sends your code.", "", "1  Yes", "2  No", "",
                                                   f"{t('term.keys.menu')}    asked once"]
    assert "\x1b[1m" in rows[1] and "\x1b[7m" in rows[5] and "\x1b[7m" not in rows[6]
    assert not any("[y/" in row.lower() for shot in screen.shots for row in shot)


def test_answered_question_shrinks_to_one_line(monkeypatch):
    """The block goes; its one ✓ line lines up with a fact's (`answered`)."""
    screen = on_screen(monkeypatch, ["enter"])
    terminal.answered("Android project", "~/code/Notes")
    assert terminal.confirm("If the Android build fails, may the AI fix it?", default=True, warn=["It reads keys."],
                            done="AI fixes Android build") is True
    assert [plain(row) for row in screen.rows if row] == ["✓ Android project         ~/code/Notes",
                                                          "✓ AI fixes Android build  Yes"]


def test_timed_question_shrinks_to_its_default(monkeypatch):
    """A timed question left moved away takes its default and the ✓ line shows it; `unanswered` is returned instead."""
    screen = on_screen(monkeypatch, ["down", None])
    assert terminal.confirm("Test?", default=True, timeout=15, esc_cancels=False, done="Test account") is True
    assert t("term.countdown_hint", answer="Yes", time="0:15") in plain(screen.shots[0][-1])
    assert [plain(row) for row in screen.rows if row] == ["✓ Test account            Yes"]
    screen = on_screen(monkeypatch, [None])
    assert terminal.confirm("Test?", default=False, timeout=5, esc_cancels=False, done="Test account",
                            unanswered=None) is None
    assert [plain(row) for row in screen.rows if row] == ["✓ Test account            No"]


@pytest.mark.parametrize("ask", ["?", "\uff1f"])
def test_question_more_toggles_with_question_mark(monkeypatch, ask):
    screen = on_screen(monkeypatch, [ask, ask, "enter"])
    assert terminal.menu("Pick", ["a", "b"], more="BACKGROUND TEXT") == 0
    shown = ["\n".join(map(plain, shot)) for shot in screen.shots[:3]]
    assert "BACKGROUND TEXT" not in shown[0] and "BACKGROUND TEXT" in shown[1] and "BACKGROUND TEXT" not in shown[2]
    assert f"{t('term.more')}    {t('term.esc')}" in shown[0]


def test_a_warning_broken_at_its_meaning_hangs_under_its_text(monkeypatch):
    screen = on_screen(monkeypatch, ["1"])
    terminal.confirm("Use this phone?", default=None, esc_cancels=False, hint="asked once per phone",
                     warn=["Anything on it may be shown to the AI and sent to OpenAI:\nuse a phone with no personal data."])
    rows = [plain(row) for row in screen.shots[0]]
    at = rows.index("  · Anything on it may be shown to the AI and sent to OpenAI:")
    assert rows[at + 1] == "    use a phone with no personal data."
    assert plain(screen.shots[0][-1]).endswith("    asked once per phone")  # shown though Esc does nothing


def test_question_taller_than_the_window_is_drawn_once(monkeypatch):
    """A question taller than the window prints what doesn't fit once above and redraws only the rest."""
    screen = on_screen(monkeypatch, ["?", "down", "?", "up", "enter"], width=80, height=12)
    terminal.confirm("Use this phone for migrations?", default=True, timeout=100, esc_cancels=False,
                     warn=["Anything on it may be shown to the AI.", "harmonify replaces apps on it."],
                     details="\n".join(f"Background line {i}." for i in range(6)), done="Phone")
    every = [plain(row) for row in screen.rows]
    assert not any("Use this phone" in row for row in every), every  # shrunk, and no copy left in the scrollback
    assert every.count("  Background line 0.") == 1, every
    assert any(row.startswith("✓ Phone") for row in every)
    assert all(len(shot) - next(i for i, row in enumerate(shot) if "Use this phone" in row) <= 12
               for shot in screen.shots if any("Use this phone" in row for row in shot))


FOOT = [(32, ["keep the window open"]), (30, ["don't open Studio"]), (100, ["Ctrl+C twice: stop", "continue later"])]


def _under(monkeypatch, top_rows=12):
    """A live screen whose top (title, steps) takes up to `top_rows` rows, with migrate's three footer lines; its
    first step and its footer's first line say the width they were drawn for."""
    monkeypatch.setattr(terminal, "under", terminal.Under(
        lambda width, rows: [f"step {i}" + (f" at {width}" if i == 0 else "") for i in range(min(rows, top_rows))],
        lambda width: [(FOOT[0][0], [f"{FOOT[0][1][0]} at {width}"]), *FOOT[1:]]))


def test_a_typed_line_never_draws_wider_than_the_window(monkeypatch):
    """A typed line never draws wider than the window at any width, so no redraw drifts down a row."""
    for width in range(28, 101):
        screen = on_screen(monkeypatch, [*"tester@example.com", "enter"], width=width, height=30)
        assert terminal.text(t("start.account_user"), none="x") == "tester@example.com"
        wide = [plain(row) for shot in list(screen.shots) for row in shot if terminal._width(plain(row)) >= width]
        assert not wide, (width, wide)


def test_a_question_under_the_live_screen_gets_the_rows_it_needs(monkeypatch):
    """Under the live screen the tallest question gets its rows: the footer gives way first, then the top."""
    from harmonify.devices import matching

    screen = on_screen(monkeypatch, [None, "?", "1"], width=80, height=24)
    _under(monkeypatch)
    question = t("device.confirm", kind=t("device.kind.harmonyos"), serial="ABC0000B00001234", model="Mate 60")
    assert terminal.confirm(question, default=None, details=matching.confirm_why("harmonyos", "OpenAI"),
                            warn=matching.confirm_warnings("harmonyos", "OpenAI"), yes=t("device.confirm_yes"),
                            hint=t("device.confirm_hint"), esc_cancels=False) is True
    for shot in screen.shots[:2]:  # before and after `?`
        rows = [plain(row) for row in shot]
        assert len(rows) <= 24 and rows[0] == "step 0 at 79" and rows[-2:] == FOOT[2][1], rows
        block = [row for row in rows if row.startswith(" ┃")]
        assert " ┃   1  " + t("device.confirm_yes") in [r.rstrip() for r in block], rows
        assert " ┃   2  " + t("term.no") in [r.rstrip() for r in block], rows
    assert len(screen.shots[0]) >= 23  # the top took what was left
    more = [plain(row).rstrip() for row in screen.shots[2]]  # after `?`: the start of its text, cut before the options
    start = next(i for i, row in enumerate(more) if row.startswith(" ┃ The AI uses this phone's screen"))
    cut = next(i for i in range(start, len(more)) if more[i].endswith("…"))
    assert more[cut + 1] == " ┃", more


def test_a_resize_during_a_question_under_the_live_screen_redraws_it_whole(monkeypatch):
    """A window resized during a question under the live screen redraws it whole for the new size."""
    size = [os.terminal_size((100, 30))]
    screen = on_screen(monkeypatch, [None, "down", "enter"], width=100, height=30)
    monkeypatch.setattr(terminal.shutil, "get_terminal_size", lambda *a, **k: size[0])
    _under(monkeypatch, top_rows=4)  # room for the footer's first line too
    options = [f"option {i}" for i in range(5)]

    def read_key(fd, timeout, keys=iter([None, "down", "enter"])):
        size[0], screen.height = os.terminal_size((80, 20)), 20  # resized after the first draw
        return next(keys)

    monkeypatch.setattr(terminal.keys, "read_key", read_key)
    assert terminal.menu("Which variant should harmonify build?", options, default=0, esc_cancels=False) == 1
    rows = [plain(row) for row in screen.shots[1]]
    assert [plain(row) for row in screen.shots[0]][0] == "step 0 at 99"
    rows = rows[max(i for i, row in enumerate(rows) if row.startswith("step 0")):]  # the window, under the old rows
    assert len(rows) <= 20 and rows[0] == "step 0 at 79" and "keep the window open at 79" in rows, rows
    assert all(any(o in row for row in rows) for o in options), rows


def test_a_question_block_can_show_each_options_description_under_it(monkeypatch):
    """With `spread` each option's description shows under it, wrapped; a short window shows the options alone."""
    about = ["You and the AI go through them one at a time. " * 3, "harmonify works through what it can.", ""]
    options = ["Interactively", "Automatically", "Leave it"]
    for width, height, spread in ((80, 30, True), (80, 10, True), (80, 30, False)):
        screen = on_screen(monkeypatch, ["enter"], width, height)
        assert terminal.menu("Work on the open issues now?", options, about=about, spread=spread) == 0
        rows = [plain(row).rstrip() for row in screen.shots[0]]
        at = [next(i for i, row in enumerate(rows) if row.endswith(f"{k}  {o}")) for k, o in enumerate(options, 1)]
        said = [i for i, row in enumerate(rows) if "one at a time" in row or "works through" in row]
        if spread and height == 30:
            assert at[0] < said[0] and said[-2] < at[1] < said[-1] < at[2], rows
            assert len(said) > 2 and all(len(row) <= 79 for row in rows), rows  # wrapped, never cut
        else:
            assert not said and len(rows) <= height, rows


def test_a_typed_question_block_says_what_no_answer_means(monkeypatch):
    """A typed question block's countdown says what no answer means, never "harmonify will use: None"."""
    screen = on_screen(monkeypatch, ["enter"])
    assert terminal.secret(t("access.ask", name="ghToken"), timeout=300, title=t("access.intro", host="h", code=401),
                           none=t("access.none")) == ""  # Enter alone: no login
    shown = " ".join(plain(row) for row in screen.shots[0])
    assert t("term.countdown_hint", answer=t("access.none"), time="5:00") in shown and "None" not in shown, shown


def test_a_step_line_gives_way_to_its_check_line(monkeypatch, capsys):
    """In a terminal a step's line gives way to its ✓ line unless something was said meanwhile; piped, both stay."""
    screen = on_screen(monkeypatch, [])
    with terminal.working("Checking this computer…"):
        pass
    terminal.answered("This computer", "Ready")
    with pytest.raises(KeyboardInterrupt), terminal.working("Checking the phone…"):  # Ctrl+C: erased as well
        raise KeyboardInterrupt
    with terminal.working("Copying your project…"):
        print("skipped a link")
    assert [plain(row) for row in screen.rows if row] == ["✓ This computer           Ready",
                                                          "Copying your project…", "skipped a link"]
    monkeypatch.undo()
    monkeypatch.setattr(terminal, "is_interactive", lambda: False)
    with terminal.working("Checking this computer…"):
        pass
    terminal.answered("This computer", "Ready")
    assert capsys.readouterr().out == "Checking this computer…\n✓ This computer           Ready\n"


def test_a_step_line_wider_than_the_window_is_erased_whole(monkeypatch):
    """A step's text the window wraps onto 3 rows (2 of them wide characters): all 3 are erased, not just the last."""
    on_screen(monkeypatch, [], width=20)
    erased = []
    monkeypatch.setattr(terminal, "_write", erased.append)
    with terminal.working("x" * 25 + "检查" * 4):  # 25 + 16 columns
        pass
    assert erased == ["\r\x1b[3A\x1b[J"]


def test_question_block_without_a_terminal_refuses_as_before(monkeypatch, capsys):
    """A pipe or CI: nothing waits for a key and nothing is drawn; the valid answers are named."""
    monkeypatch.setattr(terminal, "is_interactive", lambda: False)
    with pytest.raises(terminal.NotATerminal) as e:
        terminal.confirm("Go on?", default=True, warn=["It sends your code."], done="Go", timeout=5)
    assert e.value.choices == ("Yes", "No")
    with pytest.raises(terminal.NotATerminal) as e:
        terminal.menu("Pick", ["a", "b", "c"], disabled={1}, warn=["W"])
    assert e.value.choices == ("a", "c") and capsys.readouterr().out == ""


def test_question_block_without_colour(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    screen = on_screen(monkeypatch, ["down", "enter"])
    assert terminal.menu("Pick", ["a", "b"], warn=["W"], done="Picked") == 1
    assert not any("\x1b" in row for shot in screen.shots for row in shot)
    assert [row.strip() for row in screen.shots[1] if row.strip()[:1] in ("1", "2", ">")] == ["1  a", "> 2  b"]
    assert [row for row in screen.rows if row] == ["✓ Picked                  b"]


def test_question_block_fits_80_columns_in_chinese(monkeypatch):
    from harmonify import config, messages

    config.set_value("language", "zh")
    messages.language.cache_clear()
    screen = on_screen(monkeypatch, ["?", None], width=80)
    terminal.answered("迁移文件夹", "~/harmonify-migrations/" + "很长的应用名称" * 12)
    terminal.confirm("如果 Android 构建失败，AI 可以修复它吗？" * 3, default=True, timeout=15, esc_cancels=False,
                     warn=["它会读取您构建文件中的密码和密钥，并将其发送给 OpenAI。" * 3], details="背景说明。" * 30,
                     done="AI 修复 Android 构建")
    widest = max(terminal._width(plain(row)) for shot in screen.shots for row in shot)
    assert widest <= 80 and any("0:15" in "".join(map(plain, shot)) for shot in screen.shots), widest


@pytest.mark.parametrize("ask", ["?", "\uff1f"])  # the full-width one: Shift+/ under a Chinese input method
def test_o_and_question_mark_only_on_an_empty_box(monkeypatch, ask):
    opened = []
    monkeypatch.setattr(terminal, "open_link", lambda target: opened.append(target))
    frames = fake_keys(monkeypatch, [ask, "O", "a", "o", ask, "enter"])
    with terminal.framed("H", "Esc: skip"):
        assert terminal.text("Path?", link="https://example.com/d", more="LONG TEXT") == "ao" + ask
    assert opened == ["https://example.com/d"]
    assert any("LONG TEXT" in line for line in frames[1])
    after_a = "\n".join(next(f for f in frames if "> a" in f))
    assert "? tells you more" not in after_a and "Press O" not in after_a


def test_o_opens_both_links(monkeypatch):
    opened = []
    monkeypatch.setattr(terminal, "open_link", lambda target: opened.append(target))
    frames = fake_keys(monkeypatch, ["O", "esc"])
    with terminal.framed("H", "Esc: later"):
        assert terminal.wait("Waiting", lambda: None, link=("https://a/en", "https://a/cn"), esc="Esc: later") is None
    assert opened == ["https://a/en", "https://a/cn"]
    shown = "\n".join(frames[0])
    assert "https://a/en" in shown and "https://a/cn" in shown and t("term.press_o.both") in shown


def test_o_without_a_display_says_copy_the_link(monkeypatch):
    import webbrowser
    monkeypatch.setattr(terminal.sys, "platform", "linux")
    for var in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: pytest.fail("a console browser would take the terminal"))
    assert terminal.open_link("https://example.com") == t("term.no_browser")


def test_short_path_in_sentences(monkeypatch, tmp_path):
    from harmonify.system import host
    home = tmp_path / "home"
    monkeypatch.setattr(terminal.sys, "platform", "linux")
    assert terminal.short_path(home / "HarmonifyProjects") == "~/HarmonifyProjects"
    monkeypatch.setattr(terminal.sys, "platform", "win32")
    monkeypatch.setattr(host, "downloads_dir", lambda: tmp_path / "OneDrive" / "Downloads")
    assert terminal.short_path(tmp_path / "OneDrive" / "Downloads") == t("term.downloads")
    assert str(home) not in terminal.short_path(home / ".jdks" / "jdk-17")


def test_wrap_keeps_the_spaces_as_written():
    """Wrapping keeps written spaces, and never breaks an escaped character or a path after its backslash."""
    from harmonify.terminal import blocks

    assert terminal.wrap("harmonify setup  ·  1 of 13  ·  AI", 99) == ["harmonify setup  ·  1 of 13  ·  AI"]
    assert terminal.wrap("  ✗ Sign in      codex login", 99) == ["  ✗ Sign in      codex login"]
    assert terminal.wrap("aaaa bbbb  cccc", 10) == ["aaaa bbbb", "cccc"]
    escaped = [terminal.printable(c) for c in "\x1b\u202e\U000e0041"]  # a renamed folder's name, as status shows it
    path = "C:\\Users\\someone\\HarmonifyProjects\\Cool" + "".join(escaped) + "_20261109-100000"
    for width in range(2, 80):
        for rows in (blocks.wrapped(path, width), terminal.wrap(path, width),  # broken after separators; only cut
                     [r[4:] for r in terminal.wrap(path, width + 4, "    ")]):  # hung under a label, as status's rows
            assert max(map(len, rows)) <= width, (width, rows)
            assert all(any(e in row for row in rows) for e in escaped if len(e) <= width), (width, rows)


def test_a_wrapped_point_goes_on_under_its_text():
    """A wrapped point starts 4 columns in, never at column 0, and a summary fix too long for its row moves down whole."""
    rows = terminal._rows("  · " + "word " * 20, 40)
    assert len(rows) > 1 and rows[0].startswith("  · word") and all(r.startswith("    w") for r in rows[1:])
    fix = "close DevEco Studio or Android Studio, then harmonify doctor"
    line = f"  ✗ Another program is using the phone connection  {fix}"
    assert terminal._rows(line, 99, [fix]) == ["  ✗ Another program is using the phone connection", "    " + fix]
    rows = terminal._rows(f"  ✗ Signing files expire soon  {fix}", 40, [fix])  # a fix wider than any row
    assert all(w in fix.split() for r in rows[1:] for w in r.split()), rows  # broken at spaces, no word cut


def test_small_window_keeps_the_options_and_footer(monkeypatch):
    frames = fake_keys(monkeypatch, ["enter"], width=80, height=12)
    with terminal.framed("H", "Esc: skip"):
        terminal.menu("Q?", [f"opt {i}" for i in range(6)], why=["w" * 150, "v" * 150])
    last = frames[-1]
    assert len(last) <= 12 and any("opt 0" in line for line in last) and "Esc: skip" in last[-1]
    assert any("Q?" in line for line in last)


@pytest.mark.posix
def test_pasted_path_starting_with_o_is_typed_not_opened(tmp_path):
    """A paste starting with `o` that arrives in two pieces is typed, never taken as the open key."""
    pre = ("import select, sys\nfrom harmonify import terminal\nfrom harmonify.terminal import canvas\n"
           "terminal.open_link = lambda target: 1 / 0\n"
           "frame = terminal.framed('H', 'Esc: skip')\nframe.__enter__()\n"  # kept: a temporary would be collected
           "hand_over, first = canvas._key, []\n"
           "def held(name):\n    hand_over(name)\n    if not first:\n        first.append(name)\n"
           "        sys.__stdout__.write('FIRST-KEY')\n        sys.__stdout__.flush()\n"
           "        select.select([0], [], [], 0.5)\n"  # until the rest of the paste can be read
           "canvas._key = held")

    def paste(fd, pid, screen):
        os.write(fd, b"o")
        while b"FIRST-KEY" not in screen:
            assert select.select([fd], [], [], 20)[0], screen  # a key that never arrives fails, never hangs
            screen += os.read(fd, 4096)
        os.write(fd, b"ld/tools.zip\r")

    answer, same, screen = ask(tmp_path, "terminal.text('Path?', link='https://x')", "Path?", paste, pre=pre)
    assert (answer, same) == ("old/tools.zip", True), screen

# On Windows the child runs on a console of its own (hidden): it types into it with WriteConsoleInputW, once each
# question shows (a question drops the keys typed before it, and loads Textual first), and writes what came back to a
# file.
CONSOLE_CHILD = r"""
import ctypes, json, os, sys, traceback
from ctypes import wintypes
from harmonify import terminal
from harmonify.system import win32
from harmonify.terminal import canvas, keys, screen

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.WriteConsoleInputW.argtypes = (wintypes.HANDLE, ctypes.POINTER(win32._InputRecord), wintypes.DWORD,
                                   wintypes.LPDWORD)
waiting = []  # the next question's keys

def later(*keys):  # (character, virtual key) pressed and released, once the next question shows
    records = (win32._InputRecord * (2 * len(keys)))()
    for i, (char, vk) in enumerate(keys):
        for j, down in enumerate((1, 0)):
            e = records[2 * i + j]
            e.EventType, e.Event.bKeyDown, e.Event.wRepeatCount, e.Event.wVirtualKeyCode = 1, down, 1, vk
            e.Event.uChar = char
    waiting.append(records)

def show(*args, shown=canvas.show, **kwargs):
    shown(*args, **kwargs)
    while waiting:
        records = waiting.pop()
        k32.WriteConsoleInputW(win32._os_handle(0), records, len(records), ctypes.byref(wintypes.DWORD()))

canvas.show = show

def chars(text):  # one key event per UTF-16 unit: a character outside the BMP is two
    raw = text.encode("utf-16-le", "surrogatepass")
    return [(chr(int.from_bytes(raw[i:i + 2], "little")), 0) for i in range(0, len(raw), 2)]

out, results = sys.argv[1], {}
import faulthandler
faulthandler.dump_traceback_later(50, file=open(out + ".log", "w", encoding="utf-8"))  # where it hangs, if it does
try:
    before = win32.console_mode(0)
    later(("\0", win32.VK_DOWN), ("\0", win32.VK_DOWN), ("\r", 0x0D))
    results["menu"] = terminal.menu("Pick", ["a", "b", "c", "d"])
    later(*chars("C:\\项目x"), ("\b", 8), ("\b", 8), *chars("目\U0001F600"), ("\r", 0x0D))
    results["text"] = terminal.text("Path: ")
    later(("\x03", 0x43))
    try:
        terminal.text("Path: ")
    except KeyboardInterrupt:
        results["ctrl_c"] = win32.console_mode(0) == before
    hooked = []
    later(("\x03", 0x43), ("1", 0x31))
    results["hooked"] = [terminal.confirm("Go?", default=None, hook=lambda key: hooked.append(
        (key, win32.console_mode(0) & (win32.PROCESSED_INPUT | win32.QUICK_EDIT | win32.ECHO_INPUT)))), hooked,
        win32.console_mode(0) == before]
    with keys.cbreak(0, signals=False):  # the live screen's mode: a question under it without a hook (signing's)
        later(("\x03", 0x43), ("1", 0x31))
        results["nested"] = terminal.confirm("Go?", default=None)
    asked = lambda hook: (later(("1", 0x31)), terminal.confirm("Go?", default=None, hook=hook))[1]
    with screen.Live(lambda width, height, notice: ["Migrating"], "stop?", top=lambda width, rows: ["Migrating"],
                     foot=lambda width: [(0, ["Ctrl+C: stop"])]) as live:  # the screen up, a pause's question on it
        results["on_screen"] = [live.asking(asked, block=True), win32.console_mode(0) & win32.QUICK_EDIT]
    results["on_screen"].append(win32.console_mode(0) == before)
except BaseException:
    results["error"] = traceback.format_exc()
with open(out, "w", encoding="utf-8") as f:
    json.dump(results, f)
"""


def on_own_console(tmp_path, script, *args):
    """Runs `script` on a new, hidden console; returns the JSON it wrote to its first argument."""
    out = tmp_path / "console.json"
    hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
    p = subprocess.Popen([sys.executable, "-I", "-c", script, str(out), *args],
                         creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=hidden)  # type: ignore[attr-defined]
    try:
        code = p.wait(60)
    except subprocess.TimeoutExpired:
        code = "still running after 60 s"
    finally:
        p.kill()
    deadline = time.monotonic() + 30  # a child killed outright leaves the writing to a process it started
    while True:
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # not there yet, or not written whole
            if time.monotonic() >= deadline:  # what the scripts noted (console.json.log) says where it stopped
                log = out.with_name(out.name + ".log")
                said = log.read_text(encoding="utf-8") if log.exists() else "no notes"
                raise AssertionError(f"nothing written; the child ended with {code}; notes: {said}") from None
            time.sleep(0.1)


@pytest.mark.windows
def test_windows_console_keys(tmp_path):
    """Windows console key events read as terminal keys, and Ctrl+C, echo and QuickEdit come back as they were."""
    results = on_own_console(tmp_path, CONSOLE_CHILD)
    assert "error" not in results, results.get("error")
    assert results["menu"] == 2 and results["text"] == "C:\\项目\U0001F600" and results["ctrl_c"] is True
    assert results["hooked"] == [True, [["ctrl-c", 0]], True]
    assert results["nested"] is True  # one Ctrl+C there never stops the run (POSIX ignores it there too)
    assert results["on_screen"] == [True, 0, True]


@pytest.mark.windows
def test_windows_nul_and_the_git_bash_window(tmp_path, monkeypatch):
    """NUL and Git Bash's own window are no console: nothing is asked, and Git Bash is told where to type instead."""
    import ctypes

    with open(os.devnull, encoding="utf-8") as nul_in, open(os.devnull, "w", encoding="utf-8") as nul_out:
        monkeypatch.setattr(sys, "stdin", nul_in)
        monkeypatch.setattr(sys, "stdout", nul_out)
        assert nul_in.isatty() and not terminal.is_interactive()
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateNamedPipeW.restype = ctypes.c_void_p
    k32.CreateNamedPipeW.argtypes = (ctypes.c_wchar_p, *[ctypes.c_uint32] * 6, ctypes.c_void_p)
    # the line names Windows Terminal (whose shell may be cmd.exe or PowerShell) or PowerShell: one line both
    # read back, else one for each (Git Bash's double quotes end at a trailing backslash, take \\ as one and ! as a
    # history event, so no shell's form serves all three there). Each line goes through its real shell. Windows
    # PowerShell 5.1 puts a value with whitespace (an ideographic space too) in double quotes as it is: the backslashes
    # ending it are doubled
    argv = ["migrate", "C:\\", "--apk", "C:\\Amp&Co.apk", "\\\\nas\\Team Apps\\Cool App", "a!b", "C:\\My Project\\",
            "C:\\我的\u3000项目\\\\"]
    each = {"powershell": "migrate 'C:\\' --apk 'C:\\Amp&Co.apk' '\\\\nas\\Team Apps\\Cool App' 'a!b' "
                          "'C:\\My Project\\\\' 'C:\\我的\u3000项目\\\\\\\\'",
            "cmd": 'migrate "C:\\\\" --apk "C:\\Amp&Co.apk" "\\\\nas\\Team Apps\\Cool App" "a!b" "C:\\My Project\\\\" '
                   '"C:\\我的\u3000项目\\\\\\\\"'}
    one = ["migrate", "C:\\My Project", "--apk", "C:\\Amp&Co.apk"]
    for args, name, said in (
            (argv, "msys-1888ae32e00d56aa-pty0-from-master", t("term.mintty_shells", **each)),
            (one, "msys-1888ae32e00d56aa-pty1-from-master",
             t("term.mintty", command='migrate "C:\\My Project" --apk "C:\\Amp&Co.apk"')),
            (argv, "harmonify-test-pty0-from-master", t("term.need_terminal", command="migrate"))):
        monkeypatch.setattr(sys, "argv", ["harmonify", *args])
        server = k32.CreateNamedPipeW(f"\\\\.\\pipe\\{name}", 3, 0, 1, 4096, 4096, 0, None)  # duplex, one instance
        assert server not in (None, ctypes.c_void_p(-1).value)
        try:
            with open(f"\\\\.\\pipe\\{name}", "rb") as pipe:
                monkeypatch.setattr(sys, "stdin", pipe)
                with pytest.raises(terminal.NotATerminal) as e:
                    terminal.require_terminal("migrate")
                assert str(e.value) == said
        finally:
            k32.CloseHandle(ctypes.c_void_p(server))
    shells = ("cmd", "powershell", "bash") if git_bash() else ("cmd", "powershell")
    assert pasted('migrate "C:\\My Project" --apk "C:\\Amp&Co.apk"', tmp_path, shells) == dict.fromkeys(shells, one)
    from harmonify import config, messages

    for language in ("en", "zh"):  # the line after each shell's name, as both catalogues print it, in that shell
        config.set_value("language", language)
        messages.language.cache_clear()
        named = re.findall(r"^  (PowerShell|cmd\.exe)(?:: |：)harmonify (.*)$", t("term.mintty_shells", **each), re.M)
        shell = {"PowerShell": "powershell", "cmd.exe": "cmd"}
        assert len(named) == 2 and [pasted(line, tmp_path, (shell[s],))[shell[s]] for s, line in named] == [argv] * 2, \
            (language, named)
    # PowerShell 7 (pwsh) passes such a value right: its line keeps the backslashes as typed, so a retry of a name
    # typed with one (Cool App\) still names that migration there
    from harmonify.system import host

    line = " ".join(host.shell_quote(w, "pwsh") for w in argv)
    assert line == ("migrate 'C:\\' --apk 'C:\\Amp&Co.apk' '\\\\nas\\Team Apps\\Cool App' 'a!b' 'C:\\My Project\\' "
                    "'C:\\我的\u3000项目\\\\'")
    assert not shutil.which("pwsh") or pasted(line, tmp_path, ("pwsh",))["pwsh"] == argv  # 7.2.24 and 7.4.6 checked
    monkeypatch.setattr(host, "windows_shell", lambda: "pwsh")  # typed into PowerShell 7: its form, as _ran prints it
    assert " ".join(map(host.shell_quote, argv)) == line


def test_counts_line_segments_and_final(monkeypatch):
    """The counts line shows each count in colour and order, zeros left out, "not finished" when final, never too wide."""
    from harmonify import config, messages
    from harmonify.terminal import blocks

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    line = blocks.counts_line((14, 1, 3, 11, 2), final=False, width=200)
    assert plain(line) == ("Features: 14 working · 1 differs because of HarmonyOS · 3 in progress · 11 to do · "
                           "2 blocked   (the AI's own count)")
    for part, code in (("14 working", "32"), ("3 in progress", "33"), ("2 blocked", "31"), ("(the AI's own count)", "90")):
        assert f"\x1b[{code}m{part}\x1b[0m" in line, part
    assert "\x1b[" not in line.split("differs")[0][-3:] and "m11 to do" not in line  # platform and to do plain
    assert plain(blocks.counts_line((28, 0, 0, 0, 2), final=True, width=200)) == \
        "Features: 28 working · 2 blocked   (the AI's own count)"
    assert plain(blocks.counts_line((22, 0, 1, 2, 5), final=True, width=200)) == \
        "Features: 22 working · 5 blocked · 3 not finished   (the AI's own count)"
    assert blocks.counts_line((0, 0, 0, 0, 0), final=True) == ""  # nothing to show: no "Features:" line at all

    config.set_value("language", "zh")
    messages.language.cache_clear()
    rows = plain(blocks.counts_line((1234, 56, 78, 910, 11), final=False, width=40)).split("\n")
    assert len(rows) > 1 and max(map(terminal._width, rows)) <= 40, rows
    assert rows[0].startswith("功能：1234 项正常") and "56 项因 HarmonyOS 而不同 ·" in rows[1], rows
