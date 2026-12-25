"""Your own AI service: the address rules, the key kept for its one host and for the AI tool's own process, the
effort levels read from the service's model list, the setup test's judgment, and a setup flow that saves nothing
before the test passed."""

import http.server
import json
import re
import sys
import threading
import time
import tomllib
from dataclasses import replace

import pytest

from harmonify import config, consent, masking, terminal
from harmonify.ai import backend, claude_code, custom
from harmonify.ai.custom import model as custom_model, service as custom_service
from harmonify.cli import custom_flow
from harmonify.messages import t
from harmonify.system import secret_store

from test_codex import doctor, migration, standin  # noqa: F401  (standin is a fixture)

A = custom.Service("https://a.example.com/openai/v1", "responses", "glm-x", key=True)
B = custom.Service("https://b.example.com/anthropic", "anthropic", "other-y", key=True)
KEY_A, KEY_B = "sk-host-a-0001-secret", "sk-host-b-0002-secret"


def _run(service):
    """A migration's record of the service its run started with."""
    return {"run": {"ai": "custom", "login": "api_key", "model": service.model, "effort": "",
                    "custom": {"url": service.url, "format": service.format, "key": service.key, "images": True}}}


@pytest.mark.parametrize("address,ok", [
    ("https://api.example.com/openai/v1", True),  # the path kept as entered
    ("https://api.example.com/anthropic", True),
    ("http://127.0.0.1:11434/v1", True),  # a local server: this computer
    ("http://localhost:1234/v1", True),
    ("http://192.168.1.20:8000/v1", True),  # a private network
    ("http://10.0.0.5/v1", True),
    ("http://api.example.com/v1", False),  # a key over plain http to the internet
    ("http://8.8.8.8/v1", False),
    ("http://model-box:8000/v1", False),  # a name could lead anywhere: plain http only to an address that is local
    ("https://user:pw@api.example.com/v1", False),
    ("https://api.example.com/v1?key=abc", False),
    ("https://api.example.com/v1#part", False),
])
def test_an_address_is_https_or_http_to_a_local_server_only(address, ok):
    if ok:
        assert custom.check_url(address) == address
    else:
        with pytest.raises(config.ConfigError):
            custom.check_url(address)


def test_a_key_is_only_ever_given_to_the_host_it_was_entered_for():
    """A migration runs on the service its record names, whatever the settings say now, and a record naming another
    host than the stored key's gets no key at all."""
    custom.save(A, KEY_A)
    assert KEY_A in backend.of(_run(A)).login_env(None).values()
    custom.save(B, KEY_B)  # the customer moved to another service since
    was = backend.of(_run(A))
    assert (was.service.url, was.service.format, was.service.model) == (A.url, A.format, A.model)
    with pytest.raises(config.ConfigError):
        was.login_env(None)
    with pytest.raises(config.ConfigError):
        custom.key_of(was.service)
    assert KEY_B in backend.of(_run(B)).login_env(None).values()
    # the password store is one per account, shared by every settings folder: another folder's key for another host
    # is refused here by the host stored with it
    custom.save(A, KEY_A)
    secret_store.put(custom_service.SECRET, f"{B.host}\n{KEY_B}")
    with pytest.raises(config.ConfigError):
        custom.key_of(backend.of(_run(A)).service)
    # a run that started without a key gets the one entered for its host since (what a refused key's pause asks for)
    secret_store.put(custom_service.SECRET, f"{A.host}\n{KEY_A}")
    assert KEY_A in backend.of(_run(replace(A, key=False))).login_env(None).values()
    # a store that refuses the new key leaves the service that worked with its own key
    def refused(name, value):
        raise secret_store.SecretStoreError("cancelled")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(secret_store, "put", refused)
        with pytest.raises(secret_store.SecretStoreError):
            custom.save(B, KEY_B)
    assert custom.key_of(custom.saved()) == KEY_A
    # a format that was reset is no tested service any more
    config.update(lambda data: data.pop("custom_format"))
    assert not custom.saved().ready


def _table(argv, name):
    """The value of Codex's `-c name=<toml>` argument, None without one."""
    found = [a for a in argv if a.startswith(name + "=")]
    return tomllib.loads("v = " + found[-1].partition("=")[2])["v"] if found else None


def test_codex_holds_the_key_and_its_commands_never_do(tmp_path, standin):  # noqa: F811
    custom.save(A, KEY_A)
    m, b = migration(tmp_path), backend.get("custom")
    doctor(standin, provider=b.model_provider)  # the stand-in's doctor names the provider it was started with
    with masking.activate(masking.Mask()):
        b.prepare_round(m)
        argv, env = b.command(m, A.model, ""), b.env(m)
    names = {k for k, v in env.items() if v == KEY_A}
    assert names  # Codex's own process has it
    assert KEY_A not in " ".join(argv)
    assert "model_reasoning_effort" not in " ".join(argv)  # none chosen: the service's own default
    for kind in ("migrate", "build-fix"):  # a chosen level, as the service names it, in every kind of session
        assert _table(b.command(m, A.model, "turbo", kind), "model_reasoning_effort") == "turbo"
    assert _table(b.inventory_command(m, A.model, "turbo", "list the features"), "model_reasoning_effort") == "turbo"
    assert not names & set(_table(argv, "shell_environment_policy.include_only"))  # the commands' own environment
    assert not names & set(_table(argv, "shell_environment_policy.set") or {})
    assert env.get("CODEX_HOME") not in (None, "", str(tmp_path / "codex-home"))  # never the customer's own sign-in
    # a service without a key (a local server): Codex is told of no key variable, and gets none
    custom.save(replace(A, key=False), "")
    b = backend.get("custom")
    b.prepare_round(m)
    assert "env_key" not in _table(b.command(m, A.model, ""), f"model_providers.{custom.PROVIDER}")
    assert backend.CUSTOM_KEY_VAR not in b.env(m)


