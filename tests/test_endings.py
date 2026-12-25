import json
import shutil
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from harmonify import config, messages
from harmonify.ai import custom
from harmonify.cli import migrations
from harmonify.cli.migrate import frame
from harmonify.migration import agent_loop, endings, features, index, log, pause, records, stall
from harmonify.migration.activity import Paused, State
from harmonify.system import network

from test_index import end, hold, make
from test_app_identity import TEMPLATE, _set_identity
from test_records import FINISHES, FakeRun, mig, old_finish, stand_in_tools

OK = '{"type":"result","subtype":"success","is_error":false,"result":"ok"}'


def _rejected(resets_at):
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": resets_at}})


def test_classification(tmp_path):
    """Each round's stream is classified into the right ending (a wrong one stops a good run or waits forever)."""
    def classify(lines, code=0, result=None, reachable=True):
        stream = tmp_path / "s.jsonl"
        stream.write_text("".join(line + "\n" for line in lines))
        called.clear()
        return endings.classify(stream, code, endings.ended(stream), lambda: called.append(1) or reachable)

    called: list[int] = []
    failed = {"type": "result", "is_error": True, "result": "You've hit your weekly limit · resets Aug 31, 10pm"}
    auth = json.dumps({"type": "assistant", "error": "authentication_failed",
                       "message": {"content": [{"type": "text", "text": "Not logged in · Please run /login"}]}})
    allowed = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 1,
                                                                          "overageStatus": "rejected"}})
    said = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "rate limit reached, please log in"}]}})
    assert classify([_rejected(1792438800), json.dumps(failed)], 1, failed) == (
        "usage-limit", {"resets_at": 1792438800, "text": failed["result"]})  # the event wins over the limit's words
    assert classify([json.dumps(failed)], 1, failed)[0] == "plan-limit"
    assert classify([auth], 1)[0] == "logged-out"
    assert classify(["error: unknown option '--effort'"], 1, reachable=False)[0] == "network"
    assert classify(["error: unknown option '--effort'"], 1) == (
        "crash", {"text": "error: unknown option '--effort'", "fix": "claude update"})
    warned = "Claude Code ignored the certificate with SHA-256 fingerprint E7:68 in the NODE_EXTRA_CA_CERTS file"
    init = json.dumps({"type": "system", "subtype": "init", "session_id": "s", "cwd": "c"})
    assert classify([warned, init], 1) == ("crash", {"text": "", "fix": ""})  # said before it ran: not why it stopped
    # Claude Code 2.1.357 gives up on a refused connection: its last retry, its error message, its failed end
    retried = json.dumps({"type": "system", "subtype": "api_retry", "attempt": 10, "max_retries": 10,
                          "error_status": None, "error": "unknown"})
    said = json.dumps({"type": "assistant", "error": "unknown", "message": {"content": [
        {"type": "text", "text": "API Error: Connection refused"}]}})
    gave_up = {"type": "result", "is_error": True, "result": "API Error: Connection refused"}
    assert classify([retried, said, json.dumps(gave_up)], 1, gave_up) == (  # the tool's own retries ran out
        "crash", {"text": "API Error: Connection refused", "fix": "", "attempts": 10})
    assert classify([OK], "timeout")[0] == "hang"
    assert classify([said, OK], 0, json.loads(OK)) == ("normal", {}) and not called
    assert classify([allowed, OK], 0, json.loads(OK)) == ("normal", {})
    # the rejection extra usage carried on from is no limit, even when the round then failed (here: an overload)
    weekly = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "rateLimitType": "seven_day", "resetsAt": 1792958400, "isUsingOverage": True,
        "overageStatus": "allowed"}})
    busy = json.dumps({"type": "assistant", "error": "server_error", "message": {"content": [
        {"type": "text", "text": "API Error: 529 Overloaded. This is a server-side issue, usually temporary"}]}})
    gone = {"type": "result", "is_error": True, "result": "API Error: 529 Overloaded."}
    assert classify([weekly, busy, json.dumps(gone)], 1, gone)[0] == "ai-busy" and not called
    # a round that went on with extra usage after a rejection is the user's own Claude setting: no wait
    overage = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "resetsAt": 1792438800, "isUsingOverage": True, "overageStatus": "allowed"}})
    assert classify([overage, OK], 0, json.loads(OK)) == ("normal", {})


