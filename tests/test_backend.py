import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harmonify import config
from harmonify.ai.backend import Background, Block
from harmonify.ai.claude_code import OWN_SANDBOX, ClaudeCode, build_fix_command, session_command
from harmonify.ai.codex import Codex
from harmonify.migration import agent_loop, layout
from harmonify.system import box, env

from test_index import make
from test_records import shell

KEY = "sk-ant-api03-fake-key-for-tests-only"
OVERRIDES = {"ANTHROPIC_API_KEY": KEY, "ANTHROPIC_AUTH_TOKEN": "t", "ANTHROPIC_BASE_URL": "http://elsewhere",
             "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_OAUTH_TOKEN": "o", "CLAUDE_CODE_EFFORT_LEVEL": "max",
             "CLAUDE_CODE_NEW_SWITCH": "1"}


def _login(m, login):
    layout.write_record(m, layout.open(m.folder)[1] | {"run": {"ai": "claude", "login": login}})


def test_round_env_is_the_allowed_list(tmp_path, monkeypatch):
    """A round's environment has no override that switches billing, and no API key in a subscription migration."""
    for k, v in OVERRIDES.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    m = make("Cool_20261025-100000")
    _login(m, "subscription")
    round_env = ClaudeCode().env(m)
    assert not set(OVERRIDES) & set(round_env)
    assert round_env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "claude")
    tmp = str(m.work / ".harmonify/tmp")  # harmonify's box's; Claude Code's own sandbox keeps its own
    assert round_env["CLAUDE_CODE_TMPDIR"] == ("/tmp" if OWN_SANDBOX else tmp) and (OWN_SANDBOX or round_env["TMPDIR"] == tmp)
    # never Claude Code's 2-minute Bash default, which ends a cold ./hmfy build or a relay install wait half-way
    assert int(round_env["BASH_DEFAULT_TIMEOUT_MS"]) > 1500 * 1000 <= int(round_env["BASH_MAX_TIMEOUT_MS"])
    _login(m, "api_key_env")  # the environment key, only after the danger question's yes
    assert ClaudeCode().env(m)["ANTHROPIC_API_KEY"] == KEY and not set(OVERRIDES) - {"ANTHROPIC_API_KEY"} & set(
        ClaudeCode().env(m))
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setattr(sys, "platform", "win32")
    names = set(env.allowed())
    assert "SYSTEMROOT" in names and not names & (set(env.LINUX) - set(env.BOTH))  # no Linux-only name leaks across


