"""A session's token counts from its AI tool's own log (harmonify.ai.session_log), on real logs of Claude Code 2.1.319
(against a scripted stand-in of its API) and Codex 0.164.0/0.167.0 (text removed, counts and ids as written)."""

import html
import json
import re
import time
from pathlib import Path

import pytest

from harmonify.ai import codex, session_log
from harmonify.ai.claude_code import ClaudeCode
from harmonify.migration import layout
from harmonify.report import facts, render

LOGS = Path(__file__).parent / "fixtures/session_logs"
# input (cache reads in it), cache reads, cache writes, output, as each tool's own end count said
EXACT = {"claude-transcript-full.jsonl": (8 + 120_349, 120_349, 23_934, 485),
         "claude-transcript-killed.jsonl": (6 + 84_179, 84_179, 23_793, 419),
         "codex-0.164-full.jsonl": (60_938, 54_656, 0, 121),
         "codex-0.164-killed.jsonl": (30_296, 27_136, 0, 82),
         "codex-0.167.0-full.jsonl": (3000, 300, 0, 30),
         "codex-0.167.0-killed.jsonl": (1000, 100, 0, 10),
         # stopped during the command its one request asked for: Codex wrote that request's count only in its record
         "codex-0.167.0-cut.jsonl": (1000, 100, 0, 10)}
# its requests: Claude Code's message ids, Codex's records (0.167.0) or its distinct running sums (earlier ones)
REQUESTS = {"claude-transcript-full.jsonl": 4, "claude-transcript-killed.jsonl": 3, "codex-0.164-full.jsonl": 4,
            "codex-0.164-killed.jsonl": 2, "codex-0.167.0-full.jsonl": 2, "codex-0.167.0-killed.jsonl": 1,
            "codex-0.167.0-cut.jsonl": 1}
SID = {"claude-transcript-full.jsonl": "7850b5c2-8185-4ae8-9bec-8bf64c607018",
       "claude-transcript-killed.jsonl": "a0c69dc7-ec48-4dea-99af-12c0d81c4ded",
       "codex-0.164-full.jsonl": "01a1a20c-da35-77c3-a1b4-a6bcbee0e803",
       "codex-0.164-killed.jsonl": "01a1a212-1e98-7e11-afd9-e7fd52c5184e"}


@pytest.mark.parametrize("name", sorted(EXACT))
def test_each_tools_log_counts_exactly_as_its_own_end_count(name, tmp_path):
    """Each tool's log of a whole or early-killed session sums to the tool's own end count."""
    tool = "claude" if name.startswith("claude") else "gpt"
    text = (LOGS / name).read_text(encoding="utf-8")
    if tool == "gpt":  # Codex writes a token count with no info before a session's first request
        none = {"timestamp": "t", "type": "event_msg", "payload": {"type": "token_count", "info": None}}
        text = json.dumps(none) + "\n" + text
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    counter = session_log.Counter(session_log.ClaudeLog() if tool == "claude" else session_log.CodexLog(),
                                  lambda: path)
    assert counter.read()
    c = counter.counts()
    assert c is not None and (c.input, c.cached, c.cache_write, c.output) == EXACT[name]
    lines = text.count('"type": "assistant"') if tool == "claude" else \
        text.count('"token_count"') + text.count('"token_usage_record"')
    assert c.requests == c.turns == REQUESTS[name] < lines  # a reply's repeated lines, and the no-info count, are no request


def _usage(i: int, cached: int, out: int) -> dict:
    return {"input_tokens": i, "cached_input_tokens": cached, "cache_write_input_tokens": 0, "output_tokens": out,
            "reasoning_output_tokens": 0, "total_tokens": i + out}


