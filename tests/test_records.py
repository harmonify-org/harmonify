import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harmonify.migration import agent_loop, finish, layout, records
from harmonify.migration.activity import State
from harmonify.migration.stream import StreamLog
from test_app_identity import TEMPLATE, _set_identity


def mig(folder):
    """A migration folder with its work, records and sessions folders (no record)."""
    m = layout.Migration(folder)
    for d in (m.work, m.sessions):
        d.mkdir(parents=True, exist_ok=True)
    return m


def stand_in_tools(monkeypatch):
    """A HarmonyOS tools folder for a loop test (the session's rules name it): never this computer's own tools, which
    `isolate` hides."""
    tools = Path(os.environ["HARMONIFY_CONFIG_DIR"]).parent / "tools"
    tools.mkdir(exist_ok=True)
    monkeypatch.setenv("HARMONIFY_SDK_HOME", str(tools))


# the loop's wait step in tests: longer than a stand-in round takes to start and print (Git Bash: ~50 ms on Windows),
# so a quick round ends before the first poll as it does on Linux
STEP = 0.2 if os.name == "nt" else 0.01


def sh(*args):
    """`sh -c <args>`: on Windows Git Bash's (the agent's shell under Claude Code there)."""
    from harmonify.system import git

    return [str(git.bash()) if os.name == "nt" else "sh", "-c", *args]


def shell(*argv: str) -> list[str]:
    """`argv` run by name (`hmfy ...`, found on the given environment's PATH) as the agent's shell does: as it is on
    POSIX; on Windows one command line for Git Bash, as the agent's tool hands it over (MSYS reads its own Windows
    command line with other quoting rules than the C runtime's, so `a"b` given to bash.exe as its own argument
    would lose its quote before the agent's command ever runs)."""
    from harmonify.system import git

    return [str(git.bash()), "-c", shlex.join(argv)] if os.name == "nt" else list(argv)


def end_tree(p):
    """Ends a stand-in and whatever it started (Git Bash runs `exec` as a child, and keeps its pipes open)."""
    import psutil

    try:
        tree = psutil.Process(p.pid).children(recursive=True)
    except psutil.Error:
        tree = []
    p.terminate()
    for child in tree:
        try:
            child.kill()
        except psutil.Error:
            pass
    p.wait()


# the hang guard for a fake round meant to finish: far past a busy machine's shell start (Git Bash on a CI runner
# can take over 0.5 s), never reached by a script that ends; a round meant to hang sets its own short guard
FINISHES = 30


class FakeRun:  # as in test_loop_stop: the fake claude runs `script`, ended by `stop`
    def __init__(self, work, script='exec sleep 30'):
        self.work, self.script = work, script

    def start(self, name, argv, **popen):
        self.p = subprocess.Popen(sh(self.script), **popen)
        return self.p

    def stop(self, name, grace):
        if hasattr(self, "p"):
            end_tree(self.p)

    def running(self, name):
        return False

    def close(self):
        pass


def old_finish(monkeypatch):
    """The finish before the feature list: the AI's own DONE counts, and no backstop."""
    monkeypatch.setattr(agent_loop, "_finish_blocker",
                        lambda m: "" if records.journal_says_done(records.journal(m.work)) else "not ready")
    monkeypatch.setattr(agent_loop, "_list_settled", lambda m: True)
    monkeypatch.setattr(agent_loop.endings, "BACKSTOP", 10**6)


def _loop_fakes(monkeypatch):
    stand_in_tools(monkeypatch)
    old_finish(monkeypatch)
    monkeypatch.setattr(agent_loop, "SESSION_SECONDS", FINISHES)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    monkeypatch.setattr(agent_loop.network, "reachable", lambda url: True)  # never a real probe in a test
    monkeypatch.setattr(agent_loop.network, "state", lambda url: "ok")
    monkeypatch.setattr(agent_loop, "Inventory", NoList)


class NoList:
    """No feature list pass (test_inventory runs them)."""

    run_end = None  # as Inventory's: no pass that stops the run

    def __init__(self, *a, **k):
        pass

    def tick(self, boundary):
        pass

    def wait(self, state):
        pass

    def stop(self):
        return {}  # as Inventory's: the stopped session's timing

    def running(self):
        return False


