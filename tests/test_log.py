import json
import logging
import threading

from harmonify import masking
from harmonify.migration import agent_loop, log, records, stream
from harmonify.ai import codex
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
    monkeypatch.setattr(agent_loop, "SESSION_SECONDS", 10)
    m = mig(tmp_path)
    lines = [json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": f"echo {i} " + "x" * 60}}]}})
        for i in range(4998)]  # about 500 KB: far more than a pipe holds
    printed = ("\n".join(lines[:2000]) + "\n").encode() + b"\xff\xfe not UTF-8\n" + \
        ("\n".join(lines[2000:]) + "\n").encode()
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