def test_a_round_that_only_closes_rows_is_a_change(tmp_path):
    m = mig(tmp_path)
    (m.work / "migrated").mkdir(parents=True)
    with features.edit(m.data) as d:
        features.add(d, "Search", "list", 1)
    before = endings.snapshot(m)
    (m.work / "JOURNAL.md").write_text("- Search: verified on phone\n", encoding="utf-8")
    assert endings.snapshot(m) == before  # JOURNAL.md's lines are notes now
    with features.edit(m.data) as d:
        features.verdict(d, ["L001"], "works", "", {}, 1)
    assert endings.snapshot(m) != before


def _clock(monkeypatch, jump=0.0):
    """The pause module's clock: its sleeps are recorded and move a fake wall clock on (the first one by `jump` more:
    the computer slept)."""
    slept, now = [], [time.time()]

    def sleep(seconds):
        now[0] += seconds + (jump if not slept else 0)
        slept.append(seconds)

    monkeypatch.setattr(pause, "time", SimpleNamespace(sleep=sleep, time=lambda: now[0]))
    return slept


def _loop(tmp_path, monkeypatch, rounds, reachable=lambda: True, migrated=None, state=None,
          before_session=lambda *a: None, inventory=None):
    """Runs the real loop with a fake session per round (a shell script; "hang" sleeps past the hang guard);
    returns (outcome, rounds run, the waits slept, the run's records)."""
    m = mig(tmp_path)
    if migrated is None:
        (m.work / "migrated").mkdir()
    else:
        shutil.copytree(migrated, m.work / "migrated")
        _set_identity(m.work / "migrated")
    scripts, slept = iter(rounds), _clock(monkeypatch)
    stand_in_tools(monkeypatch)
    old_finish(monkeypatch)
    monkeypatch.setattr(agent_loop, "SESSION_SECONDS", FINISHES)  # a list pass before the first round: never a hang
    monkeypatch.setattr(agent_loop, "_before_session", before_session)
    monkeypatch.setattr(agent_loop, "write_agent_files", lambda *a, **k: {})
    monkeypatch.setattr(agent_loop.network, "reachable", lambda url: reachable())  # the wait's checks
    monkeypatch.setattr(agent_loop.network, "state",  # the classifier's (and the proxy-login wait's)
                        state or (lambda url: "ok" if reachable() else "unreachable"))

    class Run(FakeRun):
        def start(self, name, argv, **popen):
            script = next(scripts)
            self.script = "exec sleep 30" if script == "hang" else script
            # only a hang meets the short guard: a round meant to finish never races it on a slow machine
            agent_loop.SESSION_SECONDS = 0.5 if script == "hang" else FINISHES
            return super().start(name, argv, **popen)

    with log.opened(m):
        outcome = agent_loop._sessions(Run(m.work, "exec sleep 30"), m, "m", (1, "t", "b"), "s", [], "emulator",
                                       inventory=inventory)
    return outcome, records.last_round(m), slept, records.read(m)


QUIET = f"echo '{OK}'"
CRASH = "exit 1"


def _change(i):
    return f"echo {i} > migrated/f.ets; echo '{OK}'"


