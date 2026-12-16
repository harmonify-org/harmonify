"""The pty judge: a fresh `harmonify setup` driven on a real 100x30 pseudo-terminal (the child fakes only what reaches
outside the test: fixtures/setup_child.py), every screen it draws checked against the setup screens' layout rules.
The screens are read as harmonify hands them to Textual (the child records them), the keys go through the pty."""

import codecs
import json
import math
import os
import re
import select
import signal
import struct
import sys
import time
from pathlib import Path

import pytest

from harmonify import config, messages, setup, terminal
from harmonify.messages import t

if os.name != "nt":
    import fcntl
    import pty
    import termios

CHILD = Path(__file__).parent / "fixtures" / "setup_child.py"
COLS, LINES, STALL = 100, 30, 30.0
PLACE = re.compile(r"^harmonify\s+Setup\s+Step (\d+) of (\d+)$")
ESCAPES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\a\r]")
ITEM = re.compile(r"^[> ](\d+)  (.*)$")  # a menu item as drawn, selected or not
DROPPED = ("COLUMNS", "LINES", "LC_ALL", "LC_MESSAGES", "LANGUAGE", "NO_COLOR",
           "HARMONIFY_CONFIG_DIR")  # the child's settings go where a customer's do: ~/.harmonify in the throwaway home


def _runs() -> list[tuple[str, int, list[tuple[str, str, str | None]]]]:
    """(STEPS, exit code, screens): each screen (a marker only it shows, the keys sent once it is drawn, the question
    whose first row ends its why lines; None: no question, the why lines end at the first menu item)."""
    return [
        ("", 1, [
            ("Start setup", "\r", None),
            ("Which language should harmonify use?", "\r", t("setup.language_ask")),
            *([("Which apps will you migrate?", "3", t("setup.apps.ask"))] if sys.platform == "darwin" else []),
            ("Are you in mainland China?", "\r", t("network.china_ask")),
            ("need a proxy for the internet", "\r", t("network.proxy_need")),
            ("Which AI should migrate your apps?", "\r", t("setup.ai.ask")),
            ("own Codex skills", "\r", t("setup.ai.skills_ask", tool="Codex")),
            ("your own ChatGPT account through Codex", "\r", t("setup.ai.sign_in_ask", tool="Codex")),
            ("unattended, for hours", "\r", t("setup.ai.terms")),  # the plan-terms notice
            ("Yes, I agree", "1", t("consent.ask", provider="OpenAI")),
            ("I understand and accept", "1", t("ack.ask")),
            ("Then drag the zip", "\x1b", t("setup.tools.wait")),
        ]),
        ("8,9,10,11", 1, [
            ("Which Java should harmonify use?", "\r", t("setup.java.pick")),
            ("Which Android device should show the original app?", "\r", t("setup.android.ask")),
            ("Read the licence (?)", "1", None),
            ("Waiting for the Android phone", "\x1b", t("setup.android.waiting")),
            ("Waiting for the HarmonyOS phone", "\x1b", t("setup.harmony.waiting")),
            ("How do I make them?", "3", t("signing.which")),  # 3: Do this later
        ]),
        *([("16", 0, [("Waiting for Xcode", "\x1b", t("setup.xcode.wait"))])] if sys.platform == "darwin" else []),
        ("12,13,14", 0, [
            ("Where should harmonify put migrations?", "\r", t("setup.migrations_ask")),
            ("Use these settings", "\r", None),
        ]),
    ]


