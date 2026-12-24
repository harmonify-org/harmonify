import json
import os
import re
import stat
import subprocess
import sys
import tomllib
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from harmonify import config, masking
from harmonify.ai import backend, codex
from harmonify.ai.backend import Block, Ended, Retry, ToolUse
from harmonify.ai.codex import errors, server
from harmonify.messages import t
from harmonify.migration import agent_loop, endings, layout
from harmonify.system import host, macprefs, network, secret_store
from harmonify.system.macprefs import forced as real_forced  # before `isolate` replaces it
from test_android_build import stand_in

REAL = Path.home() / ".local/bin/codex"  # the installed Codex, found before any test moves the home folder

# a stand-in `codex`: its version and doctor report come from files beside it (Codex's commands get only the allowed
# environment, so a test variable wouldn't reach it); it notes the doctor calls it gets
STANDIN = r'''#!{python}
import json, os, sys
here = os.path.dirname(os.path.abspath(sys.argv[0]))
def read(name, default=""):
    try:
        return open(os.path.join(here, name), encoding="utf-8").read().strip()
    except OSError:
        return default
a = sys.argv[1:]
if a == ["--version"]:
    print("codex-cli " + read("version", "0.164.0"))
elif a[:2] == ["features", "list"]:
    print("shell_tool  stable  true\ncode_mode_host  stable  true\nshiny_new  beta  true\nold_off  stable  false\nnetwork_proxy  experimental  false"
          "\ngone  removed  true\nold_dep  deprecated  false\nhooks  stable  true\nmemories  stable  false\nplugins  removed  true")
    print(read("features"))  # a test's own: fast_mode
elif a[:2] == ["mcp", "list"]:
    print(read("mcp", "[]"))
elif a[:2] == ["doctor", "--json"]:
    with open(os.path.join(here, "doctor-argv"), "a", encoding="utf-8") as f:
        f.write(json.dumps([os.getcwd(), os.environ.get("CODEX_HOME"), *a]) + "\n")
    print(read("doctor"))
    sys.exit(1)  # no credentials here: Codex's doctor exits 1 with its JSON on stdout
elif a[:2] == ["login", "status"]:
    print(read("login", "Logged in using ChatGPT"))
'''


def doctor(bin_dir, *, warning="", features="shell_tool, gone", store="File", provider="openai"):
    """The stand-in's `codex doctor --json` report, in the shape Codex 0.164.0 prints."""
    load = {"enabled feature flags": features, "model provider": provider} | ({"startup warning": warning} if warning
                                                                               else {})
    auth = {"auth storage mode": store} if store else {}
    report = {"checks": {"config.load": {"status": "warning" if warning else "ok", "details": load},
                         "auth.credentials": {"status": "fail", "details": auth}}}
    (bin_dir / "doctor").write_text(json.dumps(report), encoding="utf-8")


@pytest.fixture
def standin(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stand_in(bin_dir / "codex", STANDIN.replace("{python}", sys.executable))  # codex.bat beside it on Windows
    system = [str(Path(os.environ["SYSTEMROOT"]) / "System32")] if os.name == "nt" else ["/usr/bin", "/bin"]
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), *system]))
    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # ~/.agents and the like: never this computer's
    doctor(bin_dir)
    # These tests exercise orchestration; the containment engine has its own real and failing-control tests.
    monkeypatch.setattr(codex.sandbox, "check", lambda *a, **kw: {})
    monkeypatch.setattr(codex.sandbox, "check_tools", lambda *a, **kw: {})
    return bin_dir


def notes(bin_dir):
    return [json.loads(line) for line in (bin_dir / "doctor-argv").read_text(encoding="utf-8").splitlines()]


def migration(tmp_path):
    m = layout.Migration(tmp_path / "A_20261026-153010")
    m.work.mkdir(parents=True)
    return m


def stream(tmp_path, *events):
    p = tmp_path / "1.jsonl"
    p.write_text("".join((e if isinstance(e, str) else json.dumps(e)) + "\n" for e in events), encoding="utf-8")
    return p




def test_codex_stream_events_and_account_endings(tmp_path):
    b = codex.Codex()
    cmd = {"id": "i1", "type": "command_execution", "command": "/bin/bash -lc './hmfy build'"}
    evs = [e for line in (json.dumps({"type": "item.started", "item": cmd}),
                          json.dumps({"type": "item.completed", "item": {**cmd, "status": "completed"}}),
                          json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100,
                                                                          "cached_input_tokens": 60,
                                                                          "output_tokens": 7}}))
           for e in b.events(line)]
    assert [type(e).__name__ for e in evs] == ["ToolUse", "ToolResult", "Ended"]
    # the live screen and the log read each line through the same backend: both see each tool use
    change = json.dumps({"type": "item.completed", "item": {"id": "i2", "type": "file_change", "changes": []}})
    start = json.dumps({"type": "item.started", "item": {**cmd, "id": "i3"}})
    for line in (start, change):
        assert [isinstance(b.events(line)[0], ToolUse) for _ in range(2)] == [True, True], line
    assert isinstance(evs[0], ToolUse) and evs[0].name == "command_execution"
    assert isinstance(evs[2], Ended) and evs[2].ok and (evs[2].tokens.input, evs[2].tokens.cache_read) == (40, 60)

    # a usage limit with its reset: the round waits until then; an expired refresh token: logged out, not a crash
    limit = stream(tmp_path, {"type": "thread.started", "thread_id": "t"},
                   {"type": "turn.failed", "error": {"message": "You've hit your usage limit. Try again at 3:05 PM."}})
    end = next(e for e in codex.Codex().events(limit.read_text().splitlines()[-1]) if isinstance(e, Ended))
    ending, info = endings.classify(limit, 1, end, lambda: True, codex.Codex())
    assert ending == "usage-limit" and datetime.fromtimestamp(info["resets_at"]).strftime("%H:%M") == "15:05"
    gone = stream(tmp_path, {"type": "turn.failed", "error": {"message": "Your access token could not be refreshed "
                                                                         "because your refresh token was revoked."}})
    assert endings.classify(gone, 1, None, lambda: True, codex.Codex())[0] == "logged-out"
    retry = {"type": "error", "message": "Reconnecting... 1/5 (unexpected status 401 Unauthorized)"}
    assert codex.Codex().events(json.dumps(retry)) == [Retry(retry["message"], False, 1, 5, "401 Unauthorized", 401)]  # Codex retries it itself: never an account ending
    busy = stream(tmp_path, {"type": "turn.failed", "error": {"message": "We’re currently experiencing high demand, "
                                                                         "which may cause temporary errors."}})
    assert endings.classify(busy, 1, None, lambda: True, codex.Codex())[0] == "ai-busy"  # waited out, not a crash

    # the customer's own AI service: Codex 0.170.0's words for the service's HTTP answer name the account error
    from harmonify.ai import custom

    own = custom.CustomCodex(custom.Service("http://127.0.0.1:8080/v1", "responses", "m"))
    for said, kinds in (
            ("unexpected status 401 Unauthorized: Incorrect API key provided, url: http://x/v1/responses",
             {"logged-out", "key-refused"}),
            ("unexpected status 404 Not Found: The model `m` does not exist, url: http://x/v1/responses",
             {"model-unavailable"}),
            ("unexpected status 402 Payment Required: Insufficient balance, url: http://x/v1/responses", {"credit"}),
            ("exceeded retry limit, last status: 429 Too Many Requests", {"usage-limit"})):
        evs = own.events(json.dumps({"type": "turn.failed", "error": {"message": said}}))
        assert [e.kind for e in evs if isinstance(e, backend.AccountError)] in [[k] for k in kinds], said


