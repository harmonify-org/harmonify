"""`harmonify config`'s settings screen (one list drawn in place), its model and AI tool screens, and the model lists."""

import functools
import json
import re
import subprocess
import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest

from harmonify import config, terminal
from harmonify.ai import backend, claude_code, codex
from harmonify.ai.claude_code import ClaudeCode
from harmonify.cli import config as config_cli
from harmonify.messages import t

from test_terminal import fake_keys

FAST_PROBE = codex.fast_probe  # the real one

LEVELS = [{"effort": e} for e in ("low", "medium", "high", "xhigh", "max", "ultra")]
LISTED = {"models": [
    {"slug": "gpt-b", "visibility": "list", "priority": 2, "supported_reasoning_levels": LEVELS},
    {"slug": "gpt-a", "visibility": "list", "priority": 1, "supported_reasoning_levels": LEVELS},
    {"slug": "gpt-hidden", "visibility": "hide", "priority": 0, "supported_reasoning_levels": LEVELS},
    {"slug": "gpt-old", "visibility": "list", "priority": 9, "supported_reasoning_levels": LEVELS[:4]},
]}


def to(key):
    """The Downs from the list's first row to `key`'s."""
    return ["down"] * [k for tab in config_cli.TABS for k in config_cli._keys(tab)].index(key)


def fake_codex(monkeypatch, tmp_path, answers):
    """Codex found, and `codex debug models [--bundled]` answering from `answers` ("live"/"bundled": stdout text, or
    an exception to raise); nothing else is ever run."""
    monkeypatch.setattr(codex.Codex, "program", lambda self: tmp_path / "codex")
    ran = []

    def run(argv, env, cwd=None, timeout=codex.TIMEOUT):
        assert argv[1:3] == ["debug", "models"], argv
        which = "bundled" if "--bundled" in argv else "live"
        ran.append(which)
        out = answers.get(which, "")
        if isinstance(out, BaseException):
            raise out
        return subprocess.CompletedProcess(argv, 0 if out else 1, out, "")

    monkeypatch.setattr(codex, "_run", run)
    return ran


def fake_claude(monkeypatch, tmp_path, answer):
    """Claude Code found, and its `initialize` reply `answer` (stdout text, or an exception to raise)."""
    monkeypatch.setattr(ClaudeCode, "program", lambda self: tmp_path / "claude")
    monkeypatch.setattr(ClaudeCode, "env", lambda self, m: {})

    def run(argv, **kw):
        asked = json.loads(kw["input"])
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
        assert settings["disableAllHooks"] and not settings["syncClaudeAiPlugins"]  # no plugin of the customer's runs
        assert asked["type"] == "control_request" and asked["request"] == {"subtype": "initialize"}, asked  # no prompt
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, 0, answer, "")

    monkeypatch.setattr(claude_code.subprocess, "run", run)


def initialized(*models):
    """Claude Code's reply to `initialize`, naming `models`."""
    return "\n".join(map(json.dumps, [{"type": "system", "subtype": "status"}, {
        "type": "control_response", "response": {"subtype": "success", "response": {"models": list(models)}}}]))


