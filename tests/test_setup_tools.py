import os
import sys
import webbrowser
from pathlib import Path

import pytest

from harmonify.messages import t
from harmonify.setup import tools
from harmonify.toolchain import huawei, paths


def _jdk(root, name, version, java=True):
    home = root / name
    (home / "bin").mkdir(parents=True)
    (home / "release").write_text(f'JAVA_VERSION="{version}"\n', encoding="utf-8")
    if java:  # bin/java, on Windows bin/java.exe
        paths.java(home).write_text("#!/bin/sh\n", encoding="utf-8")
        paths.java(home).chmod(0o755)
    return home


def test_java_choices_follow_the_tools(tmp_path, monkeypatch):
    """Step 8 offers exactly the Javas doctor accepts for the tools, newest first, never a JRE without java."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    jdks = home / ".jdks"
    j21, j17 = _jdk(jdks, "jdk-21", "21.0.5"), _jdk(jdks, "jdk-17", "17.0.12")
    _jdk(jdks, "jre-21", "21.0.5", java=False)
    _jdk(jdks, "jdk-11", "11.0.24")
    assert [j.home for j in tools.java_choices("6.1.1")] == [j21, j17]
    assert [j.home for j in tools.java_choices("26.0.0")] == [j21]


def test_a_java_the_sandbox_cant_read_is_never_the_pick_and_doctor_and_setup_say_why(tmp_path, monkeypatch):
    """On Windows a Java the sandbox can't read is never picked; setup and doctor say why."""
    import shutil

    from harmonify import config, doctor, terminal
    from harmonify.toolchain import java

    home = tmp_path / "home"
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    admins, mine = _jdk(tmp_path / "hmtools", "jdk-21", "21.0.5"), _jdk(home / ".jdks", "jdk-21", "21.0.4")
    monkeypatch.setenv("JAVA_HOME", str(admins))  # found first
    monkeypatch.setattr(java, "usable", lambda j: j.home != admins)
    assert config.java_home() == mine and [j.home for j in tools._usable_java(None)] == [mine]
    assert [line.mark for line in doctor._java()] == ["ok"]
    config.update(lambda data: data.update(java_home=str(admins)))  # the user's own choice: never skipped silently
    assert config.java_home() == mine and [line.text for line in doctor._java()][0] == t("box.java_admin", path=admins)
    assert not tools._java_holds()  # setup asks again
    shutil.rmtree(mine)
    notes = []
    monkeypatch.setattr(terminal, "note", lambda text, **k: notes.append(text))
    assert tools._usable_java(None) == [] and notes == [t("java.box_own", path=terminal.short_path(admins), major=21)]
    assert [(line.mark, line.text) for line in doctor._java()] == [("fail", t("box.java_admin", path=admins))]


def test_git_not_found_offers_download_or_a_link_and_opens_nothing(monkeypatch):
    from harmonify import setup, terminal
    from harmonify.system import git
    waits = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: pytest.fail("browser opened"))
    monkeypatch.setattr(tools.config, "windows_root", lambda: None)
    monkeypatch.setattr(git, "bash", lambda: None)
    monkeypatch.setattr(terminal, "open_link", lambda target: pytest.fail("opened without O"))
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: options.index(t("setup.git.myself")))
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: waits.append(k))  # None: Esc
    assert tools.git_step(setup.Ctx(again=False, from_command=None)) == "stop"
    assert waits[0]["link"] == tools.GIT_PAGE and waits[0]["esc"] == t("setup.esc.later")


def test_tools_later_stops_once_and_a_broken_folder_is_one_plain_line(tmp_path, monkeypatch, capsys):
    from harmonify import setup, terminal
    monkeypatch.setattr(tools.huawei, "find", lambda: [])
    (tmp_path / "half").mkdir()
    monkeypatch.setattr(tools.huawei, "check", lambda tl: [huawei.Problem("tools.npm", {})])
    monkeypatch.setattr(terminal, "open_link", lambda target: pytest.fail("opened without O"))
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: pytest.fail("browser opened"))
    answers, waits = iter([str(tmp_path / "half"), None]), []
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: waits.append((prompt, k)) or next(answers))
    monkeypatch.setattr(setup, "STEPS", [s for s in tools.STEPS if s.n == 7])
    assert setup.run_setup() == 1
    err = capsys.readouterr().err
    assert err.count("Setup stops here") == 1 and f"continues at step {setup.position(7)})" in err
    assert waits[0][1]["link"] == tuple(huawei.DOWNLOAD_SITES.values())
    assert t("setup.tools.incomplete") in err  # the note, flushed as the walk ends (the fake wait draws nothing)
    assert t("tools.npm") in waits[1][1]["more"]