def test_retry_notices_are_not_progress_but_any_other_json_line_is():
    from harmonify.ai import claude_code
    from harmonify.migration.stream import StreamLog

    def fed(backend, ev):
        log = StreamLog(backend)
        log.quiet_since = 0.0  # a sentinel: a real clock can tick too coarsely on Windows
        line = ev if isinstance(ev, str) else json.dumps(ev)
        log.feed(line)
        return log, backend.events(line)

    net = "Reconnecting... waiting for network (Connection failed: error sending request)"
    log, evs = fed(codex.Codex(), {"type": "error", "message": net})
    assert evs == [Retry(net, True, None, None, "Connection failed: error sending request")]         and log.notice_last is not None and log.notice == net and log.quiet_since == 0.0
    other = "Reconnecting... 2/5 (stream disconnected)"
    log, evs = fed(codex.Codex(), {"type": "error", "message": other})
    assert evs == [Retry(other, False, 2, 5, "stream disconnected")] and log.notice == other and log.quiet_since == 0.0
    limited = "Reconnecting... 3/5 (exceeded retry limit, last status: 429 Too Many Requests)"
    assert fed(codex.Codex(), {"type": "error", "message": limited})[1] == [Retry(limited, False, 3, 5,
                                                                                  "429 Too Many Requests", 429)]
    assert fed(codex.Codex(), {"type": "error", "message": "Reconnecting... 1/5"})[1] == [  # no error said
        Retry("Reconnecting... 1/5", False, 1, 5, "")]
    log, evs = fed(codex.Codex(), {"type": "turn.started"})
    assert evs == [Block(None)] and log.quiet_since > 0.0 and log.notice_last is None
    assert fed(codex.Codex(), "oops")[0].quiet_since == 0.0

    base = {"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 10, "retry_delay_ms": 500}
    cc = claude_code.ClaudeCode()
    for extra, want, cause in (({"error_status": None, "error": "unknown"}, True, ""),
                               ({"error_status": 529, "error": "overloaded"}, False, "529 overloaded"),
                               ({"error_status": 429, "error": "rate_limit"}, False, "429 Too Many Requests"),
                               ({"error_status": 503, "error": "x", "no_response": {"waited_ms": 1, "retry_wait_ms": 1}},
                                True, "503 Service Unavailable")):
        (ev,) = fed(cc, {**base, **extra})[1]
        assert isinstance(ev, Retry) and (ev.network, ev.attempt, ev.limit, ev.cause) == (want, 1, 10, cause), extra


def test_a_round_whose_every_tool_call_failed_with_a_codex_error_ends_the_run(monkeypatch):
    """A round whose every tool call failed with a Codex error ("code-mode host is disabled") stops the run."""
    cmd = {"id": "i1", "type": "command_execution", "command": "/bin/bash -lc './hmfy build'"}
    host_off = {"type": "item.completed", "item": {"id": "i2", "type": "error", "message":
                "code-mode host is disabled; enable the code_mode_host feature"}}
    transport = {"type": "item.completed", "item": {"id": "i0", "type": "error", "message":
                 "Falling back from WebSockets to HTTPS transport. unexpected status 401 Unauthorized"}}

    def failure(*items):
        b = codex.Codex()
        for line in [{"type": "thread.started", "thread_id": "t"}, *items, {"type": "turn.completed", "usage": {}}]:
            b.events(json.dumps(line))
        return b.round_failure()

    failed = {"type": "item.completed", "item": {**cmd, "status": "failed", "exit_code": None}}
    said = failure(transport, {"type": "item.started", "item": cmd}, failed, host_off)
    assert "code-mode host is disabled" in said and "WebSockets" not in said
    worked = {"type": "item.completed", "item": {**cmd, "id": "i3", "status": "completed", "exit_code": 0}}
    assert failure(transport, failed, worked) == "" and failure(transport) == ""
    build_failed = {"type": "item.completed", "item": {**cmd, "status": "failed", "exit_code": 1}}
    assert failure(transport, build_failed) == ""  # the command ran and failed: the agent's to fix
    mcp = {"type": "item.completed", "item": {"id": "i4", "type": "mcp_tool_call", "server": "harmonify-hulistmi",
                                              "tool": "fetch", "status": "failed", "error": "timeout"}}
    assert failure(transport, mcp) == ""  # the call's own failure, not Codex's
    # a round that ends before its thread starts is judged on its own stream, never the last round's
    b = codex.Codex()
    for line in ({"type": "thread.started", "thread_id": "t"}, failed, host_off):
        b.events(json.dumps(line))
    monkeypatch.setattr(codex.sandbox, "check_tools", lambda *a: {})
    b.current = codex.Limits([], [], {"migrate": {}}, permissions={"migrate": {"filesystem": {}, "network": {"enabled": False}}})
    b.command(layout.Migration(Path("/nowhere/A_20261026-153010")), "model", "high")
    assert b.round_failure() == ""


def test_a_requirement_fallback_ends_the_round_as_codex_check():
    """A requirement overriding a value harmonify passed stops the round; Codex's transport fallback never does."""
    b = codex.Codex()
    transport = {"type": "item.completed", "item": {"id": "i3", "type": "error", "message":
                 "Falling back from WebSockets to HTTPS transport. unexpected status 401 Unauthorized"}}
    b.events(json.dumps(transport))
    assert b.round_refusal() == ""
    b.events(json.dumps({"type": "error", "message": "approval_policy `never` is disallowed by "
                                                     "requirements; falling back to `on-request`"}))
    assert "disallowed by requirements" in b.round_refusal()
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert agent_loop._wait_session(p, SimpleNamespace(tick=lambda: False), refused=b.round_refusal) == "refused"
    finally:
        p.kill()
        p.wait()


def test_reset_time_earlier_today_is_tomorrow():
    now = datetime(2026, 10, 25, 16, 0).timestamp()
    assert datetime.fromtimestamp(errors.resets_at("try again at 3:05 PM", now)) == datetime(2026, 10, 26, 15, 5)
    assert errors.resets_at("try again later", now) is None


def test_a_refused_setting_ends_codex_config_not_a_crash(tmp_path):
    s = stream(tmp_path, "Error loading config.toml:", "/x/config.toml:1:1: unknown configuration field `bogus`",
               "  |", "1 | bogus = 1", "  | ^^^^^")
    assert agent_loop._refused_setting(s, codex.Codex()) == "bogus"
    assert agent_loop._refused_setting(stream(tmp_path, "error: something else"), codex.Codex()) == ""

def test_the_round_argv(tmp_path, standin, monkeypatch, caplog):
    """Each round's argv: Codex's native sandbox, harmonify's add-ons, DENY features off, no proxy or login value."""
    bin_dir = standin
    monkeypatch.setenv("CODEX_API_KEY", "sk-proj-mask-me-0001")  # login values: never in an argument
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp.example:3128")
    secret_store.put(network.USER, "proxy-user-1")
    secret_store.put(network.PASSWORD, "proxy-pw-2")
    config.update(lambda data: data.update(proxy_login_for="proxy.corp.example:3128"))
    network.forget()
    m, b = migration(tmp_path), codex.Codex()
    with pytest.raises(ValueError):  # no round without its add-ons
        b.command(m, "gpt-5.5", "high")
    with masking.activate(masking.Mask()):
        b.prepare_round(m)
    rnd, fix = b.command(m, "gpt-5.5", "high"), b.command(m, "gpt-5.5", "high", kind="build-fix")
    # Codex compacts at 90% of the model's own window: a fixed 128K compacted a round ~20 times
    assert not any("auto_compact" in a for a in rnd + fix)
    for argv in (rnd, fix):
        text = " ".join(argv)
        assert "-s" not in argv and 'approval_policy="never"' in argv
        assert any(a.startswith("default_permissions=") for a in argv)
        assert "--ignore-user-config" in argv and 'shell_environment_policy.inherit="all"' in argv
        assert "allow_login_shell=false" in argv  # the customer's shell startup files never run
        sets = [a for a in argv if a.startswith("shell_environment_policy.set")]
        assert len(sets) == 1 and sets[0].startswith("shell_environment_policy.set={"), sets
        assert not re.search(r"mask-me|proxy-pw|proxy-user|proxy\.corp|PROXY", text)
        assert "forced_login_method" not in text and "sandbox_mode=" not in text
        off = {argv[i + 1] for i, a in enumerate(argv) if a == "--disable"}
        # a denied one on or off by default (a removed one is gone); a new one stays as Codex sets it
        assert off == {"hooks", "memories"}
        assert 'cli_auth_credentials_store="file"' in argv
        assert "--ephemeral" not in argv  # Codex writes its rollout file: the session's token counts
        assert "service_tier" not in text  # Codex's fast tier only when gpt_fast is on (off by default)
    listed = {"shiny_new": ("beta", True), "hooks": ("stable", True), "shell_tool": ("stable", True)}
    assert codex.new_features(listed) == ["shiny_new"]  # not classified yet; it stays on
    table = tomllib.loads("v = " + next(a for a in fix if a.startswith("shell_environment_policy.set=")).partition(
        "=")[2])["v"]
    temp = ("TEMP", "TMP") if os.name == "nt" else ("TMPDIR",)  # Windows' temp variables
    assert all(table[v] == str(m.build_copy / ".harmonify/tmp") for v in temp) and "CODEX_API_KEY" not in table
    assert os.name == "nt" or not Path(table["ZDOTDIR"]).exists()  # zsh finds no .zshenv of the customer's
    assert 'web_search="disabled"' in fix and fix[fix.index("--cd") + 1] == str(m.build_copy)
    assert 'web_search="live"' in rnd and rnd[rnd.index("--cd") + 1] == str(m.work)
    cwd, home, *argv = notes(bin_dir)[-1]
    assert cwd == str(codex.check_dir()) and home == str(codex.own_home())  # the round's own home and login
    assert 'default_permissions="harmonify-migrate"' in argv and 'approval_policy="never"' in argv
    assert "allow_login_shell=false" in argv  # doctor reads the rounds' settings
    assert any(a.startswith("developer_instructions=") for a in argv) and "cli_auth_credentials_store" not in str(argv)
    (bin_dir / "features").write_text("fast_mode  stable  true")  # a Codex that has the tier: off stays off
    with masking.activate(masking.Mask()):
        b.prepare_round(m)
    assert "service_tier" not in str(b.command(m, "gpt-5.5", "high"))
    (bin_dir / "features").write_text("")
    config.set_value("gpt_fast", "on")  # the customer turned it on: every round on Codex's fast tier
    with masking.activate(masking.Mask()):
        b.prepare_round(m)
    assert "service_tier" not in str(b.command(m, "gpt-5.5", "high"))  # unless this Codex doesn't list fast_mode,
    assert config.get("gpt_fast")[0] == "off"  # which turns the saved setting off: the settings say what runs,
    assert "gpt_fast turned off" in caplog.text  # and the run's log says so
    for listed in ("fast_mode  beta  true", "fast_mode  stable  false"):  # not stable and on: still none
        config.set_value("gpt_fast", "on")
        (bin_dir / "features").write_text(listed)
        with masking.activate(masking.Mask()):
            b.prepare_round(m)
        assert "service_tier" not in str(b.command(m, "gpt-5.5", "high")), listed
    config.set_value("gpt_fast", "on")
    (bin_dir / "features").write_text("fast_mode  stable  true")
    with masking.activate(masking.Mask()):
        b.prepare_round(m)
    assert 'service_tier="fast"' in b.command(m, "gpt-5.5", "high")


def test_codexs_fast_tier_is_what_codex_itself_lists(standin, monkeypatch):
    """gpt_fast follows `codex features list`; a saved on is turned off once where Codex doesn't list it."""
    from harmonify.cli import config as config_cli

    config.set_value("gpt_fast", "on")
    assert codex.fast_supported() is False and config.get("gpt_fast")[0] == "off"  # the stand-in lists no fast_mode
    codex.fast_probe.cache_clear()
    (standin / "features").write_text("fast_mode  stable  true")
    config_cli._set("gpt_fast", "on")
    assert codex.fast_support() is True and codex.fast_supported() and config.get("gpt_fast")[0] == "on"
    codex.fast_probe.cache_clear()
    monkeypatch.setattr(type(backend.get("gpt")), "program", lambda self: None)  # no Codex
    with pytest.raises(config.ConfigError) as e:
        config_cli._set("gpt_fast", "on")
    assert e.value.key == "ai.missing" and codex.fast_supported() is False and config.get("gpt_fast")[0] == "on"


def test_a_sign_in_changed_mid_run_stops_before_the_next_round(tmp_path, standin):
    """An API key saved in Codex mid-run on a subscription stops the run before the next round could bill it."""
    m = migration(tmp_path)
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": 1, "run": {"ai": "gpt", "login": "subscription"}})
    b = codex.Codex()
    b.prepare_round(m)  # the same sign-in: the round goes on
    (standin / "login").write_text("Logged in using an API key - sk-pro***0003", encoding="utf-8")
    with pytest.raises(config.ConfigError) as e:
        b.prepare_round(m)
    assert e.value.key == "ai.login_changed"


@pytest.mark.symlinks
def test_the_checks_never_make_the_temp_folder_through_the_agents_link(tmp_path, standin):
    """The checks before a round never make the temp folder through a link the agent left at work/.harmonify."""
    m = migration(tmp_path)
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": 1, "run": {"ai": "gpt", "login": "subscription"}})
    (outside := tmp_path / "outside").mkdir()
    (m.work / ".harmonify").symlink_to(outside, target_is_directory=True)
    codex.Codex().prepare_round(m)
    assert list(outside.iterdir()) == [] and not (m.work / ".harmonify").is_symlink()
    assert (m.work / ".harmonify/tmp").is_dir()


def test_every_refusal_ends_the_run_as_codex_check():
    """Every keyed refusal an AI tool's checks raise ends the run as `codex-check`, never a crash loop."""
    from harmonify.ai import backend, claude_code

    text = "".join(Path(f.__file__).read_text(encoding="utf-8") for f in (codex, claude_code, backend))
    raised = set(re.findall(r'keyed\(\s*"([a-z_.]+)"', text)) - {
        "ai.missing", "ai.check_timeout",  # a wait
        "config.bad_choice",  # `config ai`, never a round
    }
    assert raised and raised <= set(agent_loop.CODEX_CHECK), raised - set(agent_loop.CODEX_CHECK)


def test_a_slow_codex_check_waits_like_the_network_not_a_refusal(tmp_path, standin, monkeypatch):
    """A slow `codex doctor --json` (probes take up to 15 s behind a dropping proxy) waits like the network."""
    from harmonify.migration import pause

    m = migration(tmp_path)
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": 1, "run": {"ai": "gpt", "login": "subscription"}})
    real, slow, given = codex._run, [True], []

    def run(argv, env, cwd=None, timeout=codex.TIMEOUT):
        if argv[1:3] == ["doctor", "--json"]:
            given.append(timeout)
            if slow.pop():
                raise subprocess.TimeoutExpired(argv, timeout)
        return real(argv, env, cwd, timeout)

    waits, up = [], []
    monkeypatch.setattr(codex, "_run", run)
    monkeypatch.setattr(pause, "wait", lambda m, cause, *a, **k: waits.append(cause) or slow.append(False))
    monkeypatch.setattr(network, "reachable", lambda url, *a, **k: bool(up))
    b = codex.Codex()
    agent_loop.prepare_round(m, b, None, "https://chatgpt.com", "wait:1")
    assert waits == ["network"] and given == [60, 60] and b.current is not None
    up.append(True)  # the service answers: a wait for the service, never "the internet" (its text stays true)
    slow.append(True)
    agent_loop.prepare_round(m, b, None, "https://chatgpt.com", "wait:2")
    assert waits == ["network", "ai-busy"]


def test_a_missing_agent_tool_ends_the_run_before_its_round(tmp_path, monkeypatch):
    """No `hmfy` in harmonify's commands folder (a quarantined program, a half-made update): every command of the
    round would fail as "not found", so the run ends before it, naming the repair."""
    from harmonify.system import env as system_env

    monkeypatch.setattr(system_env, "tools_dir", lambda: tmp_path)
    with pytest.raises(config.ConfigError) as e:
        agent_loop.prepare_round(migration(tmp_path), codex.Codex(), None, "https://chatgpt.com", "wait:1")
    assert e.value.key == "agent.tool_missing" and e.value.key in agent_loop.CODEX_CHECK


def test_the_refusal_table(tmp_path, standin, monkeypatch):
    """Company policy blocking harmonify's settings refuses, naming each file and setting; loosening ones only warn."""
    bin_dir = standin
    needs, warn, cant = "ai.codex_needs_unsandboxed", "warn", "ai.codex_unrecognized"
    rows = [  # layer, text, outcome
        ("requirements", 'allowed_sandbox_modes = ["read-only", "workspace-write"]\n', "ok"),
        ("requirements", 'allowed_approval_policies = ["on-request"]\n', needs),
        ("managed", 'sandbox_mode = "workspace-write"\n', "ok"),
        ("managed", 'approvals_reviewer = "auto_review"\n', needs),
        ("managed", '[apps._default]\napprovals_reviewer = "auto_review"\n', needs),
        ("requirements", 'allowed_approvals_reviewers = ["auto_review"]\n', needs),
        ("requirements", 'allowed_approval_policies = ["never", "on-request"]\n', "ok"),
        ("requirements", '[allowed_permission_profiles]\nharmonify-migrate = true\n', "ok"),
        ("requirements", 'default_permissions = ":read-only"\n[allowed_permission_profiles]\n'
                         '":read-only" = true\nharmonify-migrate = true\n', "ok"),
        ("requirements", '[allowed_permission_profiles]\nharmonify-migrate = false\n', needs),
        # what only loosens harmonify's limits is warned, and the run goes on
        ("managed", "allow_login_shell = true\n", needs),  # the customer's startup files in every command
        ("requirements", "[features]\nplugins = true\n", warn),
        ("managed", "[features]\nhooks = true\n", warn),
        ("managed", "this = is not [toml\n", "ai.codex_config_unreadable"),
        ("requirements", 'allowed_sandbox_modes = ["read-only", "danger-full-access"]\n', needs),  # no writable confined mode
        ("managed", 'cli_auth_credentials_store = "keyring"\n[features]\nshell_tool = true\n', "ok"),
    ]

    real, answered = codex._run, {}

    def run(argv, env, cwd=None, timeout=codex.TIMEOUT):
        """The stand-in answers its version, features and login the same for every row: started once. Each row's
        doctor report is read by a real start."""
        if argv[1:3] == ["doctor", "--json"]:
            return real(argv, env, cwd, timeout)
        if (key := tuple(argv)) not in answered:
            answered[key] = real(argv, env, cwd, timeout)
        return answered[key]

    monkeypatch.setattr(codex, "_run", run)

    def outcome():
        try:
            lim = codex.Codex().checks(None)
        except config.ConfigError as e:
            return e.key
        return "warn" if lim.loosened else "ok"

    for win in (False, True):
        with monkeypatch.context() as mp:
            # a stand-in ProgramData in both rounds: on Windows the first one wrote this computer's own, which a
            # test running beside this one then read
            mp.setenv("ProgramData", str(tmp_path / "programdata"))
            if win:  # Codex's module as on Windows: its layer files under the stand-in ProgramData and the home
                mp.setattr(codex, "sys", SimpleNamespace(platform="win32"))
            for layer, text, want in rows:
                path = codex.layer_paths()[layer][0]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                try:
                    assert outcome() == want, (win, layer, text)
                    assert path.read_text(encoding="utf-8") == text
                finally:
                    path.unlink()
    for report, want in (({"warning": "approval_policy `never` is disallowed by requirements"}, cant),
                         ({"features": "shell_tool, hooks"}, warn),  # turned off, still on: a company layer
                         ({"features": "unified_exec, shiny_new, old_dep, gone"}, "ok"),  # not denied: as Codex sets it
                         ({"provider": "azure"}, "ai.codex_provider"),
                         ({"store": "ephemeral"}, "ai.codex_store_ephemeral"),
                         ({"store": ""}, cant)):
        doctor(bin_dir, **report)
        assert outcome() == want, report


def test_macos_reads_codex_layers_from_an_mdm_profile(tmp_path, monkeypatch):
    """macOS: Codex layers from an MDM profile are checked as Codex reads them, refusing and loosening as files do."""
    import base64
    import getpass
    import plistlib

    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform="darwin"))
    user = codex.MAC_MANAGED / getpass.getuser() / f"{codex.MAC_DOMAIN}.plist"
    user.parent.mkdir(parents=True)

    def encoded(toml):
        return base64.b64encode(toml.encode()).decode()

    def refusal(forced):
        monkeypatch.setattr(macprefs, "forced", lambda app, keys: forced() if callable(forced) else forced)
        with pytest.raises(config.ConfigError) as e:
            codex.refuse_layers()
        return e.value

    monkeypatch.setattr(macprefs, "forced", lambda app, keys: {"config_toml_base64": encoded("allow_login_shell = false\n")})
    assert codex.refuse_layers() == []
    assert refusal({"requirements_toml_base64": encoded('allowed_sandbox_modes = ["read-only"]\n')}).key == \
        "ai.codex_needs_unsandboxed"
    for unreadable in ({"requirements_toml_base64": "not base64 TOML!"}, {"requirements_toml_base64": None}):
        e = refusal(unreadable)
        assert e.key == "ai.codex_managed_unreadable" and "requirements_toml_base64" in str(e)

    def no_answer():
        raise OSError("CoreFoundation")
    assert refusal(no_answer).key == "ai.codex_managed_unreadable"

    for path, policy in ((user, "never"), (codex.MAC_MANAGED / f"{codex.MAC_DOMAIN}.plist", "on-request")):
        path.write_bytes(plistlib.dumps({"config_toml_base64": encoded(f'approval_policy = "{policy}"\n')}))
    monkeypatch.setattr(macprefs, "forced", lambda app, keys: {"config_toml_base64": encoded('approval_policy = "never"\n')})
    assert codex.refuse_layers() == []
    assert str(user) in codex.Codex().managed()