@pytest.mark.parametrize("said,took,limit", [
    # a 262,144 window with 131,072 kept for the answer
    ("This model's maximum context length is 262144 tokens. However, you requested 263072 tokens (132000 in the "
     "messages, 131072 in the completion).", 130_000, 98_000),
    # Codex's own words, in place of a service's it knows
    ("Codex ran out of room in the model's context window. Start a new thread or clear earlier history before "
     "retrying.", 130_000, 98_000),
    ("prompt is too long: 213462 tokens > 200000 maximum", 190_000, 158_000),
    ("The input token count (1196265) exceeds the maximum number of tokens allowed (1048575)", 300_000, 268_000),
    ("This model's maximum prompt length is 131072 but the request contains 137812 tokens", 130_000, 98_000),
    ("Your request exceeded model token limit: 262144 (requested: 263000)", 260_000, 228_000),
    ("Prompt exceeds max length", 190_000, 158_000),
    ("Range of input length should be [1, 129024]", 128_000, 96_000),
    ("Please reduce the length of the messages or completion.", 130_000, 98_000),
    ("the request exceeds the available context size, try increasing it", 130_000, 98_000),
    ("The engine prompt length 131072 exceeds the max_model_len 131072. Please reduce prompt.", 130_000, 98_000),
    ("unexpected status 413 Payload Too Large: Request exceeds the maximum size", 130_000, 98_000),
    ("input length and `max_tokens` exceed context limit: 188240 + 21333 > 200000, decrease input length or "
     "`max_tokens` and try again", 188_000, 156_000),
    ("Rate limit: input exceeds 30000 tokens per minute", 130_000, 400_000),
    ("The image input exceeds 5 MB maximum", 130_000, 400_000),
    ("Too many tokens, please wait before trying again.", 130_000, 400_000),
    ("stream disconnected before completion", 130_000, 400_000),
    ("prompt is too long: 32000 tokens > 31000 maximum", 30_000, 400_000),  # no migration fits: Codex would only compact
])
def test_the_next_session_compacts_under_what_the_service_took_before_it_refused_one_as_too_long(
        tmp_path, standin, said, took, limit):  # noqa: F811
    custom.save(A, KEY_A)
    custom_model._LIMITS[A.url, A.model] = custom_model.Limits(1_048_576, 943_718)  # what its list says
    m, b = migration(tmp_path), backend.get("custom")
    m.sessions.mkdir(parents=True)
    doctor(standin, provider=b.model_provider)
    sid, stream = "01a23f3c-fa63-7e20-8c47-6e016d4e1f4f", m.sessions / "features-1.jsonl"
    stream.write_text("".join(json.dumps(e) + "\n" for e in (
        {"type": "thread.started", "thread_id": sid}, {"type": "turn.failed", "error": {"message": said}})))
    log = b.home() / f"sessions/2026/10/26/rollout-2026-10-26T15-30-10-{sid}.jsonl"
    log.parent.mkdir(parents=True)
    total = 0
    with log.open("w") as f:  # Codex's own log: each request's input, then the zero it writes when it knows the refusal
        for n in (20_000, took, 0):
            usage = {"input_tokens": n, "cached_input_tokens": 0, "output_tokens": 10}
            total += n
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": usage | {"input_tokens": total}, "last_token_usage": usage}}}) + "\n")
    b.session_started(m, stream)
    b.after_round(m, None, stream, "inventory", 1)
    again = backend.get("custom")  # another process, another kind of session: from the migration's own records
    with masking.activate(masking.Mask()):
        again.prepare_round(m)
        assert _table(again.command(m, A.model, ""), "model_auto_compact_token_limit") == limit
    custom_model._LIMITS[A.url, "larger"] = custom_model.Limits(1_048_576, 943_718)
    assert custom.CustomCodex(replace(A, model="larger")).compact_at(m) == 400_000  # another model's refusals aren't its own


@pytest.mark.skipif(sys.platform == "win32", reason="Claude Code's own sandbox: Linux and macOS")
def test_claude_code_holds_the_key_as_its_token_and_the_sandbox_unsets_it_for_commands(tmp_path, monkeypatch):
    own = tmp_path / "the-customers-own-claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(own))
    custom.save(B, KEY_B)
    m, b = migration(tmp_path), backend.get("custom")
    env = b.env(None)
    assert (env["ANTHROPIC_BASE_URL"], env["ANTHROPIC_AUTH_TOKEN"]) == (B.url, KEY_B)
    assert env["CLAUDE_CONFIG_DIR"] not in (str(own), str(tmp_path / "home/.claude"))  # the customer's login stays home
    denied = {v["name"] for v in claude_code.sandbox_settings(m, "migrate")["credentials"]["envVars"]
              if v["mode"] == "deny"}
    assert {k for k, v in env.items() if v == KEY_B} <= denied
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tmp_path / "tools")  # a round's rules name them
    assert "--effort" not in b.command(m, B.model, "")
    # none chosen: Claude Code's own default (high) is kept out too; a chosen level never overridden
    assert b.effort_env("") == {"CLAUDE_CODE_EFFORT_LEVEL": "auto"} and b.effort_env("low") == {}
    assert claude_code.ClaudeCode().effort_env("") == {} == custom.CustomCodex(A).effort_env("")
    assert "--effort" not in b.inventory_command(m, B.model, "", "list the features")
    assert "--effort" not in b.command(m, B.model, "", "build-fix")
    for argv in (b.command(m, B.model, "low"), b.command(m, B.model, "low", "build-fix"),
                 b.inventory_command(m, B.model, "low", "list the features")):
        assert argv[argv.index("--effort") + 1] == "low"


USE = {"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "toolu_0", "name": "Read", "input": {"file_path": "check.png"}}]}}


def _seen(error=False):  # what Claude Code gave the model back for the Read
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "toolu_0", "is_error": error, "content": "the picture"}]}}


def _said(error, text):
    return [{"type": "assistant", "error": error, "message": {"content": [{"type": "text", "text": text}]}},
            {"type": "result", "is_error": True, "result": text}]


def _ok(text):
    return {"type": "result", "is_error": False, "result": text, "num_turns": 2, "modelUsage": {}}


# what Claude Code 2.1.326 wrote for each case, and what a run may do after it: refused, or its pictures in doubt
SESSIONS = {
    "key refused": (_said("authentication_failed", "Failed to authenticate. API Error: 401 Incorrect API key provided"),
                    "refused"),
    "model not found": (_said("model_not_found", "There's an issue with the selected model (m). It may not exist or "
                              "you may not have access to it. Run --model to pick a different model."), "refused"),
    "no tool call": ([_ok("I can't open files here.")], "refused"),
    "the digits without a tool call": ([_ok("4815")], "refused"),
    "a read that failed": ([USE, _seen(error=True), _ok("The digits are 1234.")], "refused"),
    "another file read": ([{"type": "assistant", "message": {"content": [{
        "type": "tool_use", "id": "toolu_0", "name": "Read", "input": {"file_path": "notes.png"}}]}}, _seen(),
                           _ok("The digits are 1234.")], "refused"),
    "picture rejected": ([USE, _seen(), {"type": "result", "is_error": True,
                                "result": "API Error: 400 This model does not support image input"}], "refused"),
    "picture misread": ([USE, _seen(), _ok("The digits are 1234.")], "no pictures"),
    "picture read": ([USE, _seen(), _ok("The digits are 4815.")], "pass"),
}


def test_the_setup_test_judges_what_the_tools_session_reported(monkeypatch):
    """Refused with its own reason: a refused key, an unknown model, a model that calls no tool, a service that
    rejects pictures. A picture read wrong is the one thing left to the customer; only one read right passes."""
    b = custom.CustomClaude(replace(B, key=False))
    got, whys = {}, {}
    for case, (lines, _) in SESSIONS.items():
        monkeypatch.setattr(custom, "_session", lambda argv, env, cwd, lines=lines: (
            "".join(json.dumps(line) + "\n" for line in lines), ""))
        tried = b.try_out()
        got[case], whys[case] = "refused" if tried.why else "pass" if tried.images else "no pictures", tried.why
    assert got == {case: expected for case, (_, expected) in SESSIONS.items()}
    assert whys["the digits without a tool call"] == whys["no tool call"]  # one cause, whatever the answer says
    refused = {why for case, why in whys.items() if SESSIONS[case][1] == "refused"}
    assert len(refused) == 4  # each cause says what was wrong, not one "it failed"


