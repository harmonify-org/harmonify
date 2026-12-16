import sys
import os

import pytest

from harmonify import cli, config, setup, terminal
from harmonify.messages import t


def steps(check2=lambda: True, run=lambda ctx: "done"):
    """Four steps, 2 and 3 required."""
    return [setup.Step(1, "setup.step.1", run), setup.Step(2, "setup.step.2", run, check=check2, required=True),
            setup.Step(3, "setup.step.3", run, required=True), setup.Step(4, "setup.step.4", run)]


def test_resume_and_gate(monkeypatch, capsys):
    """A marked step whose live check fails is unfinished again; migrate runs setup from there before the shared lock."""
    monkeypatch.setattr(setup, "STEPS", steps(check2=lambda: False))
    setup.mark(1)
    setup.mark(2)
    assert setup.first_unfinished(True) == 2 and setup.first_unfinished(False) == 3 and not setup.complete()
    calls = []

    def run_setup(start=None, from_command=None, only=None):
        calls.append((start, from_command, config.running_migration()))  # None: the shared lock isn't taken
        return 1

    monkeypatch.setattr(setup, "run_setup", run_setup)
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    assert cli.main(["migrate", "CoolMall"]) == 1
    assert calls == [(2, "harmonify migrate CoolMall", None)]
    assert f"continues at step {setup.position(2)}" in capsys.readouterr().out


def test_interrupted_step_is_redone(monkeypatch):
    """A step killed after saving its answer but before returning leaves no marker: it is asked again."""
    def step(ctx):
        config.set_value("question_timeout", "7")
        raise KeyboardInterrupt

    monkeypatch.setattr(setup, "STEPS", steps(run=lambda ctx: "done")[:1] + [setup.Step(2, "setup.step.2", step,
                                                                                         required=True)])
    with pytest.raises(KeyboardInterrupt):
        setup.run_setup()
    assert config.value("question_timeout") == "7" and list(setup.markers()) == ["1"]
    assert setup.first_unfinished(True) == 2


def test_skipped_step_and_rerun(monkeypatch, capsys):
    """An Esc-skipped optional step is passed over on resume, and once every step is marked a re-run walks them all."""
    walked, answers = [], {3: "skipped", 4: KeyboardInterrupt}

    def run(n):
        def step(ctx):
            walked.append(n)
            a = answers.pop(n, "done")
            if a is KeyboardInterrupt:
                raise a
            return a
        return step

    monkeypatch.setattr(setup, "STEPS", [setup.Step(1, "setup.step.1", run(1)),
                                         setup.Step(2, "setup.step.2", run(2), required=True),
                                         setup.Step(3, "setup.step.3", run(3)), setup.Step(4, "setup.step.4", run(4))])
    with pytest.raises(KeyboardInterrupt):
        setup.run_setup()
    assert walked == [1, 2, 3, 4] and setup.markers()["3"] == setup.SKIPPED and setup.first_unfinished(True) == 4
    view = setup.shown(setup.STEPS[3])  # the steps beside step 4's screen: the skipped one is not one to go
    assert [state for state, _, _ in view.rows] == ["done", "done", "skipped", "now"]
    assert view.done == t("setup.steps.done", n=2) and view.left == t("setup.steps.left", n=1)
    failing = setup.shown(setup.STEPS[3], failing={2})  # the summary's: a done step whose check fails is to do
    assert [(state, said) for state, _, said in failing.rows][1] == ("todo", "") and \
        failing.left == t("setup.steps.left", n=2)
    walked.clear()
    assert setup.run_setup() == 0 and walked == [4]  # resume: the skipped step passed over
    walked.clear()
    assert setup.run_setup() == 0 and walked == [1, 2, 3, 4]  # every step marked: a re-run offers 3 again
    assert setup.markers()["3"] != setup.SKIPPED
    answers[3] = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        setup.run_setup()
    assert "continues at step 1" in capsys.readouterr().err  # a re-run's Ctrl+C: the next one starts over


