import json
import sys
from pathlib import Path

import pytest

from harmonify.ai import codex
from harmonify.ai.claude_code import ClaudeCode, rule_glob
from harmonify.system.box import claude_windows as cw
from test_codex import migration, standin  # noqa: F401  (standin is a fixture)


def test_inventory_checks_never_touch_the_work_folder(tmp_path, monkeypatch, standin):  # noqa: F811
    """The list pass's checks clean only their own temp folder, never the folder the pass may write."""
    m = migration(tmp_path)
    m.inventory.mkdir(parents=True)  # made by the inventory's start before any check (make_beneath needs it)
    removed = []
    real = codex.files.remove_tree
    monkeypatch.setattr(codex.files, "remove_tree", lambda root, rel="": removed.append(Path(root, rel)) or real(root, rel))
    c = codex.Codex()
    lim = c.build(m, "inventory")
    c.doctor_read(lim, m, "inventory")
    temp = Path(c._base_env(m, "inventory")["TEMP" if sys.platform == "win32" else "TMPDIR"])
    assert temp in removed
    assert lim.sets["inventory"]["TMP" if sys.platform == "win32" else "TMPDIR"] == str(m.inventory / ".harmonify/tmp")
    assert not any(p.is_relative_to(m.work) or p.is_relative_to(m.inventory) for p in removed), removed
    state = Path(next(a for a in lim.exec_args if a.startswith("sqlite_home=")).split("=", 1)[1].strip('"'))
    for p in (temp, state):
        assert not p.is_relative_to(m.inventory) and not p.is_relative_to(m.work)


def test_the_inventory_session_can_only_read(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/fixed/path")
    m = migration(tmp_path)
    argv = ClaudeCode().inventory_command(m, "m", "medium", "p")
    settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
    allow, deny = settings["permissions"]["allow"], settings["permissions"]["deny"]
    # Read rules, and writing its answer file only: a bare Glob or Grep allow matches every path, so Grep could read
    # any file the denies don't name; a bare Edit or Write deny would beat the answer file's allow
    here = rule_glob(m.inventory)  # its folder's absolute path: ./ follows a cd
    answer = {f"Write({here}/answer.json)", f"Edit({here}/answer.json)"}
    assert answer <= set(allow), allow
    assert all(r.startswith("Read(") and r.endswith(")") for r in set(allow) - answer - {"Bash"}), allow
    assert {"WebSearch", "WebFetch", "Agent"} <= set(deny) and not {"Edit", "Write"} & set(deny)
    # any command in a sandbox, as Codex's pass: Claude Code's on Linux and macOS; on Windows its PowerShell
    # tool in harmonify's box where there is a process container, else none
    assert ("Bash" in deny, "Bash" in allow) == ((True, False) if sys.platform == "win32" else (False, True))
    ps = sys.platform == "win32" and cw.powershell()
    assert ("PowerShell" in deny) is not ps and settings["disableAllHooks"] is not ps
    assert [h["matcher"] for h in settings.get("hooks", {}).get("PreToolUse", [])] == (["PowerShell"] if ps else [])
    assert "--json-schema" not in argv and "--mcp-config" not in argv
    argv = ClaudeCode().inventory_command(m, "m", "medium", "p", goal="INSPECT-GOAL.md", answers="answer-*.json")
    allow = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))["permissions"]["allow"]
    assert {f"Write({here}/answer-*.json)", f"Edit({here}/answer-*.json)"} <= set(allow)
    assert f"Write({here}/answer.json)" not in allow and not [r for r in allow if "(./" in r]
    try:
        env = ClaudeCode()._base_env(m, "inventory")  # never env(): its login lookup would run the real claude
    finally:
        if ps:  # its box (test_box_windows runs one)
            from harmonify.system.box import windows

            windows.end_services("inventory")
    assert "HARMONIFY_AGENT" not in env and env["PATH"] == "/fixed/path"  # no hmfy on the inventory's PATH
    assert (env.get("CLAUDE_CODE_USE_POWERSHELL_TOOL") == "1") is ps


@pytest.mark.posix  # faked darwin imports macrun, which needs fcntl
def test_the_codex_inventory_session_writes_only_in_its_folder(tmp_path, monkeypatch):
    m = migration(tmp_path)
    c = codex.Codex()
    c.current = codex.Limits([], [], {"inventory": {}}, permissions={"inventory": {"filesystem": {str(m.inventory.resolve()): "write"}, "network": {"enabled": False}}})
    for platform in ("linux", "darwin"):
        monkeypatch.setattr(codex.sys, "platform", platform)
        argv = c.inventory_command(m, "m", "medium", "p")
        assert "-s" not in argv and argv[argv.index("--cd") + 1] == str(m.inventory)
        assert 'default_permissions="harmonify-inventory"' in argv
        assert not any("sandbox_workspace_write" in a for a in argv)
        assert "--output-schema" not in argv and "-o" not in argv
        assert not any("auto_compact" in a for a in argv)  # a list pass never compacts mid-read
        dev = next(a for a in c.inventory_command(m, "m", "medium", "p", goal="INSPECT-GOAL.md", answers="answer-*.json")
                   if a.startswith("developer_instructions="))
        assert "INSPECT-GOAL.md" in dev and "answer-*.json" in dev and "INVENTORY-GOAL.md" not in dev
    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(windows, "native_desktop", lambda: "test-station\\codex", raising=False)
    monkeypatch.setattr(mxc, "available", lambda: (True, ""))
    monkeypatch.setattr(codex.sys, "platform", "win32")  # Windows uses explicit MXC too
    argv = c.inventory_command(m, "m", "medium", "p")
    assert 'windows.sandbox="mxc"' in argv and argv[argv.index("--cd") + 1] == str(m.inventory)
    assert not any("sandbox_workspace_write" in a for a in argv)


def test_the_answer_file_is_read_or_none(tmp_path):
    answer, read = tmp_path / "answer.json", ClaudeCode().inventory_answer
    assert read(tmp_path / "s.jsonl", answer) is None  # missing
    answer.write_text('{"rows": [{"name": "Add"', encoding="utf-8")
    assert read(tmp_path / "s.jsonl", answer) is None  # cut off
    answer.write_text('{"rows": [{"name": "Add"}]}', encoding="utf-8")
    assert read(tmp_path / "s.jsonl", answer) == {"rows": [{"name": "Add"}]}
    answer.write_bytes(b'\xef\xbb\xbf{"rows": []}')  # Windows PowerShell 5.1's -Encoding UTF8
    assert read(tmp_path / "s.jsonl", answer) == {"rows": []}
