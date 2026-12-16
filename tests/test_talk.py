"""What the customer says to a running round: a real Claude Code round as harmonify starts it, its input kept
open, the model a stand-in on loopback that keeps every request it gets."""

import http.server
import json
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest

from harmonify import config
from harmonify.ai import claude_code
from harmonify.migration import layout, talk

from test_wiring import tools_config


class _Model(http.server.BaseHTTPRequestHandler):
    """The model's API: asks for each of `steps` as a Bash call, then ends its turn. `seen` holds each request's
    texts; the first request waits for `go`, so the test can say something while the AI works."""
    steps: list[str] = []
    seen: list[str] = []
    asked, go = threading.Event(), threading.Event()

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        round_ = "messages" in self.path and "count_tokens" not in self.path and \
            "Bash" in [t.get("name") for t in body.get("tools", [])]
        done = sum(1 for msg in body.get("messages", []) if isinstance(msg.get("content"), list)
                   for c in msg["content"] if c.get("type") == "tool_result")
        if round_:
            self.seen.append(json.dumps(body["messages"]))
            if len(self.seen) == 1:
                self.asked.set()
                self.go.wait(60)
        ask = round_ and done < len(self.steps)
        block = {"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex[:20]}", "name": "Bash", "input": {}} if ask \
            else {"type": "text", "text": ""}
        delta = {"type": "input_json_delta", "partial_json": json.dumps({"command": self.steps[done]})} if ask \
            else {"type": "text_delta", "text": "done"}
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for data in ({"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant",
                      "model": "m", "content": [], "stop_reason": None, "usage": {"input_tokens": 1, "output_tokens": 1}}},
                     {"type": "content_block_start", "index": 0, "content_block": block},
                     {"type": "content_block_delta", "index": 0, "delta": delta},
                     {"type": "content_block_stop", "index": 0},
                     {"type": "message_delta", "delta": {"stop_reason": "tool_use" if ask else "end_turn"},
                      "usage": {"output_tokens": 1}},
                     {"type": "message_stop"}):
            self.wfile.write(f"event: {data['type']}\ndata: {json.dumps(data)}\n\n".encode())


