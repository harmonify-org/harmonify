import ast
import contextlib
import json
import os
import re
import select
import signal
import struct
import sys
import threading
import time

import psutil
import pytest

from harmonify import messages
from harmonify.ai import codex
from harmonify.cli.migrate import end_screen, frame
from harmonify.migration import agent_loop, features, layout, phones, records
from harmonify.migration.activity import COMPARING, PAGES, Activity, Paused, State, so_far
from harmonify.ai.backend import Retry
from harmonify.cli import migrations
from harmonify.migration.stream import Status, Steady, StreamLog
from harmonify.system import host
from harmonify.terminal import _width
from harmonify.terminal import keys as terminal_keys
from harmonify.terminal import restore

from conftest import denied
from test_locks import hold
from test_records import FakeRun, _loop_fakes, mig, one_round
from test_terminal import Screen, ask, plain

if os.name != "nt":  # real ptys
    import fcntl
    import pty
    import termios


def _use(tool, inp):
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Let me look."}, {"type": "tool_use", "id": "t", "name": tool, "input": inp}]}})


SAID = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "now I'm building and "
                                                                                          "installing"}]}})


def test_now_from_codex_items(tmp_path):
    """The same "Now" words from Codex's stream: its shell commands, file changes, searches and hulistmi calls."""
    from harmonify.ai.codex import Codex

    work, sdk = tmp_path / "work", tmp_path / "tools/sdk"
    a = Activity(work, sdk)
    a.backend = Codex()
    cases = [
        ({"type": "command_execution", "command": "/bin/bash -lc './hmfy build'"}, "building"),
        ({"type": "command_execution", "command": "/bin/bash -lc 'sed -n 1,80p source/app/A.kt'"}, "reading"),
        ({"type": "command_execution", "command": f"/bin/bash -lc 'rg Scroll {sdk}/default/ets'"}, "looking_up"),
        ({"type": "file_change", "changes": [{"path": str(work / "migrated/entry/Index.ets"), "kind": "add"}]},
         "writing"),
        ({"type": "web_search", "query": "ArkUI List"}, "looking_up"),
        ({"type": "mcp_tool_call", "server": codex.MCP, "tool": "searchHarmonyOSDocumentation"}, "looking_up"),
        ({"type": "command_execution", "command": "/bin/bash -lc ls"}, "working"),
    ]
    for i, (item, want) in enumerate(cases):
        a.feed(json.dumps({"type": "item.started", "item": {"id": f"i{i}", **item}}))
        assert a.now == want, item
    # a shell command's words are no places (a search pattern can look like a path); a file change's are
    a.feed(json.dumps({"type": "item.started", "item": {
        "id": "x", "type": "command_execution", "command": "/bin/bash -lc 'rg migrated/DECOY-PATTERN source/app/A.kt'"}}))
    assert [e.place for e in a.history if e.place] == ["migrated/…/Index.ets"]


def test_now_and_so_far(tmp_path):
    """"Now" comes from the tool uses only, never from the agent's words; the counts are the feature list's rows by state."""
    work, sdk = tmp_path / "work", tmp_path / "tools/sdk"
    a = Activity(work, sdk)
    cases = [
        ("Bash", {"command": "cd migrated && ../hmfy build 2>&1 | tail -20"}, "building"),
        ("Bash", {"command": "./hmfy fresh"}, "installing"),
        ("Bash", {"command": "./hmfy screenshot a.png"}, "checking"),
        ("Bash", {"command": "./hmfy draghold 1 2 3 4"}, "checking"),  # every phone command, new ones too
        ("Bash", {"command": "./hmfy src-screenshot b.png"}, "original"),
        ("Bash", {"command": "./hmfy tap 10 20 && ./hmfy screenshot a.png"}, "comparing"),
        ("Bash", {"command": "./hmfy src-device"}, "working"),
        ("Bash", {"command": "./hmfy log | grep -i crash"}, "log"),
        ("Edit", {"file_path": str(work / "migrated/entry/src/main/ets/pages/Index.ets")}, "writing"),
        ("Bash", {"command": "./hmfy rm migrated/x.ets"}, "writing"),
        ("Write", {"file_path": "JOURNAL.md"}, "notes"),
        ("Read", {"file_path": "source/app/src/main/java/A.kt"}, "reading"),
        ("Bash", {"command": "./hmfy grep source 'class .*Activity'"}, "reading"),
        ("Grep", {"pattern": "Scroll", "path": str(sdk / "default/openharmony/ets")}, "looking_up"),
        ("mcp__hulistmi__fetchHarmonyOSDocumentation", {"path": "x"}, "looking_up"),
        ("Read", {"file_path": "migrated/../../records/run.jsonl"}, "working"),
        ("Edit", {"file_path": "source/A.kt"}, "working"),
        ("Bash", {"command": "ls -la"}, "working"),
    ]
    for tool, inp, want in cases:
        a.feed(_use(tool, inp))
        assert a.now == want, (tool, inp)
        a.feed(SAID)
        assert a.now == want, "the agent's words changed it"
    a._source -= COMPARING + 1  # the last src-* command is over 2 minutes old
    a.feed(_use("Bash", {"command": "./hmfy screenshot a.png"}))
    assert a.now == "checking"

    m = mig(tmp_path / "m")
    assert so_far(m) is None
    with features.edit(m.data) as d:
        ids = [features.add(d, f"F{i}", "list", 1) for i in range(7)]
        features.verdict(d, ids[:2], "works", "", {}, 1)
        features.verdict(d, ids[2:3], "differs", "badge", {}, 1)
        features.verdict(d, ids[3:4], "blocked", "needs NFC", {}, 1)
        features.verdict(d, ids[4:5], "dropped", f"duplicate of {ids[0]}", {}, 1)
    assert so_far(m) == (2, 0, 1, 2, 1)  # dropped isn't counted


@pytest.mark.parametrize("shell", ["Bash", "PowerShell"])  # Claude Code's commands on Windows are PowerShell's
def test_the_activity_list_shows_places_never_commands(tmp_path, monkeypatch, shell):
    """The activity list names places, never a command line, argument, query or outside path; repeats count up."""
    work = tmp_path / "work"
    a = Activity(work, tmp_path / "sdk")
    a.devices, a.withheld = lambda: ("emulator", "HM9"), frozenset({"app/notes/odd-name.txt"})
    for tool, inp in [
            ("Read", {"file_path": "source/app/src/main/java/org/x/LoginActivity.kt"}),
            ("Edit", {"file_path": str(work / "migrated/entry/src/main/ets/pages/Login.ets")}),
            ("Read", {"file_path": "source/app/keystorePassword.properties"}),
            ("Read", {"file_path": "/etc/passwd"}),
            (shell, {"command": "./hmfy build --flag TOP-SECRET-ARG"}),
            (shell, {"command": "./hmfy build"}), (shell, {"command": "./hmfy build"}),
            (shell, {"command": "./hmfy src-screenshot a.png"}), (shell, {"command": "./hmfy tap 1 2"}),
            ("Grep", {"pattern": "QUERY-WORDS", "path": "source/app"}),
            ("Glob", {"pattern": "source/app/DECOY-QUERY/*.kt"}),  # a search names no file
            ("Read", {"file_path": "source/app/notes/odd-name.txt"}),  # withheld for what is in it
            ("Read", {"file_path": "source/app/signing/release.jks"})]:  # a file harmonify withholds
        a.feed(_use(tool, inp))
    assert [(e.key, e.place, e.times) for e in a.history] == [
        ("reading", "source/…/LoginActivity.kt", 1), ("writing", "migrated/…/Login.ets", 1), ("reading", "source/…", 1),
        ("working", "", 1), ("building", "", 3), ("original", "@original:emulator", 1), ("comparing", "@phone:HM9", 1),
        ("reading", "", 2), ("reading", "source/…", 2)]
    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    state.source, state.activity = "emulator", a
    state.begin("migrating")
    a.devices = lambda: ("A1", "HM2")  # another phone from here on: what was done keeps the one it was done on
    text = "\n".join(frame(state, 120, 60, None))
    assert all(x in text for x in ("source/…/LoginActivity.kt", "building the HarmonyOS app  3 times",
                                   "Android emulator", "HarmonyOS phone HM9")), text
    monkeypatch.setattr(host, "fold", str.lower)  # Windows and macOS: either case names the same file
    a.feed(_use("Read", {"file_path": "source/APP/notes/odd-name.txt"}))
    assert a.history[-1].place == "source/…"
    a.all_withheld = False  # the record lists only some of very many withheld files: no source name is safe
    a.feed(_use("Read", {"file_path": "source/app/src/Other.kt"}))
    a.feed(_use("Edit", {"file_path": "migrated/entry/Other.ets"}))
    assert [e.place for e in list(a.history)[-2:]] == ["source/…", "migrated/…/Other.ets"]
    assert not any(x in text for x in ("TOP-SECRET", "QUERY-WORDS", "passwd", "keystorePassword", "a.png",
                                       "release.jks", "HM2", "DECOY", "odd-name")), text
    a.fix = True  # the build-fix agent's session
    a.feed(_use(shell, {"command": "harmonify-build build"}))
    assert a.now == "build_fix_build"