def test_without_a_terminal_config_lists_every_setting_as_before(capsys, monkeypatch):
    """Without a terminal, config prints one `KEY = VALUE (source)` line per setting, for scripts."""
    monkeypatch.setitem(config.SETTINGS, "ai", replace(config.SETTINGS["ai"], find=lambda: ("gpt", "default")))
    assert config_cli.run(["claude_model", "my-own-model"]) == 0
    assert config_cli.run(["gpt_effort", "high"]) == 0
    capsys.readouterr()
    assert config_cli.run([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(" ", 1)[0] for line in lines] == list(config.SETTINGS)
    assert "claude_model = my-own-model (set by you)" in lines and "gpt_effort = high (set by you)" in lines
    assert "android_sdk_dir = not found" in lines
    assert "ai = gpt (default)" in lines and "question_timeout = 5 (default)" in lines


def test_every_setting_has_its_line_also_one_a_mac_has_only(monkeypatch):
    """Every setting has its description line, also Your apps, which only a Mac has."""
    monkeypatch.setitem(config.SETTINGS, "source_apps", config.SOURCE_APPS_SETTING)
    assert all(config_cli._about(key) for key in config.SETTINGS)


def test_the_screen_is_redrawn_in_place_never_printed_below_itself(monkeypatch):
    """Every draw clears and draws the whole screen; a change shows on the same screen with its result line, and
    closing leaves nothing behind."""
    monkeypatch.setenv("NO_COLOR", "1")  # the cursor's ">" and the "(changed)" mark, as a terminal without colour
    frames = fake_keys(monkeypatch, [*to("claude_effort"), "enter", "down", "enter", "esc"])
    raw = []
    write = sys.stdout.write
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(write=lambda s: (raw.append(s), write(s))[1],
                                                             flush=lambda: None))
    assert config_cli.run([]) == 0
    assert config.get("claude_effort") == ("high", "set")
    out = "".join(raw)
    assert out.startswith(terminal.CLEAR) and out.endswith(terminal.CLEAR)  # nothing before the first, nothing left
    assert all(sum(line.startswith(t("config.list.search")) for line in f) <= 1 for f in frames)  # one list a draw
    assert any(t("config.ask.effort") in line for f in frames for line in f)  # its own screen: the model's efforts
    after = next(f for f in frames if t("config.saved", label=t("config.label.claude_effort"), value="high") in f)
    name = config_cli._name("claude_effort")
    assert any(line.startswith(f">{name}") and line.endswith("high  (changed)") for line in after), after
    assert frames[-1] == [""]


def test_claudes_model_list_comes_from_claude_code(monkeypatch, tmp_path):
    """Each model once, by its exact version, and a saved alias; harmonify's own default first though Claude Code has
    a newer one. Then the last good list when Claude Code can't answer."""
    b, default = ClaudeCode(), backend.DEFAULTS["claude"][0]
    levels = ["low", "medium", "high"]
    fake_claude(monkeypatch, tmp_path, OSError())
    models, said = b.models()  # nothing kept yet
    assert [m.name for m in models] == [default, *b.aliases] and models[0].default
    assert said == t("config.models.not_fetched", tool=b.tool)
    fake_claude(monkeypatch, tmp_path, initialized(
        {"value": "default", "resolvedModel": "claude-opus-9-1", "supportedEffortLevels": levels},
        {"value": "opus", "resolvedModel": "claude-opus-9-1", "supportedEffortLevels": levels},
        {"value": "fable[1m]", "resolvedModel": "claude-fable-9[1m]"},
        {"value": "claude-opus-4-6", "resolvedModel": "claude-opus-4-6", "overflow": True},
        {"value": 3}, "?"))
    assert [m.name for m in b.models()[0]] == [default, "claude-opus-9-1", "claude-fable-9"]
    config.set_value("claude_model", "opus")
    models, said = b.models()
    assert [(m.name, m.default) for m in models] == [
        (default, True), ("claude-opus-9-1", False), ("opus", False), ("claude-fable-9", False)] and not said
    assert models[1].efforts == tuple(levels) and models[3].efforts == b.efforts  # none said: all of them
    for bad in ("not json", initialized(), json.dumps({"type": "control_response", "response": 3}),
                subprocess.TimeoutExpired("c", 1)):
        fake_claude(monkeypatch, tmp_path, bad)
        kept, said = b.models()
        assert kept == models and said == t("config.models.not_fetched", tool=b.tool), bad