def test_agent_tool_drops_keys_and_lowercase_proxies(tmp_path, monkeypatch):
    """The AI tool's keys never reach the agent's build; it still finds harmonify's Java, SDK and settings folder."""
    sdk, jdk, moved = tmp_path / "sdk", tmp_path / "jdk", tmp_path / "moved-settings"
    (sdk / "sdk/default").mkdir(parents=True)
    (sdk / "bin").mkdir()
    (jdk / "bin").mkdir(parents=True)
    for name in ("java", "java.exe"):  # a Java 21 the finder accepts: migrate's checked Java
        (jdk / "bin" / name).write_text("")
    (jdk / "release").write_text('JAVA_VERSION="21.0.5"\n')
    if os.name == "nt":
        pytest.skip("the Windows sandbox comes with its own change: until then a Windows build refuses to start")
    ohpm = sdk / "bin/ohpm"  # the build's first child, in the build box: writes its environment where it may
    body = "import json, os\nopen('ohpm-env.json', 'w').write(json.dumps(dict(os.environ)))\nraise SystemExit(1)\n"
    if os.name == "nt":
        (sdk / "bin/ohpm.py").write_text(body, encoding="utf-8")
        (sdk / "bin/ohpm.bat").write_text(f'@"{sys.executable}" "{sdk / "bin/ohpm.py"}"\r\n', encoding="utf-8")
    else:
        ohpm.write_text(f"#!{sys.executable}\n" + body)
        ohpm.chmod(0o755)
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(moved))
    config.config_dir()
    (moved / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(sdk)}))
    monkeypatch.setenv("JAVA_HOME", str(jdk))  # only in harmonify's own environment
    monkeypatch.setenv("DEVECO_SDK_HOME", str(sdk))
    for name in ("HTTPS_PROXY",) + (() if os.name == "nt" else ("https_proxy", "http_proxy", "no_proxy")):
        monkeypatch.setenv(name, "http://proxy.example:3128")
    m = make("Cool_20261025-110000")
    _login(m, "api_key_env")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    (m.work / "migrated").mkdir(parents=True)
    agent_loop.write_agent_files(m.work, source_device="emulator")
    round_env = ClaudeCode().env(m) | {"CODEX_API_KEY": "codex-fake-key"}
    assert "JAVA_HOME" not in round_env and round_env["ANTHROPIC_API_KEY"] == KEY
    # the real box: this runs outside the test's process, so CI's runners must have it (as test_box's tests)
    r = subprocess.run(shell("hmfy", "build"), cwd=m.work, env=round_env, capture_output=True, text=True, timeout=60)
    assert "ohpm install failed" in r.stdout, r.stdout + r.stderr
    got = json.loads((m.work / "migrated/ohpm-env.json").read_text())
    assert not {"ANTHROPIC_API_KEY", "CODEX_API_KEY"} & set(got) and KEY not in json.dumps(got)
    # only the build box's own proxy: never the customer's (its login), nor a lowercase name
    assert got["HTTPS_PROXY"].startswith("http://127.0.0.1:") and "proxy.example" not in json.dumps(got)
    assert not {"https_proxy", "http_proxy", "no_proxy"} & set(got)
    # the Java migrate checked, through the launcher's resolved value: the narrowed tool has no JAVA_HOME, so its own
    # finder would pick another (or none)
    assert got["JAVA_HOME"] == str(jdk)
    assert got["DEVECO_SDK_HOME"] == str(sdk / "sdk")  # the tools' own SDK, never the user's value
    assert (moved / "locks/build/harmonify-build.lock").exists()  # the build lock: in the moved settings folder
    # the tool's first act narrows its own environment: every program it starts (hdc, adb, the emulator) inherits that
    code = "import json, os, harmonify.agent.hmfy.__main__; print(json.dumps(dict(os.environ)))"
    own = json.loads(subprocess.run([sys.executable, "-I", "-c", code], env=round_env, capture_output=True, text=True,
                                    timeout=60).stdout)
    assert not {"ANTHROPIC_API_KEY", "CODEX_API_KEY", "https_proxy"} & set(own) and own["HTTPS_PROXY"]


@pytest.mark.posix  # macOS's paths, faked on a POSIX system
def test_claude_codes_managed_settings_on_macos(monkeypatch):
    """macOS keeps Claude Code's company settings in /Library/Application Support/ClaudeCode, not /etc."""
    seen = []
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(os.path, "lexists", lambda p: seen.append(str(p)) or str(p).endswith("managed-settings.json"))
    assert ClaudeCode().managed() == ["/Library/Application Support/ClaudeCode/managed-settings.json"]
    assert sorted(p.rsplit("/", 1)[-1] for p in seen) == ["com.anthropic.claudecode.plist"] * 2 + sorted(
        ["managed-mcp.json", "managed-settings.d", "managed-settings.json"])  # and an MDM profile's, by existence


def test_a_build_fix_round_makes_the_output_folders_its_box_hides(tmp_path):
    """app/build is made before a build-fix round, since Linux's box hides only what exists when it starts."""
    from harmonify.ai import backend

    m = layout.Migration(tmp_path / "App_20261109-120000")
    for root in (m.original, m.build_copy):
        (root / "app").mkdir(parents=True)
        (root / "settings.gradle").write_text("include ':app'\n")
        (root / "app/build.gradle").write_text("plugins { id 'com.android.application' }\n")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "x", "app": "App", "created": "2026-11-09T12:00:00Z"})
    policy = backend.round_box(m, "build-fix", {})
    assert (m.build_copy / "app/build").is_dir() and m.build_copy / "app/build" in policy.hidden


def test_a_claude_windows_round_box_hides_harmonifys_own_folders_but_its_mailbox_and_values():
    """Claude's Windows round box hides harmonify's private folders, as Codex's does, but never its own mailbox."""
    from harmonify.ai import backend

    top = Path(os.path.realpath(config.private_dir(config.migrations_dir())))
    m, other = layout.Migration(top / "A_20261110-120000"), layout.Migration(top / "B_20261101-090000")
    for x in (m, other):
        for name in box.HARMONIFYS:
            (x.data / name).mkdir(parents=True)
    hidden = set(backend.round_box(m, "migrate", {}).hidden)
    assert {m.data / "claude", m.data / "relay-build", other.data / "relay", other.data / "agent"} <= hidden
    assert not {m.data / "relay", m.data / "agent", m.work} & hidden
    # the inventory's pass, as Codex's: its own folder alone, no tool, values or mailbox
    inv = backend.round_box(m, "inventory", {})
    assert inv.rw == (m.inventory,) and inv.cwd == m.inventory and inv.ro == (m.inventory,) and not inv.ro_inside_rw
    assert {m.data / n for n in box.HARMONIFYS} <= set(inv.hidden) and "HARMONIFY_AGENT" not in inv.env