def _drive(env: dict[str, str], screens: list[tuple[str, str, str | None]],
           frames: Path) -> tuple[str, int, list[int], list[str]]:
    """Runs the child on a 100x30 pty; each screen's keys are sent once its marker is drawn in a frame that came
    after the previous keys. The transcript, the exit code, how many frames there were when each key was sent, and
    the frames (each whole-window screen's rows)."""
    frames.unlink(missing_ok=True)
    pid, fd = pty.fork()
    if pid == 0:  # the child: the window's size before anything runs, so the first frame is 100x30
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", LINES, COLS, 0, 0))
            os.chdir(env["HOME"])
            os.execve(sys.executable, [sys.executable, "-X", "utf8", "-I", str(CHILD)], env | {"FRAMES": str(frames)})
        finally:
            os._exit(127)
    decoder, out, sent, done = codecs.getincrementaldecoder("utf-8")("replace"), "", [], False

    def drawn() -> list[str]:
        if not frames.exists():
            return []
        shown = [json.loads(line) for line in frames.read_text(encoding="utf-8").splitlines() if line.endswith("}")]
        return ["\n".join(f["lines"]) for f in shown if f["where"] == "top"]

    def read(deadline: float) -> None:
        nonlocal out, done
        if done or not select.select([fd], [], [], max(0.0, min(deadline - time.monotonic(), 0.1)))[0]:
            return
        try:
            data = os.read(fd, 65536)
        except OSError:  # EIO: the child closed the terminal
            data = b""
        done = not data
        out += decoder.decode(data, final=done)

    try:
        for marker, keys, _ in screens:
            deadline = time.monotonic() + STALL
            while not any(marker in " ".join(" ".join(_lines(f)[1]).split()) for f in drawn()[sent[-1] if sent else 0:]):
                if done or time.monotonic() >= deadline:
                    pytest.fail(f"no screen showing {marker!r} within {STALL:.0f} s; the end of the transcript:\n"
                                + ESCAPES.sub("", out[-3000:]))
                read(deadline)
            sent.append(len(drawn()))
            os.write(fd, keys.encode())
        deadline = time.monotonic() + STALL
        while not done:
            if time.monotonic() >= deadline:
                pytest.fail("setup didn't end after the last key; the end of the transcript:\n"
                            + ESCAPES.sub("", out[-3000:]))
            read(deadline)
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        pid = 0
        return out, code, sent, drawn()
    finally:
        if pid:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        os.close(fd)


def _after(row: str, columns: int) -> str:
    """`row` from its column `columns` on, colour codes kept (a note's mark stays at its row's start)."""
    i = 0
    while columns > 0 and i < len(row):
        if code := terminal.SGR.match(row, i):
            i = code.end()
            continue
        columns -= terminal._cols(row[i])
        i += 1
    return row[i:]


def _lines(frame: str) -> tuple[list[str], list[str]]:
    """The frame's rows as drawn (escape codes gone), and the question's pane (the rows beside the steps, from the
    step's name down to the key line) without the notes block and its blank row."""
    whole = frame.split("\n")
    found = [(i, m) for i, r in enumerate(whole[:6]) if (m := re.match(r"Steps  \d+ +", ESCAPES.sub("", r)))]
    assert found, f"not a setup screen with its steps:\n{frame}"
    (top, left), = found  # the steps' title, then the gap: the question's pane starts after it
    raw = [_after(r, left.end()) for r in whole[top:] if not r.startswith(terminal.GONE)]
    kept, after_note = [], False
    for row in raw:
        if row.startswith(terminal.NOTE):
            after_note = True
            continue
        if after_note and not ESCAPES.sub("", row).strip():
            after_note = False
            continue
        after_note = False
        kept.append(row)

    def clean(rows: list[str]) -> list[str]:
        rows = [ESCAPES.sub("", r) for r in rows]
        while rows and not rows[-1].strip():
            rows.pop()
        return rows

    return clean(whole), clean(kept)


def _why(lines: list[str], question: str | None) -> list[str]:
    """The rows between the header and the question, without blank rows, the link and its "Press O" row."""
    asked = " ".join((question or "").split())
    rows = []
    for line in lines[1:]:
        said = " ".join(line.removeprefix("● ").split())  # a wait's line has its mark before it
        if (ITEM.match(line) if question is None else said and asked.startswith(said)):
            return rows
        if line.strip() and not line.startswith(("http://", "https://")) \
                and line not in (t("term.press_o"), t("term.press_o.devmgmt"), t("term.press_o.both")):
            rows.append(line)
    raise AssertionError(f"the question {question!r} isn't on the screen:\n" + "\n".join(lines))


def _points_only(why: list[str], intros: set[str]) -> bool:
    """A point screen's why rows: each a "  · " point, a point's wrapped rest (4 columns in, under its text), or one
    of the screen's intro texts, wrapped over rows or not."""
    intro: list[str] = []  # the rows of an intro text so far
    for i, row in enumerate(why):
        if row.startswith("  · ") or (re.match(r"    \S", row) and i and why[i - 1].startswith(("  · ", "    "))):
            if intro:
                return False
            continue
        intro.append(row)
        if " ".join(intro) in intros:
            intro = []
    return not intro


def _is_box(line: str) -> bool:
    return "› " in line


