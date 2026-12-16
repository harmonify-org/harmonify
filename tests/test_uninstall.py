import errno
import os
from pathlib import Path

import pytest

from harmonify import cli, config, signing, terminal
from harmonify import uninstall as un
from harmonify.ai import backend
from harmonify.messages import t
from harmonify.migration import index, layout
from harmonify.system import files, host, processes, secret_store

from test_index import make
from test_terminal import plain

REAL_STOP = un.stop_started  # the setup fixture replaces it


class FakeCodex:
    """A Codex backend whose program is a stand-in recording its argv and CODEX_HOME."""

    name, driver, tool, provider = "gpt", "codex", "Codex", "OpenAI"
    stand_in: Path

    def program(self):
        return FakeCodex.stand_in

    def env(self, m):
        return {"PATH": "/usr/bin:/bin", "CODEX_HOME": str(config.config_path() / "ai/codex")}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A settings folder (marked) with two saved passwords, a container (marked root) holding the marked tool folder,
    a file of the user's and an old migrations folder no longer in the index, an unmarked folder where harmonify's
    program folder would be, an indexed migration elsewhere, and a stand-in Codex."""
    home = tmp_path / "home"
    (home / ".local/share/harmonify").mkdir(parents=True)  # unmarked: not harmonify's
    (home / ".local/share/harmonify/mine.txt").write_text("the user's", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    config.config_dir()
    root = config.windows_root() or tmp_path / "Harmonify"  # Windows: the root holds the tool folder
    config.private_dir(root, "root")
    tools = config.private_dir(root / "tools", "tools")
    (tools / "java/temurin-21").mkdir(parents=True)
    (tools / "java/temurin-21/bin").write_text("java", encoding="utf-8")
    (root / "notes.txt").write_text("the user's", encoding="utf-8")
    for old in ("Old_20261001-100000", "Old_20261002-100000"):
        (root / "Projects" / old / "harmonify-data/records").mkdir(parents=True)
        (root / "Projects" / old / "harmonify-data/records/migration.json").write_text("{}", encoding="utf-8")
    if config.windows_root() is None:
        config.set_value("tools_dir", str(tools))
    secret_store.put("api-key-gpt", "pw-one-123")
    secret_store.put("proxy-password", "pw-two-456")
    m = make("Cool_20261025-100000")
    stand_in = tmp_path / "codex"
    log = tmp_path / "codex.log"
    stand_in.write_text(f'#!/bin/sh\nprintf "%s|%s\\n" "$*" "$CODEX_HOME" >> "{log}"\n', encoding="utf-8")
    stand_in.chmod(0o755)
    monkeypatch.setattr(FakeCodex, "stand_in", stand_in, raising=False)
    monkeypatch.setitem(backend.BACKENDS, "gpt", ("test_uninstall", "FakeCodex"))
    monkeypatch.setitem(backend.BACKENDS, "claude", ("test_uninstall", "FakeCodex"))  # never the real one's program
    stopped = []
    monkeypatch.setattr(un, "stop_started", stopped.append)
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "text", lambda prompt, default="", **k: default)  # Enter: the folder offered
    return type("Setup", (), dict(home=home, root=root, tools=tools, migration=m, log=log, stopped=stopped))


def test_only_marked_folders_never_a_migration_never_a_container(setup, monkeypatch, capsys):
    """After "y" only marked folders and saved passwords go, the AI tool is never run, and a second run deletes nothing."""
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    settings = config.config_path()
    assert cli.main(["uninstall"]) == 0, capsys.readouterr().err
    out = capsys.readouterr().out
    assert not settings.exists() and not setup.tools.exists()
    assert secret_store.get("api-key-gpt") is None and secret_store.get("proxy-password") is None
    assert not setup.log.exists()
    assert "Codex's own sandbox setup and company policies stay on this computer" in out
    assert (setup.root / "notes.txt").read_text(encoding="utf-8") == "the user's"
    assert all((setup.root / "Projects" / o / "harmonify-data/records/migration.json").is_file()
               for o in ("Old_20261001-100000", "Old_20261002-100000"))
    assert f"kept {setup.root}: holds migrations" in out
    assert (setup.home / ".local/share/harmonify/mine.txt").read_text(encoding="utf-8") == "the user's"
    if os.name != "nt":  # Windows' program folder goes through the installer's helper, never gathered here
        assert f"kept {setup.home / '.local/share/harmonify'}: harmonify didn't create it" in out
    assert setup.migration.record_file.is_file() and setup.stopped == [setup.tools]

    assert cli.main(["uninstall"]) == 0
    assert "harmonify found nothing of its own to remove" in capsys.readouterr().out and not settings.exists()


def test_uninstall_says_the_key_files_note_once(setup, monkeypatch, capsys):
    """What goes and what stays are two groups above the question (default No); the migrations' notes are said once."""
    other = make("Note_20261024-100000")
    asked = []
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: asked.append(k) or False)
    assert cli.main(["uninstall"]) == 1
    out = plain(capsys.readouterr().out)
    lines = out.splitlines()
    assert lines[0] == "Uninstall harmonify?" and "Deletes" in lines and "Keeps your 2 migrations" in out
    assert out.count("They still hold copies of your project's key and settings files.") == 1
    assert out.count("Stopped ones can be continued after a reinstall.") == 1
    for m in (setup.migration, other):
        assert any(line.split()[:3] == [m.name, "‖", "stopped"] for line in lines), out
    assert asked[0]["default"] is False and setup.migration.record_file.is_file()
    again = t("uninstall.project_signing")  # said only when a finished project points to the signing files
    assert again not in out
    record = layout.open(other.folder)[1] | {"project_signing": "1"}
    layout.write_record(other, record)
    index.add(other, record)
    assert cli.main(["uninstall"]) == 1
    assert " ".join(plain(capsys.readouterr().out).split()).count(again) == 1