@pytest.mark.skipif(sys.platform != "darwin", reason="CoreFoundation is macOS's")
def test_core_foundation_answers_for_a_domain_no_profile_names():
    """The real CFPreferences calls, refresh included: nothing is forced for a domain no profile names."""
    assert real_forced("dev.harmonify.no-such-domain", ("config_toml_base64",)) == {}


def test_a_loosening_codex_setting_is_warned_at_doctor_and_the_start(tmp_path, standin, monkeypatch):
    """Codex settings that loosen harmonify's limits are warned at doctor and the start, never refused."""
    from harmonify import doctor as checks

    monkeypatch.setenv("ProgramData", str(tmp_path / "programdata"))  # Windows: never this computer's own
    managed = codex.layer_paths()["managed"][0]
    managed.parent.mkdir(parents=True, exist_ok=True)
    managed.write_text("[features]\nhooks = true\n", encoding="utf-8")
    doctor(standin, features="shell_tool, hooks")
    lines = checks._codex(codex.Codex())
    what = f"{managed}: features.hooks = true"
    warning = checks.Line("warn", t("ai.codex_loosened", what=what), start=True)
    assert warning in lines and not [line for line in lines if line.mark == "fail"]
    note = checks.Line("warn", "a doctor-only note")
    monkeypatch.setattr(checks, "CHECKS", [replace(c, run=lambda: [*lines, note])
                                           for c in checks.CHECKS if c.name == "AI tool"])
    assert checks.start_checks("gpt") == [warning]  # shown at the start; nothing blocks it


