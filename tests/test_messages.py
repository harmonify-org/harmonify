import json
import os
import re
import string
import subprocess
import sys
from pathlib import Path

import pytest

import harmonify
from harmonify import config, messages
from harmonify.messages import en, zh

from test_relay import make_relay, work  # noqa: F401  (work is a fixture)

LOCALE_VARS = ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG")


def _fields(text):
    return {f for _, f, _, _ in string.Formatter().parse(text) if f is not None}


def test_catalogues_match():
    """A key or {placeholder} missing in one language is a KeyError when that text prints."""
    assert en.TEXT.keys() == zh.TEXT.keys()
    for key in en.TEXT:
        assert _fields(en.TEXT[key]) == _fields(zh.TEXT[key]), key
    for key, text in [*en.TEXT.items(), *zh.TEXT.items()]:
        assert "—" not in text, text  # no em dash
        assert "apple" not in text.lower() or "macos" in key, key  # no banned vendor name, but on macOS


@pytest.mark.parametrize("key,english,chinese", [
    ("consent.merged.works.gpt", "through your own {tool} and your {account} plan", "您自己的 {tool} 和 {account} 套餐"),
    ("consent.merged.works.gpt.key", "through your own {tool}, billed to your API key", "费用计入您的 API 密钥"),
    ("ack.short.rights.gpt", "every build of its code in harmonify's", "它所写代码的每次构建都在 harmonify 的沙箱中"),
    ("consent.names.gpt", "What the AI reads while it works goes to {provider}", "AI 工作时读取的内容会发送给 {provider}"),
    ("ack.rights.gpt", "stops if it isn't working", "沙箱不正常就会停止"),
    ("setup.ai.codex_sandbox", "never runs the AI without it", "没有沙箱绝不运行 AI"),
    ("ai.codex_sandbox_ready", "checks it before every session", "会在每次会话前检查它"),
    ("ai.codex_sandbox_failed", "stopped this migration because its sandbox check failed", "沙箱检查失败"),
    ("ai.codex_check.tools", "couldn't read the round's values or use its command channel", "无法读取本轮的配置值"),
])
def test_approved_calm_gpt_keys(key, english, chinese):
    """The approved GPT protections and stop message stay in both catalogues."""
    assert english in en.TEXT[key]
    assert chinese in zh.TEXT[key]
    if key in ("consent.names.gpt", "ack.rights.gpt"):
        # Other migrations' ordinary work remains readable; only their private subtrees are hidden.
        assert "your other migrations" not in en.TEXT[key]
        assert "您的其他迁移" not in zh.TEXT[key]


def test_every_text_the_code_names_exists():
    """Every key the code names has a text, else printing it crashes; zh is covered by the catalogues matching."""
    used = set()
    for path in Path(harmonify.__file__).parent.rglob("*.py"):
        used |= set(re.findall(r"""\b(?:t|Key|keyed)\(\s*["']([a-z_][\w.-]+)["']""", path.read_text(encoding="utf-8")))
    assert used and not used - en.TEXT.keys(), sorted(used - en.TEXT.keys())


def test_windows_texts_name_no_setting_windows_refuses():
    """No Windows text sends the user to change the migrations or tool folders, which Windows can't change."""
    keys = [k for k in en.TEXT if k.endswith(".windows")] + ["download.too_long"]
    refused = re.compile(r"migrations_dir|tools_dir|another migrations folder|shorter tool folder")
    assert not [k for k in keys if refused.search(en.TEXT[k])]


@pytest.mark.windows
def test_windows_display_language(monkeypatch):
    """With no LANG or LC_* (a normal Windows window), Windows' display language picks the texts."""
    from harmonify.system import win32

    for var in LOCALE_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(win32, "ui_language", lambda: 0x0804)  # Simplified Chinese
    assert messages.detected() == "zh"
    monkeypatch.setattr(win32, "ui_language", lambda: 0x0404)  # Traditional: English until it has its own texts
    assert messages.detected() == "en"


def _env(tmp_path, **more):
    env = {k: v for k, v in os.environ.items() if k not in LOCALE_VARS and k != "PYTHONIOENCODING"}
    # HOME and PATH: no tools folder found in the real home or through an hvigorw on PATH
    return env | {"HOME": str(tmp_path / "home"), "PATH": os.defpath} | more