def test_the_line_says_what_the_ai_does_in_calm_words(tmp_path):
    """The line under the Activity list says what the AI does, in calm words: Waiting for the AI's reply while its
    request is out, the open tool's word with its own time; a new state shows once it lasted half a second; a retry
    says its count and the service's answer, never a host or the whole error (that is behind `?`); nothing during a
    pause, after the session's result or without a session, and a word held before a pause doesn't come back
    after it."""
    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    state.begin("migrating")
    a, now = state.activity, [0.0]
    state.ai = StreamLog(a.backend, clock=lambda: now[0])
    state.shown = Steady(clock=lambda: now[0])

    def said(at, ev):  # the session's stream reaches the log and the Activity list alike
        now[0] = at
        line = json.dumps(ev)
        state.ai.feed(line)
        a.feed(line)

    def shown(at):
        now[0] = at
        return "\n".join(map(plain, frame(state, 100, 40, None)))

    said(0, {"type": "system", "subtype": "init", "session_id": "s", "cwd": str(m.work)})
    assert "Waiting" not in shown(0.2)  # nothing lasted half a second yet
    assert "Waiting for the AI's reply · 30 s" in shown(30)
    said(31.5, {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "./hmfy build"}}]}})
    assert "Waiting for the AI's reply · 31 s" in shown(31.8)  # the build hasn't lasted half a second: it holds
    assert "Building · 4 min" in shown(300)
    said(301, {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 10, "error_status": None,
               "error": "unknown"})
    text = shown(305)
    assert "Reconnecting… waiting for network" in text
    for gone in ("Waiting for", "api.anthropic.com", "last reply", "replies", "↳", "unknown"):
        assert gone not in text, gone
    assert "? details" in text
    state.detail = True
    lines = list(map(plain, frame(state, 100, 40, None)))
    at = next(i for i, line in enumerate(lines) if "Reconnecting… waiting for network" in line)
    assert "unknown (attempt 1/10) · 4 s" in lines[at + 1]
    state.ai.healed = ("503 Service Unavailable: The upstream model provider is temporarily overloaded. Try again "
                       "later.", 301)
    lines = list(map(plain, frame(state, 80, 40, None)))  # the whole error, wrapped at the window's edge
    at = next(i for i, line in enumerate(lines) if "Reconnecting… waiting for network" in line)
    assert lines[at + 1].endswith("temporarily") and lines[at + 2].strip() == "overloaded. Try again later. · 4 s"
    state.detail = False
    assert "unknown (attempt" not in shown(305)
    state.pause = Paused("network", {}, time.time(), time.time() + 60)
    assert shown(306).count("Reconnecting… waiting for network") == 1  # the card says it; no line
    state.pause = None
    said(307, {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}})
    text = shown(307.2)
    assert "Reconnecting" not in text and "Building" not in text and "Waiting" not in text
    for n in (1, 2):
        said(310 + n, {"type": "system", "subtype": "api_retry", "attempt": n, "max_retries": 10, "error_status": 503,
                       "error": "server_error"})
    assert "Retrying 2/10 · 503 Service Unavailable" in shown(320)
    said(330, {"type": "result", "subtype": "success", "result": "ok", "num_turns": 2})
    assert "Retrying" not in shown(331) and "Waiting" not in shown(340)  # the result: nothing more to wait for
    assert "? details" not in shown(340)  # nor a line to say more under
    state.ai = None
    assert "Waiting" not in shown(400)  # the session ended


def test_a_new_word_waits_half_a_second_and_stays_three():
    """A state shows once it lasted half a second (by its own time) and, once shown, stays at least 3 s, its time
    counting on; nothing held, one that lasted shows at once."""
    now = [0.0]
    steady = Steady(clock=lambda: now[0])

    def at(t, kind, since, word=""):
        now[0] = t
        shown = steady.show(Status(kind, since), word)
        return shown and (shown[0].kind, shown[1], pytest.approx(shown[0].since))

    assert at(0, "thinking", 0.2) is None
    assert at(0.5, "thinking", 0.5) == ("thinking", "", 0.5)
    assert at(1.0, "tool", 0.1, "building") == ("thinking", "", 1.0)  # not half a second yet
    assert at(2.0, "tool", 1.1, "building") == ("thinking", "", 2.0)  # Thinking holds until 3.5
    assert at(3.6, "tool", 2.7, "building") == ("tool", "building", 2.7)
    assert at(3.7, "tool", 0.1, "coding") == ("tool", "building", 2.8)  # another word is another state
    steady.clear()
    assert at(3.8, "tool", 0.6, "coding") == ("tool", "coding", 0.6)


def test_the_line_says_a_retry_without_its_count_when_the_tool_gives_none():
    assert migrations.ai_now(Status("rate_limit", 3, Retry("x", False)), "") == ["Rate limited, retrying"]
    assert migrations.ai_now(Status("rate_limit", 3, Retry("x", False, 2, 5)), "") == ["Rate limited, retrying 2/5"]
    assert migrations.ai_now(Status("retrying", 3, Retry("x", False)), "") == ["Retrying"]
    # Codex's whole error when it names no status: the line keeps its first words, never an address
    cause = "stream disconnected before completion: error sending request for url (https://chatgpt.com/backend-api)"
    assert migrations.ai_now(Status("retrying", 3, Retry("x", False, 4, 5, cause)), "") == [
        "Retrying 4/5", "stream disconnected before completion"]
    assert migrations.ai_now(Status("done", None), "") == []


def test_the_step_that_runs_keeps_the_done_ones_in_view(tmp_path):
    """The step that runs keeps the done ones before it in view; a long action is cut for its age; a command done
    while an older one runs is not in progress, harmonify's own step is."""
    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    state.begin("migrating")
    a = state.activity
    a.set("building")
    a.idle()
    # the step that runs keeps the done ones before it in view, in its long words while they fit
    state.source = "emulator"
    state.steps["migrating"], state.steps["original"] = type(state.steps["original"])(), type(state.steps["original"])("now")
    for width, words in ((130, messages.t("screen.step.original_emulator")), (80, messages.t("screen.short.original"))):
        steps = next(line for line in frame(state, width, 40, None) if messages.t("screen.step.report") in line)
        assert "✓ Setup" in steps and "● " + words in steps and "Android phone" not in steps, steps
    state.steps["migrating"], state.steps["original"] = type(state.steps["original"])("now", began=time.time()), \
        type(state.steps["original"])("done")
    # an action too long for its line is cut for its age, never the age for it
    a.history.append(type(a.history[-1])(time.time() - 120, "android_build_first", times=3))
    row = next(line for line in frame(state, 125, 40, None) if "Gradle" in line)
    assert row.rstrip().endswith(messages.t("screen.age.min", n=2)) and "…  " + messages.t("screen.times", n=3) in row, row
    # two commands at once: the newer one done while the older still runs is not in progress
    for i, tool in (("r1", "Read"), ("e1", "Edit")):
        a.feed(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": i, "name": tool, "input": {"file_path": "migrated/entry/A.ets"}}]}}))
    a.feed(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "e1",
                                                                "content": "ok"}]}}))
    assert not a.busy()
    a.set("installing_original")  # harmonify's own step with the session's end never said: in progress
    assert a.busy()


def test_token_counts_come_from_the_files_beside_the_sessions(tmp_path):
    """Each session's token counts come from its counts file; a file of another shape counts nothing."""
    from harmonify.migration import tokens

    m = mig(tmp_path / "Cool_20261024-120000")
    m.sessions.mkdir(parents=True, exist_ok=True)
    good = {"input": 1000, "cached": 900, "cache_write": 50, "output": 7}
    for name, data in (("2.usage.json", good | {"running": True}), ("1.usage.json", good), ("build-1.usage.json", good),
                       ("inventory-maker-1.usage.json", good), ("resort-1.usage.json", good),  # a fix's re-sort
                       ("3.usage.json", {"input": "many"}),
                       ("4.usage.json", good | {"cached": 2000}), ("5.jsonl", good)):
        (m.sessions / name).write_text(json.dumps(data))
    got = tokens.sessions(m)
    assert [(s.kind, s.n, s.running) for s in got] == [("round", 1, False), ("round", 2, True), ("build", 1, False),
                                                       ("list", 0, False), ("resort", 0, False)]
    assert (got[0].input, got[0].output, got[0].cache_read, got[0].cache_write, got[0].total) == (100, 7, 900, 50, 1057)
    state = State(m, "Cool")
    state.recount()
    top = frame(state, 120, 40, None)[0]
    assert messages.t("screen.tokens.chip", input="500", output="35", share=86) in top, top
    state.page = "tokens"  # a total that fell (a counts file dropped): the rate is 0, never below
    state.samples.clear()
    state.samples.extend([(time.time() - 30, 9000), (time.time(), 4228)])
    assert messages.t("screen.tokens.rate.soon") in "\n".join(frame(state, 120, 40, None))
    state.samples.extend([(time.time() - 20, 9000), (time.time() - 10, 8000), (time.time(), 4228)])
    assert messages.t("screen.tokens.rate", n="0") in "\n".join(frame(state, 120, 40, None))