def test_a_typed_zip_that_isnt_there_says_so(tmp_path, monkeypatch, capsys):
    """Not "is not a folder": the customer typed a zip's path, so the line says the path isn't there."""
    from harmonify import setup, terminal
    monkeypatch.setattr(tools.huawei, "find", lambda: [])
    gone = tmp_path / "OneDrive" / "tools.zip"
    answers = iter([str(gone), None])
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: next(answers))
    monkeypatch.setattr(setup, "STEPS", [s for s in tools.STEPS if s.n == 7])
    assert setup.run_setup() == 1
    assert t("setup.tools.missing", path=terminal.short_path(gone)) in capsys.readouterr().err


def test_a_folder_with_several_problems_is_one_plain_line_named_when_found(tmp_path, monkeypatch, capsys):
    from harmonify import setup, terminal
    tl = huawei.Tools(tmp_path / "found", "6.1.1.280", "clt")
    monkeypatch.setattr(tools.huawei, "find", lambda: [tl])
    monkeypatch.setattr(tools.huawei, "check", lambda x: [huawei.Problem("tools.npm", {}), huawei.Problem("tools.npm", {})])
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: None)
    monkeypatch.setattr(setup, "STEPS", [s for s in tools.STEPS if s.n == 7])
    setup.run_setup()
    err = capsys.readouterr().err
    assert err.count(t("setup.tools.incomplete")) == 1 and "found" in err



def test_a_saved_folder_passed_over_for_working_tools_says_why(tmp_path, monkeypatch, capsys):
    """A saved tools folder that stopped working is passed over for a working one, and setup says why."""
    import json

    from harmonify import config, terminal
    saved, other, good = (huawei.Tools(tmp_path / n, "clt", "6.1.1.280") for n in ("saved", "other", "good"))
    (good.root / "sdk/default").mkdir(parents=True)
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(saved.root)}),
                                                    encoding="utf-8")
    monkeypatch.setattr(tools.huawei, "find", lambda: [saved, other, good])
    monkeypatch.setattr(tools.huawei, "check", lambda tl: [] if tl == good else [huawei.Problem("tools.npm", {})])
    monkeypatch.setattr(terminal, "is_interactive", lambda: False)
    assert tools.tools_step(None) == "done"
    err = capsys.readouterr().err
    # the reason config and doctor give, as a warning line; the other refused folder isn't named
    assert "! " + t("tools.passed_over", path=saved.root, why=huawei.Problem("tools.npm", {}).text()) in err
    assert str(other.root) not in err
    assert config.value("harmonyos_tools_dir") == str(good.root)

@pytest.mark.parametrize("interactive", [True, False])
def test_the_older_tools_warning_never_blocks_step_7(tmp_path, monkeypatch, capsys, interactive):
    """Esc on the warning screen goes on; outside a terminal (a scripted setup) it's a note, never a refusal."""
    from harmonify import config, terminal
    tl = huawei.Tools(tmp_path / "found", "clt", "6.1.1.280")
    (tl.root / "sdk/default").mkdir(parents=True)
    monkeypatch.setattr(tools.huawei, "find", lambda: [tl])
    monkeypatch.setattr(tools.huawei, "check", lambda x: [])
    monkeypatch.setattr(tools.huawei, "warning", lambda version, api: "OLDER TOOLS")
    if not interactive:  # the real menu would raise NotATerminal
        monkeypatch.setattr(terminal, "is_interactive", lambda: False)
        assert tools.tools_step(None) == "done"
        assert "OLDER TOOLS" in capsys.readouterr().out
    else:
        from test_terminal import fake_keys
        frames = fake_keys(monkeypatch, ["enter", "esc"])  # Enter keeps the tools found, Esc on the warning
        with terminal.framed("H", t("setup.esc.stop")):  # step 7 is required: the frame's Esc stops setup
            assert tools.tools_step(None) == "done"
        warned = next(f for f in frames if "OLDER TOOLS" in "\n".join(f))
        assert t("setup.esc.continue") in warned[-1] and t("setup.esc.stop") not in warned[-1]
    assert config.value("harmonyos_tools_dir") == str(tl.root)