def test_counting(tmp_path, monkeypatch):
    """Two quiet rounds end the run, seven failed ones stop it after growing waits (a short outage passes), three hung
    ones stop it, and a change resets both."""
    def loop(name, rounds, **k):
        (tmp_path / name).mkdir()
        return _loop(tmp_path / name, monkeypatch, rounds, **k)

    (o, n, _, _) = loop("a", [QUIET, CRASH, QUIET])
    assert (o[0], n) == ("no-progress", 3)  # the crash between them neither counts nor resets
    limit = f"echo x > migrated/g.ets; echo '{_rejected(time.time() + 90)}'"
    (o, n, slept, recs) = loop("b", [QUIET, limit, QUIET, QUIET])
    assert (o[0], n) == ("no-progress", 4) and 140 < sum(slept) <= 150 and max(slept) <= pause.STEP
    assert [r["type"] for r in recs if r["type"] in ("pause", "resume")] == ["pause", "resume"]
    stderr = "echo \"error: unknown option '--effort'\"; exit 1"
    (o, n, slept, recs) = loop("c", ["hang", *[CRASH] * 6, stderr])  # a hang takes none of the crashes' waits
    assert (o, n) == (("crash-loop", "error: unknown option '--effort'"), 8) and sum(slept) == 20 * 60
    assert [(r.get("cause"), r.get("params")) for r in recs if r["type"] == "pause"] == [("retry", {"text": ""})] * 6
    (o, n, slept, _) = loop("changed-crash", ["echo 1 > migrated/f.ets; exit 1", QUIET, QUIET])
    assert (o[0], n, slept) == ("no-progress", 3, [])  # a crash that changed something starts the next round at once
    (o, n, slept, _) = loop("hangs", ["hang"] * 3)
    assert (o[0], n, slept) == ("crash-loop", 3, [])  # a hang already took hours: no wait, and three stop the run
    (o, n, _, _) = loop("d", [*(_change(i) for i in range(15)), QUIET, QUIET])
    assert (o[0], n) == ("no-progress", 17)
    (o, n, _, _) = loop("e", ["hang", QUIET, QUIET])
    assert (o[0], n) == ("no-progress", 3)  # the hang guard started a new round
    (o, n, slept, _) = loop("f", [f"echo '{_rejected(time.time() - 300)}'", QUIET, QUIET])
    assert (o[0], n, sum(slept)) == ("no-progress", 3, 60)
    probes = iter([False, True])  # the classifier's probe, then the wait's first check: the network is back
    (o, n, slept, recs) = loop("g", [CRASH, QUIET, QUIET], reachable=lambda: next(probes))
    assert (o[0], n, sum(slept)) == ("no-progress", 3, 30)  # Windows naps in 0.25 s slices
    assert [r.get("cause") for r in recs if r["type"] == "pause"] == ["network"]
    overloaded = ("echo '{\"type\":\"assistant\",\"error\":\"server_error\",\"message\":{\"content\":[{\"type\":"
                  "\"text\",\"text\":\"API Error: 529 Overloaded.\"}]}}'; exit 1")
    (o, n, slept, recs) = loop("i", [overloaded, QUIET, QUIET])  # the probe answers at once: one 30 s wait
    assert (o[0], n, sum(slept)) == ("no-progress", 3, 30)
    assert [r.get("cause") for r in recs if r["type"] == "pause"] == ["ai-busy"]
    done = f"echo DONE > JOURNAL.md; echo '{_rejected(time.time() + 3600)}'; exit 1"
    (o, n, slept, _) = loop("h", [done], migrated=TEMPLATE)
    assert (o[0], n, slept) == ("done", 1, [])  # a DONE written just before a limit never waits for the reset
    (o, n, slept, _) = loop("done-crash", ["echo DONE > JOURNAL.md; exit 1"], migrated=TEMPLATE)
    assert (o[0], n, slept) == ("done", 1, [])  # nor before a crash's wait


def test_an_unreachable_stall_ends_the_round_as_network_and_moves_no_count(tmp_path, monkeypatch):
    """A round quiet past the stall time with the AI host unreachable twice ends into the network pause, counted as
    neither quiet nor crash; its quiet clock starts with the round, not with the waits before it."""
    monkeypatch.setattr(agent_loop, "WAIT_STEP", 0.02)
    monkeypatch.setattr(stall, "NETWORK_STALL", 0.1)
    monkeypatch.setattr(stall, "PROBE_AGAIN", 0.05)
    monkeypatch.setattr(stall, "PROBE_EVERY", 0.05)
    wait, starts = agent_loop._wait_session, []

    def wrapped(*a, **k):
        s = k["stalled"].streamlog
        starts.append((s.quiet_since, s.began))
        return wait(*a, **k)

    monkeypatch.setattr(agent_loop, "_wait_session", wrapped)
    probes = iter([False, False])
    (o, n, _, recs) = _loop(tmp_path, monkeypatch, ["exec sleep 30", QUIET, QUIET],
                            reachable=lambda: next(probes, True))
    assert starts[0][0] == starts[0][1]
    assert [r["exit"] for r in recs if r["type"] == "round"][0] == "network"
    assert [r.get("cause") for r in recs if r["type"] == "pause"] == ["network"]
    assert (o[0], n) == ("no-progress", 3)