def test_a_graph_falls_back_to_blocks_where_the_terminal_has_no_dots(monkeypatch):
    """Where Windows' console has no braille dots, the graph draws with block characters at the same size."""
    from harmonify.cli import live

    values = [0, 1, 4, 2, 8, 8, 3]
    monkeypatch.setattr(live.keys.tty, "braille", lambda: True)  # whatever console the tests run in
    fine = live._line(values, 20, 4)
    monkeypatch.setattr(live.keys.tty, "braille", lambda: False)
    blocks = live._line(values, 20, 4)
    assert len(fine) == len(blocks) == 4 and all(_width(row) == 20 for row in [*fine, *blocks])
    assert all("\u2800" <= ch <= "\u28ff" for row in fine for ch in row)
    assert not any("\u2800" <= ch <= "\u28ff" for row in blocks for ch in row) and "█" in "".join(blocks)
    monkeypatch.setattr(live.keys.tty, "braille", lambda: True)
    assert len(live._line([5, -3, -9, 2], 20, 4)) == 4  # a sum that fell (a counts file dropped) still draws


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (160, 50), (40, 12), (10, 4)])
@pytest.mark.parametrize("page", ["run", "time", "tokens"])
@pytest.mark.parametrize("lang", ["en", "zh"])
def test_every_page_fits_its_window(tmp_path, monkeypatch, size, page, lang):
    """Every page, in English and Chinese, with or without a card, fits its window; the keys move between pages."""
    monkeypatch.setattr(messages, "language", lambda: lang)
    width, height = size
    m = mig(tmp_path / "Cool_20261024-120000")
    with features.edit(m.data) as d:
        ids = [features.add(d, f"功能 feature {i}", "list", 1) for i in range(30)]
        features.verdict(d, ids[:5], "works", "", {}, 1)
        features.verdict(d, ids[5:6], "blocked", "release: 需要发布版本 " * 8, {}, 1)
        features.built(d, ids[6:9], 1)  # built, not checked yet: its own mark and words, in progress in the counts
    m.sessions.mkdir(parents=True, exist_ok=True)
    (m.sessions / "1.usage.json").write_text(json.dumps({"input": 10 ** 7, "cached": 9 * 10 ** 6, "cache_write": 5,
                                                         "output": 7}))
    state = State(m, "Cool")
    state.source = "emulator"
    state.begin("migrating")
    for key in ("reading", "building", "building", "comparing"):
        state.activity.set(key)
    state.recount()
    assert state.so_far() == (5, 0, 3, 21, 1)
    for _ in range(PAGES.index(page)):
        state.key("right")
    assert state.page == page
    for keys in ((), ("down", "down"), ("esc",)):
        for name in keys:
            state.key(name)
        lines = frame(state, width, height, "a notice")
        assert len(lines) <= height and all(_width(line) <= width for line in lines), (keys, lines)
    assert state.page == "run" and state.cursor is None
    state.key("down")
    assert state.cursor == 5  # from the newest result
    state.pause = Paused("phone-missing", {"serial": "HM1", "kind": "harmonyos"}, time.time() - 300, time.time() + 60,
                         ("pause.offer_emulator", "pause.offer_source_only"))
    lines = frame(state, width, height, None)
    assert len(lines) <= height and all(_width(line) <= width for line in lines), lines
    state.key("down")
    assert state.selected == 0 and state.cursor == 5  # a wait's offers take the arrows


def test_what_is_typed_on_the_run_page_is_said_to_the_ai_and_shows_whether_it_was_read(tmp_path):
    """Typing on the run's page writes a message for the AI (Enter: now, Tab: when the round ends; Esc empties the
    line), and each message says whether the AI got it; once the rounds are over nothing is taken."""
    from harmonify.messages import t
    from harmonify.migration import talk

    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    state.begin("migrating")

    def type_(text, *then):
        for name in (*(() if state.telling else "s"), *text, *then):  # S opens the line
            state.key(name)

    frame(state, 80, 12, None)  # too short for the line: nothing typed there is kept or said
    type_("lost", "enter")
    assert state.box == "" and not talk.messages(m)
    # the page has no line to type on, only its key; a paste that holds the letter opens nothing
    shown = plain("\n".join(frame(state, 80, 30, None)))
    assert "S " + t("screen.key.say") in shown and t("screen.tell.hint") not in shown and "›" not in shown
    state.live = pasting = type("Pasting", (), {"alone": lambda self: False, "bell": lambda self: None})()
    type_("pasted text", "enter")
    state.live = None
    assert not state.telling and not talk.messages(m)
    state.key("S")
    state.live = pasting  # pasted into the open line: its line break says nothing, only Enter typed does
    type_("first", "enter", *"second", "tab")
    state.live = None
    assert state.telling and state.box == "first second " and not talk.messages(m)
    type_("", "esc")
    shown = plain("\n".join(frame(state, 80, 30, None)))
    assert t("screen.tell.hint") in " ".join(shown.split()) and "S " + t("screen.key.say") not in shown
    state.key("esc")  # nothing typed: closed again
    assert not state.telling
    type_("drop this", "esc")
    assert state.telling and state.box == ""  # the first Esc empties it
    type_("skip the widget", "enter")
    type_("search first", "tab")
    now, later = talk.messages(m)
    assert (now.text, now.later, later.text, later.later, state.box) == ("skip the widget", False, "search first", True, "")
    shown = plain("\n".join(frame(state, 80, 30, None)))
    assert shown.count(t("screen.tell.waiting")) == 1 and shown.count(t("screen.tell.later")) == 1
    assert not state.telling and "›" not in shown  # said: the line is gone, what was said stays with its mark
    talk.given(m, 2, talk.waiting(m))  # a round's start gave the AI both, in its file: no tool's word that it read
    shown = plain("\n".join(frame(state, 80, 30, None)))
    assert shown.count("✓ skip the widget") == 1 and t("screen.tell.waiting") not in shown
    assert shown.count(t("screen.tell.given", time="")) == 2 and t("screen.tell.read", time="") not in shown
    type_("use 1")
    state.pause = Paused("phone-missing", {"serial": "HM1", "kind": "harmonyos"}, time.time() - 300, time.time() + 60,
                         ("pause.offer_emulator", "pause.offer_source_only"))
    state.key("1")  # typed as part of their message, as the wait came up
    assert state.chosen is None
    state.box = ""
    state.key("1")  # nor before its choices were ever on the screen
    assert state.chosen is None
    frame(state, 80, 30, None)
    state.key("1")
    assert state.chosen == 0
    state.chosen = None
    state.pause = Paused("network", {}, time.time(), time.time() + 60, ("pause.offer_emulator", "pause.offer_source_only"))
    state.key("1")  # the next wait: the choices on the screen are still the last one's
    assert state.chosen is None
    state.pause = None
    frame(state, 80, 30, None)
    state.key("right")
    frame(state, 80, 30, None)
    type_("x", "enter")
    assert state.box == "" and len(talk.messages(m)) == 2  # the Time page: not typed on
    state.key("left")
    frame(state, 80, 30, None)  # the line is on the screen again
    type_("and the tab bar", "enter")
    assert not state.heard_all() and state.steps["migrating"].status == "now"  # no finish past what they wrote
    talk.given(m, 3, talk.waiting(m))
    assert state.heard_all()  # the final build: no round is left to give the AI anything, from this moment on
    type_("too late", "enter")
    assert state.box == "" and len(talk.messages(m)) == 3
    # the same before any round began (a continued run whose rounds end at once): typed for the first round, or not
    early = State(m, "Cool")
    frame(early, 80, 30, None)
    for name in ("s", "x", "enter"):
        early.key(name)
    assert len(talk.messages(m)) == 4 and not early.heard_all()
    assert early.heard_all(stopping=True)  # a run that stops keeps it for the round that continues
    early.key("s")
    assert not early.telling and "S " + t("screen.key.say") not in plain("\n".join(frame(early, 80, 30, None)))
    # a secret harmonify knows is never taken as a message: the line stays as typed, to take it out
    from harmonify import masking

    with masking.activate(masking.Mask()) as mask:
        mask.add("secret.what.account", "hunter2-password", "store")
        known, kept = State(m, "Cool"), len(talk.messages(m))
        frame(known, 80, 30, None)
        for ch in "suse hunter2-password":
            known.key(ch)
        known.key("enter")
        assert known.box == "use hunter2-password" and len(talk.messages(m)) == kept
        assert t("screen.tell.secret") in " ".join(plain("\n".join(frame(known, 80, 30, None))).split())
    # what still waits stays in sight behind newer messages the AI got
    seen = State(m, "Cool")
    for text in ("keep the old icon", "second", "third"):
        talk.say(m, text)
    talk.given(m, 4, [x for x in talk.waiting(m) if x.text in ("second", "third")])
    assert "keep the old icon" in plain("\n".join(frame(seen, 80, 30, None)))
    # one from a run before this screen opened that waited here shows its mark when the AI gets it, not nothing
    seen.opened_wall = time.time() + 60
    assert "keep the old icon" in plain("\n".join(frame(seen, 80, 30, None)))
    talk.given(m, 5, [x for x in talk.waiting(m) if x.text == "keep the old icon"])
    shown = plain("\n".join(frame(seen, 80, 30, None)))
    assert "keep the old icon" in shown and "second" not in shown
    assert "S " + t("screen.key.say") not in plain("\n".join(frame(state, 80, 30, None)))