@pytest.fixture
def round_(tmp_path, monkeypatch):
    """Starts a real migrate round of a new migration with `said` already written; returns (m, results, exit code)
    once it ended by itself, `during()` called while the model's first reply is held back."""
    program = shutil.which("claude")
    if program is None or sys.platform == "win32" or \
            sys.platform == "linux" and not (shutil.which("bwrap") and shutil.which("socat")):
        pytest.skip("Claude Code and its sandbox's programs aren't installed here")
    tools_config(tmp_path, migrations_dir=str(tmp_path / "p"))
    monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: Path(program))
    m = layout.Migration(config.migrations_path() / "A_20261214-120000")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": uuid.uuid4().hex, "app": "A",
                            "created": "2026-12-14T12:00:00Z"})
    (m.work / "migrated").mkdir(parents=True)
    (m.data / "relay/requests").mkdir(parents=True)
    (tmp_path / "claude-home").mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))

    def run(steps, during=lambda line: None, n=1):
        _Model.steps, _Model.seen = steps, []
        _Model.asked.clear()
        _Model.go.clear()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Model)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cc = claude_code.ClaudeCode()
        assert cc.takes_messages(m)
        argv, said = cc.talk(cc.command(m, "claude-sonnet-4-5", "low", note=talk.note(m)))
        env = cc._base_env(m, "migrate") | {
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_address[1]}", "ANTHROPIC_API_KEY": "sk-ant-test",
            "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-home"), "NO_PROXY": "127.0.0.1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
            env.pop(k, None)
        p = subprocess.Popen(argv, cwd=m.work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
        try:
            line = talk.Line(m, n, said, p.stdin)
            results: list[dict] = []

            def read():
                for raw in p.stdout:
                    text = line.hear(raw).decode("utf-8", "replace")
                    if text.startswith("{") and json.loads(text).get("type") == "result":
                        results.append(json.loads(text))

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            line.start()
            assert _Model.asked.wait(120), "the round never reached the model"
            during(line)
            _Model.go.set()
            code = p.wait(240)  # it ends by itself: its input closes once its turn is over and all was read
            reader.join(30)
            return results, code
        finally:
            p.kill()
            server.shutdown()

    return m, run


def test_a_round_nobody_talks_to_ends_by_itself_as_before(round_):
    m, run = round_
    results, code = run(["echo one"])
    assert (code, len(results)) == (0, 1) and not results[0]["is_error"]
    assert len(_Model.seen) == 2 and not (m.work / talk.NOTES).exists() and talk.note(m) == ""


def test_what_the_customer_says_reaches_the_ai_while_it_works_and_later_rounds_keep_it(round_):
    """A message said now reaches the model's next request, one said for later comes after the turn in the same
    session; both are marked read by Claude Code, and the next round's prompt names their file."""
    m, run = round_

    def during(line):
        talk.say(m, "use a drawer, not tabs")
        talk.say(m, "then tell me what is left", later=True)
        line.tick()

    results, code = run(["echo one", "echo two"], during)
    now = [k for k, body in enumerate(_Model.seen) if "use a drawer, not tabs" in body]
    later = [k for k, body in enumerate(_Model.seen) if "then tell me what is left" in body]
    assert now and now[0] == 1, "the AI got it at its next step, with the first command's result"
    assert later and later[0] == 3, "what was said for later came after the turn's three requests"
    assert code == 0 and len(results) == 2
    assert [(x.read is not None, x.round) for x in talk.messages(m)] == [(True, 1), (True, 1)]
    assert talk.note(m) == talk.NOTE
    kept = (m.work / talk.NOTES).read_text(encoding="utf-8")
    assert kept.index("use a drawer, not tabs") < kept.index("then tell me what is left")


def test_a_message_the_ai_never_got_waits_for_the_next_round(round_):
    """Said, then the session ends before the AI tool gave it to the AI (here: never written, the round's input is
    gone): it stays waiting, and the next round's session gets it."""
    m, run = round_

    def during(line):
        line.close()  # the session's input is gone, as after a stop
        talk.say(m, "skip the widget")
        line.tick()

    run(["echo one"], during)
    assert [x.read for x in talk.messages(m)] == [None]
    run(["echo one"], lambda line: line.tick(), n=2)
    assert [x.round for x in talk.messages(m)] == [2] and any("skip the widget" in body for body in _Model.seen)


def test_a_turn_that_failed_ends_claude_codes_session_and_takes_no_more_messages():
    """The result Claude Code printed at a real usage limit (2.1.346): no message starts another turn in that session,
    whose success would hide the limit from the round's end."""
    said = claude_code.ClaudeTalk("the goal")
    assert said.say("k1", "use a drawer") is not None
    said.hear(json.dumps({"type": "result", "subtype": "success", "is_error": True, "api_error": "usage_limit_reached",
                          "result": "You've hit your weekly limit · resets 10pm (Europe/London)"}))
    assert said.idle and said.over and said.say("k2", "then the rest") is None


def test_a_tool_that_takes_no_message_gets_it_with_its_next_rounds_start(tmp_path):
    tools_config(tmp_path, migrations_dir=str(tmp_path / "p"))
    m = layout.Migration(config.migrations_path() / "A_20261214-120000")
    m.records.mkdir(parents=True)
    m.work.mkdir(parents=True)
    talk.say(m, "no sign-in screen")
    assert talk.note(m) == "" and talk.messages(m)[0].read is None  # still waiting: not in the file yet
    assert talk.blocker(m)  # and the run can't finish over it: one more round gives it
    handed = talk.waiting(m)
    assert talk.note(m, handed) == talk.NOTE  # in the file the round's prompt names, before its session starts
    assert "no sign-in screen" in (m.work / talk.NOTES).read_text(encoding="utf-8")
    assert talk.messages(m)[0].read is None  # a session that never started was given nothing
    talk.given(m, 4, handed)
    [x] = talk.messages(m)
    assert (x.round, x.given) == (4, True) and not talk.blocker(m)  # given with its start: no tool said "read"
    assert talk.note(m) == talk.NOTE