def test_claude_code_sends_the_chosen_level_and_none_by_default(monkeypatch, served):
    server = served(lambda h: (400 if _level(h.sent) else 200, {}, b"{}"))  # would read as the level refused
    b, sent = custom.CustomClaude(replace(B, key=False, url=f"http://127.0.0.1:{server.server_port}")), []
    monkeypatch.setattr(custom, "_session", lambda argv, env, cwd: sent.append((argv, env)) or (
        "".join(json.dumps(line) + "\n" for line in [USE, _seen(), _ok("4815")]), ""))
    assert b.try_out("xhigh") == b.try_out("") == custom.Tried() and server.got == []  # passed: nothing more to ask
    (argv, env), (none, bare) = sent
    assert argv[argv.index("--effort") + 1] == "xhigh" and "CLAUDE_CODE_EFFORT_LEVEL" not in env
    assert "--effort" not in none and bare["CLAUDE_CODE_EFFORT_LEVEL"] == "auto"


# a failed session's text, as each tool passes one on: it names the level whether or not that was refused
FAILED = {"responses": {"type": "turn.failed", "error": {"message": json.dumps(
    {"error": {"message": "reasoning effort 'high' is not supported"}})}},
          "anthropic": {"type": "result", "is_error": True, "result": "API Error: 400 effort 'high' is not supported"}}


@pytest.mark.parametrize("service", [A, B])
@pytest.mark.parametrize("case,effort,at_level,without,rejected", [
    ("only the level refused", "high", [400], [200], True),
    ("only the level refused, with a 422", "high", [422], [200], True),
    ("busy, then only the level refused", "high", [429, 400], [503, 200], True),
    ("every request refused", "high", [400], [400], False),
    ("the key refused", "high", [401], [401], False),
    ("busy throughout", "high", [429], [429], False),
    ("the service down", "high", [500], [500], False),
    ("the level's request failed, not refused", "high", [500], [200], False),
    ("the level's request answered with another 4xx", "high", [401], [200], False),
    ("the level refused, the other never answered", "high", [400], [500], False),
    ("the level taken: something else failed", "high", [200], [200], False),
    ("no level sent", "", [400], [400], False),
])
def test_a_level_is_refused_only_when_the_service_refuses_it_and_takes_none(
        tmp_path, monkeypatch, served, standin, service, case, effort, at_level, without, rejected):  # noqa: F811
    left = {effort: list(at_level), "": list(without)} if effort else {"": list(without)}

    def answer(h):
        codes = left[_level(h.sent)]
        return (codes.pop(0) if len(codes) > 1 else codes[0]), {}, b"{}"

    server = served(answer)
    custom.save(replace(service, url=f"http://127.0.0.1:{server.server_port}"), KEY_A)
    doctor(standin, provider=custom.PROVIDER)
    monkeypatch.setattr(custom_model, "BUSY_PAUSES", (0, 0))
    monkeypatch.setattr(custom, "_session", lambda argv, env, cwd: (json.dumps(FAILED[service.format]) + "\n", ""))
    with masking.activate(masking.Mask()):
        tried = backend.get("custom").try_out(effort)
    assert tried.why and tried.rejected is rejected, case
    assert not rejected or "'high' is not supported" in tried.why  # the service's own words
    if rejected:  # the same when the tool ended without a word of its own
        monkeypatch.setattr(custom, "_session", lambda argv, env, cwd: ("", "no answer"))
        with masking.activate(masking.Mask()):
            assert backend.get("custom").try_out(effort).rejected
    assert bool(server.got) is bool(effort) and {key for _, key, _ in server.got} <= {f"Bearer {KEY_A}"}


def test_codex_tests_the_service_at_the_chosen_level(tmp_path, monkeypatch, standin):  # noqa: F811
    custom.save(A, KEY_A)
    doctor(standin, provider=custom.PROVIDER)
    sent = []
    monkeypatch.setattr(custom_model, "_ask", lambda service, key, effort: (0, ""))  # never a.example.com itself
    monkeypatch.setattr(custom, "_session", lambda argv, env, cwd: sent.append(argv) or ("", "no answer"))
    b = backend.get("custom")
    with masking.activate(masking.Mask()):
        b.try_out("turbo")
        b.try_out("")
    assert _table(sent[0], "model_reasoning_effort") == "turbo" and _table(sent[1], "model_reasoning_effort") is None


def _entry(**fields):
    return {"data": [{"id": "other"}, {"id": "glm-x", **fields}]}


@pytest.mark.parametrize("case,body,known,words,default", [
    ("OpenRouter's list", _entry(reasoning={"supported_efforts": ["low", "high", "max"], "default_effort": "max"}),
     True, ("low", "high", "max"), "max"),
    ("OpenRouter's null: every one of its words", _entry(reasoning={"supported_efforts": None, "default_effort": "max"}),
     True, ("none", "minimal", "low", "medium", "high", "xhigh", "max"), "max"),
    ("reasoning without a list", _entry(reasoning={"enabled": True}), False, (), ""),
    ("a level read as an option", _entry(reasoning={"supported_efforts": ["--dangerously-skip-permissions"]}),
     False, (), ""),
    ("OpenRouter: no levels", _entry(reasoning={"supported_efforts": []}), True, (), ""),
    ("DeepSeek's list", _entry(effort={"supported_levels": ["high", "max"], "default_level": "high"}),
     True, ("high", "max"), "high"),
    ("DeepSeek's null is no list", _entry(effort={"supported_levels": None}), False, (), ""),
    ("an unknown effort field", _entry(effort={}), False, (), ""),
    ("effort: only that it can", _entry(effort={"type": "enabled"}), False, (), ""),
    ("Anthropic's marks", _entry(capabilities={"effort": {"supported": True, "low": {"supported": True},
                                                          "medium": {"supported": False}, "max": {"supported": True}}}),
     True, ("low", "max"), ""),
    ("Anthropic's marks, by the alphabet as it sends them", _entry(capabilities={"effort": {
        w: {"supported": True} for w in ("high", "low", "max", "medium", "xhigh")}}),
     True, ("low", "medium", "high", "xhigh", "max"), ""),
    ("Anthropic: no effort", _entry(capabilities={"effort": {"supported": False}}), True, (), ""),
    ("the first shape wins", _entry(reasoning={"supported_efforts": ["low"]}, effort={"supported_levels": ["max"]}),
     True, ("low",), ""),
    ("a malformed first shape, a good second", _entry(reasoning={"supported_efforts": "low"},
                                                      effort={"supported_levels": ["max"]}), True, ("max",), ""),
    ("a level that can't go on a command line", _entry(reasoning={"supported_efforts": ["low", "very high; rm"]}),
     False, (), ""),
    ("an odd default left out", _entry(reasoning={"supported_efforts": ["low"], "default_effort": 3}),
     True, ("low",), ""),
    ("only 'it can reason'", _entry(reasoning=True, supports_reasoning=True), False, (), ""),
    ("the model not listed", {"data": [{"id": "glm-x-2", "reasoning": {"supported_efforts": ["low"]}}]}, False, (), ""),
    ("another spelling", {"data": [{"id": "GLM-X", "reasoning": {"supported_efforts": ["low"]}}]}, False, (), ""),
    ("no list", {"models": []}, False, (), ""),
    ("not an object", ["glm-x"], False, (), ""),
])
def test_the_effort_levels_come_from_the_model_list_shapes_services_publish(case, body, known, words, default):
    assert custom_model.parse_levels(body, "glm-x") == custom.Levels(known, words, default), case


