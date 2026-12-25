import io
import json
import logging
import threading

import pytest

from harmonify import masking
from harmonify.migration import agent_loop, log, records, stream
from harmonify.ai import codex
from harmonify.ai.claude_code import ClaudeCode
from harmonify.ai.backend import ToolResult, ToolUse
from test_records import FakeRun, _loop_fakes, mig, one_round

SECRET = "s3cret-pass"  # planted: no test reads a real password


def _parts(m):
    return sorted(p.name for p in m.logs.iterdir())


def test_masked_split_ordered(tmp_path, monkeypatch):
    """A masking or split bug leaks a password or loses lines."""
    monkeypatch.setattr(log, "PART_BYTES", 2048)
    m = mig(tmp_path)
    s = stream.StreamLog()
    mask = masking.Mask()
    mask.add("secret.what.signing_key", SECRET, "signing")
    with log.opened(m), masking.activate(mask):
        for i in range(100):
            cmd = f"./hmfy build {i}"
            if i == 30:  # the secret straddles the 500-character cut of "Bash: <command>"
                cmd += " " + "x" * (497 - len(f"Bash: {cmd} ")) + SECRET
            s.feed(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}]}}))
            # 7: a result cut inside an emoji leaves a lone surrogate
            out = f"BUILD FAILED {i} {SECRET}" if i == 50 else f"BUILD OK {i}" + (" \ud83d" if i == 7 else "")
            s.feed(json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"t{i}", "content": out, "is_error": i == 50}]}}) + "\n")
        # a failed MCP call's reason, from each AI tool's own stream
        s.feed(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "m1", "name": "mcp__docs__fetch", "input": {"query": "List"}}]}}))
        s.feed(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "m1",
            "content": [{"type": "text", "text": f"MCP error -32603: claude upstream returned 502 {SECRET}"}],
            "is_error": True}]}}))
        stream.StreamLog(codex.Codex()).feed(json.dumps({"type": "item.completed", "item": {
            "id": "m2", "type": "mcp_tool_call", "server": codex.MCP, "tool": "fetch", "arguments": {},
            "status": "failed", "error": None,
            "result": {"content": [{"type": "text", "text": f"codex upstream returned 502 {SECRET}\nmore"}]}}}))
        agent_loop._record_end(m, ("round-failed", "y" * 297 + SECRET))  # across the run-end line's 300 cut
        log.logger("relay").info(f"request install: INSTALL FAILED wrong password {SECRET}")
        try:
            raise RuntimeError(f"signing failed with {SECRET}")
        except RuntimeError:
            log.logger("loop").exception("the run ended on an error")
    parts = _parts(m)
    assert len(parts) >= 2 and parts[:2] == ["harmonify-001.log", "harmonify-002.log"], parts
    text = "".join((m.logs / p).read_text() for p in parts)
    assert SECRET[:3] not in text and "******" in text  # not even a piece of it
    assert "BUILD OK 7 \\ud83d" in text
    events = [line.split(None, 3)[3] for line in text.splitlines() if not line.startswith("    ")]
    want = [x for i in range(100) for x in (f"Bash: ./hmfy build {i}", f"Bash {'error' if i == 50 else 'ok'}")]
    got = [e for e in events if e.startswith("Bash")]
    assert [g[:len(w)] for g, w in zip(got, want)] == want and len(got) == len(want)
    assert "BUILD FAILED 50 ******" in text
    assert any(e.startswith("mcp__docs__fetch error") and e.endswith("claude upstream returned 502 ******")
               for e in events)
    assert any(e.startswith(f"mcp:{codex.MCP}/fetch error") and e.endswith("codex upstream returned 502 ******")
               for e in events)
    assert events[-2:] == ["request install: INSTALL FAILED wrong password ******", "the run ended on an error"]
    assert "RuntimeError: signing failed with ******" in text  # the traceback, as continuation lines