@pytest.mark.parametrize("platform,shown,total", [("linux", 3, 13), ("win32", 4, 15)])
def test_people_see_positions_never_spec_numbers(monkeypatch, capsys, platform, shown, total):
    from harmonify import doctor
    from harmonify.messages import t

    monkeypatch.setattr(setup.sys, "platform", platform)
    step = setup.Step(4, "setup.step.4", lambda ctx: "stop", required=True)
    monkeypatch.setattr(setup, "STEPS", [step])
    assert setup._header(step) == f"harmonify setup  ·  {shown} of {total}  ·  AI"
    assert setup.run_setup() == 1 and f"(continues at step {shown})" in capsys.readouterr().err
    line = doctor._setup()[0]
    assert line.text == t("doctor.setup.fail", steps=str(shown)) and f"step {shown}." in line.fix
    cli.main([])
    assert f"(continues at step {shown})" in capsys.readouterr().out


def test_ctrl_c_still_shows_the_error_noted_before_it(monkeypatch, capsys):
    def step(ctx):
        terminal.note("ERROR LINE", err=True)
        raise KeyboardInterrupt

    monkeypatch.setattr(setup, "STEPS", [setup.Step(1, "setup.step.1", step)])
    with pytest.raises(KeyboardInterrupt):
        setup.run_setup()
    err = capsys.readouterr().err
    assert "ERROR LINE" in err and err.index("ERROR LINE") < err.index("continues at step 1")
    assert err.count("ERROR LINE") == 1


def test_a_note_then_a_stop_prints_before_the_stop_line_once(monkeypatch, capsys):
    """A step that notes and stops: the note prints before setup's stop line, once (the walk ends: no next screen)."""
    def step(ctx):
        terminal.note("ERROR LINE", err=True)
        return "stop"

    monkeypatch.setattr(setup, "STEPS", [setup.Step(1, "setup.step.1", step, required=True)])
    assert setup.run_setup() == 1
    err = capsys.readouterr().err
    assert err.count("ERROR LINE") == 1 and err.index("ERROR LINE") < err.index("Setup stops here")


def _walk_screens(monkeypatch, first):
    """Step 1 runs `first` (it draws nothing), step 2 asks a menu; the frames drawn and everything written."""
    from test_terminal import fake_keys

    frames = fake_keys(monkeypatch, ["enter"])
    written, write = [], sys.stdout.write
    monkeypatch.setattr(sys.stdout, "write", lambda s: written.append(s) or write(s))
    monkeypatch.setattr(setup, "STEPS", [setup.Step(1, "setup.step.1", first),
                                         setup.Step(2, "setup.step.2", lambda ctx: "done" if terminal.menu(
                                             "Which one?", ["A", "B"], default=0) is not None else "stop")])
    assert setup.run_setup() == 0
    return frames, "".join(written)


def test_a_note_at_a_steps_end_shows_on_the_next_steps_screen(monkeypatch):
    def first(ctx):
        terminal.note("LATER LINE")
        return "done"

    frames, out = _walk_screens(monkeypatch, first)
    assert any("LATER LINE" in row for row in frames[0]) and "Which one?" in "\n".join(frames[0])
    assert out.index("LATER LINE") > out.index(terminal.CLEAR)  # not printed before the screen (it would be wiped)
    assert out.count("LATER LINE") == 1


def test_a_skipped_steps_line_shows_on_the_next_steps_screen(monkeypatch):
    from harmonify.messages import t

    frames, out = _walk_screens(monkeypatch, lambda ctx: "skipped")
    assert any(t("setup.skipped") in row for row in frames[0])
    assert out.index(t("setup.skipped")) > out.index(terminal.CLEAR)