def test_a_short_window_keeps_the_stop_line(tmp_path):
    """The stop line outlasts every other line as the window shrinks, and no line reaches the last column."""
    m = mig(tmp_path / "Cool_20261024-120000")
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "a", "list", 1)], "works", "", {}, 1)
        features.verdict(d, [features.add(d, "b", "list", 1)], "differs", "x", {}, 1)
        features.verdict(d, [features.add(d, "c", "list", 1)], "blocked", "login", {}, 1)
        features.add(d, "d", "list", 1)  # open: the longest counts line has all four counts
    state = State(m, "Cool")
    state.source = "emulator"
    state.begin("migrating")
    state.activity.set("comparing")
    state.notices += ["Cool_20261024-120000 used HarmonyOS tools 6.0.0; they are gone or changed, so it continues "
                      "with 6.1.1."] * 2
    prompt = "Stop the migration? Press Ctrl+C again within 5 s to stop."
    for height in (40, 16, 4, 1):  # the stop line takes 2 lines at 59 columns
        lines = frame(state, 59, height, prompt)
        text = " ".join(line.strip() for line in lines)
        assert len(lines) <= height and all(_width(line) <= 59 for line in lines), lines
        assert "Ctrl+C twice stop" in text, (height, lines)
        # the command to type is never split over two lines
        assert any("harmonify migrate Cool_20261024-120000" in line for line in lines) == (height >= 4), lines
        assert ("comparing a screen" in text) == (height >= 16) and ("Keep this window open" in text) == (height == 40)
    assert prompt in " ".join(line.strip() for line in frame(state, 59, 16, prompt))  # what the user acts on now


def test_live_footer_is_three_lines_and_says_continue_once(tmp_path, monkeypatch):
    """The footer is the last three lines, the continue command last and shown once, whatever is over it."""
    t = messages.t
    monkeypatch.setattr(sys, "platform", "linux")
    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    state.source = "A1"  # the original app on an Android phone: both phones
    state.begin("migrating")
    state.pause = Paused("phone-missing", {"serial": "HM1", "kind": "harmonyos"}, time.time() - 300, time.time() + 60)
    command = "harmonify migrate Cool_20261024-120000"
    for notice, awake in ((None, False), (t("screen.ctrl_c"), True)):
        state.awake = awake  # harmonify keeps the computer awake: said in the first line, not a fourth
        lines = frame(state, 140, 40, notice)  # wide enough for the key line with the command beside it
        assert [line.strip() for line in lines[-3:-1]] == [
            t("screen.footer.keep_awake" if awake else "screen.footer.keep"), t("screen.footer.studio")], lines
        assert "Ctrl+C twice stop" in lines[-1] and lines[-1].endswith(command), lines
        assert sum(command in line for line in lines) == 1, lines
    monkeypatch.setattr(sys, "platform", "win32")
    state.awake = False
    lines = [line.strip() for line in frame(state, 80, 40, None)]
    assert lines[lines.index(t("screen.windows_update")) + 1] == t("screen.footer.keep"), lines


def test_chinese_wrap_keeps_the_command_and_odd_names_print(tmp_path, monkeypatch):
    """The command after a Chinese colon never splits, and a non-UTF-8 folder name never stops the screens."""
    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    command = "harmonify migrate Cool_20261024-120000"
    monkeypatch.setattr(messages, "language", lambda: "zh")
    prompt = messages.t("screen.ctrl_c", name="Cool_20261024-120000")
    for width in range(39, 68):
        lines = frame(state, width, 40, prompt)
        assert sum(command in line for line in lines) == 1, (width, lines)  # the stop line; the prompt has none
    state.notices.append(odd := "Cool\udcff_20261024-120000 used HarmonyOS tools 6.0.0")
    devices = phones.Phones("", "")
    devices.said_back = [odd]
    for lines in (frame(state, 80, 40, None), end_screen(state, ("stopped", ""), devices)):
        assert "Cool\\udcff_" in "\n".join(lines).encode("utf-8").decode(), lines


def test_a_log_that_cant_open_says_so(tmp_path, monkeypatch):
    """A log folder that can't be written from the start is said in the screen's notices."""
    m = mig(tmp_path / "Cool_20261024-120000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool"})
    m.logs.mkdir(mode=0o700)
    monkeypatch.setattr(agent_loop, "_run", lambda *a: ("cap", ""))
    saved = {s: signal.getsignal(s) for s in agent_loop.SIGNALS}
    state = State(m, "Cool")
    try:
        with denied(m.logs, 0o500, "W"):
            agent_loop.run(m, layout.open(m.folder)[1], type("S", (), {"key_pwd": "k1", "keystore_pwd": "k2"})(),
                           "b", None, state)
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
    assert state.notices == [f"harmonify can't write to {m.logs}"]


def _whole_words(lines: list[str], words: set[str]) -> bool:
    """Every word of `lines` is one of `words` (the same screen unwrapped), or a path's piece broken after a
    separator."""
    for prev, row in zip(["", *lines], lines):
        for i, w in enumerate(row.split()):
            joined = (prev.split() or [""])[-1] if i == 0 else ""
            if w not in words and not (w.endswith(("/", "\\")) or joined.endswith(("/", "\\"))):
                return False
    return True


@pytest.mark.parametrize("width", [60, 80, 120])
def test_printed_screens_fit_the_window_and_break_no_word(tmp_path, monkeypatch, width):
    """Every end screen, status and doctor line fits three widths without breaking a word; the don't-share line last."""
    from harmonify import doctor
    from harmonify.cli import migrate, migrations
    from harmonify.cli.doctor import shown_lines
    from harmonify.cli.migrate import ACCOUNT_ENDS
    from harmonify.migration import index

    m = mig(tmp_path / "ProgramData" / "Harmonify" / "Projects" / "NewPipe_20261102-120000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "NewPipe", "project": "/p/NewPipe"})
    m.report.parent.mkdir(parents=True, exist_ok=True)
    m.report.write_text("r")
    records.append(m, "final-install", sync=True, ok=True, serial="127.0.0.1:5555")
    (m.work / "JOURNAL.md").write_text("## Needs you\n- Maps: add your Map Kit key in entry/src/main/ets/Keys.ets\n")
    state = State(m, "NewPipe")
    state.notices = [messages.t("fallback.notice", why="the Android build failed (the report shows Gradle's error)"),
                     messages.t("device.stay_awake", phones="the HarmonyOS phone 127.0.0.1:5555")]
    devices = phones.Phones("", "")
    devices.said_awake, devices.said_back = state.notices[1:], [
        messages.t("end.screens_restored"), messages.t("end.rotation_locked", serial="127.0.0.1:5555")]
    text = "The AI tool failed: " + "a long error text that goes on " * 6
    long = m.folder / "a" / "long" / "path"  # Windows' how-to-change steps name the signing folder: wider than the window
    monkeypatch.setattr(migrate, "next_steps", lambda m: [messages.t("end.next_windows_copies", signing=long)])
    reasons = ["done", "final-build-failed", "finish-failed", "stopped", "error", "no-progress", "crash-loop",
               *ACCOUNT_ENDS, "disk-full", "interrupted"]
    # one moment for both draws of a screen (a slow runner passed a minute's mark between them: "0 min", "1 min"), the
    # widest clock harmonify shows
    duration = migrations.duration
    monkeypatch.setattr(migrations, "duration", lambda seconds: duration(24 * 3600 - 60))
    shown = {r: (end_screen(state, (r, text), devices, width), end_screen(state, (r, text), devices, 10**6))
             for r in reasons}
    shown["status"] = tuple(migrations.detail(index.view(index.add(m, layout.open(m.folder)[1])), w)
                            for w in (width, 10**6))
    found = [doctor.Line("fail", "No password store was found on this computer for harmonify's saved passwords",
                         f"Install one, then run harmonify doctor again: {m.folder / 'a' / 'long' / 'path'}")]
    shown["doctor"] = (shown_lines(found, width), shown_lines(found, 10**6))
    share = messages.t("status.no_share")
    for name, (lines, wide) in shown.items():
        assert all(_width(line) <= width for line in lines), (name, lines)
        assert _whole_words(lines, {w for line in wide for w in line.split()}), (name, lines)
        if name == "doctor":
            continue
        last = max(i for i, line in enumerate(lines) if not line) + 1  # grey, with no mark: after the last blank line
        assert " ".join(line.strip() for line in lines[last:]) == share, (name, lines)
    assert not any("keeps the screens" in line for line in shown["done"][0])  # the run's notices aren't said again
    assert not any("is on your" in line for line in shown["final-build-failed"][0])  # nothing was installed
    # step 8 installed the app: no-progress says so with the paths; done's result line already says it
    for name, rows in (("no-progress", 1), ("done", 0)):
        said = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in shown[name][1] if "installed on 127.0.0.1:5555" in line]
        assert len(said) == rows and all(line.split()[0] == "Phone" for line in said), (name, shown[name][1])
    disk = shown["disk-full"][1]
    assert disk.index(next(x for x in disk if "Free up" in x)) < disk.index(
        next(x for x in disk if "To continue" in x))  # free up first, then continue