def test_a_settings_folder_harmonify_didnt_make_is_kept_and_said_to_hold_its_files(setup, monkeypatch, capsys):
    """A settings folder without harmonify's marker is kept whole, and the kept line says its signing copies are in it."""
    settings = config.config_path()
    (settings / files.MARKER).unlink()
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    assert cli.main(["uninstall"]) == 0
    out = capsys.readouterr().out
    assert settings.is_dir() and f"kept {settings}: harmonify didn't create it" in out and "signing copies" in out


def test_a_usb_rule_the_user_removed_is_not_listed_as_left(setup, tmp_path, monkeypatch, capsys):
    """The leftovers list names the USB rule only while its file is still there."""
    there, gone = tmp_path / "51-there.rules", tmp_path / "51-gone.rules"
    there.write_text("rule", encoding="utf-8")
    monkeypatch.setattr(un, "system_changes", lambda: [{"what": "udev_rule", "path": str(p)} for p in (there, gone)])
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    assert cli.main(["uninstall"]) == 0
    out = capsys.readouterr().out
    assert f"the USB rule {there}:" in out and str(gone) not in out


def test_signing_files_saved_and_checked_first(setup, tmp_path, monkeypatch, capsys):
    """Signing files are saved first, without passwords; a failed or short copy stops uninstall before any delete."""
    keys = tmp_path / "saved"
    keys.mkdir()
    (keys / "keystore.p12").write_bytes(os.urandom(2048))
    (keys / "cert.cer").write_bytes(b"-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    saved = [(keys / "keystore.p12", "debug.p12"), (keys / "cert.cer", "debug.cer")]
    monkeypatch.setattr(signing, "saved_files", lambda: saved)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    settings = config.config_path()

    def kept_everything():
        assert settings.is_dir() and setup.tools.is_dir() and not setup.log.exists()
        assert secret_store.get("api-key-gpt") == "pw-one-123" and secret_store.get("proxy-password") == "pw-two-456"

    readonly = tmp_path / "ro"  # a file where the folder would go: no folder can be made in it, on every OS (Windows
    readonly.write_text("x", encoding="utf-8")  # ignores a folder's mode bits)
    monkeypatch.setattr(host, "downloads_dir", lambda: readonly)
    assert cli.main(["uninstall"]) == 1
    assert f"couldn't be saved to {readonly / 'harmonify-signing'}" in capsys.readouterr().err
    kept_everything()

    downloads = tmp_path / "O'Neil's_Downloads"  # Enter keeps the offered folder, never decoded
    monkeypatch.setattr(host, "downloads_dir", lambda: downloads)

    def short(src, dst):
        dst.write_bytes(src.read_bytes()[:-1])

    with monkeypatch.context() as m:
        m.setattr(un, "_copy", short)
        assert cli.main(["uninstall"]) == 1
    assert "differs from the original" in capsys.readouterr().err
    kept_everything()

    (downloads / "harmonify-signing").mkdir(parents=True, exist_ok=True)
    (downloads / "harmonify-signing" / "theirs.txt").write_text("x", encoding="utf-8")
    assert cli.main(["uninstall"]) == 0, capsys.readouterr().err
    dest = downloads / "harmonify-signing-2"
    assert sorted(p.name for p in dest.iterdir()) == ["debug.cer", "debug.p12"]
    assert all((dest / name).read_bytes() == src.read_bytes() for src, name in saved)
    assert not [p for p in dest.iterdir() if b"pw-one-123" in p.read_bytes() or b"pw-two-456" in p.read_bytes()]
    assert f"your signing files in {dest}" in capsys.readouterr().out and not settings.exists()


def test_save_folder_inside_a_deleted_folder_is_asked_again(setup, tmp_path, monkeypatch, capsys):
    """A save folder inside a folder uninstall deletes is refused and asked again; the files land outside and stay."""
    keys = tmp_path / "saved"
    keys.mkdir()
    (keys / "keystore.p12").write_bytes(os.urandom(512))
    monkeypatch.setattr(signing, "saved_files", lambda: [(keys / "keystore.p12", "debug.p12")])
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(host, "downloads_dir", lambda: tmp_path / "Downloads")
    inside, outside = config.config_path() / "keys", tmp_path / "out"
    with monkeypatch.context() as m:  # the offered folder itself inside one: stop, never ask the same forever
        m.setattr(host, "downloads_dir", lambda: config.config_path())
        assert cli.main(["uninstall"]) == 1
    assert "is inside a folder harmonify uninstall deletes" in capsys.readouterr().err and config.config_path().is_dir()
    answers = [str(inside), str(outside)]
    monkeypatch.setattr(terminal, "text", lambda prompt, default="", **k: answers.pop(0))
    assert cli.main(["uninstall"]) == 0, capsys.readouterr().err
    assert f"{inside} is inside a folder harmonify uninstall deletes" in capsys.readouterr().err and not answers
    assert (outside / "debug.p12").read_bytes() == (keys / "keystore.p12").read_bytes()
    assert not config.config_path().exists()


class _Listing(list):  # os.scandir's answer, in an order the test picks
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.mark.parametrize("marker_first", [True, False])
def test_marker_goes_last_so_a_stopped_delete_can_be_finished(tmp_path, monkeypatch, marker_first):
    """A folder's marker is unlinked last, so a stopped delete leaves a folder harmonify still knows and finishes later."""
    tools = config.private_dir(tmp_path / "tools", "tools")
    for name in ("a.txt", "b.txt"):
        (tools / name).write_text("x", encoding="utf-8")
    (tools / "java").mkdir()
    (tools / "java/bin").write_text("x", encoding="utf-8")
    real_scandir, real_unlink = os.scandir, os.unlink

    def scandir(path="."):
        with real_scandir(path) as it:
            entries = sorted(it, key=lambda e: (e.name != files.MARKER) == marker_first)
        return _Listing(entries)

    unlinked, stop = [], [True]

    def unlink(path, *, dir_fd=None):
        name = os.path.basename(os.fspath(path))
        if name == "b.txt" and stop[0]:
            raise OSError(errno.EIO, "stopped here")
        unlinked.append(name)
        real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "unlink", unlink)
    assert [f.why for f in un.delete(un.folder(tools), [])] == ["uninstall.why.other_files"]
    assert files.marked(tools) == "tools"
    stop[0] = False
    assert un.delete(un.folder(tools), []) == [] and not tools.exists()
    assert unlinked[-1] == files.MARKER and unlinked.count(files.MARKER) == 1