def one_round(monkeypatch):
    """The loop runs one round and then ends as if JOURNAL.md said DONE."""
    calls = []
    monkeypatch.setattr(agent_loop, "_done", lambda m: bool(calls.append(1)) or len(calls) > 1)


def _ends(m):
    return [r for r in records.read(m) if r["type"] == "run-end"]


def test_append_never_raises_and_read_skips_broken(tmp_path, capsys):
    m = layout.Migration(tmp_path)
    m.data.mkdir()
    m.records.write_text("")  # not a folder
    assert records.append(m, "round", n=1) is None
    assert "run record" in capsys.readouterr().err
    m.records.unlink()
    m.records.mkdir()
    records.append(m, "round", n=1, exit=0)
    with open(m.records / records.RECORDS, "a") as f:
        f.write("{broken\n" + "[" * 100_000 + "\n")
    records.append(m, "from-a-newer-harmonify", x=1)
    records.append(m, "run-end", sync=True, reason="cap", n=1, text="")
    got = records.read(m)
    assert [r["type"] for r in got] == ["round", "from-a-newer-harmonify", "run-end"]
    assert all(r["t"].endswith("Z") for r in got) and got[0]["n"] == 1


def test_round_numbering_ignores_run_jsonl(tmp_path, monkeypatch):
    m = mig(tmp_path)
    s = m.sessions
    for name in ("run.jsonl", "1.jsonl", "10.jsonl", "2.jsonl", "x1.jsonl"):
        (s / name).write_text("")
    assert [n for n, _ in records.round_streams(s)] == [1, 2, 10] and records.last_round(m) == 10
    for name in ("1.jsonl", "10.jsonl", "2.jsonl"):
        (s / name).unlink()
    _loop_fakes(monkeypatch)
    quiet = FakeRun(m, """echo '{"type":"result","result":"ok"}'; exit 0""")  # two quiet rounds end the run
    state, waits, seen = State(m), agent_loop._wait_session, []
    monkeypatch.setattr(agent_loop, "_wait_session", lambda *a, **k: seen.append(state.ai) or waits(*a, **k))
    assert agent_loop._session_loop(quiet, m, "m", (1, "t", "b"), "s", [], "emulator", state)[0] == "no-progress"
    assert len(seen) == 2 and all(isinstance(log, StreamLog) for log in seen) and state.ai is None  # the line
    monkeypatch.setattr(agent_loop, "_wait_session", waits)
    assert (s / "1.jsonl").exists() and (s / "2.jsonl").exists() and not (s / "3.jsonl").exists()
    # what the customer wrote and no round gave the AI holds that end off, each message once: it may be what
    # was missing. Here one before the run, and one more as the round added for it works
    from harmonify.migration import talk

    told, waits = mig(tmp_path / "told"), agent_loop._wait_session
    talk.say(told, "the list is under the second tab")

    def said_in_round_3(*a, **k):
        if (told.sessions / "3.jsonl").exists() and len(talk.messages(told)) == 1:
            talk.say(told, "and its icons")
        return waits(*a, **k)

    monkeypatch.setattr(agent_loop, "_wait_session", said_in_round_3)
    assert agent_loop._session_loop(FakeRun(told, quiet.script), told, "m", (1, "t", "b"), "s", [], "emulator")[0] == "no-progress"
    assert (told.sessions / "4.jsonl").exists() and not (told.sessions / "5.jsonl").exists()
    # the same for what they wrote as harmonify wrote DONE after the quiet round that would have ended the run
    late, wrote = mig(tmp_path / "late"), agent_loop._write_done

    def done_as_they_write(work):
        if not talk.messages(late):
            talk.say(late, "the widget too")
        return wrote(work)

    monkeypatch.setattr(agent_loop, "_write_done", done_as_they_write)
    monkeypatch.setattr(agent_loop, "template_values_left", lambda folder: [])
    monkeypatch.setattr(agent_loop, "_finish_blocker", lambda m: talk.blocker(m) or (
        "" if (m.sessions / "2.jsonl").exists() else "L001 is open"))
    assert agent_loop._session_loop(FakeRun(late, quiet.script), late, "m", (1, "t", "b"), "s", [], "emulator")[0] == "no-progress"
    assert (late.sessions / "3.jsonl").exists() and not (late.sessions / "4.jsonl").exists()