def test_a_codex_compaction_stays_counted_after_the_next_running_sum():
    """A Codex compaction's own record stays counted after the next running sum, which leaves it out."""
    record = lambda rid, *u: {"type": "token_usage_record", "payload": {"response_id": rid, "usage": _usage(*u)}}  # noqa: E731
    total = lambda *u: {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": _usage(*u)}}}  # noqa: E731
    log = session_log.CodexLog()
    for ev in (record("resp_1", 1000, 100, 10), total(1000, 100, 10), record("resp_2", 1000, 100, 10),
               record("resp_c", 2000, 0, 50), {"type": "compacted", "payload": {}}):
        log.feed(ev)
    before = log.counts()
    assert (before.requests, before.input, before.cached, before.output, before.compactions) == (3, 4000, 200, 70, 1)
    log.feed(total(2000, 200, 20))  # the second request's command ended: the sum, without the compaction
    assert log.counts() == before
    log.feed(record("resp_3", 1000, 100, 10))
    log.feed(total(3000, 300, 30))
    after = log.counts()
    assert (after.requests, after.turns, after.input, after.cached, after.output) == (4, 4, 5000, 300, 80)


@pytest.mark.parametrize("bad", ["not json\n", '{"type": "assistant", "message": {"id": "x", "usage": '
                                               '{"input_tokens": "8"}}}\n'])
def test_an_unknown_or_broken_log_counts_nothing_never_a_wrong_number(bad, tmp_path):
    """A log line harmonify can't read means no count from the log: the report counts from the stream and says why."""
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.sessions.mkdir(parents=True)
    stream = m.sessions / "1.jsonl"
    stream.write_text(json.dumps({"type": "assistant", "message": {"id": "a", "content": [], "usage": {
        "input_tokens": 8, "cache_creation_input_tokens": 5, "cache_read_input_tokens": 7, "output_tokens": 1}}}) + "\n")
    log = tmp_path / "t.jsonl"
    log.write_text((LOGS / "claude-transcript-killed.jsonl").read_text(encoding="utf-8") + bad)
    session_log.write(m, stream, session_log.Counts(4, 1, 0, 0, 2, 4), False, running=True)  # read before the bad line
    watch = session_log.Watch(m, stream, session_log.Counter(session_log.ClaudeLog(), lambda: log))
    assert watch.end(False) == log
    assert not (m.sessions / "1.usage.json").exists()
    [r] = facts.rounds(m)
    assert (r.source, r.input, r.output) == ("replies", 8, None)
    assert "The output of round 1 isn't included: Claude Code's log of it couldn't be read." in html.unescape(render.render(m))


def _codex_session(m, name: str) -> tuple[Path, Path]:
    """A Codex round's stream (its thread started) and its rollout file in the customer's Codex folder."""
    stream = m.sessions / "1.jsonl"
    stream.write_text(json.dumps({"type": "thread.started", "thread_id": SID[name]}) + "\n")
    rollout = codex.own_home() / f"sessions/2026/11/03/rollout-2026-11-03T15-35-14-{SID[name]}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_bytes((LOGS / name).read_bytes())
    return stream, rollout


def test_a_hard_killed_sessions_running_counts_reach_the_report_and_the_next_run_finishes_them(tmp_path, monkeypatch):
    """A hard-killed session's running counts reach the report, and the next run's start finishes reading its log."""
    monkeypatch.setattr(session_log, "EVERY", 0.05)
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.sessions.mkdir(parents=True)
    m.record_file.parent.mkdir(parents=True, exist_ok=True)
    m.record_file.write_text(json.dumps({"run": {"ai": "gpt"}}))
    stream, rollout = _codex_session(m, "codex-0.164-killed.jsonl")
    locks = codex.own_home() / "thread-writer-locks"
    locks.mkdir()
    (lock := locks / f"{SID['codex-0.164-killed.jsonl']}.lock").touch()
    (other := locks / "00000000-0000-4000-8000-0000000000ff.lock").touch()  # another session's: never touched
    b = codex.Codex()
    b.session_started(m, stream)
    side = m.sessions / "1.usage.json"
    deadline = time.monotonic() + 10
    while not side.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert b.watch is not None
    b.watch.stop.set()  # killed: no end
    assert json.loads(side.read_text())["running"] is True
    [r] = facts.rounds(m)
    assert (r.counted, r.source, r.closed, r.output, r.turns) == ("partly", "requests", True, 82, 2)
    closed = render.WHY_CUT.format(Unit="Round 1")
    assert closed in html.unescape(render.render(m))
    session_log.recover(m, [ClaudeCode(), codex.Codex()])
    data = json.loads(side.read_text())
    assert (data["output"], data["closed"], "running" in data) == (82, True, False)
    assert (m.sessions / "1.codex-log.jsonl").read_bytes() == (LOGS / "codex-0.164-killed.jsonl").read_bytes()
    assert not rollout.exists()
    assert not lock.exists() and other.exists()
    assert closed in html.unescape(render.render(m))


def _ended_session(tool: str, m, tmp_path, monkeypatch, extra: str = "") -> tuple[str, Path, Path, object]:
    """A whole session of `tool` (its fixture's name, its stream, its log in the tool's folder, its backend), `extra`
    lines added to the log."""
    m.work.mkdir(parents=True)
    m.sessions.mkdir(parents=True)
    if tool == "gpt":
        name = "codex-0.164-full.jsonl"
        stream, log = _codex_session(m, name)
        log.write_bytes(log.read_bytes() + extra.encode())
        return name, stream, log, codex.Codex()
    name = "claude-transcript-full.jsonl"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    stream = m.sessions / "1.jsonl"
    stream.write_text(json.dumps({"type": "system", "subtype": "init", "session_id": SID[name],
                                  "cwd": str(m.work)}) + "\n")
    log = tmp_path / "claude-home/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(m.work)) / f"{SID[name]}.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("".join(json.dumps(json.loads(line) | {"cwd": str(m.work)}) + "\n"  # a real one names its cwd
                           for line in (LOGS / name).read_text(encoding="utf-8").splitlines()) + extra)
    return name, stream, log, ClaudeCode()


@pytest.mark.parametrize("tool", ["claude", "gpt"])
def test_after_a_session_its_log_is_in_the_run_folder_not_the_tools(tool, tmp_path, monkeypatch):
    """A session's end reads its log to the end and moves it beside its stream, out of the AI tool's folder."""
    m = layout.Migration(tmp_path / "A_20261026-153010")
    name, stream, log, b = _ended_session(tool, m, tmp_path, monkeypatch)
    kept = log.read_bytes()
    b.session_started(m, stream)
    b.after_round(m, None, stream, "migrate", 0)
    data = json.loads((m.sessions / "1.usage.json").read_text())
    assert (data["input"], data["cached"], data["cache_write"], data["output"], data["exited"]) == (*EXACT[name], True)
    assert (m.sessions / f"1.{'codex' if tool == 'gpt' else 'claude'}-log.jsonl").read_bytes() == kept
    assert not log.exists()


# each tool's compaction line in its own log (Claude Code 2.1.319's transcript, Codex 0.167.0's rollout file)
COMPACTED = {"claude": {"type": "system", "subtype": "compact_boundary", "isSidechain": False,
                        "compactMetadata": {"trigger": "auto", "preTokens": 367386, "postTokens": 18596}},
             "gpt": {"timestamp": "t", "type": "compacted", "payload": {"message": "", "replacement_history": []}}}


@pytest.mark.parametrize("tool", ["claude", "gpt"])
def test_a_rounds_counts_are_in_its_record_and_its_end_line_even_when_killed(tool, tmp_path, monkeypatch):
    """Each compaction in the round's log is counted into its record and end line, also for a round harmonify ended."""
    from harmonify.migration import agent_loop, log, records
    from test_records import FakeRun

    m = layout.Migration(tmp_path / "A_20261026-153010")
    other = {"type": "system", "subtype": "init"} if tool == "claude" else {"type": "event_msg", "payload": {}}
    lines = [COMPACTED[tool], other, COMPACTED[tool], COMPACTED[tool]]
    name, stream, _, b = _ended_session(tool, m, tmp_path, monkeypatch, "".join(json.dumps(e) + "\n" for e in lines))
    b.session_started(m, stream)
    with log.opened(m):
        agent_loop._end_session(FakeRun(m), m, 1, time.time(), "timeout", None, None, b)
    [r] = [r for r in records.read(m) if r["type"] == "round"]
    assert (r["exit"], r["compactions"]) == ("timeout", 3)
    [end] = [line for line in (m.logs / "harmonify-001.log").read_text().splitlines() if "session 1 end:" in line]
    counts = json.loads((m.sessions / "1.usage.json").read_text())
    assert counts["compactions"] == 3 and counts["turns"] >= 1
    total, cached, write, out = EXACT[name]
    assert (f"turns {counts['turns']}, compactions 3, tokens in {total - cached:,}, cache write {write:,}, "
            f"cache read {cached:,}, out {out:,}") in end, end


def test_a_session_killed_before_any_count_has_its_log_swept_by_exact_id(tmp_path, monkeypatch):
    """A session killed before any count is still found by its session id, counted, moved in and cleaned up."""
    name, other = "claude-transcript-killed.jsonl", "11111111-2222-3333-4444-555555555555"
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.work.mkdir(parents=True)
    m.sessions.mkdir(parents=True)
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    stream = m.sessions / "1.jsonl"
    stream.write_text(json.dumps({"type": "system", "subtype": "init", "session_id": SID[name],
                                  "cwd": str(m.work)}) + "\n")
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(m.work))
    folder.mkdir(parents=True)
    (folder / f"{SID[name]}.jsonl").write_text("".join(json.dumps(json.loads(line) | {"cwd": str(m.work)}) + "\n"
                                                       for line in (LOGS / name).read_text(encoding="utf-8").splitlines()))
    (folder / f"{other}.jsonl").write_text("{}\n")  # another session's: never touched
    for d in ("session-env", "tasks"):
        (home / d / SID[name]).mkdir(parents=True)
        (home / d / other).mkdir(parents=True)
    session_log.recover(m, [ClaudeCode(), codex.Codex()])
    data = json.loads((m.sessions / "1.usage.json").read_text())
    assert (data["input"], data["cached"], data["cache_write"], data["output"], data["closed"]) == (*EXACT[name], True)
    assert (m.sessions / "1.claude-log.jsonl").exists() and not (folder / f"{SID[name]}.jsonl").exists()
    assert not (home / "session-env" / SID[name]).exists() and not (home / "tasks" / SID[name]).exists()
    assert (folder / f"{other}.jsonl").exists() and (home / "session-env" / other).exists()