def test_codex_model_list_and_its_fallbacks(monkeypatch, tmp_path):
    b = codex.Codex()
    # signed out, Codex quietly gives its bundled list as the fresh one: said as such, and never kept
    fake_codex(monkeypatch, tmp_path, {"live": json.dumps(LISTED), "bundled": json.dumps(LISTED)})
    assert b.models()[1] == t("config.models.not_fetched", tool=b.tool)
    assert not (config.config_path() / b.models_file).exists()
    (config.config_dir() / b.models_file).write_text("{broken")  # repaired by the next fresh list
    ran = fake_codex(monkeypatch, tmp_path, {"live": json.dumps(LISTED)})
    models, said = b.models()
    default = backend.DEFAULTS["gpt"][0]  # first though Codex puts another there, or doesn't list it
    assert [(m.name, m.default) for m in models] == [
        (default, True), ("gpt-a", False), ("gpt-b", False), ("gpt-old", False)]
    assert models[1].efforts == b.efforts and models[3].efforts[-1] == "xhigh"  # ultra isn't harmonify's word
    assert not said and ran == ["live", "bundled"]
    assert json.loads((config.config_dir() / b.models_file).read_text())["models"][0]["name"] == "gpt-a"
    # offline: the list Codex shipped with; an unknown shape counts as no list, never a crash
    for live in ("not json", json.dumps([1, 2]), json.dumps({"models": {"a": 1}}), subprocess.TimeoutExpired("c", 1)):
        fake_codex(monkeypatch, tmp_path, {"live": live, "bundled": json.dumps(LISTED)})
        assert b.models() == (models, t("config.models.not_fetched", tool=b.tool)), live
    # both fail: the last fresh list
    fake_codex(monkeypatch, tmp_path, {"live": OSError(), "bundled": "{}"})
    kept, said = b.models()
    assert kept == models and said == t("config.models.not_fetched", tool=b.tool)
    # one an older harmonify kept marks Codex's first as recommended
    (config.config_dir() / b.models_file).write_text(json.dumps({"date": "2026-12-01", "models": [
        {"name": "gpt-a", "efforts": ["low"], "recommended": True},
        {"name": default, "efforts": ["low"], "recommended": False}]}))
    assert [(m.name, m.default) for m in b.models()[0]] == [(default, True), ("gpt-a", False)]
    assert b.models()[0][0].efforts == ("low",)  # the default's own levels, as listed
    (config.config_dir() / b.models_file).write_text('{"models": 3}')
    models, said = b.models()
    assert [m.name for m in models] == [default] and said == t("config.models.not_fetched", tool=b.tool)


def test_a_picked_model_lowers_an_effort_it_doesnt_take(monkeypatch, tmp_path):
    fake_codex(monkeypatch, tmp_path, {"live": json.dumps(LISTED)})
    config.set_value("gpt_model", "gpt-a")
    config.set_value("gpt_effort", "max")
    config_cli._lists.clear()
    frames = fake_keys(monkeypatch, ["down", "down", "enter"])  # from gpt-a, the second row
    with terminal.framed("H", "Esc: back"):
        config_cli._pick_model("gpt")
        said = list(terminal._notes)
    assert config.get("gpt_model")[0] == "gpt-old" and config.get("gpt_effort") == ("xhigh", "set")
    assert any(t("config.effort_lowered", model="gpt-old", old="max", new="xhigh") == n[0] for n in said)
    shown = [line.split()[-2:] for line in frames[-1] if "gpt-" in line]  # names only, and which is the default
    assert shown == [[backend.DEFAULTS["gpt"][0], "default"], ["2", "gpt-a"], ["3", "gpt-b"], ["4", "gpt-old"]], frames[-1]


def test_picking_fable_says_it_may_cost_extra(monkeypatch, tmp_path):
    fake_claude(monkeypatch, tmp_path, initialized({"value": "fable", "resolvedModel": "claude-fable-9"}))
    config_cli._lists.clear()
    fake_keys(monkeypatch, ["down", "enter"])
    with terminal.framed("H", "Esc: back"):
        config_cli._pick_model("claude")
        said = [n[0] for n in terminal._notes]
    assert config.get("claude_model")[0] == "claude-fable-9" and t("config.model_note.fable") in said


def test_a_saved_model_the_list_lacks_stays(monkeypatch, tmp_path):
    fake_codex(monkeypatch, tmp_path, {"bundled": json.dumps(LISTED)})
    config.set_value("gpt_model", "gpt-mine")
    config_cli._lists.clear()
    frames = fake_keys(monkeypatch, ["enter"])  # the saved one is selected: Enter keeps it
    with terminal.framed("H", "Esc: back"):
        config_cli._pick_model("gpt")
    assert config.get("gpt_model") == ("gpt-mine", "set")
    assert any(line.startswith("> 5  gpt-mine") and t("config.models.not_listed") in line for line in frames[-1])
    assert t("config.models.not_fetched", tool="Codex") in frames[-1]