def test_a_rounds_temp_folder_is_made_new_before_the_env_makes_its_box(tmp_path, monkeypatch):
    """A round's temp folder is made new before the env makes its box, and never dropped after it."""
    from harmonify.ai.claude_code import ClaudeCode

    m, seen = mig(tmp_path), []
    tmp = m.work / ".harmonify/tmp"
    tmp.mkdir(parents=True)
    (tmp / "a-killed-runs").write_text("")

    class Claude(ClaudeCode):
        def env(self, m, kind="migrate"):
            seen.append(("env", sorted(os.listdir(tmp))))
            (tmp / "xcrun_db").write_text("")  # what the box put there
            return {}

        def effort_env(self, effort):
            return {"EFFORT": effort}

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            seen.append((name, sorted(os.listdir(tmp))))
            assert popen["env"]["EFFORT"] == argv[argv.index("--effort") + 1]  # one effort for command and environment
            return super().start(name, argv, **popen)

    _loop_fakes(monkeypatch)
    quiet = Run(m, """echo '{"type":"result","result":"ok"}'; exit 0""")  # two quiet rounds end the run
    assert agent_loop._session_loop(quiet, m, "m", (1, "t", "b"), "s", [], "emulator", backend=Claude())[0] == \
        "no-progress"
    assert seen == [("env", []), ("session1", ["xcrun_db"]), ("env", []), ("session2", ["xcrun_db"])]


def test_unreadable_sessions_has_no_rounds(tmp_path):
    # the run's start reads it outside the try that ends the run: it must never raise
    m = layout.Migration(tmp_path)
    m.records.mkdir(parents=True)
    m.sessions.mkdir(mode=0o000)
    try:
        assert records.last_round(m) == 0
    finally:
        m.sessions.chmod(0o700)


def test_done_in_last_round_ends_as_done(tmp_path, monkeypatch):
    m = mig(tmp_path)
    shutil.copytree(TEMPLATE, m.work / "migrated")
    _set_identity(m.work / "migrated")
    _loop_fakes(monkeypatch)
    run = FakeRun(m, 'echo DONE > JOURNAL.md; exit 0')
    outcome = agent_loop._sessions(run, m, "m", (1, "t", "b"), "s", [], "emulator")
    assert outcome[0] == "done"  # seen before the next round
    agent_loop._end(run, None, m, [], outcome)
    rounds = [r for r in records.read(m) if r["type"] == "round"]
    assert [(r["n"], r["exit"]) for r in rounds] == [(1, 0)]
    assert [(r["reason"], r["n"]) for r in _ends(m)] == [("done", 1)]


def test_a_refusal_during_the_stop_keeps_done_from_counting(tmp_path):
    """A stop lets the install in flight finish; refused for signing, a DONE already written is not counted."""
    from types import SimpleNamespace

    from harmonify import signing

    m = mig(tmp_path)
    shutil.copytree(TEMPLATE, m.work / "migrated")
    _set_identity(m.work / "migrated")
    (m.work / "JOURNAL.md").write_text("DONE: all features work\n", encoding="utf-8")
    relay = SimpleNamespace(refuse=lambda: None, signing_problem=None, mailbox=None)
    relay.wait = lambda: setattr(relay, "signing_problem", signing.Trouble("install_refused", {"why": "9568322"}))
    agent_loop._end(FakeRun(m), relay, m, [], ("stopped", ""))
    assert [r["reason"] for r in _ends(m)] == ["stopped"]
    assert records.journal(m.work)[0].startswith("NOT DONE: installing on the phone met a signing problem")


def test_stop_during_round_end_writes_one_round(tmp_path):
    m = mig(tmp_path)
    (m.sessions / "1.jsonl").write_text("")
    run, t0 = FakeRun(m), time.time()
    agent_loop._end_session(run, m, 1, t0, 0)
    agent_loop._end(run, None, m, [1, t0], ("stopped", ""))  # the signal came before current.clear()
    rounds = [r for r in records.read(m) if r["type"] == "round"]
    assert len(rounds) == 2 and rounds[0]["n"] == rounds[1]["n"] == 1  # the report keeps the last per n
    assert [(r["reason"], r["n"]) for r in _ends(m)] == [("stopped", 1)]