def test_own_skills_on_ride_along_and_the_consent_says_so(tmp_path, standin, monkeypatch):
    """With `<ai>_own_skills on` both AIs load the customer's skills, and the consent names it, so it is asked again."""
    from harmonify import consent
    from harmonify.ai import claude_code
    from harmonify.ai.claude_code import ClaudeCode

    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tmp_path / "tools")  # named in Claude's rules only
    m = migration(tmp_path)
    (codex.own_home() / "skills/a").mkdir(parents=True)
    (codex.own_home() / "skills/a/SKILL.md").write_text("---\nname: a\n---\n", encoding="utf-8")
    (claude_code.own_home() / "skills/b").mkdir(parents=True)
    for provider in ("openai", "anthropic"):
        consent.record(provider, "consent")
    for on in (False, True):
        config.set_value("gpt_own_skills", "on" if on else "off")
        config.set_value("claude_own_skills", "on" if on else "off")
        gpt_off = any(a.startswith("skills.config=") for a in codex.Codex().build(m).exec_args)
        argv = ClaudeCode().command(m, "m", "medium")
        claude_off = "--disable-slash-commands" in argv
        assert gpt_off is claude_off is (not on) and ("--plugin-dir" in argv) is on
        if on:  # every round: a skill added since the last round arrives (Windows copies the folder each round),
            (claude_code.own_home() / "skills/c").mkdir()  # and a read-only file (a cloned skill's) never stops one
            (claude_code.own_home() / "skills/c/ro.txt").write_text("x", encoding="utf-8")
            (claude_code.own_home() / "skills/c/ro.txt").chmod(0o444)
            ClaudeCode().command(m, "m", "medium")
            argv = ClaudeCode().command(m, "m", "medium")
            plugin = Path(argv[argv.index("--plugin-dir") + 1])
            assert sorted(os.listdir(plugin / "skills")) == ["b", "c"]
        for provider, tool in (("openai", "Codex"), ("anthropic", "Claude Code")):
            said = f"your own {tool} skills load too" in consent.text(provider, "consent") and (
                "skills inside your projects stay off" in consent.text(provider, "consent")) is (tool == "Claude Code")
            assert said is on and consent.given(provider, "consent") is (not on)


