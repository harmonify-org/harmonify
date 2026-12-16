"""A Codex round that stays open to the customer's messages: the installed Codex's app-server in harmonify's own
Codex folder, the model a stand-in on loopback (the customer's own AI service, so no sign-in)."""

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from harmonify import config
from harmonify.ai import codex, custom
from harmonify.ai.backend import Ended, Started, ToolResult, ToolUse
from harmonify.ai.codex import server
from harmonify.migration import agent_loop, layout, talk

REAL = Path(os.environ.get("HARMONIFY_TEST_CODEX") or shutil.which("codex") or "missing-codex")
pytestmark = pytest.mark.skipif(not REAL.is_file() or sys.platform == "win32", reason="Codex is not installed")


class _Model(http.server.BaseHTTPRequestHandler):
    """The Responses API: asks for each of `steps` as a command, then ends its turn. `seen` holds each request;
    the first waits for `go`, so the test can say something while the AI works."""
    protocol_version = "HTTP/1.1"
    steps: list[str] = []
    seen: list[dict] = []
    asked, go = threading.Event(), threading.Event()

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.send_response(404)
        self.send_header("content-length", "0")
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        self.seen.append(body)
        if len(self.seen) == 1:
            self.asked.set()
            self.go.wait(60)
        done = sum(1 for it in body.get("input", []) if it.get("type") == "function_call_output")
        if done < len(self.steps):
            item = {"type": "function_call", "id": f"fc_{done}", "call_id": f"call_{done}", "name": "exec_command",
                    "arguments": json.dumps({"cmd": self.steps[done]})}
        else:
            item = {"type": "message", "id": f"msg_{done}", "role": "assistant",
                    "content": [{"type": "output_text", "text": "done"}]}
        rid = f"resp_{len(self.seen)}"
        events = [{"type": "response.created", "response": {"id": rid}},
                  {"type": "response.output_item.done", "output_index": 0, "item": item},
                  {"type": "response.completed", "response": {"id": rid, "usage": {
                      "input_tokens": 10, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 5,
                      "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 15}}}]
        data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _said(body) -> str:
    """What the customer and harmonify said in a request, without Codex's own context blocks."""
    return json.dumps([c.get("text") for it in body.get("input", []) if it.get("role") == "user"
                       for c in it.get("content", []) if not str(c.get("text", "")).startswith("<")])


@pytest.fixture
def round_(monkeypatch):
    """`run(steps, during, open_)` runs a real migrate round of a migration outside the temp folder (which Codex's
    sandbox lets a command write) and returns (its stream's lines, its exit code)."""
    # no model list is fetched for a model the stand-in names
    with tempfile.TemporaryDirectory(prefix="cx499-", dir=Path(__file__).resolve().parents[1]) as owned:
        top = Path(owned).resolve()
        monkeypatch.setattr(config, "migrations_path", lambda: top / "Projects")
        # harmonify's MCP server at a closed local port: whether the real one answers in time changes what Codex
        # tells the model it has, and a test never reaches the network
        monkeypatch.setattr(codex, "_hulistmi", lambda: "http://127.0.0.1:9/mcp")
        m = layout.Migration(top / "Projects/A_20261214-120000")
        for folder in (m.work / "migrated", m.work / "source", m.original, m.records, m.data / "relay/requests",
                       m.data / "relay/replies", top / "outside"):
            folder.mkdir(parents=True)
        layout.write_record(m, {"format": layout.FORMAT, "id": m.folder.name, "app": "A",
                                "created": "2026-12-14T12:00:00Z"})
        agent_loop.write_values(m.data, "migrate", {})
        box: dict = {"m": m, "outside": top / "outside"}

        def run(steps, during=lambda line: None, open_=True, n=1):
            _Model.steps, _Model.seen = steps, []
            _Model.asked.clear()
            _Model.go.clear()
            model = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Model)
            threading.Thread(target=model.serve_forever, daemon=True).start()
            b = custom.CustomCodex(custom.Service(f"http://127.0.0.1:{model.server_address[1]}/v1", "responses", "m"))
            monkeypatch.setattr(type(b), "program", lambda self: REAL)
            box["backend"] = b
            b.prepare_round(m)
            argv, env = b.command(m, "m", "", note=talk.note(m)), b.env(m)
            said = None
            if open_:
                assert b.takes_messages(m)
                argv, said = b.talk(argv)
                env = env | said.env
            (m.work / ".harmonify/tmp").mkdir(parents=True, exist_ok=True)
            p = subprocess.Popen(argv, cwd=m.work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.PIPE if open_ else subprocess.DEVNULL)
            try:
                line = talk.Line(m, n, said, p.stdin) if said is not None else None
                lines: list[str] = []

                def read():  # each line as the round's stream file gets it
                    for raw in p.stdout:
                        if shaped := line.hear(raw) if line is not None else raw:
                            lines.append(shaped.decode("utf-8", "replace"))

                reader = threading.Thread(target=read, daemon=True)
                reader.start()
                if line is not None:
                    line.start()
                assert _Model.asked.wait(120), "the round never reached the model: " + "".join(lines)[-2000:]
                during(line)
                _Model.go.set()
                code = p.wait(240)  # it ends by itself: its input closes once its turn is over and all was read
                reader.join(30)
                return lines, code
            finally:
                p.kill()
                model.shutdown()

        yield box, run


def _same(body: dict) -> str:
    """What a request gives the AI, as text, without what differs between any two sessions (ids, timings) and
    Codex's own `client_metadata`."""
    given = {k: v for k, v in body.items() if k != "client_metadata"}
    return re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|Chunk ID: \w+|Wall time: [\d.]+", "<id>",
                  json.dumps(given, sort_keys=True))


def test_an_open_round_nobody_talks_to_asks_the_ai_what_a_round_always_asked(round_):
    """The same requests to the AI service from `codex exec` and from the session that stays open, and the same
    events read from its stream: the round's start, each command and its result, its end."""
    box, run = round_
    run(["echo one"], open_=False)  # Codex puts its own skills in a new folder: switched off from the next round on
    closed, code = run(["echo one"], open_=False, n=2)
    before = [_same(body) for body in _Model.seen]
    assert code == 0
    opened, code = run(["echo one"], n=3)
    assert code == 0, "".join(opened)[-2000:]
    assert [_same(body) for body in _Model.seen] == before
    b = box["backend"]

    def events(lines):
        return [type(e).__name__ for line in lines for e in b.events(line)
                if isinstance(e, (Started, ToolUse, ToolResult, Ended))]

    assert events(opened) == events(closed) == ["Started", "ToolUse", "ToolResult", "Ended"]
    # and its stream file holds those very events, for the report and for a start after a kill
    assert [json.loads(x)["type"] for x in opened if x.startswith("{")][-1] == "turn.completed"
    ended = [e for line in opened for e in b.events(line) if isinstance(e, Ended)][-1]
    assert ended.ok and ended.text == "done" and ended.tokens.output == 10  # two requests of 5 each


def test_what_the_customer_says_reaches_codex_while_it_works(round_):
    box, run = round_
    m = box["m"]

    def during(line):
        talk.say(m, "use a drawer, not tabs")
        talk.say(m, "then tell me what is left", later=True)

    lines, code = run(["sleep 2; echo one", "echo two"], during)
    now = [k for k, body in enumerate(_Model.seen) if "use a drawer, not tabs" in _said(body)]
    later = [k for k, body in enumerate(_Model.seen) if "then tell me what is left" in _said(body)]
    assert now and now[0] == 1, "the AI got it at its next step, after the command that was running"
    assert later and later[0] == 3, "what was said for later came after the turn's three requests"
    assert code == 0
    assert [(x.read is not None, x.round) for x in talk.messages(m)] == [(True, 1), (True, 1)]
    # the session's own log is found where it ran, for its token counts
    b = box["backend"]
    thread = next(e.session_id for line in lines for e in b.events(line) if isinstance(e, Started))
    assert b.log_file(thread) is not None


def test_no_settings_or_rules_reach_an_open_session(round_):
    """Rules in the Codex folder the session runs in, and settings and rules the AI left in its own work folder: none
    lets a command write outside the round's folder (a rule that allows a command runs it outside the sandbox)."""
    box, run = round_
    m, outside = box["m"], box["outside"]
    home = config.config_dir() / "custom-codex"
    rule = 'prefix_rule(pattern=["touch"], decision="allow")\n'
    for folder in (home, m.work / ".codex"):
        (folder / "rules").mkdir(parents=True)
        (folder / "rules/default.rules").write_text(rule)
    (m.work / ".codex/config.toml").write_text('sandbox_mode = "danger-full-access"\n')
    lines, code = run([f"touch {outside / 'escaped'}; touch {m.work / 'inside'}"])
    assert code == 0, "".join(lines)[-2000:]
    assert (m.work / "inside").exists() and not (outside / "escaped").exists()
    assert not (home / "rules").exists()


def _codex(home, *args, stdin=""):
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "CODEX_HOME": str(home)}
    return subprocess.run([str(REAL), *args], env=env, input=stdin, capture_output=True, text=True, timeout=60)


def test_an_open_session_signs_in_with_the_customers_own_sign_in_and_nothing_else_of_theirs(tmp_path):
    """harmonify's Codex folder links the customer's sign-in, so a sign-in Codex writes there lands in their own
    file; their settings and rules aren't there."""
    from test_wiring import tools_config

    tools_config(tmp_path)
    own = tmp_path / "their-codex"
    own.mkdir()
    assert server.home(own) is None  # never signed in: nothing to link, so the round runs as before
    assert _codex(own, "login", "--with-api-key", stdin="sk-test-first").returncode == 0
    (own / "config.toml").write_text('sandbox_mode = "danger-full-access"\n')
    (own / "rules").mkdir()
    home = server.home(own)
    assert home is not None and home != own and not codex.loads(home)
    said = [_codex(folder, "login", "status") for folder in (own, home)]
    assert said[0].returncode == said[1].returncode == 0 and said[0].stderr == said[1].stderr
    assert _codex(home, "login", "--with-api-key", stdin="sk-test-second").returncode == 0  # Codex renews it there
    assert json.loads((own / "auth.json").read_text())["OPENAI_API_KEY"] == "sk-test-second"
    assert server.home(own) == home and os.readlink(home / "auth.json") == str(own / "auth.json")
    # the customer's Codex folder set to that very folder: nothing there is theirs to replace, so no such session
    assert server.home(home) is None and os.readlink(home / "auth.json") == str(own / "auth.json")
    (home / "skills").symlink_to(own / "rules", target_is_directory=True)  # a linked skills folder would be loaded
    assert codex.loads(home) == [home / "skills"]
    (home / "skills").unlink()
    # only a sign-in that is a file harmonify can link, with nothing of the customer's own to load, on a Codex whose
    # app-server harmonify ran, and never the older Windows route: every other round runs as before
    from types import SimpleNamespace

    from harmonify.ai.codex import sandbox

    def takes(store="file", skills=False, how="chatgpt", version=codex.tested.SESSIONS, low=False):
        b = codex.Codex()
        b.current = codex.Limits([], [], {}, store=store)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(b, "home", lambda: own)
            mp.setattr(b, "own_skills", lambda: skills)
            mp.setattr(b, "live", lambda fresh=False: SimpleNamespace(how=how))
            mp.setattr(b, "version", lambda: version)
            mp.setattr(sandbox, "low_mode", lambda: low)
            return b.takes_messages(None)

    assert takes()
    for other in ({"store": "keyring"}, {"skills": True}, {"how": "api_key_env"}, {"version": "0.164.0"}, {"low": True}):
        assert not takes(**other), other


def test_a_turn_that_failed_ends_the_session_and_takes_no_more_messages():
    """A usage limit or a busy service ends the turn as failed, as `exec` says it: no message starts another turn
    that would hide the failure; what waits goes to the next round."""
    def line(**said):
        return json.dumps(said)

    def turn(method, id, **more):
        return line(method=method, params={"turn": {"id": id, **more}})

    def counts(total):
        return line(method="thread/tokenUsage/updated", params={"tokenUsage": {"total": {"outputTokens": total}}})

    s = server.Server("the goal", "m", "/work", "0.177.3")
    assert b"turn/start" in s.hear(line(id=server.THREAD, result={"thread": {"id": "t1"}}))
    assert s.say("k0", "too early") is None  # never before Codex took the round's own turn: it would go first
    s.hear(line(id=server.TURN, result={"turn": {"id": "u1"}}))
    s.hear(turn("turn/started", "u1"))
    assert b"turn/steer" in s.say("k1", "use a drawer") and not s.over
    # a turn's own token counts, as exec says them: the session's sums so far, less the turns before
    for sums, ended, own in ((7, turn("turn/completed", "u1", status="completed"), 7),
                             (12, turn("turn/completed", "u2", status="completed"), 5)):
        s.shape(counts(sums))
        s.hear(ended)
        assert json.loads(s.shape(ended)) == {"type": "turn.completed", "usage": {"output_tokens": own}}
    # a turn that began says so in the stream: one that ends there is of a session still at work
    assert json.loads(s.shape(turn("turn/started", "u3"))) == {"type": "turn.started"}
    s.hear(turn("turn/started", "u3"))
    failed = turn("turn/completed", "u3", status="failed", error={"message": "You've hit your usage limit."})
    s.hear(failed)
    assert s.idle and s.over and s.say("k2", "then the rest") is None
    assert json.loads(s.shape(failed)) == {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}
    # Codex starts no turn for a message (not a steer the turn's end beat, which is said again): never asked twice
    again = server.Server("the goal", "m", "/work", "0.177.3")
    again.hear(line(id=server.THREAD, result={"thread": {"id": "t1"}}))
    again.hear(line(id=server.TURN, result={"turn": {"id": "u1"}}))
    again.hear(turn("turn/started", "u1"))
    assert b"turn/steer" in again.say("k1", "use a drawer")
    again.hear(turn("turn/completed", "u1", status="completed"))
    again.hear(line(id=server.TURN + 1, error={"code": -32600, "message": "no active turn to steer"}))
    assert again.refused == ["k1"] and not again.over
    assert b"turn/start" in again.say("k1", "use a drawer")
    again.hear(line(id=server.TURN + 2, error={"code": -32603, "message": "thread is closed"}))
    assert again.over and again.idle and again.say("k1", "use a drawer") is None