def test_new_writer_continues_never_truncates(tmp_path, monkeypatch):
    """A writer that truncated, renamed or restarted at 001 would destroy an earlier run's log."""
    monkeypatch.setattr(log, "PART_BYTES", 4096)
    m = mig(tmp_path)
    m.logs.mkdir()
    full = b"2026-10-24T13:05:12.345Z INFO    loop     x\n" * 94  # 4,136 bytes: at PART_BYTES or more
    torn = b"2026-10-24T13:05:12.345Z INFO    loop     run start\n2026-10-24T13:05:13.000Z DEBUG   agent    Bash: ./hm"
    (m.logs / "harmonify-001.log").write_bytes(full)
    (m.logs / "harmonify-002.log").write_bytes(torn)
    ino = {p.name: p.stat().st_ino for p in m.logs.iterdir()}
    with log.opened(m):
        for i in range(3):
            log.logger("loop").info(f"line {i}")
    assert _parts(m) == ["harmonify-001.log", "harmonify-002.log"]
    assert {p.name: p.stat().st_ino for p in m.logs.iterdir()} == ino  # nothing renamed or replaced
    assert (m.logs / "harmonify-001.log").read_bytes() == full
    new = (m.logs / "harmonify-002.log").read_bytes()
    assert new.startswith(torn + b"\n")
    added = new[len(torn) + 1:].decode().splitlines()
    assert [line.split(None, 3)[1:] for line in added] == [["INFO", "loop", f"line {i}"] for i in range(3)]


def test_stream_copy_never_blocks_a_session(tmp_path, monkeypatch):
    """A log bug must never block Claude Code's stdout (a full pipe stalls the session) or change its stream copy."""
    _loop_fakes(monkeypatch)
    monkeypatch.setattr(agent_loop, "SESSION_SECONDS", 120)  # only a hang guard: the script ends by itself
    m = mig(tmp_path)
    lines = [json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": f"echo {i} " + "x" * 60}}]}})
        for i in range(1000)]  # about 195 KB, half after the broken line: more than a pipe holds
    printed = ("\n".join(lines[:500]) + "\n").encode() + b"\xff\xfe not UTF-8\n" + \
        ("\n".join(lines[500:]) + "\n").encode()
    (tmp_path / "payload").write_bytes(printed)
    script = f'cat "{(tmp_path / "payload").as_posix()}"; echo "Error: plain stderr line" >&2'
    printed += b"Error: plain stderr line\n"

    def broken(self, line):
        raise RuntimeError("parser bug")

    feed = stream.StreamLog.feed
    monkeypatch.setattr(stream.StreamLog, "feed", broken)
    one_round(monkeypatch)
    with log.opened(m):
        agent_loop._sessions(FakeRun(m, script), m, "m", (1, "t", "b"), "s", [], "emulator")
    assert [(r["n"], r["exit"]) for r in records.read(m) if r["type"] == "round"] == [(1, 0)]  # ended by itself
    assert (m.sessions / "1.jsonl").read_bytes() == printed
    assert [t.name for t in threading.enumerate() if t.name.endswith("-stream")] == []

    monkeypatch.setattr(stream.StreamLog, "feed", feed)  # only this: undo() would drop conftest's isolation too
    one_round(monkeypatch)
    with log.opened(m):
        agent_loop._sessions(FakeRun(m, script), m, "m", (1, "t", "b"), "s", [], "emulator")
    assert (m.sessions / "2.jsonl").read_bytes() == printed
    text = "".join((m.logs / p).read_text() for p in _parts(m))
    assert "WARNING session  claude: Error: plain stderr line" in text
    assert text.count("logging the session's stream failed: RuntimeError('parser bug')") == 1  # once, not per line


def test_tool_time_is_the_union_of_tool_calls(monkeypatch):
    """Overlapping tool calls count once and an unfinished one counts to the round's end; no tool calls is 0."""
    now = [100.0]
    monkeypatch.setattr(stream.time, "monotonic", lambda: now[0])
    s = stream.StreamLog()
    s.began = 100.0
    assert s.times()["tools_s"] == 0
    for t, ev in ((110, ToolUse("a", "Bash", command="x")), (115, ToolUse("b", "Bash", command="y")),
                  (120, ToolResult("a", False, False, "")), (130, ToolResult("b", False, False, "")),
                  (150, ToolUse("c", "Read"))):
        now[0] = t
        s._event(ev)
    now[0] = 160
    assert s.times() == {"span_s": 60.0, "tools_s": 30.0, "connect_ms": None, "connect_host": ""}