def test_program_folder_goes_last_and_no_settings_folder_is_made(tmp_path, monkeypatch):
    """Linux deletes harmonify's own program folder last, and ending what harmonify started makes no settings folder."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    settings = config.config_dir()
    tools = config.private_dir(tmp_path / "tools", "tools")
    program = config.private_dir(tmp_path / "program", "program")
    assert [f.path for f in un.gather([program, settings, tools])] == [tools, settings, program]
    files.remove_tree(settings)
    from harmonify.devices import servers

    monkeypatch.setattr(servers, "server_program", lambda port, name: None)
    monkeypatch.setattr(processes, "run_slices", lambda t: [])
    un.stop_started(tools)
    assert not settings.exists()


@pytest.mark.symlinks
@pytest.mark.posix  # shell files and the ~/.local/bin link: the Linux install's; Windows has its Path entry
def test_rc_lines_and_link(tmp_path, monkeypatch):
    """Only harmonify's exact PATH line leaves each shell file, and the command link goes only if it points to the program."""
    home = tmp_path / "home"
    (home / ".local/bin").mkdir(parents=True)
    profile = home / ".profile"
    profile.write_text(f"export A=1\n{un.RC_LINE}\n# {un.RC_LINE}\n", encoding="utf-8")
    profile.chmod(0o640)
    (home / ".bashrc").write_text(f"x\n{un.RC_LINE}", encoding="utf-8")
    (home / ".bash_profile").write_text(f"{un.RC_LINE}\n", encoding="utf-8")  # macOS's login bash
    (home / ".bash_login").write_text(f"{un.RC_LINE}\n", encoding="utf-8")  # its second choice
    dotfiles = tmp_path / "dotfiles/zshrc"  # a dotfile manager's link: never rewritten through, listed instead
    dotfiles.parent.mkdir()
    dotfiles.write_text(f"{un.RC_LINE}\n", encoding="utf-8")
    (home / ".zshrc").symlink_to(dotfiles)
    assert un.remove_rc_lines(home) == [home / ".zshrc"]
    assert dotfiles.read_text(encoding="utf-8") == f"{un.RC_LINE}\n"
    assert profile.read_text(encoding="utf-8") == f"export A=1\n# {un.RC_LINE}\n" and profile.stat().st_mode & 0o777 == 0o640
    assert (home / ".bashrc").read_text(encoding="utf-8") == "x\n"
    assert (home / ".bash_profile").read_text(encoding="utf-8") == ""
    assert (home / ".bash_login").read_text(encoding="utf-8") == ""
    program = home / ".local/share/harmonify"
    (home / ".local/bin/harmonify").symlink_to(tmp_path / "elsewhere/bin/harmonify")
    un.remove_link(home, program)
    assert (home / ".local/bin/harmonify").is_symlink()
    (home / ".local/bin/harmonify").unlink()
    (home / ".local/bin/harmonify").symlink_to(program / "bin/harmonify")
    un.remove_link(home, program)
    assert not os.path.lexists(home / ".local/bin/harmonify")


