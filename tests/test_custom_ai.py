"""Your own AI service: the address rules, the key kept for its one host and for the AI tool's own process, the
setup test's judgment, and a setup flow that saves nothing before the test passed."""

import json
import re
import sys
import tomllib
from dataclasses import replace

import pytest

from harmonify import config, consent, masking, terminal
from harmonify.ai import backend, claude_code, custom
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
    secret_store.put(custom.SECRET, f"{B.host}\n{KEY_B}")
    with pytest.raises(config.ConfigError):
        custom.key_of(backend.of(_run(A)).service)
    # a run that started without a key gets the one entered for its host since (what a refused key's pause asks for)
    secret_store.put(custom.SECRET, f"{A.host}\n{KEY_A}")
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
    assert "model_reasoning_effort" not in " ".join(argv)  # no effort word of OpenAI's goes to another service
    assert not names & set(_table(argv, "shell_environment_policy.include_only"))  # the commands' own environment
    assert not names & set(_table(argv, "shell_environment_policy.set") or {})
    assert env.get("CODEX_HOME") not in (None, "", str(tmp_path / "codex-home"))  # never the customer's own sign-in
    # a service without a key (a local server): Codex is told of no key variable, and gets none
    custom.save(replace(A, key=False), "")
    b = backend.get("custom")
    b.prepare_round(m)
    assert "env_key" not in _table(b.command(m, A.model, ""), f"model_providers.{custom.PROVIDER}")
    assert backend.CUSTOM_KEY_VAR not in b.env(m)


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
    assert "--effort" not in b.command(m, B.model, "medium")  # nor Anthropic's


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


YES, NO, STOP = "consent.agree", "term.no", "custom.test.stop"


@pytest.mark.parametrize("case,before,consents,tried,confirms,saves", [
    ("consent declined", None, NO, None, None, False),
    ("test failed, stopped", A, YES, custom.Tried("the key was refused"), None, False),
    ("misread, not accepted", None, YES, custom.Tried(images=False), False, False),
    ("misread, accepted", None, YES, custom.Tried(images=False), True, True),
    ("passed", None, YES, custom.Tried(), None, True),
    ("passed, replacing another", A, YES, custom.Tried(), None, True),
    ("passed, the password store refuses the key", A, YES, custom.Tried(), None, False),
])
def test_setup_saves_a_service_only_once_its_test_passed(tmp_path, monkeypatch, case, before, consents, tried,
                                                         confirms, saves):
    """Nothing reaches the host before its consent, and nothing is saved before the test passed: a change that
    fails leaves the service that worked, with its key."""
    if before:
        custom.save(before, KEY_A)
    settings = config.config_dir() / "config.json"
    was = settings.read_text(encoding="utf-8") if before else None
    picks = {t(f"config.value.{B.format}"), t("custom.key.enter"), t(consents), t(STOP)}
    typed, tests = iter([B.url, B.model]), []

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
    monkeypatch.setattr(custom.CustomClaude, "try_out", lambda self: tests.append(self.service.host) or tried)

    if "refuses" in case:
        def refused(name, value):
            raise secret_store.SecretStoreError("cancelled")
        monkeypatch.setattr(secret_store, "put", refused)
    assert custom_flow.run() is saves, case
    assert tests == ([] if tried is None else ["b.example.com"])  # never before the consent for that host
    assert consent.given("custom:b.example.com", "consent") is (consents == YES)
    now = custom.saved()
    if saves:
        assert (now.url, now.format, now.model, now.images) == (B.url, B.format, B.model, confirms is None)
        assert custom.key_of(now) == KEY_B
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
    picks = {t(f"config.value.{B.format}"), t("custom.key.enter"), t(YES)}
    typed = iter([B.url, B.model])
    with contextlib.ExitStack() as running:
        def try_out(self):
            running.enter_context(index.shared("migrate X"))  # a migration took the one-command lock just now
            return custom.Tried()

        monkeypatch.setattr(terminal, "is_interactive", lambda: True)
        monkeypatch.setattr(terminal, "menu", lambda title, options, **kw: next(
            i for i, option in enumerate(options) if option in picks))
        monkeypatch.setattr(terminal, "text", lambda *a, **kw: next(typed))
        monkeypatch.setattr(terminal, "secret", lambda *a, **kw: KEY_B)
        monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: tmp_path / "claude")
        monkeypatch.setattr(custom.CustomClaude, "try_out", try_out)
        with pytest.raises(config.ConfigError):
            custom_flow.run()
    now = custom.saved()
    assert (now.url, now.model) == (A.url, A.model) and custom.key_of(now) == KEY_A


def test_a_continue_after_an_unknown_model_runs_every_session_on_the_model_put_right(tmp_path, monkeypatch):
    """After a run that ended because the service didn't know the model, the continued run's sessions use the
    settings' model in every place the tool names one, never the retired name again."""
    from harmonify.migration import agent_loop, layout, records, rules

    custom.save(replace(B, model="model-new"), KEY_B)
    m = layout.Migration(tmp_path / "Saved_20261101-100000")
    m.records.mkdir(parents=True)
    m.work.mkdir()
    record = {"format": layout.FORMAT, "id": "x" * 32, "app": "Saved"} | _run(replace(B, model="model-retired"))
    layout.write_record(m, record)
    records.append(m, "run-end", sync=True, reason="model-unavailable", n=1)
    monkeypatch.setattr(agent_loop, "_sweep_left", lambda m: None)
    got = []
    monkeypatch.setattr(agent_loop, "_run", lambda m, model, *a, backend, **kw: got.append((model, backend)) or ("paused", ""))
    agent_loop.run(m, record, None, "", prepare=lambda: rules.reconcile(m, layout.open(m.folder)[1], {}))
    [(model, b)] = got
    named = {v for k, v in b.login_env(None).items() if "MODEL" in k}
    assert model == "model-new" and named == {"model-new"}
