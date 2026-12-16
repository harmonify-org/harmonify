from types import SimpleNamespace

import pytest

from harmonify import config
from harmonify.ai import claude_code
from harmonify.migration import agent_loop
from harmonify.system import env as system_env

CLAUDE_PREPARE = claude_code.ClaudeCode.prepare_round
CLAUDE_COMMANDS = claude_code.ClaudeCode.check_commands


@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
def test_every_pass_uses_one_box_and_backend_preparation(tmp_path, monkeypatch, kind):
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in system_env.TOOLS.values():
        (tools / tool).touch()
    monkeypatch.setattr(system_env, "tools_dir", lambda: tools)
    calls = []
    monkeypatch.setattr(agent_loop.ai, "box_ready", lambda m, k, ai: calls.append(("box", k, ai)))
    backend = SimpleNamespace(name="gpt", driver="codex", prepare_round=lambda m, k: calls.append(("backend", k)))
    agent_loop.prepare_round(SimpleNamespace(), backend, None, "", kind, kind)
    assert calls == [("box", kind, "codex"), ("backend", kind)]


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_claude_inventory_checks_only_the_windows_command_route(monkeypatch, platform):
    monkeypatch.setattr(claude_code, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(claude_code, "_powershell", lambda: platform == "win32")
    backend = claude_code.ClaudeCode()
    calls = []
    monkeypatch.setattr(agent_loop.ai, "box_ready", lambda *a: calls.append("existing common check"))
    monkeypatch.setattr(backend, "login_unchanged", lambda *a: calls.append("existing login check"))
    monkeypatch.setattr(backend, "check_box", lambda kind: calls.append("Windows command route check"))
    monkeypatch.setattr(system_env, "tools_dir", lambda: pytest.fail("read-only pass looked for hmfy"))
    monkeypatch.setattr(claude_code, "launcher_folder", lambda *a: pytest.fail("read-only pass started a mailbox"))
    monkeypatch.setattr(claude_code.box, "popen", lambda *a, **kw: pytest.fail("read-only pass started a helper"))
    monkeypatch.setattr(backend, "prepare_round", lambda m, kind: CLAUDE_PREPARE(backend, m, kind))
    agent_loop.prepare_round(SimpleNamespace(), backend, None, "", "inventory", "inventory")
    CLAUDE_COMMANDS(backend, SimpleNamespace(), "inventory", {})
    backend.route_checked()
    assert sorted(calls) == sorted(["existing common check", "existing login check"]
                                   + (["Windows command route check"] if platform == "win32" else []))


def test_readonly_pass_timeout_still_returns_without_a_pause(monkeypatch):
    monkeypatch.setattr(agent_loop.ai, "box_ready", lambda *a: None)
    monkeypatch.setattr(system_env, "tools_dir", lambda: pytest.fail("inventory looked for hmfy"))
    monkeypatch.setattr(agent_loop.pause, "wait", lambda *a, **kw: pytest.fail("inventory entered a pause"))
    error = config.ConfigError.keyed("ai.check_timeout", tool="fixture", command="fixture", seconds=1)
    def prepare(*a):
        raise error
    with pytest.raises(config.ConfigError) as raised:
        agent_loop.prepare_round(SimpleNamespace(), SimpleNamespace(name="gpt", driver="codex", prepare_round=prepare), None, "", "list", "inventory")
    assert raised.value is error