def test_a_running_migrations_session_log_is_never_touched(tmp_path):
    """The sweep never touches a running migration's session log; once the run lock is free, the log moves in."""
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.sessions.mkdir(parents=True)
    stream, rollout = _codex_session(m, "codex-0.164-full.jsonl")
    with open(stream, "a") as f:
        f.write(json.dumps({"type": "turn.completed", "usage": {}}) + "\n")
    with layout.take_run_lock(m, "migration run", wait=0):
        session_log.sweep([m.folder], [ClaudeCode(), codex.Codex()])
    assert rollout.exists() and not list(m.sessions.glob("*.usage.json")) and not list(m.sessions.glob("*-log.jsonl"))
    session_log.sweep([m.folder], [ClaudeCode(), codex.Codex()])
    data = json.loads((m.sessions / "1.usage.json").read_text())
    assert not rollout.exists() and (m.sessions / "1.codex-log.jsonl").exists()
    assert (data["output"], data["exited"], "closed" in data) == (121, True, False)


@pytest.mark.parametrize("where, cleaned, mac", [("sub", True, False), ("../elsewhere", False, False),
                                                ("SUB", True, True)])
def test_the_cleanup_takes_a_session_that_went_into_a_subfolder_never_one_outside(where, cleaned, mac, tmp_path,
                                                                                   monkeypatch):
    """A session whose cwd moved into a subfolder is still the work folder's and is cleaned; one outside deletes nothing."""
    import sys

    from harmonify.ai import claude_code

    if mac:
        monkeypatch.setattr(sys, "platform", "darwin")

    sid = "00000000-0000-4000-8000-000000000002"
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.work.mkdir(parents=True)
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(m.work))
    folder.mkdir(parents=True)
    transcript = folder / f"{sid}.jsonl"
    work = str(m.work).swapcase() if mac else str(m.work)
    transcript.write_text("".join(json.dumps({"cwd": c}) + "\n" for c in (str(m.work), f"{work}/{where}")))
    todo = home / "todos" / f"{sid}-agent-{sid}.json"
    todo.parent.mkdir()
    todo.write_text("[]")
    claude_code.cleanup(m, sid, str(m.work))
    assert transcript.exists() is todo.exists() is not cleaned