def test_help_never_crashes(tmp_path):
    """Help prints whatever the config, the terminal's encoding and the locale; Traditional Chinese gets English."""
    cfg = config.config_dir() / "config.json"
    cases = [  # (config.json, environment, what the first line starts with)
        ("{broken", {"LANG": "zh_CN.UTF-8"}, "用法"),
        ("", {"LANG": "zh_CN.UTF-8", "PYTHONIOENCODING": "ascii"}, "??"),
        ("", {"LANG": "zh_TW.UTF-8"}, "Usage:"),
        ("", {"LANGUAGE": "zh_Hant_HK:zh_CN", "LANG": "zh_CN.UTF-8"}, "Usage:"),
        (json.dumps({"language": "en"}), {"LANG": "zh_CN.UTF-8"}, "Usage:"),
    ]
    for text, env, first in cases:
        cfg.write_text(text) if text else cfg.unlink(missing_ok=True)
        if os.name == "nt":  # a pipe there takes the ANSI code page unless told otherwise
            env = {"PYTHONIOENCODING": "utf-8"} | env
        r = subprocess.run([sys.executable, "-m", "harmonify", "help"], cwd=tmp_path, env=_env(tmp_path, **env),
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        out = r.stdout.decode("utf-8")
        assert r.returncode == 0 and out.startswith(first), (env, out, r.stderr)


def test_help_flag_on_any_command_shows_its_help(capsys):
    from harmonify import cli

    for word in cli.COMMANDS:
        assert cli.main(["help", word]) == 0
        expected = capsys.readouterr().out
        for args in ([word, "--help"], [word, "-h"], [word, "x", "--help"]):  # never runs the command
            assert cli.main(args) == 0 and capsys.readouterr().out == expected, args


def test_every_setting_is_listed_with_its_values(capsys):
    """`harmonify help config` and the guide name every setting, and the help says what each takes, so no one has to
    remember the keys or their values."""
    from harmonify import cli

    assert cli.main(["help", "config"]) == 0
    out = capsys.readouterr().out
    guide = (Path(__file__).parents[1] / "docs/guide.md").read_text(encoding="utf-8")
    listed = {words[0]: words[1:] for line in out.splitlines() if (words := line.split())}
    for key in config.SETTINGS:
        assert listed.get(key), key  # the setting's line, with what it takes
        assert f"| `{key}` |" in guide, key


def test_agent_tool_stays_english(tmp_path):
    """hmfy's text goes to the agent: English, byte-identical, whatever the user's language."""
    hmfy = ("import os, runpy; from harmonify.toolchain import huawei; huawei.MAC_DEVECO = huawei.Path(os.devnull); "
            "runpy.run_module('harmonify.agent.hmfy', run_name='__main__')")  # nor an installed DevEco Studio
    r = subprocess.run([sys.executable, "-I", "-c", hmfy, "grep", "x"], cwd=tmp_path,
                       env=_env(tmp_path, LANG="zh_CN.UTF-8"), capture_output=True, timeout=60)
    expected = f"HarmonyOS command line tools not found: set harmonyos_tools_dir in {config.config_file()}\n"
    got = r.stderr.replace(b"\r\n", b"\n") if os.name == "nt" else r.stderr  # line endings: the launcher's part
    assert r.returncode == 1 and got == expected.encode(), r.stderr


def test_relay_reply_stays_english(tmp_path, work, monkeypatch):  # noqa: F811
    """A keyed ConfigError inside the install (here the hdc lookup) reaches the agent through `.code`: English."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    messages.language.cache_clear()
    assert messages.language() == "zh"
    r, _ = make_relay(tmp_path, work, None)  # the real hdc lookup, no server running
    reply = json.loads(r.reply(b'{"token": "%s", "request": "install"}\n' % r.token.encode()))
    expected = f"HarmonyOS command line tools not found: set harmonyos_tools_dir in {config.config_file()}"
    assert reply == {"ok": False, "text": expected}


def test_a_script_decides_chinese_before_the_region():
    """A Simplified Chinese script picks zh whatever the region; Traditional Chinese, or its region alone, stays English."""
    from harmonify import messages

    assert [messages._from_locale(n) for n in ("zh-Hans-HK", "zh-Hans-MO", "zh_CN.UTF-8", "zh-Hans")] == ["zh"] * 4
    assert [messages._from_locale(n) for n in ("zh-Hant-CN", "zh-Hant", "zh_TW.UTF-8", "zh_HK", "en-TR")] == ["en"] * 5


def test_a_shortened_text_keeps_a_start_and_says_it_was_cut():
    """Cut at a word where there is one; a text with no space early enough (Chinese, a long path) at a character."""
    assert messages.shortened("one two three", 300) == "one two three"
    # no cache: every error and AI reason it cuts would stay until the process ends; render's own lookup keeps its own
    assert not hasattr(messages.shortened, "cache_info") and hasattr(messages._shown_as_repr, "cache_info")
    text = "the library was removed" + " and mirror" * 40
    words = messages.shortened(text, 60)
    assert len(words) <= 60 and words.endswith("…") and text.startswith(words[:-1]) and text[len(words) - 1] == " "
    for text in ("项目依赖无法下载，构建所需的资源不存在。" * 16, "/" + "a" * 400 + " end"):
        cut = messages.shortened(text, 300)
        assert len(cut) == 300 and cut.endswith("…") and text.startswith(cut[:-1])