def test_switching_to_a_tool_stopped_halfway_changes_nothing(monkeypatch):
    """Claude Code isn't installed: picking it offers its installer; No stops there, and the AI stays GPT."""
    config.set_value("ai", "gpt")
    from harmonify.setup import ai as setup_ai

    monkeypatch.setattr(setup_ai.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError(a)))
    frames = fake_keys(monkeypatch, ["down", "enter", "down", "enter"])  # Claude, then No to the install
    with terminal.framed("H", "Esc: back"):
        config_cli._pick_ai()
        said = [n[0] for n in terminal._notes]
    assert config.get("ai") == ("gpt", "set")
    assert t("config.ai.unchanged", value=t("config.value.gpt")) in said
    assert any(t("config.ai.state.missing") in line for line in frames[0])
    assert not Path(config.config_dir() / "consent").exists()


def test_a_long_path_keeps_its_first_folder_and_its_end():
    """Folders that start alike stay apart on the settings screen; CJK counts 2 columns."""
    path = "/home/me/dev/app-migrations/tmp/harmonify-ux/home/HarmonifyProjects"
    cut = terminal.middle(path, 40)
    assert cut.startswith("/home/…/") and cut.endswith("/home/HarmonifyProjects") and terminal._width(cut) <= 40
    cut = terminal.middle("C:\\Users\\我的名字\\项目\\迁移项目文件夹", 20)
    assert cut == "C:\\…\\迁移项目文件夹", cut
    assert terminal.middle(path, len(path)) == path


def test_an_unknown_ai_in_the_settings_shows_only_its_row(monkeypatch):
    (config.config_dir() / "config.json").write_text(json.dumps({"ai": "copilot"}))
    assert config_cli._keys("ai") == ["ai"]
    monkeypatch.setenv("NO_COLOR", "1")
    frames = fake_keys(monkeypatch, ["esc"])
    assert config_cli.run([]) == 0
    assert any(line.startswith(f">{config_cli._name('ai')}") and "copilot" in line for line in frames[0])


def test_codex_fast_mode_is_off_by_default_for_gpt_only_and_greyed_when_codex_lacks_it(capsys, monkeypatch):
    """gpt_fast: off by default, a GPT row only; while on, the start's ✓ line says so (off: no line). A Codex that
    doesn't list fast_mode leaves it off: no line, its row Off with a grey reason, and turning it on is refused."""
    from harmonify.cli import migrate

    monkeypatch.setattr(codex, "fast_probe", lambda: True)
    config.set_value("ai", "gpt")
    assert config.get("gpt_fast") == ("off", "default") and "gpt_fast" in config_cli._keys("ai")
    migrate._fast_line(backend.get("gpt"))
    assert capsys.readouterr().out == ""  # off: no line
    config_cli._set("gpt_fast", "on")
    capsys.readouterr()
    migrate._fast_line(backend.get("gpt"))
    assert re.search(r"Codex fast mode\s+On", capsys.readouterr().out)
    migrate._fast_line(backend.get("claude"))
    assert capsys.readouterr().out == ""  # Claude migrations have no Codex tier

    # saved on, and this Codex answers that it doesn't run it: the probe turns the setting off
    monkeypatch.setattr(type(backend.get("gpt")), "program", lambda self: Path("/bin/codex"))
    monkeypatch.setattr(codex, "features_list", lambda program, env: {"fast_mode": ("beta", True)})
    monkeypatch.setattr(codex, "fast_probe", functools.cache(FAST_PROBE.__wrapped__))
    assert config.get("gpt_fast")[0] == "on"
    _, values, *_, choices, _, _ = config_cli._row("gpt_fast")  # its first draw asks Codex before reading the value
    assert values == [f"off {t('config.fast.unsupported_mark')}"] and not choices and config.get("gpt_fast")[0] == "off"
    migrate._fast_line(backend.get("gpt"))
    assert capsys.readouterr().out == ""  # off before this start: nothing to say
    for change in (lambda: config_cli._set("gpt_fast", "on"), lambda: config_cli._edit("gpt_fast")):
        with pytest.raises(config.ConfigError) as e:
            change()
        assert e.value.key == "config.fast.unsupported"
    config.set_value("ai", "claude")
    assert "gpt_fast" not in config_cli._keys("ai")