def test_a_masked_saved_stream_still_has_its_session_cleaned(tmp_path, monkeypatch):
    """A masked cwd in the saved stream still matches the work folder, so the session is cleaned and not retried."""
    from harmonify.masking import MASK

    sid = "00000000-0000-4000-8000-000000000003"
    m = layout.Migration(tmp_path / "jdoe" / "A_20261026-153010")
    m.work.mkdir(parents=True)
    m.sessions.mkdir(parents=True)
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    stream = m.sessions / "1.jsonl"
    stream.write_text(json.dumps({"type": "system", "subtype": "init", "session_id": sid,
                                  "cwd": str(m.work).replace("jdoe", MASK)}) + "\n")
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(m.work))
    folder.mkdir(parents=True)
    (folder / f"{sid}.jsonl").write_text(json.dumps({"cwd": str(m.work)}) + "\n")
    (home / "session-env" / sid).mkdir(parents=True)
    session_log.recover(m, [ClaudeCode(), codex.Codex()])
    assert (m.sessions / "1.claude-log.jsonl").exists() and not folder.exists()
    assert not (home / "session-env" / sid).exists()


def test_a_refused_cleanup_still_leaves_nothing_named_by_the_sessions_id(tmp_path, monkeypatch):
    """When Claude Code refuses the cleanup, recover still removes everything named by the session's own id."""
    sid, other = "00000000-0000-4000-8000-000000000004", "11111111-2222-3333-4444-555555555555"
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.work.mkdir(parents=True)
    m.sessions.mkdir(parents=True)
    home = tmp_path / "claude-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    (m.sessions / "1.jsonl").write_text(json.dumps({"type": "system", "subtype": "init", "session_id": sid,
                                                    "cwd": str(m.work)}) + "\n")
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(m.work))
    folder.mkdir(parents=True)
    (folder / f"{sid}.jsonl").write_text(json.dumps({"cwd": str(m.work)}) + "\n"  # started here, then left it
                                         + json.dumps({"cwd": str(tmp_path / "elsewhere")}) + "\n")
    for s in (sid, other):
        (home / "session-env" / s).mkdir(parents=True)
    (home / "todos").mkdir()
    (home / "todos" / f"{sid}-agent-{sid}.json").write_text("[]")
    session_log.recover(m, [ClaudeCode(), codex.Codex()])
    assert (m.sessions / "1.claude-log.jsonl").exists() and not folder.exists()
    assert not (home / "session-env" / sid).exists() and not list((home / "todos").iterdir())
    assert (home / "session-env" / other).exists()