class _Service(http.server.BaseHTTPRequestHandler):
    """A local stand-in for a service: what it got, and the answer its server's `answer` gives."""
    def do_GET(self):  # noqa: N802
        self.server.got.append((self.path, self.headers.get("Authorization")))
        self.reply()

    def do_POST(self):  # noqa: N802
        self.sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.got.append((self.path, self.headers.get("Authorization"), self.sent))
        self.reply()

    def reply(self):
        status, headers, body = self.server.answer(self)
        if status is None:
            time.sleep(3)
            return
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def served():
    """Local servers on 127.0.0.1, each started with its answer; all stopped after."""
    started = []

    def start(answer):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Service)
        server.got, server.answer, server.daemon_threads = [], answer, True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return server

    yield start
    for server in started:
        server.shutdown()
        server.server_close()


LISTED = json.dumps(_entry(reasoning={"supported_efforts": ["low", "high"], "default_effort": "high"})).encode()


def test_the_levels_are_read_from_the_service_own_address_with_its_key(served, monkeypatch):
    """The list beside where the tool sends its requests, with the same key; a refusal, a redirect, a timeout or a
    body that isn't JSON leave the levels unknown, and a redirect never takes the key to another host."""
    other = served(lambda h: (200, {}, LISTED))
    service = served(lambda h: {"/v1/models": (200, {}, LISTED), "/anthropic/v1/models?limit=1000": (200, {}, LISTED),
                                "/deep/models": (200, {}, b"[" * 200000 + b"]" * 200000),
                                "/refused/models": (401, {}, b"{}"), "/garbage/models": (200, {}, b"<html>"),
                                "/slow/models": (None, {}, b""), "/busy/models": (503, {}, b"{}"), "/broken/models": (500, {}, b"{}"),
                                "/moved/models": (302, {"Location": f"http://localhost:{other.server_port}/v1/models"},
                                                  b"")}[h.path])
    base = f"http://127.0.0.1:{service.server_port}"
    responses, anthropic = replace(A, url=f"{base}/v1"), replace(B, url=f"{base}/anthropic", model="glm-x")
    want = custom.Levels(True, ("low", "high"), "high")
    assert custom.levels(responses, KEY_A) == want
    assert custom.levels(anthropic, KEY_B) == want
    assert custom.levels(replace(responses, key=False), "") == want
    assert service.got[:3] == [("/v1/models", f"Bearer {KEY_A}"),
                               ("/anthropic/v1/models?limit=1000", f"Bearer {KEY_B}"),  # Anthropic's pages: its most
                               ("/v1/models", None)]
    monkeypatch.setattr(custom_model, "LOOKUP", 1)
    for path in ("refused", "garbage", "deep", "slow", "moved", "busy", "broken"):
        assert custom.levels(replace(responses, url=f"{base}/{path}"), KEY_A) == custom.Levels(
            failed=path in ("slow", "busy", "broken")), path
    assert custom.levels(replace(responses, url="http://127.0.0.1:1/v1"), KEY_A) == custom.Levels(failed=True)  # nothing there
    assert other.got == []  # the redirect was never followed


@pytest.mark.parametrize("case,entry,takes,at", [
    # takes: the longest conversation the service takes beside the room it keeps for the answer
    ("OpenRouter's, the reported model", {"context_length": 1_048_576, "top_provider": {
        "context_length": 1_048_576, "max_completion_tokens": 943_718}}, 1_048_576 - 131_072, 400_000),
    ("DeepSeek's own, at its highest effort", {"context_window": 1_048_576, "max_output_tokens": 393_216},
     1_048_576 - 131_072, 400_000),
    ("answers up to 65,536 tokens", {"context_length": 262_144, "max_output_tokens": 65_536}, 262_144 - 65_536, 164_608),
    ("answers as long as the window", {"context_length": 262_144, "max_output_length": 262_144}, 262_144 - 131_072, 99_072),
    ("GLM-5.1's default of 65,536", {"context_length": 202_752, "max_completion_tokens": 131_072}, 202_752 - 65_536, 69_376),
    ("vLLM's, no answer length", {"max_model_len": 131_072}, 65_536, 50_000),
    ("the provider behind it takes less", {"context_length": 1_048_576, "top_provider": {"context_length": 262_144}},
     262_144 - 131_072, 99_072),
    ("no size", {"max_output_tokens": 65_536}, 262_144 - 131_072, 99_072),
    ("sizes harmonify can't read", {"context_length": "1M", "context_window": 128, "context_size": None, "top_provider": []},
     262_144 - 131_072, 99_072),
    ("too small to migrate with", {"context_length": 65_536}, 65_536, 50_000),
])
def test_a_session_is_shortened_before_the_service_refuses_it(case, entry, takes, at):
    limits = custom_model.parse_limits(_entry(**entry), "glm-x")
    assert limits.compact_at() == at < takes
    assert custom_model.parse_limits(_entry(**entry), "glm-y") == custom_model.Limits()  # never another model's


def test_a_migrations_sessions_learn_the_models_size_from_the_services_list(served, tmp_path, monkeypatch, standin):  # noqa: F811
    """Read before the first session, once per command, and again while the service doesn't answer."""
    status = [503]
    entry = json.dumps(_entry(context_length=262_144, max_output_tokens=65_536)).encode()
    service = served(lambda h: (status[0], {}, entry))
    base, m = f"http://127.0.0.1:{service.server_port}", migration(tmp_path)
    codex_on, claude_on = replace(A, url=f"{base}/v1", key=False), replace(B, url=base, model="glm-x", key=False)
    doctor(standin, provider=custom.PROVIDER)

    def compacts_at():
        b = custom.CustomCodex(codex_on)
        b.prepare_round(m)
        return _table(b.command(m, codex_on.model, ""), "model_auto_compact_token_limit")

    assert compacts_at() == 99_072  # no answer: as for a list without a size
    status[0] = 200
    assert compacts_at() == compacts_at() == 164_608
    assert [path for path, _ in service.got] == ["/v1/models", "/v1/models"]
    # Claude Code knows its own answers' length: it gets the size with a little off, 400,000 at the most to compact in
    b = custom.CustomClaude(claude_on)
    names = ("CLAUDE_CODE_MAX_CONTEXT_TOKENS", "CLAUDE_CODE_AUTO_COMPACT_WINDOW")
    assert [b.env(None).get(n) for n in names] == [None, None]  # the setup test asks for no list
    for size, want in ((262_144, ["254144", "254144"]), (1_048_576, ["1040576", "400000"]), (100_000, ["92000", "92000"]),
                       (99_999, [None, "400000"])):  # too small: Claude Code would give up, whatever the service takes
        custom_model._LIMITS.clear()
        entry = json.dumps(_entry(context_length=size)).encode()
        assert [b.env(m).get(n) for n in names] == want
    custom_model._LIMITS.clear()
    status[0] = 404
    assert [b.env(m).get(n) for n in names] == [None, "400000"]