@pytest.mark.parametrize(("key", "said"), [
    ("box.commands_failed", dict(mechanism="bubblewrap", command="hmfy features", said="can't write /w/.harmonify/tmp")),
    # older Windows' sandbox, after an earlier round's command swapped the read-only copy
    ("box.stopped_copy", dict(path=r"C:\Apps\A_1\source")),
])
def test_a_dead_command_route_ends_the_run_as_codex_check_before_the_round(tmp_path, monkeypatch, key, said):
    """The session's check of the AI's commands in the box (check_commands) failing ends the run `codex-check` with
    its text, and no session starts (else a crash, then a crash loop)."""
    from harmonify.ai.claude_code import ClaudeCode

    def dead(self, m, kind, env):
        raise config.ConfigError.keyed(key, **said)

    monkeypatch.setattr(ClaudeCode, "check_commands", dead)
    (o, n, _, recs) = _loop(tmp_path, monkeypatch, ["exit 99"])
    assert o == ("codex-check", messages.t(key, **said)) and n == 0
    assert not [r for r in recs if r["type"] == "round"]


def test_a_feature_list_pass_whose_sandbox_couldnt_start_ends_the_run_as_codex_check(tmp_path, monkeypatch):
    """Claude Code refuses every command of a session whose sandbox failed and goes on: a list pass in the wait
    before the first round (Inventory.run_end, its tool's words) ends the run `codex-check` as a round's own does,
    and no round starts."""
    said = messages.t("ai.claude_sandbox_failed", said="socat not installed")

    class Inv:  # the list pass's side the loop sees (tests/test_inventory.py runs the real one)
        run_end = None

        def wait(self, state):
            self.run_end = ("codex-check", said)

        def stop(self):
            return {}

    (o, n, _, recs) = _loop(tmp_path, monkeypatch, ["exec sleep 30"], inventory=Inv())
    assert o == ("codex-check", said) and n == 0


def test_a_wait_follows_the_wall_clock(tmp_path, monkeypatch):
    """A computer that slept through most of a usage-limit wait starts the next round on time, not that much later."""
    m = mig(tmp_path)
    slept = _clock(monkeypatch, jump=3000)
    pause.wait(m, "usage-limit", {"resets": time.time() + 3540}, lambda: True, [3600])
    assert sum(slept) == 600 and max(slept) <= pause.STEP  # the 3000 s asleep count: 10 min slept, not 60


def test_a_usage_limit_without_a_reset_shows_what_the_ai_answered(tmp_path, monkeypatch):
    """A service of the user's own answering 429 pauses with what it answered, short, never "usage limit reached";
    the whole message goes to the log, and an older pause without it reads as before."""
    own = custom.CustomCodex(custom.Service("https://openrouter.ai/api/v1", "responses", "z-ai/glm-5.4"))
    said = "exceeded retry limit, last status: 429 Too Many Requests, request id: 0123456789abcdef-XYZ"
    stream = tmp_path / "s.jsonl"
    stream.write_text(json.dumps({"type": "turn.failed", "error": {"message": said}}) + "\n")
    ending, info = endings.classify(stream, 1, endings.ended(stream, own), lambda: True, own)
    assert ending == "usage-limit" and info["text"] == said
    waits = []
    monkeypatch.setattr(pause, "wait", lambda m_, cause, params, *a, **k: waits.append((cause, params)))
    agent_loop._wait_after(mig(tmp_path), ending, info, None, "", "", "", "")
    (cause, params), = waits
    assert cause == "usage-limit" and params["said"] == said  # pause.wait logs its params: the whole message
    shown = pause.cause_text(cause, params, "en")
    assert shown.startswith("429 Too Many Requests · Next try at ") and "request" not in shown
    assert pause.cause_text(cause, {"retry": params["retry"]}, "en").startswith("Usage limit reached · Next try at ")
    state = State(mig(tmp_path / "s"), "Cool")
    state.pause = Paused(cause, params, time.time(), params["retry"])
    assert any(shown in line for line in frame(state, 80, 40, None))  # one line on an 80-column screen
    # Claude Code's 429 (a service of the user's own in Anthropic's format) the same way
    error = json.dumps({"type": "assistant", "error": "rate_limit", "message": {"content": [
        {"type": "text", "text": "API Error: Request rejected (429) · try again later"}]}})
    failed = {"type": "result", "is_error": True, "result": "API Error: Request rejected (429) · try again later"}
    stream.write_text(error + "\n" + json.dumps(failed) + "\n")
    ending, info = endings.classify(stream, 1, endings.ended(stream), lambda: True)
    assert ending == "usage-limit" and pause.answered(info["text"]) == "429 Too Many Requests"