def test_a_custom_services_killed_session_is_recovered_from_harmonifys_own_tool_folder(tmp_path):
    """A custom AI service's killed session is found in harmonify's own tool folder by the next sweep."""
    from harmonify.ai import backend, custom

    name = "codex-0.164-killed.jsonl"
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.sessions.mkdir(parents=True)
    (m.sessions / "1.jsonl").write_text(json.dumps({"type": "thread.started", "thread_id": SID[name]}) + "\n")
    home = custom.backend({"custom": {"format": "responses"}}).home()
    rollout = home / f"sessions/2026/11/03/rollout-2026-11-03T15-35-14-{SID[name]}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_bytes((LOGS / name).read_bytes())
    assert home != codex.own_home()
    session_log.sweep([m.folder], backend.every())
    assert not rollout.exists() and (m.sessions / "1.codex-log.jsonl").exists()


@pytest.mark.parametrize("tool", ["claude", "codex"])
def test_a_copied_migration_never_takes_the_originals_session_log(tool, tmp_path, monkeypatch):
    """A copied migration's sweep never takes or counts the original's session log."""
    sid = "00000000-0000-4000-8000-000000000005"
    original = layout.Migration(tmp_path / "A_20261026-153010")
    m = layout.Migration(tmp_path / "A copy")
    m.sessions.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    if tool == "claude":
        (m.sessions / "1.jsonl").write_text(json.dumps({"type": "system", "subtype": "init", "session_id": sid,
                                                        "cwd": str(original.work)}) + "\n")
        log = tmp_path / "claude-home/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(original.work)) / f"{sid}.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"type": "user", "sessionId": sid, "cwd": str(original.work)}) + "\n")
    else:
        (m.sessions / "1.jsonl").write_text(json.dumps({"type": "thread.started", "thread_id": sid}) + "\n")
        log = codex.own_home() / f"sessions/2026/11/03/rollout-2026-11-03T15-35-14-{sid}.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": str(original.work)}}) + "\n")
    session_log.sweep([m.folder], [ClaudeCode(), codex.Codex()])
    assert log.exists() and sorted(p.name for p in m.sessions.iterdir()) == ["1.jsonl"]