def test_a_round_ends_with_the_note_harmonify_gives_it(tmp_path, monkeypatch):
    """What the last round left on a phone follows the round's prompt (Codex's, as Claude Code's)."""
    from harmonify.ai.backend import PROMPT

    b = codex.Codex()
    monkeypatch.setattr(b, "_exec", lambda *a: (SimpleNamespace(store=""), ["codex", "exec"]))  # not the add-ons
    assert b.command(migration(tmp_path), "gpt-5.5", "high")[-1] == PROMPT
    assert b.command(migration(tmp_path / "2"), "gpt-5.5", "high", note="X")[-1] == f"{PROMPT} X"


@pytest.mark.symlinks
def test_only_harmonifys_add_ons_reach_a_round(tmp_path, standin):
    """Only harmonify's add-ons reach a round: every other skill and MCP server is turned off."""
    bin_dir = standin
    m = migration(tmp_path)
    planted = [codex.own_home() / "skills/a", Path.home() / ".agents/skills/b", codex.ETC / "skills/c",
               m.work / ".agents/skills/d", m.build_copy / ".agents/skills/e"]
    for folder in planted:
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
    linked = tmp_path / "skill-manager/f"  # a skill linked in, and a link back up that must not loop
    linked.mkdir(parents=True)
    (linked / "SKILL.md").write_text("---\nname: f\n---\n", encoding="utf-8")
    (codex.own_home() / "skills/f").symlink_to(linked, target_is_directory=True)
    (linked / "up").symlink_to(codex.own_home() / "skills", target_is_directory=True)
    planted.append(codex.own_home() / "skills/f")
    (bin_dir / "mcp").write_text(json.dumps([{"name": "corp-docs"}]), encoding="utf-8")
    lim = codex.Codex().build(m)
    skills = next(a for a in lim.exec_args if a.startswith("skills.config="))
    listed = tomllib.loads("v = " + skills.partition("=")[2])["v"]
    loaded = [f for f in planted if not (os.name == "nt" and f.is_relative_to(codex.ETC))]  # Windows has no /etc
    assert sorted(s["path"] for s in listed) == sorted(str(f / "SKILL.md") for f in loaded)
    assert not any(s["enabled"] for s in listed)
    assert "mcp_servers.corp-docs.enabled=false" in lim.exec_args
    assert any(a.startswith("mcp_servers.harmonify-hulistmi=") for a in lim.exec_args)
    (bin_dir / "mcp").write_text(json.dumps([{"name": "a b"}]), encoding="utf-8")
    with pytest.raises(config.ConfigError) as e:
        codex.Codex().build(m)
    assert e.value.key == "ai.codex_unrecognized"
    (codex.empty_home() / "config.toml").write_text("model = 'x'\n", encoding="utf-8")
    assert not list(codex.empty_home().iterdir())


def test_hmfy_build_gets_the_proxy_harmonify_resolved(tmp_path, standin, monkeypatch):
    """Under Codex, `hmfy build` takes harmonify's resolved proxy from the round's private file, its login masked."""
    from harmonify.agent.hmfy import build as hmfy_build
    from harmonify.toolchain import hvigor

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp.example:3128")
    secret_store.put(network.USER, "proxy-user-1")
    secret_store.put(network.PASSWORD, "pw@:#%/x1")
    config.update(lambda data: data.update(proxy_login_for="proxy.corp.example:3128"))
    network.forget()
    m, mask = migration(tmp_path), masking.Mask()
    with masking.activate(mask):
        codex.Codex().prepare_round(m)
    path = codex.proxy_file(m)
    assert os.name == "nt" or stat.S_IMODE(path.stat().st_mode) == 0o600  # Windows: the folder's access list
    assert mask.text("pw@:#%/x1") != "pw@:#%/x1"
    monkeypatch.setattr(agent_loop, "goal_text", lambda platform=None, mn=21, original=True: b"")
    values = agent_loop.write_agent_files(m.work, source_device="emulator", proxy_file=path)
    assert values["HARMONIFY_PROXY_FILE"] == str(path)
    # inside the round: the commands' table only, a lowercase proxy the agent set, no proxy of harmonify's
    monkeypatch.delenv("HTTPS_PROXY")
    monkeypatch.setenv("https_proxy", "http://elsewhere.example:8080")
    got = []
    monkeypatch.setattr(hvigor, "build", lambda app, base=None, held=None, held_to=None: got.append(
        hvigor.env(tmp_path / "tools", base, jdk=tmp_path / "jdk")) or hvigor.Result(True))
    monkeypatch.setattr(hmfy_build, "PROXY_FILE", str(path))
    monkeypatch.setattr(hmfy_build, "APP", tmp_path / "migrated")  # the stamp lands in the test's folder
    hmfy_build.build()
    ohpm = got[0]
    assert ohpm["HTTPS_PROXY"].startswith("http://proxy-user-1:") and "proxy.corp.example:3128" in ohpm["HTTPS_PROXY"]
    assert not [k for k in ohpm if k != k.upper() and k.upper() in network.PROXY_VARS] and ohpm.get("PATH")
    monkeypatch.delenv("https_proxy")
    secret_store.put(network.USER, "")
    config.update(lambda data: data.update(proxy="none"))
    network.forget()
    with masking.activate(masking.Mask()):
        codex.Codex().prepare_round(m)
    assert not path.exists()


def test_a_round_reuses_its_network_environment_but_the_next_round_refreshes_it(tmp_path, standin, monkeypatch):
    from harmonify.system import trust

    m, b = migration(tmp_path), codex.Codex()
    bundles = iter([tmp_path / "first.pem", tmp_path / "second.pem"])
    monkeypatch.setattr(trust, "bundle", lambda: next(bundles))
    b.prepare_round(m)
    assert b.tool_env()["CODEX_CA_CERTIFICATE"] == str(tmp_path / "first.pem")
    assert all("NODE_EXTRA_CA_CERTS" not in table for table in b.current.sets.values())
    b.prepare_round(m)
    assert b.tool_env()["CODEX_CA_CERTIFICATE"] == str(tmp_path / "second.pem")
    assert all("NODE_EXTRA_CA_CERTS" not in table for table in b.current.sets.values())


