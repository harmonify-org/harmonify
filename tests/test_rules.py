import json
import os
import re

import pytest

from harmonify import config, signing
from harmonify.ai import claude_code
from harmonify.migration import agent_loop, layout, source_platform
from harmonify.toolchain import huawei


def write_config(**values):
    (config.config_dir() / "config.json").write_text(json.dumps(values))


def test_goal_default_paths(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "hmos-command-line-tools/sdk/default").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(huawei, "_elsewhere", lambda: [home / "hmos-command-line-tools"])  # the home folders' finder
    text = agent_loop.goal_text().decode()
    assert "`~/hmos-command-line-tools/sdk/default/openharmony/ets/`" in text
    assert "`~/hmos-command-line-tools/sdk/default/hms/ets/`" in text
    assert "{harmonyos_sdk}" not in text and "{tools_api_line}" not in text
    assert "deviceInfo.sdkApiVersion >= N" in text
    write_config(harmonyos_tools_dir=str(tmp_path / "tools"))
    (tmp_path / "tools/sdk/default").mkdir(parents=True)
    (tmp_path / "tools/sdk/default/sdk-pkg.json").write_text('{"data": {"apiVersion": "21"}}')
    text = agent_loop.goal_text().decode()
    assert "don't exist in these tools" in text and "deviceInfo.sdkApiVersion >= N" not in text
    assert "{glass}" not in text and "systemMaterial" not in text  # tools without the glass material: no word of it
    (tmp_path / "tools/sdk/default/sdk-pkg.json").write_text('{"data": {"apiVersion": "24"}}')
    text = agent_loop.goal_text().decode()  # today's tools: newer than the app's lowest, older than the material
    assert "deviceInfo.sdkApiVersion >= N" in text and "systemMaterial" not in text and "apiAvailable" not in text
    (tmp_path / "tools/sdk/default/sdk-pkg.json").write_text('{"data": {"apiVersion": "26"}}')
    for platform, original in ((None, True), ("ios", True), ("ios", False)):
        text = agent_loop.goal_text(platform, original=original).decode()
        assert "systemMaterial" in text and "deviceInfo.apiAvailable('26.0.0')" in text and "{glass" not in text
    assert "lowest iOS is 26" in text and "lowest iOS is 26" not in agent_loop.goal_text("ios").decode()  # no original
    text = agent_loop.goal_text(mn=26).decode()  # nothing newer than the app's lowest: no check, none asked for
    assert "systemMaterial" in text and "apiAvailable" not in text and "guarded as above" not in text
    (tmp_path / "tools/sdk/default/sdk-pkg.json").unlink()
    text = agent_loop.goal_text().decode()  # outside the home folder: the absolute path
    assert f"`{tmp_path.as_posix()}/tools/sdk/default/openharmony/ets/`" in text and "~/hmos" not in text


def rule(p):
    """An absolute rule path as Claude Code matches it: //home/a; on Windows C:\\a is //c/a."""
    p = str(p)
    return "//" + (p[0].lower() + p[2:].replace("\\", "/") if os.name == "nt" else p.lstrip("/"))