def test_a_report_needs_a_round_or_a_build_fix_round(tmp_path, monkeypatch):
    """A run that ends before any AI session writes no report; one that ends in the build fix or a round writes it."""
    calls = []
    monkeypatch.setattr(agent_loop, "_write_report", lambda m, state=None: calls.append(m))
    m = mig(tmp_path)
    agent_loop._end(FakeRun(m), None, m, [], ("error", "boom"))
    assert [(r["reason"], r["n"], r["text"]) for r in _ends(m)] == [("error", 0, "boom")] and calls == []
    # a build-fix round's record is enough: its session's log may be lost
    records.append(m, "build-fix-round", n=1, exit="stopped", stream="build-1.jsonl")
    agent_loop._end(FakeRun(m), None, m, [], ("stopped", ""))
    assert [(r["reason"], r["n"]) for r in _ends(m)][1:] == [("stopped", 0)] and calls == [m]
    (m.sessions / "1.jsonl").write_text("")
    agent_loop._end(FakeRun(m), None, m, [], ("cap", ""))
    assert len(_ends(m)) == 3 and calls == [m, m]


# _run itself with fakes; the loop starts and ends round 1, then fails or waits for a signal
RUN = """
import sys, time
from pathlib import Path
from harmonify.migration import agent_loop, layout

m, mode = layout.Migration(Path(sys.argv[1])), sys.argv[2]

class Run:
    def __init__(self, work): pass
    def open(self): pass
    def stop(self, name, grace): pass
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
    (m.sessions / "1.jsonl").write_text("")
    current[:] = [1, time.time()]
    agent_loop._end_session(run, m, 1, current[1], 0)
    current.clear()
    if mode == "error":
        raise SystemExit("stopping: boom")
    print("ready", flush=True)
    for _ in range(3000):  # short sleeps: a signal that lands just before one long sleep starts waits it out
        time.sleep(0.01)

def report(m, state=None):
    with open(m.folder / "reports.txt", "a") as f:
        f.write("report\\n")

agent_loop.Run, agent_loop.Relay, agent_loop._session_loop, agent_loop._write_report = Run, Relay, loop, report
agent_loop.hm_serial = agent_loop.hm_lock = lambda *a: "x"
agent_loop.start_servers = lambda *a: None
try:
    agent_loop._run(m, "m", None, "b", "standin-android")
except (agent_loop.Stopped, SystemExit):
    pass
"""


def test_run_records_its_end(tmp_path, monkeypatch):
    modes = (("error", ("error", "stopping: boom")), ("signal", ("stopped", "")))
    for mode, want in modes[:1] if os.name == "nt" else modes:  # SIGINT to a child is POSIX's
        work = mig(tmp_path / mode)
        p = subprocess.Popen([sys.executable, "-c", RUN, str(work.folder), mode], stdout=subprocess.PIPE, text=True)
        if mode == "signal":
            assert p.stdout.readline() == "ready\n"
            p.send_signal(signal.SIGINT)
        p.communicate(timeout=30)
        got = records.read(work)
        start = got[0]
        assert start["type"] == "run-start" and start["hm_serial"] == "x"
        assert start["effort"] == "medium" and start["source"] == "standin-android"
        assert start["harmonify"] != "?"
        assert [(r["reason"], r["text"], r["n"]) for r in _ends(work)] == [(*want, 1)], json.dumps(got)
        assert (work.folder / "reports.txt").read_text() == "report\n"


@pytest.mark.posix  # FIFOs are POSIX's
def test_a_journal_fifo_never_blocks_the_done_check(tmp_path):
    """JOURNAL.md replaced by a FIFO: the done check answers at once instead of waiting for a writer."""
    m = mig(tmp_path / "m")
    os.mkfifo(m.work / "JOURNAL.md")
    done = []
    reader = threading.Thread(target=lambda: done.append(records.is_done(m)), daemon=True)
    reader.start()
    reader.join(5)
    assert done == [False]


def test_an_oversized_journal_is_never_done_and_never_rewritten(tmp_path):
    """An oversized JOURNAL.md is never read whole: it reads as not done, and the final build never rewrites it."""
    m = mig(tmp_path / "m")
    journal = m.work / "JOURNAL.md"
    journal.write_bytes(b"DONE\n")
    assert records.is_done(m)
    with open(journal, "r+b") as f:
        f.truncate(records.JOURNAL_MAX + 1)
    assert not records.is_done(m)
    finish._journal_not_done(m)
    assert journal.stat().st_size == records.JOURNAL_MAX + 1 and journal.read_bytes()[:5] == b"DONE\n"