def test_working_older_tools_still_take_a_downloaded_zip(tmp_path, monkeypatch):
    """With working older tools, step 7 still takes a downloaded zip and uses the tools it unpacks."""
    from harmonify import config, terminal
    from test_huawei import user_zip
    monkeypatch.setattr(huawei, "KNOWN", {})  # no older-tools warning, and the zip is an unknown one (asked)
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    old = huawei.Tools(tmp_path / "old", "clt", "6.1.1.280")
    (old.root / "sdk/default").mkdir(parents=True)
    real_check = huawei.check
    monkeypatch.setattr(tools.huawei, "find", lambda: [old])
    monkeypatch.setattr(tools.huawei, "check", lambda tl: [] if tl == old else real_check(tl))
    z = user_zip(tmp_path, name="commandline-tools-linux-x64-26.0.0.865.zip", version="26.0.0.865")
    menus = []

    def menu(title, options, **k):
        menus.append(options)
        return k["default"] if len(menus) == 1 else len(options) - 1  # Enter, then the last item

    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "menu", menu)
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: str(z))
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: True)
    assert tools.tools_step(None) == "done"
    assert config.value("harmonyos_tools_dir") == str(old.root)
    assert menus[0] == [tools._item(old), t("setup.tools.use_zip")]
    assert tools.tools_step(None) == "done"
    assert huawei.tools(Path(config.value("harmonyos_tools_dir"))).version == "26.0.0.865"


def _working_tools_and_use_zip(tmp_path, monkeypatch, wait, version="6.0.1.268"):
    """Step 7's list with one working tools folder: "use a zip I downloaded" first, then Enter (the working tools)."""
    from harmonify import terminal
    old = huawei.Tools(tmp_path / "old", "clt", version)
    menus = []

    def menu(title, options, **k):
        menus.append(options)
        return len(options) - 1 if len(menus) == 1 else k["default"]

    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "menu", menu)
    monkeypatch.setattr(terminal, "wait", wait)
    return old, menus


def test_esc_while_waiting_for_a_downloaded_zip_keeps_the_working_tools(tmp_path, monkeypatch):
    escs = []
    old, menus = _working_tools_and_use_zip(tmp_path, monkeypatch, lambda prompt, poll, **k: escs.append(k["esc"]))
    assert tools._pick([old]) == old and len(menus) == 2  # back to the list, never a stopped setup
    assert escs == [t("setup.esc.back")]  # and its hint says so


@pytest.mark.parametrize("working, same", [("6.0.1.268", "6.0.1.268"),
                                           ("26.0.0", "26.0.0.865")])  # DevEco's: its SDK's 3-part version
def test_use_a_zip_asks_before_an_older_zip_and_takes_the_working_tools_own_again(tmp_path, monkeypatch, working, same):
    """An older zip is imported only after a yes; the working tools' own version is taken without asking."""
    from harmonify import terminal
    older, own = tmp_path / "tools.zip", tmp_path / f"commandline-tools-linux-x64-{same}.zip"  # renamed: read inside
    for z in (older, own):
        z.write_bytes(b"zip")
    answers = iter(map(str, (older, own, older)))
    old, _ = _working_tools_and_use_zip(tmp_path, monkeypatch, lambda prompt, poll, **k: next(answers), working)
    asked, yes = [], iter([False, True])
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: asked.append((q, k["default"])) or next(yes))
    monkeypatch.setattr(huawei, "refused", lambda p: ("6.0.1.251" if p == older else same, []))
    monkeypatch.setattr(huawei, "import_zip", lambda p, ask: huawei.Tools(p, "clt", same))
    monkeypatch.setattr(terminal, "page", lambda *a, **k: None)
    assert tools._command_line_tools(working=old).root == own  # no to the older zip, then its own
    assert tools._command_line_tools(working=old).root == older  # yes to the older zip
    assert asked == [(t("setup.tools.older", file=older.name, version=working), False)] * 2