def test_own_folders_refused(tmp_path, monkeypatch, capsys):
    """Step 12 refuses harmonify's own folders and anything inside one, saving nothing; Windows asks nothing."""
    from harmonify import toolchain
    from harmonify.setup import basics

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    good = tmp_path / "p"  # short: the AI tool's path limit
    if os.name == "nt":
        from harmonify.system import win32

        monkeypatch.setattr(terminal, "text", lambda prompt, **k: pytest.fail(f"asked: {prompt}"))
        assert basics.migrations(setup.Ctx(again=False, from_command=None)) == "done"
        assert config.migrations_path() == good and win32.is_private(good)
        return
    answers = [str(config.config_path()), str(toolchain.tools_path() / "x"), str(config.program_dir()),
               str(config.program_dir() / "p"), str(good)]
    monkeypatch.setattr(terminal, "text", lambda prompt, **k: answers.pop(0))
    assert basics.migrations(setup.Ctx(again=False, from_command=None)) == "done"
    err = capsys.readouterr().err
    assert err.count("is harmonify's own folder") == 4 and not answers
    assert config.value("migrations_dir") == str(good) and good.is_dir()
    assert not (toolchain.tools_path() / "x").exists() and not config.program_dir().exists()


@pytest.mark.parametrize("locale,first", [("en_US.UTF-8", "Start setup"), ("de_DE.UTF-8", "English")])
def test_welcome_only_on_a_first_setup_and_readable(monkeypatch, locale, first):
    from harmonify.setup import basics
    shown = []
    monkeypatch.setenv("LANG", locale)
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: shown.append(options[0]) or 0)
    monkeypatch.setattr(setup, "STEPS", [s for s in basics.STEPS if s.n == 1])
    assert setup.run_setup() == 0 and shown[0] == first and len(shown) == 2
    shown.clear()
    assert setup.run_setup() == 0 and "Start setup" not in shown  # markers exist: no welcome


def test_signing_screen_offers_only_what_can_be_chosen(monkeypatch):
    """The signing screen offers harmonify first, then the customer's own files, then later; a refusal comes back to it."""
    from harmonify.cli import signing_flow
    from harmonify.messages import t
    from harmonify.setup import signing_files
    seen, answers = [], iter([0, None])
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(signing_files, "_harmony_poll", lambda: None)  # no hdc
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: seen.append(k | {"options": options})
                        or next(answers))
    monkeypatch.setattr(signing_flow, "make_signing_files", lambda: None)  # refused
    assert signing_files.signing_files(setup.Ctx(again=False, from_command=None)) == "stop"
    assert seen[0]["options"] == [t("signing.auto.offer"), t("signing.own.offer"), t("setup.later")]
    assert seen[0]["more_item"] == t("setup.sign.how") and t("signing.help.no_phone") in seen[0]["more"]
    assert [k["default"] for k in seen] == [0, 1]


def _noted_screen(monkeypatch, note):
    """What `note()` keeps inside setup's frame, drawn on the next screen at 100 columns: its rows."""
    from test_terminal import fake_keys

    frames = fake_keys(monkeypatch, ["enter"])
    with terminal.framed("H", "Esc"):
        note()
        terminal.menu("Which one?", ["A", "B"], default=0)
    return frames[0]


def test_commands_in_notes_stay_whole_in_one_row(monkeypatch, tmp_path):
    """A command to type, or a device ID, is never broken across rows of a note; the fix keeps its indent."""
    import datetime
    import types

    from harmonify.ai import backend as ai_backend, claude_code
    from harmonify.cli import signing_flow
    from harmonify.setup import ai, signing_files

    config.set_value("ai", "claude")
    monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: tmp_path / "claude")
    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(False))
    step = next(s for s in ai.STEPS if s.n == 6)
    rows = _noted_screen(monkeypatch, lambda: step.run(setup.Ctx(again=False, from_command=None)))
    command_whole = any("claude auth login" in row for row in rows)

    config.set_value("language", "zh")
    monkeypatch.setattr(signing_files, "holds", lambda: True)
    end = datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc)
    udid = "a1" * 32
    key, profile = types.SimpleNamespace(cert_not_after=end), types.SimpleNamespace(not_after=end, udids=frozenset())
    rows = _noted_screen(monkeypatch, lambda: signing_flow._show_checks(key, profile, udid, "HM1"))
    fix = [row for row in rows if "harmonify config signing_files" in row]
    assert (command_whole, bool(fix), fix[:1] and fix[0].startswith("  "), any(udid in row for row in rows)) == (
        True, True, True, True)