def _level(sent):
    return (sent.get("reasoning") or sent.get("output_config") or {}).get("effort", "")


@pytest.mark.parametrize("case,service,answers,want", [
    # answers: what the service reports for each level sent ("": none sent); a number is an HTTP refusal
    ("one level mapped to another", A, {"": "max", "low": "low", "medium": "low", "high": "high", "max": "max"},
     custom.Levels(True, ("low", "high", "max"), "max", True)),
    ("levels refused", A, {"": "medium", "low": "low", "medium": "medium", "max": 400},
     custom.Levels(True, ("low", "medium"), "medium", True)),
    ("only the default reported", A, {"": "high"}, custom.Levels(True, (), "high", True)),
    ("200 to everything, no effort reported", A, {}, custom.Levels()),
    ("repeats the levels it knows, names none when none is sent", A, {
        w: w for w in ("minimal", "low", "medium", "high", "xhigh", "max")} | {custom_model.MADE_UP: 422}, custom.Levels()),
    ("Claude Code's words, no effort reported", B, {}, custom.Levels()),
    ("Claude Code's words, repeated", B, {w: w for w in custom.CLAUDE_EFFORTS} | {custom_model.MADE_UP: 422}, custom.Levels()),
    ("Claude Code's words, the service's own default", B, {"": "max", "minimal": "minimal", "low": "low", "high": "high"},
     custom.Levels(True, ("low", "high"), "max", True)),
    ("Claude Code's high mapped to another", B, {"": "max", "low": "low", "high": "max", "max": "max"},
     custom.Levels(True, ("low", "max"), "max", True)),
    ("one of Claude Code's words refused", B, {"": "max", "high": 400, "low": "low"},
     custom.Levels(True, ("low",), "max", True)),
    ("the key refused: nothing more asked", A, {"": 401, "low": "low"}, custom.Levels(failed=True)),
    ("one level never answered", A, {"": "low", "low": "low", "high": 403},
     custom.Levels(True, ("low",), "low", True, True)),
    ("may only repeat the request: that never answered", A, {
        w: w for w in ("low", "high")} | {"": "high", custom_model.MADE_UP: 403}, custom.Levels(failed=True)),
    ("only repeats the request, its default filled in", A, {"": "medium"} | {
        w: w for w in ("minimal", "low", "medium", "high", "xhigh", "max", custom_model.MADE_UP)},
     custom.Levels()),
])
def test_a_level_counts_only_when_the_service_reports_that_same_level_back(served, case, service, answers, want):
    def answer(h):
        said = answers.get(_level(h.sent), "")
        if isinstance(said, int):
            return said, {}, b"{}"
        field = "reasoning" if service.format == "responses" else "output_config"
        return 200, {}, json.dumps({"id": "r", field: {"effort": said or None}}).encode()

    server = served(answer)
    at = replace(service, url=f"http://127.0.0.1:{server.server_port}/v1", model="glm-x")
    assert custom.probe(at, KEY_A) == want, case
    asked = [_level(sent) for _, _, sent in server.got]
    if answers.get("", 401) == 401:  # refused, or no level named: nothing more to learn
        assert asked == [""]
    elif custom_model.MADE_UP in answers:
        assert asked == ["", custom_model.MADE_UP]
    else:
        assert asked[:2] == ["", custom_model.MADE_UP] and sorted(asked[2:]) == sorted(custom_model.PROBED[service.format])
    for path, key, sent in server.got:  # the tool's own endpoint, the key, and nothing of a project
        assert (path, key) == ("/v1/responses" if service.format == "responses" else "/v1/v1/messages", f"Bearer {KEY_A}")
        assert sent.pop("input", None) == "hi" or sent.pop("messages") == [{"role": "user", "content": "hi"}]
        assert set(sent) <= {"model", "max_output_tokens", "max_tokens", "store", "reasoning", "output_config"}