@pytest.mark.parametrize("given", ["zip", "folder"])
def test_step_7_takes_the_dragged_zip_or_folder_and_never_looks_in_downloads(tmp_path, monkeypatch, given):
    """Step 7 takes the dragged zip or folder and never looks in Downloads."""
    from harmonify import config, terminal
    from test_huawei import user_zip
    decoy = user_zip(tmp_path / "home")  # other tools in Downloads: naming the folder (~/ paths) is fine, taking them not
    monkeypatch.setattr(tools.host, "downloads_dir", lambda: decoy.parent)
    monkeypatch.setattr(huawei, "KNOWN", {})  # an unknown zip: asked about, and yes
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    monkeypatch.setattr(tools.huawei, "find", lambda: [])
    if given == "zip":
        path = user_zip(tmp_path / "anywhere", name="commandline-tools-linux-x64-26.0.0.865.zip", version="26.0.0.865")
    else:
        path = tmp_path / "unpacked"
        (path / "sdk/default").mkdir(parents=True)
        monkeypatch.setattr(tools.huawei, "check", lambda tl: [])
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: str(path))
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: True)
    monkeypatch.setattr(terminal, "page", lambda *a, **k: None)
    assert tools.tools_step(None) == "done"
    saved = Path(config.value("harmonyos_tools_dir"))
    if given == "zip":
        assert huawei.tools(saved).version == "26.0.0.865" and path.parent not in saved.parents
    else:
        assert saved == path
    assert decoy.parent not in saved.parents and sorted(decoy.parent.iterdir()) == [decoy]


def test_the_folder_the_zip_was_unpacked_into_is_taken(tmp_path, monkeypatch):
    """Dragging the folder Huawei's zip was unpacked into uses the tools one level down."""
    outer, inner = tmp_path / "unpacked", tmp_path / "unpacked/command-line-tools"
    inner.mkdir(parents=True)
    (inner / "version.txt").write_text("Command Line Tools(linux-x64)\nVersion: 6.1.1.280\n", encoding="utf-8")
    monkeypatch.setattr(huawei, "check", lambda tl: [] if tl.root == inner else [huawei.Problem("tools.npm", {})])
    tl, _ = tools._folder(str(outer))
    assert tl is not None and tl.root == inner and tl.version == "6.1.1.280"


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a folder this user can't read")
def test_a_folder_whose_only_subfolder_cant_be_read_is_refused_not_a_crash(tmp_path, monkeypatch):
    locked = tmp_path / "drive/lost+found"  # a USB drive's root: its one subfolder belongs to root
    locked.mkdir(parents=True)
    locked.chmod(0)
    monkeypatch.setattr(huawei, "check", lambda tl: [huawei.Problem("tools.npm", {})])
    try:
        assert tools._folder(str(locked.parent))[0] is None
    finally:
        locked.chmod(0o700)


def test_a_folder_java_cant_read_or_macos_marked_says_so_not_incomplete(tmp_path):
    tl = huawei.Tools(tmp_path / "found", "clt", "6.1.1.280")
    line, _ = tools._refused(tl, [huawei.Problem("config.harmonyos_tools_chars", {"path": tl.root})])
    assert line == t("setup.tools.chars", path=tools.terminal.short_path(tl.root))
    marked = huawei.Problem("tools.quarantined.macos", {"path": tl.root})
    line, _ = tools._refused(tl, [marked, huawei.Problem("tools.npm", {})])
    assert line == t("tools.quarantined.macos", path=tl.root)


def test_a_found_folder_missing_only_the_guard_hook_says_update_harmonify(tmp_path):
    tl = huawei.Tools(tmp_path / "found", "clt", "26.0.0.865")
    line, _ = tools._refused(tl, [huawei.Problem("tools.hook", {})])
    assert line == t("tools.hook.update")