def test_rule_flags_exact(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", f"{tmp_path}/sub/../config")  # a rule with `..` would never match
    write_config(harmonyos_tools_dir=str(tmp_path / "tools"))
    cfg, tools, project = rule(tmp_path / "config"), rule(tmp_path / "tools"), "//h/.claude/projects/-w"
    allow, deny = claude_code.rule_flags(project)
    assert allow == [f"Read({tools}/sdk/**)", f"Read({project}/*/tool-results/**)"]
    assert deny == [
        "Agent", "Task", f"Read({project}/*.jsonl)", f"Read({project}/memory/**)", f"Read({project}/*/subagents/**)",
        f"Read({project}/*/workflows/**)", f"Read({rule(signing.signing_dir())}/**)", f"Read({cfg}/config.json)",
        f"Read({cfg}/*.json)", f"Read({cfg}/locks/**)", "Read(~/.claude/.credentials.json)", "Read(~/.claude.json)",
        "Read(~/.claude/history.jsonl)", "Read(~/.claude/tasks/**)", "Read(~/.claude/teams/**)",
        "Read(~/.claude/backups/**)", "Read(~/.ssh/**)",
    ]
    # the static settings hold no machine path: a single leading / would be relative, // absolute
    rules = json.loads((agent_loop.PKG / "ai/claude_code/settings.json").read_text())["permissions"]
    assert not [r for r in rules["allow"] + rules["deny"] if "(/" in r or "(~" in r]
    write_config(harmonyos_tools_dir=str(tmp_path / "too*ls"))  # would widen the SDK allow
    with pytest.raises(SystemExit):
        claude_code.rule_flags(project)


def test_session_command_carries_rule_flags(tmp_path):
    """The round's machine-path rules go into its own settings file beside the static ones, never on argv."""
    write_config(harmonyos_tools_dir=str(tmp_path / "tools"))
    allow, deny = claude_code.session_rules("//p")
    path = claude_code.round_settings(tmp_path / "s", "settings.json", allow, deny, tmp_path / "w(o)rk[1]")
    cmd = claude_code.session_command("claude", "m", "medium", path)
    static = json.loads((agent_loop.PKG / "ai/claude_code/settings.json").read_text())
    rules = json.loads(path.read_text())
    # a rule on ./ gets the session's folder (./ follows a cd): parentheses as written, brackets as * (a glob)
    here = claude_code.rule_path(tmp_path) + "/w(o)rk*1*"
    static["permissions"]["allow"] = [f"Read({here}/**)" if r == "Read(./**)" else f"Edit({here}/**)"
                                      if r == "Edit(./**)" else r for r in static["permissions"]["allow"]]
    static["permissions"]["deny"] = [f"Edit({here}/source/**)" if r == "Edit(./source/**)" else r
                                     for r in static["permissions"]["deny"]]
    want, unwanted = static["permissions"]["allow"] + allow, static["permissions"]["deny"] + deny
    if os.name == "nt":  # the round's commands only as harmonify's hook rewrites them (claude_windows.settings)
        from harmonify.system.box import claude_windows

        want = [a for a in want if a != "Bash" and not a.startswith("Bash(")]
        if claude_windows.powershell():  # Claude Code's PowerShell tool into the process container, Bash off
            unwanted = [d for d in unwanted if d != claude_windows.TOOL] + ["Bash"]
        else:
            want += [f"Bash({claude_windows.COMMAND}:*)"]
    assert rules["permissions"]["allow"] == want
    assert rules["permissions"]["deny"] == unwanted
    assert ("PowerShell" in deny) == (os.name == "nt")
    assert cmd[cmd.index("--settings") + 1] == str(path) and not any(a.startswith("Read(") for a in cmd)
    assert cmd[cmd.index("--effort") + 1] == "medium"


def test_only_harmonifys_add_ons_reach_a_claude_round(tmp_path, monkeypatch):
    """Only harmonify's add-ons reach a Claude round; the customer's Claude Code folder is denied wherever it is kept."""
    write_config(harmonyos_tools_dir=str(tmp_path / "tools"))
    settings = json.loads((agent_loop.PKG / "ai/claude_code/settings.json").read_text())
    assert settings["disableAllHooks"] is True and settings["syncClaudeAiPlugins"] is False
    assert "--disable-slash-commands" in claude_code.session_command("claude", "m", "medium", tmp_path / "s.json")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "own-claude"))
    deny = claude_code.rule_flags("//p")[1]
    assert f"Read({rule(tmp_path / 'own-claude')}/.credentials.json)" in deny
    assert claude_code.projects_folder(tmp_path / "w").startswith(rule(tmp_path / "own-claude/projects") + "/")


GOALS = ("goal.md", "goal-own.md", "inventory-goal.md", "inspect-goal.md")
ANDROID_WORDS = ("android", "emulator", "apk", "gradle", "kotlin", "manifest", "sharedpreferences", "room/sqlite",
                 "package name", "adb", "google", "activity", "intent", "launcher")


def _filled(name, platform):
    # {per_row}: the list's grain, 3 for every app that fits, filled by the inventory as it starts a pass
    return source_platform.fill((agent_loop.PKG / "agent" / name).read_text(encoding="utf-8"), platform).replace(
        "{per_row}", "3")


def test_goal_for_ios_has_no_android_words():
    for name in GOALS:
        text = _filled(name, "ios")
        assert not [w for w in ANDROID_WORDS if re.search(rf"\b{w}", text.lower())], name  # MapKit holds "apk"
        left = set(re.findall(r"\{(\w+)\}", text))
        assert "—" not in text and left <= {"tools_api_line", "harmonyos_sdk", "source", "migrated", "description",
                                             "min_api", "bundle", "left_out", "glass"}, name
    assert source_platform.words("ios").keys() == source_platform.words("android").keys()