@pytest.mark.parametrize("link", ["", pytest.param("home", marks=pytest.mark.symlinks),
                                  pytest.param("sessions", marks=pytest.mark.symlinks),
                                  pytest.param("session-env", marks=pytest.mark.symlinks),
                                  pytest.param("projects", marks=pytest.mark.symlinks)])
def test_a_hard_killed_claude_sessions_pid_files_and_empty_memory_folder_go(tmp_path, monkeypatch, link):
    """A hard-killed Claude session's pid files and empty memory folder go; other sessions' and link targets stay."""
    sid, other = "00000000-0000-4000-8000-000000000006", "11111111-2222-3333-4444-555555555555"
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.work.mkdir(parents=True)
    m.sessions.mkdir(parents=True)
    home = tmp_path / "claude-home"
    if link == "home":
        (tmp_path / "real-home").mkdir()
        home.symlink_to(tmp_path / "real-home", target_is_directory=True)
    backup = tmp_path / "backup"
    if link in ("sessions", "session-env", "projects"):
        backup.mkdir()
        home.mkdir()
        (home / link).symlink_to(backup, target_is_directory=True)
    if link == "session-env":
        (backup / sid).mkdir()
        (backup / sid / "env").write_text("e")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    (m.sessions / "1.jsonl").write_text(json.dumps({"type": "system", "subtype": "init", "session_id": sid,
                                                    "cwd": str(m.work)}) + "\n")
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(m.work))
    (folder / "memory").mkdir(parents=True)
    (folder / f"{sid}.jsonl").write_text(json.dumps({"cwd": str(m.work)}) + "\n")
    (home / "sessions").mkdir(exist_ok=True)
    for pid, s in (("4242", sid), ("4343", other)):
        (home / "sessions" / f"{pid}.json").write_text(json.dumps({"pid": int(pid), "sessionId": s}))
        (home / "sessions" / f"{pid}.ab12.key").write_text("k")
    for _ in range(2):  # a second recover, as the next round's start: still nothing to fail on
        session_log.recover(m, [ClaudeCode(), codex.Codex()])
    assert (m.sessions / "1.claude-log.jsonl").exists() and folder.exists() == (link == "projects")
    left = sorted(p.name for p in (home / "sessions").iterdir())
    assert left == (["4242.ab12.key", "4242.json"] if link == "sessions" else []) + ["4343.ab12.key", "4343.json"]
    if link == "session-env":
        assert (backup / sid / "env").read_text() == "e"
    if link in ("sessions", "session-env", "projects"):
        assert (home / link).is_symlink()


@pytest.mark.symlinks
def test_a_codex_folder_that_is_a_link_still_loses_the_sessions_writer_lock(tmp_path, monkeypatch):
    """A linked Codex folder still loses the session's empty writer lock, by its exact id; another session's stays."""
    real = tmp_path / "dotfiles" / "codex"
    real.mkdir(parents=True)
    (tmp_path / "codex-link").symlink_to(real)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-link"))
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.sessions.mkdir(parents=True)
    stream, rollout = _codex_session(m, "codex-0.164-full.jsonl")
    (real / "thread-writer-locks").mkdir()
    (lock := real / "thread-writer-locks" / f"{SID['codex-0.164-full.jsonl']}.lock").touch()
    (other := real / "thread-writer-locks" / "00000000-0000-4000-8000-0000000000ff.lock").touch()
    session_log.recover(m, [ClaudeCode(), codex.Codex()])
    assert not rollout.exists() and not lock.exists() and other.exists()