@pytest.mark.parametrize("said, short", [
    ("exceeded retry limit, last status: 429 Too Many Requests, request id: 0123456789abcdef-XYZ",
     "429 Too Many Requests"),
    ("API Error: Request rejected (429) · try again later",
     "429 Too Many Requests"),
    ("You've hit your usage limit. Upgrade to Pro or try again later.", "")])
def test_what_the_ai_answered_is_shown_as_its_http_status(said, short):
    """An HTTP status by its code and name; a plan's own limit keeps harmonify's sentence."""
    assert pause.answered(said) == short


def test_states(tmp_path):
    """Waiting needs the run lock; a killed holder reads interrupted; no-progress is a done kind; list says who needs
    the user."""
    config.config_dir()
    config.set_value("language", "en")
    messages.language.cache_clear()
    m = make("Cool_20261024-150000")
    records.append(m, "run-start", sync=True)
    entry = index.entries()[0]
    child = hold(m.folder, "run")  # first: a pause written before the holder took the lock is a stale one
    records.append(m, "pause", sync=True, id="p1", cause="usage-limit", params={"resets": time.time() + 600})
    try:
        v = index.view(entry)
        assert (v.state, v.detail) == ("waiting", "usage-limit")
        assert "Usage limit reached · Resets" in "\n".join(migrations.detail(v))  # a pause saved without the AI's name
        records.append(m, "resume", sync=True, id="p1")
        assert index.view(entry).state == "running"
        records.append(m, "pause", sync=True, id="p2", cause="ai-busy", params={})
        v = index.view(entry)
        said = "Server is busy, reconnecting"
        assert v.state == "waiting" and said in "\n".join(migrations.detail(v))
        state = State(m, "Cool")
        state.pause = Paused("ai-busy", {}, time.time(), time.time() + 30)
        assert said[0].upper() + said[1:] in " ".join(line.strip() for line in frame(state, 200, 40, None))  # the pause block's capital
    finally:
        end(child)  # SIGKILL during the pause
    assert (index.view(entry).state, index.view(entry).detail) == ("stopped", "interrupted")
    records.append(m, "run-end", sync=True, reason="no-progress", n=2)
    out = make("Out_20261024-140000")
    records.append(out, "run-start", sync=True)
    records.append(out, "run-end", sync=True, reason="logged-out", n=1)
    lines = migrations.listing(index.views())
    assert "finished (no more progress)" in next(line for line in lines if line.startswith(m.name))
    assert lines[-1] == f"! {out.name} needs you: run harmonify status {out.name}"


def test_probe(monkeypatch):
    """A finished TCP connect is reachable, a closed port isn't, and TLS garbage after the connect still is."""
    for var in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        listening.listen()
        port = listening.getsockname()[1]

        def garbage():
            conn, _ = listening.accept()
            with conn:
                conn.sendall(b"\x15\x03\x03\x00\x02\x02\x28 not TLS")

        threading.Thread(target=garbage, daemon=True).start()
        assert network.reachable(f"https://127.0.0.1:{port}", timeout=5)
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    assert not network.reachable(f"https://127.0.0.1:{port}", timeout=5)