def test_a_refused_certificate_file_says_why_on_the_question_asked_again(monkeypatch):
    from harmonify.messages import t
    from harmonify.system import network
    from test_terminal import fake_keys

    def refuse(key, raw):
        raise config.ConfigError.keyed("network.cert_bad", path=raw)

    frames = fake_keys(monkeypatch, ["enter", "x", "enter", "2"])  # Give the file, x, then Skip
    monkeypatch.setattr(config, "set_value", refuse)
    with terminal.framed("H", "Esc"):
        network.ask_certificate()
    again = "\n".join(frames[-1])
    assert t("network.cert_bad", path="x") in again and t("network.cert_give") in again


@pytest.mark.posix  # Windows: answer_path is clean_path, which keeps backslashes
def test_a_certificate_dropped_from_finder_is_read_with_its_spaces(monkeypatch, tmp_path):
    """A certificate dragged from Finder is decoded once, spaces and all, in setup's network step and config."""
    from dataclasses import replace

    from harmonify.cli import config as config_cli
    from harmonify.system import network

    cert = tmp_path / "Company Root CA.cer"
    dropped = str(cert).replace(" ", "\\ ") + " "  # what Terminal types for a file dragged from Finder
    got = []
    monkeypatch.setattr(config, "set_value", lambda key, raw: got.append(raw))
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 0)  # Give the file
    monkeypatch.setattr(terminal, "text", lambda *a, **k: dropped)
    network.ask_certificate()
    monkeypatch.setitem(config.SETTINGS, "company_certificate",
                        replace(config.SETTINGS["company_certificate"], check=lambda raw: raw))
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 1)  # Type a path
    monkeypatch.setattr(config_cli, "_set", lambda key, raw: got.append(raw))
    config_cli._edit("company_certificate")
    assert got == [str(cert), str(cert)]


@pytest.mark.posix  # Windows: a backslash is a separator, and answer_path is clean_path
def test_enter_on_the_offered_migrations_folder_keeps_it_as_offered(monkeypatch, tmp_path):
    """A typed `My\\ Projects` is saved as `My Projects` and the offered folder as offered; save_migrations decodes nothing."""
    from harmonify.setup import basics

    offered = tmp_path / "Offered"
    monkeypatch.setattr(basics, "_offer_long_paths", lambda: True)
    monkeypatch.setattr(config, "windows_root", lambda: None)
    monkeypatch.setattr(basics, "_unsafe_home", lambda: False)
    monkeypatch.setattr(config, "migrations_path", lambda: offered)
    # the length rule isn't what this checks: pytest's temp folder alone is near its limit on a Mac
    monkeypatch.setattr(config, "claude_safe", lambda path, room: None)
    for answer, saved in ((f"{tmp_path}/My\\ Projects", tmp_path / "My Projects"), (str(offered), offered)):
        answers = [answer]  # asked once: a refusal asks again, and that fails here instead of looping
        monkeypatch.setattr(terminal, "text", lambda *a, **k: answers.pop(0))
        basics.migrations(None)
        assert config.value("migrations_dir") == str(saved), answer
    assert basics.save_migrations(f"{tmp_path}/A\\ B") is None  # not decoded here: refused for its backslash


def test_a_refused_profile_says_why_on_the_next_screen(monkeypatch, tmp_path):
    import types

    from harmonify import signing
    from harmonify.cli import signing_flow
    from test_terminal import fake_keys

    profile = tmp_path / "p.p7b"
    profile.write_bytes(b"x")

    def refuse(path, key):
        raise signing.SigningSetupError("PROFILE REFUSED")

    frames = fake_keys(monkeypatch, [*str(profile), "enter", "esc"])  # its path dragged in, then Esc
    monkeypatch.setattr(signing, "profile_facts", lambda path: types.SimpleNamespace(bundle="b"))
    monkeypatch.setattr(signing, "save_profile", refuse)
    with terminal.framed("H", "Esc"):
        assert signing_flow.give_profile(types.SimpleNamespace()) is None
    assert any("PROFILE REFUSED" in row for row in frames[-1])