def test_a_busy_service_is_asked_again_and_a_redirect_never_gets_the_key(served, monkeypatch):
    busy, other = [], served(lambda h: (200, {}, b'{"reasoning": {"effort": "low"}}'))

    def answer(h):
        if h.path.startswith("/moved"):
            return 302, {"Location": f"http://localhost:{other.server_port}/responses"}, b""
        if (level := _level(h.sent)) == "low" and not busy:
            busy.append(1)
            return 429, {}, b""
        return 200, {}, json.dumps({"reasoning": {"effort": level if level == "low" else "max"}}).encode()

    server = served(answer)
    base = replace(A, url=f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(custom_model, "BUSY_PAUSES", (0, 0))
    assert custom.probe(base, KEY_A) == custom.Levels(True, ("low", "max"), "max", True)
    assert custom.reported(base, KEY_A, "medium") == "max"  # asked for one level, given another
    assert custom.probe(replace(base, url=base.url + "/moved"), KEY_A) == custom.Levels(failed=True) and other.got == []
    server.got.clear()
    for service in (base, replace(B, url=base.url)):  # none chosen: none sent, for Claude Code's format too
        custom.reported(service, KEY_A, "")
    assert [_level(sent) for _, _, sent in server.got] == ["", ""]


@pytest.mark.parametrize("listed,asked,kept", [
    (custom.Levels(failed=True), custom.Levels(), True),  # the list didn't answer: it may still have the level
    (custom.Levels(), custom.Levels(), False),
    (custom.Levels(failed=True), custom.Levels(True, ("low",), "low", True), False),
])
def test_a_list_that_did_not_answer_never_drops_the_saved_level_unsaid(monkeypatch, listed, asked, kept):
    monkeypatch.setattr(custom, "levels", lambda s, key: listed)
    monkeypatch.setattr(custom, "probe", lambda s, key: asked)
    found = custom_flow._levels(A, KEY_A)
    assert found == (replace(asked, failed=True) if kept else asked)
    if not asked.words:
        assert custom_flow._effort(A, found, "high") == ("high" if kept else "")


def test_a_retry_after_a_failed_test_looks_up_the_levels_again(tmp_path, monkeypatch):
    """The list didn't answer and the test failed: on the retry the list answers, and another of its levels can be
    chosen."""
    custom.save(A, KEY_A, "high")
    consent.record(f"custom:{A.host}", "consent")
    lists, tried, tests = [custom.Levels(failed=True), LEVELS], [custom.Tried("down"), custom.Tried()], []
    _terminal(monkeypatch, tmp_path, [t("setup.ai.retry"), "low"], True)
    monkeypatch.setattr(custom.CustomCodex, "try_out", lambda self, effort: tests.append(effort) or tried.pop(0))
    monkeypatch.setattr(custom, "levels", lambda s, key: lists.pop(0))
    monkeypatch.setattr(custom, "probe", lambda s, key: custom.Levels())
    monkeypatch.setattr(custom, "reported", lambda s, key, effort: effort)
    assert custom_flow.run_effort() and tests == ["high", "low"] and lists == []
    assert custom.saved_effort() == "low" and custom.saved().reported == "low"


@pytest.mark.parametrize("listed,asked,was,said,saved", [
    # only the default was found
    (custom.Levels(failed=True), custom.Levels(True, (), "max", True), "", ("not_found", {}), ("", "max")),
    # no answer at all: the kept level keeps what the service reported for it
    (custom.Levels(failed=True), custom.Levels(failed=True), "medium",
     ("kept", {"effort": "medium"}), ("medium", "low")),
    # answered, but with no level to choose: the saved one goes
    (custom.Levels(), custom.Levels(True, (), "max", True), "medium",
     ("not_found", {}), ("", "max")),
])
def test_without_a_level_to_choose_the_line_names_the_effort_used(tmp_path, monkeypatch, listed, asked, was, said, saved):
    custom.save(replace(A, reported="low" if was else ""), KEY_A, was)
    consent.record(f"custom:{A.host}", "consent")
    monkeypatch.setattr(custom, "levels", lambda s, key: listed)
    monkeypatch.setattr(custom, "probe", lambda s, key: asked)
    monkeypatch.setattr(custom.CustomCodex, "try_out", lambda self, effort: custom.Tried())
    for run, picks in [(custom_flow.run_effort, []), (custom_flow.run, [t("config.value.responses"), t("custom.key.keep")])]:
        custom.save(replace(A, reported="low" if was else ""), KEY_A, was)
        notes = _terminal(monkeypatch, tmp_path, picks, False)
        monkeypatch.setattr(terminal, "text", lambda *a, default="", **kw: default)
        assert run()
        assert t(f"custom.effort.{said[0]}", host=A.host, model=A.model, **said[1]) in notes
        assert (custom.saved_effort(), custom.saved().reported) == saved


@pytest.mark.parametrize("service", [A, B])
def test_the_default_shows_the_level_the_list_gives_when_the_answers_name_none(tmp_path, monkeypatch, service):
    custom.save(service, KEY_A)
    consent.record(f"custom:{service.host}", "consent")
    _terminal(monkeypatch, tmp_path, [t("custom.effort.default.now", now="max")])
    monkeypatch.setattr(custom, "levels", lambda s, key: LEVELS)
    monkeypatch.setattr(custom, "reported", lambda s, key, effort: "")
    for tool in (custom.CustomCodex, custom.CustomClaude):
        monkeypatch.setattr(tool, "try_out", lambda self, effort: custom.Tried())
    assert custom_flow.run_effort()
    assert (custom.saved_effort(), custom.saved().reported) == ("", "max")


def test_the_default_after_a_refused_kept_level_never_takes_over_its_reported_level(tmp_path, monkeypatch):
    custom.save(replace(A, reported="low"), KEY_A, "medium")
    consent.record(f"custom:{A.host}", "consent")
    _terminal(monkeypatch, tmp_path, [t("custom.effort.use_default")], False)
    monkeypatch.setattr(custom, "levels", lambda s, key: custom.Levels(failed=True))
    monkeypatch.setattr(custom, "probe", lambda s, key: custom.Levels(failed=True))
    monkeypatch.setattr(custom.CustomCodex, "try_out",
                        lambda self, effort: custom.Tried("refused", rejected=True) if effort else custom.Tried())
    assert custom_flow.run_effort()
    assert (custom.saved_effort(), custom.saved().reported) == ("", "")


def test_the_level_the_service_reported_stays_with_the_level_it_was_reported_for():
    custom.save(replace(A, reported="low"), KEY_A, "medium")
    s = custom.saved()
    assert s.reported == "low" and custom.of_run({"model": s.model, "custom": s.record()}).reported == "low"
    config.reset("custom_effort")
    assert custom.saved().reported == ""  # said of medium, not of the default


def test_ctrl_c_ends_the_asking_at_once_and_sends_no_more(monkeypatch):
    asked = []

    def ask(service, key, effort):
        asked.append(effort)
        if effort not in ("", custom_model.MADE_UP):
            time.sleep(1)
        return 200, "max"

    def interrupted(self, *a):
        time.sleep(0.2)
        raise KeyboardInterrupt

    monkeypatch.setattr(custom_model, "_ask", ask)
    monkeypatch.setattr(threading.Thread, "join", interrupted)
    start = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        custom.probe(A, KEY_A)
    assert time.monotonic() - start < 0.9
    time.sleep(1.2)
    assert len(asked) == 5  # the default, the made-up one and the three under way


YES, NO, STOP = "consent.agree", "term.no", "custom.test.stop"


ENTER = None  # an answer that takes what the question offers first


def _terminal(monkeypatch, tmp_path, picks, found=True):
    """Questions answered in turn: each menu by the next of `picks` (an option's text). Returns the notes shown."""
    picks, notes = iter(picks), []

    def menu(title, options, **kw):
        pick = next(picks)
        assert t("custom.effort.other") not in options or found, "another level offered, but none found"
        return kw.get("default", 0) if pick is ENTER else list(options).index(pick)

    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "menu", menu)
    monkeypatch.setattr(terminal, "note", lambda line, **kw: notes.append(line))
    monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: tmp_path / "claude")
    monkeypatch.setattr(custom.CustomCodex, "program", lambda self: tmp_path / "codex")
    return notes