def test_piped_output_keeps_each_text_on_one_line(capsys):
    """Off a terminal (a file, a pipe, a CI log) nothing is wrapped: a path copied from it stays whole."""
    from harmonify.terminal import blocks

    path = "/home/someone/" + "a-long-folder-name/" * 8 + "MIGRATION-REPORT.html"
    blocks.say(f"Report: {path}")
    blocks.say(f"Log: {path}", err=True)
    assert capsys.readouterr() == (f"Report: {path}\n", f"Log: {path}\n")


def test_migrating_says_its_waiting(tmp_path, monkeypatch):
    """Migrating's time on the Time page sets this run's pauses since round 1 apart, and keeps them once done."""
    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    state.begin("migrating")
    now = time.time()
    state.steps["migrating"].began = now - 1202
    m.records.mkdir(parents=True, exist_ok=True)
    with open(m.records / records.RECORDS, "a") as f:
        for r in ({"type": "run-start", "t": now - 1500}, {"type": "pause", "id": "a", "t": now - 1400},
                  {"type": "resume", "id": "a", "t": now - 1300}, {"type": "pause", "id": "b", "t": now - 600},
                  {"type": "resume", "id": "b", "t": now - 420}, {"type": "pause", "id": "c", "t": now - 150}):
            f.write(json.dumps(r | {"t": records.utc(r["t"])}) + "\n")
    state.page, state.opened_wall = "time", now - 1500  # the screen opened with the run
    lines = frame(state, 100, 40, None)
    numbers = lines[next(i for i, line in enumerate(lines) if messages.t("screen.time.paused") in line) + 1]
    # the rounds without their pauses; every pause since the run opened, the one before the first round too
    assert "14 min" in numbers and "7 min" in numbers, lines
    state.page = "run"
    # the time left: whole in a narrow window, still calculated with no feature list yet
    assert any(messages.t("left.unknown") in row for row in frame(state, 40, 40, None))
    state.pause = Paused("network", {}, now - 150, now + 60)  # no countdown while paused
    assert messages.t("left.unknown") not in "\n".join(frame(state, 100, 40, None))
    state.pause = None
    state.end("migrating")
    assert state.steps["migrating"].waited == pytest.approx(330, abs=2)
    state.page = "time"  # a finished step's time stands still: an hour into the final build it says the same
    with open(m.records / records.RECORDS, "a") as f:  # a 20 min wait for the phone during the final install
        for r in ({"type": "resume", "id": "c", "t": now}, {"type": "pause", "id": "d", "t": now + 600},
                  {"type": "resume", "id": "d", "t": now + 1800},
                  # and a round of an earlier run that harmonify was closed during: never "running"
                  {"type": "session-start", "kind": "round", "n": 1, "stream": "1.jsonl", "t": now - 90000}):
            f.write(json.dumps(r | {"t": records.utc(r["t"])}) + "\n")
    monkeypatch.setattr(time, "time", lambda now=time.time(): now + 3600)
    lines = frame(state, 100, 40, None)
    numbers = lines[next(i for i, line in enumerate(lines) if messages.t("screen.time.paused") in line) + 1]
    # the run is 85 min old: 14 min of rounds, 27 min paused (7 + 20), the other 43 min harmonify's own steps
    assert [x for x in numbers.split("  ") if "min" in x] == ["14 min", "43 min", "27 min"], numbers
    assert messages.t("screen.running") not in "\n".join(lines)


def test_a_continued_run_counts_the_earlier_rounds(tmp_path):
    """The Time page's rounds are the whole migration's and its own steps this run's; a finishing run shows old rounds."""
    from harmonify.migration.activity import Step

    def numbers(state):
        state.page = "time"
        lines = frame(state, 100, 40, None)
        row = lines[next(i for i, line in enumerate(lines) if messages.t("screen.time.paused") in line) + 1]
        return [x.strip() for x in row.split("  ") if "min" in x]

    m, now = mig(tmp_path / "Cool_20261024-120000"), time.time()
    m.records.mkdir(parents=True, exist_ok=True)
    with open(m.records / records.RECORDS, "a") as f:  # an earlier run: one round of 30 min
        for r in ({"type": "run-start", "t": records.utc(now - 90000)},
                  {"type": "round", "n": 1, "start": records.utc(now - 90000), "end": records.utc(now - 88200)},
                  {"type": "run-end", "t": records.utc(now - 88200)}):
            f.write(json.dumps(r) + "\n")
    state = State(m, "Cool")  # this run: 30 min old, its rounds began 20 min ago
    state.opened_wall = now - 1805  # whole minutes: a few seconds over
    state.begin("migrating")
    state.steps["migrating"].began = now - 1202
    assert numbers(state) == ["50 min", "10 min", "0 min"]
    state = State(m, "Cool")  # a run that only finishes, 10 min in (cli.migrate._live sets the step done)
    state.opened_wall, state.steps["migrating"] = now - 605, Step("done")
    assert numbers(state) == ["30 min", "10 min", "0 min"]


def test_migrating_ends_with_the_rounds(tmp_path, monkeypatch):
    """When the rounds end, Migrating is done: one step at a time shows ● while the stop and the report run."""
    m = mig(tmp_path / "Cool_20261024-120000")
    _loop_fakes(monkeypatch)
    one_round(monkeypatch)
    state = State(m, "Cool")
    agent_loop._sessions(FakeRun(m, "exit 0"), m, "m", (1, "t", "b"), "s", [], "emulator", state)
    state.begin("report")
    lines = frame(state, 100, 40, None)
    steps = next(line for line in lines if messages.t("screen.step.report") in line)
    assert state.steps["migrating"].status == "done" and steps.count("●") == 1 and "✓ Migrating" in steps, lines


# harmonify migrate's run under the live screen, in a child on a real pty: the loop's _run with fakes (no systemd, no
# phone); "install": a stand-in for src-install that sleeps and records the signals it gets, started in the
# terminal's foreground group (where any forgotten child would be); "wait": the main thread blocked in a long wait
RUN = r"""
import os, select, subprocess, sys, termios, threading
from pathlib import Path
from harmonify import signing
from harmonify.cli import migrate
from harmonify.migration import agent_loop, index, layout
from harmonify.system import dbus, disk, power

def no_bus(*a, **k):
    raise OSError("no D-Bus in tests")

dbus.call = no_bus  # no real sleep lock or desktop notification from a test
from harmonify.terminal import screen
screen.STOP_WINDOW = 3  # the Ctrl+C test waits it out: 3 s, not 5
disk.low = lambda paths, need=disk.NEED: []  # never this machine's free space
power.on_battery = lambda: None
m, mode, out = layout.Migration(Path(sys.argv[1])), sys.argv[2], Path(sys.argv[3])
print("TTY=" + os.ttyname(0), flush=True)

class Run:
    def __init__(self, work): self.p = {}
    def open(self): pass
    def start(self, name, argv, **popen):
        if name == "install":  # the stand-in for harmonify's own src-install
            argv = [str(out.parent / "install.sh")]
        self.p[name] = subprocess.Popen(argv, **popen)
        return self.p[name]
    def stop(self, name, grace):
        if name in self.p:
            self.p[name].terminate()
            self.p[name].wait()
    def running(self, name): return False
    def close(self): pass

class Relay:
    def __init__(self, *a, **k): pass
    def start(self): return 1
    token, signing_problem, mailbox, stopping = "t", None, None, None
    def refuse(self): pass
    def wait(self): pass
    def open_hm_build(self, build): pass

def loop(run, m, model, agent, serial, current, source, state=None, *rest):
    print("a stray stderr line", file=sys.stderr)  # into the log, never over the screen
    if mode == "question":  # a question under the screen, as a pause's offer or the Android build asks one
        from harmonify import terminal
        from harmonify.migration import phones
        phones.ask_under(m, state, lambda hook: terminal.confirm(
            "Accept Google's licence x?", default=None, warn=["Google's licence x is in ~/licence-x.txt."],
            esc_cancels=False, hook=hook), False)
    if mode == "bell":  # a question's notification names what it asks about
        state.live.bell("NOTE standin-key-pwd SAID")
    threading.Event().wait(600)
    return "cap", ""

agent_loop.Run, agent_loop.Relay, agent_loop._session_loop = Run, Relay, loop
agent_loop.hm_serial = agent_loop.hm_lock = lambda *a: "x"
agent_loop.start_servers = agent_loop._before_session = lambda *a, **k: None
agent_loop.write_agent_files = lambda *a, **k: {}
agent_loop._write_report = lambda m, state=None: None
index.add = index.twin = lambda *a: None
if mode == "bad":  # every frame holds a character the terminal's encoding can't take
    frame = migrate.frame
    migrate.frame = lambda *a: ["\ud800", *frame(*a)[1:]]  # a lone surrogate: no error handler writes it
if mode == "broken":  # no frame can be made, from the first on
    migrate.frame = lambda *a: 1 / 0
before = termios.tcgetattr(0)
before[3] &= ~termios.PENDIN  # macOS's kernel sets it when a question ends
os.environ["HARMONIFY_SERIAL"] = "standin-hm"  # a fixed phone: never matched
signer = type("S", (), {"key_pwd": "standin-key-pwd", "keystore_pwd": "k2"})()
code = migrate._run(m, layout.open(m.folder)[1], signing.Ready(signing.Choice("0" * 16, "1" * 16, "b"), signer, None),
                    None)
try:
    after = termios.tcgetattr(0)
    after[3] &= ~termios.PENDIN
    out.write_text(repr((after == before, bool(select.select([0], [], [], 0.3)[0]))))
except termios.error:  # the window is gone
    pass
raise SystemExit(code)
"""
INSTALL = """#!/bin/sh
echo $$ > "{d}/install.pid"
for s in INT TSTP HUP; do trap "echo $s >> '{d}/signals'" $s; done
trap "echo TERM >> '{d}/signals'; exit 143" TERM
while :; do sleep 1 & wait $!; done
"""
PROMPT, HINT = b"Press Ctrl+C again within 5 s to stop", b"Ctrl+Z doesn't pause harmonify"