def test_signing_step_asks_for_the_profile_path_and_never_looks_in_downloads(monkeypatch):
    """The signing step asks for the profile's path, never watches Downloads, and shows a phone plugged in meanwhile."""
    import types

    from harmonify.cli import signing_flow
    from harmonify.messages import t
    from harmonify.setup import signing_files
    from harmonify.system import host

    phone, asked = [], []

    def wait(prompt, poll, **k):
        poll()
        phone.append(types.SimpleNamespace(udid="U1", serial="S1"))  # plugged in while it asks
        poll()
        asked.append((prompt, k["hints"](0)[0]))

    monkeypatch.setattr(host, "downloads_dir", lambda: pytest.fail("looked in Downloads"))
    monkeypatch.setattr(signing_files, "holds", lambda: False)
    monkeypatch.setattr(signing_files, "_harmony_poll", lambda: phone[0] if phone else None)
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 1)  # Choose my own files
    monkeypatch.setattr(signing_flow, "give_signing_files", lambda hints: object())
    monkeypatch.setattr(signing_flow, "pick_mode", lambda: "shared")
    monkeypatch.setattr(terminal, "wait", wait)  # None: Esc
    assert signing_files.signing_files(setup.Ctx(again=False, from_command=None)) == "stop"
    assert asked == [(t("signing.profile_path"), [t("signing.help.udid", udid="U1")])]


def test_during_a_migration_is_one_screen_when_kept(monkeypatch):
    from harmonify.setup import basics
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append((title, k.get("why"))) or 0)
    monkeypatch.setattr(terminal, "text", lambda *a, **k: pytest.fail("asked"))
    assert basics.during_run(setup.Ctx(again=False, from_command=None)) == "done"
    assert len(menus) == 1 and any("5 minutes" in line for line in menus[0][1])


def test_rerun_with_own_settings_keeps_them(monkeypatch):
    from harmonify.setup import basics
    config.set_value("question_timeout", "10")
    monkeypatch.setattr(terminal, "text", lambda prompt, **k: k["default"])
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: k.get("default", 0))
    monkeypatch.setattr(basics, "_notification_seen", lambda: pytest.fail("test notification not chosen"))
    assert basics.during_run(setup.Ctx(again=True, from_command=None)) == "done"
    assert config.value("question_timeout") == "10"


def _line(mark, text="x"):
    from harmonify import doctor
    return doctor.Line(mark, text, "fix")


def test_summary_lists_each_problem_once_with_one_closing_line(monkeypatch, capsys):
    from harmonify import doctor
    from harmonify.messages import t
    from harmonify.setup import basics
    checks = {c.name: c for c in doctor.CHECKS}
    results = [(checks["setup"], [_line("fail")]), (checks["servers"], [_line("fail", "adb"), _line("fail", "hdc")]),
               (checks["HarmonyOS phone"], [_line("fail")]), (checks["signing"], [_line("fail")]),
               (checks["memory"], [_line("warn", "LOW MEMORY")])]
    monkeypatch.setattr(doctor, "run", lambda *a, **k: results)
    monkeypatch.setattr(basics, "_knows_command", lambda: True)
    basics.summary(setup.Ctx(again=False, from_command=None))  # outside a frame page() prints its lines
    out = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(out) == len(set(out)) and len(out) <= 15 and "LOW MEMORY" not in "\n".join(out)
    assert sum(t("setup.needs.servers") in line for line in out) == 1
    assert sum(t("setup.needs.signing") in line for line in out) == 1
    assert not any(t("setup.needs.setup") in line for line in out)  # a step fix already says it
    assert [line for line in out if line.startswith(("Then start", "Setup is done"))] == [t("setup.summary.then")]