@pytest.mark.parametrize("case,before,consents,tried,confirms,saves", [
    ("consent declined", None, NO, None, None, False),
    ("test failed, stopped", A, YES, custom.Tried("the key was refused"), None, False),
    ("misread, not accepted", None, YES, custom.Tried(images=False), False, False),
    ("misread, accepted", None, YES, custom.Tried(images=False), True, True),
    ("passed", None, YES, custom.Tried(), None, True),
    ("passed, replacing another whose levels it can't tell now", A, YES, custom.Tried(), None, True),
    ("passed, the password store refuses the key", A, YES, custom.Tried(), None, False),
])
def test_setup_saves_a_service_only_once_its_test_passed(tmp_path, monkeypatch, case, before, consents, tried,
                                                         confirms, saves):
    """Nothing reaches the host before its consent, and nothing is saved before the test passed: a change that
    fails leaves the service that worked, with its key."""
    if before:
        custom.save(replace(before, reported="max"), KEY_A, "low")
    settings = config.config_dir() / "config.json"
    was = settings.read_text(encoding="utf-8") if before else None
    picks = {t(f"config.value.{B.format}"), t("custom.key.enter"), t(consents), t(STOP), t("custom.effort.default")}
    typed, tests, looked = iter([B.url, B.model]), [], []

    def confirm(question, **kw):
        assert confirms is not None, f"asked unexpectedly: {question}"
        return confirms

    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **kw: next(
        i for i, option in enumerate(options) if option in picks))
    monkeypatch.setattr(terminal, "text", lambda *a, **kw: next(typed))
    monkeypatch.setattr(terminal, "secret", lambda *a, **kw: KEY_B)
    monkeypatch.setattr(terminal, "confirm", confirm)
    monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: tmp_path / "claude")
    monkeypatch.setattr(custom.CustomClaude, "try_out", lambda self, effort: tests.append(self.service.host) or tried)
    monkeypatch.setattr(custom, "levels", lambda service, key: looked.append(service.host) or custom.Levels())
    monkeypatch.setattr(custom, "probe", lambda service, key: looked.append(service.host) or custom.Levels(
        failed="replacing" in case))
    monkeypatch.setattr(custom, "reported", lambda service, key, effort: "")

    if "refuses" in case:
        def refused(name, value):
            raise secret_store.SecretStoreError("cancelled")
        monkeypatch.setattr(secret_store, "put", refused)
    monkeypatch.setattr(backend, "_LIVE", {})
    custom.backend().live()  # as setup and doctor look at each AI first, in the same command
    assert custom_flow.run() is saves, case
    assert tests == looked[1:] == looked[:1] == ([] if tried is None else ["b.example.com"])  # never before the consent for that host
    assert consent.given("custom:b.example.com", "consent") is (consents == YES)
    now = custom.saved()
    if saves:
        assert (now.url, now.format, now.model, now.images) == (B.url, B.format, B.model, confirms is None)
        assert custom.key_of(now) == KEY_B
        assert now.reported == ""
        assert t("ai.how.custom", model=B.model, host=B.host) in consent.text(f"custom:{B.host}", "ack")
        assert custom.saved_effort() == ""  # another service: the level chosen for the one before isn't carried over
    elif before:
        assert settings.read_text(encoding="utf-8") == was
        assert (now.url, now.model) == (A.url, A.model) and custom.key_of(now) == KEY_A
    else:
        assert not now.ready and not now.key
    if settings.exists():  # the key: in the password store alone
        assert not {KEY_A, KEY_B} & set(re.findall(r"sk-[\w-]+", settings.read_text(encoding="utf-8")))


def test_a_service_is_never_saved_under_a_migration_that_started_meanwhile(tmp_path, monkeypatch):
    """A migration that starts while the questions are open reads the one stored key at its next session: the save
    is refused, and the service and key it started with stay."""
    import contextlib

    from harmonify.migration import index

    custom.save(A, KEY_A)
    picks = {t(f"config.value.{B.format}"), t("custom.key.enter"), t(YES), t("custom.effort.default")}
    typed = iter([B.url, B.model])
    with contextlib.ExitStack() as running:
        def try_out(self, effort):
            running.enter_context(index.shared("migrate X"))  # a migration took the one-command lock just now
            return custom.Tried()

        monkeypatch.setattr(terminal, "is_interactive", lambda: True)
        monkeypatch.setattr(terminal, "menu", lambda title, options, **kw: next(
            i for i, option in enumerate(options) if option in picks))
        monkeypatch.setattr(terminal, "text", lambda *a, **kw: next(typed))
        monkeypatch.setattr(terminal, "secret", lambda *a, **kw: KEY_B)
        monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: tmp_path / "claude")
        monkeypatch.setattr(custom.CustomClaude, "try_out", try_out)
        monkeypatch.setattr(custom, "levels", lambda service, key: custom.Levels())
        monkeypatch.setattr(custom, "probe", lambda service, key: custom.Levels())
        monkeypatch.setattr(custom, "reported", lambda service, key, effort: "")
        with pytest.raises(config.ConfigError):
            custom_flow.run()
    now = custom.saved()
    assert (now.url, now.model) == (A.url, A.model) and custom.key_of(now) == KEY_A


def test_a_continue_after_an_unknown_model_runs_every_session_on_the_model_put_right(tmp_path, monkeypatch):
    """After a run that ended because the service didn't know the model, the continued run's sessions use the
    settings' model in every place the tool names one, never the retired name again."""
    from harmonify.migration import agent_loop, layout, records, rules

    custom.save(replace(B, model="model-new"), KEY_B, "max")
    m = layout.Migration(tmp_path / "Saved_20261101-100000")
    m.records.mkdir(parents=True)
    m.work.mkdir()
    record = {"format": layout.FORMAT, "id": "x" * 32, "app": "Saved"} | _run(replace(B, model="model-retired"))
    record["run"]["effort"] = "low"  # chosen for the retired model
    layout.write_record(m, record)
    records.append(m, "run-end", sync=True, reason="model-unavailable", n=1)
    monkeypatch.setattr(agent_loop, "_sweep_left", lambda m: None)
    got = []
    monkeypatch.setattr(agent_loop, "_run", lambda m, model, *a, backend, effort, **kw: got.append(
        (model, backend, effort)) or ("paused", ""))
    agent_loop.run(m, record, None, "", prepare=lambda: rules.reconcile(m, layout.open(m.folder)[1],
                                                                         rules.current("custom")))
    [(model, b, effort)] = got
    named = {v for k, v in b.login_env(None).items() if "MODEL" in k}
    assert model == "model-new" and named == {"model-new"}
    assert effort == "max"  # the level tested with the new model, not the old one's


LEVELS = custom.Levels(True, ("low", "high", "max"), "max")
FOUND = replace(LEVELS, probed=True)  # not listed: found by asking for each