class Pty:
    """A child on a fresh 120x40 pty; `out` is everything it printed."""

    def __init__(self, argv):
        env = {k: v for k, v in os.environ.items() if k not in ("NO_COLOR", "LANGUAGE", "COLUMNS", "LINES")}
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.execve(sys.executable, [sys.executable, "-I", *argv], env | {"TERM": "xterm", "LC_ALL": "C.UTF-8"})
            finally:
                os._exit(127)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        self.out = b""

    def pump(self, seconds=0.05):
        if self.fd >= 0 and select.select([self.fd], [], [], seconds)[0]:
            with contextlib.suppress(OSError):
                self.out += os.read(self.fd, 65536)
        return self.out

    def until(self, check, timeout=15):
        deadline = time.monotonic() + timeout
        while not check():
            assert time.monotonic() < deadline, self.out[-3000:]
            self.pump()

    def wait(self, timeout=15):
        """The exit code, within `timeout`."""
        deadline = time.monotonic() + timeout
        while True:
            done, status = os.waitpid(self.pid, os.WNOHANG)
            if done:
                return os.waitstatus_to_exitcode(status)
            assert time.monotonic() < deadline, self.out[-3000:]
            self.pump()

    def close(self):
        with contextlib.suppress(OSError):
            os.kill(self.pid, signal.SIGKILL)
        if self.fd >= 0:  # first: macOS's exit waits for the terminal's unread output while the other end is open
            os.close(self.fd)
            self.fd = -1
        with contextlib.suppress(ChildProcessError):
            os.waitpid(self.pid, 0)