def test_a_sessions_stream_says_what_the_ai_does(tmp_path):
    """What the status line says of a session: each state from its own signal, timed from its own start; Waiting
    for the reply between signals, timed from the request or the thinking's end, Thinking while the model streams
    its thinking; a first service retry shows nothing, a second says it retries, a rate limit and the network say so
    at once; a reply ends any retry; a tool call the model writes is work; after the session's result, nothing, until
    another turn starts (Codex's, for what the customer said)."""
    now = [0.0]
    s = stream.StreamLog(codex.Codex(), clock=lambda: now[0])

    def at(t, ev):
        now[0] = t
        s.feed(json.dumps(ev))

    def item(kind, type_, **more):
        return {"type": f"item.{kind}", "item": {"id": type_, "type": type_, **more}}

    def notice(n, why):
        return {"type": "error", "message": f"Reconnecting... {n}/5 ({why})"}

    assert s.status(0.4).kind == "starting"
    at(10, {"type": "turn.started"})
    assert (s.status(16).kind, s.status(16).since) == ("waiting", 6)
    at(12, item("started", "reasoning"))
    assert (s.status(19).kind, s.status(19).since) == ("thinking", 7)  # from its own start, never the wait before
    at(20, item("completed", "reasoning"))
    assert (s.status(20.4).kind, s.status(20.4).since) == ("waiting", pytest.approx(0.4))  # never the wait before it
    at(21, item("started", "command_execution", command="./hmfy build"))
    assert (s.status(200).kind, s.status(200).since) == ("tool", 179)
    at(201, item("completed", "command_execution", command="./hmfy build", status="completed", exit_code=0))
    assert (s.status(205).kind, s.status(205).since) == ("waiting", 4)
    at(206, item("started", "agent_message", text=""))
    assert s.status(207).kind == "answering"
    at(208, item("completed", "agent_message", text="ok"))
    at(210, item("started", "context_compaction"))
    assert s.status(250).kind == "compacting"
    at(294, item("completed", "context_compaction"))
    assert (s.status(296).kind, s.status(296).took) == ("compacted", 84)
    assert s.status(298).kind == "waiting"
    at(300, notice(1, "last status: 503 Service Unavailable"))
    assert s.status(301).kind == "waiting"  # one hiccup shows nothing
    at(310, notice(2, "last status: 503 Service Unavailable"))
    assert (s.status(311).kind, s.status(311).since) == ("retrying", 11)
    at(320, notice(3, "exceeded retry limit, last status: 429 Too Many Requests"))
    assert (s.status(321).kind, s.status(321).retry.attempt) == ("rate_limit", 3)
    at(330, {"type": "error", "message": "Reconnecting... waiting for network"})
    assert s.status(331).kind == "network" and s.status(331).retry.attempt is None
    at(340, {"type": "turn.started"})
    assert s.status(341).kind == "waiting" and s.healed == ("Reconnecting... waiting for network", 330)
    at(350, {"type": "turn.completed", "usage": {}})
    assert s.status(400).kind == "done"
    at(410, {"type": "turn.started"})
    assert (s.status(415).kind, s.status(415).since) == ("waiting", 5)

    c = stream.StreamLog(ClaudeCode(), clock=lambda: now[0])
    at_c = lambda t, ev: (now.__setitem__(0, t), c.feed(json.dumps(ev)))
    at_c(400, {"type": "system", "subtype": "init", "session_id": "s", "cwd": "w"})
    at_c(410, {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": "a"}]})
    assert (c.status(415).kind, c.status(415).since, c.status(415).background) == ("background", 5, 1)
    block = lambda kind: {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,  # noqa: E731
                                                            "content_block": {"type": kind}}}
    at_c(416, block("thinking"))  # the model thinks while its command runs on: Thinking, from its own start
    assert (c.status(419).kind, c.status(419).since, c.status(419).background) == ("thinking", 3, 1)
    at_c(419.5, {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}})
    assert (c.status(419.8).kind, c.status(419.8).since) == ("background", pytest.approx(9.8))
    at_c(420, {"type": "system", "subtype": "background_tasks_changed", "tasks": []})
    assert (c.status(421).kind, c.status(421).since) == ("waiting", 1)
    at_c(422, block("tool_use"))  # a long Write's input streams: the model works
    assert c.status(430).kind == "answering"
    at_c(431, {"type": "result", "subtype": "success", "result": "ok", "num_turns": 1})
    assert c.status(432).kind == "done"