@pytest.mark.posix  # a tool folder is left in place only by a move, which Windows never makes
def test_servers_in_a_left_tool_folder_stop_before_it_goes(setup, tmp_path, monkeypatch, capsys):
    """uninstall stops harmonify's hdc server in a left tool folder, from there, before deleting it; other adb stays."""
    from harmonify import cache
    from harmonify.devices import servers

    left = config.private_dir(tmp_path / "left-tools", "tools")
    hdc = left / "harmonyos/6.1.1.280/hdc"
    hdc.parent.mkdir(parents=True)
    said = tmp_path / "said"
    hdc.write_text(f'#!/bin/sh\necho "$0 $1" >> {said}\n', encoding="utf-8")
    hdc.chmod(0o755)
    config.update(lambda data: data.update({cache.LEFT_IN_PLACE: [str(left)]}))
    running = {"hdc": servers.Ours(hdc), "adb": servers.Ours(tmp_path / "adb")}
    monkeypatch.setattr(servers, "server_program", lambda port, name: running[name])
    monkeypatch.setattr(processes, "sweep_namespace", lambda: None)
    monkeypatch.setattr(un, "stop_started", REAL_STOP)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    assert cli.main(["uninstall"]) == 0, capsys.readouterr().err
    assert said.read_text(encoding="utf-8") == f"{hdc} kill\n"  # run from the left folder: before it was deleted
    assert not left.exists()


def test_phone_screens_are_set_back_before_the_settings_folder_goes(setup, monkeypatch, capsys):
    """uninstall sets back a connected phone's screen setting first and names the one it can't, never silently."""
    from harmonify.devices import matching, phone_state
    from harmonify.devices.matching import Device
    from harmonify.migration import phones

    an, hm = Device("android", "A1", "device"), Device("harmonyos", "HM9", "Connected")
    phone_state._change(an, "stay_on_while_plugged_in", {"kind": "android", "serial": "A1", "setting": "stay_on_while_plugged_in", "before": "0"})
    phone_state._change(hm, "screen_off_override", {"kind": "harmonyos", "serial": "HM9", "setting": "screen_off_override"})
    for serial in ("B2", "emulator"):  # the AI's change on an unplugged phone, and on harmonify's emulator
        phone_state._change(Device("android", serial, "device"), "global/animator_duration_scale",
                            {"kind": "android", "serial": serial, "setting": "global/animator_duration_scale",
                             "before": "1.0"})
    monkeypatch.setattr(phones.servers, "start_servers", lambda *a: None)
    monkeypatch.setattr(matching, "listed", lambda kind, **k: [an] if kind == "android" else [])  # HM9 unplugged
    calls = []
    monkeypatch.setattr(phone_state, "_shell", lambda d, c: calls.append((d.serial, c)) or "0\n")
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    assert cli.main(["uninstall"]) == 0
    out = capsys.readouterr().out
    assert ("A1", "settings put global stay_on_while_plugged_in 0") in calls and "A1" not in out
    assert "the HarmonyOS phone HM9: its screen stays on longer" in out and not config.config_path().exists()
    assert "B2: settings the AI changed are still as it set them (global animator_duration_scale)" in out
    assert "B2: its screen" not in out and "emulator" not in out