def test_a_program_planted_in_the_current_folder_is_never_the_one_found(tmp_path, monkeypatch):
    """Windows looks for a bare program name in the current folder first, and an empty or relative PATH entry means
    the current folder anywhere: a codex.exe planted where harmonify runs must never be the Codex it runs."""
    for module in (codex, host):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("PATHEXT", ".COM;.EXE")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("CODEX_INSTALL_DIR", raising=False)
    here, real = tmp_path / "here", tmp_path / "bin"
    for folder in (here, real):
        folder.mkdir()
    (here / "codex.exe").write_text("", encoding="utf-8")
    (here / "codex.exe").chmod(0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "here", str(real)]))
    assert codex.find_program() is None
    (real / "codex.exe").write_text("", encoding="utf-8")
    (real / "codex.exe").chmod(0o755)
    assert codex.find_program() == real / "codex.exe"


def test_a_bare_name_run_never_comes_from_the_current_folder(tmp_path, monkeypatch):
    """execvp and every child search PATH themselves: harmonify drops PATH's empty and relative entries (the current
    folder) at its start, so `gsettings` run from harmonify-data/work never runs a planted ./gsettings."""
    from harmonify import cli

    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "here", str(tmp_path)]))
    assert cli.main(["--version"]) == 0
    assert os.environ["PATH"] == str(tmp_path)


def test_an_npm_installed_codex_on_windows_runs_through_node_not_cmd(tmp_path, monkeypatch):
    """An npm-installed Codex on Windows runs through node, never its .cmd shim, whose quoting breaks JSON values."""
    monkeypatch.setattr(codex.sandbox, "check_tools", lambda *a: {})
    monkeypatch.setattr(codex.sandbox, "low_mode", lambda: False)
    for module in (codex, codex.sandbox, host):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32", executable=sys.executable))
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.CMD")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("CODEX_INSTALL_DIR", raising=False)
    prefix = tmp_path / "npm"
    package = prefix / "node_modules/@openai/codex"
    (package / "bin").mkdir(parents=True)
    for f in (prefix / "codex.cmd", prefix / "node.exe", package / "bin/codex.js"):
        f.write_text("", encoding="utf-8")
        f.chmod(0o755)
    monkeypatch.setenv("PATH", str(prefix))
    assert codex.find_program() is None  # a stray codex.cmd that isn't npm's Codex
    (package / "package.json").write_text('{"bin": {"codex": "bin/codex.js"}}', encoding="utf-8")
    assert codex.find_program() == prefix / "codex.cmd"
    monkeypatch.setattr(codex.Codex, "program", lambda self: codex.find_program())
    from harmonify.system.box import windows

    monkeypatch.setattr(windows, "native_desktop", lambda: "test-station\\codex", raising=False)
    c = codex.Codex()
    c.current = codex.Limits([], [], {"migrate": {}}, permissions={"migrate": {"filesystem": {}, "network": {"enabled": False}}})
    argv = c.command(migration(tmp_path), "model", "high")
    assert argv[:6] == [sys.executable, "-I", "-m", "harmonify.ai.codex.windows", "test-station\\codex",
                        str(prefix / "node.exe")]
    assert argv[6:8] == [str(package / "bin/codex.js"), "exec"]
    assert c.login_command()[:2] == [str(prefix / "node.exe"), str(package / "bin/codex.js")]


def test_codex_is_found_where_its_windows_installer_puts_it(tmp_path, monkeypatch):
    """The installer changes only the registry's PATH: right after it, this window finds codex.exe in its folder."""
    monkeypatch.setattr(codex, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(codex.host, "which", lambda name: None)
    default = tmp_path / "la/Programs/OpenAI/Codex/bin/codex.exe"
    default.parent.mkdir(parents=True)
    default.write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "la"))
    monkeypatch.delenv("CODEX_INSTALL_DIR", raising=False)
    assert codex.find_program() == default
    own = tmp_path / "own/codex.exe"
    own.parent.mkdir()
    own.write_text("", encoding="utf-8")
    monkeypatch.setenv("CODEX_INSTALL_DIR", str(own.parent))
    assert codex.find_program() == own




def test_a_broken_build_lock_is_made_again(tmp_path):
    """A folder, a chmod 000 lock or a FIFO in its place would stop every later build."""
    import os
    import stat

    from harmonify.toolchain import hvigor

    path = hvigor.build_lock()
    (path / "x").mkdir(parents=True)
    assert stat.S_ISREG(os.lstat(hvigor.build_lock()).st_mode)
    if os.name == "nt":  # no modes or FIFOs there
        return
    path.unlink()
    path.touch(mode=0o000)
    assert stat.S_IMODE(os.stat(hvigor.build_lock()).st_mode) & 0o600 == 0o600
    path.unlink()
    os.mkfifo(path)
    assert stat.S_ISREG(os.lstat(hvigor.build_lock()).st_mode)
    path.parent.chmod(0o000)
    assert hvigor.build_lock() == path and stat.S_IMODE(path.parent.stat().st_mode) == 0o700



def test_codex_never_sends_loopback_through_a_proxy(tmp_path, monkeypatch):
    config.update(lambda d: d.update(proxy="none"))
    network.forget()
    assert "127.0.0.1" in codex.Codex().network_env()[0]["NO_PROXY"].split(",")
    config.update(lambda d: d.pop("proxy", None))
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp.example:3128")
    monkeypatch.setenv("NO_PROXY", ".corp.local")
    network.forget()
    got = codex.Codex().network_env()[0]["NO_PROXY"].split(",")
    assert "127.0.0.1" in got and "localhost" in got and ".corp.local" in got and len(got) == len(set(got))


# the installed Codex, with a throwaway CODEX_HOME and home folder, no login, no model

@pytest.fixture
def real(tmp_path, monkeypatch):
    if not sys.platform.startswith("linux") or not REAL.is_file():
        pytest.skip("the real cases run where Codex is installed")
    monkeypatch.setattr(codex.Codex, "program", lambda self: REAL)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    codex.own_home().mkdir()
    return codex.Codex()


@pytest.mark.codex
def test_real_codex_checks_pass_over_the_customers_own_settings(tmp_path, real):
    """The real Codex's checks pass over the customer's own settings file, which the round ignores."""
    (codex.own_home() / "config.toml").write_text('''sandbox_mode = "read-only"
[features]
hooks = true
memories = true
[shell_environment_policy.set]
INJECTED = "1"
[mcp_servers.their-own]
command = "/bin/true"
''', encoding="utf-8")
    m = migration(tmp_path)
    lim = real.checks(m)
    assert lim.store == "file" and not any("their-own" in a for a in lim.exec_args)


@pytest.mark.symlinks
@pytest.mark.codex
def test_real_codex_lists_none_of_its_own_skills_in_harmonifys_session_folder_at_its_first_start(tmp_path, real):
    """A session in harmonify's own Codex folder switches off the skills Codex puts there at its first start, so
    that round's prompt lists none, as in the customer's folder."""
    from harmonify.ai.codex import server

    m, own = migration(tmp_path), codex.own_home()

    def prompt(home, *args):
        out = subprocess.run([str(REAL), "debug", "prompt-input", *args, "hi"], cwd=m.work, capture_output=True,
                             env=real.tool_env() | {"CODEX_HOME": str(home)}, encoding="utf-8", timeout=60)
        assert out.returncode == 0, out.stderr[-300:]
        return out.stdout

    def listed(text):
        return [p.parent.name for p in (own / "skills/.system").glob("*/SKILL.md") if p.parent.name in text]

    assert listed(prompt(own))  # the control: Codex put its own skills in the customer's folder, and lists some
    subprocess.run([str(REAL), "login", "--with-api-key"], env=real.tool_env(), input="sk-test", text=True, check=True,
                   capture_output=True)
    lim = real.build(m)  # as a round does: its arguments first, when the folder isn't there yet
    home = server.home(own)
    assert home is not None and not (home / "skills").exists()
    assert not listed(prompt(home, *lim.args, *lim.set_args("migrate"), *lim.exec_args))
    assert (home / "skills/.system").is_dir()  # they are there now: only switched off