def test_installing_codex_from_the_screen_asks_codex_about_its_fast_tier_again(monkeypatch):
    """Codex installed from the screen is asked about its fast tier again, though the answer is kept per process."""
    from harmonify.setup import ai as setup_ai

    gpt, found = backend.get("gpt"), []
    monkeypatch.setattr(type(gpt), "program", lambda self: found[0] if found else None)
    monkeypatch.setattr(codex, "features_list", lambda program, env: {"fast_mode": ("stable", True)})
    monkeypatch.setattr(setup_ai, "_install", lambda b: found.append(Path("/bin/codex")) or True)
    monkeypatch.setattr(setup_ai, "_sign_in", lambda b: "done")
    monkeypatch.setattr(config_cli.consent, "given", lambda provider, kind: True)
    assert codex.fast_supported() is False  # no Codex yet: can't be asked
    assert config_cli._get_ready(gpt) and codex.fast_supported() is True


def test_a_new_gpt_migration_asks_about_codexs_fast_tier_once(monkeypatch):
    """Asked while gpt_fast is off and this Codex lists fast_mode: on turns it on, "not this time" asks the next new
    migration again, "don't ask again" is kept until gpt_fast is turned on. Never for Claude or a Codex without it."""
    from harmonify.cli import migrate

    asked, answer = [], [1]
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: asked.append(title) or answer[0])
    monkeypatch.setattr(codex, "fast_probe", lambda: True)
    gpt = backend.get("gpt")

    def ask(i):
        answer[0], n = i, len(asked)
        migrate._ask_fast(gpt)
        return len(asked) > n

    assert ask(1) and config.get("gpt_fast")[0] == "off"  # not this time
    assert ask(2) and config.fast_declined()  # don't ask again
    assert not ask(0) and config.get("gpt_fast")[0] == "off"  # kept
    config_cli._set("gpt_fast", "on")  # turning it on clears it
    assert not config.fast_declined() and not ask(0)  # on: nothing to ask
    config.set_value("gpt_fast", "off")
    assert ask(0) and config.get("gpt_fast")[0] == "on"  # asked again once off, and turned on
    config.set_value("gpt_fast", "off")
    migrate._ask_fast(backend.get("claude"))
    monkeypatch.setattr(codex, "fast_probe", lambda: False)
    assert not ask(0) and len(asked) == 3


@pytest.mark.parametrize("stop", ["stop", KeyboardInterrupt])
def test_a_sign_in_stopped_after_its_login_choice_keeps_the_old_one(monkeypatch, tmp_path, stop):
    """The sign-in step saves the both-logins choice before its last questions; stopped there (or by Ctrl+C), the
    switch changes nothing at all."""
    from harmonify.setup import ai as setup_ai

    monkeypatch.setattr(ClaudeCode, "program", lambda self: tmp_path / "claude")

    def sign_in(b):
        config.set_value("claude_login", "api_key")
        if stop is KeyboardInterrupt:
            raise KeyboardInterrupt
        return stop

    monkeypatch.setattr(setup_ai, "_sign_in", sign_in)
    if stop is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            config_cli._get_ready(backend.get("claude"))
    else:
        assert config_cli._get_ready(backend.get("claude")) is False
    assert config.value("claude_login") == ""


@pytest.mark.parametrize("width, height", [(40, 12), (30, 8)])
def test_a_small_window_keeps_the_selected_row_in_view(monkeypatch, width, height):
    """Too narrow, labels and values are cut; too short, the list scrolls: the selected row and the keys stay."""
    monkeypatch.setenv("NO_COLOR", "1")
    frames = fake_keys(monkeypatch, [*to("proxy"), "esc"], width=width, height=height)
    assert config_cli.run([]) == 0
    shown = frames[-2]
    assert len(shown) < height and all(terminal._width(line) < width for line in shown), shown
    assert any(line.startswith(f">{config_cli._name('proxy')}"[:12]) for line in shown), shown
    assert any("Esc" in line for line in shown), shown


def _raw(monkeypatch, keys, **size):
    """fake_keys, plus everything written with its escape codes (bold and grey checks)."""
    frames = fake_keys(monkeypatch, keys, **size)
    raw = []
    write = sys.stdout.write
    monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(write=lambda s: (raw.append(s), write(s))[1],
                                                             flush=lambda: None))
    return frames, raw