def test_a_left_tool_folder_emptied_by_hand_still_goes(setup, tmp_path, monkeypatch):
    """A marked left tool folder the user emptied still goes; one holding the user's own JDK is never touched."""
    from harmonify import cache

    left = config.private_dir(tmp_path / "left-tools", "tools")
    mine = config.private_dir(tmp_path / "left-mine", "tools")
    (mine / "myjdk/bin").mkdir(parents=True)
    config.update(lambda data: data.update({cache.LEFT_IN_PLACE: [str(left), str(mine)]}))
    monkeypatch.setattr(un, "stop_started", lambda *folders: None)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    assert cli.main(["uninstall"]) == 0
    assert not left.exists() and (mine / "myjdk/bin").is_dir()


@pytest.mark.parametrize("state, said", [("config.root_taken.windows", "another Windows account owns it"),
                                         ("config.root_open.windows", "other Windows accounts can change it"),
                                         ("lookup", "ProgramData"), ("missing", "")])
def test_a_root_another_account_owns_leaves_uninstall_this_accounts_own(tmp_path, monkeypatch, capsys, state, said):
    """On a shared Windows PC, a root another account owns is left untouched; uninstall removes only this account's own."""
    import sys
    import types

    import harmonify.system
    from harmonify import update
    from harmonify.cli import uninstall as uninstall_cli

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("HARMONIFY_CONFIG_DIR")  # Windows' default: the settings folder in that root
    program = config.private_dir(tmp_path / "program", "program")
    monkeypatch.setattr(update, "program", lambda: program)
    root = tmp_path / "ProgramData" / "Harmonify"
    root.parent.mkdir()  # ProgramData is always there: a read that made the root would succeed
    if state != "missing":
        (root / "settings").mkdir(parents=True)
        (root / "settings" / "config.json").write_text("{}", encoding="utf-8")
        files.mark(root, "root")
        files.mark(root / "settings", "settings")
    monkeypatch.setattr(config, "root_problem", lambda p: state)
    if state == "lookup":
        def lookup():
            raise config.ConfigError.keyed("config.program_data.windows", error="not found")

        monkeypatch.setattr(config, "windows_root", lookup)
    else:
        monkeypatch.setattr(config, "windows_root", lambda: root)

    def make_private_dir(p):  # every command's temp folder claim finds the root there
        if os.path.lexists(p):
            raise FileExistsError(p)
        os.mkdir(p)

    if os.name != "nt":  # Windows uses its own (the root is there already: refused or used as found)
        fake = types.SimpleNamespace(make_private_dir=make_private_dir)
        monkeypatch.setitem(sys.modules, "harmonify.system.win32", fake)
        monkeypatch.setattr(harmonify.system, "win32", fake, raising=False)
    helped: list[Path] = []  # Windows: the installer's helper removes the program after harmonify exits
    monkeypatch.setattr(uninstall_cli, "_windows_helper", lambda p: helped.append(p) or [])
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(un, "stop_started", REAL_STOP)  # its real settings read runs: never makes or refuses the root
    monkeypatch.setattr(processes, "sweep_namespace", lambda: None)
    if state == "missing":
        assert cli.main(["uninstall"]) == 0, capsys.readouterr().err
        assert not os.path.lexists(root) and (helped == [program] if os.name == "nt" else not program.exists())
        return
    with pytest.raises(config.ConfigError) as e:  # every other command: the refusal
        config.config_path()
    assert e.value.key == (state if state != "lookup" else "config.program_data.windows")
    assert cli.main(["--version"]) == 0  # the start's temp folder never stops a command
    assert cli.main(["uninstall"]) == 0, capsys.readouterr().err
    assert helped == [program] if os.name == "nt" else not program.exists()
    assert files.marked(root) == "root" and files.marked(root / "settings") == "settings"
    assert (root / "settings" / "config.json").is_file() and said in capsys.readouterr().out