def _xcode(monkeypatch, found, rts=()):
    """The Xcode step on a Mac: `found` the Xcode(s) installed() returns in turn, `rts` its runtimes."""
    from harmonify import terminal
    from harmonify.toolchain import xcode
    seq = iter(found)
    last = [None]

    def installed():
        last[0] = next(seq, last[0])
        return last[0]

    monkeypatch.setattr(xcode, "installed", installed)
    monkeypatch.setattr(xcode, "runtimes", lambda x: list(rts))
    monkeypatch.setattr(terminal, "open_link", lambda target: pytest.fail("opened without O"))
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: pytest.fail("browser opened"))
    return xcode


def _run_step():
    from harmonify import setup
    return tools.xcode_step(setup.Ctx(again=False, from_command=None))


def _x(version):
    from harmonify.toolchain import xcode
    return xcode.Xcode(Path("/Applications/Xcode.app"), version, int(version.split(".")[0]))


def _r(version):
    from harmonify.toolchain import xcode
    return xcode.Runtime(f"iOS-{version}", f"iOS {version}", tuple(map(int, version.split("."))), ("iPhone 16",))


def test_xcode_wait_offers_app_store_with_o(monkeypatch):
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [None])
    waits = []
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: waits.append((prompt, k)))  # Esc
    assert _run_step() == "skipped"
    prompt, k = waits[0]
    assert prompt == t("setup.xcode.wait") and k["link"] == xcode.APP_STORE and k["esc"] == t("setup.esc.later")
    assert k["why"] == [t("setup.xcode.need.macos")] and k["typed"] is False


def test_xcode_older_than_16_says_update(monkeypatch):
    from harmonify import terminal
    _xcode(monkeypatch, [_x("15.4"), _x("15.4"), _x("26.3")], [_r("26.3")])
    waits = []
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: waits.append((prompt, k)) or poll())
    assert _run_step() == "skipped"  # the poll still sees 15.4: Esc
    assert waits[0][0] == t("setup.xcode.wait_update")
    assert waits[0][1]["why"] == [t("setup.xcode.old.macos", version="15.4", min=16)]


def test_older_runtime_is_ready_without_a_download(monkeypatch, capsys):
    from harmonify import terminal
    _xcode(monkeypatch, [_x("26.3")], [_r("18.6")])
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: pytest.fail("asked"))
    notes = []
    monkeypatch.setattr(terminal, "note", lambda text, **k: notes.append(text))
    assert _run_step() == "done" and notes == [t("setup.xcode.ready", version="26.3", runtime="iOS 18.6")]


def test_runtime_asks_yes_default_and_do_this_later(monkeypatch):
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [_x("26.3")])
    asked = []
    monkeypatch.setattr(terminal, "menu", lambda title, rows, **k: asked.append((title, rows, k)) or 1)
    monkeypatch.setattr(xcode, "download", lambda x, err: pytest.fail("downloaded"))
    assert _run_step() == "skipped"
    title, rows, k = asked[0]
    assert title == t("setup.xcode.runtime_ask") and rows == [t("term.yes"), t("setup.later")]
    assert k["default"] == 0 and k["why"] == [t("setup.xcode.runtime_why", version="26.3", gb=xcode.RUNTIME_GB)]


def test_runtime_download_yes_waits_for_xcode(monkeypatch):
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [_x("26.3")])
    rts = []
    monkeypatch.setattr(xcode, "runtimes", lambda x: list(rts))
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 0)
    monkeypatch.setattr(tools.shutil, "disk_usage", lambda p: type("U", (), {"free": 50e9})())

    class Proc:
        returncode = None

        def poll(self):
            rts.append(_r("26.3"))
            self.returncode = 0
            return 0

    monkeypatch.setattr(xcode, "download", lambda x, err: Proc())
    waits = []
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: waits.append((prompt, k)) or poll())
    monkeypatch.setattr(terminal, "note", lambda *a, **k: None)
    assert _run_step() == "done" and waits[0][0] == t("setup.xcode.downloading", gb=xcode.RUNTIME_GB)