def test_only_changed_settings_are_marked(monkeypatch):
    """No "default" column: a value you set is bold, the others grey; where the terminal has no colour the changed
    one has "(changed)" after it instead."""
    config.set_value("ai", "gpt")
    config.set_value("gpt_effort", "high")
    frames, raw = _raw(monkeypatch, ["esc"])
    assert config_cli.run([]) == 0
    out = "".join(raw)
    assert "\x1b[1mhigh\x1b[0m" in out and "(changed)" not in out and "\x1b[1mharmonify\x1b[0m" in out
    assert not any(word in line for line in frames[0] for word in ("default", "set by you"))
    monkeypatch.setenv("NO_COLOR", "1")
    frames = fake_keys(monkeypatch, ["esc"])
    assert config_cli.run([]) == 0
    rows = {name: line for line in frames[0] for name in ("GPT reasoning effort", "GPT model") if name in line}
    assert rows["GPT reasoning effort"].endswith("high  (changed)") and "(changed)" not in rows["GPT model"], frames[0]


def test_change_screen_marks_the_current_choice(monkeypatch):
    """A setting's own screen: a bold question, capitalised choices, "✓ now" on the current one, the highlighted
    choice explained under the list (it follows the arrows); no reset item, and no R while the setting is at its
    default."""
    path = str(config.default_migrations_dir())
    further = ["down"] * (len(to("migrations_dir")) - len(to("profile_mode")))
    frames, raw = _raw(monkeypatch, [*to("profile_mode"), "enter", "down", "esc", "enter", "enter",
                                     *further, "enter", "down", "enter", *path, "enter", "esc"], width=220)
    assert config_cli.run([]) == 0
    ask = t("config.ask.profile_mode")
    first, moved = next((" ".join(f), " ".join(frames[i + 1])) for i, f in enumerate(frames) if any(ask in x for x in f))
    assert "1  One profile for all apps  ✓ now" in first and "2  A profile for each app" in first
    assert f"● {config_cli._name('profile_mode')}" in first and config_cli._name("proxy") in first  # beside the list
    assert "───" not in first  # no line of pieces: the settings are no steps
    assert t("signing.mode_shared") in first and t("signing.mode_per_app") in moved
    assert "Reset to the default" not in first and "R:" not in first
    assert f"\x1b[1m{ask}\x1b[0m" in "".join(raw)
    # Enter on "✓ now", or typing the value already there, changes nothing: nothing saved
    assert config.get("profile_mode") == ("shared", "default") and config.get("migrations_dir")[1] == "default"


def test_r_resets_to_the_default(monkeypatch):
    """R, named on the hint line with the default it brings back, resets the setting; a setting harmonify looks for
    never names the set value as its default (the proxy's finder reads it first); a typed setting still takes what is
    typed."""
    config.set_value("profile_mode", "per_app")
    config.set_value("proxy", "http://old.example:1")
    further = ["down"] * (len(to("proxy")) - len(to("profile_mode")))
    keys = [*to("profile_mode"), "enter", "r", *further, "enter", "down", "enter", *"http://proxy.example:8080",
            "enter", "esc"]
    frames = fake_keys(monkeypatch, keys, width=220)  # each screen's texts on one row
    assert config_cli.run([]) == 0
    screen = " ".join(next(f for f in frames if any(t("config.ask.profile_mode") in x for x in f)))
    assert "2  A profile for each app  ✓ now" in screen
    assert t("config.hint.reset", value="one profile for all apps") in screen, screen
    assert config.get("profile_mode") == ("shared", "default")
    proxy = next(f for f in frames if any(t("config.ask.proxy") in x for x in f))
    assert proxy[-1].endswith(t("config.hint.reset_found")) and "1  http://old.example:1  ✓ now" in " ".join(proxy)
    assert config.get("proxy") == ("http://proxy.example:8080", "set")


def test_your_apps_opens_and_changes_on_the_config_screen(monkeypatch):
    """Your apps opens its choices under its row and saves the pick."""
    monkeypatch.setitem(config.SETTINGS, "source_apps", config.SOURCE_APPS_SETTING)
    config.set_value("source_apps", "android")  # its choices open on it: Down is iOS apps
    frames = fake_keys(monkeypatch, [*to("source_apps"), "enter", "down", "enter", "esc"])
    assert config_cli.run([]) == 0
    assert any("●" in line for f in frames for line in f)  # the choices, the saved one marked
    assert config.get("source_apps") == ("ios", "set")