@pytest.mark.symlinks
@pytest.mark.codex
def test_real_codex_prompt_holds_no_outside_instructions_or_skills(tmp_path, real):
    """With a round's arguments the real Codex's prompt holds no outside skills or AGENTS.md (the control does)."""
    m = migration(tmp_path)
    parent, work = m.folder, m.work
    (parent / ".git").mkdir()
    for folder in (parent / ".agents/skills/parentskill", codex.own_home() / "skills/custskill",
                   work / ".agents/skills/workskill", Path.home() / ".agents/skills/homeskill",
                   tmp_path / "skill-manager/linkskill"):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {folder.name}\ndescription: {folder.name.upper()}-DESC\n---\nx\n",
                                         encoding="utf-8")
    # a skill manager links its skills in
    (codex.own_home() / "skills/linkskill").symlink_to(tmp_path / "skill-manager/linkskill", target_is_directory=True)
    for where, text in ((parent, "PARENT"), (work, "WORK"), (codex.own_home(), "GLOBAL")):
        (where / "AGENTS.md").write_text(f"{text}-AGENTS-TEXT\n", encoding="utf-8")
    (codex.own_home() / "config.toml").write_text(f'[projects."{parent}"]\ntrust_level = "trusted"\n',
                                                  encoding="utf-8")
    words = ("PARENTSKILL", "CUSTSKILL", "WORKSKILL", "HOMESKILL", "LINKSKILL", "PARENT-AGENTS", "WORK-AGENTS")

    def prompt(*args):
        out = subprocess.run([str(REAL), "debug", "prompt-input", *args, "hi"], env=real.tool_env(), cwd=work,
                             capture_output=True, encoding="utf-8", timeout=60)
        assert out.returncode == 0, out.stderr[-300:]
        return out.stdout

    control = prompt()
    assert all(w in control for w in words)  # the control: each one would reach a round without the arguments
    lim = real.build(m)
    got = prompt(*lim.args, *lim.set_args("migrate"), *lim.exec_args)
    assert not [w for w in words if w in got]
    assert "GLOBAL-AGENTS-TEXT" in got and codex.INSTRUCTIONS[:40] in got


def test_a_proxy_login_with_url_characters_reaches_codex_whole(tmp_path, standin, monkeypatch):
    """Codex's process gets the company proxy as a valid URL whatever the login holds: user and password are
    percent-encoded (a literal % as %25), so they decode back to exactly what was saved, and the mask hides the
    encoded form wherever it is printed."""
    from urllib.parse import unquote, urlsplit

    password = "p%w@:/x1"
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp.example:3128")
    secret_store.put(network.USER, "user@corp")
    secret_store.put(network.PASSWORD, password)
    config.update(lambda data: data.update(proxy_login_for="proxy.corp.example:3128"))
    network.forget()
    url = codex.Codex().tool_env()["HTTPS_PROXY"]
    parts = urlsplit(url)
    assert (parts.hostname, parts.port) == ("proxy.corp.example", 3128)
    assert (unquote(parts.username or ""), unquote(parts.password or "")) == ("user@corp", password)
    mask = masking.Mask()
    mask.pair("user@corp", password, "secret.what.proxy", "proxy")
    assert password not in mask.text(url) and parts.password not in mask.text(url)


def test_windows_commands_run_hmfy_by_name_without_any_policy_bypass(tmp_path, monkeypatch):
    """Windows: Codex's commands run hmfy by name from PATH, so no script needs an execution policy bypass."""
    from harmonify.system import env as system_env

    for module in (codex, system_env):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))
    b, m = codex.Codex(), migration(tmp_path)
    table = b._set_table(m.work, "migrate")
    assert table["PATH"].split(os.pathsep)[0] == str(system_env.tools_dir())
    assert (system_env.tools_dir() / "hmfy").exists() or (system_env.tools_dir() / "hmfy.exe").exists()
    assert table["HARMONIFY_AGENT"] == str(m.data / "agent/hmfy.json") and table["PYTHONUTF8"] == "1"
    assert b._set_table(m.build_copy, "build-fix")["HARMONIFY_AGENT"] == str(m.data / "agent/harmonify-build.json")
    assert not [k for k in table | b.tool_env() if k.upper() == "PSEXECUTIONPOLICYPREFERENCE"]
    # Codex's own temp files in the round's private folder, not the user's %TEMP%
    assert b._base_env(m)["TEMP"] == b._base_env(m)["TMP"] == str(m.work / ".harmonify/tmp")


def test_the_network_code_never_runs_the_login_detection(monkeypatch):
    """The network code never runs the login detection, which needs the network itself (a RecursionError loop)."""
    from harmonify.ai import backend as ai_backend

    monkeypatch.setitem(config.SETTINGS, "ai", replace(config.SETTINGS["ai"], find=lambda: ("gpt", "default")))
    monkeypatch.setattr(ai_backend, "_LIVE", {})
    monkeypatch.setattr(codex.Codex, "login", lambda self: pytest.fail("the network code ran the login detection"))
    assert network._api_urls() == ("https://chatgpt.com", "https://api.openai.com")  # not known yet: both


def test_a_proxy_script_is_asked_for_the_key_host_too_while_the_kind_is_unknown(monkeypatch):
    """Before the login kind is known, a Codex key user's host (api.openai.com) counts: a script that sends only it
    through the company proxy gives that proxy, and the Windows warm-up fetches its roots."""
    from harmonify.ai import backend as ai_backend
    from harmonify.system import winhttp

    monkeypatch.setitem(config.SETTINGS, "ai", replace(config.SETTINGS["ai"], find=lambda: ("gpt", "default")))
    monkeypatch.setattr(ai_backend, "_LIVE", {})
    monkeypatch.setattr(winhttp, "user_settings", lambda: (False, "http://wpad/proxy.pac", "", ""))
    monkeypatch.setattr(winhttp, "for_url", lambda url, auto, script:
                        ("corp:8080", "") if "api.openai.com" in url else ("", ""))
    got = network._windows()
    assert isinstance(got, network.Proxy) and got.hostport() == "corp:8080"
    assert "api.openai.com" in network.warm_hosts()


@pytest.mark.codex
def test_real_codex_never_signed_in_reads_as_signed_out(tmp_path, monkeypatch):
    """A real Codex never signed in (no ~/.codex) reads as signed out, so doctor offers `codex login`."""
    if not sys.platform.startswith("linux") or not REAL.is_file():
        pytest.skip("the real cases run where Codex is installed")
    monkeypatch.setattr(codex.Codex, "program", lambda self: REAL)
    (tmp_path / "fresh").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "fresh"))
    monkeypatch.delenv("CODEX_HOME")
    monkeypatch.delenv("CODEX_API_KEY", raising=False)
    assert codex.Codex().login().ok is False


def test_windows_rounds_say_how_their_shell_reads_files(monkeypatch):
    """Windows rounds tell the agent PowerShell 5.1 reads BOM-less UTF-8 in the ANSI code page, garbling text."""
    monkeypatch.setattr(codex.sys, "platform", "win32")
    assert all("Get-Content -Encoding UTF8" in codex.instructions(x)
               for x in (codex.INSTRUCTIONS, codex.BUILD_INSTRUCTIONS))
    monkeypatch.setattr(codex.sys, "platform", "linux")
    assert codex.instructions(codex.INSTRUCTIONS) == codex.INSTRUCTIONS