def test_runtime_download_needs_the_space(monkeypatch):
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [_x("26.3")])
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 0)
    monkeypatch.setattr(tools.shutil, "disk_usage", lambda p: type("U", (), {"free": 5.2e9})())
    monkeypatch.setattr(xcode, "download", lambda x, err: pytest.fail("downloaded"))
    notes = []
    monkeypatch.setattr(terminal, "note", lambda text, **k: notes.append(text))
    assert _run_step() == "skipped" and notes == [t("setup.xcode.space", gb=xcode.RUNTIME_GB, free="5.2")]


def test_the_xcode_waits_see_what_was_installed_meanwhile(monkeypatch):
    """The Xcode waits ask afresh each poll, and runtimes are read again after a download."""
    import json

    from harmonify import terminal
    from harmonify.toolchain import xcode
    answers = {"-p": "/Applications/Xcode.app/Contents/Developer\n", "-j": json.dumps({"runtimes": []})}
    monkeypatch.setattr(xcode, "_run", lambda *argv, developer="", timeout=10: answers.get(argv[-1], ""))
    assert not tools._xcode_holds()  # setup's check before the step: no Xcode yet
    runtime = {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-3", "name": "iOS 26.3", "version": "26.3",
               "isAvailable": True, "supportedDeviceTypes": [{"name": "iPhone 17", "productFamily": "iPhone"}]}

    class Proc:
        returncode = 0

        def poll(self):
            answers["-j"] = json.dumps({"runtimes": [runtime]})  # downloaded
            return 0

    def wait(prompt, poll, **k):
        answers["-version"] = "Xcode 26.3\n"  # the customer installs Xcode meanwhile
        return poll()

    monkeypatch.setattr(xcode, "download", lambda x, err: Proc())
    monkeypatch.setattr(terminal, "wait", wait)
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 0)
    monkeypatch.setattr(tools.shutil, "disk_usage", lambda p: type("U", (), {"free": 50e9})())
    notes = []
    monkeypatch.setattr(terminal, "note", lambda text, **k: notes.append(text))
    assert _run_step() == "done" and notes == [t("setup.xcode.ready", version="26.3", runtime="iOS 26.3")]


def test_the_free_space_is_the_simulator_runtimes_volume(monkeypatch):
    """Free space is measured on the Simulator runtimes' volume, never the home folder's."""
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [_x("26.3")])
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 0)
    measured = []
    monkeypatch.setattr(tools.shutil, "disk_usage", lambda p: measured.append(Path(p)) or type("U", (), {"free": 1e9})())
    monkeypatch.setattr(terminal, "note", lambda *a, **k: None)
    monkeypatch.setattr(xcode, "download", lambda x, err: pytest.fail("downloaded"))
    assert _run_step() == "skipped"
    assert measured and measured[0] in [xcode.RUNTIMES_DIR, *xcode.RUNTIMES_DIR.parents] and measured[0].exists()
    assert measured[0] != Path.home()


def test_an_xcode_never_opened_says_open_it(monkeypatch):
    """An Xcode never opened says to open it, not install it, and the screen follows when it is installed meanwhile."""
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [None, None, None, _x("26.3")], [_r("26.3")])
    there = iter([False, True])
    monkeypatch.setattr(xcode, "found", lambda: next(there, True))
    waits = []

    def wait(prompt, poll, **k):  # polls until something comes, as the real one does
        waits.append((prompt, k))
        return next(got for _ in range(5) if (got := poll()) is not None)

    monkeypatch.setattr(terminal, "wait", wait)
    monkeypatch.setattr(terminal, "note", lambda *a, **k: None)
    assert _run_step() == "done"
    assert [(p, k["why"]) for p, k in waits] == [(t("setup.xcode.wait"), [t("setup.xcode.need.macos")]),
                                                 (t("setup.xcode.wait_open"), [t("setup.xcode.closed.macos")])]
    assert waits[0][1]["link"] == xcode.APP_STORE and waits[1][1]["link"] == ""  # nothing to open in the App Store