def _your_apps_as_on_a_mac(monkeypatch):
    """Your apps and the iOS device registered where a Mac registers them, around the Android device: the tab rows
    follow the registration order, and elsewhere than a Mac they aren't registered at all (an added key would go last)."""
    if "source_apps" in config.SETTINGS:
        return
    items = list(config.SETTINGS.items())
    at = next(i for i, (key, _) in enumerate(items) if key == "android_device")
    monkeypatch.setattr(config, "SETTINGS", dict([*items[:at], ("source_apps", config.SOURCE_APPS_SETTING), items[at],
                                                  ("ios_device", config.IOS_DEVICE_SETTING), *items[at + 1:]]))


@pytest.mark.parametrize("apps", ["android", "ios", "both"])
def test_ios_apps_only_hide_the_android_rows_and_show_the_ios_device(monkeypatch, apps):
    """Your apps iOS only: no Android device or Android SDK rows (their values kept), but the build-fix setting, which
    both builds use, stays; with iOS apps, Phones shows the iOS device, and Enter opens its choice."""
    _your_apps_as_on_a_mac(monkeypatch)
    config.set_value("source_apps", apps)
    config.set_value("android_device", "emulator")
    monkeypatch.setattr(config, "source_apps", lambda: apps)  # elsewhere than a Mac it is always "android"
    shown = {k for tab in config_cli.TABS for k in config_cli._keys(tab)}
    assert all((k in shown) == (apps != "ios") for k in ("android_device", "android_sdk_dir")), shown
    assert "fix_original_build" in shown
    assert ("ios_device" in shown) == (apps != "android")
    assert config.get("android_device") == ("emulator", "set")
    phones = {"android": ["source_apps", "android_device", "migration_phones"],
              "ios": ["source_apps", "ios_device", "migration_phones"],
              "both": ["source_apps", "android_device", "ios_device", "migration_phones"]}
    assert config_cli._keys("phones") == phones[apps]
    if apps == "android":
        return
    frames = fake_keys(monkeypatch, [*to("ios_device"), "enter", "esc", "esc"], width=220)
    assert config_cli.run([]) == 0
    assert any(t("config.ask.ios_device") in line for f in frames for line in f), frames[-1]


def test_enter_opens_the_row_drawn_even_if_your_apps_changed_meanwhile(monkeypatch):
    """Enter opens the row drawn, even if Your apps changed in another terminal meanwhile and the rows moved."""
    _your_apps_as_on_a_mac(monkeypatch)
    apps = ["both"]
    monkeypatch.setattr(config, "source_apps", lambda: apps[0])
    monkeypatch.setenv("NO_COLOR", "1")
    drawn = terminal.settings

    def settings(*args, **kwargs):
        picked = drawn(*args, **kwargs)
        apps[0] = "ios"  # Android device's row gone: iOS device moves up, Migration phones with it
        return picked

    monkeypatch.setattr(terminal, "settings", settings)
    frames = fake_keys(monkeypatch, [*to("ios_device"), "enter", "esc", "esc"], width=220)
    assert config_cli.run([]) == 0
    assert any(t("config.ask.ios_device") in line for f in frames for line in f)
    assert not any(t("config.ask.migration_phones") in line for f in frames for line in f)

    apps[0] = "both"
    frames = fake_keys(monkeypatch, [*to("migration_phones"), "enter", "esc", "esc"], width=220)
    assert config_cli.run([]) == 0
    assert any(t("config.ask.migration_phones") in line for f in frames for line in f)
    back = frames[-2]  # the last draw, before Esc clears the screen
    assert any(line.startswith(f">{config_cli._name('migration_phones')}") for line in back), back