def test_an_english_migrations_sessions_ask_for_english(tmp_path):
    """An English migration's sessions ask for English, since Codex follows a personal AGENTS.md over GOAL.md."""
    def made(**extra):
        m = layout.Migration(tmp_path / f"A_{extra.get('language', 'old')}")
        m.records.mkdir(parents=True, exist_ok=True)
        layout.write_record(m, {"format": layout.FORMAT, "id": "0" * 32, "app": "A", "created": "2026-12-14T10:00:00Z"}
                            | extra)
        return m

    for text in (codex.INSTRUCTIONS, codex.BUILD_INSTRUCTIONS):
        plain = codex.instructions(text)
        en = codex.instructions(text, made(language="en"))
        assert en.startswith(text) and len(en) > len(plain)
        assert codex.instructions(text, made(language="zh")) == codex.instructions(text, made()) == plain


@pytest.mark.symlinks
def test_clear_state_keeps_only_log_and_proxy_env(tmp_path):
    """Codex fills its new state database with the customer's own sessions: emptied, never through a link."""
    state = tmp_path / "codex"
    (state / "log").mkdir(parents=True)
    (state / "proxy.env").write_text("p")
    (state / "state_5.sqlite").write_text("db")
    (state / "sub").mkdir()
    (target := tmp_path / "target").mkdir()
    (target / "keep").write_text("k")
    (state / "planted").symlink_to(target, target_is_directory=True)
    codex.clear_state(state)
    assert sorted(p.name for p in state.iterdir()) == ["log", "proxy.env"] and (target / "keep").exists()
    (linked := tmp_path / "linked").symlink_to(target, target_is_directory=True)
    with pytest.raises(OSError):
        codex.clear_state(linked)
    assert (target / "keep").exists()
    # the run-start sweep never empties a linked harmonify-data's target
    (target / "codex").mkdir()
    (target / "records").mkdir()
    (target / "codex/state_5.sqlite").write_text("db")
    (other := tmp_path / "B_20261026-153010").mkdir()
    (other / layout.DATA).symlink_to(target, target_is_directory=True)
    codex.sweep_states([other], own=tmp_path / "none")
    assert (target / "codex/state_5.sqlite").exists()


def test_after_round_clears_only_its_kinds_folder_and_the_sweep_skips_a_running_migration(tmp_path, standin):
    """The feature list pass runs beside round 1: neither clears the other's state folder. The run-start sweep
    leaves a migration whose run lock is held, and clears the run's own."""
    m = migration(tmp_path)
    m.records.mkdir(parents=True)
    rounds, listing = m.data / "codex", m.data / codex.INVENTORY_STATE

    def fill() -> None:
        for d in (rounds, listing):
            d.mkdir(exist_ok=True)
            (d / "state_5.sqlite").write_text("db")

    fill()
    b = codex.Codex()
    b.after_round(m, None, tmp_path / "none.jsonl", "inventory")
    assert (rounds / "state_5.sqlite").exists() and not (listing / "state_5.sqlite").exists()
    b.after_round(m, None, tmp_path / "none.jsonl", "migrate")
    assert not (rounds / "state_5.sqlite").exists()
    fill()
    with layout.take_run_lock(m, "test", wait=1):
        codex.sweep_states([m.folder], own=tmp_path / "other")
    assert (rounds / "state_5.sqlite").exists() and (listing / "state_5.sqlite").exists()
    codex.sweep_states([], own=m.folder)  # the run's own, under the caller's lock: a killed pass's leftover goes too
    assert not (rounds / "state_5.sqlite").exists() and not (listing / "state_5.sqlite").exists()
    fill()
    codex.sweep_states([m.folder], own=tmp_path / "other")
    assert not (rounds / "state_5.sqlite").exists() and not (listing / "state_5.sqlite").exists()
    # the doctor read's clean-up leaves the pass's temp folder (inside its state folder) in place
    m.inventory.mkdir(parents=True)
    b.prepare_round(m, "inventory")
    assert (listing / "tmp").is_dir()
    assert b.current.sets["inventory"].get("TMPDIR", b.current.sets["inventory"].get("TEMP")) == str(m.inventory / ".harmonify/tmp")


def test_a_tool_result_carries_what_the_call_returned_not_only_a_commands_output():
    """A tool result carries what the call returned (Codex 0.167's --json items), not only a command's output."""
    def result(item):
        (got,) = [e for e in codex.Codex().events(json.dumps({"type": "item.completed", "item": item}))
                  if isinstance(e, codex.ToolResult)]
        return got

    mcp = {"id": "i1", "type": "mcp_tool_call", "server": codex.MCP, "tool": "fetchHarmonyOSDocumentation",
           "arguments": {"query": "PdfPage"}, "error": None, "status": "completed",
           "result": {"content": [{"type": "text", "text": "PdfPage: a page of a PDF document."}],
                      "structured_content": None}}
    assert result(mcp).text == "PdfPage: a page of a PDF document." and not result(mcp).error
    failed = {**mcp, "status": "failed", "result": {"content": [{"type": "text", "text": "upstream returned 502"}],
                                                    "structured_content": None}}
    assert result(failed).text == "upstream returned 502" and result(failed).error
    assert result({**mcp, "status": "failed", "result": None, "error": {"message": "timeout"}}).text == "timeout"
    search = {"id": "ws_1", "type": "web_search", "query": "ArkTS List", "action": {"type": "search", "query": "q"},
              "results": [{"type": "url_citation", "domain": "d", "ref_id": "r", "url": "https://example.com/a",
                           "snippet": "A List shows rows."}]}
    assert "A List shows rows." in result(search).text and "https://example.com/a" in result(search).text
    change = {"id": "i2", "type": "file_change", "changes": [{"path": "migrated/a.ets", "kind": "add"}],
              "status": "completed"}
    assert result(change).measured is False and result(mcp).measured is True


def test_codex_items_say_thinking_answer_and_compaction():
    """The app-server's reasoning and compaction items reach the stream as exec-shaped lines the reader turns into
    the same events as Claude Code's; other items stay out."""
    usage: dict = {}
    def said(method, **params):
        return codex.Codex().events(json.dumps(server.as_exec({"method": method, "params": params}, usage)))
    assert said("item/started", item={"id": "r", "type": "reasoning"}) == [Block("thinking")]
    assert said("item/completed", item={"id": "r", "type": "reasoning"}) == [Block(None)]
    assert said("item/started", item={"id": "c", "type": "contextCompaction"}) == [Block("compaction")]
    assert said("item/started", item={"id": "a", "type": "agentMessage", "text": ""}) == [Block("answer")]
    assert said("thread/tokenUsage/updated", tokenUsage={
        "total": {"inputTokens": 900_000, "cachedInputTokens": 0, "outputTokens": 1, "reasoningOutputTokens": 0,
                  "totalTokens": 900_001},
        "last": {"inputTokens": 120_000, "cachedInputTokens": 100_000, "outputTokens": 2_000,
                 "reasoningOutputTokens": 0, "totalTokens": 122_000},
        "modelContextWindow": 272_000}) == []
    assert usage["input_tokens"] == 900_000  # the turn's counts are still kept
    assert server.as_exec({"method": "item/started", "params": {"item": {"type": "imageView"}}}, usage) == {}


def test_an_app_server_retry_keeps_the_status_it_retries():
    """The app server says a retry's HTTP status apart from its notice (codex app-server 0.179.0): the line it makes
    reads as `codex exec` prints it, so a 429 is a rate limit and a 503 names itself."""
    def retried(details):
        error = {"message": "Reconnecting... 2/5", "codexErrorInfo": {"responseStreamDisconnected": {}},
                 "additionalDetails": details}
        return codex.Codex().events(json.dumps(server.as_exec(
            {"method": "error", "params": {"willRetry": True, "error": error}}, {})))
    assert retried("exceeded retry limit, last status: 429 Too Many Requests") == [Retry(
        "Reconnecting... 2/5 (exceeded retry limit, last status: 429 Too Many Requests)", False, 2, 5,
        "429 Too Many Requests", 429)]
    assert retried(None) == [Retry("Reconnecting... 2/5", False, 2, 5, "")]