def test_a_simctl_that_cant_answer_offers_no_download(monkeypatch):
    """runtimes() None (simctl failed or timed out) says to open Xcode; the 8 GB download isn't offered."""
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [_x("26.3")])
    monkeypatch.setattr(xcode, "runtimes", lambda x: None)
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: pytest.fail("download offered"))
    notes = []
    monkeypatch.setattr(terminal, "note", lambda text, **k: notes.append(text))
    assert _run_step() == "skipped" and notes == [t("setup.xcode.unknown", version="26.3")]
    assert not tools._xcode_holds() and tools._xcode_answer() == ""


def _download(monkeypatch, proc, wait):
    from harmonify import terminal
    xcode = _xcode(monkeypatch, [_x("26.3")])
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: 0)
    monkeypatch.setattr(tools.shutil, "disk_usage", lambda p: type("U", (), {"free": 50e9})())
    monkeypatch.setattr(xcode, "download", lambda x, err: proc.started(err) or proc)
    monkeypatch.setattr(terminal, "wait", wait)
    notes = []
    monkeypatch.setattr(terminal, "note", lambda text, **k: notes.append(text))
    return notes


class _Proc:
    def __init__(self, code=None, err=b""):
        self.code, self.err, self.returncode, self.calls = code, err, None, []

    def started(self, err):
        err.write(self.err)
        err.flush()

    def poll(self):
        self.returncode = self.code
        return self.code

    def terminate(self):
        self.calls.append("terminate")

    def wait(self, timeout=None):
        self.calls.append("wait")
        self.returncode = -15
        return -15


def test_esc_on_the_download_waits_for_xcodebuild_to_end(monkeypatch):
    """Esc stops the download and waits for xcodebuild to end, never leaving it behind."""
    proc = _Proc()
    _download(monkeypatch, proc, lambda prompt, poll, **k: None)  # Esc
    assert _run_step() == "skipped" and proc.calls == ["terminate", "wait"]


def test_a_failed_download_says_why(monkeypatch):
    """A failed download shows xcodebuild's last error line under the failure."""
    proc = _Proc(70, b"Downloading iOS 26.3...\nerror: The operation couldn't be completed. (no space)\n\n")
    notes = _download(monkeypatch, proc, lambda prompt, poll, **k: poll())
    assert _run_step() == "skipped"
    assert notes == [t("setup.xcode.failed") + "\n" + t("setup.xcode.failed_why",
                                                         line="error: The operation couldn't be completed. (no space)")]


def test_saved_tools_macos_still_marks_reopen_their_step(tmp_path, monkeypatch):
    """Saved tools macOS still marks as downloaded reopen the tools step, which says how to fix it."""
    import json

    from harmonify import config
    from harmonify.system import host

    root = tmp_path / "tools"
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(root)}), encoding="utf-8")
    monkeypatch.setattr(tools.java, "tools_version", lambda r: "17")
    monkeypatch.setattr(tools.huawei, "sdk_api", lambda r: None)
    monkeypatch.setattr(host, "quarantined", lambda p: False)
    assert tools._tools_hold()
    monkeypatch.setattr(host, "quarantined", lambda p: p == paths.node(root))
    assert not tools._tools_hold()
    monkeypatch.setattr(host, "quarantined", lambda p: p == paths.hdc(root))  # hdc alone
    assert not tools._tools_hold()


def test_a_marked_folders_command_is_its_own_unwrapped_note(tmp_path, monkeypatch):
    """setup shows macOS's mark's command to copy under the refusal, as written (never wrapped)."""
    notes = []
    monkeypatch.setattr(tools.terminal, "note", lambda text, **k: notes.append((text, k.get("wrap", True))))
    root = tmp_path / "it's tools"
    tools._command_note([huawei.Problem("tools.npm", {}),
                         huawei.Problem("tools.quarantined.macos", {"path": root, "command": huawei.unmark_command(root)})])
    assert notes == [(huawei.unmark_command(root), False)]
    zip_only = huawei.Problem("tools.quarantined.macos.zip", {})  # a folder name printable() changes: no command
    tools._command_note([zip_only])
    assert notes == [(huawei.unmark_command(root), False)]
    assert tools._refused(huawei.Tools(root, "clt", "6.1.1.280"), [zip_only])[0] == t("tools.quarantined.macos.zip")