def test_a_setting_changes_under_its_row_and_typing_finds_one(monkeypatch):
    """Enter flips or opens a setting under its row, typing searches names and values, and a pasted line break is no
    Enter."""
    assert config.get("keep_awake") == ("on", "default") and config.get("android_device") == ("phone", "default")
    fake_keys(monkeypatch, [*to("keep_awake"), "enter", "esc"])
    assert config_cli.run([]) == 0
    assert config.get("keep_awake") == ("off", "set")
    frames = fake_keys(monkeypatch, [*to("android_device"), "enter", "down", "enter", "esc"])
    assert config_cli.run([]) == 0
    assert config.get("android_device") == ("emulator", "set")
    opened = next(f for f in frames if any("●" in line for line in f))
    assert sum("○" in line or "●" in line for line in opened) == 2, opened  # at its default: no way back offered
    frames = fake_keys(monkeypatch, [*to("android_device"), "enter", "down", "enter", "esc"])  # past the last choice
    assert config_cli.run([]) == 0
    assert config.get("android_device") == ("phone", "default")
    fake_keys(monkeypatch, [*"awake", "enter", "esc", "esc"])
    monkeypatch.setattr(terminal.keys, "_ready", lambda fd, timeout: True)  # more input behind each key: a paste
    assert config_cli.run([]) == 0
    assert config.get("keep_awake") == ("off", "set")  # "awake" and its line break searched, and changed nothing
    for pasted, behind in ((["enter", *"awake", "enter", "enter"], [True] * 6 + [True, False]),  # "\nawake\r\n"
                           ([*"awake", "enter"], [True] * 5 + [False])):  # "awake\n"
        fake_keys(monkeypatch, [*pasted, "esc", "esc"])
        more = iter([*behind, False, False])
        monkeypatch.setattr(terminal.keys, "_ready", lambda fd, timeout: next(more))
        assert config_cli.run([]) == 0
        assert config.get("keep_awake") == ("off", "set") and config.get("ai")[1] != "set", pasted  # nothing changed
    fake_keys(monkeypatch, [*to("notifications"), "enter", "esc"])
    monkeypatch.setattr(terminal.keys, "_ready", lambda fd, timeout: True)  # Down and Enter read together: no paste
    assert config_cli.run([]) == 0
    assert config.get("notifications") == ("off", "set")
    frames = fake_keys(monkeypatch, [*"awakex", "backspace", "enter", "esc", "esc"])
    assert config_cli.run([]) == 0
    assert config.get("keep_awake") == ("on", "default")  # flipped back to harmonify's own value: not "changed"
    config.set_value("language", "en")
    by_value = fake_keys(monkeypatch, [*"english", "esc", "esc"])
    assert config_cli.run([]) == 0
    assert any(config_cli._name("language") in line for line in by_value[-3]), by_value[-3]  # found by its value
    found = next(f for f in frames if any("awake" in line and line.startswith(t("config.list.search")) for line in f))
    total = len([k for tab in config_cli.TABS for k in config_cli._keys(tab)])
    assert t("config.list.count", n=1, total=total) in found[0] and t("config.list.clear") in found[-1], found
    assert t("config.list.count", n=total, total=total) in frames[-2][0]  # Esc cleared the search, the list is whole
    # an on/off harmonify has no value of its own for (signing in the project, a Mac's and Windows' setting): never
    # flipped, its choices open, and once it is set the way back to "not asked" is among them
    monkeypatch.setitem(config.SETTINGS, "project_signing", config.PROJECT_SIGNING_SETTING)
    assert config_cli._choosable("project_signing") == (["On", "Off"], -1, False)
    config.set_value("project_signing", "on")
    words, now, flips = config_cli._choosable("project_signing")
    assert len(words) == 3 and now == 0 and not flips, words
    # one harmonify detects (China's servers, from the region): choosing the detected value saves it, so it stays
    # when the computer's region changes
    from harmonify.system import network
    monkeypatch.setattr(network, "region_is_china", lambda: True)
    config.set_value("china_servers", "off")
    fake_keys(monkeypatch, [*to("china_servers"), "enter", "up", "enter", "esc"])
    assert config_cli.run([]) == 0
    assert config.get("china_servers") == ("on", "set")
    # a setting's own screen opened by its command: the list beside it asks Codex nothing (its Fast answer is saved)
    from harmonify.ai import codex
    config.set_value("ai", "gpt")
    monkeypatch.setattr(codex, "fast_probe", lambda: pytest.fail("Codex was asked"))
    fake_keys(monkeypatch, ["esc"])
    assert config_cli.run(["signing_files"]) == 0