def test_nothing_to_fix_says_done_once(monkeypatch, capsys):
    from harmonify import doctor
    from harmonify.messages import t
    from harmonify.setup import basics
    monkeypatch.setattr(doctor, "run", lambda *a, **k: [])
    monkeypatch.setattr(basics, "_knows_command", lambda: True)
    basics.summary(setup.Ctx(again=False, from_command=None))
    out = capsys.readouterr().out
    assert t("setup.summary.done") in out and t("setup.summary.needs") not in out and "Then start" not in out


def test_every_blocking_check_has_a_summary_text():
    from harmonify import doctor
    from harmonify.messages import en
    from harmonify.setup import basics
    for c in doctor.CHECKS:
        if c.kind in ("blocking", "now"):
            slug, step = basics.NEEDS[c.name]
            assert slug in basics.DOCTORS_OWN or f"setup.needs.{slug}" in en.TEXT and (step or f"setup.needs.{slug}.fix" in en.TEXT), c.name


def test_an_old_ai_tool_is_not_a_sign_in(monkeypatch):
    from harmonify import doctor
    from harmonify.ai import backend
    from harmonify.messages import t
    from harmonify.setup import basics
    b = backend.get(config.get("ai")[0])
    monkeypatch.setattr(type(b), "program", lambda self: "/bin/x")
    monkeypatch.setattr(type(b), "version", lambda self: "0.1")
    check = next(c for c in doctor.CHECKS if c.name == "AI tool")
    update = t("ai.old.fix", command=b.update_command())
    old = doctor.Line("fail", t("ai.old", tool=b.tool, version="0.1", oldest="9"), update)
    out = basics.needs([(check, [old])])
    assert out and t("setup.needs.sign_in", tool=b.tool) not in out[0][0] and out[0][1] == update
    crashed = doctor.Line("fail", "TimeoutError", "Please report this line.")  # never a fix the summary can't explain
    assert basics.needs([(check, [crashed])])[0][1] == t("setup.needs.ai_tool_problem.fix")
    out = basics.needs([(check, [doctor.Line("fail", t("ai.logged_out", tool=b.tool), "login")])])
    assert out[0][0] == t("setup.needs.sign_in", tool=b.tool)


def test_a_routed_summary_has_no_closing_line(monkeypatch, capsys):
    from harmonify import doctor
    from harmonify.setup import basics
    monkeypatch.setattr(doctor, "run", lambda *a, **k: [])
    basics.summary(setup.Ctx(again=False, from_command="migrate"))
    assert "harmonify migrate <" not in capsys.readouterr().out


def _all():
    """A required step for every step number (conftest leaves only the optional ones)."""
    return [setup.Step(n, f"setup.step.{n}", lambda ctx: "done", required=True, windows_only=n == 2)
            for n in setup.ORDER]


def _mac(monkeypatch, apps=None):
    """A Mac, its Your apps pick saved (None: not made yet)."""
    monkeypatch.setattr(setup.sys, "platform", "darwin")
    monkeypatch.setitem(config.SETTINGS, "source_apps", config.SOURCE_APPS_SETTING)
    if apps is not None:
        config.set_value("source_apps", apps)


@pytest.mark.parametrize("apps,total,android,xcode", [(None, 15, True, False), ("both", 16, True, True),
                                                      ("android", 15, True, False), ("ios", 15, False, True)])
def test_total_recounts_after_the_pick(monkeypatch, apps, total, android, xcode):
    _mac(monkeypatch, apps)
    assert setup.total() == total and setup.position(15) == 2
    assert (9 in setup._numbers(), 16 in setup._numbers()) == (android, xcode)
    assert setup.position(16) == 9 if xcode else True  # Xcode after Java


def test_your_apps_only_on_a_mac(monkeypatch):
    monkeypatch.setattr(setup.sys, "platform", "linux")
    assert 15 not in [s.n for s in setup.steps()] and 15 not in setup._numbers()
    assert config.source_apps() == "android"
    _mac(monkeypatch)
    monkeypatch.setattr(setup, "STEPS", _all())
    assert [s.n for s in setup.steps()][:3] == [1, 15, 3] and config.source_apps() == "android"  # unset