@pytest.mark.posix
def test_a_fresh_setup_fits_every_screen_rule(tmp_path):
    config.set_value("language", "en")  # the judge's own texts in English, as the child's LANG gives it
    unpicked = setup.total()  # the count before a Mac's Your apps pick: Android apps until then
    if sys.platform == "darwin":  # the pick the child makes (3: Both), for the count it shows after it
        config.set_value("source_apps", "both")
    messages.language.cache_clear()
    home, bin_dir, opened = tmp_path / "home", tmp_path / "bin", tmp_path / "opened"
    home.mkdir(exist_ok=True)
    bin_dir.mkdir()
    shim = bin_dir / "xdg-open"
    shim.write_text(f"#!/bin/sh\necho \"$0 $*\" >> '{opened}'\n")
    shim.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in DROPPED}
    env |= {"TERM": "xterm", "LANG": "en_US.UTF-8", "HOME": str(home), "DISPLAY": ":99", "BROWSER": str(shim),
            "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"}
    spec_n = {t(f"setup.step.{n}"): n for n in setup.ORDER}
    intros = {5: {t("consent.short.intro", provider="OpenAI", tool="Codex"), t("consent.short.keeps", provider="OpenAI")},
              6: {t("ack.short.works", tool="Codex")},  # the acknowledgement's lead line, drawn plain
              13: {t("setup.during.head")}}
    pages = (t("setup.summary.checking"), t("setup.summary.ready"))
    seen_summary = seen_language = False

    for steps, exit_code, screens in _runs():
        out, code, sent, frames = _drive(env | ({"STEPS": steps} if steps else {}), screens, tmp_path / "frames")
        assert code == exit_code, f"STEPS={steps!r}: exit {code}\n" + ESCAPES.sub("", out[-3000:])
        before = ESCAPES.sub("", out[:out.index(terminal.CLEAR)])  # a line printed there is wiped by the first screen
        assert not before.strip(), f"STEPS={steps!r}: printed before the first screen:\n{before}"
        for frame in frames:
            rows, lines = _lines(frame)
            text = "\n".join(lines)
            which = [s for s in screens if s[0] in text]
            assert len(which) <= 1, f"two screens' markers on one frame:\n{text}"
            page = not which and any(p in text for p in pages)
            assert which or page, f"STEPS={steps!r}: a screen the run doesn't expect:\n{text}"
            shown = f"STEPS={steps!r}, frame:\n" + "\n".join(rows)

            welcome = lines[0] == t("setup.welcome.title")
            if not welcome:
                assert PLACE.match(rows[0]), shown
                (n, of), title = PLACE.match(rows[0]).groups(), lines[0]  # type: ignore[union-attr]
                total = unpicked if spec_n[title] in (1, 15) else setup.total()  # Language, Your apps: before it
                assert int(n) == setup.position(spec_n[title]) and int(of) == total, shown
                assert not any(re.fullmatch(rf"\s?\d{{1,2}}\. {re.escape(title)}", line) for line in lines), shown
                if which:
                    why = _why(lines, which[0][2])
                    step = spec_n[title]
                    numbered = [r for r in why if re.match(r"\d\. ", r)]
                    if step in intros:
                        assert _points_only(why, intros[step]), shown
                    elif step in (9, 10, 11) and numbered:  # a phone wait: its why line(s) and the 3 numbered steps
                        lead = why[:next(i for i, r in enumerate(why) if re.match(r"\d\. ", r))]  # a step's rest wraps too
                        assert len(terminal.wrap(" ".join(lead), COLS)) <= 2 and len(numbered) <= 3, shown
                    else:  # two lines as a plain frame draws them: the pane's rows are shorter
                        assert len(terminal.wrap(" ".join(why), COLS)) <= 2, shown
            assert not re.search(r"\[(y/N|Y/n|y/n)\]|left\)", text), shown
            options = [m[2] for line in lines if (m := ITEM.match(line))]
            assert not any(re.search(r"coming later|not supported|isn't available", o) for o in options), shown
            outside = [r for r in rows if not _is_box(r)]
            assert str(home) not in "\n".join(outside) and str(home) not in "".join(outside), shown
            assert sum(max(1, math.ceil(terminal._width(r) / COLS)) for r in rows) <= LINES, shown

            if which and which[0][0] == "Which language should harmonify use?":
                seen_language = True
                assert t("setup.welcome.huawei") not in text, shown
            if t("setup.summary.ready") in text:
                seen_summary = True
                filled = [line for line in lines if line.strip()]
                assert len(filled) == len(set(filled)), shown
                assert sum(line in (t("setup.summary.then"), t("setup.summary.done")) for line in lines) == 1, shown
                assert len(lines) <= 18, shown  # the step's name, then two rows a problem: its fix is under it

        if steps == "12,13,14":  # Enter on step 13's one screen goes straight to the summary's header
            after = [f for f in frames[sent[-1]:] if "Use these settings" not in f]
            got = PLACE.match(ESCAPES.sub("", after[0]).split("\n")[0]) if after else None
            assert got and int(got[1]) == setup.position(14) and _lines(after[0])[1][0] == t("setup.step.14"), after[:1]

    assert seen_language and seen_summary
    assert not opened.exists(), opened.read_text()