def _migration(tmp_path, apk):
    m = mig(tmp_path / "Cool_20261024-120000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "app_id": "com.x", "project": "/p"})
    if apk:
        (m.records / "original-app.apk").write_bytes(b"apk")
        (tmp_path / "install.sh").write_text(INSTALL.format(d=tmp_path), encoding="utf-8")
        (tmp_path / "install.sh").chmod(0o755)
    return m


def _start(tmp_path, mode):
    m = _migration(tmp_path, mode == "install")
    child = Pty(["-c", RUN, str(m.folder), mode, str(tmp_path / "result")])
    child.until(lambda: b"\x1b[?1049h" in child.out and b"Migrating" in child.out)  # on the alternate screen
    return m, child


def _alive(pid):
    try:  # running or sleeping, not stopped (T) or gone
        # macOS calls a process asleep for over 20 s idle
        return psutil.Process(pid).status() in (psutil.STATUS_RUNNING, psutil.STATUS_SLEEPING, psutil.STATUS_IDLE)
    except psutil.NoSuchProcess:
        return False


@pytest.mark.posix  # a real pty
def test_ctrl_c_twice_stops_and_no_child_gets_the_keys(tmp_path):
    """Under the screen one Ctrl+C asks, Ctrl+Z hints, neither reaches the child, and two in the window stop the run."""
    m, child = _start(tmp_path, "install")
    try:
        child.until(lambda: (tmp_path / "install.pid").exists())
        install = int((tmp_path / "install.pid").read_text())
        os.write(child.fd, b"\x03")
        child.until(lambda: PROMPT in child.out)
        os.write(child.fd, b"\x1a")
        child.until(lambda: HINT in child.out)
        time.sleep(0.5)
        assert _alive(child.pid) and _alive(install) and not (tmp_path / "signals").exists()
        os.write(child.fd, b"echo typed-during-the-run\r")
        time.sleep(3.5)  # the window (3 s here) is over: the next press asks again
        seen = len(child.out)
        os.write(child.fd, b"\x03")
        child.until(lambda: PROMPT in child.out[seen:])
        time.sleep(1)
        assert _alive(child.pid) and _alive(install)
        pressed = time.monotonic()
        os.write(child.fd, b"\x03")
        code = child.wait()
        assert time.monotonic() - pressed < 2 and code == 130
        assert (tmp_path / "signals").read_text().split() == ["TERM"]  # ended by harmonify's stop, nothing else
        ends = [r for r in records.read(m) if r["type"] == "run-end"]
        assert [e["reason"] for e in ends] == ["stopped"]
        assert ast.literal_eval((tmp_path / "result").read_text()) == (True, False)  # restored; typing thrown away
        assert b"stopped after" in child.out and b"harmonify migrate Cool_20261024-120000" in child.out
    finally:
        child.close()
    m, child = _start(tmp_path / "w", "wait")
    try:
        child.until(lambda: [r["type"] for r in records.read(m)] == ["run-start"])
        time.sleep(0.5)  # in the loop's wait
        for _ in range(2):
            os.write(child.fd, b"\x03")
            child.until(lambda: PROMPT in child.out)
        pressed = time.monotonic()
        assert child.wait() == 130 and time.monotonic() - pressed < 2
        assert [r["reason"] for r in records.read(m) if r["type"] == "run-end"] == ["stopped"]
    finally:
        child.close()


@pytest.mark.posix  # a real pty
def test_ctrl_c_in_a_pause_question_still_ends_cleanly(tmp_path):
    """Ctrl+C twice at a pause's question stops the run, and the end screen prints on a cleared screen."""
    m, child = _start(tmp_path, "question")
    try:
        child.until(lambda: b"Accept Google's licence x?" in child.out)
        child.until(lambda: b"Ctrl+C twice" in child.out.rsplit(b"Accept Google's licence x?", 1)[1])
        assert "←→".encode() not in child.out.rsplit(b"Accept Google's licence x?", 1)[1]  # the arrows answer it
        asked = child.out.rsplit(b"Accept Google's licence x?", 1)[1]
        assert "┃ · Google's licence x is in ~/licence-x.txt.".encode() in re.sub(rb"\x1b\[[0-9;]*m", b"", asked)
        for _ in range(2):
            os.write(child.fd, b"\x03")
            time.sleep(0.3)
        assert child.wait() == 130
        assert [r["reason"] for r in records.read(m) if r["type"] == "run-end"] == ["stopped"]
        end = re.sub(rb"^(\x1b\[[?<>]?[0-9;]*[hlu])*", b"", child.out.rsplit(b"\x1b[?1049l", 1)[1])  # its modes off
        assert end.startswith(b"\x1b[H\x1b[2J") and b"stopped after" in end and "┃".encode() not in end
    finally:
        child.close()


@pytest.mark.posix  # a real pty
@pytest.mark.parametrize("mode", ["bad", "broken"])
def test_a_failing_frame_keeps_ctrl_c(tmp_path, mode):
    """A frame that can't be drawn is logged once, and Ctrl+C twice still stops the run."""
    m = _migration(tmp_path, False)
    child = Pty(["-c", RUN, str(m.folder), mode, str(tmp_path / "result")])
    try:
        child.until(lambda: [r["type"] for r in records.read(m)] == ["run-start"])
        time.sleep(1)
        os.write(child.fd, b"\x03")
        time.sleep(1)
        os.write(child.fd, b"\x03")
        assert child.wait(5) == 130
        assert [r["reason"] for r in records.read(m) if r["type"] == "run-end"] == ["stopped"]
        assert (m.logs / "harmonify-001.log").read_text().count("the live screen failed; it goes on") == 1
    finally:
        child.close()


@pytest.mark.posix  # a real pty
def test_a_notification_on_the_live_screen_is_masked(tmp_path):
    """A notification on the live screen goes through the run's mask like every screen line."""
    m, child = _start(tmp_path, "bell")
    try:
        child.until(lambda: b"\aNOTE " in child.out)
        child.until(lambda: b" SAID" in child.out.rsplit(b"\aNOTE ", 1)[1])
        assert b"standin-key-pwd" not in child.out.rsplit(b"\aNOTE ", 1)[1].split(b" SAID")[0]
    finally:
        child.close()


STILL = r"""
import time
from harmonify.terminal import screen

def render(width, height, notice):
    with open({asked!r}, "ab") as f:
        f.write(b".")
    return [" STILL LINE"]

with screen.Live(render, "stop?"):
    time.sleep(60)
"""


@pytest.mark.posix  # a real pty
def test_a_live_screen_that_did_not_change_writes_nothing(tmp_path):
    """A live screen that didn't change writes nothing to the terminal."""
    asked = tmp_path / "asked"
    child = Pty(["-c", STILL.format(asked=str(asked))])
    try:
        times = lambda: asked.stat().st_size if asked.exists() else 0
        child.until(lambda: b"STILL LINE" in child.out and times() >= 3)  # drawn, and a tick after it
        drawn = len(child.pump(0.2))
        child.until(lambda: times() >= 6)
        assert len(child.pump(0.2)) == drawn, child.out[drawn:]
    finally:
        child.close()


ALONE = r"""
import time
from harmonify.terminal import screen

def pick(name):
    with open({seen!r}, "a", encoding="utf-8") as f:
        f.write(name + ("! " if live.alone() else " "))

with screen.Live(lambda width, height, notice: ["PASTE TEST"], "stop?", pick=pick) as live:
    time.sleep(60)
"""


@pytest.mark.posix  # a real pty
def test_only_a_key_typed_by_itself_counts_as_typed_alone(tmp_path):
    """A paste is keys that come together: none of them is typed alone, its last one neither (the run page's S opens
    its line only when typed)."""
    seen = tmp_path / "seen"
    child = Pty(["-c", ALONE.format(seen=str(seen))])
    try:
        keys = lambda: seen.read_text(encoding="utf-8") if seen.exists() else ""
        child.until(lambda: b"PASTE TEST" in child.out)
        os.write(child.fd, b"pastes")
        child.until(lambda: keys() == "p a s t e s ")
        os.write(child.fd, b"s")
        child.until(lambda: keys() == "p a s t e s s! ")
        # what the terminal itself marks as pasted is never typed alone, however short
        for paste, then in ((b"\x1b[200~s\x1b[201~", "s "), (b"\x1b[200~\r\x1b[201~", "s enter "), (b"\r", "s enter enter! ")):
            os.write(child.fd, paste)
            child.until(lambda: keys() == "p a s t e s s! " + then)
    finally:
        child.close()


@pytest.mark.posix  # a real pty
def test_closed_window_is_interrupted(tmp_path):
    m, child = _start(tmp_path, "wait")
    try:
        child.until(lambda: [r["type"] for r in records.read(m)] == ["run-start"])
        # the round has begun (its stray line is logged): the window closes on a running round, never before it
        child.until(lambda: "a stray stderr line" in (m.logs / "harmonify-001.log").read_text(encoding="utf-8"))
        os.close(child.fd)
        child.fd = -1
        assert child.wait() == 130  # not 120: nothing left to write can fail the exit
        assert [r["reason"] for r in records.read(m) if r["type"] == "run-end"] == ["interrupted"]
        log = (m.logs / "harmonify-001.log").read_text()
        assert "Traceback" not in log, log[log.index("Traceback") - 300:][:4000]
        assert "a stray stderr line" in log and b"stray" not in child.out
    finally:
        child.close()


def _lflag(tty):
    """The terminal's local flags, read afresh: macOS revokes the open descriptors when the session leader dies (here
    the killed child itself; a real terminal's is the shell)."""
    fd = os.open(tty, os.O_RDWR | os.O_NOCTTY)
    try:
        return termios.tcgetattr(fd)[3]
    finally:
        os.close(fd)


@pytest.mark.posix  # a real pty
def test_kill_leaves_the_terminal_usable(tmp_path):
    """A SIGKILL with the screen up, while the run waits for its lock too: the restorer gives the terminal back."""
    for case in ("running", "lock wait"):
        folder = tmp_path / case.replace(" ", "-")
        holder = hold(_migration(folder, False).run_lock) if case == "lock wait" else None
        m, child = _start(folder, "wait")
        try:
            tty = re.search(rb"TTY=(\S+)", child.out)[1]
            assert not _lflag(tty) & termios.ISIG  # the screen's mode
            os.kill(child.pid, signal.SIGKILL)
            deadline = time.monotonic() + 3
            want = termios.ECHO | termios.ICANON | termios.ISIG
            while _lflag(tty) & want != want or not child.out.endswith(restore.LEAVE.encode()):
                assert time.monotonic() < deadline, (case, child.out[-200:])
                child.pump()
        finally:
            child.close()
            if holder:
                holder.kill()
                holder.wait()


QUESTION = r"""
import os
from harmonify import terminal
print("TTY=" + os.ttyname(0), flush=True)
terminal.menu("Pick", ["a", "b"])
"""


@pytest.mark.posix  # a real pty
def test_a_killed_question_leaves_the_terminal_usable():
    """A SIGKILL during a question gives the shell its echo, line editing and signal keys back."""
    child = Pty(["-c", QUESTION])
    try:
        child.until(lambda: b"Enter" in child.out)
        tty = re.search(rb"TTY=(\S+)", child.out)[1]
        want = termios.ECHO | termios.ICANON | termios.ISIG
        assert not _lflag(tty) & want  # the question's mode
        os.kill(child.pid, signal.SIGKILL)
        deadline = time.monotonic() + 3
        while _lflag(tty) & want != want:
            assert time.monotonic() < deadline, child.out[-200:]
            child.pump()
    finally:
        child.close()


@pytest.mark.posix  # a real pty
def test_fg_redraws_a_question_on_a_fresh_line(tmp_path):
    """After Ctrl+Z and fg a question is drawn again below the shell's lines, never over them."""
    seen = []

    def ctrl_z(fd, pid, shown):
        out, deadline = b"", time.monotonic() + 10
        for said in (rb"SHELL-SAID.*Enter", rb"SAID-AGAIN.*Enter"):  # the shell's lines, then the question again
            os.write(fd, b"\x1a")
            while not re.search(said, out, re.S):
                assert time.monotonic() < deadline, out
                if select.select([fd], [], [], 0.1)[0]:
                    out += os.read(fd, 4096)
        seen.append((shown.decode("utf-8", "replace"), out.decode("utf-8", "replace")))
        os.write(fd, b"\x1b[B")
        time.sleep(0.3)
        os.write(fd, b"\r")

    answer, same, out = ask(tmp_path, 'terminal.menu("Pick", ["a", "b", "c"])', "Enter", ctrl_z,
                            shell="echo SHELL-SAID; fg; echo SAID-AGAIN; fg")
    before, during = seen[0]  # what ask() read, and what the shell part read in its middle
    out = before + during + out[len(before):]
    shown = Screen(40)
    shown.write(out)
    rows = [plain(row).strip() for row in shown.rows]
    assert (answer, same) == (1, True)
    at = [next(i for i, row in enumerate(rows) if row.startswith(text)) for text in ("SHELL-SAID", "SAID-AGAIN", "Pick b")]
    assert at == sorted(at), rows  # bash's own "[1]+ Stopped" line comes or not with its version


# On its own console (Windows): the screen up as harmonify migrate has it, then killed outright; a watcher sharing the
# console waits for the restorer to finish and reads both modes
KILLED_WITH_THE_SCREEN_UP = r"""
import json, os, subprocess, sys
from harmonify import terminal
from harmonify.system import win32
from harmonify.terminal import screen

out, watch = sys.argv[1], sys.argv[2]
note = open(out + ".log", "a", encoding="utf-8", buffering=1)  # where it got to, for a failing test's message
try:
    modes = (win32.console_mode(0), win32.console_mode(1))
    vt = terminal.vt_output()  # kept: a dropped one would set the mode back when collected
    vt.__enter__()
    live = screen.Live(lambda width, height, notice: ["Migrating"], "stop?").__enter__()
    up = (win32.console_mode(0), win32.console_mode(1))
    subprocess.Popen([sys.executable, "-I", "-c", watch, str(live._restorer.pid), out, json.dumps([modes, up])],
                     stdin=subprocess.DEVNULL)
    note.write(f"screen up, restorer {live._restorer.pid}, watcher started\n")
except BaseException:
    import traceback
    note.write(traceback.format_exc())
note.close()  # os._exit flushes nothing
os._exit(9)
"""
WATCH = r"""
import json, os, sys, time, psutil
from harmonify.system import win32
note = open(sys.argv[2] + ".log", "a", encoding="utf-8", buffering=1)
note.write("watcher up\n")
start = time.monotonic()
try:
    restorer = psutil.Process(int(sys.argv[1]))
    restorer.wait(20)
except psutil.NoSuchProcess:  # it finished before the watcher looked: a race the old watcher crashed on
    note.write("restorer already gone\n")
except psutil.TimeoutExpired:
    tree = [(p.pid, p.name(), p.status()) for p in [restorer, *restorer.children(recursive=True)]]
    note.write(f"restorer still running after 20 s: {tree}\n")
    raise
note.write(f"restorer gone after {time.monotonic() - start:.1f} s\n")
now = []
for name in ("CONIN$", "CONOUT$"):
    now.append(win32.console_mode(os.open(name, os.O_RDWR | os.O_BINARY)))
with open(sys.argv[2], "w", encoding="utf-8") as f:
    json.dump(json.loads(sys.argv[3]) + [now], f)
"""


@pytest.mark.windows
def test_windows_kill_gives_the_console_back(tmp_path):
    """harmonify killed with the screen up gives the Windows console its input and output modes back."""
    from harmonify.system import win32
    from test_terminal import on_own_console

    before, up, after = on_own_console(tmp_path, KILLED_WITH_THE_SCREEN_UP, WATCH)
    flags = win32.EXTENDED_FLAGS
    assert up[0] & (win32.LINE_INPUT | win32.ECHO_INPUT | win32.PROCESSED_INPUT | win32.QUICK_EDIT) == 0
    assert up[1] & win32.VT_OUTPUT and not before[1] & win32.VT_OUTPUT  # a new console starts without VT
    assert after[0] & ~flags == before[0] & ~flags and after[1] == before[1]


def test_an_ios_build_step_says_xcode(tmp_path):
    """An iOS migration's build step keeps its key, with the iOS label and Xcode's action."""
    m = mig(tmp_path / "Weather_20261104-120000")
    layout.write_record(m, {"format": 1, "id": "abc", "source_platform": "ios"})
    state = State(m, "Weather")
    state.add_build()
    state.begin("android_build")
    state.activity.set("ios_build")
    text = " ".join(line.strip() for line in frame(state, 120, 40, None))
    assert "Building the iOS app" in text and "building with Xcode" in text and "Android app" not in text
    state.built = "Weather"
    state.end("android_build")
    assert "✓ iOS build (debug, Weather)" in " ".join(line.strip() for line in frame(state, 120, 40, None))


def test_an_ios_build_fix_round_says_ios(tmp_path):
    """The build-fix agent's line and its building word name the iOS app on an iOS migration."""
    m = mig(tmp_path / "Weather_20261104-120000")
    layout.write_record(m, {"format": 1, "id": "abc", "source_platform": "ios"})
    state = State(m, "Weather")
    state.add_build()
    state.begin("android_build")
    state.fixing = 2
    state.activity.set("build_fix_build")
    text = " ".join(line.strip() for line in frame(state, 100, 40, None))
    assert "The AI is fixing the iOS build (round 2)" in text and "● building the iOS app" in text, text


def test_an_ios_migration_names_its_xcode_project(tmp_path):
    """An iOS migration's steps and its reading action name the iOS project, not Android's."""
    m = mig(tmp_path / "Weather_20261104-120000")
    layout.write_record(m, {"format": 1, "id": "abc", "source_platform": "ios"})
    state = State(m, "Weather")
    state.end("checked")
    state.end("copied")
    state.begin("migrating")
    state.activity.set("reading")
    text = " ".join(line.strip() for line in frame(state, 100, 40, None))
    assert "● reading the iOS source" in text and "Android" not in text, text


def test_an_ios_migration_keeps_one_phone_plugged_in(tmp_path):
    """The original runs in the Mac's own iOS Simulator: only the HarmonyOS phone is plugged in."""
    m = mig(tmp_path / "Weather_20261104-120000")
    layout.write_record(m, {"format": 1, "id": "abc", "source_platform": "ios"})
    state = State(m, "Weather")
    state.source = "simulator"
    text = " ".join(line.strip() for line in frame(state, 100, 40, None))
    assert "the HarmonyOS phone plugged in" in text and "both phones" not in text, text
    # the original on the customer's own iPhone: its step says so, and an action there names it
    state.source = "iphone"
    state.begin("original")
    state.activity.devices = lambda: ("iphone", "HM1")
    state.activity.feed(_use("Bash", {"command": "./hmfy src-screenshot a.png"}))
    text = " ".join(line.strip() for line in frame(state, 120, 40, None))
    assert messages.t("screen.step.iphone_start") in text and messages.t("screen.place.iphone") in text, text
    assert "both phones" in text and "Android" not in text, text


def test_the_word_follows_the_open_tool_and_the_dot_what_runs(tmp_path):
    """The status line's word is the newest tool use still running; the Activity list's dot is on only while its
    newest action runs."""
    a = Activity(tmp_path, None)

    def use(i, name, inp):
        a.feed(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": i, "name": name, "input": inp}]}}))

    def done(i):
        a.feed(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": i, "content": "ok"}]}}))

    use("r", "Read", {"file_path": str(tmp_path / "source" / "A.java")})
    assert a.word() == "exploring" and a.busy()
    use("b", "Bash", {"command": "./hmfy build"})
    assert a.word() == "building"
    done("b")
    assert a.word() == "exploring" and not a.busy()  # the read still runs; the newest action is over
    done("r")
    assert a.word() == "working"

    m = mig(tmp_path / "Cool_20261024-120000")
    state = State(m, "Cool")
    state.begin("migrating")
    state.activity = a

    def dotted():
        return [line for line in map(plain, frame(state, 100, 40, None)) if "●" in line and "Migrating" not in line]

    assert dotted() == []
    use("i", "Bash", {"command": "./hmfy install"})
    assert len(dotted()) == 2  # the title's and the newest row's


def test_a_build_fix_session_says_its_words(tmp_path):
    """The build-fix session's own Activity names the line's word: an edit of a build file is Coding."""
    state = State(mig(tmp_path / "Cool_20261024-120000"), "Cool")
    state.begin("migrating")
    fix = Activity(tmp_path, None)
    fix.fix = True
    state.activity, now = fix, [0.0]
    state.ai = StreamLog(fix.backend, clock=lambda: now[0])
    state.shown = Steady(clock=lambda: now[0])
    line = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "e", "name": "Edit", "input": {"file_path": "app/build.gradle"}}]}})
    state.ai.feed(line)
    fix.feed(line)
    now[0] = 5
    assert "Coding · 5 s" in "\n".join(map(plain, frame(state, 100, 40, None)))