def test_your_apps_rows_in_the_leads_order(monkeypatch):
    _mac(monkeypatch)
    asked = []
    monkeypatch.setattr(terminal, "menu", lambda title, rows, **k: asked.append((title, rows, k["default"])) or 1)
    from harmonify.setup import basics

    step = next(s for s in basics.STEPS if s.n == 15)
    assert step.title == "setup.step.15" and step.run(setup.Ctx(again=False, from_command=None)) == "done"
    assert asked == [("Which apps will you migrate? harmonify sets up only what they need.",
                      ["Android apps", "iOS apps", "Both"], 0)]  # Android apps first
    assert config.source_apps() == "ios" and step.check() and step.answer() == "iOS apps"
    asked.clear()
    step.run(setup.Ctx(again=True, from_command=None))
    assert asked[0][2] == 1  # a pick made: it is the default


def test_new_steps_keep_old_markers(monkeypatch):
    """Older markers keep their numbers: an update asks only the new step, then resumes where it was."""
    _mac(monkeypatch)
    monkeypatch.setattr(setup, "STEPS", _all())
    for n in range(1, 9):
        setup.mark(n)
    assert setup.first_unfinished(False) == 15
    setup.mark(15)
    config.set_value("source_apps", "android")
    assert setup.first_unfinished(False) == 9 and set(map(str, range(1, 9))) <= set(setup.markers())


def test_welcome_on_a_mac_names_ios(monkeypatch):
    from harmonify.setup import basics
    monkeypatch.setattr(setup.sys, "platform", "darwin")
    seen = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: seen.append(k["why"]) or 0)
    assert basics.welcome()
    assert "iOS" in seen[0][0] and any("Xcode" in line for line in seen[0])


@pytest.mark.parametrize("pick,walked,left", [(1, 16, 9), (0, 9, 16)])
def test_the_pick_decides_this_walk(monkeypatch, pick, walked, left):
    """iOS apps: the Android device step is never shown, even in the walk that made the pick; Android apps: no Xcode."""
    from harmonify.setup import basics
    _mac(monkeypatch)
    ran = []

    def fake(n):
        return setup.Step(n, f"setup.step.{n}", lambda ctx: ran.append(n) or "done", required=True, windows_only=n == 2)

    apps = next(b for b in basics.STEPS if b.n == 15)
    monkeypatch.setattr(setup, "STEPS", [apps if n == 15 else fake(n) for n in setup.ORDER])
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: pick)
    assert setup.run_setup() == 0
    assert walked in ran and left not in ran


def test_a_skipped_xcode_step_shows_its_own_fixes(monkeypatch, capsys):
    """A skipped Xcode step's summary gives doctor's own fix for Xcode's state, never "continues at step 1"."""
    from harmonify import doctor
    from harmonify.setup import basics
    _mac(monkeypatch, "ios")
    monkeypatch.setattr(setup, "STEPS", [s if s.n != 16 else setup.Step(16, "setup.step.16", s.run) for s in _all()])
    for n in setup.ORDER:  # Xcode, optional, skipped
        setup.mark(n, skipped=n == 16)
    checks = {c.name: c for c in doctor.CHECKS}
    closed = doctor.Line("fail", t("xcode.closed"), t("xcode.closed.fix"))
    unknown = doctor.Line("fail", t("simulator.unknown", version="26.3"), t("simulator.unknown.fix"))
    monkeypatch.setattr(doctor, "run", lambda *a, **k: [(checks["Xcode"], [closed]),
                                                        (checks["iOS Simulator"], [unknown])])
    monkeypatch.setattr(basics, "_knows_command", lambda: True)
    basics.summary(setup.Ctx(again=False, from_command=None))
    out = capsys.readouterr().out
    assert "continues at step" not in out
    assert all(line.text in out and line.fix in out for line in (closed, unknown)), out
    crashed = doctor.Line("fail", "Xcode: broken")  # doctor._safe's line can have no fix: never a KeyError here
    assert basics.needs([(checks["Xcode"], [crashed])]) == [("Xcode: broken", t("doctor.crashed.fix"))]


