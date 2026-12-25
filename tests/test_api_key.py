import json
import os
import sys
from pathlib import Path

import pytest

from harmonify import config, masking, terminal
from harmonify.ai import backend
from harmonify.ai.claude_code import ClaudeCode
from harmonify.ai.codex import Codex
from harmonify.cli import migrate as migrate_cli
from harmonify.messages import t
from harmonify.migration import agent_loop, endings, layout, log, records
from harmonify.migration.activity import State
from harmonify.system import box

from test_android_build import stand_in
from test_index import make
from test_records import FakeRun, one_round

# the real ones, before conftest's stand-ins: `hmfy build` runs in a process of its own
AVAILABLE, LINKS_BLOCKED = box.available, box.links_blocked

KEY = "sk-ant-api03-fake-key-for-tests-only-0001"  # made up: no test makes a call with it
SIGNER = type("S", (), {"key_pwd": "fake-key-1", "keystore_pwd": "fake-store-1"})()
SUB = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max"}
OUT = {"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty"}
SAVED = {"loggedIn": True, "authMethod": "api_key", "apiKeySource": "/login managed key", "apiProvider": "firstParty"}


def _key_migration(name, login="api_key_env"):
    m = make(name)
    layout.write_record(m, layout.open(m.folder)[1] | {"project": "/p/Cool", "run": {
        "ai": "claude", "login": login, "model": "claude-retired-1", "effort": "medium"}})
    (m.work / "migrated").mkdir(parents=True)
    (m.work / "source").mkdir()
    m.sessions.mkdir()
    return m