@pytest.mark.posix  # Windows' prefix is harmonify's own Python, never the folder
def test_a_claude_round_refuses_a_folder_whose_path_claude_code_would_cut():
    """A round refuses a folder with " -" in its path, where Claude Code cuts CLAUDE_CODE_SHELL_PREFIX."""
    from harmonify.ai import claude_code

    m = layout.Migration(Path("/data/My -Projects/App_20261109-120000"))
    for kind in ("migrate", "build-fix"):  # refused in the checks before a round, which end the run cleanly
        with pytest.raises(config.ConfigError, match="can't handle") as e:
            claude_code.ClaudeCode().prepare_round(m, kind)
        assert e.value.key in agent_loop.CODEX_CHECK
    with pytest.raises(config.ConfigError, match="can't handle"):
        claude_code.box_env(m, "migrate")


def test_harmonifys_python_is_compiled_outside_the_box_before_a_session(tmp_path, monkeypatch):
    """harmonify compiles its own Python before a session, since a box can't write the bytecode."""
    import sysconfig

    from harmonify.ai import backend as backend_mod

    lib = tmp_path / "site-packages"
    (lib / "somelib").mkdir(parents=True)
    (lib / "somelib/__init__.py").write_text("X = 1\n")
    paths = sysconfig.get_paths()
    monkeypatch.setattr(sysconfig, "get_paths", lambda: paths | {"purelib": str(lib)})
    backend_mod._bytecode.cache_clear()  # once a run: an earlier test may have been it
    backend_mod._bytecode()
    assert list((lib / "somelib/__pycache__").glob("__init__.*.pyc"))


def test_retries_carry_what_the_line_needs():
    """The status line tells a rate limit from a service's error by the status the tool retries."""
    said = ClaudeCode().events
    retry = said(json.dumps({"type": "system", "subtype": "api_retry", "attempt": 2, "max_retries": 10,
                             "error_status": 429, "error": "rate_limit"}))[0]
    assert (retry.status, retry.attempt, retry.limit) == (429, 2, 10)
    assert said(json.dumps({"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 10,
                            "error_status": None, "error": "unknown"}))[0].status is None
    codex_retry = Codex().events(json.dumps({"type": "error", "message": "Reconnecting... 2/5 (exceeded retry limit, "
                                                                         "last status: 429 Too Many Requests)"}))[0]
    assert (codex_retry.status, codex_retry.attempt, codex_retry.limit) == (429, 2, 5)


def test_claude_says_its_blocks_compaction_and_background():
    """What the model streams now and the commands it left running, from Claude Code's partial messages and system
    lines; a delta says nothing new."""
    def ev(**e):
        return ClaudeCode().events(json.dumps(e))
    def block(i, kind):
        return ev(type="stream_event", event={"type": "content_block_start", "index": i, "content_block": {"type": kind}})
    assert ev(type="stream_event", event={"type": "message_start", "message": {"usage": {"input_tokens": 10}}}) == []
    assert block(0, "thinking") == block(0, "redacted_thinking") == [Block("thinking")]
    assert block(1, "text") == [Block("answer")]
    assert block(2, "tool_use") == [Block("answer")]  # a tool call's input: the model writes it
    assert ev(type="stream_event", event={"type": "content_block_stop", "index": 1}) == [Block(None)]
    assert ev(type="stream_event", event={"type": "content_block_delta", "index": 1, "delta": {}}) == []
    assert ev(type="system", subtype="status", status="compacting") == [Block("compaction")]
    assert ev(type="system", subtype="status", status=None) == [Block(None)]
    assert ev(type="system", subtype="background_tasks_changed", tasks=[{"task_id": "a"}, {"task_id": "b"}]) ==         [Background(2)]


def test_claude_sessions_stream_their_blocks(tmp_path):
    """Every Claude Code session harmonify starts streams its blocks as they open and close."""
    for argv in (session_command("claude", "m", "e", tmp_path / "s.json"),
                 build_fix_command("claude", "m", "e", tmp_path / "s.json")):
        assert argv[argv.index("--verbose") + 1] == "--include-partial-messages"