def test_a_rerun_pick_adds_the_steps_after_it(monkeypatch):
    """A Mac set up for Android apps re-runs setup and picks Both: Xcode (16) is offered in that same walk."""
    from harmonify.setup import basics
    _mac(monkeypatch, "android")
    ran = []

    def fake(n):
        return setup.Step(n, f"setup.step.{n}", lambda ctx: ran.append(n) or "done", required=True, windows_only=n == 2)

    apps = next(b for b in basics.STEPS if b.n == 15)
    monkeypatch.setattr(setup, "STEPS", [apps if n == 15 else fake(n) for n in setup.ORDER])
    for n in setup.ORDER:
        if n != 16:
            setup.mark(n)
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 2)  # Both
    assert setup.run_setup() == 0
    assert config.source_apps() == "both" and 16 in ran and 9 in ran


def test_a_skip_replaces_a_done_marker_that_no_longer_holds(monkeypatch):
    """Esc on a step whose done marker no longer holds saves the skip; a done marker that holds is never replaced."""
    _mac(monkeypatch, "ios")
    holds = [True]
    monkeypatch.setattr(setup, "STEPS", [setup.Step(16, "setup.step.16", lambda ctx: "skipped",
                                                    check=lambda: holds[0])])
    setup.mark(16)
    setup.mark(16, skipped=True)  # a re-run's Esc while it holds: still done
    assert setup.markers()["16"] != setup.SKIPPED
    holds[0] = False  # Xcode removed
    assert setup.unfinished(True) == [16]
    assert setup.run_setup() == 0  # Esc on it
    assert setup.markers()["16"] == setup.SKIPPED and setup.unfinished(True) == []


def _project_signing(monkeypatch):
    """The real step 17 among stand-ins for the others, and its setting as Windows and a Mac register it."""
    from harmonify.setup import signing_files

    monkeypatch.setitem(config.SETTINGS, "project_signing", config.PROJECT_SIGNING_SETTING)
    step = next(s for s in signing_files.STEPS if s.n == 17)
    monkeypatch.setattr(setup, "STEPS", [s for s in _all() if s.n != 17] + [step])
    return step


def test_an_update_asks_once_whether_finished_projects_get_the_signing_files(monkeypatch):
    """An older install is asked once, on Windows and macOS, whether finished projects get the signing files."""
    step = _project_signing(monkeypatch)
    for n in setup.ORDER:
        if n != 17:
            setup.mark(n)
    for platform, left in (("win32", [17]), ("darwin", [17]), ("linux", [])):
        monkeypatch.setattr(setup.sys, "platform", platform)
        assert setup.unfinished(True, required=True) == left, platform
    monkeypatch.setattr(setup.sys, "platform", "darwin")
    assert setup.position(17) == setup.position(11) + 1 and config.value("project_signing") == ""
    from harmonify.cli import config as config_cli
    assert config_cli._shown("project_signing")[0] == t("config.value.project_signing_unset")  # never "not found"

    asked, answer = [], [None]
    monkeypatch.setattr(terminal, "menu", lambda title, rows, **k: asked.append((len(rows), k["default"])) or answer[0])
    ctx = setup.Ctx(again=False, from_command="harmonify migrate app")
    assert step.run(ctx) == "stop" and config.value("project_signing") == "" and not step.check()  # Esc: not answered
    for answer[0], saved in ((1, "off"), (0, "on")):
        assert step.run(ctx) == "done" and config.value("project_signing") == saved and step.check()
        assert config_cli._line("project_signing").startswith(f"project_signing = {saved} (")  # the answer
    assert asked == [(2, 0), (2, 0), (2, 1)]  # Yes first; then the saved answer
    setup.mark(17)
    assert setup.unfinished(True, required=True) == []