def test_goal_file_follows_the_record(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_loop, "goal_text", lambda platform=None, mn=21, original=True: f"goal for {platform}".encode())
    m = layout.Migration(tmp_path / "App")
    m.records.mkdir(parents=True)
    m.work.mkdir()
    # a record made before the field: Android, for GOAL.md and hmfy's src-* backend alike
    assert agent_loop.write_agent_files(m.work, source_device="emulator")["HARMONIFY_SOURCE_PLATFORM"] == "android"
    assert (m.work / "GOAL.md").read_text() == "goal for android"
    layout.write_record(m, {"format": layout.FORMAT, "source_platform": "ios"})
    assert agent_loop.write_agent_files(m.work, source_device="emulator")["HARMONIFY_SOURCE_PLATFORM"] == "ios"
    assert (m.work / "GOAL.md").read_text() == "goal for ios"
    agent_loop.write_agent_files(m.work, source_device="emulator", platform="android")  # scaffold: before the record
    assert (m.work / "GOAL.md").read_text() == "goal for android"
    # a given test account is said, and its server is the AI's to type; without an account the goal is as before
    layout.write_record(m, {"format": layout.FORMAT, "answers": {"test_account": "given"}})
    agent_loop.write_agent_files(m.work, source_device="emulator")
    assert "The user gave a test account" in (goal := (m.work / "GOAL.md").read_text()) and "server" not in goal
    layout.write_record(m, {"format": layout.FORMAT, "answers": {"test_account": "given", "test_server": "https://a.example/x"}})
    agent_loop.write_agent_files(m.work, source_device="emulator")
    assert "The user gave a test account" in (goal := (m.work / "GOAL.md").read_text()) and "https://a.example/x" in goal
    one = {"test_account": "given", "test_accounts": [{"label": "NewsBlur", "server": ""}]}  # what it's for
    layout.write_record(m, {"format": layout.FORMAT, "answers": one})
    agent_loop.write_agent_files(m.work, source_device="emulator")
    assert 'a test account for this app, for "NewsBlur".' in (goal := (m.work / "GOAL.md").read_text())
    assert "asks to sign in to it," in goal  # never typed into another service's sign-in
    assert "put its number last" not in goal  # one account: no numbers
    two = {"test_account": "given", "test_accounts": [{"label": "NewsBlur", "server": ""},
                                                      {"label": "", "server": "https://rss.example"}]}
    layout.write_record(m, {"format": layout.FORMAT, "answers": two})
    agent_loop.write_agent_files(m.work, source_device="emulator")
    goal = (m.work / "GOAL.md").read_text()
    assert "The user gave 2 test accounts for this app:" in goal and '1. "NewsBlur"\n' in goal
    assert "2. (no use given), server `https://rss.example`" in goal and "`hmfy type-account user X Y 2`" in goal
    assert "type that account's server yourself" in goal
    layout.write_record(m, {"format": layout.FORMAT, "answers": {"test_account": "none", "test_server": "https://a.example/x"}})
    agent_loop.write_agent_files(m.work, source_device="emulator")
    assert (m.work / "GOAL.md").read_text() == "goal for android"


@pytest.mark.parametrize("platform, claim", [("ios", "installed in the iOS Simulator"),
                                             ("android", "installed on an Android device")])
def test_the_goal_of_a_run_without_the_original_app_says_so(platform, claim):
    """A run without the original app never says it is installed; a run with the original reads as before."""
    text = (agent_loop.PKG / "agent/goal.md").read_text(encoding="utf-8")
    with_app = source_platform.fill(text, platform)
    without = source_platform.fill(text, platform, original=False)
    assert claim in with_app and claim not in without
    assert "A row only such a command could check" not in without  # a rule that made the AI block rows
    assert not re.findall(r"\{\w+_none\}", with_app + without)


def test_the_ios_goal_offers_only_the_original_commands_that_work_on_ios():
    """Every `hmfy src-...` the iOS goal file offers runs on iOS; the ones still to come are said to be missing."""
    from harmonify.agent.hmfy import ios

    goal = _filled("goal.md", "ios")
    offered = set(re.findall(r"hmfy (src-[a-z-]+)", goal))
    handlers = ios.commands([])
    missing = {c for c in offered if c not in handlers}
    assert missing == {c for c in offered if f"has no `hmfy {c}` yet" in goal}, missing


def test_goal_asks_for_the_migrations_language(tmp_path):
    """GOAL.md of a migration started in Chinese asks for the owner's texts in Chinese; others get today's goal."""
    from harmonify.migration.layout import Migration

    write_config(harmonyos_tools_dir=str(tmp_path / "tools"))
    (tmp_path / "tools/sdk/default").mkdir(parents=True)

    def goal(**extra):
        m = Migration(tmp_path / f"App_{len(extra)}{extra.get('language', '')}")
        m.records.mkdir(parents=True)
        layout.write_record(m, {"format": layout.FORMAT, "id": "0" * 32, "app": "App", "created": "2026-12-09T10:00:00Z"}
                            | extra)
        return agent_loop.goal_file(m, "ios").decode()

    old, en, zh = goal(), goal(language="en"), goal(language="zh")
    assert old == en == agent_loop.goal_text("ios").decode()
    assert zh.startswith(en) and len(zh) > len(en)
    assert goal(language="fr") == en  # only a language harmonify has
