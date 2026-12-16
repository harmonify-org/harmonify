import signal
import subprocess
import sys
import time

import pytest

from harmonify.ai import claude_code
from harmonify.migration import agent_loop, log
from test_records import FakeRun, _loop_fakes, end_tree, mig, one_round, sh, stand_in_tools


def test_session_end_terms_before_kill(tmp_path, monkeypatch):
    first, last = '{"type":"result","result":"first"}', '{"type":"result","result":"last"}'
    stand_in_tools(monkeypatch)

    class FakeRun:  # the fake claude prints two results, then hangs as `sleep`
        work = tmp_path
        calls: list[tuple[object, ...]] = []

        def start(self, name, argv, **popen):
            self.calls.append(("start", name))
            self.env = popen["env"]
            self.p = subprocess.Popen(sh(f"echo '{first}'; echo '{last}'; exec sleep 30"), **popen)
            return self.p

        def stop(self, name, grace):
            self.calls.append(("stop", name, grace))
            end_tree(self.p)

    monkeypatch.setattr(agent_loop, "SESSION_SECONDS", 3)  # after both results even on a slow machine's shell start
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    one_round(monkeypatch)  # the hang guard ends it
    m = mig(tmp_path)
    run = FakeRun()
    with log.opened(m):
        agent_loop._sessions(run, m, "m", (1, "t", "b"), "s", [], "emulator")
    assert run.calls == [("start", "session1"), ("stop", "session1", 10)]  # never a kill of its own
    # Claude Code's own sandbox (Linux, macOS) keeps Claude Code's temp folder in /tmp; harmonify's box, the round's
    tmp = "/tmp" if claude_code.OWN_SANDBOX else str(m.work / ".harmonify/tmp")
    assert run.env["TMPDIR"] == run.env["CLAUDE_CODE_TMPDIR"] == tmp
    assert not (m.work / ".harmonify/tmp").exists()
    line = (m.logs / "harmonify-001.log").read_text()
    assert "session 1 end: exit timeout" in line and ": last" in line, line


# the loop's own try/finally with fakes: every stop step sleeps, so the second SIGINT lands inside the stop sequence;
# a step prints its name only when it finished, and relay.wait fails after printing (the next steps must still run)
STOP = """
import sys, time
from pathlib import Path
from harmonify.migration import agent_loop, layout

def step(name, fail=False):
    time.sleep(0.2)
    print(name, flush=True)
    if fail:
        raise RuntimeError(name)

class Run:
    def __init__(self, work): pass
    def open(self): pass
    def running(self, name): return True
    def close(self): step("close")

class Relay:
    def __init__(self, *a, **k): pass
    def start(self): return 1
    token, signing_problem, mailbox, stopping = "t", None, None, None
    def open_hm_build(self, build): pass
    def refuse(self): step("refuse")
    def wait(self): step("wait", fail=True)

def sessions(run, m, model, agent, serial, current, source, state=None, *rest):
    current[:] = [1, 0.0]
    print("ready", flush=True)
    time.sleep(30)

agent_loop.Run, agent_loop.Relay, agent_loop._sessions = Run, Relay, sessions
agent_loop.hm_serial = agent_loop.hm_lock = lambda *a: "x"
agent_loop._end_session = lambda *a: step("session")
agent_loop.emulator.stop = lambda run: step("emulator")
try:
    agent_loop._run(layout.Migration(Path(sys.argv[1])), "m", None, "b", "emulator")
except agent_loop.Stopped:
    print("stopped", flush=True)
"""


@pytest.mark.posix  # POSIX signals: Windows stops a run with Ctrl+C through its console (test_jobs)
def test_second_signal_doesnt_cut_finally(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", STOP, str(mig(tmp_path).folder)], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline() == "ready\n"
    p.send_signal(signal.SIGINT)
    time.sleep(0.05)
    p.send_signal(signal.SIGINT)
    out, _ = p.communicate(timeout=30)
    assert out.split() == ["refuse", "session", "wait", "emulator", "close", "stopped"]


def test_drop_tmp_removes_read_only_folders(tmp_path):
    # the agent copied the read-only source into its temp folder (cp keeps modes)
    ro = tmp_path / ".harmonify/tmp/x"
    (ro / "locked").mkdir(parents=True)
    (ro / "f").write_text("x")
    (ro / "locked").chmod(0o000)
    ro.chmod(0o555)
    try:
        agent_loop._drop_tmp(tmp_path)
        assert not (tmp_path / ".harmonify/tmp").exists()
    finally:  # a failed run must not leave folders pytest can't delete (/tmp is a small RAM disk here)
        for d in (ro, ro / "locked"):
            if d.exists():
                d.chmod(0o700)


@pytest.mark.posix  # SIGHUP and nohup are POSIX's
def test_nohup_keeps_sighup_ignored():
    saved = {s: signal.getsignal(s) for s in agent_loop.SIGNALS}
    try:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)  # started with nohup
        agent_loop._handle(agent_loop._stop_on_signal)
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
        assert signal.getsignal(signal.SIGINT) is agent_loop._stop_on_signal
    finally:
        for s, h in saved.items():
            signal.signal(s, h)


def test_a_stopped_rounds_record_keeps_its_timing(tmp_path, monkeypatch):
    """A stop mid-round keeps the round's span, tool time and connection time; the span starts with the round."""
    from harmonify.migration import records

    _loop_fakes(monkeypatch)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: time.sleep(1.5))  # an emulator boot
    monkeypatch.setattr(agent_loop.network, "connect_ms", lambda url: 183)

    def signal_arrives(*a, **k):
        raise agent_loop.Stopped("signal")

    monkeypatch.setattr(agent_loop, "_wait_session", signal_arrives)
    m, current = mig(tmp_path), []
    run = FakeRun(m.work)
    with log.opened(m):
        with pytest.raises(agent_loop.Stopped):
            agent_loop._sessions(run, m, "m", (1, "t", "b"), "s", current, "emulator")
        agent_loop._end_session(run, m, *current[:2], "stopped", *current[2:])  # the stop's step (_end)
    rec = [r for r in records.read(m) if r["type"] == "round"][-1]
    assert (rec["exit"], rec["tools_s"], rec["connect_ms"], rec["connect_host"]) == ("stopped", 0, 183,
                                                                                    "api.anthropic.com")
    assert 0 <= rec["span_s"] < 1.5
    assert "cleanup failed" not in (m.logs / "harmonify-001.log").read_text()  # its backend, never the reader