def test_the_mark_turns_ten_times_a_second(tmp_path, monkeypatch):
    """While the AI line shows, its working mark turns ten times a second and nothing else on the screen moves; the
    screen reads keys every FAST seconds then, every TICK otherwise. A screen that draws once a tick turns it a frame
    a tick, never skipping frames."""
    from types import SimpleNamespace

    from harmonify.terminal import screen

    state = State(mig(tmp_path / "Cool_20261024-120000"), "Cool")
    state.begin("migrating")
    clock = [0.0]
    state.ai = StreamLog(state.activity.backend, clock=lambda: clock[0])
    state.shown = Steady(clock=lambda: clock[0])
    clock[0] = 30.0
    monkeypatch.setattr(terminal_keys.tty, "braille", lambda: True)
    now = [1000.05]
    state.opened = now[0]  # read from the real clock: the header's minutes would change between the frames
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(screen, "live", SimpleNamespace(fast=lambda: True))
    first = list(map(plain, frame(state, 100, 40, None)))
    now[0] += screen.FAST
    second = list(map(plain, frame(state, 100, 40, None)))
    changed = [(a, b) for a, b in zip(first, second, strict=True) if a != b]
    assert len(changed) == 1, changed
    a, b = changed[0]
    at = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
    assert a[:at] == b[:at] and a[at + 3:] == b[at + 3:] and "Starting" in a  # only the mark's three cells
    monkeypatch.setattr(screen, "live", SimpleNamespace(fast=lambda: False))  # the fix mode's, the classic console's
    assert list(map(plain, frame(state, 100, 40, None))) == list(map(plain, frame(state, 100, 40, None)))
    still = list(map(plain, frame(state, 100, 40, None)))
    now[0] -= screen.FAST
    assert list(map(plain, frame(state, 100, 40, None))) == still  # one frame a tick: 0.1 s later, the same
    reads: list[float] = []
    for fast in (True, False):
        shown = screen.Live(lambda w, h, n: [], "stop?", fast=lambda: fast)  # noqa: B023
        monkeypatch.setattr(shown, "_paint", lambda: None)
        monkeypatch.setattr(screen.keys, "read_key", lambda fd, timeout: reads.append(timeout) or shown._stop.set())  # noqa: B023
        shown.fd = 0
        shown._tick()
    assert reads == [screen.FAST, screen.TICK]


def test_a_frame_between_ticks_redraws_only_its_changed_row():
    """Between the live screen's ticks a frame redraws only the rows that changed (the AI line's turning mark); a
    tick's frame still redraws every cell, as it always did."""
    from textual.drivers.headless_driver import HeadlessDriver

    from harmonify.terminal import canvas

    written: list[str] = []

    class Counting(HeadlessDriver):
        is_headless = property(lambda self: False)

        def _get_terminal_size(self):
            return 80, 24

        def write(self, data):
            written.append(data)

        def flush(self):
            pass

    app = canvas._Canvas(ansi_color=True, driver_class=Counting)
    runs = threading.Thread(target=lambda: app.run(mouse=False), daemon=True)
    runs.start()

    def drawn(lines, whole):
        written.clear()
        app.call_from_thread(app.paint, lines, None, None, False, whole)
        end = time.monotonic() + 5
        while not written and time.monotonic() < end:  # Textual draws when it is next idle
            time.sleep(0.01)
        time.sleep(0.1)
        return "".join(written)

    try:
        while not app.is_running:
            time.sleep(0.01)
        rows = [f"row {i:02} " + "x" * 60 for i in range(20)]
        assert all(row in drawn(rows, True) for row in rows)
        rows[5] = "⠷⠁⠀" + rows[5][3:]
        between = drawn(rows, False)
        assert "⠷⠁⠀" in between and not any(f"row {i:02}" in between for i in range(20) if i != 5), between
        rows[5] = "⠧⠂⠁" + rows[5][3:]
        assert all(row in drawn(rows, True) for row in rows)
    finally:
        app.call_from_thread(app.exit)
        runs.join(5)