def test_what_the_model_streams_after_a_command_it_left_running_shows(tmp_path):
    """A command Codex left running hides nothing the model streams after it: its thinking, timed from its own
    start, and its answer; between them the command shows again, with its own time."""
    now = [0.0]
    s = stream.StreamLog(codex.Codex(), clock=lambda: now[0])
    for t, kind, item in ((0, "started", {"id": "x", "type": "command_execution", "command": "sleep 99"}),
                          (5, "started", {"id": "r", "type": "reasoning"}), (9, "completed", {"id": "r", "type": "reasoning"}),
                          (11, "started", {"id": "a", "type": "agent_message"})):
        if t == 9:
            assert (s.status(8).kind, s.status(8).since) == ("thinking", 3)
        if t == 11:
            assert (s.status(10).kind, s.status(10).since) == ("tool", 10)
        now[0] = t
        s.feed(json.dumps({"type": f"item.{kind}", "item": item}))
    assert s.status(13).kind == "answering"


def test_an_old_stream_still_reads(tmp_path):
    """A stream saved before blocks were streamed still says what it can, read again by another process."""
    saved = tmp_path / "1.jsonl"
    saved.write_text("\n".join(json.dumps(e) for e in (
        {"type": "system", "subtype": "init", "session_id": "s", "cwd": "w"},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": "Read",
                                                       "input": {"file_path": "a"}}]}})) + "\n")
    assert stream.status_of(saved, ClaudeCode()).kind == "tool"
    limited = {"type": "error", "message": "Reconnecting... 2/5 (last status: 429 Too Many Requests)"}
    saved.write_text(json.dumps({"type": "turn.started"}) + "\n" + json.dumps(limited) + "\n")
    read = stream.status_of(saved, codex.Codex())
    assert (read.kind, read.since, read.retry.attempt) == ("rate_limit", None, 2)
    assert stream.status_of(tmp_path / "none.jsonl", ClaudeCode()) is None


def test_another_window_reads_only_a_streams_end_and_no_thinking_time(tmp_path, monkeypatch):
    """`harmonify status` reads only the end of a long stream, from its first whole line, and gives no time while
    the model thinks: every line it read counts as said when the file last changed."""
    monkeypatch.setattr(stream, "TAIL", 400)
    saved = tmp_path / "1.jsonl"
    use = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": "Read",
                                                         "input": {"file_path": "a"}}]}}
    lines = [{"type": "system", "subtype": "init", "session_id": "s", "cwd": "w"}, *[use | {"n": i} for i in range(50)],
             {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "thinking"}}}]
    saved.write_text("".join(json.dumps(line) + "\n" for line in lines))
    seen: list[str] = []
    read = stream.status_of(saved, ClaudeCode(), seen.append)
    assert (read.kind, read.since) == ("thinking", None)
    assert 0 < len(seen) < 10 and all(line.startswith("{") for line in seen)


def test_a_result_with_nothing_to_measure_logs_no_size(caplog):
    """A result with nothing to measure logs no size, not a misleading 0 B; a measured empty answer still says 0 B."""
    s = stream.StreamLog()
    with caplog.at_level(logging.DEBUG):
        for ev in (ToolUse("a", "file_change"), ToolResult("a", False, False, "", measured=False),
                   ToolUse("b", "mcp:harmonify-hulistmi/fetch"), ToolResult("b", False, False, "")):
            s._event(ev)
    lines = [m for r in caplog.records if " ok in " in (m := r.getMessage())]  # the results, not the calls' starts
    assert lines[0].startswith("file_change ok") and " B" not in lines[0]
    assert lines[1].startswith("mcp:harmonify-hulistmi/fetch ok") and lines[1].endswith(", 0 B")


def test_deltas_are_read_but_never_saved(tmp_path):
    """A Claude delta line (each piece of what the model writes) reaches the readers but never the stream file."""
    lines = [{"type": "system", "subtype": "init", "session_id": "s", "cwd": "w"},
             {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                                "content_block": {"type": "text", "text": ""}}},
             *[{"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                                 "delta": {"type": "text_delta", "text": "a word"}}}] * 3,
             {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}}]
    pipe = io.BytesIO(b"".join(json.dumps(x, separators=(",", ":")).encode() + b"\n" for x in lines))
    seen: list[str] = []
    agent_loop._copy_stream(pipe, open(tmp_path / "1.jsonl", "wb"), seen.append, keep=ClaudeCode().saved)
    saved = (tmp_path / "1.jsonl").read_text(encoding="utf-8")
    assert "content_block_delta" not in saved and saved.count("\n") == 3
    assert len(seen) == 6