@pytest.mark.parametrize("case,service,levels,picks,rejects,saved", [
    ("a listed level", A, LEVELS, ["high"], (), "high"),
    ("the service default", A, LEVELS, [t("custom.effort.default.now", now="max")], (), ""),
    ("refused, then another", A, LEVELS, ["high", t("custom.effort.other"), "max"], ("high",), "max"),
    ("refused, then the default", A, LEVELS, ["high", t("custom.effort.use_default")], ("high",), ""),
    ("refused, then cancelled", A, LEVELS, ["high", t("custom.effort.cancel")], ("high",), None),
    ("not listed: found by asking", A, FOUND, ["high"], (), "high"),
    ("not listed, the default", A, FOUND, [t("custom.effort.default.now", now="max")], (), ""),
    ("no answer: the saved level kept, said", A, custom.Levels(failed=True), [], (), "low"),
    ("no answer, the kept level refused: only the default or cancel, said", A, custom.Levels(failed=True),
     [t("custom.effort.cancel")], ("low",), None),
    ("some answers missing", A, replace(FOUND, words=("low",), failed=True), ["low"], (), "low"),
    ("nothing found: no question, said", A, custom.Levels(), [], (), ""),
    ("nothing found for Claude Code: no question, said", B, custom.Levels(), [], (), ""),
    ("listed: only what Claude Code can send", B, custom.Levels(True, ("minimal", "max")), ["max"], (), "max"),
    ("the model takes none: no question", A, custom.Levels(True), [], (), ""),
    ("listed: Enter keeps the saved one", A, LEVELS, [ENTER], (), "low"),
    ("null: OpenRouter's words for Codex", A, custom_model.parse_levels(
        _entry(reasoning={"supported_efforts": None}), "glm-x"), ["minimal"], (), "minimal"),
    ("null: Claude Code's five", B, custom_model.parse_levels(
        _entry(reasoning={"supported_efforts": None}), "glm-x"), ["xhigh"], (), "xhigh"),
    ("listed, none Claude Code can send: said", B, custom.Levels(True, ("minimal",)), [], (), ""),
])
def test_custom_effort_is_saved_only_once_its_test_passed(tmp_path, monkeypatch, case, service, levels, picks,
                                                          rejects, saved):
    """`harmonify config custom_effort` asks again and tests the level without the connection questions; a refused
    level offers another, the default or cancel, and cancel keeps the working settings as they were."""
    custom.save(service, KEY_A, "low")
    consent.record(f"custom:{service.host}", "consent")
    settings = config.config_dir() / "config.json"
    was = settings.read_text(encoding="utf-8")
    tests = []

    def try_out(self, effort):
        tests.append(effort)
        return custom.Tried("refused", rejected=True) if effort in rejects else custom.Tried()

    notes = _terminal(monkeypatch, tmp_path, picks, bool(levels.words))
    monkeypatch.setattr(custom.CustomClaude, "try_out", try_out)
    monkeypatch.setattr(custom.CustomCodex, "try_out", try_out)
    monkeypatch.setattr(custom, "levels", lambda s, key: custom.Levels() if levels.probed else levels)

    def probe(s, key):
        assert levels.probed or not levels.known, "asked for each level although the service lists them"
        return levels

    monkeypatch.setattr(custom, "probe", probe)
    monkeypatch.setattr(custom, "reported", lambda s, key, effort: f"was-{effort}")
    assert custom_flow.run_effort() is (saved is not None), case
    if saved is None:
        assert settings.read_text(encoding="utf-8") == was
    else:
        assert custom.saved_effort() == saved
        assert tests[-1] == saved  # saved as it was tested
        assert custom.saved().reported == (
            (saved or "max") if levels.probed else f"was-{saved}" if levels.known else "")
    now = custom.saved()
    assert (now.url, now.format, now.model) == (service.url, service.format, service.model)
    assert custom.key_of(now) == KEY_A
    said = "kept" if levels.failed else "not_found"
    assert (t(f"custom.effort.{said}", host=service.host, effort="low") in notes) is case.endswith("said")


def test_a_migration_runs_every_stage_at_its_recorded_effort(tmp_path, monkeypatch):
    """A new migration records the saved level; a continued one keeps its own even when the setting changed since,
    and an older record without one sends none."""
    from harmonify.migration import agent_loop, layout, rules

    custom.save(A, KEY_A, "low")
    assert rules.current("custom")["effort"] == "low"
    custom.save(A, KEY_A, "max")
    m = layout.Migration(tmp_path / "Saved_20261101-100000")
    m.records.mkdir(parents=True)
    m.work.mkdir()
    for recorded, runs in [("low", "low"), ("", "")]:
        record = {"format": layout.FORMAT, "id": "x" * 32, "app": "Saved"} | _run(A)
        record["run"]["effort"] = recorded
        layout.write_record(m, record)
        monkeypatch.setattr(agent_loop, "_sweep_left", lambda m: None)
        got = []
        monkeypatch.setattr(agent_loop, "_run", lambda m, model, *a, effort, **kw: got.append(effort) or ("paused", ""))
        agent_loop.run(m, record, None, "", prepare=lambda: rules.reconcile(m, layout.open(m.folder)[1],
                                                                             rules.current("custom")))
        assert got == [runs] and agent_loop.run_settings(m)[1] == runs


def test_the_requested_level_shows_in_status_config_and_the_report_and_offers_no_higher_one(tmp_path, monkeypatch):
    """A level asked for shows as it is, with the one the service used when that was another; none, as the default,
    for both tools. Nothing is shown for a
    service not set up, and the no-progress tip never names a level the service may not have."""
    from harmonify.cli import config as config_cli
    from harmonify.cli import migrate
    from harmonify.migration import agent_loop, layout, records, rules
    from harmonify.report import facts

    for service, effort, shown in [(A, "low", "low"), (A, "", "effort default"),
                                   (B, "", "effort default"), (replace(A, reported="low"), "low", "effort low"),
                                   (replace(A, reported="low"), "medium", "effort medium (the service used low)"),
                                   (replace(A, reported="max"), "", "effort default (max)")]:
        run = _run(service)["run"] | {"effort": effort, "custom": service.record()}
        assert rules.ai_words(run).endswith(shown)
    assert config_cli._line("custom_effort").split(" = ")[1] == config_cli._line("custom_url").split(" = ")[1]
    assert config_cli._about("custom_effort") != config_cli._about("claude_effort")  # its own, no plan
    for effort, said, line in [("", "", "default"), ("", "max", "default (max)"), ("low", "low", "low (set by you)")]:
        custom.save(replace(A, reported=said), KEY_A, effort)
        assert config_cli._line("custom_effort") == f"custom_effort = {line}"
    notes = []
    with monkeypatch.context() as mp:
        mp.setattr(terminal, "note", lambda line, **kw: notes.append(line))
        config_cli._reset("custom_effort")
    assert notes[0] == "AI service effort is back to default"
    m = layout.Migration(tmp_path / "Saved_20261101-100000")
    m.records.mkdir(parents=True)
    m.work.mkdir()
    layout.write_record(m, {"format": layout.FORMAT, "id": "x" * 32, "app": "Saved", "project": str(tmp_path)}
                        | _run(B))
    for effort in ("", "low"):
        records.append(m, "run-start", ai="custom", effort=effort, model=B.model, custom={"format": B.format})
    for effort, said in (("medium", "low"), ("low", "low"), ("", "max")):
        records.append(m, "run-start", ai="custom", effort=effort, model=A.model, custom=replace(A, reported=said).record())
    assert facts.run_info(m).effort == ["default", "low", "medium (the service used low)", "default (max)"]
    record = layout.open(m.folder)[1]
    record["run"]["effort"] = "low"
    layout.write_record(m, record)
    assert agent_loop.run_settings(m)[1] == "low" and migrate._higher_effort(m) == ([], [])


def test_the_run_log_names_the_default_when_no_level_is_sent(tmp_path):
    import subprocess

    from harmonify.migration import layout, records

    from test_records import RUN, mig

    m = mig(tmp_path / "m")
    m.records.mkdir(parents=True, exist_ok=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "x" * 32, "app": "Saved"} | _run(replace(A, key=False)))
    layout.write_record(m, (r := layout.open(m.folder)[1]) | {"run": r["run"] | {
        "custom": replace(A, key=False, reported="max").record()}})
    logged = RUN.replace("    agent_loop._run(m,", "    from harmonify.migration import log\n    with log.opened(m): agent_loop._run(m,")
    assert logged != RUN
    subprocess.run([sys.executable, "-c", logged, str(m.folder), "error"], capture_output=True, timeout=60)
    assert records.read(m)[0]["effort"] == ""
    log = "".join(p.read_text(encoding="utf-8") for p in m.logs.glob("*.log"))
    assert "effort none sent (the service reported max at setup)," in log and "effort ," not in log