def _bin(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return bin_dir


def _claude(tmp_path, monkeypatch, isolated, token=None, plain=None):
    """A stand-in claude: the `--setting-sources ""` status (`token`'s when CLAUDE_CODE_OAUTH_TOKEN reaches it), the
    plain status `plain` (the same by default); each call's argv and cwd recorded."""
    calls = tmp_path / "claude-calls.jsonl"
    stand_in(_bin(tmp_path, monkeypatch) / "claude",
        f"#!{sys.executable}\nimport json, os, sys\n"
        f"open({str(calls)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'cwd': os.getcwd()}}) + '\\n')\n"
        f"iso, token = {json.dumps(isolated)!r}, {json.dumps(token)!r}\n"
        f"plain = {json.dumps(plain if plain is not None else isolated)!r}\n"
        "s = json.loads(token) if 'CLAUDE_CODE_OAUTH_TOKEN' in os.environ and token != 'null' else json.loads(iso)\n"
        "if '--setting-sources' not in sys.argv: s = json.loads(plain)\n"
        "print(json.dumps(s))\nsys.exit(0 if s.get('loggedIn') else 1)\n")
    return calls


def _codex(tmp_path, monkeypatch, words, code):
    """A stand-in codex whose `login status` writes `words` to stderr (as Codex does) and exits `code`."""
    stand_in(_bin(tmp_path, monkeypatch) / "codex", f"#!{sys.executable}\nimport sys\n"
             f"print('WARNING: a helper note', file=sys.stderr)\nprint({words!r}, file=sys.stderr)\nsys.exit({code})\n")


def _kind(b):
    try:
        login = b.live(fresh=True)
    except config.ConfigError as e:
        return e.key
    return (login.how, login.source) if login.ok else "signed out"


@pytest.mark.posix  # the same rule on every system, slow on Windows
def test_the_login_rule_claude(tmp_path, monkeypatch):
    """Claude Code: a subscription wins over an environment key, a key login is a key, else "can't check"."""
    config.config_dir()
    b = ClaudeCode()
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    m = _key_migration("Cool_20261026-100000", login="subscription")
    for isolated, want in ((SUB, ("subscription", "")),  # the key stays out of the round
                           (OUT, ("api_key_env", "env")),
                           ({"loggedIn": True, "authMethod": "third_party", "apiProvider": "bedrock"},
                            "ai.login_unrecognized"),  # the round would go to Bedrock, not where the key bills
                           # a managed env.ANTHROPIC_API_KEY reads the same: named as managed, asked either way
                           ({"loggedIn": True, "authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY",
                             "apiProvider": "firstParty"}, ("api_key_env", "managed"))):
        _claude(tmp_path, monkeypatch, isolated)
        assert _kind(b) == want, isolated
    assert "ANTHROPIC_API_KEY" not in b.env(m)  # the subscription migration's round
    layout.write_record(m, layout.open(m.folder)[1] | {"run": {"ai": "claude", "login": "api_key_env"}})
    assert b.env(m)["ANTHROPIC_API_KEY"] == KEY
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    helper = {"loggedIn": True, "authMethod": "api_key_helper", "apiKeySource": "apiKeyHelper",
              "apiProvider": "firstParty"}
    token = {"loggedIn": True, "authMethod": "oauth_token", "apiProvider": "firstParty"}
    for isolated, plain, want in ((SAVED, None, ("api_key", "saved")), (helper, None, ("api_key", "managed")),
                                  (SAVED, token, ("api_key", "saved")),  # a settings token: the round leaves it out
                                  ({"loggedIn": True, "authMethod": "something_new"}, None, "ai.login_unrecognized"),
                                  (OUT, None, "signed out")):
        _claude(tmp_path, monkeypatch, isolated, plain=plain)
        assert _kind(b) == want, isolated
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fake-oauth-token-1")
    _claude(tmp_path, monkeypatch, OUT, token=token)
    assert _kind(b) == ("token_env", "")
    layout.write_record(m, layout.open(m.folder)[1] | {"run": {"ai": "claude", "login": "token_env"}})
    assert b.env(m)["CLAUDE_CODE_OAUTH_TOKEN"] == "fake-oauth-token-1" and "ANTHROPIC_API_KEY" not in b.env(m)


def test_a_claude_login_set_up_in_its_settings_is_refused(tmp_path, monkeypatch):
    """A Claude login only in the customer's settings, which a round leaves out, is refused at the start."""
    config.config_dir()
    calls = _claude(tmp_path, monkeypatch, OUT, plain={"loggedIn": True, "authMethod": "api_key",
                                                       "apiProvider": "firstParty"})
    assert _kind(ClaudeCode()) == "ai.claude_login_in_settings"
    seen = [json.loads(line) for line in calls.read_text().splitlines()]
    assert len(seen) == 2 and {c["cwd"] for c in seen} == {str(config.config_dir() / "claude-check")}
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://elsewhere.example")  # a provider variable: refused outright
    assert _kind(ClaudeCode()) == "ai.claude_login_in_settings"


def test_a_claude_sign_in_changed_mid_run_stops_before_the_next_round(tmp_path, monkeypatch):
    """A key put in place mid-run on a subscription stops the run before the next round could bill it."""
    config.config_dir()
    m = _key_migration("Cool_20261027-100000", login="subscription")
    b = ClaudeCode()
    _claude(tmp_path, monkeypatch, SUB)
    b.prepare_round(m)  # the same sign-in: the round goes on
    _claude(tmp_path, monkeypatch, SAVED)
    with pytest.raises(config.ConfigError) as e:
        b.prepare_round(m)
    assert e.value.key == "ai.login_changed" and e.value.key in agent_loop.CODEX_CHECK


def test_one_unclear_claude_status_before_a_round_waits_two_end_the_run(tmp_path, monkeypatch):
    """One non-JSON `claude auth status` (an update mid-run) waits and checks again; two in a row end the run."""
    config.config_dir()
    m = _key_migration("Cool_20261027-110000", login="subscription")
    answers = tmp_path / "answers.json"  # each call takes the first answer left: a JSON status, or plain words
    stand_in(_bin(tmp_path, monkeypatch) / "claude", f"#!{sys.executable}\nimport json, sys\np = {str(answers)!r}\n"
             "a = json.load(open(p))\njson.dump(a[1:], open(p, 'w'))\nprint(a[0])\n")
    b, sub = ClaudeCode(), json.dumps(SUB)
    answers.write_text(json.dumps(["Updating...", sub, "Updating...", "Updating..."]))
    with pytest.raises(config.ConfigError) as e:
        b.prepare_round(m)
    assert e.value.key == "ai.check_timeout"  # the loop waits, then checks again
    b.prepare_round(m)
    for want in ("ai.check_timeout", "ai.login_unrecognized"):
        with pytest.raises(config.ConfigError) as e:
            b.prepare_round(m)
        assert e.value.key == want


def test_the_login_rule_codex(tmp_path, monkeypatch):
    """Codex: ChatGPT wins over CODEX_API_KEY (exec would prefer the key), a key login is a key, unknown words can't
    be checked, and harmonify's own builds never get a login variable."""
    config.config_dir()
    b = Codex()
    monkeypatch.setenv("CODEX_API_KEY", "sk-proj-fake-codex-key-0002")
    m = _key_migration("Cool_20261026-110000", login="subscription")
    for words, code, want in (("Logged in using ChatGPT", 0, ("subscription", "")),
                              ("Not logged in", 1, ("api_key_env", "env")),
                              ("Logged in using an API key - sk-pro***0002", 0, ("api_key_env", "env")),
                              ("Signed in with a new method", 0, "ai.login_unrecognized")):
        _codex(tmp_path, monkeypatch, words, code)
        assert _kind(b) == want, words
    assert "CODEX_API_KEY" not in b.env(m)
    layout.write_record(m, layout.open(m.folder)[1] | {"run": {"ai": "gpt", "login": "api_key_env"}})
    assert b.env(m)["CODEX_API_KEY"] == "sk-proj-fake-codex-key-0002" and "CODEX_API_KEY" not in b.tool_env()
    monkeypatch.delenv("CODEX_API_KEY")
    for words, code, want in (("Not logged in", 1, "signed out"),
                              ("Logged in using an API key - sk-pro***0002", 0, ("api_key", "saved"))):
        _codex(tmp_path, monkeypatch, words, code)
        assert _kind(b) == want, words
    monkeypatch.setenv("OPENAI_BASE_URL", "http://elsewhere.example")
    assert _kind(b) == "ai.codex_provider_env"


def test_both_logins_the_setting_chooses(tmp_path, monkeypatch):
    """With both, the subscription is used; `<ai>_login api_key` picks the key after the danger question."""
    config.config_dir()
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    asked = []
    monkeypatch.setattr(terminal, "confirm", lambda q, **kw: asked.append(shown(q, kw)) or True)
    _claude(tmp_path, monkeypatch, SUB)
    _codex(tmp_path, monkeypatch, "Logged in using ChatGPT", 0)
    for b, var in ((ClaudeCode(), "ANTHROPIC_API_KEY"), (Codex(), "CODEX_API_KEY")):
        monkeypatch.setenv(var, "fake-key-for-both-0003")
        m = _key_migration(f"Both{b.name}_20261026-120000", login="subscription")
        assert _kind(b) == ("subscription", "") and b.live().both
        assert var not in b.env(m) and migrate_cli._danger(b, None) is None and not asked
        config.set_value(f"{b.name}_login", "api_key")
        assert _kind(b) == ("api_key_env", "env")
        assert migrate_cli._danger(b, None) == f"{b.name}:api_key_env"
        assert f"harmonify config {b.name}_login subscription" in asked.pop()
        layout.write_record(m, layout.open(m.folder)[1] | {"run": {"ai": b.name, "login": "api_key_env"}})
        assert b.env(m)[var] == "fake-key-for-both-0003"
        monkeypatch.delenv(var)


@pytest.mark.posix  # ZDOTDIR: Windows rounds run Git Bash, never zsh
def test_a_zshenv_export_never_reaches_a_claude_round_command(tmp_path, monkeypatch):
    """A key exported in ~/.zshenv, which zsh runs for every command, is kept out by the round's empty ZDOTDIR."""
    import shutil
    import subprocess

    if (zsh := shutil.which("zsh")) is None:
        pytest.skip("needs zsh")
    (tmp_path / "home").mkdir()
    (tmp_path / "home/.zshenv").write_text("export PROBE_KEY=from-zshenv\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    m = _key_migration("Zsh_20261026-130000", login="subscription")
    out = subprocess.run([zsh, "-c", "echo ${PROBE_KEY:-none}"], env=ClaudeCode().env(m), capture_output=True,
                         encoding="utf-8", timeout=30)
    assert out.stdout.strip() == "none", out


def shown(question, kw):
    """A question block's words: the question, its warnings and what `?` shows."""
    return " ".join([question, *kw.get("warn", ()), kw.get("details", "")])


def test_the_danger_question(monkeypatch):
    """A pay-per-use key is used only after a yes, recorded per migration and asked again when the kind changes."""
    b = ClaudeCode()
    asked = []
    answer = [False]
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda q, **kw: asked.append(shown(q, kw)) or answer[0])
    monkeypatch.setitem(backend._LIVE, "claude", backend.Login(True, "api_key_env", source="env",
                                                               name="ANTHROPIC_API_KEY"))
    with pytest.raises(config.ConfigError) as e:
        migrate_cli._danger(b, None)
    assert e.value.key == "ai.key_danger.stopped"
    assert t("ai.key_fix.own", tool="Claude Code", command="claude auth login") in t(e.value.key, **e.value.params)
    assert "an API key from your environment (ANTHROPIC_API_KEY)" in asked[0]
    answer[0] = True
    assert migrate_cli._danger(b, None) == "claude:api_key_env"
    assert migrate_cli._danger(b, "claude:api_key_env") is None and len(asked) == 2  # recorded: not asked again
    monkeypatch.setitem(backend._LIVE, "claude", backend.Login(True, "api_key", source="saved"))
    assert migrate_cli._danger(b, "claude:api_key_env") == "claude:api_key" and len(asked) == 3  # the kind changed
    assert "an API key saved in Claude Code" in asked[2]
    monkeypatch.setitem(backend._LIVE, "claude", backend.Login(True, "token_env", name="CLAUDE_CODE_OAUTH_TOKEN"))
    assert migrate_cli._danger(b, None) is None and len(asked) == 3  # a subscription token: no question
    monkeypatch.setitem(backend._LIVE, "claude", backend.Login(True, "api_key", source="saved"))
    monkeypatch.setattr(terminal, "is_interactive", lambda: False)
    with pytest.raises(config.ConfigError):  # nobody there to say yes
        migrate_cli._danger(b, None)


def test_the_key_reaches_only_the_ai_tool(tmp_path, monkeypatch):
    """The key reaches only the AI tool, never the agent's build, and is masked wherever harmonify writes it."""
    sdk, jdk = tmp_path / "sdk", tmp_path / "jdk"
    (sdk / "sdk/default").mkdir(parents=True)
    (sdk / "bin").mkdir()
    (jdk / "bin").mkdir(parents=True)
    if os.name == "nt":  # ./hmfy build's child: records its environment in its folder (the build box writes only there)
        (sdk / "bin/ohpm.bat").write_text("@set > child-env\r\n@exit /b 1\r\n", encoding="utf-8")
    else:
        ohpm = sdk / "bin/ohpm"
        ohpm.write_text("#!/bin/sh\nenv > child-env\nexit 1\n")
        ohpm.chmod(0o755)
    config.config_dir()
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(sdk),
                                                                 "java_home": str(jdk)}))
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    other = "sk-proj-not-passed-but-masked-0003"
    monkeypatch.setenv("OPENAI_API_KEY", other)
    m = _key_migration("Cool_20261025-100000")
    echoed = json.dumps({"type": "assistant", "error": "authentication_failed", "message": {"content": [
        {"type": "text", "text": f"API Error: 401 invalid x-api-key {KEY} {other}"}]}})
    # the stand-in claude: its environment, a ./hmfy command, then Claude Code's error echoing the key
    script = f"env > '{(tmp_path / 'claude-env').as_posix()}'; hmfy build >/dev/null 2>&1; echo '{echoed}'; exit 1"
    # only a hang guard: the script ends by itself, but its ./hmfy build starts a real boxed child, which took over
    # 30 s on a busy Windows runner and ended the round as a hang instead of the refusal
    monkeypatch.setattr(agent_loop, "SESSION_SECONDS", 600)
    monkeypatch.setattr(agent_loop, "_before_session", lambda *a: None)
    monkeypatch.setattr(agent_loop.network, "reachable", lambda url: True)
    monkeypatch.setattr(agent_loop.network, "state", lambda url: "ok")
    one_round(monkeypatch)
    record = layout.open(m.folder)[1]
    mask = migrate_cli.build_mask(m, record, SIGNER, [])
    with log.opened(m), masking.activate(mask):
        outcome = agent_loop._sessions(FakeRun(m.work, script), m, "m", (1, "t", "b"), "s", [], "emulator", None,
                                       None, None, ClaudeCode())
    assert outcome[0] == "key-refused"  # with an API key, a refused login is the key
    got = (tmp_path / "claude-env").read_text()
    assert f"ANTHROPIC_API_KEY={KEY}" in got and other not in got
    children = [p.read_text() for p in m.folder.rglob("child-env")]
    if AVAILABLE().ok and not LINKS_BLOCKED():
        [child] = children
        assert "ANTHROPIC_API_KEY" not in child and KEY not in child
    else:  # no sandbox, or signed in through Windows' SSH server (no folder links): `hmfy build`, a process of its
        # own, refuses and builds nothing
        assert children == []
    for root in (m.folder, config.config_dir()):
        for folder, _, names in os.walk(root):
            for name in names:
                data = Path(folder, name).read_bytes()
                assert KEY.encode() not in data and other.encode() not in data, name
    assert "******" in (m.sessions / "1.jsonl").read_text()
    assert all(KEY not in json.dumps(r) for r in records.read(m))


def test_account_endings_and_their_fixes(tmp_path):
    """A refused key, used-up credit and an unusable model, in Claude Code's words, each end the run with its fix."""
    config.config_dir()
    m = _key_migration("Cool_20261025-110000")

    def said(error, text):
        return json.dumps({"type": "assistant", "error": error, "message": {"content": [{"type": "text",
                                                                                       "text": text}]}})

    cases = {
        "key-refused": (said("authentication_failed", "Invalid API key · Fix external API key"),
                        "sign in again with Claude Code: claude auth login"),
        "credit": (said("billing_error", "Credit balance is too low"), "check your credit or spending limit."),
        "model-unavailable": (said("invalid_request", "There's an issue with the selected model (claude-retired-1). "
                                   "It may not exist or you may not have access to it. Run /model to pick a "
                                   "different model."),
                              f"pick another model: harmonify config claude_model <model>\n Then: harmonify migrate {m.name}"),
    }
    stream = tmp_path / "s.jsonl"
    for reason, (line, fix) in cases.items():
        stream.write_text(line + "\n")
        ending, info = endings.classify(stream, 1, endings.ended(stream), lambda: True)
        assert ending == reason, (reason, ending)
        assert fix in "\n".join(migrate_cli.end_screen(State(m), (reason, info["text"])))
    assert "log in again: claude auth login" in "\n".join(migrate_cli.end_screen(State(m), ("logged-out", "x")))
